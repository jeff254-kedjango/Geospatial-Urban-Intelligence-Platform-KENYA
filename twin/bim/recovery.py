"""H16 (BIM-H11): the product directory and its database row cannot be written atomically — this is the protocol that
makes every interruption RECOVERABLE without ever deleting a directory a committed row refers to.

On disk, under the BIM root:

    <product_uid>/                      a published product (tileset.json, shell.glb, [interior.glb], bim-manifest.json)
    .pe-bim/pending/<product_uid>       the marker of a job in flight: created (fsynced) BEFORE anything else of the
                                        job, exclusively flock-ed by the API process for as long as the job lives
    .pe-bim/work/<product_uid>/         the job's private work directory (spooled upload, staging, worker diagnostics)
    .pe-bim/admission/                  admission.py's lock files

The order of one accepted upload (twin/api/condition.py `_ingest`):

    1  marker created + locked          2  pipeline (worker) -> staged product
    3  staged directory renamed to <product_uid>/  (atomic)      4  twin_bim_record commits the row
    5  marker removed, work directory removed

What an interruption leaves, and what `reconcile` does with it:

    after 1 / 2   a marker, a work directory, no product       -> both removed (stale: the lock is free)
    after 3       a marker, a product directory, NO row         -> an ORPHAN: removed once it is older than the grace
                                                                  period and no live job holds its marker
    after 4       a marker, a product directory AND its row     -> committed: only the marker is removed
    row, no / damaged directory (operator error, disk fault)    -> reported loudly (exit status 1); NEVER "repaired"
                                                                  by touching the row; the API refuses to serve a
                                                                  file whose checksum differs (condition.py bim_tile)

THE API NEVER DELETES A DIRECTORY AFTER AN AMBIGUOUS COMMIT. When twin_bim_record raises anything but the database's
own refusal, the API asks again on a fresh transaction (the function answers `replay` for a product it already
recorded); only an answer naming this very product_uid counts as "committed". If no answer can be had, the directory
and its marker are kept and the caller is told to retry (503): this reconciler decides, with the database.

Who can decide: `bim_product` is readable by no API credential (C3), so the API's start-up pass (`startup`) only does
what needs no database — it removes the work directories and markers of dead jobs and REPORTS undecided directories.
The full pass is the operator's:

    python -m PE.twin.bim reconcile [--apply] [--grace-s 900]       (TWIN_BIM_ROOT, TWIN_MIGRATION_DATABASE_URL;
                                                                      read-only transaction; exit 0 clean, 1 findings)
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

from .admission import STATE_DIR, state_dir

logger = logging.getLogger("twin.bim")
_UID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
GRACE_S = 900.0                       # an orphan younger than this is never removed (the longest job is ~2 minutes)


def pending_dir(root: Path) -> Path:
    return state_dir(root) / "pending"


def work_root(root: Path) -> Path:
    return state_dir(root) / "work"


def prepare(root: Path) -> None:
    for d in (pending_dir(root), work_root(root)):
        d.mkdir(parents=True, exist_ok=True)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Job:
    """One upload in flight: its marker (locked while this object lives) and its work directory."""

    def __init__(self, root: Path, product_uid: str, request_id: str = ""):
        if not _UID.match(product_uid):
            raise ValueError("product_uid is not a UUID")
        self.root, self.product_uid = Path(root), product_uid
        prepare(self.root)
        self.marker = pending_dir(self.root) / product_uid
        self.work = work_root(self.root) / product_uid
        self.out_dir = self.root / product_uid
        self.upload = self.work / "upload.bin"
        self.keep_marker = False
        self._fd = os.open(self.marker, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
        fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(self._fd, json.dumps({"product_uid": product_uid, "pid": os.getpid(), "created": time.time(),
                                       "request_id": str(request_id)[:100]}).encode())
        os.fsync(self._fd)
        _fsync_dir(self.marker.parent)
        self.work.mkdir()

    def close(self) -> None:
        """Every ordinary path: the work directory goes; the marker goes unless the outcome is undecided."""
        shutil.rmtree(self.work, ignore_errors=True)
        if not self.keep_marker:
            try:
                self.marker.unlink()
            except OSError:
                pass
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


def _in_flight(marker: Path) -> bool:
    """A live job holds an exclusive flock on its marker; the kernel drops it when the process ends."""
    try:
        fd = os.open(marker, os.O_RDWR | os.O_CLOEXEC)          # never creates: a marker that is gone is not in flight
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def _age_s(path: Path, now: float) -> float:
    try:
        return max(0.0, now - path.stat().st_mtime)
    except OSError:
        return 0.0


def scan(root: Path) -> dict:
    root = Path(root)
    products, unknown = [], []
    for p in sorted(root.iterdir()):
        if p.name == STATE_DIR:
            continue
        (products if p.is_dir() and not p.is_symlink() and _UID.match(p.name) else unknown).append(p.name)
    pending = sorted(p.name for p in pending_dir(root).iterdir()) if pending_dir(root).is_dir() else []
    work = sorted(p.name for p in work_root(root).iterdir()) if work_root(root).is_dir() else []
    return {"products": products, "unknown": unknown, "pending": pending, "work": work}


def startup(root: Path, *, stale_after_s: float) -> dict:
    """The API's start-up pass (no database): remove what dead jobs left in the state directory, report the rest."""
    return reconcile(root, None, apply=True, grace_s=GRACE_S, stale_after_s=stale_after_s)


def reconcile(root: Path, committed: dict | None, *, apply: bool, grace_s: float = GRACE_S, stale_after_s: float = 0.0,
              verify=None, now: float | None = None) -> dict:
    """Compare the BIM root with the committed rows. `committed`: {storage_key: {"product_uid", "manifest_sha256"}} of
    every ACCEPTED row — or None when the database cannot be asked (then nothing that needs it is decided).
    `verify(path) -> {"ok", "problems"}` re-validates a committed directory (product.verify_product by default)."""
    root = Path(root)
    now = time.time() if now is None else now
    found = scan(root)
    report = {"root": str(root), "apply": bool(apply), "database": committed is not None, "grace_s": grace_s,
              "products_on_disk": len(found["products"]), "committed_rows": None if committed is None else len(committed),
              "ok": [], "orphans": [], "missing": [], "invalid": [], "undecided": [], "stale_work": [], "markers": [],
              "unknown_entries": found["unknown"]}
    pending = set(found["pending"])
    in_flight = {uid for uid in pending if _in_flight(pending_dir(root) / uid)}

    # 1. work directories of dead jobs
    for uid in found["work"]:
        path = work_root(root) / uid
        if uid in in_flight:
            continue
        age = _age_s(path, now)
        entry = {"work": uid, "age_s": round(age, 1), "action": "kept (younger than the pipeline budget)"}
        if age >= stale_after_s:
            entry["action"] = "removed" if apply else "would remove"
            if apply:
                shutil.rmtree(path, ignore_errors=True)
        report["stale_work"].append(entry)

    # 2. product directories against the rows
    for uid in found["products"]:
        path = root / uid
        if committed is None:
            if uid in pending:
                report["undecided"].append({"product_uid": uid, "in_flight": uid in in_flight,
                                            "note": "published with its marker still present: committed or orphan — "
                                                    "run `python -m PE.twin.bim reconcile` with the database"})
            continue
        row = committed.get(uid)
        if row is None:
            age = _age_s(path, now)
            entry = {"product_uid": uid, "age_s": round(age, 1), "in_flight": uid in in_flight}
            if uid in in_flight:
                entry["action"] = "kept (a live job holds it)"
            elif age < grace_s:
                entry["action"] = f"kept (younger than the grace period of {grace_s:g} s)"
            elif apply:
                shutil.rmtree(path, ignore_errors=True)
                _unlink(pending_dir(root) / uid)
                pending.discard(uid)
                entry["action"] = "removed"
            else:
                entry["action"] = "would remove"
            report["orphans"].append(entry)
            continue
        verdict = (verify or _verify)(path)
        problems = list(verdict.get("problems") or [])
        if row.get("manifest_sha256") and verdict.get("manifest_sha256") not in (None, row["manifest_sha256"]):
            problems.append("bim-manifest.json is not the manifest the row recorded")
        if problems or not verdict.get("ok"):
            report["invalid"].append({"product_uid": uid, "problems": problems[:20],
                                      "action": "REPORTED — the row is never changed; restore the directory from backup"})
        else:
            report["ok"].append(uid)
            if uid in pending and uid not in in_flight:
                report["markers"].append({"marker": uid, "action": "cleared (committed)" if apply else "would clear (committed)"})
                if apply:
                    _unlink(pending_dir(root) / uid)
                pending.discard(uid)
    if committed is not None:
        on_disk = set(found["products"])
        for key, row in sorted(committed.items()):
            if key not in on_disk:
                report["missing"].append({"product_uid": row.get("product_uid", key), "storage_key": key,
                                          "action": "REPORTED — a committed product has no directory; restore it from "
                                                    "backup (the row is never changed)"})

    # 3. markers without a product directory, of dead jobs (never one younger than the stale age: a job that is just
    #    starting has created its marker and is about to lock it)
    for uid in sorted(pending - in_flight):
        if not (root / uid).exists() and _age_s(pending_dir(root) / uid, now) >= stale_after_s:
            report["markers"].append({"marker": uid, "action": "cleared (no product was published)" if apply
                                      else "would clear (no product was published)"})
            if apply:
                _unlink(pending_dir(root) / uid)
    report["in_flight"] = sorted(in_flight)
    report["clean"] = not (report["missing"] or report["invalid"] or report["undecided"]
                           or any(o["action"] == "would remove" for o in report["orphans"]))
    if report["missing"] or report["invalid"]:
        logger.error("twin.bim.reconcile committed products without a valid directory: missing=%d invalid=%d",
                     len(report["missing"]), len(report["invalid"]))
    if report["undecided"]:
        logger.warning("twin.bim.reconcile undecided product directories (marker present, database not asked): %d",
                       len(report["undecided"]))
    return report


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _verify(path: Path) -> dict:
    import hashlib
    from .product import MANIFEST_NAME, verify_product
    out = dict(verify_product(path))
    try:
        out["manifest_sha256"] = hashlib.sha256((path / MANIFEST_NAME).read_bytes()).hexdigest()
    except OSError:
        out["manifest_sha256"] = None
    return out


def committed_rows(engine) -> dict:
    """Every accepted row's storage key, read in a READ ONLY transaction (the operator's credential)."""
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        rows = conn.exec_driver_sql("SELECT storage_key, product_uid::text, product_manifest_sha256 FROM bim_product "
                                    "WHERE status = 'accepted' AND storage_key IS NOT NULL").fetchall()
        conn.rollback()
    return {r[0]: {"product_uid": r[1], "manifest_sha256": r[2]} for r in rows}
