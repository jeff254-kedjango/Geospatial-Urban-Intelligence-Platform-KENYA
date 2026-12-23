"""M13-H07 / H08 / H09 / D2 — the evidence store and the database cannot commit together: what the API does at every
boundary, and what the reconciler does afterwards (twin/api/inspection.py, twin/inspection/store.py, reconcile.py).

Against a disposable PostgreSQL + PostGIS database with the real restricted credentials and a real directory:

  * H07  a multi-file upload whose 2nd / last object cannot be stored (an injected store failure, ENOSPC from the
         kernel interface, a real kernel-refused write under RLIMIT_FSIZE, a read-only root) leaves NOTHING behind;
         so does a refusal by the database and a malformed later file;
  * H08  the commit protocol: a failure before COMMIT discards; a commit whose acknowledgement is lost is found and
         answered as the success it is; when the follow-up cannot be made the objects are KEPT and the retry with the
         same Idempotency-Key is a replay; an object a committed row refers to is never deleted;
  * ten identical simultaneous submissions: ONE inspection, the rest replays, every recorded file readable;
  * H09  the reconciler: orphans (kept inside the grace period, removed after it), temporary files, missing and
         corrupt objects (reported, exit code 2, never "repaired"; a read answers the integrity error, never wrong
         bytes), a process killed at each boundary; root permissions (0700 / 0600; a production instance refuses a
         root other accounts can reach); a missing / read-only / full root is a controlled 503; the readiness signal.

Every account, credential, building and file is a SYNTHETIC fixture."""
from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import threading
import time
import types
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI

from PE.twin import db as twin_db
from PE.twin.api import inspection as API
from PE.twin.inspection import __main__ as CLI
from PE.twin.inspection import contract as C
from PE.twin.inspection import files as F
from PE.twin.inspection import reconcile as R
from PE.twin.inspection import service as SVC
from PE.twin.inspection import store as ST

from . import m12_support as S12
from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import INSPECTOR, OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import CSV, PDF, api, assign, b64, building, credential, err, submit  # noqa: F401

REPO_PARENT = Path(__file__).resolve().parents[3]
PHOTO = F.jpeg_with_gps(None, None)


def three(tag: str = "") -> list[dict]:
    return [{"category": "site_photo", "content_base64": b64(F.jpeg_with_gps(None, None, body=b"synthetic " + tag.encode()))},
            {"category": "inspection_report", "content_base64": b64(PDF)},
            {"category": "measurement_record", "content_base64": b64(CSV + tag.encode() + b",1\n")}]


def entries(api) -> list[str]:
    """Everything in the evidence root except the lock directory: objects AND temporary files."""
    return sorted(p.name for p in api.root.iterdir() if p.name != ST.LOCK_DIR)


def rows(api) -> list[tuple]:
    return api.ops.rows("SELECT storage_key, sha256 FROM evidence_file ORDER BY storage_key")


def in_step(api) -> None:
    """The store holds exactly the objects the rows refer to, each with the recorded bytes."""
    recorded = rows(api)
    assert entries(api) == sorted(k for k, _ in recorded)
    for key, sha in recorded:
        assert F.sha256((api.root / key).read_bytes()) == sha


@pytest.fixture
def scene(api, building):
    cred = credential(api)
    assert assign(api, building, cred).status_code == 201
    in_step(api)                                                    # the credential document
    return building, cred


def inspections(api) -> int:
    return api.ops.scalar("SELECT count(*) FROM inspection_record")


# ---- H07: a partial multi-file upload ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_h07_a_store_failure_at_any_file_of_a_submission_leaves_no_object(api, scene, monkeypatch, fail_at):
    w, cred = scene
    before = entries(api)
    real, calls = ST.EvidenceStore.store, []

    def failing(self, data, key):
        calls.append(key)
        if len(calls) == fail_at:
            raise ST.StoreUnavailable("io_error", "injected (TEST)")
        return real(self, data, key)
    monkeypatch.setattr(ST.EvidenceStore, "store", failing)
    r = submit(api, w, cred, three())
    assert err(r) == (503, "evidence_store_unavailable") and r.headers["retry-after"] == "30", r.text
    assert len(calls) == fail_at
    assert entries(api) == before and inspections(api) == 0
    monkeypatch.setattr(ST.EvidenceStore, "store", real)
    assert submit(api, w, cred, three()).status_code == 201         # the store works again: nothing was poisoned
    in_step(api)


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS])
def test_h07_a_full_disk_on_the_second_file_leaves_no_object_and_no_temporary_file(api, scene, monkeypatch, code):
    w, cred = scene
    before = entries(api)
    real, writes = os.write, []

    def full(fd, data):
        if not isinstance(data, memoryview):                        # not the store's write
            return real(fd, data)
        writes.append(len(data))
        if len(writes) == 2:
            if code == errno.ENOSPC:
                real(fd, bytes(data[:7]))                           # a SHORT write first: half a file on the disk
            raise OSError(code, os.strerror(code))
        return real(fd, data)
    monkeypatch.setattr(ST.os, "write", full)
    r = submit(api, w, cred, three())
    monkeypatch.setattr(ST.os, "write", real)
    assert err(r) == (503, "evidence_store_unavailable"), r.text
    assert entries(api) == before and inspections(api) == 0


def test_h07_a_failure_of_the_final_link_or_of_the_directory_sync_leaves_nothing(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)
    for name in ("link", "fsync"):
        real, n = getattr(os, name), []

        def boom(*a, _real=real, _n=n, **kw):
            _n.append(1)
            if len(_n) == 3:                                        # link: the 3rd object; fsync: the 2nd object's file
                raise OSError(errno.EIO, "injected (TEST)")
            return _real(*a, **kw)
        monkeypatch.setattr(ST.os, name, boom)
        r = submit(api, w, cred, three())
        monkeypatch.setattr(ST.os, name, real)
        assert err(r) == (503, "evidence_store_unavailable"), (name, r.text)
        assert entries(api) == before and inspections(api) == 0, name


def test_h07_a_database_refusal_after_every_object_was_stored_leaves_nothing(api, scene):
    w, cred = scene
    other = credential(api, sub=S.OTHER_PRO)                        # (its document is recorded evidence: before the count)
    before = entries(api)
    assert err(submit(api, w, cred, three(), inspected_on="not a date")) == (422, "invalid_input")
    assert err(submit(api, w, cred, three(), findings="short")) == (422, "invalid_input")
    assert submit(api, w, cred, three(), sub=OWNER).status_code == 403
    assert err(submit(api, w, cred, three(), idempotency_key="bad key!")) == (422, "invalid_input")
    assert submit(api, w, other, three()).status_code == 403
    assert entries(api) == before and inspections(api) == 0


def test_h07_an_unexpected_exception_in_the_database_call_leaves_nothing(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)

    def boom(*a, **kw):
        raise RuntimeError("injected (TEST)")
    monkeypatch.setattr(SVC, "submit", boom)
    assert err(submit(api, w, cred, three())) == (500, "internal_error")
    assert entries(api) == before and inspections(api) == 0


# ---- H08: the commit protocol ------------------------------------------------------------------------------------------------
class Lost(Exception):
    """A connection failure: no SQLSTATE (the server said nothing)."""


def test_h08_a_failure_before_commit_discards_and_records_nothing(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)

    class Refused(Exception):
        pgcode = "40001"                                            # the server ANSWERED the commit: rolled back
    monkeypatch.setattr(SVC, "_commit", lambda conn: (_ for _ in ()).throw(Refused()))
    assert err(submit(api, w, cred, three())) == (500, "internal_error")
    assert entries(api) == before and inspections(api) == 0


def test_h08_a_commit_whose_acknowledgement_is_lost_is_found_and_answered_as_the_success_it_is(api, scene, monkeypatch):
    w, cred = scene

    def commit_then_lose(conn):
        conn.commit()
        raise Lost("the acknowledgement did not arrive (TEST)")
    monkeypatch.setattr(SVC, "_commit", commit_then_lose)
    real_read, checks = SVC.professional_read, []

    def read(*a, **kw):                                             # the follow-up itself must commit: let it
        checks.append(kw.get("reason"))
        monkeypatch.setattr(SVC, "_commit", lambda conn: conn.commit())
        try:
            return real_read(*a, **kw)
        finally:
            monkeypatch.setattr(SVC, "_commit", commit_then_lose)
    monkeypatch.setattr(SVC, "professional_read", read)
    r = submit(api, w, cred, three())
    assert r.status_code == 201, r.text
    assert checks == ["confirm an inspection submission"]
    assert inspections(api) == 1 and len(r.json()["inspection"]["files"]) == 3
    monkeypatch.undo()
    in_step(api)                                                    # the committed rows have their objects
    # the same for a credential and its document
    monkeypatch.setattr(SVC, "_commit", commit_then_lose)
    monkeypatch.setattr(SVC, "professional_read", read)
    uid = credential(api, sub=S.OTHER_PRO, verify=False)
    monkeypatch.undo()
    assert api.ops.scalar("SELECT count(*) FROM professional_credential WHERE credential_uid = CAST(:u AS uuid)", u=uid) == 1
    in_step(api)


def test_h08_when_the_follow_up_cannot_be_made_the_objects_are_kept_and_the_retry_is_a_replay(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)

    def commit_then_lose(conn):
        conn.commit()
        raise Lost("the acknowledgement did not arrive (TEST)")

    def unreachable(*a, **kw):
        raise Lost("the database cannot be reached for the follow-up (TEST)")
    monkeypatch.setattr(SVC, "_commit", commit_then_lose)
    monkeypatch.setattr(SVC, "professional_read", unreachable)
    key, files = "insp-" + uuid.uuid4().hex, three()
    r = submit(api, w, cred, files, idempotency_key=key)
    assert err(r) == (503, "database_unavailable") and r.headers["retry-after"] == "2", r.text
    monkeypatch.undo()
    assert inspections(api) == 1                                    # it WAS committed
    assert len(entries(api)) == len(before) + 3                     # and its objects were NOT deleted
    in_step(api)
    again = submit(api, w, cred, files, idempotency_key=key)        # the client retries what it could not confirm
    assert again.status_code == 201 and again.json()["inspection"]["replay"] is True, again.text
    assert inspections(api) == 1
    in_step(api)                                                    # no second set of objects
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)
    for f in api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(OWNER)).json()["inspections"][0]["files"]:
        assert api.client.get(f["href"], headers=api.h(OWNER)).status_code == 200


def test_h08_a_commit_that_never_happened_is_not_assumed_the_objects_stay_for_the_reconciler_and_the_retry_records_it(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)

    def lose_without_commit(conn):
        conn.rollback()
        raise Lost("the connection failed while COMMIT was in flight (TEST)")
    monkeypatch.setattr(SVC, "_commit", lose_without_commit)
    real_read = SVC.professional_read

    def read(*a, **kw):
        monkeypatch.setattr(SVC, "_commit", lambda conn: conn.commit())
        try:
            return real_read(*a, **kw)
        finally:
            monkeypatch.setattr(SVC, "_commit", lose_without_commit)
    monkeypatch.setattr(SVC, "professional_read", read)
    key, files = "insp-" + uuid.uuid4().hex, three()
    r = submit(api, w, cred, files, idempotency_key=key)
    assert err(r) == (503, "database_unavailable"), r.text
    monkeypatch.undo()
    assert inspections(api) == 0
    kept = sorted(set(entries(api)) - set(before))
    assert len(kept) == 3                                           # "not seen" cannot prove a commit in flight will not land
    report = reconcile(api)
    assert sorted(o["storage_key"] for o in report["orphans"]) == kept and not any(o["removable"] for o in report["orphans"])
    again = submit(api, w, cred, files, idempotency_key=key)        # the retry names the SAME objects and records them
    assert again.status_code == 201, again.text
    assert sorted(set(entries(api)) - set(before)) == kept
    in_step(api)
    assert reconcile(api)["orphans"] == []


def test_h08_a_replay_and_a_conflicting_reuse_of_the_key_never_delete_recorded_evidence(api, scene):
    w, cred = scene
    key, files = "insp-" + uuid.uuid4().hex, three()
    first = submit(api, w, cred, files, idempotency_key=key)
    assert first.status_code == 201
    uid = first.json()["inspection"]["inspection_uid"]
    for _ in range(3):
        r = submit(api, w, cred, files, idempotency_key=key)
        assert r.status_code == 201 and r.json()["inspection"]["inspection_uid"] == uid and r.json()["inspection"]["replay"] is True
        assert len(r.json()["inspection"]["files"]) == 3                # the replay names the RECORDED files (twin 0031)
    # the same key with the same files but other findings: refused; what it stored for itself is gone
    assert err(submit(api, w, cred, files, idempotency_key=key, findings="Other findings entirely (TEST FIXTURE).")) == (409, "conflict")
    # the same key with other files: refused; its own new objects are gone, the recorded ones stay
    assert err(submit(api, w, cred, three("other"), idempotency_key=key)) == (409, "conflict")
    assert inspections(api) == 1
    in_step(api)


@pytest.mark.parametrize("round_", range(3))
def test_ten_identical_simultaneous_submissions_are_one_inspection_and_every_recorded_file_is_readable(api, scene, round_):
    w, cred = scene
    n, key, files = 10, "insp-" + uuid.uuid4().hex, three(str(round_))
    headers = api.h(INSPECTOR)
    body = {"wsp_id": w, "credential_uid": cred, "idempotency_key": key, "inspected_on": str(S.TODAY), "method": "visual_external",
            "findings": "Hairline cracking at the north-east corner (TEST FIXTURE).", "scope": "external walls (TEST)", "files": files}
    start, out = threading.Barrier(n, timeout=60), [None] * n

    def one(i):
        start.wait()
        out[i] = api.client.post("/v1/inspections", headers=headers, json=body)
    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    # every answer is the SAME success, naming the same inspection; exactly one of them recorded it, the rest are replays
    assert [r.status_code for r in out] == [201] * n, [(r.status_code, r.text[:200]) for r in out]
    assert sorted(r.json()["inspection"]["replay"] for r in out) == [False] + [True] * (n - 1)
    assert all(len(r.json()["inspection"]["files"]) == 3 for r in out)
    assert len({r.json()["inspection"]["inspection_uid"] for r in out}) == 1
    assert inspections(api) == 1
    assert api.ops.scalar("SELECT count(*) FROM evidence_file WHERE inspection_uid IS NOT NULL") == 3
    in_step(api)                                                    # no loser deleted the winner's objects; none leaked
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)
    for f in api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(OWNER)).json()["inspections"][0]["files"]:
        d = api.client.get(f["href"], headers=api.h(OWNER))
        assert d.status_code == 200 and F.sha256(d.content) == f["sha256"]


def test_ten_simultaneous_different_submissions_each_record_their_own_objects(api, scene):
    w, cred = scene
    n = 10
    start, out = threading.Barrier(n, timeout=60), [None] * n

    def one(i):
        start.wait()
        out[i] = submit(api, w, cred, three(f"n{i}"))
    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert [r.status_code for r in out] == [201] * n, [(r.status_code, r.text[:200]) for r in out]
    assert inspections(api) == n and api.ops.scalar("SELECT count(*) FROM evidence_file WHERE inspection_uid IS NOT NULL") == 3 * n
    in_step(api)


# ---- H09: the reconciler -------------------------------------------------------------------------------------------------------
def reconcile(api, **kw) -> dict:
    eng = api.ops.db.migration_engine()
    try:
        return R.reconcile(ST.EvidenceStore(api.root), rows_reader=lambda: R.rows_from_database(eng), **kw)
    finally:
        eng.dispose()


def age(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def test_h09_the_reconciler_reports_orphans_and_removes_them_only_past_the_grace_period(api, scene):
    w, cred = scene
    assert submit(api, w, cred, three()).status_code == 201
    store = ST.EvidenceStore(api.root)
    young, old = store.put(b"an upload whose transaction never committed (TEST)"), store.put(b"an old one (TEST)")
    age(api.root / old, 7200)
    tmp_young, tmp_old = api.root / f".{uuid.uuid4()}.aa{ST.TEMP_SUFFIX}", api.root / f".{uuid.uuid4()}.bb{ST.TEMP_SUFFIX}"
    tmp_young.write_bytes(b"half"), tmp_old.write_bytes(b"half")
    age(tmp_old, 7200)
    (api.root / "notes.txt").write_text("not created by the store (TEST)")
    recorded = sorted(k for k, _ in rows(api))

    report = reconcile(api, grace_s=3600)                           # report only
    assert report["applied"] is False and report["database_compared"] is True and report["rows"] == len(recorded)
    assert {o["storage_key"]: o["removable"] for o in report["orphans"]} == {young: False, old: True}
    assert {t["name"]: t["removable"] for t in report["temp"]} == {tmp_young.name: False, tmp_old.name: True}
    assert report["foreign"] == ["notes.txt"] and report["missing"] == [] and report["corrupt"] == [] and report["clean"] is True
    assert report["removed"] == [] and (api.root / old).exists() and tmp_old.exists()

    report = reconcile(api, grace_s=3600, apply=True)
    assert sorted(report["removed"]) == sorted([old, tmp_old.name])
    assert (api.root / young).exists() and tmp_young.exists() and (api.root / "notes.txt").exists()
    assert all((api.root / k).exists() for k in recorded)           # nothing a row refers to was touched
    assert sorted(reconcile(api, grace_s=0, apply=True)["removed"]) == sorted([tmp_young.name, young])
    assert sorted(entries(api)) == sorted(recorded + ["notes.txt"])
    final = reconcile(api, grace_s=0, apply=True)
    assert final["orphans"] == [] and final["temp"] == [] and final["removed"] == [] and final["clean"] is True


def test_h09_missing_and_corrupt_objects_are_reported_loudly_never_repaired_and_a_read_never_returns_wrong_bytes(api, scene, capsys):
    w, cred = scene
    r = submit(api, w, cred, three())
    assert r.status_code == 201
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)
    files = {f["category"]: f for f in api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(OWNER)).json()["inspections"][0]["files"]}
    key = lambda cat: api.ops.scalar("SELECT storage_key FROM evidence_file WHERE file_uid = CAST(:f AS uuid)", f=files[cat]["file_uid"])  # noqa: E731
    gone, flipped, resized = key("site_photo"), key("inspection_report"), key("measurement_record")
    (api.root / gone).unlink()
    data = bytearray((api.root / flipped).read_bytes())
    data[-3] ^= 0x01                                                # same size, one bit
    (api.root / flipped).write_bytes(bytes(data))
    (api.root / resized).write_bytes((api.root / resized).read_bytes() + b"x")

    report = reconcile(api, grace_s=0, apply=True)
    assert [m["storage_key"] for m in report["missing"]] == [gone]
    assert {c["storage_key"] for c in report["corrupt"]} == {flipped, resized} and report["clean"] is False
    assert report["removed"] == [] and (api.root / flipped).read_bytes() == bytes(data)       # --apply never touches evidence
    assert {c["storage_key"] for c in reconcile(api, verify_hashes=False)["corrupt"]} == {resized}   # sizes only: the bit flip needs the hash

    for cat in ("site_photo", "inspection_report", "measurement_record"):
        d = api.client.get(files[cat]["href"], headers=api.h(OWNER))
        assert err(d) == (500, "evidence_integrity_failure"), cat
        assert b"SYNTHETIC" not in d.content and b"point," not in d.content
    # the command line: exit code 2, the findings named
    env = {"TWIN_ENV": "development", "TWIN_EVIDENCE_ROOT": str(api.root), "TWIN_MIGRATION_DATABASE_URL": api.ops.db.url(api.ops.db.model.migrator)}
    assert CLI.main(["reconcile", "--json"], env=env) == 2
    out = json.loads(capsys.readouterr().out)
    assert len(out["missing"]) == 1 and len(out["corrupt"]) == 2 and out["applied"] is False
    assert CLI.main(["reconcile"], env=env) == 2
    text = capsys.readouterr().out
    assert "MISSING" in text and "CORRUPT" in text and gone in text
    assert CLI.main(["reconcile", "--store-only"], env=env) == 0     # without the rows nothing is known to be missing
    capsys.readouterr()
    assert CLI.main(["reconcile", "--store-only", "--apply"], env=env) == 3
    assert CLI.main(["reconcile"], env={**env, "TWIN_EVIDENCE_ROOT": ""}) == 3
    assert CLI.main(["reconcile"], env={**env, "TWIN_EVIDENCE_ROOT": str(api.root / "absent")}) == 3


def test_h09_the_command_line_reconciles_a_clean_store_and_removes_only_old_orphans(api, scene, capsys):
    w, cred = scene
    assert submit(api, w, cred, three()).status_code == 201
    store = ST.EvidenceStore(api.root)
    old = store.put(b"an orphan from last week (TEST)")
    age(api.root / old, 8 * 86400)
    env = {"TWIN_ENV": "development", "TWIN_EVIDENCE_ROOT": str(api.root), "TWIN_MIGRATION_DATABASE_URL": api.ops.db.url(api.ops.db.model.migrator)}
    assert CLI.main(["reconcile"], env=env) == 0 and (api.root / old).exists()
    assert "orphans 1 (removable 1)" in capsys.readouterr().out
    assert CLI.main(["reconcile", "--apply", "--json"], env=env) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == [old]
    in_step(api)
    # as a real process, the way an operator runs it
    proc = subprocess.run([sys.executable, "-m", "PE.twin.inspection", "reconcile", "--json"], cwd=REPO_PARENT, env={**os.environ, **env},
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["clean"] is True


KILL_SCRIPT = r"""
import os, sys
from pathlib import Path
from PE.twin.inspection import store as ST
root, boundary = Path(sys.argv[1]), sys.argv[2]
store = ST.EvidenceStore(root)
store.put(b"first object of the submission (TEST)")
if boundary == "mid_write":
    real = os.fsync
    ST.os.fsync = lambda fd: os._exit(9)            # killed after the bytes were written, before the object has its name
elif boundary == "before_link":
    ST.os.link = lambda a, b: os._exit(9)
elif boundary == "after_store":
    store.put(b"second object (TEST)")
    os._exit(9)                                     # killed between the store and the database
store.put(b"second object (TEST)")
"""


@pytest.mark.parametrize("boundary,objects,temps", [("mid_write", 1, 1), ("before_link", 1, 1), ("after_store", 2, 0)])
def test_h09_a_process_killed_at_each_boundary_leaves_only_what_the_reconciler_finds_and_removes(api, scene, boundary, objects, temps):
    before = entries(api)
    proc = subprocess.run([sys.executable, "-c", KILL_SCRIPT, str(api.root), boundary], cwd=REPO_PARENT, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 9, proc.stderr
    left = sorted(set(entries(api)) - set(before))
    assert len([n for n in left if ST.EvidenceStore.is_key(n)]) == objects and len([n for n in left if n.endswith(ST.TEMP_SUFFIX)]) == temps
    report = reconcile(api, grace_s=3600)
    assert len(report["orphans"]) == objects and len(report["temp"]) == temps and report["clean"] is True
    assert reconcile(api, grace_s=3600, apply=True)["removed"] == []                # inside the grace period: kept
    for name in left:
        age(api.root / name, 4000)
    assert sorted(reconcile(api, grace_s=3600, apply=True)["removed"]) == left
    in_step(api)


def test_h09_a_real_kernel_refused_write_leaves_nothing_half_written(tmp_path):
    """RLIMIT_FSIZE makes the KERNEL cut the second object's write short (EFBIG after a partial write) — no mock."""
    script = r"""
import resource, signal, sys
from pathlib import Path
from PE.twin.inspection import store as ST
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (8192, 8192))
store = ST.EvidenceStore(Path(sys.argv[1]))
store.put(b"a" * 4096)
try:
    store.put(b"b" * 20000)
except ST.StoreUnavailable as exc:
    print(exc.reason)
    sys.exit(0)
sys.exit(1)
"""
    root = tmp_path / "evidence"
    root.mkdir(mode=0o700)
    proc = subprocess.run([sys.executable, "-c", script, str(root)], cwd=REPO_PARENT, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout.strip() == "storage_full", (proc.stdout, proc.stderr)
    left = [p for p in root.iterdir() if p.name != ST.LOCK_DIR]
    assert len(left) == 1 and left[0].read_bytes() == b"a" * 4096 and stat.S_IMODE(left[0].stat().st_mode) == 0o600


# ---- H09: the store itself ------------------------------------------------------------------------------------------------------
def test_h09_objects_are_private_durable_idempotent_per_key_and_never_overwritten(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir(mode=0o755)
    store = ST.EvidenceStore(root)
    assert any("0755" in p for p in store.problems())
    assert store.secure() is True and store.problems() == [] and stat.S_IMODE(root.stat().st_mode) == 0o700
    synced = []
    real_fsync = os.fsync
    monkeypatch.setattr(ST.os, "fsync", lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real_fsync(fd))[1])
    key = str(uuid.uuid4())
    assert store.store(b"evidence (TEST)", key) is True
    assert synced == [False, True]                                  # the file, then the directory
    assert stat.S_IMODE((root / key).stat().st_mode) == 0o600
    assert store.store(b"evidence (TEST)", key) is False            # the same bytes again: already there
    with pytest.raises(ST.StoreUnavailable) as e:
        store.store(b"other bytes (TEST)", key)                     # other bytes under the key: refused, nothing changed
    assert e.value.reason == "key_conflict" and (root / key).read_bytes() == b"evidence (TEST)"
    assert sorted(p.name for p in root.iterdir()) == [key]          # no temporary file from any of the three
    assert store.get(key, F.sha256(b"evidence (TEST)")) == b"evidence (TEST)"
    with pytest.raises(ST.IntegrityError):
        store.get(key, "0" * 64)
    with pytest.raises(ST.IntegrityError):
        store.get(str(uuid.uuid4()), "0" * 64)
    for bad in ("../../etc/passwd", "x", "", key + "/..", "..", key.upper() + "/"):
        with pytest.raises(ValueError):
            store.store(b"x", bad)
    store.discard(key), store.discard(key)
    assert list(root.iterdir()) == []
    link = tmp_path / "link"
    link.symlink_to(root)
    assert ST.EvidenceStore(link).problems() == ["the evidence root is not a directory (a symbolic link is not accepted)"]


def test_h09_the_submission_lock_excludes_across_processes(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir(mode=0o700)
    script = r"""
import sys, time
from pathlib import Path
from PE.twin.inspection import store as ST
store = ST.EvidenceStore(Path(sys.argv[1]))
marker = Path(sys.argv[1]) / "inside"
for _ in range(40):
    with store.hold("the same submission"):
        if marker.exists():
            print("OVERLAP"); sys.exit(1)
        marker.write_text(sys.argv[2])
        time.sleep(0.002)
        marker.unlink()
print("ok")
"""
    procs = [subprocess.Popen([sys.executable, "-c", script, str(root), str(i)], cwd=REPO_PARENT, stdout=subprocess.PIPE, text=True) for i in range(6)]
    assert [(p.wait(120), p.stdout.read().strip()) for p in procs] == [(0, "ok")] * 6
    assert stat.S_IMODE((root / ST.LOCK_DIR).stat().st_mode) == 0o700


# ---- H09: the root at start-up and at request time ----------------------------------------------------------------------------
def fake_app(root, *, production: bool, mode: int | None = None):
    if mode is not None:
        os.chmod(root, mode)
    settings = types.SimpleNamespace(production=production, contributions_per_minute=10, decisions_per_minute=30,
                                     jwt_public_key="", jwt_algorithm="RS256")
    app = FastAPI()
    API.register(app, settings, env={"TWIN_EVIDENCE_ROOT": str(root)}, reading=None, review_engine=None, rid=lambda r: "rid",
                 audit_fields=lambda r: {}, json_response=lambda body, status_code=200: body)
    return app


def test_h09_a_production_instance_refuses_a_root_other_accounts_can_reach_and_development_tightens_it(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    for mode in (0o755, 0o750, 0o707, 0o701):
        with pytest.raises(twin_db.ConfigurationError) as e:
            fake_app(root, production=True, mode=mode)
        assert "TWIN_EVIDENCE_ROOT" in str(e.value) and "0700" in str(e.value)
        assert stat.S_IMODE(root.stat().st_mode) == mode            # production does not quietly change it
    fake_app(root, production=True, mode=0o700)
    fake_app(root, production=False, mode=0o755)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_h09_the_api_made_its_root_private_and_its_objects_are_0600(api, scene):
    w, cred = scene
    assert submit(api, w, cred, three()).status_code == 201
    assert stat.S_IMODE(api.root.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in api.root.iterdir() if p.name != ST.LOCK_DIR} == {0o600}
    assert reconcile(api)["permissions"] == []
    os.chmod(api.root / entries(api)[0], 0o644)
    assert len(reconcile(api)["permissions"]) == 1


def test_h09_a_missing_read_only_or_full_root_is_a_controlled_503_with_nothing_half_written_and_readiness_says_so(api, scene, monkeypatch):
    w, cred = scene
    before = entries(api)
    ready = lambda: (lambda r: (r.status_code, r.json()["checks"]["evidence_store"]["state"]))(api.client.get("/readyz/evidence"))  # noqa: E731
    wait = lambda: time.sleep(API.READY_CACHE_S + 0.1)  # noqa: E731
    assert ready() == (200, "ok")
    # read-only (the directory cannot be written)
    if os.geteuid() != 0:
        os.chmod(api.root, 0o500)
        try:
            assert err(submit(api, w, cred, three())) == (503, "evidence_store_unavailable")
            wait()
            assert ready() == (503, "not_writable")
        finally:
            os.chmod(api.root, 0o700)
        assert entries(api) == before
    # full (the file system reports no space)
    real = os.statvfs
    monkeypatch.setattr(ST.os, "statvfs", lambda p: types.SimpleNamespace(f_flag=0, f_bavail=1, f_frsize=4096))
    wait()
    assert ready() == (503, "storage_full")
    monkeypatch.setattr(ST.os, "statvfs", lambda p: types.SimpleNamespace(f_flag=os.ST_RDONLY, f_bavail=real(p).f_bavail, f_frsize=4096))
    wait()
    assert ready() == (503, "read_only")
    monkeypatch.undo()
    # missing
    moved = api.root.with_name("moved")
    api.root.rename(moved)
    try:
        r = submit(api, w, cred, three())
        assert err(r) == (503, "evidence_store_unavailable")
        some = api.ops.scalar("SELECT file_uid::text FROM evidence_file LIMIT 1")
        assert err(api.client.get(f"/v1/evidence/{some}", headers=api.h(INSPECTOR))) == (503, "evidence_store_unavailable")
        wait()
        assert ready()[0] == 503
        assert not api.root.exists()                                # the API did not create a root of its own
    finally:
        moved.rename(api.root)
    wait()
    assert ready() == (200, "ok")
    assert submit(api, w, cred, three()).status_code == 201
    assert inspections(api) == 1
    in_step(api)


def test_a_client_that_disconnects_mid_request_leaves_a_whole_inspection_or_nothing(api, scene, monkeypatch):
    """The request task is cancelled while the worker thread is storing: the thread finishes its protocol."""
    import anyio
    w, cred = scene
    before = entries(api)
    real = ST.EvidenceStore.store
    reached = threading.Event()

    def slow(self, data, key):
        reached.set()
        time.sleep(0.4)
        return real(self, data, key)
    monkeypatch.setattr(ST.EvidenceStore, "store", slow)
    body = json.dumps({"wsp_id": w, "credential_uid": cred, "idempotency_key": "insp-" + uuid.uuid4().hex, "inspected_on": str(S.TODAY),
                       "method": "visual_external", "findings": "Hairline cracking at the north-east corner (TEST FIXTURE).",
                       "scope": "external walls (TEST)", "files": three()}).encode()
    headers = [(k.lower().encode(), v.encode()) for k, v in {**api.h(INSPECTOR), "content-type": "application/json",
                                                              "content-length": str(len(body)), "host": "testserver"}.items()]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": "/v1/inspections", "raw_path": b"/v1/inspections",
             "query_string": b"", "headers": headers, "client": ("127.0.0.1", 50000), "server": ("testserver", 80), "scheme": "http", "root_path": ""}

    async def drive():
        sent = {"body": False}

        async def receive():
            if not sent["body"]:
                sent["body"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await anyio.sleep(3600)

        async def send(message):
            pass
        with anyio.move_on_after(30) as cancel:
            async with anyio.create_task_group() as tg:
                tg.start_soon(api.app, scope, receive, send)
                while not reached.is_set():
                    await anyio.sleep(0.01)
                tg.cancel_scope.cancel()                            # the client went away: the server cancels the request
        assert not cancel.cancelled_caught
    anyio.run(drive)
    deadline = time.time() + 20
    while time.time() < deadline and not (inspections(api) == 1 and len(entries(api)) == len(before) + 3):
        time.sleep(0.1)
    monkeypatch.undo()
    assert inspections(api) in (0, 1)
    assert len(entries(api)) == len(before) + 3 * inspections(api)
    in_step(api)
