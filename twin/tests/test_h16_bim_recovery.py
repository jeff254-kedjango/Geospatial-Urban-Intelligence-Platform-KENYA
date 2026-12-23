"""H16 (BIM-H11, H12 / H13 readiness) — the product directory and its database row cannot be written atomically; every
interruption is RECOVERABLE and a directory a committed row refers to is never deleted.

Each failure order is INJECTED through the real API on a disposable PostgreSQL + PostGIS database with the real
restricted credentials, and the end state is asserted after the reconciler (twin/bim/recovery.py):

  * the process dies between publication and the record               -> an orphan directory: removed after the grace
  * the commit succeeds and its acknowledgement is lost               -> the API asks again; the directory stays
  * the commit succeeds, the acknowledgement is lost AND the database
    is down when the API asks again                                   -> the directory and its marker are KEPT (503);
                                                                         the reconciler finds the row and keeps it
  * the database is down before any commit                            -> kept (503), then removed as an orphan
  * the database refuses the record                                   -> removed at once (a definite "not recorded")
  * a committed row whose directory is missing or damaged             -> reported loudly, never "repaired"; not served

A real SIGKILL of a process that holds a job proves the on-disk protocol (the marker's lock dies with the process).
Every IFC file is a SYNTHETIC fixture; building identities are development identities.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from PE.twin import bim
from PE.twin import db as twin_db
from PE.twin.api import condition as api_condition
from PE.twin.bim import recovery as R
from PE.twin.bim import worker
from PE.twin.condition import service as S

from . import m12_bim_fixtures as F
from .api_support import keys, mint  # noqa: F401
from .m12_support import OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m12_api import Owners, err
from .test_m12_bim_api import api, bim_root, building, products_on_disk, upload  # noqa: F401
from .test_m15_bim_limits import small


def committed(api_) -> dict:
    eng = api_.ops.db.migration_engine()
    try:
        return R.committed_rows(eng)
    finally:
        eng.dispose()


def state(root) -> dict:
    s = R.scan(root)
    return {"products": s["products"], "pending": s["pending"], "work": s["work"]}


def a_product(tmp_path, root: Path, uid: str | None = None) -> str:
    """A real, valid product directory under `root` (built by the real worker)."""
    uid = uid or str(uuid.uuid4())
    res = worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=small(), out_dir=root / uid, product_id=uid)
    assert res.status == "accepted"
    return uid


def old(path: Path, seconds: float = 3600.0) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


# ---------------------------------------------------------------------------------------------------------------------
# the on-disk protocol (no database)
# ---------------------------------------------------------------------------------------------------------------------
def test_a_job_marks_itself_on_disk_and_cleans_up(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    uid = str(uuid.uuid4())
    job = R.Job(root, uid, "req-1")
    assert state(root) == {"products": [], "pending": [uid], "work": [uid]}
    doc = json.loads(job.marker.read_text())
    assert doc["product_uid"] == uid and doc["pid"] == os.getpid() and doc["request_id"] == "req-1"
    assert R._in_flight(job.marker) is True                          # locked for as long as the job lives
    with pytest.raises(FileExistsError):
        R.Job(root, uid)                                             # a product_uid is never worked on twice
    # a reconciler that runs NOW touches nothing of a live job — whatever the ages
    job.upload.write_bytes(b"x")
    old(job.work)
    old(job.marker)
    rep = R.reconcile(root, {}, apply=True, grace_s=0, stale_after_s=0)
    assert state(root) == {"products": [], "pending": [uid], "work": [uid]} and rep["in_flight"] == [uid]
    job.close()
    assert state(root) == {"products": [], "pending": [], "work": []}
    with pytest.raises(ValueError):
        R.Job(root, "../../etc")


def test_what_a_dead_job_left_is_swept_at_start_up_without_a_database(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    R.prepare(root)
    dead, young = str(uuid.uuid4()), str(uuid.uuid4())
    for uid in (dead, young):
        (R.work_root(root) / uid).mkdir()
        (R.work_root(root) / uid / "upload.bin").write_bytes(b"x" * 1000)
        (R.pending_dir(root) / uid).write_text("{}")
    old(R.work_root(root) / dead)
    old(R.pending_dir(root) / dead)
    published = a_product(tmp_path, root)                             # published, marker still there: undecided
    (R.pending_dir(root) / published).write_text("{}")
    old(R.pending_dir(root) / published)
    rep = R.startup(root, stale_after_s=120.0)
    assert state(root) == {"products": [published], "pending": sorted([young, published]), "work": [young]}
    assert [w["action"] for w in rep["stale_work"] if w["work"] == dead] == ["removed"]
    assert [u["product_uid"] for u in rep["undecided"]] == [published] and rep["clean"] is False
    assert rep["orphans"] == [] and rep["database"] is False        # nothing that needs the database was decided
    assert bim.verify_product(root / published)["ok"] is True


def test_the_reconciler_decides_with_the_rows_and_never_touches_a_committed_product(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    R.prepare(root)
    ok, orphan_old, orphan_young, damaged = (a_product(tmp_path, root) for _ in range(4))
    missing = str(uuid.uuid4())
    (root / "notes.txt").write_text("an operator's file")
    for uid in (ok, orphan_old):
        (R.pending_dir(root) / uid).write_text("{}")
        old(R.pending_dir(root) / uid)
    old(root / orphan_old)
    with open(root / damaged / "shell.glb", "ab") as fh:
        fh.write(b"tampered")
    rows = {uid: {"product_uid": uid, "manifest_sha256": None} for uid in (ok, damaged, missing)}
    before = state(root)
    dry = R.reconcile(root, rows, apply=False, grace_s=900)
    assert state(root) == before and dry["apply"] is False            # a dry run changes nothing
    assert [o["action"] for o in dry["orphans"] if o["product_uid"] == orphan_old] == ["would remove"] and dry["clean"] is False
    rep = R.reconcile(root, rows, apply=True, grace_s=900)
    assert rep["ok"] == [ok] and rep["unknown_entries"] == ["notes.txt"] and (root / "notes.txt").exists()
    by = {o["product_uid"]: o["action"] for o in rep["orphans"]}
    assert by[orphan_old] == "removed" and "younger than the grace period" in by[orphan_young]
    assert not (root / orphan_old).exists() and (root / orphan_young).exists()
    assert [m["product_uid"] for m in rep["missing"]] == [missing] and "never changed" in rep["missing"][0]["action"]
    assert [i["product_uid"] for i in rep["invalid"]] == [damaged] and (root / damaged).exists()
    assert any("shell.glb" in p for p in rep["invalid"][0]["problems"])
    assert {m["marker"]: m["action"] for m in rep["markers"]} == {ok: "cleared (committed)"}
    assert state(root)["pending"] == [] and rep["clean"] is False     # missing + invalid stay findings
    # a manifest that is not the one the row recorded is a finding too
    rep = R.reconcile(root, {ok: {"product_uid": ok, "manifest_sha256": "0" * 64}}, apply=True, grace_s=900)
    assert [i["product_uid"] for i in rep["invalid"]] == [ok] and (root / ok).exists()


HOLD_AND_DIE = r'''
import shutil, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from PE.twin.bim import recovery as R
root, uid, source = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
job = R.Job(root, uid, "killed-job")
job.upload.write_bytes(b"x" * 4096)
shutil.copytree(source, job.work / "out")
import os
os.replace(job.work / "out", job.out_dir)               # published — and the record never happens
print("PUBLISHED", flush=True)
time.sleep(300)
'''


def test_an_api_process_killed_between_publication_and_the_record_leaves_an_orphan_the_reconciler_removes(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    source = tmp_path / "src"
    src_uid = a_product(tmp_path, source)
    uid = str(uuid.uuid4())
    p = subprocess.Popen([sys.executable, "-B", "-c", HOLD_AND_DIE, str(worker.IMPORT_ROOT), str(root), uid, str(source / src_uid)],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "PUBLISHED"
        # while the process lives nothing is removed — not even with no grace period at all
        rep = R.reconcile(root, {}, apply=True, grace_s=0, stale_after_s=0)
        assert rep["orphans"][0]["action"] == "kept (a live job holds it)"
        assert state(root) == {"products": [uid], "pending": [uid], "work": [uid]}
        os.kill(p.pid, signal.SIGKILL)                               # no handler, no finally
        p.wait()
    finally:
        if p.poll() is None:
            p.kill()
    assert state(root) == {"products": [uid], "pending": [uid], "work": [uid]}       # exactly what a crash leaves
    assert R._in_flight(R.pending_dir(root) / uid) is False                            # the kernel dropped the lock
    young = R.reconcile(root, {}, apply=True, grace_s=900, stale_after_s=0)
    assert "younger than the grace period" in young["orphans"][0]["action"] and (root / uid).exists()
    assert state(root)["work"] == []                                                   # the work directory went at once
    old(root / uid)
    rep = R.reconcile(root, {}, apply=True, grace_s=900, stale_after_s=0)
    assert rep["orphans"][0]["action"] == "removed" and rep["clean"] is True
    assert state(root) == {"products": [], "pending": [], "work": []}


# ---------------------------------------------------------------------------------------------------------------------
# through the real API: each failure order, injected at the database call
# ---------------------------------------------------------------------------------------------------------------------
class DatabaseDown(Exception):
    """Stands for the driver's error when the connection is lost (not a refusal of the database)."""


def flaky_record(monkeypatch, plan: list):
    """Replace the API's call of twin_bim_record: `plan` says, call by call, what happens — "down" (nothing reaches the
    database), "lost" (the row IS committed, then the acknowledgement is lost), "ok" (the real call)."""
    real = S.bim_record
    calls = []

    def record(engine, db_assertion, **kw):
        step = plan[len(calls)] if len(calls) < len(plan) else "ok"
        calls.append(step)
        if step == "down":
            raise DatabaseDown("connection lost before the statement")
        out = real(engine, db_assertion, **kw)
        if step == "lost":
            raise DatabaseDown("connection lost after the commit")
        return out
    monkeypatch.setattr(S, "bim_record", record)
    return calls


def test_a_lost_acknowledgement_is_asked_again_and_the_committed_directory_is_kept(api, building, bim_root, monkeypatch):
    """Failure order 2 of BIM-H11. Before H16 the API deleted the directory on ANY exception of the record call — here
    the row is committed, so a committed row would have pointed at nothing."""
    w = building["wsp_id"]
    calls = flaky_record(monkeypatch, ["lost"])
    r = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert calls == ["lost", "ok"]
    assert r.status_code == 201, r.text                              # this request's own record, confirmed
    out = r.json()
    assert out["replay"] is False and out["status"] == "accepted" and out["published"] is True
    uid = out["product_uid"]
    assert products_on_disk(bim_root) == [uid] and bim.verify_product(bim_root / uid)["ok"] is True
    assert api.ops.rows("SELECT product_uid::text, storage_key FROM bim_product WHERE status = 'accepted'") == [(uid, uid)]
    assert state(bim_root) == {"products": [uid], "pending": [], "work": []}
    got = api.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=api.as_(OWNER))
    assert got.status_code == 200
    rep = R.reconcile(bim_root, committed(api), apply=True, grace_s=0)
    assert rep["clean"] is True and rep["ok"] == [uid] and rep["orphans"] == [] and (bim_root / uid).exists()


def test_a_lost_acknowledgement_with_the_database_down_keeps_the_directory_for_the_reconciler(api, building, bim_root, monkeypatch):
    w = building["wsp_id"]
    calls = flaky_record(monkeypatch, ["lost", "down"])
    r = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert calls == ["lost", "down"]
    assert err(r) == (503, "bim_record_uncertain") and r.headers["Retry-After"] == "30"
    rows = api.ops.rows("SELECT product_uid::text FROM bim_product WHERE status = 'accepted'")
    assert len(rows) == 1                                            # the commit DID happen
    uid = rows[0][0]
    # the API did NOT delete the directory the committed row refers to; its marker says "undecided"
    assert state(bim_root) == {"products": [uid], "pending": [uid], "work": []}
    assert bim.verify_product(bim_root / uid)["ok"] is True
    assert api.get(f"/v1/assets/{w}/bim/tiles/shell.glb", headers=api.as_(OWNER)).status_code == 200
    # the API's own start-up pass cannot decide (no credential reads bim_product) and says so
    undecided = R.startup(bim_root, stale_after_s=0)
    assert [u["product_uid"] for u in undecided["undecided"]] == [uid] and (bim_root / uid).exists()
    # the operator's reconciler, with the database: committed -> kept, marker cleared
    rep = R.reconcile(bim_root, committed(api), apply=True, grace_s=0)
    assert rep["ok"] == [uid] and rep["orphans"] == [] and rep["clean"] is True
    assert state(bim_root) == {"products": [uid], "pending": [], "work": []}
    # the owner submits again (as the 503 asked): the same bytes are already the current product
    monkeypatch.undo()
    again = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert again.status_code == 200 and again.json()["replay"] is True and again.json()["product_uid"] == uid
    assert products_on_disk(bim_root) == [uid]


def test_the_database_down_before_any_commit_keeps_the_directory_until_the_reconciler_removes_the_orphan(api, building, bim_root, monkeypatch):
    w = building["wsp_id"]
    calls = flaky_record(monkeypatch, ["down", "down"])
    r = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert calls == ["down", "down"] and err(r) == (503, "bim_record_uncertain")
    assert api.ops.scalar("SELECT count(*) FROM bim_product") == 0
    s = state(bim_root)
    assert len(s["products"]) == 1 and s["pending"] == s["products"] and s["work"] == []
    uid = s["products"][0]
    rows = committed(api)
    assert R.reconcile(bim_root, rows, apply=True, grace_s=900)["orphans"][0]["action"].startswith("kept (younger")
    assert (bim_root / uid).exists()
    old(bim_root / uid)
    dry = R.reconcile(bim_root, rows, apply=False, grace_s=900)
    assert dry["orphans"][0]["action"] == "would remove" and (bim_root / uid).exists() and dry["clean"] is False
    rep = R.reconcile(bim_root, rows, apply=True, grace_s=900)
    assert rep["orphans"][0]["action"] == "removed" and rep["clean"] is True
    assert state(bim_root) == {"products": [], "pending": [], "work": []}
    # a transient failure (down once, then up) is simply recorded
    monkeypatch.undo()
    calls = flaky_record(monkeypatch, ["down"])
    r = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert calls == ["down", "ok"] and r.status_code == 201 and r.json()["replay"] is False
    assert state(bim_root) == {"products": [r.json()["product_uid"]], "pending": [], "work": []}


def test_a_refusal_of_the_database_is_definite_and_the_directory_is_removed_at_once(api, building, bim_root, monkeypatch):
    def refuse(engine, db_assertion, **kw):
        raise S.OwnerPathRefused("invalid", "twin bim: the product record is not valid", "22023")
    monkeypatch.setattr(S, "bim_record", refuse)
    r = upload(api, building["wsp_id"], F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_input"
    assert state(bim_root) == {"products": [], "pending": [], "work": []}
    assert api.ops.scalar("SELECT count(*) FROM bim_product") == 0


def test_an_isolation_refusal_of_the_record_is_an_internal_error_and_nothing_is_kept(api, building, bim_root, monkeypatch):
    """twin 0031: the serialised functions raise SQLSTATE 0A000 outside READ COMMITTED. The API's engines never change
    the isolation level; if that ever happened it is this service's fault (500), not the caller's (never a 422)."""
    def refuse(engine, db_assertion, **kw):
        raise S.OwnerPathRefused("unsupported", "twin: this operation is serialised by a lock", "0A000")
    monkeypatch.setattr(S, "bim_record", refuse)
    r = upload(api, building["wsp_id"], F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert err(r) == (500, "internal_error") and "lock" not in r.text
    assert state(bim_root) == {"products": [], "pending": [], "work": []}
    monkeypatch.setattr(S, "bim_withdraw", refuse)
    r = api.client.post(f"/v1/assets/{building['wsp_id']}/bim/{uuid.uuid4()}/withdrawal", headers=api.as_(OWNER, wsp=building["wsp_id"]))
    assert err(r) == (500, "internal_error")
    monkeypatch.undo()
    for eng in (api.read_engine, api.review_engine):                 # what the API calls the functions with
        with eng.connect() as conn:
            assert conn.exec_driver_sql("SHOW transaction_isolation").scalar() == "read committed"


def test_a_repeated_withdrawal_is_one_withdrawal_and_one_audit_event(api, building, bim_root, monkeypatch):
    from PE.twin.api import audit as api_audit
    w = building["wsp_id"]
    uid = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"])).json()["product_uid"]
    events = []
    real = api_audit.emit
    monkeypatch.setattr(api_audit, "emit", lambda name, **kw: (events.append(name), real(name, **kw))[1])
    answers = [api.client.post(f"/v1/assets/{w}/bim/{uid}/withdrawal", headers=api.as_(OWNER, wsp=w)) for _ in range(3)]
    replay_supported = answers[1].status_code == 200                 # twin 0031 (before it: 409 for the repeat)
    assert answers[0].status_code == 200 and not answers[0].json().get("replay")
    if replay_supported:
        assert all(a.status_code == 200 and a.json()["replay"] is True for a in answers[1:])
    else:
        assert all(a.status_code == 409 for a in answers[1:])
    assert events.count("bim.withdrawn") == 1
    assert api.ops.scalar("SELECT count(*) FROM bim_product WHERE status = 'withdrawn'") == 1
    assert (bim_root / uid).exists()                                 # history: the withdrawn product's files stay


def test_a_failure_of_the_record_of_a_rejected_file_leaves_nothing(api, building, bim_root, monkeypatch):
    calls = flaky_record(monkeypatch, ["down"])
    r = upload(api, building["wsp_id"], F.invalid_variants()["bim.crs_unsupported"]["content"])
    assert err(r) == (500, "internal_error")                         # nothing on disk depends on it: not asked again
    assert calls == ["down"] and state(bim_root) == {"products": [], "pending": [], "work": []}


def test_a_crash_between_publication_and_the_record_through_the_api_is_an_orphan_and_no_row(api, building, bim_root, monkeypatch):
    """Failure order 1 of BIM-H11, through the real route: the product is published and the record never happens. What a
    kill at that point leaves on disk is reproduced by suppressing the job's clean-up (a dead process runs no `finally`;
    the real SIGKILL of a job holder is the process-level test above) — then the marker's lock is dropped, as the kernel
    drops it when the process ends."""
    jobs = []
    flaky_record(monkeypatch, ["down", "down"])
    monkeypatch.setattr(R.Job, "close", lambda self: jobs.append(self))
    upload(api, building["wsp_id"], F.ifc_at_lonlat(building["lon"], building["lat"]))      # (a dead process answers nothing)
    monkeypatch.undo()
    assert len(jobs) == 1 and api.ops.scalar("SELECT count(*) FROM bim_product") == 0
    uid = jobs[0].product_uid
    os.close(jobs[0]._fd)
    jobs[0]._fd = None
    assert state(bim_root) == {"products": [uid], "pending": [uid], "work": [uid]}
    assert bim.verify_product(bim_root / uid)["ok"] is True          # complete (atomically published) — but unrecorded
    # nothing serves it: there is no row
    assert err(api.get(f"/v1/assets/{building['wsp_id']}/bim/tiles/tileset.json", headers=api.as_(OWNER))) == (404, "not_found")
    # a restarted API sweeps the dead job's work directory and reports the undecided directory …
    old(R.work_root(bim_root) / uid, 7200)
    again = Owners(api.ops, api.keys, env={"TWIN_BIM_ROOT": str(bim_root)})
    try:
        assert state(bim_root) == {"products": [uid], "pending": [uid], "work": []}
        body = again.get("/readyz/bim").json()
        assert body["status"] == "ready" and body["checks"]["recovery"]["undecided_directories"] == 1
    finally:
        again.close()
    # … and the reconciler, with the database, removes the orphan once it is older than the grace period
    assert R.reconcile(bim_root, committed(api), apply=True, grace_s=900)["orphans"][0]["action"].startswith("kept (younger")
    old(bim_root / uid)
    rep = R.reconcile(bim_root, committed(api), apply=True, grace_s=900)
    assert rep["orphans"][0]["action"] == "removed" and state(bim_root) == {"products": [], "pending": [], "work": []}
    # and the upload works again afterwards
    r = upload(api, building["wsp_id"], F.ifc_at_lonlat(building["lon"], building["lat"]))
    assert r.status_code == 201 and state(bim_root) == {"products": [r.json()["product_uid"]], "pending": [], "work": []}


def test_a_committed_product_without_a_valid_directory_is_reported_never_repaired_and_not_served(api, building, bim_root, monkeypatch):
    w = building["wsp_id"]
    content = F.ifc_at_lonlat(building["lon"], building["lat"])
    first = upload(api, w, content).json()
    profile = bim.describe_profile()
    with monkeypatch.context() as mp:                                # a newer converter: a second accepted product
        mp.setattr(bim, "describe_profile", lambda: {**profile, "converter": {**profile["converter"], "version": "9.9.9-test"}})
        second = upload(api, w, content)
    assert second.status_code == 201, second.text
    second = second.json()
    rows_before = api.ops.rows("SELECT product_uid::text, status FROM bim_product ORDER BY recorded_at")
    import shutil
    shutil.rmtree(bim_root / first["product_uid"])                   # an operator's mistake / a lost volume
    with open(bim_root / second["product_uid"] / "shell.glb", "r+b") as fh:
        fh.seek(40)
        fh.write(b"\xff\xff\xff\xff")                                 # a storage fault
    rep = R.reconcile(bim_root, committed(api), apply=True, grace_s=0)
    assert [m["product_uid"] for m in rep["missing"]] == [first["product_uid"]]
    assert [i["product_uid"] for i in rep["invalid"]] == [second["product_uid"]] and rep["clean"] is False
    assert api.ops.rows("SELECT product_uid::text, status FROM bim_product ORDER BY recorded_at") == rows_before   # rows untouched
    assert (bim_root / second["product_uid"]).exists()               # the damaged directory is evidence: kept
    # the read path refuses the damaged file (checksum) and says the product is unavailable
    assert err(api.get(f"/v1/assets/{w}/bim/tiles/shell.glb", headers=api.as_(OWNER))) == (503, "bim_product_unavailable")


def test_the_operator_command_reconciles_with_the_database_read_only(api, building, bim_root):
    w = building["wsp_id"]
    kept = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"])).json()["product_uid"]
    orphan = a_product(bim_root.parent, bim_root)
    old(bim_root / orphan)
    env = {**os.environ, "TWIN_BIM_ROOT": str(bim_root), "TWIN_ENV": "development",
           "TWIN_MIGRATION_DATABASE_URL": api.ops.db.url(api.ops.db.model.migrator)}

    def cli(*args):
        p = subprocess.run([sys.executable, "-B", "-m", "PE.twin.bim", "reconcile", *args], cwd=str(worker.IMPORT_ROOT), env=env,
                           capture_output=True, text=True, timeout=120)
        return p.returncode, (json.loads(p.stdout) if p.stdout.strip().startswith("{") else None), p.stderr
    code, rep, stderr = cli()
    assert code == 1 and rep["apply"] is False and rep["orphans"][0]["action"] == "would remove", (rep, stderr)
    assert (bim_root / orphan).exists()
    code, rep, stderr = cli("--apply")
    assert code == 0 and rep["orphans"][0]["action"] == "removed" and rep["ok"] == [kept] and rep["clean"] is True, (rep, stderr)
    assert products_on_disk(bim_root) == [kept]
    assert api.ops.scalar("SELECT count(*) FROM bim_product WHERE status = 'accepted'") == 1
    code, rep, stderr = cli("--root", str(bim_root / "nowhere"))
    assert code == 2 and "does not name a directory" in stderr
    env["TWIN_MIGRATION_DATABASE_URL"] = "postgresql+psycopg2://nobody@127.0.0.1:1/none"
    code, rep, stderr = cli("--apply")
    assert code == 2 and "nothing was decided or changed" in stderr and products_on_disk(bim_root) == [kept]


# ---------------------------------------------------------------------------------------------------------------------
# readiness (H12 / H13)
# ---------------------------------------------------------------------------------------------------------------------
def test_bim_readiness_fails_when_the_root_is_missing_or_not_writable(api, bim_root, monkeypatch, ops, keys):
    monkeypatch.setattr(api_condition, "BIM_READY_CACHE_S", 0.0)
    r = api.get("/readyz/bim")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready" and body["checks"]["bim_root"] == {"ok": True, "state": "writable"}
    assert body["checks"]["sandbox"]["ok"] is True and body["checks"]["admission"]["ok"] is True
    assert body["checks"]["free_space"] == {"ok": True}
    assert str(bim_root) not in r.text                               # unauthenticated: no path is disclosed
    state_dir = bim_root / ".pe-bim"
    os.chmod(state_dir, 0o500)
    try:
        r = api.get("/readyz/bim")
        assert r.status_code == 503 and r.json()["status"] == "not_ready"
        assert r.json()["checks"]["bim_root"]["ok"] is False and "not writable" in r.json()["checks"]["bim_root"]["state"]
    finally:
        os.chmod(state_dir, 0o700)
    assert api.get("/readyz/bim").status_code == 200
    import shutil
    shutil.rmtree(bim_root)
    r = api.get("/readyz/bim")
    assert r.status_code == 503 and r.json()["checks"]["bim_root"] == {"ok": False, "state": "is not a directory"}
    off = Owners(ops, keys)                                           # BIM ingestion switched off: not a failure
    try:
        r = off.get("/readyz/bim")
        assert r.status_code == 200 and r.json()["status"] == "not_configured"
    finally:
        off.close()


def test_production_refuses_to_start_with_an_unusable_bim_root(tmp_path):
    cfg = api_condition._settings({"TWIN_BIM_ROOT": str(tmp_path / "missing"), "TWIN_BIM_SANDBOX": "preferred"})
    with pytest.raises(twin_db.ConfigurationError) as e:
        api_condition._bim_startup(cfg, production=True)
    assert "TWIN_BIM_ROOT is not a directory" in str(e.value)
    state_ = api_condition._bim_startup(cfg, production=False)       # development: starts; the BIM routes answer 503
    assert state_["controller"] is None
    ro = tmp_path / "ro"
    ro.mkdir()
    os.chmod(ro, 0o500)
    try:
        with pytest.raises(twin_db.ConfigurationError) as e:
            api_condition._bim_startup(api_condition._settings({"TWIN_BIM_ROOT": str(ro), "TWIN_BIM_SANDBOX": "preferred"}), production=True)
        assert "not writable" in str(e.value)
    finally:
        os.chmod(ro, 0o700)
