"""Hardening 2026-12-22, register part D4 — the DATABASE half: the thirteen SECURITY DEFINER functions of the owner path
(twin 0028; twin_condition_read as 0030 re-issued it) and of professional verification (twin 0029), seven of them
re-issued by twin 0031. What test_m12_condition_database.py, test_m13_access_control.py, test_m13_evidence_quality.py
and the 0028 / 0029 migration tests already prove is not repeated (the access matrix, table privileges per role, the
verified session being required, self-verification, forged professionally_verified). Added here, adversarially:

  * after the re-issue: every function is still SECURITY DEFINER, owned by the owner role, search_path pinned, EXECUTE
    for the review credential only (the ACL itself, not only has_function_privilege); the helpers they call — the lock
    included — are callable by NO runtime role; no runtime role can replace, alter or drop any of them, shadow a table
    through pg_temp, or take another role;
  * WHO is never an argument: identities forged inside the documents are ignored — every row carries the session's;
  * no success without its audit row: when the audit insert fails, the operation fails and NOTHING is committed;
    every success that is not a replay wrote exactly one audit row of the session's subject; a replay writes none
    and changes nothing;
  * unknown and unauthorised are one answer — code AND sentence — for every argument shape;
  * the designation is the Owner's: no runtime credential can write it;
  * the functions refuse to run where their lock would not protect them (REPEATABLE READ / SERIALIZABLE).
Every account, building, credential and file is a TEST FIXTURE in a disposable database."""
from __future__ import annotations

import datetime as dt
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P

from . import h16_db_support as H
from . import m12_support as S12
from . import m13_support as S
from .m13_support import INSPECTOR, OTHER_PRO, OWNER, REVIEWER, STRANGER

DEFINERS = tuple(P.TWIN_CONDITION_DEFINER_FUNCTIONS) + tuple(P.TWIN_PROFESSIONAL_DEFINER_FUNCTIONS)
# what the definer functions call with the owner's rights: nobody else may call them
HELPERS = ("twin_h16_lock(text, text)", "twin_h16_lock_key(text, text)", "twin_h16_assignment_in_force(uuid, text)", "twin_h16_owner_link_in_force(uuid, text)",
           "twin_condition_owner_context(text)", "twin_property_owner_link_in_force(uuid, text)", "twin_m13_session()",
           "twin_is_credential_reviewer(jsonb)", "twin_m13_building(text)", "twin_credential_in_force(uuid)",
           "twin_assignment_in_force(uuid, text)", "twin_inspection_files_required()")
RUNTIME = ("twin_api", "twin_reviewer", "twin_contributor", "twin_worker")
UNKNOWN_BUILDING = "wsp:building:" + "0" * 26


@pytest.fixture(scope="module")
def world(cluster, _twin_database_assertions):
    db = H.module_db(cluster)
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    w, w_other, w_empty = S.make_buildings(db, 3)
    S12.attest(eng, w, OWNER)
    S12.attest(eng, w_other, S12.OTHER_OWNER)
    cred = S.credential(eng)["credential_uid"]
    S.review(eng, cred)
    S.assign(eng, w, cred)
    files = [S.file_rec("inspection_report"), S.file_rec("site_photo")]
    ins = S.submit(eng, w, S.inspection_doc(cred, files))["inspection_uid"]
    yield {"db": db, "eng": eng, "w": w, "w_other": w_other, "w_empty": w_empty, "cred": cred, "inspection": ins,
           "file": files[0]["file_uid"]}
    eng.dispose()
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


def in_a_month() -> str:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)).isoformat()


def refusal(fn) -> tuple:
    """(SQLSTATE, the database's sentence) of a refused call — or ('allowed', value)."""
    try:
        return ("allowed", fn())
    except DBAPIError as exc:
        return (getattr(exc.orig, "pgcode", None), getattr(exc.orig.diag, "message_primary", str(exc.orig)))


def table_counts(db) -> dict:
    tables = (*P.TWIN_PROFESSIONAL_TABLES, "property_owner_link", "condition_submission", "bim_product", "attribute_assertion",
              "restricted_access_audit", "provenance", "dataset_generation", "processing_run")
    return {t: H.one(db, f"SELECT count(*) FROM {t}") for t in tables}


# ---- 1. what the functions ARE, after the re-issue ---------------------------------------------------------------------
@pytest.mark.parametrize("fn", DEFINERS)
def test_every_audited_function_is_still_a_pinned_owner_definer_for_the_review_credential_only(world, fn):
    db = world["db"]
    secdef, owner, config, acl, volatile = H.q(db, """
        SELECT p.prosecdef, pg_get_userbyid(p.proowner), array_to_string(p.proconfig, ','),
               (SELECT array_agg(pg_get_userbyid(a.grantee) || ':' || a.privilege_type || ':' || a.is_grantable ORDER BY 1)
                  FROM aclexplode(p.proacl) a), p.provolatile
          FROM pg_proc p WHERE p.oid = to_regprocedure(:f)""", f=fn)[0]
    assert secdef is True and owner == db.model.owner and volatile == "v"
    assert config == "search_path=pg_catalog, public, pg_temp"                 # pinned; pg_temp LAST (never searched first)
    # the ACL itself: the owner and the review credential, nobody else, PUBLIC not at all, no grant option
    assert acl == sorted([f"{db.model.owner}:EXECUTE:false", "twin_reviewer:EXECUTE:false"]), acl
    got = {r: H.one(db, "SELECT has_function_privilege(:r, :f, 'EXECUTE')", r=r, f=fn) for r in (*RUNTIME, db.model.backup)}
    assert got == {"twin_api": False, "twin_reviewer": True, "twin_contributor": False, "twin_worker": False, db.model.backup: False}


def test_the_role_model_lists_exactly_these_functions_and_the_privilege_audit_is_clean(world):
    db = world["db"]
    listed = {f for f, roles in db.model.definer_functions if roles == ("twin_reviewer",)}
    assert set(DEFINERS) <= listed
    # every SECURITY DEFINER function a runtime role may call is one the model lists (0031 added none)
    callable_definers = {r[0] for r in H.q(db, """
        SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'public' AND p.prosecdef
           AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.classid = 'pg_proc'::regclass AND d.deptype = 'e')   -- not PostGIS's own
           AND (has_function_privilege('twin_reviewer', p.oid, 'EXECUTE')
               OR has_function_privilege('twin_api', p.oid, 'EXECUTE') OR has_function_privilege('twin_worker', p.oid, 'EXECUTE')
               OR has_function_privilege('twin_contributor', p.oid, 'EXECUTE'))""")}
    model = {H.one(db, "SELECT to_regprocedure(:f)::text", f=f) for f, _roles in db.model.definer_functions}
    assert callable_definers <= model, callable_definers - model
    with db.superuser().connect() as c:
        assert P.audit(c, db.model) == []


@pytest.mark.parametrize("fn", HELPERS)
def test_no_runtime_role_and_not_public_may_call_a_helper_of_the_audited_functions(world, fn):
    db = world["db"]
    assert H.one(db, "SELECT to_regprocedure(:f) IS NOT NULL", f=fn), fn
    for role in (*RUNTIME, db.model.backup, "public"):
        assert H.one(db, "SELECT has_function_privilege(:r, :f, 'EXECUTE')", r=role, f=fn) is False, (role, fn)


@pytest.mark.parametrize("role", RUNTIME)
def test_no_runtime_role_can_change_shadow_or_bypass_the_functions(world, role):
    db = world["db"]
    eng = db.engine(role)
    lock_key = "SELECT pg_advisory_xact_lock(twin_h16_lock_key('bim', 'x'))"
    attempts = [
        "CREATE OR REPLACE FUNCTION public.twin_m13_session() RETURNS jsonb LANGUAGE sql AS $$ SELECT '{\"sub\": \"forged\", \"rol\": \"admin\"}'::jsonb $$",
        "CREATE OR REPLACE FUNCTION public.twin_verified_session() RETURNS jsonb LANGUAGE sql AS $$ SELECT '{\"sub\": \"forged\", \"rol\": \"admin\"}'::jsonb $$",
        "CREATE FUNCTION public.h16_forged() RETURNS integer LANGUAGE sql AS $$ SELECT 1 $$",
        "ALTER FUNCTION public.twin_inspection_transition(uuid, text, text, text) SECURITY INVOKER",
        "ALTER FUNCTION public.twin_bim_record(text, jsonb, text) SET search_path = pg_temp, public",
        "ALTER FUNCTION public.twin_bim_record(text, jsonb, text) OWNER TO " + role,
        "DROP FUNCTION public.twin_h16_lock(text, text)",
        "DROP TRIGGER trg_inspection_event_h16_path ON public.inspection_event",
        "ALTER TABLE public.bim_product DISABLE TRIGGER trg_bim_product_h16_history",
        "DROP INDEX public.ux_bim_product_one_withdrawal",
        "CREATE TEMP TABLE inspection_event (LIKE public.inspection_event)",          # a pg_temp shadow of a table the functions read
        "CREATE TEMP TABLE twin_operator_designation (subject text, capability text, action text, valid_until timestamptz, recorded_at timestamptz, designation_uid uuid)",
        "SET ROLE " + db.model.owner,
        "SET SESSION AUTHORIZATION " + db.model.owner,
        "SET session_replication_role = replica",                                     # would switch every trigger off
        "SELECT twin_h16_lock('bim', 'x')", lock_key,
        "INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
        "VALUES ('weespas-forged-0001', 'credential_review', 'designate', 'forged', 'forged')",
        "UPDATE twin_operator_designation SET action = 'designate'", "DELETE FROM twin_operator_designation",
        "DELETE FROM restricted_access_audit", "UPDATE restricted_access_audit SET subject = 'x'",
    ]
    try:
        for sql in attempts:
            with pytest.raises(DBAPIError) as ei:
                with eng.begin() as c:
                    c.execute(text(sql))
            assert getattr(ei.value.orig, "pgcode", None) in ("42501", "23001"), (role, sql, str(ei.value.orig)[:200])
    finally:
        eng.dispose()
    assert H.one(db, "SELECT count(*) FROM twin_operator_designation WHERE subject = 'weespas-forged-0001'") == 0


# ---- 2. WHO is the session, never an argument ---------------------------------------------------------------------------
def test_identities_forged_inside_the_documents_are_ignored_every_row_carries_the_sessions(world):
    db, eng = world["db"], world["eng"]
    forged = {"subject": "weespas-forged-0001", "sub": "weespas-forged-0001", "role": "admin", "rol": "admin",
              "inspector_subject": "weespas-forged-0001", "reviewer_subject": "weespas-forged-0001", "reviewer_role": "admin",
              "assigned_by_subject": "weespas-forged-0001", "professional_subject": "weespas-forged-0001",
              "actor_subject": "weespas-forged-0001", "uploaded_by": "weespas-forged-0001", "recorded_by": "postgres",
              "development_data": False, "link_uid": str(uuid.uuid4())}
    w = S.make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    cdoc = {**S12.submission([{"attribute": "construction_year", "value": 2003, "unit": "year"}]), **forged}
    S12.submit(eng, w, cdoc)
    S12.bim_record(eng, w, {**S12.bim_document(sha="f1" * 32), **forged})
    cred_doc = {"credential_uid": str(uuid.uuid4()), "profession": "architect", "body": "Board of Registration (TEST FIXTURE)",
                "registration_number": f"TEST/{uuid.uuid4().hex[:8]}", "expires_on": str(S.TODAY.replace(year=S.TODAY.year + 2)),
                "file": {**S.file_rec("credential_document"), "uploaded_by": "weespas-forged-0001"}, **forged}
    cred = S.call(eng, "SELECT twin_professional_credential_submit(CAST(:d AS jsonb), true, 'req-h16-forged')", {"d": H.j(cred_doc)},
                  OTHER_PRO, S.PRO_ROLE)["credential_uid"]
    rj = H.review_job(cred, "verified", extra=forged)
    S.call(eng, rj.sql, rj.params, REVIEWER, "staff")
    aj = H.assign_job(w, cred, valid_until=in_a_month())
    aj.params["d"] = H.j({**json.loads(aj.params["d"]), **forged})
    S.call(eng, aj.sql, aj.params, OWNER)
    idoc = {**S.inspection_doc(cred), **forged}
    uid = S.submit(eng, w, idoc, OTHER_PRO)["inspection_uid"]
    S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    rows = H.q(db, """
        SELECT 'condition_submission', subject, role FROM condition_submission s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w
        UNION ALL SELECT 'bim_product', subject, role FROM bim_product b JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w
        UNION ALL SELECT 'professional_credential', subject, role FROM professional_credential WHERE credential_uid = CAST(:c AS uuid)
        UNION ALL SELECT 'evidence_file(credential)', uploaded_by, 'user' FROM evidence_file WHERE credential_uid = CAST(:c AS uuid)
        UNION ALL SELECT 'professional_credential_review', reviewer_subject, reviewer_role FROM professional_credential_review WHERE credential_uid = CAST(:c AS uuid)
        UNION ALL SELECT 'inspection_assignment', assigned_by_subject, assigned_by_role FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w
        UNION ALL SELECT 'inspection_assignment(professional)', professional_subject, 'user' FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w
        UNION ALL SELECT 'inspection_record', inspector_subject, inspector_role FROM inspection_record WHERE inspection_uid = CAST(:i AS uuid)
        UNION ALL SELECT 'evidence_file(inspection)', uploaded_by, 'user' FROM evidence_file WHERE inspection_uid = CAST(:i AS uuid)
        UNION ALL SELECT 'inspection_event', actor_subject, actor_role FROM inspection_event WHERE inspection_uid = CAST(:i AS uuid)
        ORDER BY 1, 2""", w=w, c=cred, i=uid)
    assert rows == sorted([
        ("bim_product", OWNER, "user"), ("condition_submission", OWNER, "user"), ("evidence_file(credential)", OTHER_PRO, "user"),
        ("evidence_file(inspection)", OTHER_PRO, "user"), ("inspection_assignment", OWNER, "user"),
        ("inspection_assignment(professional)", OTHER_PRO, "user"), ("inspection_event", OTHER_PRO, "user"),
        ("inspection_event", REVIEWER, "staff"), ("inspection_record", OTHER_PRO, "user"),
        ("professional_credential", OTHER_PRO, "user"), ("professional_credential_review", REVIEWER, "staff")]), rows
    for t in ("condition_submission", "bim_product", "professional_credential", "professional_credential_review", "inspection_record",
              "evidence_file", "inspection_assignment"):
        col = {"inspection_assignment": "assigned_by_subject", "professional_credential_review": "reviewer_subject",
               "inspection_record": "inspector_subject", "evidence_file": "uploaded_by"}.get(t, "subject")
        assert H.one(db, f"SELECT count(*) FROM {t} WHERE {col} = 'weespas-forged-0001'") == 0, t
    assert H.one(db, "SELECT count(*) FROM restricted_access_audit WHERE subject = 'weespas-forged-0001' OR role = 'admin'") == 0
    # development_data is the DATABASE's reading of the identity (a simulated building), not the document's "false"
    assert H.q(db, "SELECT DISTINCT development_data FROM bim_product b JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == [(True,)]
    assert H.q(db, "SELECT development_data FROM inspection_record WHERE inspection_uid = CAST(:i AS uuid)", i=uid) == [(True,)]


def test_without_a_verified_session_no_function_does_anything(world):
    db, eng = world["db"], world["eng"]
    before = table_counts(db)
    w, cred, ins, f = world["w"], world["cred"], world["inspection"], world["file"]
    calls = [
        lambda: S12.attest(eng, w, None), lambda: S12.submit(eng, w, S12.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}]), None),
        lambda: S12.read(eng, w, "condition", None), lambda: S12.bim_record(eng, w, S12.bim_document(), None),
        lambda: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', 'r')", {"w": w, "p": str(uuid.uuid4())}, None),
        lambda: S.credential(eng, None), lambda: S.review(eng, cred, reviewer=None), lambda: S.assign(eng, w, cred, owner=None),
        lambda: S.submit(eng, w, S.inspection_doc(cred), None), lambda: S.transition(eng, ins, "under_review", None),
        lambda: S.read(eng, w, None), lambda: S.file_access(eng, f, None), lambda: S.professional_read(eng, "mine", None)]
    assert len(calls) == len(DEFINERS)
    for call in calls:
        code, message = refusal(call)
        assert code == "42501" and "no verified session" in message, (code, message)
    assert table_counts(db) == before


# ---- 3. no success without its audit row ---------------------------------------------------------------------------------
def test_when_the_audit_row_cannot_be_written_the_operation_fails_and_nothing_is_committed(new_twin):
    """In a disposable database the owner makes the audit insert of ONE marked request fail (a trigger on
    restricted_access_audit). Every function that writes an audit row then fails — and leaves no row anywhere."""
    db = new_twin()
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    try:
        w = S.make_buildings(db, 1)[0]
        S12.attest(eng, w, OWNER)
        cred = S.credential(eng)["credential_uid"]
        S.review(eng, cred)
        S.assign(eng, w, cred)
        files = [S.file_rec("inspection_report")]
        ins = S.submit(eng, w, S.inspection_doc(cred, files))["inspection_uid"]
        S12.bim_record(eng, w, S12.bim_document(sha="c1" * 32))
        own = db.migration_engine()
        with own.begin() as c:
            c.execute(text("""CREATE FUNCTION h16_audit_fails() RETURNS trigger LANGUAGE plpgsql AS $$
                              BEGIN IF NEW.request_id = 'h16-audit-fails' THEN RAISE EXCEPTION 'TEST: the audit row cannot be written' USING ERRCODE = 'P0001'; END IF;
                                    RETURN NEW; END $$"""))
            c.execute(text("CREATE TRIGGER trg_h16_audit_fails BEFORE INSERT ON restricted_access_audit FOR EACH ROW EXECUTE FUNCTION h16_audit_fails()"))
        own.dispose()
        R = "h16-audit-fails"
        other = S.credential(eng, OTHER_PRO)["credential_uid"]
        new_w = S.make_buildings(db, 1)[0]
        cred_doc = {"credential_uid": str(uuid.uuid4()), "profession": "architect", "body": "Board of Registration (TEST FIXTURE)",
                    "registration_number": "TEST/h16", "expires_on": str(S.TODAY.replace(year=S.TODAY.year + 2)), "file": S.file_rec("credential_document")}
        calls = {
            "twin_condition_owner_attest": lambda: S12.attest(eng, new_w, OWNER, request_id=R),
            "twin_condition_submit": lambda: S12.submit(eng, w, S12.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}]), request_id=R),
            "twin_condition_read": lambda: S12.read(eng, w, "condition", request_id=R),
            "twin_bim_record": lambda: S12.bim_record(eng, w, S12.bim_document(sha="c2" * 32), request_id=R),
            "twin_bim_record(rejected)": lambda: S12.bim_record(eng, w, S12.bim_document("rejected", sha="c3" * 32), request_id=R),
            "twin_bim_withdraw": lambda: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', :r)",
                                                {"w": w, "p": H.bim_chain(db, w)[-1]["product_uid"], "r": R}),
            "twin_professional_credential_submit": lambda: S.call(eng, "SELECT twin_professional_credential_submit(CAST(:d AS jsonb), true, :r)",
                                                                  {"d": H.j(cred_doc), "r": R}, STRANGER, "user"),
            "twin_professional_credential_review": lambda: S.call(eng, "SELECT twin_professional_credential_review(CAST(:c AS uuid), CAST(:d AS jsonb), :r)",
                                                                  {"c": other, "d": H.j({"decision": "rejected", "method": "document_review", "reason": "TEST FIXTURE"}), "r": R}, REVIEWER, "staff"),
            "twin_inspection_assign": lambda: S.call(eng, "SELECT twin_inspection_assign(:w, CAST(:d AS jsonb), true, :r)",
                                                     {"w": w, "d": H.j({"action": "withdraw", "credential_uid": cred, "scope": "TEST FIXTURE"}), "r": R}, OWNER),
            "twin_inspection_submit": lambda: S.call(eng, "SELECT twin_inspection_submit(:w, CAST(:d AS jsonb), true, :r)",
                                                     {"w": w, "d": H.j(S.inspection_doc(cred)), "r": R}, INSPECTOR),
            "twin_inspection_transition": lambda: S.call(eng, "SELECT twin_inspection_transition(CAST(:i AS uuid), 'under_review', 'TEST FIXTURE', :r)",
                                                         {"i": ins, "r": R}, REVIEWER, "staff"),
            "twin_inspection_read": lambda: S.call(eng, "SELECT twin_inspection_read(:w, 'TEST FIXTURE read', :r)", {"w": w, "r": R}, OWNER),
            "twin_evidence_file_access": lambda: S.call(eng, "SELECT twin_evidence_file_access(CAST(:f AS uuid), 'TEST FIXTURE read', false, :r)",
                                                        {"f": files[0]["file_uid"], "r": R}, OWNER),
            "twin_professional_read": lambda: S.call(eng, "SELECT twin_professional_read('mine', 'TEST FIXTURE read', :r)", {"r": R}, INSPECTOR),
        }
        assert {k.split("(")[0] for k in calls} == {f.split("(")[0] for f in DEFINERS}
        before = table_counts(db)
        for name, call in calls.items():
            code, message = refusal(call)
            assert code == "P0001" and "the audit row cannot be written" in message, (name, code, message)
            assert table_counts(db) == before, name                             # nothing: no product, no review, no event, no file row
        # and with the audit working again, each of them succeeds and writes exactly ONE audit row of the session's subject
        own = db.migration_engine()
        with own.begin() as c:
            c.execute(text("DROP TRIGGER trg_h16_audit_fails ON restricted_access_audit"))
        own.dispose()
        subject_of = {"twin_professional_credential_submit": STRANGER, "twin_professional_credential_review": REVIEWER,
                      "twin_inspection_submit": INSPECTOR, "twin_inspection_transition": REVIEWER, "twin_professional_read": INSPECTOR}
        order = [k for k in calls if k != "twin_inspection_assign"] + ["twin_inspection_assign"]     # the withdrawal last
        for name in order:
            n0 = H.one(db, "SELECT count(*) FROM restricted_access_audit WHERE request_id = :r", r=R)
            calls[name]()
            rows = H.q(db, "SELECT subject FROM restricted_access_audit WHERE request_id = :r ORDER BY at DESC", r=R)
            assert len(rows) == n0 + 1 and rows[0][0] == subject_of.get(name.split("(")[0], OWNER), (name, len(rows) - n0)
    finally:
        eng.dispose()


def test_a_replay_changes_nothing_and_writes_no_audit_row(world):
    db, eng = world["db"], world["eng"]
    w = S.make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    cred = S.credential(eng, OTHER_PRO)["credential_uid"]
    cdoc = S12.submission([{"attribute": "construction_year", "value": 2004, "unit": "year"}])
    idoc = S.inspection_doc(cred)
    rj, aj = H.review_job(cred, "verified"), H.assign_job(w, cred, valid_until=in_a_month())
    steps = [lambda: S.call(eng, rj.sql, rj.params, REVIEWER, "staff"), lambda: S.call(eng, aj.sql, aj.params, OWNER),
             lambda: S12.submit(eng, w, cdoc), lambda: S12.bim_record(eng, w, S12.bim_document(sha="d1" * 32)),
             lambda: S.submit(eng, w, H.as_the_api_would(idoc), OTHER_PRO),
             lambda: S12.attest(eng, w, OWNER)]
    firsts = [s() for s in steps]
    uid = firsts[4]["inspection_uid"]
    steps.append(lambda: S.transition(eng, uid, "under_review", REVIEWER, role="staff"))
    firsts.append(steps[-1]())

    def replayed(steps, firsts):
        before = table_counts(db)
        for step, first in zip(steps, firsts):
            again = step()
            assert again.get("replay") is True or again.get("renewed") is False, again
            for key in ("review_uid", "assignment_uid", "submission_uid", "product_uid", "inspection_uid", "link_uid", "withdrawal_uid"):
                assert again.get(key) == first.get(key), key
        assert table_counts(db) == before
    replayed(steps, firsts)
    wd = lambda: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', 'r')", {"w": w, "p": firsts[3]["product_uid"]})   # noqa: E731
    replayed([wd], [wd()])                                                     # (afterwards the same bytes would be a NEW product)


# ---- 4. unknown and unauthorised: one answer ----------------------------------------------------------------------------------
def test_unknown_and_unauthorised_are_one_answer_for_every_argument_shape(world):
    eng, w, w_other, w_empty = world["eng"], world["w"], world["w_other"], world["w_empty"]
    ins, f, cred = world["inspection"], world["file"], world["cred"]
    ghost = str(uuid.uuid4())

    def same(make, known, unknown, *, expect: str | None = "42501"):
        a, b = refusal(lambda: make(known)), refusal(lambda: make(unknown))
        assert a == b and a[0] != "allowed", (a, b)
        if expect:
            assert a[0] == expect, a
    # an inspection: the stranger, another building's owner, an unassigned professional — every target, every reason shape
    for who, role in ((STRANGER, "user"), (S12.OTHER_OWNER, "user"), (OTHER_PRO, "user"), (S.PLAIN_STAFF, "staff")):
        for to in ("under_review", "professionally_verified", "rejected", "contested"):
            same(lambda i: S.transition(eng, i, to, who, role=role), ins, ghost)
        for to, reason in (("published", "TEST FIXTURE"), ("", "TEST FIXTURE"), ("under_review", ""), ("under_review", "x")):
            same(lambda i: S.transition(eng, i, to, who, role=role, reason=reason), ins, ghost, expect="22023")
        same(lambda x: S.file_access(eng, x, who, role=role), f, ghost)
        same(lambda x: S.file_access(eng, x, who, role=role, break_glass=True, reason="TEST FIXTURE: a long enough reason"), f, ghost)
        same(lambda x: S.file_access(eng, x, who, role=role, reason=""), f, ghost, expect="22023")
        # a building: with inspections, without any, and one that does not exist
        for known in (w, w_empty):
            same(lambda x: S.read(eng, x, who, role=role), known, UNKNOWN_BUILDING)
            same(lambda x: S.submit(eng, x, S.inspection_doc(cred), who, role=role), known, UNKNOWN_BUILDING)
            same(lambda x: S.assign(eng, x, cred, owner=who), known, UNKNOWN_BUILDING)
            same(lambda x: S12.read(eng, x, "bim", who, role=role), known, UNKNOWN_BUILDING)
            same(lambda x: S12.bim_record(eng, x, S12.bim_document(), who, role=role), known, UNKNOWN_BUILDING)
            same(lambda x: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', 'r')", {"w": x, "p": ghost}, who, role),
                 known, UNKNOWN_BUILDING)
        # a credential: someone who is not a designated reviewer learns nothing about which credentials exist
        same(lambda x: S.review(eng, x, reviewer=who, role=role), cred, ghost)
    # the owner of ANOTHER building withdrawing: a product of someone else's building and one that does not exist
    product = S12.bim_record(eng, w, S12.bim_document(sha="e1" * 32))["product_uid"]
    S12.bim_record(eng, w_other, S12.bim_document(sha="e2" * 32), S12.OTHER_OWNER)
    same(lambda p: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', 'r')", {"w": w_other, "p": p}, S12.OTHER_OWNER),
         product, ghost, expect="23001")


# ---- 5. where the lock would not protect, the functions refuse ---------------------------------------------------------------
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_serialised_functions_refuse_a_transaction_that_would_not_see_what_the_lock_holder_committed(world, isolation):
    db, base = world["db"], world["eng"]
    eng = S.owner_engine(db).execution_options(isolation_level=isolation)
    w, cred, ins = world["w"], world["cred"], world["inspection"]
    before = table_counts(db)
    try:
        calls = [lambda: S12.attest(eng, world["w_empty"], OWNER),
                 lambda: S12.submit(eng, w, S12.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}])),
                 lambda: S12.bim_record(eng, w, S12.bim_document(sha="b7" * 32)),
                 lambda: S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE', 'r')", {"w": w, "p": str(uuid.uuid4())}),
                 lambda: S.review(eng, cred, "suspended"), lambda: S.assign(eng, w, cred),
                 lambda: S.submit(eng, w, S.inspection_doc(cred)), lambda: S.transition(eng, ins, "under_review", REVIEWER, role="staff")]
        for call in calls:
            code, message = refusal(call)
            assert code == "0A000" and "READ COMMITTED" in message, (code, message)
    finally:
        eng.dispose()
    assert table_counts(db) == before
    assert S.professional_read(base, "mine", INSPECTOR)["section"] == "mine"       # (reads take no lock and are unaffected)

