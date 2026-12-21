"""M13-CORE-2 — access control PER EVIDENCE CATEGORY (07 §2 M13 row; 06 §2 C2 / C3 / C5, §3 access categories), at the
DATABASE, as the real restricted roles on a disposable PostgreSQL + PostGIS cluster (twin 0029).

For each category — credential_document (C2), site_photo (C3), inspection_report (C5), measurement_record (C5) — and
each actor of the role model, who may CREATE, READ and VERIFY, exactly as PE.twin.inspection.contract.ACCESS_MATRIX
states it. Every allowed read is audited; every refusal is one answer that says nothing about the record; no runtime
credential reads or writes the tables directly. Every account, credential, building and file is a SYNTHETIC fixture."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin.inspection import contract as C

from . import m12_support as S12
from . import m13_support as S
from .conftest import TwinDB, provision
from .m13_support import FORMER_PRO, INSPECTOR, OTHER_OWNER, OTHER_PRO, OWNER, PLAIN_STAFF, REVIEWER, STRANGER

# actor → (subject, session role); None subject = no verified session at all
ACTORS = {
    "owner": (OWNER, "user"),                   # ownership link in force for the building
    "other_owner": (OTHER_OWNER, "user"),       # ownership link in force for ANOTHER building
    "inspector": (INSPECTOR, "user"),           # verified credential, assigned to the building, author of the inspection
    "unassigned_pro": (OTHER_PRO, "user"),      # verified credential, assigned to another building only
    "former_pro": (FORMER_PRO, "user"),         # verified credential, assignment to the building withdrawn
    "reviewer": (REVIEWER, "staff"),            # staff + Owner designation credential_review (test fixture)
    "plain_staff": (PLAIN_STAFF, "staff"),      # staff, not designated
    "admin_undesignated": ("weespas-admin-0001", "admin"),
    "stranger": (STRANGER, "user"),
    "no_session": (None, "user"),
}
# the matrix of the contract, by actor: which reads of which category succeed
READ_ALLOWED = {
    "credential_document": {"inspector", "reviewer"},
    "site_photo": {"owner", "inspector"},                   # the reviewer: break-glass only (below)
    "inspection_report": {"owner", "inspector", "reviewer"},
    "measurement_record": {"owner", "inspector", "reviewer"},
}
CREATE_ALLOWED = {"inspector"}                              # inspection categories
VERIFY_INSPECTION = {"inspector"}                           # attest professionally_verified (credential + assignment in force)
VERIFY_CREDENTIAL = {"reviewer"}


@pytest.fixture(scope="module")
def world(cluster):
    name = "twin_m13a_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    S.designate_reviewer(db)
    eng = S.owner_engine(db)
    w, w2 = S.make_buildings(db, 2)
    S12.attest(eng, w, OWNER)
    S12.attest(eng, w2, OTHER_OWNER)
    creds = {}
    for who in (INSPECTOR, OTHER_PRO, FORMER_PRO):
        creds[who] = S.credential(eng, who)["credential_uid"]
        S.review(eng, creds[who])
    S.assign(eng, w, creds[INSPECTOR])
    S.assign(eng, w2, creds[OTHER_PRO], owner=OTHER_OWNER)
    S.assign(eng, w, creds[FORMER_PRO])
    S.assign(eng, w, creds[FORMER_PRO], action="withdraw")
    files = {c: S.file_rec(c) for c in C.INSPECTION_CATEGORIES}
    ins = S.submit(eng, w, S.inspection_doc(creds[INSPECTOR], list(files.values())))
    doc_file = q(db, "SELECT file_uid::text FROM evidence_file WHERE credential_uid = CAST(:c AS uuid)", c=creds[INSPECTOR])[0][0]
    file_of = {"credential_document": doc_file, **{c: f["file_uid"] for c, f in files.items()}}
    yield {"db": db, "eng": eng, "w": w, "w2": w2, "creds": creds, "inspection": ins["inspection_uid"], "file_of": file_of}
    eng.dispose()
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def q(db, sql: str, **kw):
    e = db.migration_engine()
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def outcome(fn, *a, **kw) -> str:
    try:
        fn(*a, **kw)
        return "allowed"
    except DBAPIError as exc:
        code = getattr(exc.orig, "pgcode", None)
        return "refused" if code == "42501" else f"error {code}: {str(exc.orig)[:200]}"


def audit_count(db, request_id: str) -> int:
    return q(db, "SELECT count(*) FROM restricted_access_audit WHERE request_id = :r", r=request_id)[0][0]


# ---- READ, per category, per actor ------------------------------------------------------------------------------------
@pytest.mark.parametrize("category", list(READ_ALLOWED))
@pytest.mark.parametrize("actor", list(ACTORS))
def test_read_per_category(world, category, actor):
    subject, role = ACTORS[actor]
    before = audit_count(world["db"], "req-file")
    got = outcome(S.file_access, world["eng"], world["file_of"][category], subject, role=role)
    want = "allowed" if actor in READ_ALLOWED[category] else "refused"
    assert got == want, (actor, category, got)
    assert audit_count(world["db"], "req-file") == before + (1 if want == "allowed" else 0)   # every allowed read is audited


def test_the_reviewer_reads_a_c3_photo_only_as_an_audited_break_glass_read(world):
    f = world["file_of"]["site_photo"]
    assert outcome(S.file_access, world["eng"], f, REVIEWER, role="staff") == "refused"
    assert outcome(S.file_access, world["eng"], f, REVIEWER, role="staff", break_glass=True, reason="short") == "refused"
    out = S.file_access(world["eng"], f, REVIEWER, role="staff", break_glass=True, reason="dispute review of record (TEST)")
    assert out["capacity"] == "break_glass"
    assert q(world["db"], "SELECT count(*) FROM restricted_access_audit WHERE action = 'evidence.file.read.break_glass' AND subject = :s",
             s=REVIEWER)[0][0] >= 1
    # break-glass is not a key for the other actors
    for actor in ("plain_staff", "stranger", "unassigned_pro"):
        s, r = ACTORS[actor]
        assert outcome(S.file_access, world["eng"], f, s, role=r, break_glass=True, reason="dispute review of record (TEST)") == "refused"


@pytest.mark.parametrize("actor", list(ACTORS))
def test_listing_the_inspections_of_a_building(world, actor):
    subject, role = ACTORS[actor]
    got = outcome(S.read, world["eng"], world["w"], subject, role=role)
    assert got == ("allowed" if actor in {"owner", "inspector", "reviewer"} else "refused"), (actor, got)


def test_one_answer_for_no_such_record_and_not_yours(world):
    for fn, args in ((S.file_access, (str(uuid.uuid4()),)), (S.file_access, (world["file_of"]["inspection_report"],))):
        with pytest.raises(DBAPIError) as ei:
            fn(world["eng"], *args, STRANGER)
        assert "this file is not available to this account" in str(ei.value.orig)
    unknown = S.make_buildings(world["db"], 1)[0]
    for w in (unknown, world["w"]):
        with pytest.raises(DBAPIError) as ei:
            S.read(world["eng"], w, STRANGER)
        assert "these records are not available to this account" in str(ei.value.orig)


# ---- CREATE, per category, per actor ----------------------------------------------------------------------------------
@pytest.mark.parametrize("category", list(C.INSPECTION_CATEGORIES))
@pytest.mark.parametrize("actor", list(ACTORS))
def test_create_inspection_evidence_per_category(world, category, actor):
    subject, role = ACTORS[actor]
    cred = world["creds"].get(subject) or world["creds"][INSPECTOR]
    doc = S.inspection_doc(cred, [S.file_rec(category)])
    got = outcome(S.submit, world["eng"], world["w"], doc, subject, role=role)
    assert got == ("allowed" if actor in CREATE_ALLOWED else "refused"), (actor, category, got)


def test_create_with_someone_elses_credential_is_refused(world):
    """An assigned professional cannot file under another professional's credential."""
    doc = S.inspection_doc(world["creds"][OTHER_PRO])
    assert outcome(S.submit, world["eng"], world["w"], doc, INSPECTOR) == "refused"


@pytest.mark.parametrize("actor", [a for a in ACTORS if a != "no_session"])
def test_create_credential_document_records_the_callers_own_credential_only(world, actor):
    subject, role = ACTORS[actor]
    out = S.call(world["eng"], "SELECT twin_professional_credential_submit(CAST(:d AS jsonb), true, 'req-cred-own')",
                 {"d": S._j({"credential_uid": str(uuid.uuid4()), "profession": "architect", "body": "TEST FIXTURE body",
                             "registration_number": "TEST/OWN", "expires_on": str(S.TODAY.replace(year=S.TODAY.year + 1)),
                             "file": S.file_rec("credential_document"), "subject": OWNER})}, subject, role)
    assert q(world["db"], "SELECT subject FROM professional_credential WHERE credential_uid = CAST(:c AS uuid)",
             c=out["credential_uid"]) == [(subject,)]                # the "subject" field of the document is ignored


def test_create_credential_document_needs_a_session(world):
    assert outcome(S.credential, world["eng"], None) == "refused"


# ---- VERIFY, per category, per actor ----------------------------------------------------------------------------------
@pytest.mark.parametrize("actor", list(ACTORS))
def test_verify_credential_document(world, actor):
    subject, role = ACTORS[actor]
    cred = S.credential(world["eng"], "weespas-pro-09" + uuid.uuid4().hex[:4])["credential_uid"]
    got = outcome(S.review, world["eng"], cred, reviewer=subject, role=role)
    assert got == ("allowed" if actor in VERIFY_CREDENTIAL else "refused"), (actor, got)
    # and never one's own
    if actor in VERIFY_CREDENTIAL:
        own = S.credential(world["eng"], subject)["credential_uid"]
        assert outcome(S.review, world["eng"], own, reviewer=subject, role=role) == "refused"


@pytest.mark.parametrize("actor", list(ACTORS))
def test_verify_inspection_evidence(world, actor):
    """Attesting an inspection professionally_verified covers its site photos, reports and measurement records."""
    subject, role = ACTORS[actor]
    ins = S.submit(world["eng"], world["w"], S.inspection_doc(world["creds"][INSPECTOR],
                                                              [S.file_rec(c) for c in C.INSPECTION_CATEGORIES]))
    S.transition(world["eng"], ins["inspection_uid"], "under_review", REVIEWER, role="staff")
    got = outcome(S.transition, world["eng"], ins["inspection_uid"], "professionally_verified", subject, role=role)
    assert got == ("allowed" if actor in VERIFY_INSPECTION else "refused"), (actor, got)


def test_a_second_assigned_professional_may_attest_and_the_reviewer_may_not(world):
    second = "weespas-pro-0399"
    cred = S.credential(world["eng"], second)["credential_uid"]
    S.review(world["eng"], cred)
    S.assign(world["eng"], world["w"], cred)
    ins = S.submit(world["eng"], world["w"], S.inspection_doc(world["creds"][INSPECTOR]))
    S.transition(world["eng"], ins["inspection_uid"], "under_review", REVIEWER, role="staff")
    assert outcome(S.transition, world["eng"], ins["inspection_uid"], "professionally_verified", REVIEWER, role="staff") == "refused"
    assert S.transition(world["eng"], ins["inspection_uid"], "professionally_verified", second)["actor_capacity"] == "assigned_professional"
    # the owner may contest a verified inspection; a stranger may not
    assert outcome(S.transition, world["eng"], ins["inspection_uid"], "contested", STRANGER) == "refused"
    assert S.transition(world["eng"], ins["inspection_uid"], "contested", OWNER, role="user")["actor_capacity"] == "owner"


def test_the_assignment_is_the_owners_and_time_boxed(world):
    """Only the owner of the building assigns; an assignment needs an end; a withdrawn one ends access at once."""
    cred = world["creds"][OTHER_PRO]
    for actor in ("other_owner", "inspector", "reviewer", "plain_staff", "stranger", "no_session"):
        s, r = ACTORS[actor]
        assert outcome(S.call, world["eng"], "SELECT twin_inspection_assign(:w, CAST(:d AS jsonb), true, 'r')",
                       {"w": world["w"], "d": S._j({"action": "assign", "credential_uid": cred, "scope": "TEST scope",
                                                    "valid_until": "2099-01-01T00:00:00Z"})}, s, r) == "refused", actor
    with pytest.raises(DBAPIError, match="time-boxed"):
        S.call(world["eng"], "SELECT twin_inspection_assign(:w, CAST(:d AS jsonb), true, 'r')",
               {"w": world["w"], "d": S._j({"action": "assign", "credential_uid": cred, "scope": "TEST scope"})}, OWNER, "user")
    # the former professional held access while assigned, and has none now (READ_ALLOWED excludes former_pro above)
    assert q(world["db"], "SELECT count(*) FROM inspection_assignment WHERE professional_subject = :s", s=FORMER_PRO) == [(2,)]


def test_production_refuses_development_identities(world):
    doc = S.inspection_doc(world["creds"][INSPECTOR])
    with pytest.raises(DBAPIError, match="development identity is refused"):
        S.submit(world["eng"], world["w"], doc, allow_development=False)


# ---- no runtime credential touches the tables directly ---------------------------------------------------------------
@pytest.mark.parametrize("role", ["twin_api", "twin_reviewer", "twin_contributor", "twin_worker"])
@pytest.mark.parametrize("table", list(P.TWIN_PROFESSIONAL_TABLES))
def test_no_runtime_credential_reads_or_writes_the_tables(world, role, table):
    """The API's credentials (read, review, contribution) cannot even SELECT; the registrar (worker) reads, as for every
    owner-controlled table (0028), and writes nothing — only the audited functions write, with owner rights."""
    eng = world["db"].engine(role)
    try:
        attempts = [f"DELETE FROM {table}", f"UPDATE {table} SET request_id = 'x'", f"INSERT INTO {table} DEFAULT VALUES"]
        if role != "twin_worker":
            attempts.insert(0, f"SELECT 1 FROM {table} LIMIT 1")
        else:
            with eng.connect() as c:
                c.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))
        for sql in attempts:
            with pytest.raises(DBAPIError) as ei:
                with eng.begin() as c:
                    c.execute(text(sql))
            assert getattr(ei.value.orig, "pgcode", None) == "42501", (role, table, sql)
    finally:
        eng.dispose()


def test_only_the_review_credential_executes_the_audited_functions(world):
    for role in ("twin_api", "twin_contributor", "twin_worker"):
        eng = world["db"].engine(role)
        try:
            for fn in P.TWIN_PROFESSIONAL_DEFINER_FUNCTIONS:
                with eng.connect() as c:
                    assert c.execute(text("SELECT has_function_privilege(current_user, :f, 'EXECUTE')"), {"f": fn}).scalar() is False, (role, fn)
        finally:
            eng.dispose()


def test_the_matrix_tested_here_is_the_contract(world):
    """The expectations above are the contract's ACCESS_MATRIX (one specification, not two)."""
    role_of = {"holder": "inspector", "owner": "owner", "assigned": "inspector", "reviewer": "reviewer"}
    for cat, rules in C.ACCESS_MATRIX.items():
        assert {role_of[r] for r in rules["read"] if r in role_of} == READ_ALLOWED[cat], cat
        if cat == "credential_document":
            assert {role_of[r] for r in rules["verify"]} == VERIFY_CREDENTIAL
        else:
            assert {role_of[r] for r in rules["create"]} == CREATE_ALLOWED and {role_of[r] for r in rules["verify"]} == VERIFY_INSPECTION
    assert "reviewer_break_glass" in C.ACCESS_MATRIX["site_photo"]["read"]
