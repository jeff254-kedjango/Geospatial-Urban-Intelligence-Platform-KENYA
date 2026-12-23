"""The reconciler of the evidence store: what the object store holds against what the database recorded.

    python -m PE.twin.inspection reconcile [--apply] [--grace-s N] [--no-hash] [--json]

The store and the database cannot be changed in one transaction. The API writes the objects first and the rows after
(a row never exists before its object), never deletes an object a committed row may refer to, and leaves everything it
is not CERTAIN about to this program. It reports — and, with --apply, repairs only what is safe to repair:

  orphan          an object no evidence_file row refers to (an upload whose transaction did not commit, a process killed
                  between the store and the database). REMOVED with --apply only when it is older than the grace period
                  (TWIN_EVIDENCE_ORPHAN_GRACE_S, default 24 h — far longer than any request or commit in flight);
                  a younger one is reported and left.
  temp            a temporary file of an interrupted write (never an object). Removed with --apply past the grace period.
  missing         a row whose object is not in the store. NEVER repaired here: reported, exit code 2. A read of such a
                  file answers evidence_integrity_failure. This is what a restore of the database without (or with an
                  older copy of) the store looks like.
  corrupt         a row whose object's bytes no longer match the recorded SHA-256 (or its size). NEVER touched: reported,
                  exit code 2. A read answers evidence_integrity_failure — never the wrong bytes.
  foreign         anything else in the root (not created by the store). Reported, never touched.
  permissions     the root is not 0700 / an object is not 0600 / not owned by this account. Reported.

ORDER (why a concurrent upload is never mistaken): the directory is listed FIRST, the rows are read AFTER. An object
written before the listing whose row committed before the read is matched; one whose row has not committed yet is an
orphan YOUNGER than the grace period — reported, kept. A row read here always had its object written before it
committed, so "missing" is never a race.

The rows are read with the MIGRATION credential (TWIN_MIGRATION_DATABASE_URL; twin_owner) in a READ ONLY transaction:
no runtime credential may read evidence_file (twin 0029). The API process does not hold that credential, so at
start-up it runs the store-only half (store_report: permissions, temporary files, foreign entries, counts)."""
from __future__ import annotations

import os
import stat
import time
from typing import Iterable, Optional

from . import files as F
from .store import EvidenceStore

DEFAULT_GRACE_S = 24 * 3600
MIN_GRACE_S = 300


def grace_seconds(env) -> int:
    try:
        return max(MIN_GRACE_S, int((env.get("TWIN_EVIDENCE_ORPHAN_GRACE_S") or str(DEFAULT_GRACE_S)).strip()))
    except ValueError:
        return DEFAULT_GRACE_S


def rows_from_database(engine) -> list[dict]:
    """Every evidence_file row: storage_key, sha256, bytes, file_uid — one READ ONLY snapshot."""
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        got = conn.exec_driver_sql("SELECT storage_key, sha256, bytes, file_uid::text FROM evidence_file").fetchall()
        conn.rollback()
    return [{"storage_key": r[0], "sha256": r[1], "bytes": int(r[2]), "file_uid": r[3]} for r in got]


def store_report(store: EvidenceStore, *, grace_s: int = DEFAULT_GRACE_S, now: Optional[float] = None) -> dict:
    """The half that needs no database: permissions, temporary and foreign entries, object count. Changes nothing."""
    return reconcile(store, None, grace_s=grace_s, now=now)


def reconcile(store: EvidenceStore, rows: Optional[Iterable[dict]] = None, *, rows_reader=None, apply: bool = False,
              grace_s: int = DEFAULT_GRACE_S, verify_hashes: bool = True, now: Optional[float] = None) -> dict:
    """Compare and (apply=True) remove orphans and temporary files older than `grace_s`. `rows` (or `rows_reader`, called
    AFTER the directory was listed) = the evidence_file rows; neither = the store-only report (nothing is an orphan
    because nothing is known). Returns the report; report["clean"] is False when evidence is missing or corrupt."""
    now = time.time() if now is None else now
    grace_s = max(0, int(grace_s))
    report = {"root": str(store.root), "applied": bool(apply), "grace_s": grace_s, "database_compared": False,
              "objects": 0, "rows": None, "permissions": list(store.problems()), "orphans": [], "temp": [], "foreign": [],
              "missing": [], "corrupt": [], "removed": [], "errors": []}
    if report["permissions"] and not store.root.is_dir():
        report["clean"] = False
        return report
    listed: dict[str, os.stat_result] = {}
    temps: dict[str, os.stat_result] = {}
    uid = os.geteuid()
    for kind, name, st in store.entries():                 # 1. the directory, FIRST
        if kind == "object":
            listed[name] = st
            if stat.S_IMODE(st.st_mode) & 0o077 or st.st_uid != uid:
                report["permissions"].append(f"object {name}: mode {stat.S_IMODE(st.st_mode):04o}, owner {st.st_uid} (0600, this account)")
        elif kind == "temp":
            temps[name] = st
        else:
            report["foreign"].append(name)
    report["objects"] = len(listed)
    if rows is None and rows_reader is not None:
        rows = rows_reader()                               # 2. the rows, AFTER
    known: Optional[dict[str, dict]] = None
    if rows is not None:
        known = {r["storage_key"]: r for r in rows}
        report["database_compared"], report["rows"] = True, len(known)

    for name, st in sorted(temps.items()):
        age = now - st.st_mtime
        entry = {"name": name, "bytes": st.st_size, "age_s": int(age), "removable": age >= grace_s}
        report["temp"].append(entry)
        if apply and entry["removable"]:
            _remove(store, name, report)

    if known is not None:
        for key, st in sorted(listed.items()):
            if key in known:
                continue
            age = now - st.st_mtime
            entry = {"storage_key": key, "bytes": st.st_size, "age_s": int(age), "removable": age >= grace_s}
            report["orphans"].append(entry)
            if apply and entry["removable"]:
                _remove(store, key, report)
        for key, row in sorted(known.items()):
            st = listed.get(key)
            if st is None:
                # written after the listing? a row never precedes its object, so look once more before saying missing
                if not store.exists(key):
                    report["missing"].append({"storage_key": key, "file_uid": row.get("file_uid")})
                    continue
                st = os.lstat(store.root / key)
            why = None
            if st.st_size != row["bytes"]:
                why = f"size {st.st_size} is not the recorded {row['bytes']}"
            elif verify_hashes:
                try:
                    if F.sha256((store.root / key).read_bytes()) != row["sha256"]:
                        why = "the bytes do not match the recorded SHA-256"
                except OSError as exc:
                    why = f"unreadable ({type(exc).__name__})"
            if why:
                report["corrupt"].append({"storage_key": key, "file_uid": row.get("file_uid"), "problem": why})
    report["clean"] = not report["missing"] and not report["corrupt"]
    return report


def _remove(store: EvidenceStore, name: str, report: dict) -> None:
    try:
        os.unlink(store.root / name)
        report["removed"].append(name)
    except FileNotFoundError:
        pass
    except OSError as exc:
        report["errors"].append(f"{name}: {type(exc).__name__}")


def summary(report: dict) -> str:
    return ("evidence store %s: %d objects, %s rows; orphans %d (removable %d), temp %d, missing %d, corrupt %d, foreign %d, "
            "permission findings %d, removed %d" % (
                report["root"], report["objects"], "?" if report["rows"] is None else report["rows"], len(report["orphans"]),
                sum(1 for o in report["orphans"] if o["removable"]), len(report["temp"]), len(report["missing"]),
                len(report["corrupt"]), len(report["foreign"]), len(report["permissions"]), len(report["removed"])))
