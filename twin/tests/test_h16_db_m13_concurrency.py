"""Hardening 2026-12-22 — M13 professional verification (twin 0029, serialised by twin 0031) under REAL concurrency: 12
simultaneous database sessions per race as the API's audited credential, 20 rounds each, on a disposable PostgreSQL.
The Owner's register, part D1: M13-C1 … C5 and the races beside them. Assertions are on the COMMITTED rows.
Every account, credential, registration number, building, file and designation is a TEST FIXTURE.

The invariants
  C1  one (inspector, idempotency key) → one inspection, one 'submitted' event, the files of ONE submission, one audit
      row; every other identical call — a simultaneous one or a retry that the API re-issued with new identifiers — is
      answered with that inspection (replay); the key with other content is a conflict.
  C2  the reviews of a credential are a sequence: no decision is recorded twice by the same reviewer in a row; the same
      registration is never in force for two accounts; a decision made on a stated latest review loses to a newer one.
  C3  the assignment rows of (building, professional) are a sequence: no identical row twice in a row, no withdrawal of
      a withdrawal.
  C4  the events of an inspection are a legal path of the evidence states (06 §6.2).
  C5  every professionally_verified event rests on the review and the assignment row that were the LATEST when it was
      recorded; every inspection likewise; every reviewer decision was recorded while its reviewer was designated."""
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

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
REVIEWERS = [REVIEWER] + [f"weespas-staff-05{n:02d}" for n in range(1, 12)]      # twelve designated TEST FIXTURE reviewers
UNTIL = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)).isoformat()


@pytest.fixture(scope="module")
def world(cluster, _twin_database_assertions):
    db = H.module_db(cluster)
    for r in REVIEWERS:
        S.designate_reviewer(db, r)
    eng = S.owner_engine(db)
    yield db, eng
    eng.dispose()
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


def scenes(db, eng, n: int, *, verified: bool = True, assigned: bool = True) -> list[dict]:
    """n owned buildings, each with its own verified credential of INSPECTOR and (assigned=True) an assignment in force."""
    out = []
    for w in S.make_buildings(db, n):
        S12.attest(eng, w, OWNER)
        cred = S.credential(eng)["credential_uid"]
        if verified:
            S.review(eng, cred)
        if assigned:
            S.assign(eng, w, cred)
        out.append({"wsp": w, "credential": cred})
    return out


def inspection_counts(db, wsp: str) -> tuple:
    return tuple(H.q(db, """
        SELECT (SELECT count(*) FROM inspection_record r WHERE r.asset_uid = a.asset_uid),
               (SELECT count(*) FROM inspection_event e JOIN inspection_record r USING (inspection_uid) WHERE r.asset_uid = a.asset_uid AND e.state = 'submitted'),
               (SELECT count(*) FROM evidence_file f JOIN inspection_record r USING (inspection_uid) WHERE r.asset_uid = a.asset_uid),
               (SELECT count(*) FROM restricted_access_audit x WHERE x.asset_uid = a.asset_uid AND x.action = 'inspection.submitted')
          FROM asset a WHERE a.wsp_id = :w""", w=wsp)[0])


def review_rows(db, credential: str) -> list[tuple]:
    return H.q(db, "SELECT decision, reviewer_subject, method, reason, reverify_by::text, review_uid::text FROM professional_credential_review "
                   "WHERE credential_uid = CAST(:c AS uuid) ORDER BY recorded_at, review_uid", c=credential)


def assignment_rows(db, wsp: str, subject: str = INSPECTOR) -> list[tuple]:
    return H.q(db, "SELECT s.action, s.credential_uid::text, s.valid_until, s.scope, s.assigned_by_subject FROM inspection_assignment s "
                   "JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w AND s.professional_subject = :p ORDER BY s.recorded_at, s.assignment_uid",
               w=wsp, p=subject)


def repeats(rows: list[tuple], width: int) -> int:
    return sum(1 for a, b in zip(rows, rows[1:]) if a[:width] == b[:width])


# ---- M13-C1 -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("retry_shape", ["identical document", "as the API re-issues it"])
def test_c1_simultaneous_identical_inspection_submissions_record_one_inspection(world, retry_shape):
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS)):
        doc = S.inspection_doc(sc["credential"], [S.file_rec("inspection_report"), S.file_rec("site_photo")])
        docs = [doc if retry_shape == "identical document" else H.as_the_api_would(doc) for _ in range(H.ACTORS)]
        res = H.race(eng, [H.submit_job(sc["wsp"], d) for d in docs])
        got = inspection_counts(db, sc["wsp"])
        new = [r for r in res if r.ok and r.value["replay"] is False]
        if got != (1, 1, 2, 1) or not all(r.ok for r in res) or len(new) != 1 or len({r.value["inspection_uid"] for r in res if r.ok}) != 1:
            failures.append((n, got, H.codes(res), len(new)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds broke 'one inspection, the others replays': {failures[:3]}"


def test_c1_a_retry_is_a_replay_naming_the_recorded_files_and_other_content_is_a_conflict(world):
    db, eng = world
    sc = scenes(db, eng, 1)[0]
    doc = S.inspection_doc(sc["credential"], [S.file_rec("inspection_report"), S.file_rec("site_photo")])
    first = S.submit(eng, sc["wsp"], doc)
    retry = H.as_the_api_would(doc)                         # the API stored the files again under new identifiers
    again = S.submit(eng, sc["wsp"], retry)
    assert first["replay"] is False and again["replay"] is True and again["inspection_uid"] == first["inspection_uid"]
    # the replay names the files that ARE recorded — so the caller knows the objects it just stored are not among them
    recorded = {f["file_uid"] for f in first["files"]}
    assert {f["file_uid"] for f in again["files"]} == recorded and not recorded & {f["file_uid"] for f in retry["files"]}
    assert inspection_counts(db, sc["wsp"]) == (1, 1, 2, 1)
    for other in ({**H.as_the_api_would(doc), "findings": "TEST FIXTURE: other findings entirely."},
                  {**H.as_the_api_would(doc), "files": H.as_the_api_would(doc)["files"][:1]},
                  {**H.as_the_api_would(doc), "files": [{**f, "sha256": "ee" * 32} for f in H.as_the_api_would(doc)["files"]]}):
        with pytest.raises(DBAPIError) as e:
            S.submit(eng, sc["wsp"], other)
        assert e.value.orig.pgcode == "23505" and "different inspection" in str(e.value.orig)
    assert inspection_counts(db, sc["wsp"]) == (1, 1, 2, 1)


# ---- M13-C2 -----------------------------------------------------------------------------------------------------------
def test_c2_the_same_decision_at_once_is_recorded_once(world):
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS, verified=False, assigned=False)):
        res = H.race(eng, [H.review_job(sc["credential"], "verified") for _ in range(H.ACTORS)])
        rows = review_rows(db, sc["credential"])
        audits = H.one(db, "SELECT count(*) FROM restricted_access_audit WHERE action = 'professional.credential.verified' AND reason LIKE :c",
                       c=f"credential {sc['credential']}%")
        new = [r for r in res if r.ok and not r.value.get("replay")]
        if len(rows) != 1 or audits != 1 or not all(r.ok and r.value["in_force"] for r in res) or len(new) != 1 \
                or len({r.value["review_uid"] for r in res if r.ok}) != 1:
            failures.append((n, len(rows), audits, H.codes(res), len(new)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_c2_two_reviewers_deciding_differently_at_once_leave_a_sequence_and_a_truthful_answer(world):
    """No stated precondition: every decision is a valid one in SOME order, the latest decides. What must hold: no
    reviewer's decision is recorded twice in a row, and the answer each call got ("in_force") was true when it was given."""
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS, verified=False, assigned=False)):
        jobs = [H.review_job(sc["credential"], "verified", reviewer=REVIEWERS[0]) if i % 2 else
                H.review_job(sc["credential"], "rejected", reviewer=REVIEWERS[1]) for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        rows = review_rows(db, sc["credential"])
        untruthful = [r for r in res if r.ok and r.value["in_force"] != (r.value["decision"] == "verified")]
        answered = {r.value["review_uid"] for r in res if r.ok}
        if repeats(rows, 5) or untruthful or not all(r.ok for r in res) or answered != {r[5] for r in rows}:
            failures.append((n, [r[0] for r in rows], H.codes(res), len(untruthful)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_c2_twelve_reviewers_deciding_on_the_state_they_saw_only_the_first_is_recorded(world):
    """A decision that states what it was made on (`if_latest_review`: the review_uid the reviewer saw, or "none") is
    refused once another decision was recorded: 12 reviewers, 6 verify and 6 reject — ONE review row."""
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS, verified=False, assigned=False)):
        jobs = [H.review_job(sc["credential"], "verified" if i % 2 else "rejected", reviewer=REVIEWERS[i], extra={"if_latest_review": "none"})
                for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        rows = review_rows(db, sc["credential"])
        won = [r for r in res if r.ok]
        if len(rows) != 1 or len(won) != 1 or won[0].value["review_uid"] != rows[0][5] or H.codes(res) != ["23001"]:
            failures.append((n, len(rows), len(won), H.codes(res)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"
    # sequentially: the stated review must be the latest one
    cred = scenes(db, eng, 1, verified=False, assigned=False)[0]["credential"]
    first = S.call(eng, H.review_job(cred, "verified", extra={"if_latest_review": "none"}).sql,
                   H.review_job(cred, "verified", extra={"if_latest_review": "none"}).params, REVIEWER, "staff")
    stale = H.review_job(cred, "suspended", reviewer=REVIEWERS[1], extra={"if_latest_review": "none"})
    with pytest.raises(DBAPIError) as e:
        S.call(eng, stale.sql, stale.params, REVIEWERS[1], "staff")
    assert e.value.orig.pgcode == "23001"
    fresh = H.review_job(cred, "suspended", reviewer=REVIEWERS[1], extra={"if_latest_review": first["review_uid"]})
    assert S.call(eng, fresh.sql, fresh.params, REVIEWERS[1], "staff")["in_force"] is False
    bad = H.review_job(cred, "verified", extra={"if_latest_review": "not-a-uuid"})
    with pytest.raises(DBAPIError) as e:
        S.call(eng, bad.sql, bad.params, REVIEWER, "staff")
    assert e.value.orig.pgcode == "22023" and len(review_rows(db, cred)) == 2


def test_c2_the_same_registration_verified_for_two_accounts_at_once_is_in_force_for_one(world):
    db, eng = world
    failures = []
    for n in range(H.ROUNDS):
        number = f"TEST/{uuid.uuid4().hex[:8]}"
        a = S.credential(eng, INSPECTOR, number=number)["credential_uid"]
        b = S.credential(eng, OTHER_PRO, number=number.lower())["credential_uid"]            # the same registration, another account
        jobs = [H.review_job(a if i % 2 else b, "verified", reviewer=REVIEWERS[i]) for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        in_force = H.one(db, "SELECT count(*) FROM professional_credential c WHERE c.credential_uid IN (CAST(:a AS uuid), CAST(:b AS uuid)) "
                             "AND twin_credential_in_force(c.credential_uid) IS NOT NULL", a=a, b=b)
        verified_creds = H.one(db, "SELECT count(DISTINCT credential_uid) FROM professional_credential_review "
                                   "WHERE credential_uid IN (CAST(:a AS uuid), CAST(:b AS uuid)) AND decision = 'verified'", a=a, b=b)
        if in_force != 1 or verified_creds != 1 or any(not r.ok and r.pgcode != "23505" for r in res) or not any(r.ok for r in res):
            failures.append((n, in_force, verified_creds, H.codes(res)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds verified ONE registration for TWO accounts: {failures[:3]}"


# ---- M13-C3 -----------------------------------------------------------------------------------------------------------
def test_c3_simultaneous_identical_assignments_and_withdrawals_are_recorded_once(world):
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS, assigned=False)):
        res = H.race(eng, [H.assign_job(sc["wsp"], sc["credential"], valid_until=UNTIL) for _ in range(H.ACTORS)])
        rows = assignment_rows(db, sc["wsp"])
        new = [r for r in res if r.ok and not r.value.get("replay")]
        if [r[0] for r in rows] != ["assign"] or not all(r.ok for r in res) or len(new) != 1 \
                or len({r.value["assignment_uid"] for r in res if r.ok}) != 1:
            failures.append((n, "assign", [r[0] for r in rows], H.codes(res), len(new)))
            continue
        res = H.race(eng, [H.assign_job(sc["wsp"], sc["credential"], action="withdraw") for _ in range(H.ACTORS)])
        rows = assignment_rows(db, sc["wsp"])
        new = [r for r in res if r.ok and not r.value.get("replay")]
        audits = H.q(db, "SELECT x.action, count(*) FROM restricted_access_audit x JOIN asset a USING (asset_uid) "
                         "WHERE a.wsp_id = :w AND x.action LIKE 'inspection.assignment.%' GROUP BY 1 ORDER BY 1", w=sc["wsp"])
        if [r[0] for r in rows] != ["assign", "withdraw"] or not all(r.ok for r in res) or len(new) != 1 \
                or len({r.value["assignment_uid"] for r in res if r.ok}) != 1 \
                or audits != [("inspection.assignment.assign", 1), ("inspection.assignment.withdraw", 1)]:
            failures.append((n, "withdraw", [r[0] for r in rows], H.codes(res), len(new), audits))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_c3_assign_withdraw_and_two_renewals_at_once_leave_a_sequence(world):
    db, eng = world
    later = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)).isoformat()
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS)):
        jobs = [(H.assign_job(sc["wsp"], sc["credential"], valid_until=UNTIL), H.assign_job(sc["wsp"], sc["credential"], valid_until=later),
                 H.assign_job(sc["wsp"], sc["credential"], action="withdraw"))[i % 3] for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        rows = assignment_rows(db, sc["wsp"])
        H.no_deadlock_or_serialization_failure(res)
        double_withdrawal = sum(1 for a, b in zip(rows, rows[1:]) if a[0] == b[0] == "withdraw")
        if repeats(rows, 5) or double_withdrawal or any(not r.ok and r.pgcode != "P0002" for r in res):
            failures.append((n, [(r[0], str(r[2])[:10]) for r in rows], H.codes(res)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_c3_the_deterministic_answers_of_a_repeat(world):
    db, eng = world
    sc = scenes(db, eng, 1, assigned=False)[0]
    with pytest.raises(DBAPIError) as e:                                        # never assigned: nothing to withdraw
        S.assign(eng, sc["wsp"], sc["credential"], action="withdraw")
    assert e.value.orig.pgcode == "P0002"
    a = H.assign_job(sc["wsp"], sc["credential"], valid_until=UNTIL)
    first, again = S.call(eng, a.sql, a.params, OWNER), S.call(eng, a.sql, a.params, OWNER)
    assert not first.get("replay") and again["replay"] is True and again["assignment_uid"] == first["assignment_uid"]
    renewed = S.assign(eng, sc["wsp"], sc["credential"], days=30)               # another time box: a renewal, a new row
    assert not renewed.get("replay") and renewed["assignment_uid"] != first["assignment_uid"]
    w1 = S.assign(eng, sc["wsp"], sc["credential"], action="withdraw")
    w2 = S.assign(eng, sc["wsp"], sc["credential"], action="withdraw")
    assert not w1.get("replay") and w2["replay"] is True and w2["assignment_uid"] == w1["assignment_uid"] and w2["action"] == "withdraw"
    assert [r[0] for r in assignment_rows(db, sc["wsp"])] == ["assign", "assign", "withdraw"]


# ---- M13-C4 -----------------------------------------------------------------------------------------------------------
def test_c4_simultaneous_transitions_leave_a_legal_path_of_the_evidence_states(world):
    db, eng = world
    failures = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS)):
        uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
        # the same reviewer moves it under review 12 times at once: one event, the others replays
        res = H.race(eng, [H.transition_job(uid, "under_review", REVIEWER, role="staff") for _ in range(H.ACTORS)])
        chain = H.event_chain(db, uid)
        new = [r for r in res if r.ok and not r.value.get("replay")]
        if chain != ["submitted", "under_review"] or not all(r.ok for r in res) or len(new) != 1:
            failures.append((n, "under_review", chain, H.codes(res), len(new)))
            continue
        # the professional attests while the reviewer rejects: exactly one of them
        jobs = [H.transition_job(uid, "professionally_verified") if i % 2 else H.transition_job(uid, "rejected", REVIEWER, role="staff")
                for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        chain = H.event_chain(db, uid)
        audits = H.one(db, "SELECT count(*) FROM restricted_access_audit WHERE action LIKE 'inspection.state.%' AND reason LIKE :i",
                       i=f"inspection {uid}%")
        won = {r.value["state"] for r in res if r.ok}
        if H.event_chain_problems(chain) or len(chain) != 3 or audits != 2 or won != {chain[-1]} \
                or any(not r.ok and r.pgcode != "23514" for r in res) or len([r for r in res if r.ok and not r.value.get("replay")]) != 1:
            failures.append((n, "terminal", chain, H.codes(res), audits, sorted(won)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"
    assert H.verifications_resting_on_a_superseded_review(db) == []


def test_c4_a_repeat_by_the_same_actor_is_a_replay_and_by_another_actor_a_conflict(world):
    db, eng = world
    sc = scenes(db, eng, 1)[0]
    uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
    first = S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    again = S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    assert not first.get("replay") and again["replay"] is True and again["state"] == "under_review" and again["from"] == "submitted"
    with pytest.raises(DBAPIError) as e:                                        # another reviewer, the same target: the state moved
        S.transition(eng, uid, "under_review", REVIEWERS[1], role="staff")
    assert e.value.orig.pgcode == "23514"
    with pytest.raises(DBAPIError) as e:                                        # the same reviewer, another reason: not a retry
        S.transition(eng, uid, "under_review", REVIEWER, role="staff", reason="TEST FIXTURE: a second thought")
    assert e.value.orig.pgcode == "23514" and H.event_chain(db, uid) == ["submitted", "under_review"]


# ---- M13-C5 and the races beside it ---------------------------------------------------------------------------------------
def test_c5_a_suspension_racing_the_attestation_never_leaves_a_verification_on_a_credential_not_in_force(world):
    db, eng = world
    outcomes = []
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS)):
        uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
        S.transition(eng, uid, "under_review", REVIEWER, role="staff")
        jobs = [H.review_job(sc["credential"], "suspended" if n % 2 else "revoked")] + \
               [H.transition_job(uid, "professionally_verified") for _ in range(H.ACTORS - 1)]
        res = H.race(eng, jobs)
        H.no_deadlock_or_serialization_failure(res)
        assert res[0].ok and all(r.ok or r.pgcode in ("42501", "23514") for r in res[1:]), res
        outcomes.append(H.event_chain(db, uid)[-1])
    assert H.verifications_resting_on_a_superseded_review(db) == []
    assert set(outcomes) <= {"under_review", "professionally_verified"}


def test_c5_a_suspension_that_is_slow_to_commit_stops_the_attestation_made_meanwhile(world):
    """Deterministic: the suspension is recorded, its transaction stays open 0.6 s; the professional attests 0.2 s in.
    The attestation must wait for the suspension and then be refused — not be recorded AFTER the suspension's own
    recorded_at on the review the suspension superseded."""
    db, eng = world
    for decision in ("suspended", "revoked"):
        sc = scenes(db, eng, 1)[0]
        uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
        S.transition(eng, uid, "under_review", REVIEWER, role="staff")
        res = H.race(eng, [H.review_job(sc["credential"], decision, hold_s=0.6), H.transition_job(uid, "professionally_verified", delay_s=0.2)])
        assert H.verifications_resting_on_a_superseded_review(db) == [], res
        assert res[0].ok and not res[1].ok and res[1].pgcode == "42501", res
        assert H.event_chain(db, uid) == ["submitted", "under_review"]
    # the other order: an attestation slow to commit is recorded first, the suspension after it — a valid history
    sc = scenes(db, eng, 1)[0]
    uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
    S.transition(eng, uid, "under_review", REVIEWER, role="staff")
    res = H.race(eng, [H.transition_job(uid, "professionally_verified", hold_s=0.6), H.review_job(sc["credential"], "suspended", delay_s=0.2)])
    assert all(r.ok for r in res) and H.event_chain(db, uid)[-1] == "professionally_verified"
    assert H.verifications_resting_on_a_superseded_review(db) == []


def test_an_assignment_withdrawal_or_a_suspension_racing_the_submission_never_leaves_an_inspection_made_after_it(world):
    db, eng = world
    for n, sc in enumerate(scenes(db, eng, H.ROUNDS)):
        first = (H.assign_job(sc["wsp"], sc["credential"], action="withdraw"), H.review_job(sc["credential"], "suspended"))[n % 2]
        jobs = [first] + [H.submit_job(sc["wsp"], S.inspection_doc(sc["credential"])) for _ in range(H.ACTORS - 1)]   # 11 DIFFERENT inspections
        res = H.race(eng, jobs)
        H.no_deadlock_or_serialization_failure(res)
        assert res[0].ok and all(r.ok or r.pgcode == "42501" for r in res[1:]), res
    assert H.inspections_submitted_on_a_superseded_assignment_or_review(db) == []


@pytest.mark.parametrize("what", ["assignment withdrawal", "credential suspension"])
def test_a_withdrawal_or_suspension_that_is_slow_to_commit_stops_the_submission_made_meanwhile(world, what):
    db, eng = world
    sc = scenes(db, eng, 1)[0]
    slow = (H.assign_job(sc["wsp"], sc["credential"], action="withdraw", hold_s=0.6) if what == "assignment withdrawal"
            else H.review_job(sc["credential"], "suspended", hold_s=0.6))
    res = H.race(eng, [slow, H.submit_job(sc["wsp"], S.inspection_doc(sc["credential"]), delay_s=0.2)])
    assert H.inspections_submitted_on_a_superseded_assignment_or_review(db) == [], res
    assert res[0].ok and not res[1].ok and res[1].pgcode == "42501", res
    assert inspection_counts(db, sc["wsp"]) == (0, 0, 0, 0)


def test_an_assignment_that_expires_while_the_submission_waits_is_not_in_force_any_more(world):
    """Expiry racing submission. The submission waits for the building's lock (here held by a session that stands in for
    a slow assignment change); the time box ends meanwhile: the submission is refused — "in force" is decided on the
    clock when the lock is held, not on when the statement started."""
    db, eng = world
    sc = scenes(db, eng, 1, assigned=False)[0]
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=1.5)).isoformat()
    a = H.assign_job(sc["wsp"], sc["credential"], valid_until=until)
    S.call(eng, a.sql, a.params, OWNER)
    asset = H.one(db, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=sc["wsp"])
    owner = db.migration_engine()
    try:
        holder = H.Job(None, "", "SELECT twin_h16_lock('m13_asset', :a)", {"a": asset}, hold_s=2.5, eng=owner)
        t0 = time.monotonic()
        res = H.race(eng, [holder, H.submit_job(sc["wsp"], S.inspection_doc(sc["credential"]), delay_s=0.3)])
    finally:
        owner.dispose()
    assert time.monotonic() - t0 >= 2.4 and res[0].ok
    assert not res[1].ok and res[1].pgcode == "42501", res
    assert inspection_counts(db, sc["wsp"]) == (0, 0, 0, 0)


def test_the_removal_of_a_reviewer_designation_racing_a_review_or_a_transition_is_never_overtaken(world):
    """The Owner withdraws a reviewer (migration credential, a row in twin_operator_designation). A decision of that
    reviewer is recorded BEFORE the withdrawal or refused — never after it. Then: removal is effective immediately."""
    db, eng = world
    owner = db.migration_engine()
    withdraw_sql = ("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
                    "VALUES (:s, 'credential_review', 'withdraw', 'TEST FIXTURE: stands in for the Project Owner (synthetic account)', 'TEST-ONLY')")
    try:
        # deterministic: the withdrawal's transaction stays open 0.6 s; the reviewer decides 0.2 s in
        for n, action in enumerate(("review", "transition")):
            who = f"weespas-staff-06{n:02d}"
            S.designate_reviewer(db, who)
            sc = scenes(db, eng, 1, verified=(action == "transition"))[0]
            if action == "transition":
                uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
                act = H.transition_job(uid, "under_review", who, role="staff", delay_s=0.2)
            else:
                act = H.review_job(sc["credential"], "verified", reviewer=who, delay_s=0.2)
            res = H.race(eng, [H.Job(None, "", withdraw_sql, {"s": who}, hold_s=0.6, eng=owner), act])
            assert H.decisions_by_a_reviewer_not_designated_then(db) == [], (action, res)
            assert res[0].ok and not res[1].ok and res[1].pgcode == "42501", (action, res)
        # 20 rounds, 11 reviews racing the withdrawal of their reviewer
        for n, sc in enumerate(scenes(db, eng, H.ROUNDS, verified=False, assigned=False)):
            who = f"weespas-staff-07{n:02d}"
            S.designate_reviewer(db, who)
            jobs = [H.Job(None, "", withdraw_sql, {"s": who}, eng=owner)] + \
                   [H.review_job(sc["credential"], ("verified", "rejected", "suspended")[i % 3], reviewer=who, reason=f"TEST FIXTURE {i}")
                    for i in range(H.ACTORS - 1)]
            res = H.race(eng, jobs)
            H.no_deadlock_or_serialization_failure(res)
            assert res[0].ok and all(r.ok or r.pgcode == "42501" for r in res[1:]), res
            # effective immediately: nothing of that reviewer after the withdrawal
            for job in (H.review_job(sc["credential"], "verified", reviewer=who),
                        H.Job(who, "staff", "SELECT twin_professional_read('review_queue', 'TEST FIXTURE read', 'req-h16')", {})):
                with pytest.raises(DBAPIError) as e:
                    S.call(eng, job.sql, job.params, who, "staff")
                assert e.value.orig.pgcode == "42501"
        assert H.decisions_by_a_reviewer_not_designated_then(db) == []
    finally:
        owner.dispose()


# ---- deadlocks: everything at once on one building ----------------------------------------------------------------------------
def test_mixed_operations_on_one_building_never_deadlock_and_leave_valid_histories(world):
    """16 sessions per round, 20 rounds: BIM uploads and withdrawals, ownership attestations, condition submissions,
    assignments and withdrawals, credential decisions, inspection submissions (also for a second building of the same
    professional), transitions and reads — all on the same building, credential and inspection. No deadlock (40P01), no
    serialization failure (40001); every refusal is one the function states; the histories are valid."""
    db, eng = world
    expected_refusals = {"42501", "23001", "23505", "23514", "P0002"}
    for n, (sc, other) in enumerate(zip(scenes(db, eng, H.ROUNDS), scenes(db, eng, H.ROUNDS, verified=False, assigned=False))):
        S.assign(eng, other["wsp"], sc["credential"])                           # the same professional, a second building
        uid = S.submit(eng, sc["wsp"], S.inspection_doc(sc["credential"]))["inspection_uid"]
        S.transition(eng, uid, "under_review", REVIEWER, role="staff")
        product = S12.bim_record(eng, sc["wsp"], S12.bim_document(sha=f"{n + 1:064x}"))["product_uid"]
        doc = S.inspection_doc(sc["credential"])
        cdoc = S12.submission([{"attribute": "construction_year", "value": 1999, "unit": "year"}])
        jobs = [
            H.bim_record_job(sc["wsp"], S12.bim_document(sha=f"{n + 1:064x}")), H.bim_record_job(sc["wsp"], S12.bim_document(sha="fe" * 32)),
            H.bim_withdraw_job(sc["wsp"], product), H.attest_job(sc["wsp"]),
            H.condition_submit_job(sc["wsp"], cdoc), H.condition_submit_job(sc["wsp"], cdoc),
            H.assign_job(sc["wsp"], sc["credential"], valid_until=UNTIL), H.assign_job(sc["wsp"], sc["credential"], action="withdraw"),
            H.review_job(sc["credential"], "suspended"), H.review_job(sc["credential"], "verified", reviewer=REVIEWERS[1]),
            H.submit_job(sc["wsp"], H.as_the_api_would(doc)), H.submit_job(sc["wsp"], H.as_the_api_would(doc)),
            H.submit_job(other["wsp"], S.inspection_doc(sc["credential"])),
            H.transition_job(uid, "professionally_verified"), H.transition_job(uid, "rejected", REVIEWER, role="staff"),
            H.Job(OWNER, "user", "SELECT twin_inspection_read(:w, 'TEST FIXTURE read', 'req-h16')", {"w": sc["wsp"]}),
        ]
        if n % 2:
            jobs.reverse()
        res = H.race(eng, jobs)
        H.no_deadlock_or_serialization_failure(res)
        assert not [r for r in res if not r.ok and r.pgcode not in expected_refusals], res
        assert H.bim_chain_problems(H.bim_chain(db, sc["wsp"])) == []
        assert H.event_chain_problems(H.event_chain(db, uid)) == []
        assert repeats(assignment_rows(db, sc["wsp"]), 5) == 0 and repeats(review_rows(db, sc["credential"]), 5) == 0
        assert inspection_counts(db, sc["wsp"])[0] in (1, 2)
    assert H.verifications_resting_on_a_superseded_review(db) == []
    assert H.inspections_submitted_on_a_superseded_assignment_or_review(db) == []
    with eng.connect() as c:
        assert c.execute(text("SELECT 1")).scalar() == 1
