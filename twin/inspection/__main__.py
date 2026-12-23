"""python -m PE.twin.inspection reconcile [--apply] [--grace-s N] [--no-hash] [--json] [--store-only]

The evidence-store reconciler (PE.twin.inspection.reconcile; OPERATIONS.md). Exit codes: 0 nothing missing or corrupt;
2 evidence is MISSING or CORRUPT (never repaired here); 3 the store or the database could not be read."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import reconcile as R
from .store import EvidenceStore


def main(argv=None, env=None) -> int:
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(prog="python -m PE.twin.inspection", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    rc = sub.add_parser("reconcile", help="compare the evidence store with the evidence_file rows")
    rc.add_argument("--apply", action="store_true", help="remove orphans and temporary files older than the grace period")
    rc.add_argument("--grace-s", type=int, default=None, help="grace period in seconds (default TWIN_EVIDENCE_ORPHAN_GRACE_S or 86400; minimum 300)")
    rc.add_argument("--no-hash", action="store_true", help="compare sizes only (do not re-read every object)")
    rc.add_argument("--store-only", action="store_true", help="do not read the database: permissions, temporary and foreign files only")
    rc.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = ap.parse_args(argv)

    root = (env.get("TWIN_EVIDENCE_ROOT") or "").strip()
    if not root:
        print("TWIN_EVIDENCE_ROOT is not set", file=sys.stderr)
        return 3
    store = EvidenceStore(Path(root))
    grace = R.grace_seconds(env) if args.grace_s is None else max(R.MIN_GRACE_S, args.grace_s)
    engine = None
    try:
        if args.store_only:
            if args.apply:
                print("--apply needs the database: without the rows nothing is known to be an orphan", file=sys.stderr)
                return 3
            report = R.store_report(store, grace_s=grace)
        else:
            from PE.twin import db as twin_db
            engine = twin_db.migration_engine(env=env)
            report = R.reconcile(store, rows_reader=lambda: R.rows_from_database(engine), apply=args.apply, grace_s=grace,
                                 verify_hashes=not args.no_hash)
    except Exception as exc:                               # configuration, connection, an unreadable root
        print(f"reconcile could not run: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    finally:
        if engine is not None:
            engine.dispose()
    print(json.dumps(report, indent=2, sort_keys=True) if args.json else R.summary(report))
    if not args.json:
        for kind in ("missing", "corrupt"):
            for item in report[kind]:
                print(f"  {kind.upper()}: {item}")
        for item in report["permissions"]:
            print(f"  PERMISSIONS: {item}")
    if not store.root.is_dir():
        return 3
    return 0 if report["clean"] else 2


if __name__ == "__main__":
    sys.exit(main())
