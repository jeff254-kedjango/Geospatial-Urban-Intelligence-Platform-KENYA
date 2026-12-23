"""Hardening 2026-12-22 — the BIM product register (twin 0028, serialised by twin 0031) under REAL concurrency: 12
simultaneous database sessions per race, 20 rounds each, on a disposable PostgreSQL. Findings BIM-H01 (identical uploads)
and BIM-H02 (simultaneous withdrawals) of the Owner's register, different content racing for one building, and an upload
racing a withdrawal. Assertions are on the COMMITTED rows. Every building, owner, hash and product is a TEST FIXTURE.

The invariant ("a valid history"): ordered as the database decides the current product (recorded_at, product_uid), the
accepted / withdrawn rows of a building are a history some sequence of single calls could have produced —
  * an accepted row never repeats the product that was current before it (same bytes, converter, version, profile):
    such a call is answered with THAT product (replay), and records nothing;
  * a withdrawal withdraws the product that was current immediately before it; a product is withdrawn at most once."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from . import h16_db_support as H
from . import m12_support as S
from .m12_support import OWNER

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(scope="module")
def world(cluster, _twin_database_assertions):
    db = H.module_db(cluster)
    eng = S.owner_engine(db)
    yield db, eng
    eng.dispose()
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


def owned(db, eng, n: int) -> list[str]:
    ids = S.make_buildings(db, n)
    for w in ids:
        S.attest(eng, w, OWNER)
    return ids


def counts(db, wsp_id: str) -> dict:
    row = H.q(db, """SELECT (SELECT count(*) FROM bim_product b WHERE b.asset_uid = a.asset_uid AND b.status = 'accepted'),
                            (SELECT count(*) FROM bim_product b WHERE b.asset_uid = a.asset_uid AND b.status = 'withdrawn'),
                            (SELECT count(*) FROM restricted_access_audit x WHERE x.asset_uid = a.asset_uid AND x.action = 'bim.accepted'),
                            (SELECT count(*) FROM restricted_access_audit x WHERE x.asset_uid = a.asset_uid AND x.action = 'bim.withdrawn'),
                            (SELECT count(*) FROM provenance p JOIN bim_product b ON b.provenance_uid = p.provenance_uid WHERE b.asset_uid = a.asset_uid),
                            (SELECT count(*) FROM dataset_generation g WHERE g.source_system = 'owner_bim'
                                AND g.external_generation_id IN (SELECT b.product_uid::text FROM bim_product b WHERE b.asset_uid = a.asset_uid))
                       FROM asset a WHERE a.wsp_id = :w""", w=wsp_id)[0]
    return dict(zip(("accepted", "withdrawn", "audit_accepted", "audit_withdrawn", "provenance", "generations"), row))


def current(eng, wsp_id: str):
    return S.read(eng, wsp_id, "bim")["data"]["current_product_uid"]


# ---- BIM-H01 ----------------------------------------------------------------------------------------------------------
def test_bim_h01_simultaneous_identical_uploads_record_one_product_and_answer_it_to_everyone(world):
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        sha = f"{n + 1:064x}"
        res = H.race(eng, [H.bim_record_job(w, S.bim_document(sha=sha)) for _ in range(H.ACTORS)])   # each call: its own product_uid
        c = counts(db, w)
        problems = H.bim_chain_problems(H.bim_chain(db, w))
        answers = {r.value["product_uid"] for r in res if r.ok}
        new = [r for r in res if r.ok and r.value["replay"] is False]
        committed = [r["product_uid"] for r in H.bim_chain(db, w)]
        if (c["accepted"], c["audit_accepted"], c["provenance"], c["generations"]) != (1, 1, 1, 1) or problems \
                or not all(r.ok for r in res) or len(answers) != 1 or len(new) != 1 or answers != set(committed):
            failures.append((n, c, H.codes(res), len(answers), len(new), problems[:2]))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds broke 'one product, the same answer to all': {failures[:3]}"


# ---- BIM-H02 ----------------------------------------------------------------------------------------------------------
def test_bim_h02_simultaneous_withdrawals_record_one_withdrawal_and_the_others_are_replays(world):
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        product = S.bim_record(eng, w, S.bim_document(sha=f"{n + 1:064x}"))["product_uid"]
        res = H.race(eng, [H.bim_withdraw_job(w, product) for _ in range(H.ACTORS)])
        c = counts(db, w)
        problems = H.bim_chain_problems(H.bim_chain(db, w))
        answers = {r.value["withdrawal_uid"] for r in res if r.ok}
        new = [r for r in res if r.ok and not r.value.get("replay")]
        if (c["withdrawn"], c["audit_withdrawn"]) != (1, 1) or problems or not all(r.ok for r in res) or len(answers) != 1 \
                or len(new) != 1 or current(eng, w) is not None \
                or any(r.value["withdrawn_product_uid"] != product or r.value["status"] != "withdrawn" for r in res if r.ok):
            failures.append((n, c, H.codes(res), len(answers), len(new), problems[:2]))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds broke 'one effective withdrawal': {failures[:3]}"


def test_a_repeated_withdrawal_is_answered_with_the_recorded_one_and_an_old_product_is_still_refused(world):
    """The deterministic answers (sequential): a retry after an uncertain response gets the SAME withdrawal (replay);
    a product that is not current — an older one, or one withdrawn before a newer upload — is refused (23001)."""
    db, eng = world
    w = owned(db, eng, 1)[0]
    first = S.bim_record(eng, w, S.bim_document(sha="a1" * 32))["product_uid"]
    second = S.bim_record(eng, w, S.bim_document(sha="a2" * 32))["product_uid"]
    wd = "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'TEST FIXTURE withdrawal', 'req-h16')"
    with pytest.raises(DBAPIError) as e:
        S.call(eng, wd, {"w": w, "p": first})
    assert e.value.orig.pgcode == "23001"
    done = S.call(eng, wd, {"w": w, "p": second})
    again = S.call(eng, wd, {"w": w, "p": second})
    assert done["status"] == again["status"] == "withdrawn" and again["withdrawal_uid"] == done["withdrawal_uid"]
    assert not done.get("replay") and again["replay"] is True and again["withdrawn_product_uid"] == second
    assert counts(db, w)["withdrawn"] == 1 and counts(db, w)["audit_withdrawn"] == 1
    third = S.bim_record(eng, w, S.bim_document(sha="a2" * 32))                    # the same bytes after a withdrawal: a NEW product
    assert third["replay"] is False and current(eng, w) == third["product_uid"]
    with pytest.raises(DBAPIError) as e:                                           # the withdrawn one is history now, not a replay
        S.call(eng, wd, {"w": w, "p": second})
    assert e.value.orig.pgcode == "23001" and counts(db, w)["withdrawn"] == 1


# ---- different content racing for one building ---------------------------------------------------------------------------
def test_different_content_racing_for_one_building_is_a_valid_history_with_one_current_product(world):
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        shas = [f"{(n + 1) * 1000 + k:064x}" for k in range(4)]
        jobs = [H.bim_record_job(w, S.bim_document(sha=shas[i % 4])) for i in range(H.ACTORS)]      # 4 contents × 3 sessions each
        res = H.race(eng, jobs)
        chain = H.bim_chain(db, w)
        problems = H.bim_chain_problems(chain)
        c = counts(db, w)
        recorded = {r["product_uid"]: r for r in chain}
        # every answer names a committed accepted row with the content that call submitted; every new row was answered once
        wrong = [r for r, job in zip(res, jobs) if not r.ok or r.value["product_uid"] not in recorded
                 or recorded[r.value["product_uid"]]["ifc_sha256"] != json.loads(job.params["d"])["ifc_sha256"]]
        new = sorted(r.value["product_uid"] for r in res if r.ok and r.value["replay"] is False)
        if problems or wrong or new != sorted(recorded) or {r["ifc_sha256"] for r in chain} != set(shas) \
                or current(eng, w) != chain[-1]["product_uid"] or c["accepted"] != c["audit_accepted"] or c["accepted"] != c["provenance"]:
            failures.append((n, c, H.codes(res), problems[:2], len(wrong), len(new), len(recorded)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


# ---- an upload racing a withdrawal ------------------------------------------------------------------------------------------
def test_a_new_upload_racing_the_withdrawal_of_the_current_product_stays_a_valid_history(world):
    """Kept from the Owner's register ("not a defect: a valid sequential history") — and it must STAY valid: whichever
    comes first, the NEW product ends up current; the old one is withdrawn at most once, and only while it was current."""
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        old = S.bim_record(eng, w, S.bim_document(sha=f"{(n + 1) * 10:064x}"))["product_uid"]
        new_sha = f"{(n + 1) * 10 + 1:064x}"
        jobs = [H.bim_withdraw_job(w, old) if i % 2 else H.bim_record_job(w, S.bim_document(sha=new_sha)) for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        chain = H.bim_chain(db, w)
        problems = H.bim_chain_problems(chain)
        c = counts(db, w)
        uploads = [r for r, job in zip(res, jobs) if "twin_bim_record" in job.sql]
        withdrawals = [r for r, job in zip(res, jobs) if "twin_bim_withdraw" in job.sql]
        new_rows = [r for r in chain if r["ifc_sha256"] == new_sha]
        if problems or len(new_rows) != 1 or c["withdrawn"] > 1 or current(eng, w) != new_rows[0]["product_uid"] \
                or not all(r.ok and r.value["product_uid"] == new_rows[0]["product_uid"] for r in uploads) \
                or any((not r.ok and r.pgcode != "23001") for r in withdrawals) \
                or (c["withdrawn"] == 0) != (not any(r.ok for r in withdrawals)) \
                or len({r.value["withdrawal_uid"] for r in withdrawals if r.ok}) > 1:
            failures.append((n, [(r["status"], r["ifc_sha256"][-4:]) for r in chain], c, H.codes(res), problems[:2]))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_the_same_bytes_uploaded_again_racing_the_withdrawal_of_that_product_stays_a_valid_history(world):
    """Before the withdrawal the upload is a replay of the current product; after it, a NEW product. Never two accepted
    rows in a row with the same content, never two withdrawals of one product."""
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        sha = f"{(n + 1) * 100:064x}"
        old = S.bim_record(eng, w, S.bim_document(sha=sha))["product_uid"]
        jobs = [H.bim_withdraw_job(w, old) if i % 2 else H.bim_record_job(w, S.bim_document(sha=sha)) for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        chain = H.bim_chain(db, w)
        problems = H.bim_chain_problems(chain)
        statuses = [r["status"] for r in chain]
        H.no_deadlock_or_serialization_failure(res)
        if problems or statuses not in (["accepted", "withdrawn"], ["accepted", "withdrawn", "accepted"]) \
                or any(not r.ok and r.pgcode != "23001" for r in res) \
                or current(eng, w) != (chain[-1]["product_uid"] if statuses[-1] == "accepted" else None):
            failures.append((n, statuses, H.codes(res), problems[:2]))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


# ---- rejected / quarantined files never take part ---------------------------------------------------------------------------
def test_rejected_and_quarantined_records_racing_an_accepted_upload_change_nothing_about_the_current_product(world):
    db, eng = world
    for n, w in enumerate(owned(db, eng, 5)):
        sha = f"{(n + 1) * 7:064x}"
        jobs = [H.bim_record_job(w, S.bim_document(("accepted", "rejected", "quarantined")[i % 3], sha=sha)) for i in range(H.ACTORS)]
        res = H.race(eng, jobs)
        assert all(r.ok for r in res), res
        c = counts(db, w)
        assert c["accepted"] == 1 and not H.bim_chain_problems(H.bim_chain(db, w))
        assert H.one(db, "SELECT count(*) FROM bim_product b JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w AND b.status <> 'accepted'",
                     w=w) == H.ACTORS - H.ACTORS // 3                              # every refusal is kept as its own record
        assert current(eng, w) == H.bim_chain(db, w)[0]["product_uid"]


# ---- the same class next to it: the ownership link and the owner's condition submission -------------------------------------
def test_simultaneous_attestations_of_one_owner_record_one_ownership_link(world):
    """twin_condition_owner_attest: "a link that still has more than half of the requested validity is not recorded
    again" was check-then-insert. The API attests on every owner call, so one page load is several at once."""
    db, eng = world
    failures = []
    for n, w in enumerate(S.make_buildings(db, H.ROUNDS)):
        res = H.race(eng, [H.attest_job(w) for _ in range(H.ACTORS)])
        links = H.one(db, "SELECT count(*) FROM property_owner_link l JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w)
        audits = H.one(db, "SELECT count(*) FROM restricted_access_audit x JOIN asset a USING (asset_uid) "
                           "WHERE a.wsp_id = :w AND x.action = 'condition.owner_link.attested'", w=w)
        renewed = [r for r in res if r.ok and r.value["renewed"]]
        if links != 1 or audits != 1 or not all(r.ok for r in res) or len(renewed) != 1 or len({r.value["link_uid"] for r in res if r.ok}) != 1:
            failures.append((n, links, audits, H.codes(res), len(renewed)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"


def test_simultaneous_identical_condition_submissions_record_one_submission_and_replay_it(world):
    """twin_condition_submit: UNIQUE (subject, idempotency_key) already kept the rows single — but the losers of the race
    were answered 23505, the code of "this key was used for a DIFFERENT submission" (the API's 409), not the replay."""
    db, eng = world
    failures = []
    for n, w in enumerate(owned(db, eng, H.ROUNDS)):
        doc = S.submission([{"attribute": "construction_year", "value": 1990 + n, "unit": "year"},
                            {"attribute": "roof_material", "value": "iron_sheet", "unit": "1"}])
        res = H.race(eng, [H.condition_submit_job(w, doc) for _ in range(H.ACTORS)])
        subs, assertions, audits = H.q(db, """
            SELECT (SELECT count(*) FROM condition_submission s WHERE s.asset_uid = a.asset_uid),
                   (SELECT count(*) FROM attribute_assertion x WHERE x.asset_uid = a.asset_uid),
                   (SELECT count(*) FROM restricted_access_audit x WHERE x.asset_uid = a.asset_uid AND x.action = 'condition.submitted')
              FROM asset a WHERE a.wsp_id = :w""", w=w)[0]
        new = [r for r in res if r.ok and r.value["replay"] is False]
        if (subs, assertions, audits) != (1, 2, 1) or not all(r.ok for r in res) or len(new) != 1 \
                or len({r.value["submission_uid"] for r in res if r.ok}) != 1 \
                or any(len(r.value["assertions"]) != 2 for r in res if r.ok):
            failures.append((n, subs, assertions, audits, H.codes(res), len(new)))
    assert not failures, f"{len(failures)} of {H.ROUNDS} rounds: {failures[:3]}"
    # the key with OTHER content is still the conflict it was
    w = owned(db, eng, 1)[0]
    doc = S.submission([{"attribute": "construction_year", "value": 2001, "unit": "year"}])
    S.submit(eng, w, doc)
    with pytest.raises(DBAPIError) as e:
        S.submit(eng, w, {**doc, "statement": "TEST FIXTURE: other content"})
    assert e.value.orig.pgcode == "23505" and "different submission" in str(e.value.orig)
    assert H.one(db, "SELECT count(*) FROM condition_submission s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == 1
    with eng.connect() as c:                                                   # (the engine is still usable: no session was left behind)
        assert c.execute(text("SELECT 1")).scalar() == 1
