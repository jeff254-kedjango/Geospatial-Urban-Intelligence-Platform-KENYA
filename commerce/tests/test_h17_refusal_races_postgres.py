"""Hardening round 2026-12-22, pass 2 (H17-03, H17-04; outbox-delivery, item H) — two races pass 1 expected its global
handler (a database refusal, SQLSTATE 42501 → 403 ``permission-denied``, commerce/main.py) to cover, attacked here
on PostgreSQL as production provisions it (tests/operations_pg_support.py): the real application on ``commerce_app``
and the platform routes on ``commerce_staff``, every request its own session and database-verified principal, real
threads released by one barrier, ``H16_ROUNDS`` rounds (at least 10). Record: docs/commerce/concurrency-and-load.md §7.

  H17-03  Several moderators decide ONE review-moderation case (and adjudicate ONE dispute) at the same instant:
          exactly one decision stands, there is one audit row, and every other moderator is told what happened —
          409 ``already-decided`` / ``already-resolved`` — not 403 "permission denied" (the guard's refusal of the
          second UPDATE, which the handler turned into a refusal of the PERSON).
  H17-04  The Owner removes a Manager while the Staff invitations that Manager issued are being accepted and
          declined: the removal SUCCEEDS (it was rolled back whole by the invitation guard — the Manager stayed),
          every invitation ends in exactly one state, and an accepted invitation has exactly one membership.

Synthetic persons, businesses and reviews of a disposable database.
"""
from __future__ import annotations

import os
import uuid

import pytest

from PE.commerce.core import tenancy

from .governance_support import API, auth, business, code, idem, invite, member, shop
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ROUNDS = max(10, int(os.environ.get("H16_ROUNDS", "20")) // 2)
OWNER, REPORTER = "h17r-owner", "h17r-reporter"
MODERATORS = 6


def ok(r, status=200):
    assert r.status_code == status, f"{r.status_code}: {r.text}"
    return r.json()


@pytest.fixture(scope="module")
def it():
    from PE.commerce.core.config import settings
    db = build_database("h17r")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    try:
        tenancy.override_purpose_engines({"staff": db.engine("commerce_staff", pool_size=12, max_overflow=4)})
        with serving(db) as clients:
            c = clients()
            db.business_id = business(c, OWNER, "H17 Refusal Traders")["business_id"]
            db.shop_id = shop(c, OWNER, "H17 refusal shop", db.business_id)["id"]
            db.listing = ok(c.post(f"{API}/shops/{db.shop_id}/listings", json={
                "title": "H17 kettle", "price_cents": 10000, "stock_qty": 900, "pricing_mode": "fixed"},
                headers=auth(OWNER)), 201)["id"]
        yield db
    finally:
        tenancy.override_purpose_engines({})
        settings.admission_max_inflight = previous
        drop_database(db)


def _codes(results) -> list:
    return [r if isinstance(r, Exception) else (r.status_code, r.text[:160]) for r in results]


def _no_server_error(results) -> None:
    bad = [x for x in _codes(results) if isinstance(x, Exception) or x[0] >= 500]
    assert not bad, bad


def _reported_review(client, it) -> tuple[str, str, str]:
    """A settled sale, its one-star review and a report of it: (reviewer, review id, open case id)."""
    buyer = f"h17r-buyer-{uuid.uuid4().hex[:8]}"
    order = ok(client.post(f"{API}/orders", json={"listing_id": it.listing},
                           headers={**auth(buyer), **idem(uuid.uuid4().hex)}), 201)
    ok(client.post(f"{API}/orders/{order['id']}/settle", headers={**auth(buyer), **idem(uuid.uuid4().hex)}))
    review = ok(client.post(f"{API}/orders/{order['id']}/review", json={"rating": 1, "body": "synthetic complaint"},
                            headers=auth(buyer)), 201)["id"]
    case = ok(client.post(f"{API}/reviews/{review}/reports", json={"reason": "abusive"},
                          headers=auth(REPORTER)), 201)["case_id"]
    return buyer, review, case


def _audit(it, event: str, needle: str) -> int:
    return scalar(it, "SELECT count(*) FROM business_identity_events WHERE business_id = :b AND event = :e "
                      "AND detail LIKE :n", b=it.business_id, e=event, n=f"%{needle}%")


# ----------------------------- H17-03: one case, several moderators -----------------------------

def test_h17_03_moderators_deciding_one_case_at_once_one_decision_stands_and_the_others_are_told_409(it):
    with serving(it, pool_size=MODERATORS + 4) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(MODERATORS)]
        for round_no in range(ROUNDS):
            _buyer, _review, case = _reported_review(setup, it)
            moderators = [f"h17r-mod-{round_no}-{i}" for i in range(MODERATORS)]

            def decide(i):
                return thread_clients[i].post(
                    f"{API}/moderation/review-cases/{case}/decision",
                    json={"decision": "hide" if i % 2 else "keep", "reason": f"reason of moderator {i}"},
                    headers=auth(moderators[i], role="staff"))
            results = together(MODERATORS, decide)
            _no_server_error(results)
            winners = [i for i, r in enumerate(results) if r.status_code == 200]
            assert len(winners) == 1, f"round {round_no}: {_codes(results)}"
            losers = [r for i, r in enumerate(results) if i != winners[0]]
            assert [(r.status_code, r.json()["detail"]) for r in losers] == [(409, "already-decided")] * (
                MODERATORS - 1), f"round {round_no}: {_codes(results)}"
            # exactly the winner's decision stands — whole (its own reason, its own name, the visibility it names)
            (w,) = winners
            assert rows(it, "SELECT state, decision, decision_reason, decided_by, hidden FROM "
                            "review_moderation_cases WHERE id = :c", c=case) == [
                ("decided", "hide" if w % 2 else "keep", f"reason of moderator {w}", moderators[w], bool(w % 2))]
            assert _audit(it, "review_moderation_decided", case) == 1


def test_h17_03_moderators_adjudicating_one_dispute_at_once_one_outcome_stands_and_the_others_are_told_409(it):
    with serving(it, pool_size=MODERATORS + 4) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(MODERATORS)]
        for round_no in range(ROUNDS):
            buyer, _review, case = _reported_review(setup, it)
            ok(setup.post(f"{API}/moderation/review-cases/{case}/decision",
                          json={"decision": "hide", "reason": "abuse"}, headers=auth("h17r-decider", role="staff")))
            dispute = ok(setup.post(f"{API}/me/review-moderation/{case}/dispute", json={"statement": "it is true"},
                                    headers=auth(buyer)), 201)["id"]
            moderators = [f"h17r-adj-{round_no}-{i}" for i in range(MODERATORS)]

            def resolve(i):
                return thread_clients[i].post(
                    f"{API}/moderation/review-disputes/{dispute}/outcome",
                    json={"outcome": "overturned" if i % 2 else "upheld", "reason": f"outcome of moderator {i}"},
                    headers=auth(moderators[i], role="admin"))
            results = together(MODERATORS, resolve)
            _no_server_error(results)
            winners = [i for i, r in enumerate(results) if r.status_code == 200]
            assert len(winners) == 1, f"round {round_no}: {_codes(results)}"
            losers = [r for i, r in enumerate(results) if i != winners[0]]
            assert [(r.status_code, r.json()["detail"]) for r in losers] == [(409, "already-resolved")] * (
                MODERATORS - 1), f"round {round_no}: {_codes(results)}"
            (w,) = winners
            overturned = bool(w % 2)
            assert rows(it, "SELECT state, outcome, outcome_reason, resolved_by FROM review_disputes WHERE id = :d",
                        d=dispute) == [("resolved", "overturned" if overturned else "upheld",
                                        f"outcome of moderator {w}", moderators[w])]
            # the review's visibility is the winning outcome's: hidden by the decision, shown again only if overturned
            assert scalar(it, "SELECT hidden FROM review_moderation_cases WHERE id = :c", c=case) is (not overturned)
            assert _audit(it, "review_dispute_resolved", dispute) == 1
            assert _audit(it, "review_moderation_decided", case) == 1


# ----------------------------- H17-04: a Manager removed while its invitations are answered -----------------------------

INVITEES = 6


def test_h17_04_removing_a_manager_while_its_invitations_are_answered_succeeds_and_each_ends_in_one_state(it):
    with serving(it, pool_size=INVITEES + 5) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(INVITEES + 1)]
        seen = {"accepted": 0, "declined": 0, "revoked": 0}
        for round_no in range(ROUNDS):
            manager = f"h17r-mgr-{uuid.uuid4().hex[:8]}"
            membership = member(setup, OWNER, it.business_id, manager, "manager")["membership_id"]
            invitees = [f"h17r-inv-{uuid.uuid4().hex[:8]}" for _ in range(INVITEES)]
            invitations = [invite(setup, manager, it.business_id, who, "staff", duty_profile="cashier",
                                  shop_id=it.shop_id)["invitation_id"] for who in invitees]

            def work(i):
                c = thread_clients[i]
                if i == INVITEES:
                    return c.post(f"{API}/businesses/{it.business_id}/members/{membership}/revoke",
                                  json={"reason": "left the business"}, headers=auth(OWNER))
                answer = "accept" if i % 2 == 0 else "decline"
                return c.post(f"{API}/me/invitations/{invitations[i]}/{answer}", headers=auth(invitees[i]))
            results = together(INVITEES + 1, work)
            _no_server_error(results)
            # THE REMOVAL SUCCEEDS, whatever the invited people did in the same instant
            assert results[INVITEES].status_code == 200, f"round {round_no}: {_codes(results)}"
            assert scalar(it, "SELECT revoked_at IS NOT NULL FROM memberships WHERE id = :m", m=membership) is True
            states = dict(rows(it, "SELECT id, state FROM membership_invitations WHERE id = ANY(:ids)",
                               ids=invitations))
            for i, who in enumerate(invitees):
                r, state = results[i], states[invitations[i]]
                memberships = scalar(it, "SELECT count(*) FROM memberships WHERE invitation_id = :i",
                                     i=invitations[i])
                if i % 2 == 0 and r.status_code == 201:                # accepted before the removal reached it
                    assert (state, memberships) == ("accepted", 1), (round_no, i, state, memberships)
                elif i % 2 == 1 and r.status_code == 200:              # declined before the removal reached it
                    assert (state, memberships) == ("declined", 0), (round_no, i, state, memberships)
                else:                                                  # the removal withdrew it first
                    assert r.status_code == 409 and code(r) in (
                        "invitation-not-pending", "invitation-not-acceptable"), (round_no, i, r.status_code, r.text)
                    assert (state, memberships) == ("revoked", 0), (round_no, i, state, memberships)
                seen[state] += 1
            # nothing of the removed Manager's stays half-granted: no invitation of its is still pending
            assert scalar(it, "SELECT count(*) FROM membership_invitations WHERE invited_by = :m AND state = 'pending'",
                          m=manager) == 0
            # the removed Manager opens nothing afterwards
            after = setup.get(f"{API}/businesses/{it.business_id}/invitations", headers=auth(manager))
            assert 400 <= after.status_code < 500, after.text
        assert sum(seen.values()) == ROUNDS * INVITEES
