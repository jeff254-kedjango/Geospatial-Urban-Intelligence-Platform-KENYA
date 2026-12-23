"""Hardening 2026-12-22, second pass (twin 0031) — rules the database now holds, on a disposable PostgreSQL:

  * M13-H14  a credential is verified by DOCUMENT REVIEW only by a reviewer who read its document: an audited read
             (twin_evidence_file_access) of one of THAT credential's document files, by THAT reviewer, in the last 60
             minutes — otherwise 23001 (the API's 409). The register look-up, and every other decision, need none.
  * review_uid in "latest_review" (both sections of twin_professional_read) — what a reviewer passes as if_latest_review.
  * an assigned professional reads the building's inspections but not another professional's account id.
  * the ownership link is decided on the clock once the lock is held (a call that waited while it ended is refused).
  * two submissions superseding the same earlier assertion at once: one supersession, the others a clean 23001.
  * M13-H21: new rows and answers no longer say that M13 is not installed.
H16_DB_TARGET=30 runs the same tests against the schema before twin 0031 (they then fail: the reproduction).
Every account, building, credential, file and designation is a TEST FIXTURE."""
from __future__ import annotations

import datetime as dt
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from . import h16_db_support as H
from . import m12_support as S12
from . import m13_support as S
from .m13_support import INSPECTOR, OTHER_PRO, OWNER, REVIEWER

SECOND_REVIEWER = "weespas-staff-0811"


@pytest.fixture(scope="module")
def world(cluster, _twin_database_assertions):
    db = H.module_db(cluster)
    for r in (REVIEWER, SECOND_REVIEWER):
        S.designate_reviewer(db, r)
    eng = S.owner_engine(db)
    yield db, eng
    eng.dispose()
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


def code(fn) -> str:
    try:
        fn()
        return "ok"
    except DBAPIError as exc:
        return getattr(exc.orig, "pgcode", None)


def reviews(db, cred: str) -> list:
    return H.q(db, "SELECT decision, method, reviewer_subject FROM professional_credential_review WHERE credential_uid = CAST(:c AS uuid) "
                   "ORDER BY recorded_at, review_uid", c=cred)


def verify(eng, cred: str, reviewer: str = REVIEWER, *, method: str = "document_review", reason: str | None = None):
    """The decision alone — the document is NOT opened by this helper."""
    return S.review(eng, cred, reviewer=reviewer, method=method, open_first=False,
                    reason=reason or f"TEST FIXTURE {uuid.uuid4().hex[:6]}")


# ---- M13-H14 ----------------------------------------------------------------------------------------------------------
def test_h14_a_verification_by_document_review_needs_this_reviewers_read_of_this_credentials_document(world):
    db, eng = world
    cred = S.credential(eng)["credential_uid"]
    other = S.credential(eng, OTHER_PRO)["credential_uid"]
    # nobody read anything: refused, with the sentence a reviewer can act on, and nothing recorded
    with pytest.raises(DBAPIError) as e:
        verify(eng, cred)
    assert e.value.orig.pgcode == "23001" and "open the credential document" in str(e.value.orig)
    assert reviews(db, cred) == []
    # ANOTHER reviewer's read is not this reviewer's; a read of ANOTHER credential's document is not this one's
    assert S.open_document(eng, cred, SECOND_REVIEWER) and S.open_document(eng, other, REVIEWER)
    assert code(lambda: verify(eng, cred)) == "23001" and reviews(db, cred) == []
    # the holder reading their own document (capacity: holder) is not a reviewer's read either
    assert S.open_document(eng, cred, INSPECTOR, role=S.PRO_ROLE)
    assert code(lambda: verify(eng, cred)) == "23001"
    # the reviewer opens it: the verification is recorded, and names its method
    assert S.open_document(eng, cred, REVIEWER)
    out = verify(eng, cred)
    assert out["in_force"] is True and reviews(db, cred) == [("verified", "document_review", REVIEWER)]
    # the reads are in the audit as the function wrote them (who, which file)
    doc = S.DOCUMENT_OF[cred]
    assert H.q(db, "SELECT subject, action FROM restricted_access_audit WHERE reason LIKE :r ORDER BY at", r=f"credential_document {doc}:%") == [
        (SECOND_REVIEWER, "evidence.file.read.credential_reviewer"), (INSPECTOR, "evidence.file.read.holder"),
        (REVIEWER, "evidence.file.read.credential_reviewer")]


def test_h14_the_read_must_be_recent_and_what_needs_no_read_needs_none(world):
    db, eng = world
    cred = S.credential(eng)["credential_uid"]
    doc = S.DOCUMENT_OF[cred]
    window = H.one(db, "SELECT extract(epoch FROM twin_credential_document_read_window())::int")
    assert window == 3600                                                      # the Weespas access-token lifetime (60 minutes)
    own = db.migration_engine()

    def audited_read(minutes_ago: float):
        """A read as twin_evidence_file_access records it, at a chosen time. The audit's time is the SERVER's
        (trg_restricted_access_audit_stamp, 0010) — nobody can back-date a read; only to build this fixture the
        owner switches that trigger off for the one insert, in one transaction of this disposable database."""
        with own.begin() as c:
            c.execute(text("ALTER TABLE restricted_access_audit DISABLE TRIGGER trg_restricted_access_audit_stamp"))
            c.execute(text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id, at) VALUES "
                           "(:s, 'staff', 'evidence.file.read.credential_reviewer', :r, 'req-old-read', clock_timestamp() - make_interval(mins => :m))"),
                      {"s": REVIEWER, "r": f"credential_document {doc}: TEST FIXTURE read", "m": minutes_ago})
            c.execute(text("ALTER TABLE restricted_access_audit ENABLE TRIGGER trg_restricted_access_audit_stamp"))
    try:
        # (a read cannot be back-dated through the table: the stamp is the server's — the rule cannot be fed an old read as new)
        with own.begin() as c:
            c.execute(text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id, at) VALUES "
                           "('weespas-probe-0001', 'staff', 'probe', 'TEST FIXTURE probe', 'req-probe', clock_timestamp() - interval '1 day')"))
        assert H.one(db, "SELECT clock_timestamp() - at < interval '1 minute' FROM restricted_access_audit WHERE request_id = 'req-probe'") is True
        audited_read(61)                                                       # an hour and a minute ago: not this session's read
        assert code(lambda: verify(eng, cred)) == "23001"
        # what needs no read: the register look-up, and every decision that is not a verification
        assert code(lambda: verify(eng, cred, method="manual_register_lookup", reason="EBK public register, looked up 2026-12-22 (TEST FIXTURE)")) == "ok"
        for decision in ("suspended", "rejected", "revoked"):
            assert code(lambda: S.review(eng, cred, decision, open_first=False, reason=f"TEST FIXTURE {decision}")) == "ok"
        assert code(lambda: verify(eng, cred)) == "23001"                       # still no recent read for a document review
        audited_read(59)                                                       # within the window
        assert verify(eng, cred, reason="TEST FIXTURE within the window")["in_force"] is True
        # a retry of that very decision is a replay — it needs no new read even when the read has aged out
        again = S.review(eng, cred, reviewer=REVIEWER, method="document_review", open_first=False, reason="TEST FIXTURE within the window")
        assert again["replay"] is True
        assert [r[0] for r in reviews(db, cred)] == ["verified", "suspended", "rejected", "revoked", "verified"]
    finally:
        own.dispose()


def test_h14_the_other_refusals_are_what_they_were(world):
    db, eng = world
    # a reviewer's own credential: never verified by its holder, read or not (42501, before the document rule)
    own_cred = S.credential(eng, REVIEWER)["credential_uid"]
    S.open_document(eng, own_cred, REVIEWER)
    with pytest.raises(DBAPIError) as e:
        S.review(eng, own_cred, reviewer=REVIEWER, role="staff")
    assert e.value.orig.pgcode == "42501" and "never verified by its own holder" in str(e.value.orig)
    # an account that is not a designated reviewer: 42501, whatever it read
    cred = S.credential(eng)["credential_uid"]
    assert code(lambda: S.review(eng, cred, reviewer=S.PLAIN_STAFF)) == "42501"
    # a verification date after the expiry: the 0029 check (23514), once the document was read
    with pytest.raises(DBAPIError) as e:
        S.review(eng, cred, reverify_by=S.TODAY + dt.timedelta(days=5000))
    assert e.value.orig.pgcode == "23514" and reviews(db, cred) == []


# ---- review_uid in latest_review ---------------------------------------------------------------------------------------
def test_latest_review_names_its_review_uid_in_both_sections_and_it_is_what_if_latest_review_takes(world):
    db, eng = world
    cred = S.credential(eng)["credential_uid"]
    queue = lambda: next(c for c in S.professional_read(eng, "review_queue", REVIEWER, role="staff")["credentials"] if c["credential_uid"] == cred)   # noqa: E731
    mine = lambda: next(c for c in S.professional_read(eng, "mine", INSPECTOR)["credentials"] if c["credential_uid"] == cred)   # noqa: E731
    assert queue()["latest_review"] is None and mine()["latest_review"] is None
    first = S.review(eng, cred)
    for view in (queue(), mine()):
        assert view["latest_review"]["review_uid"] == first["review_uid"] and view["latest_review"]["decision"] == "verified"
        assert {"decision", "method", "reason", "reverify_by", "at"} <= set(view["latest_review"])    # every key it had
    # the value round-trips: a decision made on it is recorded; one made on an older ground is refused
    j = H.review_job(cred, "suspended", extra={"if_latest_review": queue()["latest_review"]["review_uid"]})
    second = S.call(eng, j.sql, j.params, REVIEWER, "staff")
    assert queue()["latest_review"]["review_uid"] == second["review_uid"]
    stale = H.review_job(cred, "revoked", reviewer=SECOND_REVIEWER, extra={"if_latest_review": first["review_uid"]})
    assert code(lambda: S.call(eng, stale.sql, stale.params, SECOND_REVIEWER, "staff")) == "23001"


# ---- another professional's account id ----------------------------------------------------------------------------------
def test_an_assigned_professional_reads_the_inspections_of_the_building_but_not_another_professionals_account_id(world):
    db, eng = world
    w = S.make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    creds = {}
    for who in (INSPECTOR, OTHER_PRO):
        creds[who] = S.credential(eng, who)["credential_uid"]
        S.review(eng, creds[who])
        S.assign(eng, w, creds[who])
    uid = {who: S.submit(eng, w, S.inspection_doc(creds[who]), who)["inspection_uid"] for who in (INSPECTOR, OTHER_PRO)}

    def seen(subject: str, role: str = "user") -> dict:
        out = S.read(eng, w, subject, role=role)
        return {i["inspection_uid"]: (i["inspector_subject"], i["inspector_is_caller"]) for i in out["inspections"]}, out
    for me, other in ((INSPECTOR, OTHER_PRO), (OTHER_PRO, INSPECTOR)):
        got, out = seen(me)
        assert out["capacity"] == "assigned_professional"
        assert got == {uid[me]: (me, True), uid[other]: (None, False)}             # the other inspection is there; its author's id is not
        theirs = next(i for i in out["inspections"] if i["inspection_uid"] == uid[other])
        assert theirs["findings"] and theirs["files"] and theirs["credential"]["registration_number"]   # (the record itself: the matrix)
        assert other not in H.j(out)                                              # nowhere in the answer
    # the owner and the reviewer still read who inspected
    for subject, role, capacity in ((OWNER, "user", "owner"), (REVIEWER, "staff", "credential_reviewer")):
        got, out = seen(subject, role)
        assert out["capacity"] == capacity and got == {uid[INSPECTOR]: (INSPECTOR, False), uid[OTHER_PRO]: (OTHER_PRO, False)}
    # and the second professional may still attest the first one's inspection (the access matrix: verify = assigned)
    S.transition(eng, uid[INSPECTOR], "under_review", REVIEWER, role="staff")
    assert S.transition(eng, uid[INSPECTOR], "professionally_verified", OTHER_PRO)["actor_capacity"] == "assigned_professional"


# ---- the ownership link, on the clock ------------------------------------------------------------------------------------
@pytest.mark.parametrize("call", ["twin_bim_record", "twin_condition_submit", "twin_inspection_assign"])
def test_an_ownership_link_that_ends_while_the_call_waits_for_its_lock_is_not_in_force_any_more(world, call):
    db, eng = world
    w = S.make_buildings(db, 1)[0]
    asset = H.one(db, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=w)
    cred = S.credential(eng)["credential_uid"]
    own = db.migration_engine()
    try:
        with own.begin() as c:                                                 # a link with 1.5 s left (the function records ≥ 60 s)
            c.execute(text("INSERT INTO property_owner_link (asset_uid, subject, role, authority, property_ref, attestation_sha256, "
                           "development_data, valid_until, request_id) VALUES (CAST(:a AS uuid), :s, 'user', 'weespas_ownership_attestation', "
                           "'prop-0001', repeat('a', 64), true, clock_timestamp() + interval '1.5 seconds', 'req-short-link')"),
                      {"a": asset, "s": OWNER})
        doc = S12.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}])
        scope, key, job = {
            "twin_bim_record": ("bim", asset, H.bim_record_job(w, S12.bim_document(sha="9a" * 32), delay_s=0.3)),
            "twin_condition_submit": ("condition_key", f"{OWNER}|{doc['idempotency_key']}", H.condition_submit_job(w, doc, delay_s=0.3)),
            "twin_inspection_assign": ("m13_asset", asset, H.assign_job(w, cred, valid_until=(dt.datetime.now(dt.timezone.utc)
                                                                                           + dt.timedelta(days=7)).isoformat(), delay_s=0.3)),
        }[call]
        holder = H.Job(None, "", "SELECT twin_h16_lock(:s, :k)", {"s": scope, "k": key}, hold_s=2.5, eng=own)
        t0 = time.monotonic()
        res = H.race(eng, [holder, job])
    finally:
        own.dispose()
    assert time.monotonic() - t0 >= 2.4 and res[0].ok
    assert not res[1].ok and res[1].pgcode == "42501", res
    assert H.one(db, "SELECT (SELECT count(*) FROM bim_product b WHERE b.asset_uid = a.asset_uid) + "
                     "(SELECT count(*) FROM condition_submission s WHERE s.asset_uid = a.asset_uid) + "
                     "(SELECT count(*) FROM inspection_assignment s WHERE s.asset_uid = a.asset_uid) FROM asset a WHERE a.wsp_id = :w", w=w) == 0


# ---- two submissions superseding the same assertion ----------------------------------------------------------------------
def test_simultaneous_submissions_superseding_the_same_assertion_supersede_it_once(world):
    db, eng = world
    failures = []
    for n, w in enumerate(S.make_buildings(db, H.ROUNDS)):
        S12.attest(eng, w, OWNER)
        first = S12.submit(eng, w, S12.submission([{"attribute": "construction_year", "value": 1980, "unit": "year"}]))
        old = first["assertions"][0]["assertion_uid"]
        jobs = [H.condition_submit_job(w, S12.submission([{"attribute": "construction_year", "value": 1981 + i, "unit": "year", "supersedes": old}]))
                for i in range(H.ACTORS)]                                           # 12 DIFFERENT submissions (keys, values)
        res = H.race(eng, jobs)
        H.no_deadlock_or_serialization_failure(res)
        rows = H.q(db, "SELECT x.value::text, x.superseded_at IS NULL FROM attribute_assertion x JOIN asset a USING (asset_uid) "
                       "WHERE a.wsp_id = :w AND x.attribute = 'construction_year' ORDER BY x.recorded_at, x.assertion_uid", w=w)
        subs = H.one(db, "SELECT count(*) FROM condition_submission s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w)
        won = [r for r in res if r.ok]
        if len(won) != 1 or H.codes(res) != ["23001"] or len(rows) != 2 or rows[0] != ("1980", False) or rows[1][1] is not True or subs != 2:
            failures.append((n, len(won), H.codes(res), rows[:4], subs))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


# ---- M13-H21: the wording of new rows ---------------------------------------------------------------------------------------
def test_new_rows_and_refusals_no_longer_say_that_m13_is_not_installed(world):
    db, eng = world
    w = S.make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    S12.submit(eng, w, S12.submission([{"attribute": "roof_material", "value": "iron_sheet", "unit": "1"}]))
    limits = H.q(db, "SELECT p.limitations FROM condition_submission s JOIN provenance p USING (provenance_uid) JOIN asset a ON a.asset_uid = s.asset_uid "
                     "WHERE a.wsp_id = :w", w=w)[0][0]
    assert not any("not installed" in x for x in limits)
    assert any("recorded on inspection records (M13), never on a condition assertion" in x and "nothing here is professionally verified" in x for x in limits)
    assert any("not a professional certification" in x for x in limits) and any("DEVELOPMENT DATA" in x for x in limits)   # the rest is unchanged
    # a condition assertion is still never professionally verified, whoever writes — and the refusal says why, correctly
    assert H.one(db, "SELECT twin_professional_verification_available()") is False
    own = db.migration_engine()
    try:
        with pytest.raises(DBAPIError) as e, own.begin() as c:
            prov = S12.simulated_provenance(c, label="h21-" + uuid.uuid4().hex[:8])
            c.execute(text("INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state) "
                           "SELECT asset_uid, 'construction_year', '1999', 'year', CAST(:p AS uuid), 'simulated', 'professionally_verified' "
                           "FROM asset WHERE wsp_id = :w"), {"p": prov, "w": w})
    finally:
        own.dispose()
    assert e.value.orig.pgcode == "0A000" and "recorded on an inspection" in str(e.value.orig) and "installed" not in str(e.value.orig).split("CONTEXT")[0]
