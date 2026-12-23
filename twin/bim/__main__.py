"""Operator commands of the BIM pipeline (H16).

    python -m PE.twin.bim reconcile [--apply] [--grace-s 900] [--root DIR] [--no-database]
        Compare the BIM root (TWIN_BIM_ROOT) with the committed rows of bim_product (TWIN_MIGRATION_DATABASE_URL; one
        READ ONLY transaction) — twin/bim/recovery.py. Without --apply nothing is changed. Exit 0: clean; 1: findings
        (a committed product without a valid directory, an orphan that --apply would remove, an undecided directory);
        2: the command could not run.

    python -m PE.twin.bim sandbox-probe [--mode required|preferred]
        Start one BIM worker exactly as the API does and print (JSON) the sandbox it established and what it can
        reach from inside (uid, capabilities, visible processes, readable / writable paths, network) — the measurement
        recorded in twin/bim/SECURITY.md. Exit 1 when the mode is `required` and the sandbox is incomplete.

    python -m PE.twin.bim limits
        The limits, the admission settings and the budget this environment resolves to (JSON); exit 2 on a setting
        the API would refuse at start-up.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _reconcile(args) -> int:
    from . import recovery
    root = Path(args.root or os.environ.get("TWIN_BIM_ROOT") or "")
    if not str(root) or not root.is_dir():
        print("TWIN_BIM_ROOT (or --root) does not name a directory", file=sys.stderr)
        return 2
    committed = None
    if not args.no_database:
        from PE.twin import db as twin_db
        try:
            engine = twin_db.migration_engine()
            try:
                committed = recovery.committed_rows(engine)
            finally:
                engine.dispose()
        except Exception as exc:                                    # noqa: BLE001 — reported, never guessed around
            print(f"the database could not be read ({type(exc).__name__}): nothing was decided or changed", file=sys.stderr)
            return 2
    report = recovery.reconcile(root, committed, apply=args.apply, grace_s=args.grace_s, stale_after_s=args.stale_after_s)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0 if report["clean"] else 1


def _probe(args) -> int:
    from . import MAX_BYTES, sandbox, worker
    mode = args.mode or sandbox.mode_from_env(os.environ, production=os.environ.get("TWIN_ENV", "").strip().lower() == "production")
    limits = worker.Limits.from_env(os.environ)
    spec = {"read": [p for p in (os.environ.get("TWIN_JWT_PUBLIC_KEY_PATH"), os.environ.get("PGPASSFILE")) if p],
            "write": [p for p in (os.environ.get("TWIN_BIM_ROOT"),) if p], "signal": os.getpid()}
    try:
        res = worker.run(b"ISO-10303-21;", max_bytes=MAX_BYTES, limits=limits, sandbox_mode=mode,
                         hook={"stage": "intake", "action": "probe", "probe": spec})
    except sandbox.SandboxError as exc:
        print(json.dumps({"mode": mode, "error": str(exc)}, indent=1))
        return 1
    print(json.dumps({"mode": mode, "sandbox": res.sandbox, "inside_the_worker": (res.facts or {}).get("_test_probe")},
                     indent=1, sort_keys=True))
    return 0 if (mode != "required" or sandbox.is_complete(res.sandbox or {})) else 1


def _limits(args) -> int:
    from . import MAX_BYTES, admission, sandbox, worker
    try:
        production = os.environ.get("TWIN_ENV", "").strip().lower() == "production"
        limits = worker.Limits.from_env(os.environ)
        adm = admission.Settings.from_env(os.environ, limits, production=production, max_bytes=MAX_BYTES)
        mode = sandbox.mode_from_env(os.environ, production=production)
    except (ValueError, sandbox.SandboxError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps({"limits": limits.describe(), "admission": adm.describe(), "sandbox_mode": mode}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.bim", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("reconcile")
    r.add_argument("--apply", action="store_true")
    r.add_argument("--grace-s", type=float, default=900.0)
    r.add_argument("--stale-after-s", type=float, default=300.0)
    r.add_argument("--root")
    r.add_argument("--no-database", action="store_true")
    r.set_defaults(fn=_reconcile)
    p = sub.add_parser("sandbox-probe")
    p.add_argument("--mode", choices=("required", "preferred"))
    p.set_defaults(fn=_probe)
    lim = sub.add_parser("limits")
    lim.set_defaults(fn=_limits)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
