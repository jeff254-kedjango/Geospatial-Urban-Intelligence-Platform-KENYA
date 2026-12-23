"""Migration 0029 (M13 professional verification, 2026-12-21) on throwaway clusters: it is additive (one widened CHECK is
the only change to an existing object), a fresh install is ready and audited, an upgrade 28 → 29 preserves every
identity, assertion, designation and owner record, and the role privileges are what the role model says."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from . import m12_support as S12
from . import m13_support as S

MIG = Path(__file__).resolve().parents[1] / "migrations"
M28, M29 = MIG / "0028_m12_building_condition.sql", MIG / "0029_m13_professional_verification.sql"
DEFINERS_29 = {f.split("(")[0] for f in P.TWIN_PROFESSIONAL_DEFINER_FUNCTIONS}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()


def q(db, sql: str, role: str | None = None, **kw):
    e = db.engine(role)
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def test_0029_is_additive():
    assert [m.version for m in M.migrations()][-4:] == [28, 29, 30, 31] and M.latest_version() == 31
    assert next(m.sha256 for m in M.migrations() if m.version == 29) == _sha(M29)
    sql = re.sub(r"--[^\n]*", "", M29.read_text(encoding="utf-8"))
    assert set(re.findall(r"CREATE TABLE (\w+)", sql)) == set(P.TWIN_PROFESSIONAL_TABLES)
    # the one change to an existing object: the designation capability CHECK is widened (every old value stays valid)
    assert re.findall(r"ALTER TABLE (\w+) (DROP|ADD) CONSTRAINT (\w+)", sql) == [
        ("twin_operator_designation", "DROP", "twin_operator_designation_capability_check"),
        ("twin_operator_designation", "ADD", "twin_operator_designation_capability_check")]
    assert "CHECK (capability IN ('identity_review', 'data_contribution', 'credential_review'))" in sql
    assert not re.search(r"\bDROP\s+(TABLE|VIEW|FUNCTION|POLICY|TRIGGER|INDEX)\b|\bCREATE\s+OR\s+REPLACE\b|\bUPDATE\s+\w+\s+SET\b|"
                         r"\bDELETE\s+FROM\b|\bTRUNCATE\s+TABLE\b|\bCREATE\s+POLICY\b", sql)
    definers = set(re.findall(r"CREATE FUNCTION (\w+)\([^$]*?SECURITY DEFINER", sql, re.S))
    # the eight audited functions, and the deferred files-required check (a trigger function: it fires at COMMIT as the
    # session's role, so it reads with the owner's rights; nobody may EXECUTE it)
    assert sql.count("SECURITY DEFINER") == 9 and definers == DEFINERS_29 | {"twin_inspection_files_required"}
    for fn in DEFINERS_29 | {"twin_inspection_files_required"}:
        assert re.search(rf"REVOKE ALL ON FUNCTION {fn}\(", sql), fn
    # twin_professional_verification_available() of 0028 is NOT replaced: a condition assertion is never verified
    assert "twin_professional_verification_available" not in sql


def test_fresh_install_is_ready_and_privileges_follow_the_role_model(twin):
    api, reviewer, contributor, worker, backup = (twin.model.readonly[0], twin.model.submitter_roles[0], twin.model.submitter_roles[1],
                                                  twin.model.readwrite[0], twin.model.backup)
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == [] and P.audit(c, twin.model) == []

    def privs(role, table):
        return sorted(p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                      if q(twin, "SELECT has_table_privilege(:r, :t, :p)", r=role, t=table, p=p)[0][0])
    for t in P.TWIN_PROFESSIONAL_TABLES:
        assert privs(api, t) == privs(reviewer, t) == privs(contributor, t) == [], t
        assert privs(worker, t) == ["SELECT"] and privs(backup, t) == ["SELECT"], t
    for fn in P.TWIN_PROFESSIONAL_DEFINER_FUNCTIONS:
        got = {r: q(twin, "SELECT has_function_privilege(:r, :f, 'EXECUTE')", r=r, f=fn)[0][0] for r in (api, reviewer, contributor, worker, backup)}
        assert got == {api: False, reviewer: True, contributor: False, worker: False, backup: False}, fn
        assert q(twin, "SELECT has_function_privilege('public', :f, 'EXECUTE')", f=fn) == [(False,)]
        secdef, owner, config = q(twin, "SELECT prosecdef, pg_get_userbyid(proowner), array_to_string(proconfig, ',') FROM pg_proc "
                                        "WHERE oid = to_regprocedure(:f)", f=fn)[0]
        assert secdef and owner == twin.model.owner and "search_path=pg_catalog, public, pg_temp" in config
    assert set(P.TWIN_PROFESSIONAL_TABLES) <= set(twin.model.append_only) & set(twin.model.migration_only) & set(twin.model.restricted_read)
    assert schema_check.TABLES_BY_VERSION[29] == P.TWIN_PROFESSIONAL_TABLES


def test_upgrade_from_28_preserves_identities_owner_records_and_designations(new_twin):
    db = new_twin(target=28)
    ids = S.make_buildings(db, 2)
    eng = S.owner_engine(db)
    try:
        S12.attest(eng, ids[0])
        S12.submit(eng, ids[0], S12.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}]))
    finally:
        eng.dispose()
    ident = q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1")
    rows = q(db, "SELECT assertion_uid::text, attribute, value, evidence_state FROM attribute_assertion ORDER BY 1")
    links = q(db, "SELECT link_uid::text, subject FROM property_owner_link ORDER BY 1")
    desig = q(db, "SELECT designation_uid::text, subject, capability FROM twin_operator_designation ORDER BY 1")
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model, expected_version=28) == []
        assert any("this release expects 0..31" in f for f in schema_check.findings(c, db.model))
    assert db.migrate() == [29, 30, 31]
    assert db.migrate() == []
    assert q(db, "SELECT wsp_id, asset_uid::text, kind, status FROM asset ORDER BY 1") == ident
    assert q(db, "SELECT assertion_uid::text, attribute, value, evidence_state FROM attribute_assertion ORDER BY 1") == rows
    assert q(db, "SELECT link_uid::text, subject FROM property_owner_link ORDER BY 1") == links
    assert q(db, "SELECT designation_uid::text, subject, capability FROM twin_operator_designation ORDER BY 1") == desig
    with db.superuser().connect() as c:
        assert schema_check.findings(c, db.model) == [] and P.audit(c, db.model) == []
        assert c.execute(text("SELECT sha256 FROM twin_schema_migrations WHERE version = 29")).scalar() == _sha(M29)
        assert c.execute(text("SELECT sha256 FROM twin_schema_migrations WHERE version = 28")).scalar() == _sha(M28)
    # the upgraded database works end to end on a pre-existing building and its pre-existing ownership link
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    try:
        cred = S.credential(eng)["credential_uid"]
        S.review(eng, cred)
        S.assign(eng, ids[0], cred)
        uid = S.submit(eng, ids[0], S.inspection_doc(cred))["inspection_uid"]
        S.transition(eng, uid, "under_review", S.REVIEWER, role="staff")
        assert S.transition(eng, uid, "professionally_verified")["state"] == "professionally_verified"
    finally:
        eng.dispose()
