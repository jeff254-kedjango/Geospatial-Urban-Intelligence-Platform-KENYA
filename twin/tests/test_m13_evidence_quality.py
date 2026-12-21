"""M13-CORE-1 (05 §6.9 inspection-evidence quality) at the DATABASE, as the real restricted roles on a disposable
PostgreSQL + PostGIS cluster (twin 0029):

  1 required-field completeness 100 %  asset wsp_id, inspector, credential ref, date, method, findings, evidence files;
  2 evidence integrity 100 %           every file carries the SHA-256 recorded at upload;
  3 credential verified before `professionally_verified` 100 % — whoever writes, through any table;
  4 location consistency               photo GPS (if present) within 100 m of the asset, otherwise flagged — computed by
                                       PostGIS against the building geometry, never taken from the caller.

Every professional, credential, building, file and position is a SYNTHETIC test fixture."""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P

from . import m13_support as S
from .conftest import TwinDB, provision
from .m13_support import FORMER_PRO, INSPECTOR, OTHER_PRO, OWNER, PLAIN_STAFF, REVIEWER


@pytest.fixture(scope="module")
def db(cluster):
    name = "twin_m13q_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    d = TwinDB(cluster, name, P.TWIN)
    d.migrate()
    S.designate_reviewer(d)
    yield d
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def eng(db):
    e = S.owner_engine(db)
    yield e
    e.dispose()


def pgcode(excinfo) -> str:
    return getattr(excinfo.value.orig, "pgcode", None)


def q(db, sql: str, **kw):
    e = db.migration_engine()
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def refused(fn, *a, code: str | None = None, match: str | None = None, **kw):
    with pytest.raises(DBAPIError) as ei:
        fn(*a, **kw)
    if code:
        assert pgcode(ei) == code, (pgcode(ei), str(ei.value.orig)[:300])
    if match:
        assert match in str(ei.value.orig), str(ei.value.orig)[:400]
    return ei


def verified_inspection(db, eng, files=None) -> tuple[dict, str]:
    sc = S.scene(db, eng)
    out = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"], files))
    return sc, out["inspection_uid"]


# ---- 1. required-field completeness ----------------------------------------------------------------------------------
@pytest.mark.parametrize("missing", ["inspected_on", "method", "findings", "scope", "credential_uid", "files"])
def test_an_inspection_without_a_required_field_is_refused(db, eng, missing):
    sc = S.scene(db, eng)
    doc = S.inspection_doc(sc["credential"])
    doc.pop(missing)
    refused(S.submit, eng, sc["wsp"], doc, code="22023")
    doc = S.inspection_doc(sc["credential"])
    doc[missing] = [] if missing == "files" else ""
    refused(S.submit, eng, sc["wsp"], doc, code="22023")
    assert q(db, "SELECT count(*) FROM inspection_record r JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=sc["wsp"]) == [(0,)]


def test_findings_method_and_date_are_validated_not_just_present(db, eng):
    sc = S.scene(db, eng)
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], findings="short"), code="23514")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], method="drone_flyover"), code="23514")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], inspected_on=str(S.TODAY + dt.timedelta(days=2))), code="23514")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], inspected_on="not-a-date"), code="22023")


def test_the_database_refuses_to_commit_an_inspection_without_evidence_files_whoever_writes(db, eng):
    """The deferred constraint trigger binds even the table owner (the migration credential) writing directly."""
    sc, uid = verified_inspection(db, eng)
    rec = q(db, "SELECT asset_uid::text, wsp_id, credential_uid::text, credential_review_uid::text, assignment_uid::text "
                "FROM inspection_record WHERE inspection_uid = CAST(:u AS uuid)", u=uid)[0]
    e = db.migration_engine()
    try:
        with pytest.raises(DBAPIError) as ei:
            with e.begin() as c:
                c.execute(text("""INSERT INTO inspection_record (inspection_uid, asset_uid, wsp_id, inspector_subject, inspector_role,
                                      credential_uid, credential_review_uid, assignment_uid, inspected_on, method, findings, scope,
                                      idempotency_key, document_sha256, development_data, request_id)
                                  VALUES (gen_random_uuid(), CAST(:a AS uuid), :w, :s, 'user', CAST(:c AS uuid), CAST(:r AS uuid),
                                      CAST(:g AS uuid), current_date, 'visual_external', 'direct insert without files (TEST)',
                                      'scope', 'direct-no-files', repeat('a', 64), true, 'req-direct')"""),
                          {"a": rec[0], "w": rec[1], "s": INSPECTOR, "c": rec[2], "r": rec[3], "g": rec[4]})
                c.execute(text("INSERT INTO inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, request_id) "
                               "SELECT inspection_uid, 'submitted', :s, 'user', 'inspector', 'direct', 'r' FROM inspection_record "
                               "WHERE idempotency_key = 'direct-no-files'"), {"s": INSPECTOR})
        assert "at least one evidence file" in str(ei.value.orig)
        # a wsp_id that is not the asset's is refused at once
        with pytest.raises(DBAPIError, match="wsp_id is not the identifier"):
            with e.begin() as c:
                other = S.make_buildings(db, 1)[0]
                c.execute(text("""INSERT INTO inspection_record (inspection_uid, asset_uid, wsp_id, inspector_subject, inspector_role,
                                      credential_uid, credential_review_uid, assignment_uid, inspected_on, method, findings, scope,
                                      idempotency_key, document_sha256, development_data, request_id)
                                  VALUES (gen_random_uuid(), CAST(:a AS uuid), :w, :s, 'user', CAST(:c AS uuid), CAST(:r AS uuid),
                                      CAST(:g AS uuid), current_date, 'visual_external', 'mismatched identifier (TEST)',
                                      'scope', 'direct-mismatch', repeat('a', 64), true, 'req-direct')"""),
                          {"a": rec[0], "w": other, "s": INSPECTOR, "c": rec[2], "r": rec[3], "g": rec[4]})
    finally:
        e.dispose()


def test_every_committed_inspection_has_every_required_field(db, eng):
    """The 100 % measure over everything this module recorded: no committed inspection lacks a required field."""
    verified_inspection(db, eng, [S.file_rec("site_photo"), S.file_rec("measurement_record")])
    total, complete = q(db, """
        SELECT count(*), count(*) FILTER (WHERE r.wsp_id = a.wsp_id AND r.inspector_subject <> '' AND r.credential_uid IS NOT NULL
                                           AND r.credential_review_uid IS NOT NULL AND r.inspected_on IS NOT NULL AND r.method <> ''
                                           AND length(btrim(r.findings)) >= 10
                                           AND EXISTS (SELECT 1 FROM evidence_file f WHERE f.inspection_uid = r.inspection_uid))
          FROM inspection_record r JOIN asset a USING (asset_uid)""")[0]
    assert total >= 1 and complete == total


# ---- 2. evidence integrity --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("sha", ["", "ABC", "g" * 64, "0" * 63])
def test_a_file_without_a_valid_sha256_is_refused(db, eng, sha):
    sc = S.scene(db, eng)
    f = S.file_rec("inspection_report", sha=sha)
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], [f]), code="22023")
    f = S.file_rec("inspection_report")
    f.pop("sha256")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], [f]), code="22023")


def test_every_evidence_file_has_its_sha256_and_upload_time_and_none_can_be_changed(db, eng):
    verified_inspection(db, eng, [S.file_rec("site_photo"), S.file_rec("inspection_report")])
    total, hashed = q(db, "SELECT count(*), count(*) FILTER (WHERE sha256 ~ '^[0-9a-f]{64}$' AND uploaded_at IS NOT NULL AND bytes > 0) FROM evidence_file")[0]
    assert total >= 3 and hashed == total                         # (+ the credential documents)
    e = db.migration_engine()
    try:
        for sql in ("UPDATE evidence_file SET sha256 = repeat('0', 64)", "DELETE FROM evidence_file",
                    "UPDATE inspection_record SET findings = 'rewritten finding'", "DELETE FROM inspection_event"):
            with pytest.raises(DBAPIError, match="append-only"):
                with e.begin() as c:
                    c.execute(text(sql))
    finally:
        e.dispose()


def test_media_type_must_fit_the_category(db, eng):
    sc = S.scene(db, eng)
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], [S.file_rec("site_photo", "application/pdf")]), code="23514")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], [S.file_rec("inspection_report", "text/csv")]), code="23514")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"], [S.file_rec("credential_document")]), code="22023")


# ---- 3. the credential is verified before anything is professionally_verified -----------------------------------------
def test_an_unverified_credential_cannot_submit_or_attest(db, eng):
    sc = S.scene(db, eng, verified=False)
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"]), code="42501", match="not verified")


def test_the_full_path_records_the_verification_it_relied_on_before_the_attestation(db, eng):
    sc, uid = verified_inspection(db, eng)
    refused(S.transition, eng, uid, "professionally_verified", code="23514", match="submitted → professionally_verified")
    assert S.transition(eng, uid, "under_review", REVIEWER, role="staff")["actor_capacity"] == "credential_reviewer"
    out = S.transition(eng, uid, "professionally_verified")
    assert out["state"] == "professionally_verified" and out["actor_capacity"] == "inspector"
    row = q(db, """SELECT e.credential_review_uid::text, r.decision, r.reviewer_subject, r.recorded_at < e.recorded_at, c.subject
                     FROM inspection_event e JOIN professional_credential_review r ON r.review_uid = e.credential_review_uid
                     JOIN professional_credential c ON c.credential_uid = e.credential_uid
                    WHERE e.inspection_uid = CAST(:u AS uuid) AND e.state = 'professionally_verified'""", u=uid)
    assert row == [(sc["review"]["review_uid"], "verified", REVIEWER, True, INSPECTOR)]


def test_the_100_percent_measure_every_professionally_verified_event_rests_on_a_prior_verification(db, eng):
    sc, uid = verified_inspection(db, eng)
    S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    S.transition(eng, uid, "professionally_verified")
    total, good = q(db, """
        SELECT count(*), count(*) FILTER (WHERE r.decision = 'verified' AND r.recorded_at < e.recorded_at
                                           AND r.reviewer_subject <> c.subject AND c.subject = e.actor_subject)
          FROM inspection_event e JOIN professional_credential_review r ON r.review_uid = e.credential_review_uid
          JOIN professional_credential c ON c.credential_uid = e.credential_uid
         WHERE e.state = 'professionally_verified'""")[0]
    assert total >= 1 and good == total
    assert q(db, "SELECT count(*) FROM inspection_event WHERE state = 'professionally_verified' AND credential_review_uid IS NULL") == [(0,)]


@pytest.mark.parametrize("decision", ["suspended", "revoked"])
def test_a_credential_suspended_or_revoked_after_submission_stops_the_attestation(db, eng, decision):
    sc, uid = verified_inspection(db, eng)
    S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    S.review(eng, sc["credential"], decision)
    refused(S.transition, eng, uid, "professionally_verified", code="42501", match="credential verified by a reviewer")


def test_a_lapsed_verification_suspends_issuance_automatically(db, eng):
    """06 §6.1: a credential whose re-verification date has passed (or that expired) issues nothing — no reviewer acts.
    The past review is written with the review check switched off by the migration credential (a fixture of time)."""
    sc, uid = verified_inspection(db, eng)
    S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    e = db.migration_engine()
    try:
        with e.begin() as c:
            c.execute(text("ALTER TABLE professional_credential_review DISABLE TRIGGER trg_professional_credential_review_check"))
            c.execute(text("""INSERT INTO professional_credential_review (credential_uid, decision, method, reviewer_subject, reviewer_role,
                                  reason, reverify_by, development_data, request_id)
                              VALUES (CAST(:c AS uuid), 'verified', 'document_review', :r, 'staff', 'TEST FIXTURE: lapsed yesterday',
                                      current_date - 1, true, 'req-lapse')"""), {"c": sc["credential"], "r": REVIEWER})
            c.execute(text("ALTER TABLE professional_credential_review ENABLE TRIGGER trg_professional_credential_review_check"))
    finally:
        e.dispose()
    refused(S.transition, eng, uid, "professionally_verified", code="42501")
    refused(S.submit, eng, sc["wsp"], S.inspection_doc(sc["credential"]), code="42501", match="lapsed")


def test_nobody_verifies_their_own_credential_and_only_a_designated_reviewer_verifies(db, eng):
    S.designate_reviewer(db, OTHER_PRO)                       # designated, but a professional's session role is not staff
    cred = S.credential(eng, REVIEWER)["credential_uid"]      # the reviewer also holds a credential
    refused(S.review, eng, cred, reviewer=REVIEWER, code="42501", match="own holder")
    cred2 = S.credential(eng, OTHER_PRO)["credential_uid"]
    refused(S.review, eng, cred2, reviewer=PLAIN_STAFF, code="42501", match="designated credential reviewer")
    refused(S.review, eng, cred2, reviewer=OTHER_PRO, role="user", code="42501")
    refused(S.review, eng, cred2, reviewer=OWNER, role="user", code="42501")
    refused(S.review, eng, cred2, reviewer=None, code="42501", match="no verified session")
    # a verification states its re-verification date, not after the expiry; the method is a person's
    refused(S.review, eng, cred2, reverify_by=S.TODAY, code="23514")
    refused(S.review, eng, cred2, reverify_by=S.TODAY + dt.timedelta(days=3650), code="23514")
    refused(S.review, eng, cred2, method="registry_api", code="23514")
    assert S.review(eng, cred2)["in_force"] is True
    # a withdrawn designation ends it
    S.designate_reviewer(db, REVIEWER, action="withdraw")
    try:
        refused(S.review, eng, cred2, "suspended", code="42501")
    finally:
        S.designate_reviewer(db, REVIEWER)


def test_the_same_registration_is_never_verified_for_two_accounts(db, eng):
    num = "TEST/DUP-" + uuid.uuid4().hex[:6]
    a = S.credential(eng, INSPECTOR, number=num)["credential_uid"]
    b = S.credential(eng, FORMER_PRO, number=num)["credential_uid"]
    S.review(eng, a)
    refused(S.review, eng, b, code="23505", match="already verified for another account")


def test_no_writer_can_declare_professionally_verified_outside_an_inspection(db, eng):
    """attribute_assertion, observation_review, provenance and inspection_event — the worker (registrar) and the table
    owner writing directly are refused; a simulated record is exempt (never genuine)."""
    from . import m12_support as S12
    from .helpers import simulated_provenance
    w = S.make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    sub = S12.submit(eng, w, S12.submission([{"attribute": "construction_year", "value": 1999, "unit": "year"}]))
    field_prov = q(db, "SELECT provenance_uid::text FROM condition_submission WHERE submission_uid = CAST(:s AS uuid)",
                   s=sub["submission_uid"])[0][0]                    # a genuine field_observation provenance (M12 owner path)
    worker = db.worker()
    try:
        with pytest.raises(DBAPIError, match="cannot declare it"):
            with worker.begin() as c:
                c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state)
                                  SELECT asset_uid, 'window_openings', '4', '1', CAST(:p AS uuid), 'field_observation', 'professionally_verified'
                                    FROM asset WHERE wsp_id = :w"""), {"p": field_prov, "w": w})
        with worker.begin() as c:
            sim = simulated_provenance(c, label="m13-guard-" + uuid.uuid4().hex[:6])
        with worker.begin() as c:                              # simulated: allowed (and labelled simulated everywhere)
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state)
                              SELECT asset_uid, 'window_openings', '4', '1', CAST(:p AS uuid), 'simulated', 'professionally_verified'
                                FROM asset WHERE wsp_id = :w"""), {"p": sim, "w": w})
    finally:
        worker.dispose()
    sc, uid = verified_inspection(db, eng)
    e = db.migration_engine()
    try:
        with pytest.raises(DBAPIError, match="needs the attesting professional"):
            with e.begin() as c:                               # the owner, a forged event naming a review of someone else
                c.execute(text("""INSERT INTO inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason,
                                      credential_uid, credential_review_uid, assignment_uid, request_id)
                                  SELECT r.inspection_uid, 'professionally_verified', :o, 'user', 'assigned_professional', 'forged',
                                         r.credential_uid, r.credential_review_uid, r.assignment_uid, 'req-forged'
                                    FROM inspection_record r WHERE r.inspection_uid = CAST(:u AS uuid)"""), {"o": OTHER_PRO, "u": uid})
        with pytest.raises(DBAPIError, match="professionally_verified"):
            with e.begin() as c:                               # without naming any verification
                c.execute(text("""INSERT INTO inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, request_id)
                                  VALUES (CAST(:u AS uuid), 'professionally_verified', :s, 'user', 'inspector', 'forged', 'r')"""),
                          {"u": uid, "s": INSPECTOR})
        with pytest.raises(DBAPIError, match="cannot declare it"):
            with e.begin() as c:
                c.execute(text("""INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
                                      source_classification, method, limitations, review_state)
                                  SELECT generation_uid, 'm13', 'forged-' || gen_random_uuid(), 'field_observation', '{field_observation}',
                                         'owner.property_condition', 'field', 'forged', '{}', 'professionally_verified'
                                    FROM dataset_generation LIMIT 1"""))
    finally:
        e.dispose()


# ---- 4. location consistency (PostGIS, against the building's geometry) -----------------------------------------------
def test_photo_gps_is_checked_against_the_building_geometry_by_the_database(db, eng):
    sc = S.scene(db, eng)
    c = S.centroid(db, sc["wsp"])
    files = [S.file_rec("site_photo", gps=S.east_of(c, 30)), S.file_rec("site_photo", gps=S.east_of(c, 99)),
             S.file_rec("site_photo", gps=S.east_of(c, 500)), S.file_rec("site_photo"), S.file_rec("inspection_report")]
    out = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"], files))
    got = {f["file_uid"]: (f["location_check"], f["gps_distance_m"]) for f in out["files"]}
    by = [got[f["file_uid"]] for f in files]
    assert by[0][0] == "within_tolerance" and 20 < by[0][1] < 30         # 30 m from the centre = ~24 m from a 12 m footprint
    assert by[1][0] == "within_tolerance" and by[1][1] <= 100
    assert by[2][0] == "flagged_beyond_tolerance" and by[2][1] > 400
    assert by[3] == ("no_gps", None) and by[4] == ("no_gps", None)
    # the flag count travels with every later state change
    S.transition(eng, out["inspection_uid"], "under_review", REVIEWER, role="staff")
    assert S.transition(eng, out["inspection_uid"], "professionally_verified")["location_flags"] == 1


def test_the_location_check_is_never_taken_from_the_caller(db, eng):
    sc, uid = verified_inspection(db, eng)
    c = S.centroid(db, sc["wsp"])
    far = S.east_of(c, 1000)
    e = db.migration_engine()
    try:
        with e.begin() as cn:
            cn.execute(text("""INSERT INTO evidence_file (file_uid, inspection_uid, category, data_class, sha256, bytes, media_type, storage_key,
                                   gps, gps_source, gps_distance_m, location_check, uploaded_by, development_data, request_id)
                               VALUES (gen_random_uuid(), CAST(:u AS uuid), 'site_photo', 'C3', repeat('b', 64), 10, 'image/jpeg',
                                       gen_random_uuid()::text, ST_SetSRID(ST_MakePoint(:x, :y), 4326), 'exif', 0, 'within_tolerance',
                                       :s, true, 'req-claim')"""), {"u": uid, "x": far[0], "y": far[1], "s": INSPECTOR})
        assert q(db, "SELECT location_check, gps_distance_m > 900 FROM evidence_file WHERE request_id = 'req-claim'") == [("flagged_beyond_tolerance", True)]
    finally:
        e.dispose()
    assert q(db, "SELECT twin_inspection_gps_tolerance_m()") == [(100.0,)]
