"""M17-H17 — continuous database-boundary drift detection for EVERY PE database (Weespas, Commerce, Twin).
docs/product/implementation-plan-m13-m23.md m17-h; AC-17H-1. Hardened 2026-12-23 (follow-up).

    python -m PE.ops.db.drift inventory
    python -m PE.ops.db.drift inspector-sql --service commerce --database commerce [--prefix P]
    python -m PE.ops.db.drift baseline --service commerce --url URL --reviewed-by NAME --source TEXT \\
        [--supersedes SHA256] --out ops/db/drift-baselines/commerce.json
    python -m PE.ops.db.drift scan --service commerce --url URL [--baseline FILE] [--json]
        exit 0 CLEAN · 1 DRIFT · 2 INCOMPLETE / FAILED / MISSING_BASELINE / STALE_BASELINE / NOT_SCANNED

TWO LAYERS, both catalog reads only:
  1. the ROLE MODEL itself (code-reviewed, always available): ops/db/privileges.py ``audit`` — role attributes, owner /
     migrator / runtime / backup / verifier separation, memberships and inheritance, ownership of every schema object,
     table / sequence / function privileges against the model, append-only tables and guard triggers, PUBLIC
     privileges, default privileges, extensions — plus the database identity verifier (``assertions.findings``) and
     the service's own row-security rules (Commerce ``rls.findings``, Weespas ``row_security_findings``, Twin
     ``schema_check.findings``). A finding here is drift whatever the baseline says.
  2. a REVIEWED BASELINE — the exact boundary: object owners, RLS enabled / forced, every policy's command / roles /
     permissive flag / canonical expression digest, table- AND column-level grants of every model role and PUBLIC,
     schema USAGE / CREATE, SECURITY DEFINER / LEAKPROOF / search_path / owner / EXECUTE grantees of every function,
     role attributes and memberships, default ACLs, extensions with version and schema. Canonical JSON, role names
     without the deployment prefix, content-addressed (sha256 of the canonical snapshot), with format version,
     service, role-model digest, reviewer, source and the baseline it supersedes. It is NEVER produced by a scan: only
     by the ``baseline`` command, with a named reviewer, written to a change-controlled file (git review is the
     approval). A missing / unreadable / tampered baseline → MISSING_BASELINE; one reviewed against another role model
     (model digest) → STALE_BASELINE — never CLEAN.

THE INSPECTOR. A dedicated LOGIN role per database (``inspector-sql``): NOINHERIT, no attribute, CONNECT only, member of
nothing. The scan REFUSES to run (FAILED, ``inspector_unfit``) as a role that is SUPERUSER / BYPASSRLS / CREATEROLE /
CREATEDB / REPLICATION, a member of any role, the owner of any object, or that may INSERT / UPDATE / DELETE / TRUNCATE /
REFERENCES / TRIGGER (table or any column), SELECT business data (table or any column), CREATE in the schema, or
EXECUTE a SECURITY DEFINER function. The scanner writes nothing in the database it inspects (a read-only transaction).

STATUSES (exactly one per database per scan): CLEAN · DRIFT · INCOMPLETE (a layer could not be evaluated, e.g. a
service's rules could not be imported on the scanning host) · FAILED (no connection / inspector unfit / error) ·
NOT_SCANNED (no inspector configured) · MISSING_BASELINE · STALE_BASELINE. Only CLEAN is clean.

Findings carry service, database, boundary, expected, observed, severity and a fingerprint stable across runs (the
scheduler deduplicates) — never a credential or a row of business data. The scheduled run and the persistent alerting:
weespas/services/security_scan_tasks.py (Celery beat → security_scan_runs / security_events / security_alerts).
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import logging
import sys
import time
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import create_engine, text

from PE.ops.db import privileges as P

log = logging.getLogger("pe.security.drift")
BASELINES = Path(__file__).with_name("drift-baselines")
FORMAT = "pe-db-boundary/2"
SERVICES = ("weespas", "commerce", "twin")
MODELS = {"commerce": P.COMMERCE, "twin": P.TWIN, "weespas": P.WEESPAS}

CLEAN, DRIFT, INCOMPLETE, FAILED = "clean", "drift", "incomplete", "failed"
NOT_SCANNED, MISSING_BASELINE, STALE_BASELINE = "not_scanned", "missing_baseline", "stale_baseline"
STATUSES = (CLEAN, DRIFT, INCOMPLETE, FAILED, NOT_SCANNED, MISSING_BASELINE, STALE_BASELINE)

SEVERITY = {
    "rls_disabled": "critical", "rls_unforced": "critical", "policy_missing": "high", "policy_changed": "high",
    "unexpected_policy": "high", "unexpected_permissive_policy": "critical", "new_table_without_rls": "high",
    "privilege_growth": "critical", "column_privilege_growth": "critical", "schema_privilege_growth": "critical",
    "unreviewed_security_definer": "critical", "definer_unpinned": "critical", "definer_owner_changed": "high",
    "definer_execute_growth": "high", "role_attribute_changed": "critical", "role_membership_changed": "critical",
    "owner_changed": "high", "default_acl_changed": "high", "extension_changed": "medium",
    "model_audit": "high", "verifier": "critical", "service_row_security": "critical",
}


class CannotRun(RuntimeError):
    """The inspection cannot be trusted (an unfit credential): reported as FAILED, never as clean."""


@dataclasses.dataclass
class Finding:
    service: str
    boundary: str
    obj: str
    expected: str
    observed: str
    severity: str
    fingerprint: str
    database: Optional[str] = None

    def as_dict(self) -> dict:
        return {"service": self.service, "database": self.database, "kind": self.boundary, "object": self.obj,
                "expected": self.expected, "observed": self.observed, "severity": self.severity,
                "fingerprint": self.fingerprint, "detail": f"expected {self.expected}; observed {self.observed}"}


@dataclasses.dataclass
class ScanResult:
    service: str
    status: str
    database: Optional[str] = None
    baseline_version: Optional[str] = None
    findings: list = dataclasses.field(default_factory=list)
    notes: list = dataclasses.field(default_factory=list)
    error_class: Optional[str] = None
    started_at: float = 0.0
    finished_at: float = 0.0


def _fp(service: str, kind: str, obj: str, observed: str) -> str:
    return hashlib.sha256(f"{service}|{kind}|{obj}|{observed}".encode()).hexdigest()[:24]


def _finding(service: str, kind: str, obj: str, expected: str, observed: str) -> Finding:
    return Finding(service, kind, obj, expected, observed, SEVERITY.get(kind, "high"), _fp(service, kind, obj, observed))


def model_digest(model: P.RoleModel) -> str:
    """The identity of the role model a baseline was reviewed against — a baseline of another model is STALE."""
    doc = {"roles": sorted(model.all_roles), "append_only": sorted(model.append_only),
           "guards": sorted((g.table, g.trigger, g.function, g.tgtype or 0) for g in model.guards),
           "definers": sorted((f, tuple(sorted(r))) for f, r in model.definer_functions),
           "migration_only": sorted(model.migration_only), "verifier": model.verifier, "schema": model.schema}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=list).encode()).hexdigest()


def _runtime(m: P.RoleModel) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*m.readwrite, *m.readonly, *m.submitter_roles)))


def inventory() -> dict[str, dict]:
    """Every role-modelled database. The scheduled task covers ALL of them: one without an inspector is NOT_SCANNED,
    never silently absent."""
    out = {}
    for name in dir(P):
        m = getattr(P, name)
        if isinstance(m, P.RoleModel):
            out[m.service] = {"schema": m.schema, "runtime_roles": list(_runtime(m)),
                              "baseline": f"ops/db/drift-baselines/{m.service}.json",
                              "inspector_role": inspector_role(m.service)}
    return out


def inspector_role(service: str, prefix: str = "") -> str:
    return f"{prefix}{service}_drift_inspector"


def inspector_sql(service: str, database: str, prefix: str = "") -> list[str]:
    """What the provisioning (superuser) credential runs ONCE per database (the Owner's step). The password is set
    separately and never printed; CONNECT is the only grant — the catalogs it reads are readable by every role."""
    role = inspector_role(service, prefix)
    return [f"CREATE ROLE {role} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS",
            f"REVOKE ALL ON DATABASE {database} FROM {role}",
            f"GRANT CONNECT ON DATABASE {database} TO {role}",
            f"ALTER ROLE {role} SET default_transaction_read_only = on",
            f"ALTER ROLE {role} SET statement_timeout = '60s'"]


def _strip(role: Optional[str], prefix: str) -> Optional[str]:
    if role is None:
        return None
    return role[len(prefix):] if prefix and role.startswith(prefix) else role


# ---- the inspector's own fitness ----------------------------------------------------------------------------------

def self_check(conn, schema: str) -> list[str]:
    """Why the connected role must not inspect (empty = fit). Catalog reads only."""
    out: list[str] = []
    me = conn.execute(text("SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
                           "FROM pg_roles WHERE rolname = current_user")).one()
    for attr, name in ((me.rolsuper, "SUPERUSER"), (me.rolbypassrls, "BYPASSRLS"), (me.rolcreaterole, "CREATEROLE"),
                       (me.rolcreatedb, "CREATEDB"), (me.rolreplication, "REPLICATION")):
        if attr:
            out.append(f"{me.rolname} has {name}")
    member = conn.execute(text("SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
                               "WHERE r.rolname = current_user")).scalar()
    if member:
        out.append(f"{me.rolname} is a member of {member} role(s) (it must inherit nothing)")
    owns = conn.execute(text(
        "SELECT (SELECT count(*) FROM pg_class WHERE relowner = r.oid) + (SELECT count(*) FROM pg_proc WHERE "
        "proowner = r.oid) + (SELECT count(*) FROM pg_namespace WHERE nspowner = r.oid) FROM pg_roles r "
        "WHERE r.rolname = current_user")).scalar()
    if owns:
        out.append(f"{me.rolname} owns {owns} object(s)")
    rel = conn.execute(text(
        "SELECT count(*) FILTER (WHERE has_table_privilege(c.oid, 'INSERT') OR has_table_privilege(c.oid, 'UPDATE') "
        "OR has_table_privilege(c.oid, 'DELETE') OR has_table_privilege(c.oid, 'TRUNCATE') "
        "OR has_table_privilege(c.oid, 'REFERENCES') OR has_table_privilege(c.oid, 'TRIGGER') "
        "OR has_any_column_privilege(c.oid, 'INSERT') OR has_any_column_privilege(c.oid, 'UPDATE')) AS writes, "
        "count(*) FILTER (WHERE has_table_privilege(c.oid, 'SELECT') OR has_any_column_privilege(c.oid, 'SELECT')) "
        "AS reads FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"), {"s": schema}).one()
    if rel.writes:
        out.append(f"{me.rolname} may write {rel.writes} relation(s)")
    if rel.reads:
        out.append(f"{me.rolname} may read business data in {rel.reads} relation(s)")
    if conn.execute(text("SELECT has_schema_privilege(:s, 'CREATE')"), {"s": schema}).scalar():
        out.append(f"{me.rolname} may CREATE in schema {schema}")
    definers = conn.execute(text(
        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.prosecdef "
        "AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND has_function_privilege(p.oid, 'EXECUTE')"
    )).scalar()
    if definers:
        out.append(f"{me.rolname} may EXECUTE {definers} SECURITY DEFINER function(s)")
    return out


# ---- layer 2: the snapshot ----------------------------------------------------------------------------------------

def snapshot(conn, model: P.RoleModel, prefix: str = "") -> dict:
    """The canonical security boundary of the schema. ``model`` is the UNPREFIXED model; ``prefix`` the deployment's
    role-name prefix (role names are recorded without it)."""
    s = model.schema
    actual = {r: prefix + r for r in model.all_roles}
    canon = lambda e: hashlib.sha256(((e or "").replace(prefix, "") if prefix else (e or "")).encode()).hexdigest()[:16]  # noqa: E731,E501
    q = lambda sql, **kw: conn.execute(text(sql), {"s": s, **kw})  # noqa: E731
    owners = {f"{r.kind}:{r.name}": _strip(r.owner, prefix) for r in q(
        "SELECT CASE c.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'table' WHEN 'v' THEN 'view' WHEN 'm' THEN 'matview' "
        "WHEN 'S' THEN 'sequence' ELSE c.relkind::text END AS kind, c.relname AS name, pg_get_userbyid(c.relowner) AS owner "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s "
        "AND c.relkind IN ('r', 'p', 'v', 'm', 'S') "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')")}
    owners[f"schema:{s}"] = _strip(q("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = :s").scalar(),
                                   prefix)
    tables = {r.relname: {"rls": bool(r.relrowsecurity), "forced": bool(r.relforcerowsecurity)} for r in q(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relkind IN ('r', 'p') "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')")}
    policies = {}
    for r in q("SELECT c.relname, p.polname, p.polcmd, p.polpermissive, "
               "ARRAY(SELECT CASE WHEN x = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(x) END FROM unnest(p.polroles) x) AS roles, "
               "pg_get_expr(p.polqual, p.polrelid) AS qual, pg_get_expr(p.polwithcheck, p.polrelid) AS chk "
               "FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
               "WHERE n.nspname = :s"):
        policies[f"{r.relname}.{r.polname}"] = {
            "cmd": r.polcmd, "permissive": bool(r.polpermissive),
            "roles": sorted(x if x == "PUBLIC" else _strip(x, prefix) for x in r.roles),
            "qual": canon(r.qual), "check": canon(r.chk)}
    privileges, columns, schema_privs, role_attrs, memberships = {}, {}, {}, {}, {}
    for role, act in sorted(actual.items()) + [("PUBLIC", "public")]:
        if role != "PUBLIC" and not q("SELECT 1 FROM pg_roles WHERE rolname = :r", r=act).first():
            role_attrs[role] = "absent"
            continue
        privileges[role] = sorted(f"{t}:{p}" for t, p in q(
            "SELECT c.relname, p.priv FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p(priv) "
            "WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
            "AND has_table_privilege(:r, c.oid, p.priv)", r=act))
        columns[role] = sorted(f"{t}.{a}:{p}" for t, a, p in q(
            "SELECT c.relname, a.attname, p.priv FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE',"
            "'REFERENCES']) p(priv) WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND a.attnum > 0 "
            "AND NOT a.attisdropped AND a.attacl IS NOT NULL AND has_column_privilege(:r, c.oid, a.attnum, p.priv) "
            "AND NOT has_table_privilege(:r, c.oid, p.priv)", r=act))
        schema_privs[role] = sorted(p for p in ("USAGE", "CREATE")
                                    if q("SELECT has_schema_privilege(:r, :s, :p)", r=act, p=p).scalar())
        if role != "PUBLIC":
            a = q("SELECT rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls "
                  "FROM pg_roles WHERE rolname = :r", r=act).one()
            role_attrs[role] = {k: bool(getattr(a, k)) for k in a._fields}
            memberships[role] = sorted(_strip(x[0], prefix) for x in q(
                "SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u "
                "ON u.oid = m.member WHERE u.rolname = :r", r=act))
    functions = {}
    for r in q("SELECT p.oid, p.oid::regprocedure::text AS sig, pg_get_userbyid(p.proowner) AS owner, p.prosecdef, "
               "p.proleakproof, p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
               "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
               "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') "
               "AND (p.prosecdef OR n.nspname = :s OR n.nspname = 'pe_auth')"):
        execs = sorted(role for role, act in sorted(actual.items()) + [("PUBLIC", "public")]
                       if role_attrs.get(role) != "absent"
                       and q("SELECT has_function_privilege(:r, CAST(:o AS oid), 'EXECUTE')", r=act, o=r.oid).scalar())
        functions[r.sig] = {"owner": _strip(r.owner, prefix), "security_definer": bool(r.prosecdef),
                            "leakproof": bool(r.proleakproof),
                            "search_path": next((c.split("=", 1)[1] for c in (r.proconfig or [])
                                                 if c.startswith("search_path=")), None),
                            "execute": execs}
    default_acls = sorted(f"{'PUBLIC' if r[0] is None else _strip(r[0], prefix)}:{r[1]}:{r[2]}:{_strip(r[3], prefix)}"
                          for r in q("SELECT CASE WHEN a.grantee = 0 THEN NULL ELSE pg_get_userbyid(a.grantee) END, "
                                     "d.defaclobjtype, a.privilege_type, pg_get_userbyid(d.defaclrole) "
                                     "FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) a"))
    extensions = sorted(f"{r[0]}:{r[1]}:{r[2]}" for r in q(
        "SELECT e.extname, e.extversion, n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace"))
    return {"schema": s, "owners": owners, "tables": tables, "policies": policies, "privileges": privileges,
            "column_privileges": columns, "schema_privileges": schema_privs, "roles": role_attrs,
            "memberships": memberships, "functions": functions, "default_acls": default_acls, "extensions": extensions}


def canonical(doc) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), default=list)


def make_baseline(snap: dict, *, service: str, model: P.RoleModel, reviewed_by: str, source: str,
                  supersedes: Optional[str] = None) -> dict:
    """A REVIEWED baseline document: ``reviewed_by`` and ``source`` are required — a person's decision that THIS is
    the intended boundary; the file is then reviewed like code."""
    if not (reviewed_by or "").strip() or not (source or "").strip():
        raise ValueError("a baseline names its reviewer and the source it was taken from")
    digest = hashlib.sha256(canonical(snap).encode()).hexdigest()
    return {"format": FORMAT, "service": service, "model_digest": model_digest(model), "baseline_version": digest[:16],
            "snapshot_sha256": digest, "reviewed_by": reviewed_by.strip(), "source": source.strip(),
            "reviewed_at": time.strftime("%Y-%m-%d", time.gmtime()), "supersedes": supersedes, "snapshot": snap}


def load_baseline(path, service: str, model: P.RoleModel) -> tuple[Optional[dict], str, str]:
    """(baseline or None, status, why). MISSING_BASELINE: absent / unreadable / wrong format or service / no reviewer /
    content does not match its digest. STALE_BASELINE: reviewed against another role model."""
    p = Path(path)
    if not p.is_file():
        return None, MISSING_BASELINE, f"no reviewed baseline at {p}"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, MISSING_BASELINE, f"baseline unreadable ({type(exc).__name__})"
    if doc.get("format") != FORMAT or doc.get("service") != service or not doc.get("reviewed_by"):
        return None, MISSING_BASELINE, "baseline format / service / reviewer invalid"
    if hashlib.sha256(canonical(doc.get("snapshot") or {}).encode()).hexdigest() != doc.get("snapshot_sha256"):
        return None, MISSING_BASELINE, "baseline content does not match its digest (edited without review)"
    if doc.get("model_digest") != model_digest(model):
        return doc, STALE_BASELINE, "baseline reviewed against another role model — review a new one"
    return doc, CLEAN, ""


def compare(service: str, baseline: dict, now: dict) -> list[Finding]:
    b = baseline.get("snapshot", baseline)
    out: list[Finding] = []
    add = lambda k, o, e, v: out.append(_finding(service, k, o, e, v))  # noqa: E731
    for t, bt in b.get("tables", {}).items():
        nt = now["tables"].get(t)
        if nt is None:
            continue
        if bt["rls"] and not nt["rls"]:
            add("rls_disabled", t, "row-level security enabled", "disabled")
        if bt["forced"] and not nt["forced"]:
            add("rls_unforced", t, "row-level security forced", "not forced")
    for t, nt in now["tables"].items():
        if t not in b.get("tables", {}) and not nt["rls"]:
            add("new_table_without_rls", t, "row-level security on every table", "a new table without it")
    for name, bp in b.get("policies", {}).items():
        np_ = now["policies"].get(name)
        if np_ is None:
            add("policy_missing", name, canonical(bp), "absent")
        elif np_ != bp:
            add("policy_changed", name, canonical(bp), canonical(np_))
    for name, np_ in now["policies"].items():
        if name not in b.get("policies", {}):
            add("unexpected_permissive_policy" if np_["permissive"] else "unexpected_policy", name, "absent",
                canonical(np_))
    for kind, key in (("privilege_growth", "privileges"), ("column_privilege_growth", "column_privileges"),
                      ("schema_privilege_growth", "schema_privileges")):
        for role, privs in now.get(key, {}).items():
            grown = sorted(set(privs) - set(b.get(key, {}).get(role, [])))
            if grown:
                add(kind, role, "the reviewed grants", ", ".join(grown[:40]) + (" …" if len(grown) > 40 else ""))
    for sig, nf in now.get("functions", {}).items():
        bf = b.get("functions", {}).get(sig)
        if bf is None:
            if nf["security_definer"]:
                add("unreviewed_security_definer", sig, "no such SECURITY DEFINER function", canonical(nf))
            continue
        if nf["security_definer"] and not bf["security_definer"]:
            add("unreviewed_security_definer", sig, "SECURITY INVOKER", "SECURITY DEFINER")
        if nf["security_definer"] and bf.get("search_path") and not nf.get("search_path"):
            add("definer_unpinned", sig, f"search_path={bf['search_path']}", "not pinned")
        if nf["owner"] != bf["owner"]:
            add("definer_owner_changed", sig, str(bf["owner"]), str(nf["owner"]))
        grown = sorted(set(nf["execute"]) - set(bf.get("execute", [])))
        if grown:
            add("definer_execute_growth", sig, ", ".join(bf.get("execute", [])), ", ".join(grown))
    for role, attrs in now.get("roles", {}).items():
        if attrs != b.get("roles", {}).get(role):
            add("role_attribute_changed", role, canonical(b.get("roles", {}).get(role)), canonical(attrs))
    for role, mem in now.get("memberships", {}).items():
        if sorted(mem) != sorted(b.get("memberships", {}).get(role, [])):
            add("role_membership_changed", role, ", ".join(b.get("memberships", {}).get(role, [])), ", ".join(mem))
    for obj, owner in now.get("owners", {}).items():
        if obj in b.get("owners", {}) and b["owners"][obj] != owner:
            add("owner_changed", obj, str(b["owners"][obj]), str(owner))
    if sorted(now.get("default_acls", [])) != sorted(b.get("default_acls", [])):
        add("default_acl_changed", "pg_default_acl", ", ".join(b.get("default_acls", [])),
            ", ".join(now.get("default_acls", [])))
    if sorted(now.get("extensions", [])) != sorted(b.get("extensions", [])):
        add("extension_changed", "pg_extension", ", ".join(b.get("extensions", [])),
            ", ".join(now.get("extensions", [])))
    return out


# ---- layer 1: the role model and the service's own rules ----------------------------------------------------------

def _service_checks(service: str) -> list[tuple[str, Callable]]:
    """(boundary, fn(conn) -> list[str]). Imported lazily: a scanning host without a service's code reports the layer
    as INCOMPLETE instead of skipping it silently."""
    if service == "commerce":
        from PE.commerce.core import rls as R
        return [("service_row_security", R.findings)]
    if service == "weespas":
        return [("service_row_security", lambda c: P.row_security_findings(c, schema=MODELS["weespas"].schema))]
    if service == "twin":
        from PE.twin import schema_check as TS
        return [("service_row_security", lambda c: TS.findings(c, MODELS["twin"]))]
    return []


def model_layer(conn, service: str, model: P.RoleModel) -> tuple[list[Finding], list[str]]:
    from PE.ops.db import assertions as A
    findings: list[Finding] = []
    notes: list[str] = []
    for f in P.audit(conn, model):
        findings.append(_finding(service, "model_audit", f[:200], "the role model (ops/db/privileges.py)", f[:500]))
    if model.verifier:
        for f in A.findings(conn, verifier=model.verifier, presenters=list(_runtime(model))):
            findings.append(_finding(service, "verifier", f[:200], "the assertion verifier contract", f[:500]))
    try:
        checks = _service_checks(service)
    except ImportError as exc:
        notes.append(f"service row-security rules not evaluated on this host ({type(exc).__name__}: {exc.name})")
        checks = []
    for kind, fn in checks:
        for f in fn(conn):
            findings.append(_finding(service, kind, f[:200], "the service's row-security rules", f[:500]))
    return findings, notes


# ---- the scan -----------------------------------------------------------------------------------------------------

def inspect(url: Optional[str], service: str, *, baseline_path=None, prefix: str = "") -> ScanResult:
    """One database, one status. Never raises for a database problem: FAILED with the exception CLASS (its message
    may carry a connection string — it is not recorded)."""
    res = ScanResult(service=service, status=FAILED, started_at=time.time())
    if service not in MODELS:
        res.notes.append(f"unknown service {service}")
        res.finished_at = time.time()
        return res
    if not url:
        res.status, res.finished_at = NOT_SCANNED, time.time()
        res.notes.append("no inspector credential configured for this database")
        return res
    base = MODELS[service]
    model = base.with_prefix(prefix) if prefix else base
    baseline, bstatus, why = load_baseline(baseline_path or BASELINES / f"{service}.json", service, base)
    try:
        eng = create_engine(url, pool_pre_ping=False)
        try:
            with eng.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                unfit = self_check(conn, model.schema)
                if unfit:
                    raise CannotRun("inspector_unfit: " + "; ".join(unfit))
                res.database = conn.execute(text("SELECT current_database()")).scalar()
                findings, notes = model_layer(conn, service, model)
                res.notes += notes
                if baseline is not None and bstatus == CLEAN:
                    findings += compare(service, baseline, snapshot(conn, base, prefix))
                conn.rollback()
        finally:
            eng.dispose()
    except CannotRun as exc:
        res.error_class, res.finished_at = "CannotRun", time.time()
        res.notes.append(str(exc))
        return res
    except Exception as exc:                                    # noqa: BLE001 — reported, never swallowed as clean
        res.error_class, res.finished_at = type(exc).__name__, time.time()
        return res
    for f in findings:
        f.database = res.database
    res.findings = findings
    res.baseline_version = baseline.get("baseline_version") if baseline else None
    if findings:
        res.status = DRIFT                                       # model drift is drift whatever the baseline says
    elif bstatus != CLEAN:
        res.status = bstatus
        res.notes.append(why)
    elif res.notes:
        res.status = INCOMPLETE
    else:
        res.status = CLEAN
    res.finished_at = time.time()
    return res


def scan(url: str, service: str, baseline: dict, *, prefix: str = "") -> list[dict]:
    """Snapshot-layer findings against an in-memory baseline, after the inspector's fitness check (tests, ad-hoc use).
    Raises CannotRun for an unfit credential."""
    model = MODELS[service].with_prefix(prefix) if prefix else MODELS[service]
    eng = create_engine(url, pool_pre_ping=False)
    try:
        with eng.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            unfit = self_check(conn, model.schema)
            if unfit:
                raise CannotRun("inspector_unfit: " + "; ".join(unfit))
            db = conn.execute(text("SELECT current_database()")).scalar()
            now = snapshot(conn, MODELS[service], prefix)
            conn.rollback()
    finally:
        eng.dispose()
    out = []
    for f in compare(service, baseline, now):
        f.database = db
        out.append(f.as_dict())
    return out


def record(alerts: list[dict], path: Optional[str]) -> None:
    """Append findings as JSON lines (an operator's local trail; the persistent store is the Weespas task's)."""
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
    i = sub.add_parser("inspector-sql")
    i.add_argument("--service", required=True, choices=SERVICES)
    i.add_argument("--database", required=True)
    i.add_argument("--prefix", default="")
    b = sub.add_parser("baseline")
    s = sub.add_parser("scan")
    for p in (b, s):
        p.add_argument("--service", required=True, choices=SERVICES)
        p.add_argument("--url", required=True)
        p.add_argument("--prefix", default="")
    b.add_argument("--out", required=True)
    b.add_argument("--reviewed-by", required=True)
    b.add_argument("--source", required=True,
                   help="where the snapshot was taken, e.g. 'disposable DB provisioned by ops/db at <commit>'")
    b.add_argument("--supersedes")
    s.add_argument("--baseline")
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "inventory":
        print(json.dumps(inventory(), indent=1))
        return 0
    if a.cmd == "inspector-sql":
        print(";\n".join(inspector_sql(a.service, a.database, a.prefix)) + ";")
        return 0
    if a.cmd == "baseline":
        out = Path(a.out)
        if out.is_file():
            old = json.loads(out.read_text(encoding="utf-8"))
            if old.get("snapshot_sha256") != a.supersedes:
                print("refused: a reviewed baseline exists — pass --supersedes <its snapshot_sha256> to replace it "
                      "deliberately", file=sys.stderr)
                return 2
        model = MODELS[a.service]
        eng = create_engine(a.url)
        try:
            with eng.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                snap = snapshot(conn, model, a.prefix)
        finally:
            eng.dispose()
        doc = make_baseline(snap, service=a.service, model=model, reviewed_by=a.reviewed_by, source=a.source,
                            supersedes=a.supersedes)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"written": str(out), "baseline_version": doc["baseline_version"]}))
        return 0
    res = inspect(a.url, a.service, baseline_path=a.baseline, prefix=a.prefix)
    record([f.as_dict() for f in res.findings], None)
    body = {"service": res.service, "database": res.database, "status": res.status,
            "baseline_version": res.baseline_version, "findings": [f.as_dict() for f in res.findings],
            "notes": res.notes, "error_class": res.error_class}
    print(json.dumps(body, indent=None if a.json else 1))
    return 0 if res.status == CLEAN else (1 if res.status == DRIFT else 2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
