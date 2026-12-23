"""H16 (BIM-H05 … H09, D8) — 20 simultaneous BIM uploads through the REAL twin API: a uvicorn server on a loopback
port in front of the application, the disposable PostgreSQL + PostGIS database with the real restricted credentials,
real worker processes, and a separate client PROCESS that opens 20 connections at once (so the memory measured here is
the API's, not the client's).

Recorded (junit testsuite properties `h16_load_*`, and printed): admitted / queued / refused counts, the answers,
latency percentiles, the peak RSS of the API process and the peak number of worker processes, and what is left
afterwards — files and processes: none.

Every file is a SYNTHETIC fixture; the building is a development identity.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from PE.twin import bim

from . import m12_bim_fixtures as F
from .api_support import keys, mint  # noqa: F401
from .m12_support import OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m12_api import Owners

CLIENT = r'''
import http.client, json, select, sys, threading, time
jobs = json.load(open(sys.argv[1]))
host, port = sys.argv[2], int(sys.argv[3])
out = [None] * len(jobs)
gate = threading.Barrier(len(jobs))

def one(i, job):
    size = job["size"]
    t0 = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=150)
        conn.connect()
        gate.wait(30)
        t0 = time.monotonic()
        conn.putrequest("POST", "/v1/condition/bim")
        for k, v in job["headers"].items():
            conn.putheader(k, v)
        conn.putheader("Content-Length", str(size))
        conn.endheaders()
        sent, piece = 0, job.get("chunk") or 65536
        try:
            with open(job["path"], "rb") as fh:
                while sent < size:
                    # the server may answer before the body is sent (a refusal): stop sending and read the answer
                    if select.select([conn.sock], [], [], job.get("pause_s") or 0)[0]:
                        break
                    chunk = fh.read(min(piece, size - sent))
                    if not chunk:
                        chunk = b"\0" * min(piece, size - sent)
                    conn.send(chunk)
                    sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        r = conn.getresponse()
        body = r.read()
        try:
            doc = json.loads(body)
        except ValueError:
            doc = {}
        err = (doc.get("error") or {})
        bim_doc = (err.get("details") or {}).get("bim") or doc
        out[i] = {"kind": job["kind"], "status": r.status, "code": err.get("code"), "retry_after": r.getheader("Retry-After"),
                  "bim_status": bim_doc.get("status"), "reason": ((bim_doc.get("reasons") or [{}])[0] or {}).get("code"),
                  "product_uid": bim_doc.get("product_uid"), "replay": bim_doc.get("replay"), "sent": sent,
                  "latency_s": round(time.monotonic() - t0, 3)}
    except Exception as exc:
        out[i] = {"kind": job["kind"], "status": None, "error": type(exc).__name__ + ": " + str(exc)[:200],
                  "latency_s": None if t0 is None else round(time.monotonic() - t0, 3)}

threads = [threading.Thread(target=one, args=(i, j)) for i, j in enumerate(jobs)]
[t.start() for t in threads]
[t.join() for t in threads]
print(json.dumps(out))
'''


def vm(key: str) -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(key + ":"):
            return int(line.split()[1]) / 1024.0
    return 0.0


def worker_sessions() -> dict:
    """Live BIM worker processes, grouped by session (one upload = one session: the launcher and the worker proper)."""
    out: dict = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            if b"worker._child" not in Path(f"/proc/{d}/cmdline").read_bytes():
                continue
            stat = Path(f"/proc/{d}/stat").read_text()
            fields = stat[stat.rindex(")") + 2:].split()
            if fields[0] == "Z":
                continue
            rss_kb = int(fields[21]) * (os.sysconf("SC_PAGE_SIZE") // 1024)
            out.setdefault(int(fields[3]), []).append(rss_kb)
        except (OSError, ValueError, IndexError):
            continue
    return out


class Live:
    """The application behind a real HTTP server (uvicorn, one loopback port), sampled while a load runs."""

    def __init__(self, api):
        import uvicorn
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.api = api
        self.server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", port=self.port, log_level="warning",
                                                    access_log=False, timeout_keep_alive=5))
        self.server.install_signal_handlers = lambda: None
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.monotonic() + 30
        while not self.server.started:
            assert time.monotonic() < end, "the server did not start"
            time.sleep(0.05)

    def close(self):
        self.server.should_exit = True
        self.thread.join(20)

    def load(self, tmp_path, jobs: list) -> dict:
        spec = tmp_path / f"jobs-{uuid.uuid4().hex}.json"
        spec.write_text(json.dumps(jobs, default=lambda o: o.decode() if isinstance(o, (bytes, bytearray)) else str(o)))
        stop = threading.Event()
        peak = {"workers": 0, "worker_rss_mib": 0.0, "api_rss_mib": 0.0, "samples": 0}

        def sample():
            while not stop.is_set():
                sessions = worker_sessions()
                peak["workers"] = max(peak["workers"], len(sessions))
                peak["worker_rss_mib"] = max(peak["worker_rss_mib"], sum(max(v) for v in sessions.values()) / 1024.0)
                peak["api_rss_mib"] = max(peak["api_rss_mib"], vm("VmRSS"))
                peak["samples"] += 1
                time.sleep(0.02)
        base = vm("VmRSS")
        try:
            Path("/proc/self/clear_refs").write_text("5")           # reset the peak-RSS mark of this (the API) process
        except OSError:
            pass
        t = threading.Thread(target=sample, daemon=True)
        t.start()
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-B", "-c", CLIENT, str(spec), "127.0.0.1", str(self.port)], capture_output=True,
                           text=True, timeout=400)
        wall = time.monotonic() - t0
        stop.set()
        t.join()
        assert p.returncode == 0, p.stderr[-2000:]
        results = json.loads(p.stdout.strip().splitlines()[-1])
        lat = sorted(r["latency_s"] for r in results if r.get("latency_s") is not None)

        def pct(q):
            return lat[min(len(lat) - 1, int(round(q * (len(lat) - 1))))] if lat else None
        return {"results": results, "wall_s": round(wall, 2), "api_rss_base_mib": round(base, 1),
                "api_rss_peak_mib": round(max(peak["api_rss_mib"], vm("VmHWM")), 1),
                "api_rss_growth_mib": round(max(peak["api_rss_mib"], vm("VmHWM")) - base, 1),
                "peak_workers": peak["workers"], "peak_worker_rss_mib": round(peak["worker_rss_mib"], 1),
                "latency_p50_s": pct(0.5), "latency_p95_s": pct(0.95), "latency_max_s": lat[-1] if lat else None}


def headers_for(api, wsp: str, *, filename="model.ifc", sha=None) -> dict:
    decl = {"wsp_id": wsp, "original_ref": f"weespas:property_document:{uuid.uuid4()}", "filename": filename}
    h = {**api.as_(OWNER, wsp=wsp), "Content-Type": "application/x-step",
         "BIM-Declaration": base64.urlsafe_b64encode(json.dumps(decl).encode()).decode().rstrip("=")}
    if sha:
        h["Content-SHA256"] = sha
    return {k: (v.decode() if isinstance(v, bytes) else v) for k, v in h.items()}


def job(api, wsp, kind, path: Path, *, size=None, pause_s=None, chunk=None, with_sha=True) -> dict:
    data_size = path.stat().st_size
    sha = None
    if with_sha and size is None:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        sha = h.hexdigest()
    return {"kind": kind, "path": str(path), "size": data_size if size is None else size, "pause_s": pause_s, "chunk": chunk,
            "headers": headers_for(api, wsp, sha=sha)}


def leftovers(root: Path) -> dict:
    state = root / ".pe-bim"
    return {"work": sorted(p.name for p in (state / "work").iterdir()) if (state / "work").is_dir() else [],
            "pending": sorted(p.name for p in (state / "pending").iterdir()) if (state / "pending").is_dir() else [],
            "products": sorted(p.name for p in root.iterdir() if p.name != ".pe-bim"),
            "workers": sorted(worker_sessions())}


def tally(results: list) -> dict:
    out: dict = {}
    for r in results:
        key = f"{r['kind']}:{r.get('status')}:{r.get('code') or r.get('bim_status') or r.get('error')}"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


@pytest.fixture
def stack(ops, keys, tmp_path):
    root = tmp_path / "bim-products"
    root.mkdir()
    api = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(root), "TWIN_BIM_MEMORY_MB": "1024", "TWIN_BIM_MAX_CONCURRENT": "2",
                                 "TWIN_BIM_QUEUE_MAX": "2", "TWIN_BIM_UPLOAD_TIMEOUT_S": "4",
                                 "TWIN_BIM_QUEUE_WAIT_S": "30"})
    w = api.ops.admit(api.ops.candidate("FAR")).wsp_id
    lon, lat = api.ops.rows("""SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a
                                 JOIN asset_geometry_version v USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL""", w=w)[0]
    live = Live(api)
    files = tmp_path / "files"
    files.mkdir()
    (files / "valid.ifc").write_bytes(F.ifc_at_lonlat(float(lon), float(lat)))
    (files / "malformed.ifc").write_bytes(b"this is not an ISO 10303-21 file\n" * 100)
    with open(files / "max.ifc", "wb") as fh:                       # 31 MiB that is refused at profiling (NUL bytes)
        fh.write(b"ISO-10303-21;\n")
        fh.truncate(bim.MAX_BYTES - 1024 * 1024)
    with open(files / "oversized.ifc", "wb") as fh:
        fh.truncate(bim.MAX_BYTES + 1024 * 1024)
    yield {"api": api, "live": live, "root": root, "wsp": w, "files": files, "tmp": tmp_path}
    live.close()
    api.close()


def test_twenty_simultaneous_uploads_mixed(stack, record_testsuite_property):
    """8 valid, 4 of maximum size (malformed), 3 over the size limit, 3 malformed, 2 slow (one of them stalls past the
    upload time limit) — at once, against 2 slots and 2 queue places."""
    api, live, root, w, files = stack["api"], stack["live"], stack["root"], stack["wsp"], stack["files"]
    new = getattr(api.app.state, "bim_admission", None) is not None
    jobs = ([job(api, w, "valid", files / "valid.ifc") for _ in range(8)]
            + [job(api, w, "max_size", files / "max.ifc") for _ in range(4)]
            + [job(api, w, "oversized", files / "oversized.ifc", with_sha=False) for _ in range(3)]
            + [job(api, w, "malformed", files / "malformed.ifc") for _ in range(3)]
            + [job(api, w, "slow", files / "valid.ifc", pause_s=0.05, chunk=512, with_sha=False),
               job(api, w, "stalled", files / "valid.ifc", pause_s=9.0, chunk=512, with_sha=False)])
    assert len(jobs) == 20
    got = live.load(stack["tmp"], jobs)
    results = got.pop("results")
    counts = tally(results)
    after = leftovers(root)
    snapshot = api.app.state.bim_admission.snapshot() if new else {}
    rows = api.ops.rows("SELECT status, count(*) FROM bim_product GROUP BY status ORDER BY status")
    accepted_rows = [r[0] for r in api.ops.rows("SELECT storage_key FROM bim_product WHERE status = 'accepted'")]
    report = {**got, "answers": counts, "admission": snapshot, "rows": {r[0]: r[1] for r in rows}, "leftovers": after}
    for k, v in report.items():
        record_testsuite_property(f"h16_load_mixed_{k}", json.dumps(v, sort_keys=True))
    print("H16 load (20 simultaneous, mixed):", json.dumps(report, sort_keys=True))
    # every request got a deliberate answer — never a 500, never a dropped connection
    for r in results:
        assert r.get("status") is not None, r
        assert r["status"] in (200, 201, 408, 413, 422, 503), r
        if r["kind"] == "oversized":
            assert r["status"] == 413, r                             # refused from Content-Length, body unread
        if r["status"] == 503:
            assert r["code"] == "bim_busy" and int(r["retry_after"]) >= 1, r
        if r["status"] == 422:
            assert r["bim_status"] in ("rejected", "quarantined"), r
    # nothing is left: no worker, no work directory, no marker; every accepted row has its directory and vice versa
    assert after["workers"] == [] and after["work"] == [] and after["pending"] == [], after
    assert sorted(after["products"]) == sorted(accepted_rows), (after["products"], accepted_rows)
    for uid in accepted_rows:
        assert bim.verify_product(root / uid)["ok"] is True
    if new:
        assert got["peak_workers"] <= 2, got                         # TWIN_BIM_MAX_CONCURRENT
        assert snapshot["admitted"] == 0 and snapshot["running"] == 0
        admitted, refused = snapshot["admitted_total"], snapshot["refused_no_place"]
        assert admitted + refused == 17, snapshot                    # 20 - 3 oversized reach admission
        assert refused >= 1, "17 simultaneous uploads against 4 places: some must have been refused"
        stalled = next(r for r in results if r["kind"] == "stalled")
        assert stalled["status"] in (408, 503), stalled
        assert got["api_rss_growth_mib"] < 96, got                   # 4 x 31 MiB + 3 x 33 MiB were on the wire


def test_a_queued_upload_is_served_when_a_slot_comes_free(stack, record_testsuite_property):
    """4 valid uploads at once against 2 slots + 2 queue places: all are admitted, at most 2 run at a time, all are
    answered (one becomes the product, the identical others replay or are recorded — never an error)."""
    api, live, root, w, files = stack["api"], stack["live"], stack["root"], stack["wsp"], stack["files"]
    got = live.load(stack["tmp"], [job(api, w, "valid", files / "valid.ifc") for _ in range(4)])
    results = got.pop("results")
    snapshot = api.app.state.bim_admission.snapshot()
    report = {**got, "answers": tally(results), "admission": snapshot, "leftovers": leftovers(root)}
    for k, v in report.items():
        record_testsuite_property(f"h16_load_queue_{k}", json.dumps(v, sort_keys=True))
    print("H16 load (4 at once, 2 slots + 2 queue places):", json.dumps(report, sort_keys=True))
    assert all(r["status"] in (200, 201) for r in results), results
    assert snapshot["admitted_total"] == 4 and snapshot["refused_no_place"] == 0 and snapshot["refused_no_slot"] == 0
    assert got["peak_workers"] <= 2 and report["leftovers"]["work"] == [] and report["leftovers"]["workers"] == []


def test_twenty_simultaneous_maximum_size_uploads_do_not_grow_the_api_process(ops, keys, tmp_path, record_testsuite_property):
    """BIM-H06: before this round the API process held every body (and a pickled copy of it): 20 x 31 MiB at once.
    Now each body is spooled to disk in the pieces the server hands over; 2 workers run at a time."""
    root = tmp_path / "bim-products"
    root.mkdir()
    api = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(root), "TWIN_BIM_MEMORY_MB": "1024", "TWIN_BIM_MAX_CONCURRENT": "2",
                                 "TWIN_BIM_QUEUE_MAX": "18", "TWIN_BIM_QUEUE_WAIT_S": "60"})
    live = Live(api)
    try:
        new = getattr(api.app.state, "bim_admission", None) is not None
        w = api.ops.admit(api.ops.candidate("FAR")).wsp_id
        path = tmp_path / "max.ifc"
        with open(path, "wb") as fh:
            fh.write(b"ISO-10303-21;\n")
            fh.truncate(bim.MAX_BYTES - 1024 * 1024)
        got = live.load(tmp_path, [job(api, w, "max_size", path) for _ in range(20)])
        results = got.pop("results")
        report = {**got, "answers": tally(results), "leftovers": leftovers(root), "code": "H16" if new else "before H16"}
        for k, v in report.items():
            record_testsuite_property(f"h16_load_maxsize_{k}", json.dumps(v, sort_keys=True))
        print("H16 load (20 x 31 MiB at once):", json.dumps(report, sort_keys=True))
        assert all(r.get("status") == 422 and r["reason"] == "bim.binary_content" for r in results), tally(results)
        assert report["leftovers"]["workers"] == [] and report["leftovers"]["products"] == []
        if new:
            assert got["peak_workers"] <= 2, got
            assert got["api_rss_growth_mib"] < 96, got               # 620 MiB crossed the API; it kept none of it
            assert report["leftovers"]["work"] == [] and report["leftovers"]["pending"] == []
            assert api.app.state.bim_admission.snapshot()["admitted_total"] == 20
    finally:
        live.close()
        api.close()


def test_ten_identical_simultaneous_uploads_become_one_product(ops, keys, tmp_path, record_testsuite_property):
    """BIM-H01 through the API (the database part is twin 0031): 10 identical uploads at once -> every one is converted
    into its OWN directory, ONE is recorded, the others are answered with that product (replay) and their directories
    are removed — never the winner's."""
    root = tmp_path / "bim-products"
    root.mkdir()
    api = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(root), "TWIN_BIM_MEMORY_MB": "1024", "TWIN_BIM_MAX_CONCURRENT": "3",
                                 "TWIN_BIM_QUEUE_MAX": "7", "TWIN_BIM_QUEUE_WAIT_S": "60"})
    live = Live(api)
    try:
        w = api.ops.admit(api.ops.candidate("FAR")).wsp_id
        lon, lat = api.ops.rows("""SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a
                                     JOIN asset_geometry_version v USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL""", w=w)[0]
        path = tmp_path / "same.ifc"
        path.write_bytes(F.ifc_at_lonlat(float(lon), float(lat)))
        for round_ in range(2):                                      # the second round: 10 replays of the recorded product
            got = live.load(tmp_path, [job(api, w, "identical", path) for _ in range(10)])
            results = got.pop("results")
            report = {**got, "answers": tally(results), "leftovers": leftovers(root)}
            record_testsuite_property(f"h16_load_identical_round{round_}", json.dumps(report, sort_keys=True))
            print(f"H16 load (10 identical at once, round {round_}):", json.dumps(report, sort_keys=True))
            assert all(r.get("status") in (200, 201) for r in results), results
            rows = api.ops.rows("SELECT product_uid::text, storage_key FROM bim_product WHERE status = 'accepted'")
            assert len(rows) == 1, rows                              # exactly one row …
            uid = rows[0][0]
            assert {r["product_uid"] for r in results} == {uid}      # … every answer names it …
            assert sum(1 for r in results if r["status"] == 201) == (1 if round_ == 0 else 0)
            after = leftovers(root)
            assert after == {"work": [], "pending": [], "products": [uid], "workers": []}, after       # … one directory
            assert bim.verify_product(root / uid)["ok"] is True
            assert api.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=api.as_(OWNER)).status_code == 200
    finally:
        live.close()
        api.close()
