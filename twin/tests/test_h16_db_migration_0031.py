"""Migration 0031 (H16 hardening, 2026-12-22) on throwaway clusters: it is additive (no table, column, policy or grant
changes; eight functions are re-issued with their signatures, messages and writes intact), its locks are always taken
in one order, a fresh install is ready and audited, the constraints bind the owner writing directly, and an upgrade
30 → 31 of a database that ALREADY HOLDS what the defects produced (duplicate withdrawals, repeated accepted products,
an inspection history off the path, duplicate 'submitted' events) does not fail, deletes and rewrites nothing, and
leaves a database on which no further duplicate can be recorded. Every record is a TEST FIXTURE."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check

from . import h16_db_support as H
from . import m12_support as S12
from . import m13_support as S
from .m13_support import INSPECTOR, OWNER, REVIEWER

MIG = Path(__file__).resolve().parents[1] / "migrations"
M21, M28, M29, M30, M31 = (MIG / n for n in ("0021_verified_reviewer_identity.sql", "0028_m12_building_condition.sql",
                                             "0029_m13_professional_verification.sql", "0030_m15_bitemporal_reads.sql",
                                             "0031_h16_concurrency.sql"))
REISSUED = {"twin_condition_owner_attest": M28, "twin_condition_submit": M28, "twin_bim_record": M28, "twin_bim_withdraw": M28,
            "twin_professional_credential_review": M29, "twin_inspection_assign": M29, "twin_inspection_submit": M29,
            "twin_inspection_transition": M29}
# re-issued for ONE change each and taking no lock: the two reads (second pass)
REISSUED_READS = {"twin_inspection_read": M29, "twin_professional_read": M29}
# trigger functions (not definers) re-issued for one change each
REISSUED_TRIGGERS = {"twin_inspection_event_check": M29, "twin_condition_assertion_check": M28, "twin_verified_filer_check": M21}
LOCK_ORDER = ["designation", "m13_asset", "credential", "registration", "inspection_key", "inspection"]
OWNER_SUBMISSION_ORDER = ["condition_key", "condition_supersede"]            # twin_condition_submit only
SINGLE_LOCKS = {"bim", "owner_link"}
DEFINERS = tuple(P.TWIN_CONDITION_DEFINER_FUNCTIONS) + tuple(P.TWIN_PROFESSIONAL_DEFINER_FUNCTIONS)
TABLES = (*P.TWIN_CONDITION_TABLES, *P.TWIN_PROFESSIONAL_TABLES, "attribute_assertion", "restricted_access_audit",
          "twin_operator_designation", "provenance", "asset")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest()


def _sql(p: Path) -> str:
    return re.sub(r"--[^\n]*", "", p.read_text(encoding="utf-8"))


def _function(sql: str, name: str) -> tuple[str, str]:
    """(header up to AS, body) of the definition of `name` in a migration text."""
    m = re.search(rf"CREATE (?:OR REPLACE )?FUNCTION {name}\((.*?)\)\s*RETURNS(.*?)AS \$(\w*)\$(.*?)\$\3\$;", sql, re.S)
    assert m, name
    return re.sub(r"\s+", " ", m.group(1) + " RETURNS" + m.group(2)).strip(), m.group(4)


def q(db, sql: str, role: str | None = None, **kw):
    e = db.engine(role)
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def dump(db) -> dict:
    """Every row of the owner-path and professional-verification tables, as the owner reads them."""
    return {t: H.q(db, f"SELECT to_jsonb(x)::text FROM {t} x ORDER BY 1") for t in TABLES}


# ---- the file --------------------------------------------------------------------------------------------------------------
def test_0031_is_additive_and_reissues_the_functions_with_their_contract_intact():
    assert [m.version for m in M.migrations()][-2:] == [30, 31] and M.latest_version() == 31
    assert next(m.sha256 for m in M.migrations() if m.version == 31) == _sha(M31)
    sql = _sql(M31)
    # nothing that exists is dropped, altered or rewritten; no table, policy, grant or data statement
    assert not re.search(r"\bCREATE\s+TABLE\b|\bALTER\s+(TABLE|VIEW|FUNCTION|POLICY|TYPE|INDEX)\b|\bDROP\s+\w+|\bTRUNCATE\s+TABLE\b|"
                         r"\bDELETE\s+FROM\b|\bCREATE\s+POLICY\b|\bCREATE\s+(OR\s+REPLACE\s+)?VIEW\b|\bGRANT\b|\bDISABLE\b", sql)
    # the one UPDATE is 0028's close-once of a superseded assertion, inside the re-issued owner submission
    assert re.findall(r"\bUPDATE\s+([\w.]+)\s+SET\s+(\w+)", sql) == [("public.attribute_assertion", "superseded_at")]
    assert set(re.findall(r"REVOKE ALL ON FUNCTION (\w+)\(", sql)) == {"twin_h16_lock_key", "twin_h16_lock", "twin_h16_assignment_in_force",
                                                                      "twin_h16_owner_link_in_force"}
    assert set(re.findall(r"CREATE FUNCTION (\w+)\(", sql)) == {
        "twin_h16_lock_key", "twin_h16_lock", "twin_h16_assignment_in_force", "twin_h16_owner_link_in_force",
        "twin_credential_document_read_window", "twin_h16_bim_product_history", "twin_h16_inspection_event_path",
        "twin_h16_designation_serialise"}
    assert set(re.findall(r"CREATE OR REPLACE FUNCTION (\w+)\(", sql)) == set(REISSUED) | set(REISSUED_READS) | set(REISSUED_TRIGGERS)
    # one plain index (the audited document read is looked up by who read and when); no other index but the two unique ones
    assert re.findall(r"CREATE INDEX (\w+) ON (\w+)", sql) == [("ix_restricted_access_audit_subject", "restricted_access_audit")]
    assert re.findall(r"CREATE TRIGGER (\w+) BEFORE INSERT ON (\w+)\s+FOR EACH ROW", sql) == [
        ("trg_bim_product_h16_history", "bim_product"), ("trg_inspection_event_h16_path", "inspection_event"),
        ("trg_twin_operator_designation_h16", "twin_operator_designation")]
    assert sorted(re.findall(r"CREATE UNIQUE INDEX (\w+) ON public\.(\w+)", sql)) == sorted(schema_check.H16_UNIQUE_INDEXES)
    assert {f.split("(")[0] for f in schema_check.H16_SERIALISED_FUNCTIONS} == set(REISSUED)
    # a re-issued audited function: the SAME signature and return type, SECURITY DEFINER and the pinned search_path
    # restated (CREATE OR REPLACE resets what it does not state), every refusal sentence and every write of the
    # definition it replaces still there
    assert sql.count("SECURITY DEFINER") == len(REISSUED) + len(REISSUED_READS)   # the helpers and the triggers are NOT definers
    for name, source in {**REISSUED, **REISSUED_READS}.items():
        old_head, old_body = _function(_sql(source), name)
        new_head, new_body = _function(sql, name)
        assert new_head == old_head and "SECURITY DEFINER" in new_head and "SET search_path = pg_catalog, public, pg_temp" in new_head, name
        norm = lambda s: re.sub(r"\s+", " ", s)                                    # noqa: E731
        old_msgs, new_msgs = (set(re.findall(r"RAISE EXCEPTION '((?:[^']|'')*)'", b)) for b in (old_body, new_body))
        assert old_msgs <= new_msgs, (name, old_msgs - new_msgs)
        old_codes, new_codes = (sorted(set(re.findall(r"ERRCODE = '(\w+)'", b))) for b in (old_body, new_body))
        # (new codes: 23001 for a stale / unread review ground; 42501 where the ownership link is re-checked on the clock)
        assert set(old_codes) <= set(new_codes) <= set(old_codes) | {"restrict_violation", "insufficient_privilege"}, (name, old_codes, new_codes)
        old_writes, new_writes = (sorted(re.findall(r"INSERT INTO (public\.\w+)", b)) for b in (old_body, new_body))
        assert old_writes == new_writes, name
        for line in (ln for ln in map(norm, old_body.split(";")) if "restricted_access_audit" in ln):
            assert line in norm(new_body), (name, line)                         # the audit insert, word for word
        assert ("twin_h16_lock(" in new_body) == (name in REISSUED), name
    # the two reads: ONE change each — the rest of the body is the 0029 text, statement for statement
    for name, added in (("twin_inspection_read", "inspector_is_caller"), ("twin_professional_read", "'review_uid', r.review_uid::text")):
        _h, old_body = _function(_sql(M29), name)
        _h, new_body = _function(sql, name)
        norm = lambda b: [re.sub(r"\s+", " ", ln).strip() for ln in b.splitlines() if ln.strip()]   # noqa: E731
        changed = [ln for ln in norm(new_body) if ln not in norm(old_body)]
        gone = [ln for ln in norm(old_body) if ln not in norm(new_body)]
        assert len(gone) == 1 and 1 <= len(changed) <= 3 and added in " ".join(changed), (name, gone, changed)
    # the three trigger functions: the 0021 / 0028 / 0029 text with one statement or sentence changed; none is a definer
    for name, source in REISSUED_TRIGGERS.items():
        old_head, old_body = _function(_sql(source), name)
        new_head, new_body = _function(sql, name)
        assert old_head == new_head and "SECURITY DEFINER" not in new_head, name
        norm = lambda b: [re.sub(r"\s+", " ", ln).strip() for ln in b.splitlines() if ln.strip()]   # noqa: E731
        gone = [ln for ln in norm(old_body) if ln not in norm(new_body)]
        added = [ln for ln in norm(new_body) if ln not in norm(old_body)]
        assert len(gone) <= 1 and len(added) == 1, (name, gone, added)
        assert sorted(set(re.findall(r"ERRCODE = '(\w+)'", old_body))) == sorted(set(re.findall(r"ERRCODE = '(\w+)'", new_body))), name
    # 0030's re-issue of twin_condition_read is the latest definition of that function and is not touched here
    assert "twin_condition_read" in _sql(M30) and "twin_condition_read" not in sql
    assert "twin_h16_assignment_in_force" in _function(sql, "twin_inspection_event_check")[1]
    assert "never on a condition assertion" in _function(sql, "twin_condition_assertion_check")[1]
    assert "pg_advisory_xact_lock(hashtextextended('twin.h16.designation:'" in _function(sql, "twin_verified_filer_check")[1]
    assert "is not installed" not in sql.split("$check$;")[-1] and "neither is installed" not in sql      # M13-H21


def test_the_locks_are_always_taken_in_one_order():
    """Two functions that take the same two locks take them in the same order — the documented one — so they cannot
    deadlock. Read back from the migration text; the mixed-operation test proves it at run time."""
    sql = _sql(M31)
    header = M31.read_text(encoding="utf-8").split("DO $check$")[0]
    for n, scope in enumerate(LOCK_ORDER, start=1):
        assert re.search(rf"--\s+{n} {scope}\b", header), scope                 # the order the header documents
    seen = set()
    for name in [*REISSUED, "twin_h16_bim_product_history", "twin_h16_inspection_event_path", "twin_h16_designation_serialise"]:
        _h, body = _function(sql, name)
        scopes = re.findall(r"twin_h16_lock(?:_key)?\('(\w+)'", body)
        assert scopes, name
        seen |= set(scopes)
        if set(scopes) & SINGLE_LOCKS:
            assert len(scopes) == 1, (name, scopes)                             # a single-lock function takes nothing else
            continue
        if name == "twin_condition_submit":
            assert scopes == OWNER_SUBMISSION_ORDER                             # its own two, in one order, nothing else
            continue
        ranks = [LOCK_ORDER.index(s) for s in scopes]
        assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks), (name, scopes)
    assert seen == set(LOCK_ORDER) | SINGLE_LOCKS | set(OWNER_SUBMISSION_ORDER)
    # the triggers fire inside the functions' locks: the lock each one takes is one its function already holds, or the
    # last of the order (re-entrant for the transaction that holds it)
    assert re.findall(r"twin_h16_lock_key\('(\w+)'", _function(sql, "twin_h16_inspection_event_path")[1]) == ["inspection"]
    assert re.findall(r"twin_h16_lock_key\('(\w+)'", _function(sql, "twin_h16_bim_product_history")[1]) == ["bim"]
    # only the lock helper takes an advisory lock by itself; the three triggers go through the same key function
    # (+ 0021's filer check: the designation key inline — it runs with the filer's rights)
    assert len(re.findall(r"pg_advisory_xact_lock\(", sql)) == 5 and "pg_advisory_lock(" not in sql


# ---- a fresh install -----------------------------------------------------------------------------------------------------------
def test_fresh_install_is_ready_audited_and_the_grants_are_what_they_were(twin):
    api, reviewer, contributor, worker, backup = (twin.model.readonly[0], twin.model.submitter_roles[0], twin.model.submitter_roles[1],
                                                  twin.model.readwrite[0], twin.model.backup)
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == [] and P.audit(c, twin.model) == []
        assert schema_check.concurrency_findings(c, twin.model) == []
    assert twin.migrate() == []
    for fn in DEFINERS:
        got = {r: q(twin, "SELECT has_function_privilege(:r, :f, 'EXECUTE')", r=r, f=fn)[0][0] for r in (api, reviewer, contributor, worker, backup)}
        assert got == {api: False, reviewer: True, contributor: False, worker: False, backup: False}, fn
        assert q(twin, "SELECT has_function_privilege('public', :f, 'EXECUTE')", f=fn) == [(False,)]
    idx = dict(q(twin, "SELECT indexname, indexdef FROM pg_indexes WHERE indexname IN ('ux_bim_product_one_withdrawal', 'ux_inspection_event_one_submitted')"))
    assert "UNIQUE" in idx["ux_bim_product_one_withdrawal"] and idx["ux_bim_product_one_withdrawal"].endswith("WHERE (status = 'withdrawn'::text)")
    assert "UNIQUE" in idx["ux_inspection_event_one_submitted"] and idx["ux_inspection_event_one_submitted"].endswith("WHERE (state = 'submitted'::text)")
    # no table gained or lost a column, and no table privilege changed with 0031
    for t in (*P.TWIN_CONDITION_TABLES, *P.TWIN_PROFESSIONAL_TABLES):
        for role in (api, reviewer, contributor):
            if t == "condition_attribute":
                continue                                                         # the vocabulary is public reference data (0028)
            assert not any(q(twin, "SELECT has_table_privilege(:r, :t, :p)", r=role, t=t, p=p)[0][0]
                           for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")), (role, t)


@pytest.mark.parametrize("sql", [
    "DROP INDEX ux_bim_product_one_withdrawal", "DROP INDEX ux_inspection_event_one_submitted",
    "DROP TRIGGER trg_bim_product_h16_history ON bim_product", "ALTER TABLE inspection_event DISABLE TRIGGER trg_inspection_event_h16_path",
    "DROP TRIGGER trg_twin_operator_designation_h16 ON twin_operator_designation",
    "CREATE OR REPLACE FUNCTION twin_bim_withdraw(p_wsp_id text, p_product uuid, p_reason text, p_request_id text) RETURNS jsonb "
    "LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$ SELECT '{}'::jsonb $$"])
def test_the_readiness_check_notices_each_missing_protection(new_twin, sql):
    db = new_twin()
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text(sql))
    finally:
        eng.dispose()
    with db.superuser().connect() as c:
        found = schema_check.findings(c, db.model)
    assert len(found) == 1 and ("concurrent" in found[0]), found


# ---- the constraints bind the owner writing directly ---------------------------------------------------------------------------
def test_the_constraints_bind_even_the_owner_writing_directly(twin):
    db = twin
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    own = db.migration_engine()
    insert_product = """
        INSERT INTO bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                 profile, converter, converter_version, facts, provenance_uid, product_manifest_sha256, product_files,
                                 storage_key, supersedes_product_uid, development_data, request_id)
        SELECT gen_random_uuid(), b.asset_uid, b.subject, b.role, b.link_uid, :status, CAST(:reasons AS jsonb), b.ifc_sha256, b.ifc_bytes,
               b.original_ref, b.profile, b.converter, b.converter_version, '{}'::jsonb, NULL, NULL, NULL, NULL,
               CASE WHEN :status = 'withdrawn' THEN b.product_uid END, true, 'req-direct'
          FROM bim_product b WHERE b.product_uid = CAST(:p AS uuid)"""
    withdrawn = {"status": "withdrawn", "reasons": '[{"code": "bim.withdrawn_by_owner", "message": "direct (TEST)"}]'}

    def refused(sql: str, params: dict, code: str, *, setup: str | None = None, teardown: str | None = None):
        with pytest.raises(DBAPIError) as e:
            with own.begin() as c:
                if setup:
                    c.execute(text(setup))
                c.execute(text(sql), params)
        assert e.value.orig.pgcode == code, str(e.value.orig)[:300]
    try:
        sc = S.scene(db, eng)
        first = S12.bim_record(eng, sc["wsp"], S12.bim_document(sha="71" * 32))["product_uid"]
        second = S12.bim_record(eng, sc["wsp"], S12.bim_document(sha="72" * 32))["product_uid"]
        # a withdrawal of a product that is not current: the history trigger; the current one: allowed once, then refused
        refused(insert_product, {**withdrawn, "p": first}, "23001")
        with own.begin() as c:
            c.execute(text(insert_product), {**withdrawn, "p": second})
        refused(insert_product, {**withdrawn, "p": second}, "23001")
        # with the trigger out of the way (the owner can), the unique index still refuses the second withdrawal
        refused(insert_product, {**withdrawn, "p": second}, "23505", setup="ALTER TABLE bim_product DISABLE TRIGGER trg_bim_product_h16_history")
        assert H.one(db, "SELECT count(*) FROM bim_product WHERE status = 'withdrawn'") == 1
        # an accepted row that repeats the current product: the history trigger (no unique index can state it)
        third = S12.bim_record(eng, sc["wsp"], S12.bim_document(sha="73" * 32))["product_uid"]
        accepted_copy = """
            INSERT INTO bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                     profile, converter, converter_version, facts, provenance_uid, product_manifest_sha256, product_files,
                                     storage_key, development_data, request_id)
            SELECT u.uid, b.asset_uid, b.subject, b.role, b.link_uid, 'accepted', '[]'::jsonb, b.ifc_sha256, b.ifc_bytes, b.original_ref,
                   b.profile, b.converter, b.converter_version, '{}'::jsonb,
                   (SELECT provenance_uid FROM provenance p WHERE NOT EXISTS (SELECT 1 FROM bim_product x WHERE x.provenance_uid = p.provenance_uid) LIMIT 1),
                   b.product_manifest_sha256, b.product_files, u.uid::text, true, 'req-direct'
              FROM bim_product b, (SELECT gen_random_uuid() AS uid) u WHERE b.product_uid = CAST(:p AS uuid)"""
        refused(accepted_copy, {"p": third}, "23505")
        # the evidence states: a second 'submitted', and a state that is not a transition from the latest
        uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
        event = ("INSERT INTO inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, request_id) "
                 "VALUES (CAST(:i AS uuid), :s, :a, 'staff', 'credential_reviewer', 'direct (TEST)', 'req-direct')")
        refused(event, {"i": uid, "s": "submitted", "a": REVIEWER}, "23514")
        refused(event, {"i": uid, "s": "contested", "a": REVIEWER}, "23514")
        refused(event, {"i": uid, "s": "submitted", "a": REVIEWER}, "23505",
                setup="ALTER TABLE inspection_event DISABLE TRIGGER trg_inspection_event_h16_path")
        with own.begin() as c:
            c.execute(text(event), {"i": uid, "s": "under_review", "a": REVIEWER})
        refused(event, {"i": uid, "s": "under_review", "a": REVIEWER}, "23514")
        assert H.event_chain(db, uid) == ["submitted", "under_review"]
        # a history starts as submitted: a first event in any other state is refused (NULL is not a pass)
        with pytest.raises(DBAPIError) as e:
            with own.begin() as c:
                c.execute(text("""INSERT INTO inspection_record (inspection_uid, asset_uid, wsp_id, inspector_subject, inspector_role,
                                      credential_uid, credential_review_uid, assignment_uid, inspected_on, method, findings, scope,
                                      idempotency_key, document_sha256, development_data, request_id)
                                  SELECT CAST(:n AS uuid), asset_uid, wsp_id, inspector_subject, inspector_role, credential_uid,
                                         credential_review_uid, assignment_uid, inspected_on, method, findings, scope,
                                         'direct-first-event', document_sha256, development_data, 'req-direct'
                                    FROM inspection_record WHERE inspection_uid = CAST(:i AS uuid)"""),
                          {"i": uid, "n": "00000000-0000-4000-8000-000000000031"})
                c.execute(text(event), {"i": "00000000-0000-4000-8000-000000000031", "s": "under_review", "a": REVIEWER})
        assert e.value.orig.pgcode == "23514" and "nothing → under_review" in str(e.value.orig)
        with db.superuser().connect() as c:                                   # (the refused attempts left the triggers enabled)
            assert schema_check.findings(c, db.model) == []
    finally:
        own.dispose()
        eng.dispose()


# ---- the upgrade ---------------------------------------------------------------------------------------------------------------
def test_upgrade_from_30_with_what_the_defects_recorded_keeps_every_row_and_stops_further_duplicates(new_twin):
    db = new_twin(target=30)
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    try:
        # --- version 30, the real defects: 12 sessions at once (twin 0028 / 0029 bodies) ---
        w = S.make_buildings(db, 1)[0]
        S12.attest(eng, w, OWNER)
        dup_accepts = H.race(eng, [H.bim_record_job(w, S12.bim_document(sha="31" * 32)) for _ in range(H.ACTORS)])
        assert all(r.ok for r in dup_accepts)
        current = S12.read(eng, w, "bim")["data"]["current_product_uid"]
        H.race(eng, [H.bim_withdraw_job(w, current) for _ in range(H.ACTORS)])
        cred = S.credential(eng)["credential_uid"]
        S.review(eng, cred)
        S.assign(eng, w, cred)
        legacy_doc = S.inspection_doc(cred)
        legacy = S.submit(eng, w, legacy_doc)["inspection_uid"]
        S.transition(eng, legacy, "under_review", REVIEWER, role="staff")
        H.race(eng, [H.transition_job(legacy, "professionally_verified") if i % 2 else H.transition_job(legacy, "rejected", REVIEWER, role="staff")
                     for i in range(H.ACTORS)])
        own = db.migration_engine()
        with own.begin() as c:
            # make the pre-existing duplicates CERTAIN (the races above produce them on most runs, not all): the owner
            # writes what the defect wrote — more withdrawals of the same product, a second 'submitted' event
            c.execute(text("""
                INSERT INTO bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                         profile, converter, converter_version, facts, supersedes_product_uid, development_data, request_id)
                SELECT gen_random_uuid(), b.asset_uid, b.subject, b.role, b.link_uid, 'withdrawn',
                       '[{"code": "bim.withdrawn_by_owner", "message": "what BIM-H02 recorded (TEST FIXTURE)"}]'::jsonb, b.ifc_sha256, b.ifc_bytes,
                       b.original_ref, b.profile, b.converter, b.converter_version, '{}'::jsonb, b.product_uid, true, 'req-legacy'
                  FROM bim_product b, generate_series(1, 3) WHERE b.product_uid = CAST(:p AS uuid)"""), {"p": current})
            c.execute(text("INSERT INTO inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, request_id) "
                           "VALUES (CAST(:i AS uuid), 'submitted', :a, 'user', 'inspector', 'what a double submission recorded (TEST FIXTURE)', 'req-legacy')"),
                      {"i": legacy, "a": INSPECTOR})
        own.dispose()
        withdrawals = H.one(db, "SELECT count(*) FROM bim_product WHERE status = 'withdrawn' AND supersedes_product_uid = CAST(:p AS uuid)", p=current)
        accepted = H.one(db, "SELECT count(*) FROM bim_product WHERE status = 'accepted'")
        assert withdrawals >= 4 and accepted >= 1
        assert H.one(db, "SELECT count(*) FROM inspection_event WHERE inspection_uid = CAST(:i AS uuid) AND state = 'submitted'", i=legacy) == 2
        before = dump(db)
        with db.superuser().connect() as c:
            assert schema_check.findings(c, db.model, expected_version=30) == []
            assert any("this release expects 0..31" in f for f in schema_check.findings(c, db.model))

        # --- the upgrade does not fail, and changes no row ---
        assert db.migrate() == [31] and db.migrate() == []
        assert dump(db) == before
        with db.superuser().connect() as c:
            assert schema_check.findings(c, db.model) == [] and P.audit(c, db.model) == []
            assert c.execute(text("SELECT sha256 FROM twin_schema_migrations WHERE version = 31")).scalar() == _sha(M31)
            for v, p in ((28, M28), (29, M29), (30, M30)):
                assert c.execute(text("SELECT sha256 FROM twin_schema_migrations WHERE version = :v"), {"v": v}).scalar() == _sha(p)
        # the surplus rows are tolerated BY NAME in the index predicate: every withdrawal but the earliest, the second 'submitted'
        idx = dict(q(db, "SELECT indexname, indexdef FROM pg_indexes WHERE indexname IN ('ux_bim_product_one_withdrawal', 'ux_inspection_event_one_submitted')"))
        surplus = [r[0] for r in H.q(db, "SELECT product_uid::text FROM bim_product WHERE status = 'withdrawn' ORDER BY recorded_at, product_uid")][1:]
        assert len(surplus) == withdrawals - 1 and all(u in idx["ux_bim_product_one_withdrawal"] for u in surplus)
        first_w = H.q(db, "SELECT product_uid::text FROM bim_product WHERE status = 'withdrawn' ORDER BY recorded_at, product_uid LIMIT 1")[0][0]
        assert first_w not in idx["ux_bim_product_one_withdrawal"]
        second_submitted = H.q(db, "SELECT event_uid::text FROM inspection_event WHERE inspection_uid = CAST(:i AS uuid) AND state = 'submitted' "
                                   "ORDER BY recorded_at, event_uid", i=legacy)
        assert second_submitted[1][0] in idx["ux_inspection_event_one_submitted"] and second_submitted[0][0] not in idx["ux_inspection_event_one_submitted"]
        for fn in DEFINERS:                                                    # the grants survived the re-issue
            assert q(db, "SELECT has_function_privilege('twin_reviewer', :f, 'EXECUTE'), has_function_privilege('twin_api', :f, 'EXECUTE'), "
                         "has_function_privilege('public', :f, 'EXECUTE')", f=fn) == [(True, False, False)], fn

        # --- on the upgraded database, with the legacy rows in place ---
        # the building whose history holds the duplicates: nothing is current (the latest row is a withdrawal); a repeat
        # of that withdrawal is a replay; a new product is accepted once by 12 sessions and withdrawn once by 12
        assert S12.read(eng, w, "bim")["data"]["current_product_uid"] is None
        res = H.race(eng, [H.bim_record_job(w, S12.bim_document(sha="32" * 32)) for _ in range(H.ACTORS)])
        assert all(r.ok for r in res) and len({r.value["product_uid"] for r in res}) == 1
        assert H.one(db, "SELECT count(*) FROM bim_product WHERE status = 'accepted'") == accepted + 1
        new = res[0].value["product_uid"]
        res = H.race(eng, [H.bim_withdraw_job(w, new) for _ in range(H.ACTORS)])
        assert all(r.ok for r in res) and len({r.value["withdrawal_uid"] for r in res}) == 1
        assert H.one(db, "SELECT count(*) FROM bim_product WHERE status = 'withdrawn' AND supersedes_product_uid = CAST(:p AS uuid)", p=new) == 1
        # an inspection recorded BEFORE 0031 still replays on its byte-identical document; a new one replays as the API retries it
        again = S.submit(eng, w, legacy_doc)
        assert again["replay"] is True and again["inspection_uid"] == legacy
        doc = S.inspection_doc(cred)
        res = H.race(eng, [H.submit_job(w, H.as_the_api_would(doc)) for _ in range(H.ACTORS)])
        assert all(r.ok for r in res) and len({r.value["inspection_uid"] for r in res}) == 1
        uid = res[0].value["inspection_uid"]
        S.transition(eng, uid, "under_review", REVIEWER, role="staff")
        res = H.race(eng, [H.transition_job(uid, "professionally_verified") if i % 2 else H.transition_job(uid, "rejected", REVIEWER, role="staff")
                           for i in range(H.ACTORS)])
        assert H.event_chain_problems(H.event_chain(db, uid)) == [] and len(H.event_chain(db, uid)) == 3
        # the legacy rows are still exactly what they were
        after = dump(db)
        for t in TABLES:
            assert set(before[t]) <= set(after[t]), t
    finally:
        eng.dispose()
