"""M17-H17 — continuous database-boundary drift detection (scheduled; docs/product/implementation-plan-m13-m23.md
m17-h; AC-17H-1).

    python -m PE.ops.db.drift inventory                                   # the databases it must cover (role models)
    python -m PE.ops.db.drift baseline --service commerce --url URL --out ops/db/drift-baselines/commerce.json \\
        --reviewed-by "<name>"                                            # a REVIEWED, attributable baseline
    python -m PE.ops.db.drift scan --service commerce --url URL --baseline ops/db/drift-baselines/commerce.json \\
        [--alerts /var/log/pe/db-drift.jsonl]                             # exit 0 clean · 1 drift · 2 could not run

WHAT IT DETECTS (catalog reads only — pg_class, pg_policy, pg_proc, has_table_privilege): row-level security disabled
or no longer forced; a required policy missing or changed; a NEW policy (a permissive one is reported as such); a
SECURITY DEFINER function not in the reviewed baseline, or one whose search_path is no longer pinned; any growth of a
runtime role's privileges beyond the baseline.

THE CREDENTIAL. The scanner needs no privilege at all: PostgreSQL's catalogs are readable by any role. It REFUSES to run
as a credential that could write (superuser, BYPASSRLS, an owner of schema objects, or INSERT / UPDATE / DELETE /
TRUNCATE on any table of the schema): no universal or write-capable credential is created for it. Provision one per
database (the Owner's provisioning step — a session never writes the standing databases):

    CREATE ROLE pe_drift_inspector LOGIN PASSWORD '…';  GRANT CONNECT ON DATABASE <db> TO pe_drift_inspector;

ALERTS: one JSON line per finding (service, database, kind, object, detail, fingerprint, at) appended to --alerts and
logged on `pe.security.drift` (the operational log every service ships). The fingerprint is stable: the same drift
yields the same fingerprint run after run (idempotent; a scheduler can deduplicate). Independent of M18.

A legitimate schema change updates the baseline through `baseline --reviewed-by` (the file is versioned and reviewed
like code — the diff shows exactly what was accepted).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text

from PE.ops.db import privileges as P

log = logging.getLogger("pe.security.drift")
BASELINES = Path(__file__).with_name("drift-baselines")
MODELS = {"commerce": P.COMMERCE, "twin": P.TWIN, "weespas": P.WEESPAS}


class CannotRun(RuntimeError):
    pass


def inventory() -> dict[str, dict]:
    """Every role-modelled database — the scanner's coverage (a new model without a baseline is a finding)."""
    out = {}
    for name in dir(P):
        m = getattr(P, name)
        if isinstance(m, P.RoleModel):
            out[m.service] = {"schema": m.schema, "runtime_roles": list(_runtime(m)),
                              "baseline": str((BASELINES / f"{m.service}.json").relative_to(Path(__file__).parents[2]))}
    return out


def _runtime(m: P.RoleModel) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*m.readwrite, *m.readonly, *m.submitter_roles)))


def _strip(role: str, prefix: str) -> str:
    return role[len(prefix):] if prefix and role.startswith(prefix) else role


def self_check(conn, schema: str) -> None:
    """Refuse a credential that could write anything (the scanner must not hold write authority)."""
    me = conn.execute(text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
    if me.rolsuper or me.rolbypassrls:
        raise CannotRun(f"refused: {me.rolname} is a superuser / BYPASSRLS — use a read-only inspection role")
    owns = conn.execute(text("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                             "WHERE n.nspname = :s AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)"),
                        {"s": schema}).scalar()
    writes = conn.execute(text(
        "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
        "AND c.relkind IN ('r', 'p') AND (has_table_privilege(c.oid, 'INSERT') OR has_table_privilege(c.oid, 'UPDATE') "
        "OR has_table_privilege(c.oid, 'DELETE') OR has_table_privilege(c.oid, 'TRUNCATE'))"), {"s": schema}).scalar()
    if owns or writes:
        raise CannotRun(f"refused: {me.rolname} owns {owns} object(s) / may write {writes} table(s) — the scanner "
                        f"runs only as a role that can write nothing")


def snapshot(conn, model: P.RoleModel, prefix: str = "") -> dict:
    """The security-relevant state of the schema, role names WITHOUT the deployment prefix (comparable everywhere)."""
    s = model.schema
    tables = {r.relname: {"rls": r.relrowsecurity, "forced": r.relforcerowsecurity} for r in conn.execute(text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relkind IN ('r', 'p') "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')"), {"s": s})}
    policies = {}
    for r in conn.execute(text(
            "SELECT c.relname, p.polname, p.polcmd, p.polpermissive, "
            "ARRAY(SELECT CASE WHEN x = 0 THEN 'public' ELSE pg_get_userbyid(x) END FROM unnest(p.polroles) x ORDER BY 1) "
            "AS roles, pg_get_expr(p.polqual, p.polrelid) AS qual, pg_get_expr(p.polwithcheck, p.polrelid) AS chk "
            "FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s"), {"s": s}):
        policies[f"{r.relname}.{r.polname}"] = {
            "cmd": r.polcmd, "permissive": r.polpermissive, "roles": sorted(_strip(x, prefix) for x in r.roles),
            "qual_sha": hashlib.sha256((r.qual or "").replace(prefix, "").encode()).hexdigest()[:16],
            "check_sha": hashlib.sha256((r.chk or "").replace(prefix, "").encode()).hexdigest()[:16]}
    definers = {}
    for r in conn.execute(text(
            "SELECT p.oid::regprocedure::text AS sig, pg_get_userbyid(p.proowner) AS owner, p.proconfig AS cfg "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.prosecdef "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema')")):
        definers[r.sig] = {"owner": _strip(r.owner, prefix),
                           "pinned": any(c.startswith("search_path=") for c in (r.cfg or []))}
    privileges = {}
    for role in _runtime(model):
        actual = prefix + role
        if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": actual}).first():
            continue
        rows = conn.execute(text(
            "SELECT c.relname, p.priv FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(priv) "
            "WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'v', 'm') AND has_table_privilege(:r, c.oid, p.priv) "
            "ORDER BY 1, 2"), {"s": s, "r": actual})
        privileges[role] = sorted(f"{t}:{p}" for t, p in rows)
    return {"schema": s, "tables": tables, "policies": policies, "definers": definers, "privileges": privileges}


def _fp(service: str, kind: str, obj: str, detail: str) -> str:
    return hashlib.sha256(f"{service}|{kind}|{obj}|{detail}".encode()).hexdigest()[:20]


def compare(service: str, baseline: dict, now: dict) -> list[dict]:
    alerts: list[dict] = []

    def add(kind: str, obj: str, detail: str) -> None:
        alerts.append({"service": service, "kind": kind, "object": obj, "detail": detail,
                       "fingerprint": _fp(service, kind, obj, detail)})
    for t, b in baseline["tables"].items():
        n = now["tables"].get(t)
        if n is None:
            continue                                   # a dropped table is a schema change, not a boundary loss
        if b["rls"] and not n["rls"]:
            add("rls_disabled", t, "row-level security was ENABLED in the baseline and is now disabled")
        if b["forced"] and not n["forced"]:
            add("rls_unforced", t, "row-level security was FORCED in the baseline and no longer is (the owner bypasses it)")
    for t, n in now["tables"].items():
        if t not in baseline["tables"] and not n["rls"]:
            add("new_table_without_rls", t, "a table absent from the baseline has no row-level security")
    for name, b in baseline["policies"].items():
        n = now["policies"].get(name)
        if n is None:
            add("policy_missing", name, "a reviewed policy is gone")
        elif n != b:
            add("policy_changed", name, f"was {json.dumps(b, sort_keys=True)}; now {json.dumps(n, sort_keys=True)}")
    for name, n in now["policies"].items():
        if name not in baseline["policies"]:
            add("unexpected_permissive_policy" if n["permissive"] else "unexpected_policy", name,
                f"roles {n['roles']}, command {n['cmd']}")
    for sig, n in now["definers"].items():
        b = baseline["definers"].get(sig)
        if b is None:
            add("unreviewed_security_definer", sig, f"owner {n['owner']}, search_path pinned: {n['pinned']}")
        elif b["pinned"] and not n["pinned"]:
            add("definer_unpinned", sig, "search_path is no longer pinned")
        elif n["owner"] != b["owner"]:
            add("definer_owner_changed", sig, f"owner {b['owner']} → {n['owner']}")
    for role, privs in now["privileges"].items():
        grown = sorted(set(privs) - set(baseline["privileges"].get(role, [])))
        if grown:
            add("privilege_growth", role, ", ".join(grown[:20]) + (" …" if len(grown) > 20 else ""))
    return alerts


def scan(url: str, service: str, baseline: dict, *, prefix: str = "") -> list[dict]:
    model = MODELS[service].with_prefix(prefix) if prefix else MODELS[service]
    eng = create_engine(url, pool_pre_ping=False)
    try:
        with eng.connect() as conn:
            conn.execute(text("SET default_transaction_read_only = on"))
            self_check(conn, model.schema)
            now = snapshot(conn, MODELS[service], prefix)
            db = conn.execute(text("SELECT current_database()")).scalar()
    finally:
        eng.dispose()
    alerts = compare(service, baseline, now)
    for a in alerts:
        a["database"] = db
    return alerts


def record(alerts: list[dict], path: Optional[str]) -> None:
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for a in alerts:
        a["at"] = at
        log.warning("db.drift service=%s database=%s kind=%s object=%s fingerprint=%s", a["service"], a.get("database"),
                    a["kind"], a["object"], a["fingerprint"])
    if path and alerts:
        with open(path, "a", encoding="utf-8") as fh:
            for a in alerts:
                fh.write(json.dumps(a, sort_keys=True) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.ops.db.drift", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory")
    b = sub.add_parser("baseline")
    s = sub.add_parser("scan")
    for p in (b, s):
        p.add_argument("--service", required=True, choices=sorted(MODELS))
        p.add_argument("--url", required=True)
        p.add_argument("--prefix", default="")
    b.add_argument("--out", required=True)
    b.add_argument("--reviewed-by", required=True)
    s.add_argument("--baseline", required=True)
    s.add_argument("--alerts")
    a = ap.parse_args(argv)
    if a.cmd == "inventory":
        print(json.dumps(inventory(), indent=1))
        return 0
    try:
        if a.cmd == "baseline":
            eng = create_engine(a.url)
            with eng.connect() as conn:
                snap = snapshot(conn, MODELS[a.service], a.prefix)
            eng.dispose()
            snap.update(service=a.service, reviewed_by=a.reviewed_by,
                        reviewed_at=time.strftime("%Y-%m-%d", time.gmtime()))
            Path(a.out).write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            return 0
        baseline = json.loads(Path(a.baseline).read_text(encoding="utf-8"))
        alerts = scan(a.url, a.service, baseline, prefix=a.prefix)
    except CannotRun as exc:
        print(str(exc), file=sys.stderr)
        return 2
    record(alerts, a.alerts)
    print(json.dumps({"service": a.service, "alerts": alerts}, indent=1))
    return 1 if alerts else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
