"""M13-H17 / H18 / D5 — the per-subject limits of the M13 routes, and the limit SHARED by the API processes of a host
(twin/api/limits.py SharedWindowLimit; twin/api/inspection.py ROUTE_LIMITS).

  * H17  credential review and inspection transitions are limited per subject (TWIN_API_DECISIONS_PER_MINUTE, one
         bucket), like the three submission routes (TWIN_API_CONTRIBUTIONS_PER_MINUTE, one bucket); every M13 route is
         in the inventory with its limit; a refused attempt counts (the limit is decided before the database is asked);
  * H18  several API PROCESSES (not threads): without TWIN_API_LIMIT_DIR each process allows the full quota — the
         weakness, shown; with it, N processes x the quota do NOT multiply: exactly the quota is admitted;
  * the shared limiter itself: exact under N processes, exact while idle files are swept, bounded, never fail-open,
    fail-closed (503) when its directory is gone.

Disposable PostgreSQL + PostGIS, the real restricted credentials; every account and credential is SYNTHETIC."""
from __future__ import annotations

import datetime as dt
import multiprocessing
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from PE.twin import db as twin_db
from PE.twin.api import inspection as API
from PE.twin.api import limits as L
from PE.twin.inspection import store as ST

from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import INSPECTOR, OTHER_PRO, OWNER, PLAIN_STAFF, REVIEWER, STRANGER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import PDF, Pros, assign, b64, building, credential, err, submit  # noqa: F401

REPO_PARENT = Path(__file__).resolve().parents[3]
FORK = multiprocessing.get_context("fork")


def make(ops, keys, tmp_path, **env) -> Pros:
    root = tmp_path / "evidence"
    root.mkdir(exist_ok=True)
    a = Pros(ops, keys, root, env={k: str(v) for k, v in env.items()})
    a.authority.account(STRANGER, "user")
    return a


def review(a, cred: str, sub: str = REVIEWER, decision: str = "suspended"):
    doc = {"decision": decision, "method": "document_review", "reason": f"{decision} (TEST FIXTURE)"}
    if decision == "verified":
        doc["reverify_by"] = str(S.TODAY + dt.timedelta(days=365))
        doc["method"] = "manual_register_lookup"      # (twin 0031, M13-H14: document_review needs the document opened first)
    return a.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=a.h(sub), json=doc)


def transition(a, uid: str, sub: str, to: str = "under_review"):
    return a.client.post(f"/v1/inspections/{uid}/transitions", headers=a.h(sub), json={"to": to, "reason": "rate limit (TEST FIXTURE)"})


def objects(a) -> list[str]:
    return sorted(p.name for p in a.root.iterdir() if p.name != ST.LOCK_DIR)


# ---- H17 ------------------------------------------------------------------------------------------------------------------
def test_h17_credential_review_and_inspection_transitions_are_limited_per_subject(ops, keys, tmp_path):
    a = make(ops, keys, tmp_path, TWIN_API_DECISIONS_PER_MINUTE=4)
    try:
        S.designate_reviewer(ops.db)
        S.designate_reviewer(ops.db, "weespas-user-0042")                  # a second designated reviewer (staff)
        w = ops.admit(ops.candidate("FAR")).wsp_id
        cred = credential(a)
        assert assign(a, w, cred).status_code == 201
        uid = submit(a, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}]).json()["inspection"]["inspection_uid"]
        # the reviewer: one decision was made by credential(); three more decisions of either kind, then 429
        assert review(a, cred, decision="suspended").status_code == 201
        assert review(a, cred, decision="verified").status_code == 201
        assert transition(a, uid, REVIEWER).status_code == 200
        for r in (review(a, cred), transition(a, uid, REVIEWER, "rejected"), review(a, cred, decision="revoked")):
            assert err(r) == (429, "rate_limited") and r.headers["retry-after"] == "60", r.text
        assert ops.scalar("SELECT count(*) FROM professional_credential_review") == 3          # nothing over the limit was recorded
        assert ops.scalar("SELECT count(*) FROM inspection_event WHERE state = 'rejected'") == 0
        # per subject: the other reviewer, the professional and the owner are not affected by the reviewer's use
        assert review(a, cred, sub="weespas-user-0042", decision="suspended").status_code == 201
        assert review(a, cred, sub="weespas-user-0042", decision="verified").status_code == 201
        assert transition(a, uid, INSPECTOR, "professionally_verified").status_code == 200
        # a refused attempt counts too: an account with no business here gets four refusals, then the limit
        assert [transition(a, uid, STRANGER).status_code for _ in range(6)] == [403, 403, 403, 403, 429, 429]
        assert [review(a, cred, sub=PLAIN_STAFF).status_code for _ in range(6)] == [403, 403, 403, 403, 429, 429]
        # the two buckets are separate: the professional's decisions are used up, their submissions are not
        assert [transition(a, uid, INSPECTOR, "contested").status_code for _ in range(4)][-1] == 429
        assert submit(a, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}]).status_code == 201
    finally:
        a.close()


def test_h17_every_m13_route_is_in_the_inventory_and_every_write_is_limited(ops, keys, tmp_path):
    a = make(ops, keys, tmp_path, TWIN_API_DECISIONS_PER_MINUTE=1, TWIN_API_CONTRIBUTIONS_PER_MINUTE=1)
    try:
        declared = set(API.ROUTE_LIMITS)
        served = {(m, r.path) for r in a.app.routes for m in getattr(r, "methods", ()) if m in ("GET", "POST", "PUT", "PATCH", "DELETE")
                  and (r.path.startswith(("/v1/professional", "/v1/inspections", "/v1/evidence", "/readyz/evidence"))
                       or r.path.endswith(("/inspection-assignments", "/inspections")))}
        assert served == declared
        assert {k for k, v in API.ROUTE_LIMITS.items() if k[0] != "GET" and v is None} == set()      # no write without a limit
        assert {v for k, v in API.ROUTE_LIMITS.items() if k[0] == "GET"} == {None}
        assert set(a.app.state.inspection_limits) == {"contributions", "decisions"}
        w = ops.admit(ops.candidate("FAR")).wsp_id
        uid = "00000000-0000-4000-8000-000000000000"
        doc = {"profession": "architect", "body": "Board of Registration (TEST FIXTURE)", "registration_number": "TEST/RL",
               "expires_on": str(S.TODAY + dt.timedelta(days=400)), "document": {"content_base64": b64(PDF)}}
        calls = {
            ("POST", "/v1/professional/credentials"): (INSPECTOR, lambda h: a.client.post("/v1/professional/credentials", headers=h, json=doc)),
            ("POST", "/v1/assets/{wsp_id}/inspection-assignments"): (OWNER, lambda h: a.client.post(
                f"/v1/assets/{w}/inspection-assignments", headers=h, json={"action": "assign", "credential_uid": uid, "scope": "x" * 5})),
            ("POST", "/v1/inspections"): (OTHER_PRO, lambda h: a.client.post("/v1/inspections", headers=h, json={
                "wsp_id": w, "files": [{"category": "inspection_report", "content_base64": b64(PDF)}]})),
            ("POST", "/v1/professional/credentials/{credential_uid}/reviews"): (REVIEWER, lambda h: a.client.post(
                f"/v1/professional/credentials/{uid}/reviews", headers=h, json={"decision": "suspended", "method": "document_review", "reason": "x" * 5})),
            ("POST", "/v1/inspections/{inspection_uid}/transitions"): (PLAIN_STAFF, lambda h: a.client.post(
                f"/v1/inspections/{uid}/transitions", headers=h, json={"to": "under_review", "reason": "x" * 5})),
        }
        assert set(calls) == {k for k in declared if k[0] == "POST"}
        before = objects(a)
        for route, (sub, call) in calls.items():
            first, second = call(a.h(sub)), call(a.h(sub))
            assert first.status_code != 429, (route, first.text)
            assert err(second) == (429, "rate_limited"), (route, second.status_code, second.text)
        assert len(objects(a)) == len(before) + 1                          # the one accepted credential document; no refused upload was stored
    finally:
        a.close()


# ---- H18: several API processes ----------------------------------------------------------------------------------------------
def api_process(conn, go, ops, keys, tmp_path, env, sub, cred, attempts):
    """ONE API process: its own application, engines and in-memory state; only the database, the evidence root and
    (when configured) the limiter directory are shared with its siblings."""
    code = 1
    try:
        a = make(ops, keys, tmp_path, **env)
        conn.send("ready")
        go.wait(120)
        out = []
        for _ in range(attempts):
            r = review(a, cred, sub=sub) if cred else a.client.post("/v1/professional/credentials", headers=a.h(sub), json={
                "profession": "architect", "body": "Board of Registration (TEST FIXTURE)", "registration_number": "TEST/MP",
                "expires_on": str(S.TODAY + dt.timedelta(days=400)), "document": {"content_base64": b64(PDF + os.urandom(4).hex().encode())}})
            out.append(r.status_code)
        conn.send(out)
        code = 0
    except BaseException as exc:                                           # noqa: BLE001 — reported to the parent
        conn.send(f"{type(exc).__name__}: {exc}")
    finally:
        os._exit(code)


def run_processes(ops, keys, tmp_path, env, sub, cred, *, processes: int, attempts: int) -> list[int]:
    go, pipes, procs = FORK.Event(), [], []
    for _ in range(processes):
        parent, child = FORK.Pipe()
        p = FORK.Process(target=api_process, args=(child, go, ops, keys, tmp_path, env, sub, cred, attempts), daemon=True)
        p.start()
        pipes.append(parent), procs.append(p)
    for parent in pipes:
        assert parent.poll(120) and parent.recv() == "ready"
    go.set()                                                               # every process starts its requests together
    statuses = []
    for parent, p in zip(pipes, procs):
        assert parent.poll(300), "an API process did not answer"
        got = parent.recv()
        assert isinstance(got, list), got
        statuses += got
        p.join(30)
    assert len({p.pid for p in procs}) == processes and os.getpid() not in {p.pid for p in procs}
    return statuses


@pytest.fixture
def reviewed(ops, keys, tmp_path):
    a = make(ops, keys, tmp_path)
    S.designate_reviewer(ops.db)
    cred = credential(a)
    a.close()
    return cred


def test_h18_without_a_shared_directory_every_process_allows_the_full_quota(ops, keys, tmp_path, reviewed):
    """The weakness, stated by a test: the in-memory limit of 5 is 5 PER PROCESS — four processes admit twenty."""
    got = run_processes(ops, keys, tmp_path, {"TWIN_API_DECISIONS_PER_MINUTE": 5}, REVIEWER, reviewed, processes=4, attempts=8)
    assert len(got) == 32 and sum(1 for s in got if s != 429) == 20, got


@pytest.mark.parametrize("round_", range(3))
def test_h18_with_the_shared_directory_n_processes_times_the_quota_do_not_multiply(ops, keys, tmp_path, reviewed, round_):
    shared = tmp_path / "limits"
    env = {"TWIN_API_DECISIONS_PER_MINUTE": 5, "TWIN_API_LIMIT_DIR": shared}
    before = ops.scalar("SELECT count(*) FROM professional_credential_review")
    got = run_processes(ops, keys, tmp_path, env, REVIEWER, reviewed, processes=4, attempts=8)
    assert len(got) == 32
    assert sum(1 for s in got if s != 429) == 5, got                       # exactly the quota — not 4 x 5
    assert got.count(429) == 27
    # (an identical repeated decision is a replay since twin 0031: admitted and answered, not recorded twice)
    assert 1 <= ops.scalar("SELECT count(*) FROM professional_credential_review") - before <= got.count(201) <= 5
    assert stat.S_IMODE(shared.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 and p.stat().st_size == 8 * 5 for p in shared.iterdir())
    assert REVIEWER not in " ".join(p.name for p in shared.iterdir())      # no subject in a file name
    # a fifth process started afterwards is under the same exhausted quota; another subject is not
    assert run_processes(ops, keys, tmp_path, env, REVIEWER, reviewed, processes=1, attempts=2) == [429, 429]
    assert 429 not in run_processes(ops, keys, tmp_path, env, PLAIN_STAFF, reviewed, processes=1, attempts=2)


def test_h18_uploads_from_several_processes_share_the_quota_and_a_refused_upload_stores_nothing(ops, keys, tmp_path):
    shared = tmp_path / "limits"
    env = {"TWIN_API_CONTRIBUTIONS_PER_MINUTE": 4, "TWIN_API_LIMIT_DIR": shared}
    got = run_processes(ops, keys, tmp_path, env, INSPECTOR, None, processes=3, attempts=6)
    assert sorted(got) == [201] * 4 + [429] * 14, got
    assert ops.scalar("SELECT count(*) FROM professional_credential") == 4
    root = tmp_path / "evidence"
    assert len([p for p in root.iterdir() if p.name != ST.LOCK_DIR]) == 4 == ops.scalar("SELECT count(*) FROM evidence_file")


# ---- the shared limiter itself ---------------------------------------------------------------------------------------------------
HAMMER = r"""
import sys
from PE.twin.api import limits as L
lim = L.SharedWindowLimit(sys.argv[1], "test", int(sys.argv[2]), window_s=float(sys.argv[5]))
lim.SWEEP_EVERY = int(sys.argv[6])
keys = sys.argv[4].split(",")
print(",".join(str(sum(1 for _ in range(int(sys.argv[3])) if lim.allow(k))) for k in keys))
"""


def hammer(directory, *, processes: int, limit: int, attempts: int, keys_: str = "one", window_s: float = 600.0, sweep_every: int = 256) -> list[list[int]]:
    procs = [subprocess.Popen([sys.executable, "-c", HAMMER, str(directory), str(limit), str(attempts), keys_, str(window_s), str(sweep_every)],
                              cwd=REPO_PARENT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(processes)]
    out = []
    for p in procs:
        stdout, stderr = p.communicate(timeout=300)
        assert p.returncode == 0, stderr
        out.append([int(v) for v in stdout.strip().split(",")])
    return out


def test_the_shared_limit_is_exact_for_twelve_processes_and_several_keys(tmp_path):
    for round_ in range(3):
        d = tmp_path / f"limits-{round_}"
        got = hammer(d, processes=12, limit=25, attempts=40, keys_="alpha,beta,gamma")
        assert [sum(col) for col in zip(*got)] == [25, 25, 25], got        # 12 x 40 attempts per key: exactly 25 admitted
        assert len(list(d.iterdir())) == 3


def test_the_shared_limit_stays_exact_while_idle_files_are_swept(tmp_path):
    """Every call sweeps (SWEEP_EVERY = 1) while eight processes count on the same keys, with a window so short that
    files become idle and are removed mid-run: within any one window no key is ever admitted more than its limit."""
    d = tmp_path / "limits"
    lim = L.SharedWindowLimit(d, "test", 3, window_s=0.25)
    lim.SWEEP_EVERY = 1
    assert [lim.allow("k") for _ in range(5)] == [True, True, True, False, False]
    time.sleep(0.3)
    lim.allow("other")                                                     # this call's sweep removes the idle file of "k"
    assert len(list(d.iterdir())) == 1
    assert [lim.allow("k") for _ in range(4)] == [True, True, True, False]
    # a long window, sweeping on every call from 8 processes: the count is still exact
    d2 = tmp_path / "limits2"
    got = hammer(d2, processes=8, limit=10, attempts=30, keys_="a,b", sweep_every=1)
    assert [sum(col) for col in zip(*got)] == [10, 10], got
    # a short window, sweeping on every call: per window never more than the limit (admitted <= limit x windows elapsed + limit)
    d3 = tmp_path / "limits3"
    start = time.time()
    got = hammer(d3, processes=8, limit=5, attempts=400, keys_="a", window_s=0.2, sweep_every=1)
    windows = (time.time() - start) / 0.2 + 1
    assert 5 <= sum(col[0] for col in got) <= 5 * windows, (got, windows)


def test_the_shared_limit_is_bounded_never_fail_open_and_fails_closed(tmp_path):
    clock = [1_800_000_000.0]
    lim = L.SharedWindowLimit(tmp_path / "limits", "test", 2, window_s=60, max_keys=5, clock=lambda: clock[0])
    lim.SWEEP_EVERY = 1
    for k in "abcde":
        assert lim.allow(k) is True
    lim.allow("a")                                                         # sweep: the table is full of live keys
    # new keys share ONE overflow bucket with the same limit — they are not waved through
    assert [lim.allow(f"new-{i}") for i in range(6)] == [True, True, False, False, False, False]
    assert lim.allow("b") is True and lim.allow("b") is False              # existing keys keep their own allowance
    assert len(list((tmp_path / "limits").iterdir())) == 6                 # 5 keys + the overflow file: bounded
    assert lim.exceeded("b") is True and lim.exceeded("never seen") is False
    clock[0] += 61                                                         # the window moves on: everything is idle
    assert lim.allow("fresh") is True and len(list((tmp_path / "limits").iterdir())) == 1
    clock[0] -= 3600                                                       # the clock is set BACK: the event stays counted
    assert lim.allow("fresh") is True and lim.allow("fresh") is False
    # switched off
    assert all(L.SharedWindowLimit(tmp_path / "off", "test", 0).allow("x") for _ in range(50)) and not (tmp_path / "off").exists()
    # fail closed
    import shutil
    shutil.rmtree(tmp_path / "limits")
    with pytest.raises(L.LimiterUnavailable):
        lim.allow("a")
    (tmp_path / "open").mkdir(mode=0o777)
    os.chmod(tmp_path / "open", 0o777)
    with pytest.raises(L.LimiterUnavailable):
        L.SharedWindowLimit(tmp_path / "open", "test", 2)
    (tmp_path / "file").write_text("x")
    with pytest.raises(L.LimiterUnavailable):
        L.SharedWindowLimit(tmp_path / "file", "test", 2)
    assert isinstance(L.subject_limit({}, "x", 3), L.WindowLimit) and isinstance(L.subject_limit({"TWIN_API_LIMIT_DIR": str(tmp_path / "s")}, "x", 3), L.SharedWindowLimit)


def test_the_api_refuses_rather_than_runs_unlimited_when_the_shared_limiter_is_gone(ops, keys, tmp_path):
    shared = tmp_path / "limits"
    a = make(ops, keys, tmp_path, TWIN_API_LIMIT_DIR=shared)
    try:
        S.designate_reviewer(ops.db)
        cred = credential(a)
        assert a.client.get("/readyz/evidence").json()["checks"]["rate_limit"]["shared_across_processes"] is True
        import shutil
        shutil.rmtree(shared)
        before = objects(a)
        for r in (review(a, cred), a.client.post("/v1/professional/credentials", headers=a.h(OTHER_PRO), json={
                "profession": "architect", "body": "Board of Registration (TEST FIXTURE)", "registration_number": "TEST/RL2",
                "expires_on": str(S.TODAY + dt.timedelta(days=400)), "document": {"content_base64": b64(PDF)}})):
            assert err(r) == (503, "rate_limit_unavailable") and r.headers["retry-after"] == "5", r.text
        assert objects(a) == before and ops.scalar("SELECT count(*) FROM professional_credential_review") == 1
        assert a.client.get("/v1/professional/me", headers=a.h(INSPECTOR)).status_code == 200      # reads are not behind it
    finally:
        a.close()
    # a directory other accounts can write is refused at start-up
    bad = tmp_path / "bad"
    bad.mkdir()
    os.chmod(bad, 0o777)
    with pytest.raises(twin_db.ConfigurationError):
        make(ops, keys, tmp_path, TWIN_API_LIMIT_DIR=bad)
