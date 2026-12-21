"""AC-C13-2 (M13 / WP-C13) — "… a dispute follows the M13 workflow to a recorded outcome".

The workflow (OD-38 / Q-06 OPEN — their safe default, docs/commerce/review-moderation.md): the party a decision went
against disputes it ONCE with a statement (the reviewer of a hidden review; the shop's seller account of a kept one);
the provisional first-response date (06 §7: 30 days) is recorded and shown, never enforced; a platform moderator OTHER
than the one who decided records ``upheld`` or ``overturned`` with a required reason; ``overturned`` reverses the
visibility; the outcome and its reason are appended to the business's audit log; a recorded outcome is final.
Real RS256 tokens; SQLite and (COMMERCE_TEST_DB=postgres) PostgreSQL as commerce_app / commerce_staff.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text

from PE.commerce.models.business import BusinessIdentityEvent
from PE.commerce.models.review_moderation import ReviewDispute

from .governance_support import API, auth
from .operations_support import ops_client
from .test_moderation import MODERATOR, SECOND_MODERATOR, detail, ok, public, report, reviewed_shop, staff


@pytest.fixture
def client(db_session):
    from PE.commerce.main import app
    yield ops_client(db_session)
    app.dependency_overrides.clear()


def decided(client, tag, decision, *, reporter=None):
    w = reviewed_shop(client, tag)
    w["case_id"] = report(client, reporter or f"{tag}-reporter", w)["case_id"]
    ok(client.post(f"{API}/moderation/review-cases/{w['case_id']}/decision",
                   json={"decision": decision, "reason": f"first decision: {decision}"}, headers=staff()))
    return w


def dispute(client, who, w, statement="I bought it; the review is true.", status=201):
    r = client.post(f"{API}/me/review-moderation/{w['case_id']}/dispute", json={"statement": statement},
                    headers=auth(who))
    assert r.status_code == status, r.text
    return r.json()


def test_the_reviewer_disputes_a_hide_and_another_moderator_overturns_it_to_a_recorded_outcome(client, db_session):
    w = decided(client, "c13p", "hide")
    assert public(client, w)["items"] == []

    d = dispute(client, w["buyer"], w, "  The   kettle really was broken; I can show the receipt. ")
    assert (d["opened_role"], d["state"], d["outcome"]) == ("reviewer", "open", None)
    assert d["statement"] == "The kettle really was broken; I can show the receipt."
    assert d["respond_by_basis"].startswith("provisional")
    from datetime import datetime
    opened, respond_by = datetime.fromisoformat(d["opened_at"]), datetime.fromisoformat(d["respond_by"])
    assert respond_by - opened == timedelta(days=30)                       # 06 §7 provisional, Q-06 open

    # the party sees the open dispute; the moderators' queue lists it
    (mine,) = ok(client.get(f"{API}/me/review-moderation", headers=auth(w["buyer"])))["items"]
    assert mine["dispute"]["state"] == "open" and mine["can_dispute"] is False
    queue = ok(client.get(f"{API}/moderation/review-cases", params={"view": "disputed"}, headers=staff()))
    (case,) = [c for c in queue["items"] if c["id"] == w["case_id"]]
    assert case["dispute"]["id"] == d["id"]

    url = f"{API}/moderation/review-disputes/{d['id']}/outcome"
    # the moderator who decided does not adjudicate the dispute of the decision
    r = client.post(url, json={"outcome": "overturned", "reason": "I was wrong"}, headers=staff(MODERATOR))
    assert (r.status_code, detail(r)) == (403, "decider-cannot-adjudicate")
    detail_ = ok(client.get(f"{API}/moderation/review-cases/{w['case_id']}", headers=staff(MODERATOR)))
    assert detail_["decided_by_me"] is True
    # an outcome needs its reason
    assert client.post(url, json={"outcome": "overturned", "reason": " "}, headers=staff(SECOND_MODERATOR)).status_code == 422
    assert client.post(url, json={"outcome": "maybe", "reason": "x"}, headers=staff(SECOND_MODERATOR)).status_code == 422
    # a party is no moderator
    assert client.post(url, json={"outcome": "overturned", "reason": "mine"}, headers=auth(w["buyer"])).status_code == 403

    reason = "The receipt matches the order; the account is about the product, not a person."
    out = ok(client.post(url, json={"outcome": "overturned", "reason": reason}, headers=staff(SECOND_MODERATOR)))
    assert out["review_visible"] is True and out["dispute"]["state"] == "resolved"
    assert (out["dispute"]["outcome"], out["dispute"]["outcome_reason"]) == ("overturned", reason)
    assert [a["event"] for a in out["audit"]] == ["review_moderation_decided", "review_dispute_resolved"]
    resolved = out["audit"][1]
    assert (resolved["actor"], resolved["actor_kind"]) == (SECOND_MODERATOR, "platform")
    assert resolved["detail"]["reason"] == reason and resolved["detail"]["outcome"] == "overturned"
    assert resolved["detail"]["dispute_id"] == d["id"] and resolved["detail"]["review_visible"] is True

    # recorded in the business audit log; the review is back in the list and the rating
    db_session.expire_all()
    events = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.business_id == w["business_id"],
        BusinessIdentityEvent.event.in_(("review_moderation_decided", "review_dispute_resolved"))).all()
    assert sorted(e.event for e in events) == ["review_dispute_resolved", "review_moderation_decided"]
    page = public(client, w)
    assert [i["id"] for i in page["items"]] == [w["review_id"]] and page["summary"]["count"] == 1

    # final: a second outcome is refused, nothing more is logged; the party sees the outcome
    r = client.post(url, json={"outcome": "upheld", "reason": "again"}, headers=staff("c13-moderator-3"))
    assert (r.status_code, detail(r)) == (409, "already-resolved")
    (mine,) = ok(client.get(f"{API}/me/review-moderation", headers=auth(w["buyer"])))["items"]
    assert (mine["dispute"]["outcome"], mine["dispute"]["outcome_reason"], mine["review_visible"]) == \
        ("overturned", reason, True)
    assert client.get(f"{API}/moderation/review-cases", params={"view": "disputed"},
                      headers=staff()).json()["items"] == []


def test_the_shop_disputes_a_keep_and_the_decision_is_upheld(client):
    w = decided(client, "c13q", "keep")
    assert detail(client.post(f"{API}/me/review-moderation/{w['case_id']}/dispute", json={"statement": "unfair"},
                              headers=auth(w["buyer"]))) == "decision-not-against-you"
    d = dispute(client, w["owner"], w, "The customer never collected; this is a competitor.")
    assert d["opened_role"] == "shop"
    out = ok(client.post(f"{API}/moderation/review-disputes/{d['id']}/outcome",
                         json={"outcome": "upheld", "reason": "The order was settled by this buyer."},
                         headers=staff(SECOND_MODERATOR)))
    assert out["review_visible"] is True and out["dispute"]["outcome"] == "upheld"
    assert out["audit"][-1]["detail"]["review_visible"] is True
    assert [i["id"] for i in public(client, w)["items"]] == [w["review_id"]]


def test_an_upheld_hide_stays_hidden(client):
    w = decided(client, "c13r", "hide")
    d = dispute(client, w["buyer"], w)
    out = ok(client.post(f"{API}/moderation/review-disputes/{d['id']}/outcome",
                         json={"outcome": "upheld", "reason": "Personal attack stands."}, headers=staff(SECOND_MODERATOR)))
    assert out["review_visible"] is False and public(client, w)["items"] == []


def test_dispute_refusals(client):
    w = reviewed_shop(client, "c13s")
    case_id = report(client, "c13s-reporter", w)["case_id"]
    w["case_id"] = case_id
    # nothing decided yet
    assert detail(client.post(f"{API}/me/review-moderation/{case_id}/dispute", json={"statement": "early"},
                              headers=auth(w["buyer"]))) == "not-decided"
    ok(client.post(f"{API}/moderation/review-cases/{case_id}/decision", json={"decision": "hide", "reason": "abuse"},
                   headers=staff()))
    # a stranger: the case does not exist for them
    assert client.post(f"{API}/me/review-moderation/{case_id}/dispute", json={"statement": "x"},
                       headers=auth("c13s-stranger")).status_code == 404
    # the reporter and the shop: the decision did not go against them
    for who in ("c13s-reporter", w["owner"]):
        assert detail(client.post(f"{API}/me/review-moderation/{case_id}/dispute", json={"statement": "x"},
                                  headers=auth(who))) == "decision-not-against-you"
    # a statement is required; one dispute per decision
    assert client.post(f"{API}/me/review-moderation/{case_id}/dispute", json={"statement": "  "},
                       headers=auth(w["buyer"])).status_code == 422
    dispute(client, w["buyer"], w)
    assert detail(client.post(f"{API}/me/review-moderation/{case_id}/dispute", json={"statement": "again"},
                              headers=auth(w["buyer"]))) == "already-disputed"
    assert client.post(f"{API}/moderation/review-disputes/no-such/outcome", json={"outcome": "upheld", "reason": "x"},
                       headers=staff(SECOND_MODERATOR)).status_code == 404


def test_a_recorded_outcome_is_never_rewritten_in_the_database(client, db_session, request):
    w = decided(client, "c13t", "hide")
    d = dispute(client, w["buyer"], w)
    ok(client.post(f"{API}/moderation/review-disputes/{d['id']}/outcome",
                   json={"outcome": "upheld", "reason": "stands"}, headers=staff(SECOND_MODERATOR)))
    statements = [f"UPDATE review_disputes SET outcome = 'overturned' WHERE id = '{d['id']}'",
                  f"UPDATE review_disputes SET outcome_reason = 'rewritten' WHERE id = '{d['id']}'",
                  f"DELETE FROM review_disputes WHERE id = '{d['id']}'"]
    if db_session.get_bind().dialect.name == "postgresql":
        from .conftest import owner_engine_for
        engine = owner_engine_for(request, db_session)
        # the visibility of an upheld hide cannot be flipped without an overturned dispute
        statements.append(f"UPDATE review_moderation_cases SET hidden = false WHERE id = '{w['case_id']}'")
        for sql in statements:
            with pytest.raises(Exception) as exc:
                with engine.begin() as c:
                    c.execute(text(sql))
            assert "review" in str(exc.value).lower(), sql
        engine.dispose()
    else:
        for sql in statements:
            with pytest.raises(Exception):
                db_session.execute(text(sql))
            db_session.rollback()
    db_session.expire_all()
    row = db_session.query(ReviewDispute).filter(ReviewDispute.id == d["id"]).one()
    assert (row.state, row.outcome, row.outcome_reason) == ("resolved", "upheld", "stands")
