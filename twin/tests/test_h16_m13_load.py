"""M13 D5 — load on the professional path through the real API (in-process ASGI application, real threads, a disposable
PostgreSQL + PostGIS database with the real restricted credentials, a real evidence store on disk).

The review credential is pooled EXACTLY as a deployment pools it (twin/api/app.py: pool_size 2 + 2 overflow, the pool
wait bounded by TWIN_CONNECT_TIMEOUT_S), not with the per-call connections of the other tests.

  * 20 professionals submit an inspection with 3 files each, 20 reviewers record a decision each, and 20 readers read
    (the owner's building view, professionals' own records, evidence downloads) — all at once, three rounds;
  * measured and written to $PE_H16_M13_LOAD_REPORT (JSON) when that is set: throughput, latency percentiles per class,
    every status / error class; asserted: no 5xx, no leaked or missing object, every recorded file readable;
  * the pool exhausted (every connection held): the API answers 503 database_unavailable within the pool wait — it does
    not hang — and leaves zero objects;
  * the shared limiter holds under the same concurrency: 20 simultaneous submissions of one subject admit exactly the
    quota.

Every account, credential, building and file is SYNTHETIC."""
from __future__ import annotations

import datetime as dt
import json
import os
import statistics
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine

from PE.twin.inspection import files as F
from PE.twin.inspection import store as ST

from . import api_support
from . import m12_support as S12
from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import OWNER, REVIEWER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import CSV, PDF, Pros, assign, b64, credential

N = 20
PROS = [f"weespas-pro-load-{i:02d}" for i in range(N)]
REVIEWERS = [f"weespas-staff-load-{i:02d}" for i in range(N)]
REPORT: dict = {}


def pooled(monkeypatch, *, size: int = 2, overflow: int = 2, wait_s: float = 5.0):
    """The review engine as twin/db.py runtime_engine builds it for the API (pool_size 2, max_overflow 2, pool_timeout
    = the connect timeout): the scarce resource of the professional path."""
    monkeypatch.setattr(api_support, "reviewer_engine", lambda db: create_engine(
        db.url(db.model.submitter_roles[0]), pool_pre_ping=True, pool_size=size, max_overflow=overflow, pool_timeout=wait_s))


def stack(ops, keys, tmp_path, monkeypatch, *, env=None, **pool) -> tuple[Pros, str, dict]:
    pooled(monkeypatch, **pool)
    root = tmp_path / "evidence"
    root.mkdir()
    a = Pros(ops, keys, root, env={"TWIN_API_DECISIONS_PER_MINUTE": "1000", **(env or {})})
    for sub in PROS:
        a.authority.account(sub, "user")
    for sub in REVIEWERS:
        a.authority.account(sub, "staff")
        S.designate_reviewer(ops.db, sub)
    S.designate_reviewer(ops.db)
    w = ops.admit(ops.candidate("FAR")).wsp_id
    creds = {}
    for sub in PROS:
        creds[sub] = credential(a, sub=sub)
        assert assign(a, w, creds[sub]).status_code == 201
    return a, w, creds


def files(tag: str) -> list[dict]:
    return [{"category": "site_photo", "content_base64": b64(F.jpeg_with_gps(36.82, -1.29, body=b"synthetic load fixture " + tag.encode() + b"x" * 20000))},
            {"category": "inspection_report", "content_base64": b64(PDF + b"%" + tag.encode() + b"\n%%EOF\n")},
            {"category": "measurement_record", "content_base64": b64(CSV + f"{tag},1\n".encode() * 200)}]


def body(w: str, cred: str, tag: str) -> dict:
    return {"wsp_id": w, "credential_uid": cred, "idempotency_key": "load-" + uuid.uuid4().hex, "inspected_on": str(S.TODAY),
            "method": "visual_external", "findings": "Hairline cracking at the north-east corner (TEST FIXTURE, load).",
            "scope": "external walls (TEST)", "files": files(tag)}


def fire(jobs: list[tuple[str, object]], timeout_s: float = 180.0) -> tuple[list[tuple], float]:
    """Run every job at once (one thread each, released together). → [(class, status, seconds, error code)], wall time."""
    start, out = threading.Barrier(len(jobs), timeout=60), [None] * len(jobs)

    def one(i, kind, call):
        start.wait()
        t = time.perf_counter()
        try:
            r = call()
            code = "" if r.status_code < 400 else (r.json().get("error") or {}).get("code", "?")
            server = r.headers.get("server-timing", "")                    # "app;dur=<ms>": the time inside the application
            out[i] = (kind, r.status_code, time.perf_counter() - t, code, float(server.split("dur=")[1]) if "dur=" in server else None)
        except Exception as exc:                                       # noqa: BLE001 — a hang or a crash is a result too
            out[i] = (kind, 599, time.perf_counter() - t, type(exc).__name__, None)
    threads = [threading.Thread(target=one, args=(i, k, c), daemon=True) for i, (k, c) in enumerate(jobs)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout_s)
    wall = time.perf_counter() - t0
    assert all(o is not None for o in out), "a request did not finish (hang)"
    return out, wall


def summarise(name: str, results, wall: float) -> dict:
    classes = {}
    for kind in sorted({r[0] for r in results}):
        lat = sorted(r[2] for r in results if r[0] == kind)
        statuses: dict = {}
        for r in results:
            if r[0] == kind:
                key = str(r[1]) + (":" + r[3] if r[3] else "")
                statuses[key] = statuses.get(key, 0) + 1
        q = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))] * 1000, 1)  # noqa: E731
        inside = sorted(r[4] for r in results if r[0] == kind and r[4] is not None)
        classes[kind] = {"requests": len(lat), "statuses": statuses, "p50_ms": q(0.50), "p95_ms": q(0.95), "max_ms": round(lat[-1] * 1000, 1),
                         "mean_ms": round(statistics.mean(lat) * 1000, 1),
                         # the same requests timed INSIDE the application (Server-Timing): what is not harness and thread scheduling
                         "app_p50_ms": round(inside[len(inside) // 2], 1) if inside else None,
                         "app_p95_ms": round(inside[min(len(inside) - 1, int(0.95 * len(inside)))], 1) if inside else None,
                         "app_max_ms": round(inside[-1], 1) if inside else None}
    out = {"requests": len(results), "wall_s": round(wall, 3), "throughput_rps": round(len(results) / wall, 1), "classes": classes}
    REPORT[name] = out
    return out


def objects(a) -> list[str]:
    return sorted(p.name for p in a.root.iterdir() if p.name != ST.LOCK_DIR)


def in_step(a) -> None:
    recorded = a.ops.rows("SELECT storage_key, sha256 FROM evidence_file ORDER BY storage_key")
    assert objects(a) == [k for k, _ in recorded]                      # leftover objects = 0, missing objects = 0
    for key, sha in recorded:
        assert F.sha256((a.root / key).read_bytes()) == sha


@pytest.fixture(scope="module", autouse=True)
def _write_report():
    yield
    path = os.environ.get("PE_H16_M13_LOAD_REPORT")
    if path and REPORT:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(REPORT, fh, indent=2, sort_keys=True)


def test_d5_twenty_professionals_twenty_reviewers_and_twenty_readers_at_once(ops, keys, tmp_path, monkeypatch):
    a, w, creds = stack(ops, keys, tmp_path, monkeypatch)
    try:
        S12.attest(S12.owner_engine(ops.db), w, OWNER)
        in_step(a)
        # a second, pending credential per professional: what the 20 reviewers decide on during the load
        pending = {sub: credential(a, sub=sub, verify=False) for sub in PROS}
        seed = a.client.post("/v1/inspections", headers=a.h(PROS[0]), json=body(w, creds[PROS[0]], "seed"))
        assert seed.status_code == 201, seed.text
        seed_files = [f["file_uid"] for f in seed.json()["inspection"]["files"]]
        for round_ in range(3):
            jobs = []
            for i, sub in enumerate(PROS):
                jobs.append(("submit_inspection_3_files", lambda sub=sub, i=i: a.client.post(
                    "/v1/inspections", headers=a.h(sub), json=body(w, creds[sub], f"r{round_}p{i}"))))
            for i, sub in enumerate(REVIEWERS):
                decision = ("verified", "suspended", "verified")[round_]
                doc = {"decision": decision, "method": "document_review", "reason": f"load round {round_} (TEST FIXTURE)"}
                if decision == "verified":
                    doc["reverify_by"] = str(S.TODAY + dt.timedelta(days=365))
                    doc["method"] = "manual_register_lookup"   # (twin 0031, M13-H14: document_review needs the document opened first)
                jobs.append(("reviewer_decision", lambda sub=sub, i=i, doc=doc: a.client.post(
                    f"/v1/professional/credentials/{pending[PROS[i]]}/reviews", headers=a.h(sub), json=doc)))
            for i in range(N):
                if i % 3 == 0:
                    jobs.append(("read_building_inspections", lambda: a.client.get(f"/v1/assets/{w}/inspections", headers=a.h(OWNER))))
                elif i % 3 == 1:
                    jobs.append(("read_my_records", lambda i=i: a.client.get("/v1/professional/me", headers=a.h(PROS[i]))))
                else:
                    jobs.append(("download_evidence", lambda i=i: a.client.get(f"/v1/evidence/{seed_files[i % 3]}", headers=a.h(OWNER))))
            results, wall = fire(jobs)
            s = summarise(f"mixed_load_round_{round_}", results, wall)
            assert s["classes"]["submit_inspection_3_files"]["statuses"] == {"201": N}, s
            assert s["classes"]["reviewer_decision"]["statuses"] == {"201": N}, s
            for kind in ("read_building_inspections", "read_my_records", "download_evidence"):
                assert set(s["classes"][kind]["statuses"]) == {"200"}, s
            assert not [r for r in results if r[1] >= 500], s
            assert max(r[2] for r in results) < 60, s                     # nothing queued without bound
            assert ops.scalar("SELECT count(*) FROM inspection_record") == 1 + N * (round_ + 1)
            assert ops.scalar("SELECT count(*) FROM evidence_file WHERE inspection_uid IS NOT NULL") == 3 + 3 * N * (round_ + 1)
            assert ops.scalar("SELECT count(*) FROM professional_credential_review") == N + N * (round_ + 1)
            in_step(a)
        pool = a.review_engine.pool
        REPORT["review_pool_after_load"] = {"size": pool.size(), "checked_out": pool.checkedout(), "overflow": pool.overflow()}
        assert pool.checkedout() == 0                                     # no connection leaked by any path
        # every submission and decision has its audit row
        assert ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE action = 'inspection.submitted'") == 1 + 3 * N
    finally:
        a.close()


def test_d5_an_exhausted_pool_answers_503_within_the_pool_wait_and_leaves_no_object(ops, keys, tmp_path, monkeypatch):
    a, w, creds = stack(ops, keys, tmp_path, monkeypatch, size=1, overflow=0, wait_s=1.0)
    try:
        before = objects(a)
        held = a.review_engine.connect()                                  # the only connection is busy for the whole burst
        try:
            jobs = [("submit_while_exhausted", lambda sub=sub, i=i: a.client.post("/v1/inspections", headers=a.h(sub), json=body(w, creds[sub], f"x{i}")))
                    for i, sub in enumerate(PROS)]
            jobs += [("decision_while_exhausted", lambda sub=sub: a.client.post(
                f"/v1/professional/credentials/{creds[PROS[0]]}/reviews", headers=a.h(sub),
                json={"decision": "suspended", "method": "document_review", "reason": "pool exhausted (TEST FIXTURE)"})) for sub in REVIEWERS[:10]]
            jobs += [("read_while_exhausted", lambda sub=sub: a.client.get("/v1/professional/me", headers=a.h(sub))) for sub in PROS[:10]]
            results, wall = fire(jobs, timeout_s=120)
        finally:
            held.close()
        s = summarise("pool_exhausted", results, wall)
        assert {(r[1], r[3]) for r in results} == {(503, "database_unavailable")}, s
        assert max(r[2] for r in results) < 30, s                         # answered, not hung: bounded by the pool wait (per lock stripe)
        assert objects(a) == before and ops.scalar("SELECT count(*) FROM inspection_record") == 0
        assert ops.scalar("SELECT count(*) FROM professional_credential_review") == N        # only the set-up's verifications
        # and the path recovers at once
        r = a.client.post("/v1/inspections", headers=a.h(PROS[0]), json=body(w, creds[PROS[0]], "after"))
        assert r.status_code == 201, r.text
        in_step(a)
    finally:
        a.close()


def test_d5_the_shared_limiter_holds_under_twenty_simultaneous_submissions(ops, keys, tmp_path, monkeypatch):
    a, w, creds = stack(ops, keys, tmp_path, monkeypatch, env={"TWIN_API_LIMIT_DIR": str(tmp_path / "limits")})
    try:
        in_step(a)
        before = objects(a)
        for stale in (tmp_path / "limits").iterdir():                     # the set-up's own requests are not part of the burst
            stale.unlink()
        a.app.state.inspection_limits["contributions"].limit = 6          # the set-up used a generous quota; now a real one
        sub = PROS[3]
        jobs = [("one_subject_burst", lambda i=i: a.client.post("/v1/inspections", headers=a.h(sub), json=body(w, creds[sub], f"b{i}"))) for i in range(N)]
        jobs += [("another_subject", lambda: a.client.post("/v1/inspections", headers=a.h(PROS[4]), json=body(w, creds[PROS[4]], "other")))]
        results, wall = fire(jobs)
        s = summarise("limiter_under_burst", results, wall)
        burst = [r for r in results if r[0] == "one_subject_burst"]
        admitted = [r for r in burst if r[1] != 429]
        assert len(admitted) == 6 and {r[1] for r in admitted} == {201}, s  # exactly the quota, under 20 simultaneous requests
        assert len([r for r in burst if (r[1], r[3]) == (429, "rate_limited")]) == N - len(admitted), s
        assert [r[1] for r in results if r[0] == "another_subject"] == [201]
        assert len(objects(a)) == len(before) + 3 * (len(admitted) + 1)
        in_step(a)
    finally:
        a.close()
