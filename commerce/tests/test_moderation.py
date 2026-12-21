"""AC-C13-2 (M13 / WP-C13) — "A reported review enters moderation; a decision and its reason are in the audit log".

Driven through the API with real RS256 Commerce tokens (no principal override): the shop owner registers a business and
a shop, lists an item, the buyer settles an order and writes the verified review; other people report it; a platform
moderator (a Weespas ``staff`` / ``admin`` token — require_staff) decides. On SQLite and, with COMMERCE_TEST_DB=postgres,
on PostgreSQL as ``commerce_app`` with the platform routes on the ``commerce_staff`` purpose role (tests/conftest.py).

OD-38 is OPEN: what is asserted is its SAFE DEFAULT (docs/commerce/review-moderation.md) — a report hides nothing and the
review keeps counting until a person decides; a decision needs a reason; ``hide`` soft-hides (never deletes); the
decision and its reason are appended to the business's existing audit log (business_identity_events); nobody but the
moderators' audit view learns who reported, who reviewed or who moderated.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from PE.commerce.models.business import BusinessIdentityEvent
from PE.commerce.models.review import Review
from PE.commerce.models.review_moderation import ReviewModerationCase, ReviewReport

from .governance_support import API, auth, business, idem, shop
from .operations_support import ops_client

MODERATOR, SECOND_MODERATOR = "c13-moderator-1", "c13-moderator-2"


@pytest.fixture
def client(db_session):
    from PE.commerce.main import app
    yield ops_client(db_session)
    app.dependency_overrides.clear()


def ok(response, status=200):
    assert response.status_code == status, f"{response.status_code}: {response.text}"
    return response.json()


def detail(response) -> str:
    d = response.json().get("detail")
    return d.get("code") if isinstance(d, dict) else d


def staff(sub=MODERATOR, role="staff"):
    return auth(sub, role=role)


def reviewed_shop(client, tag: str, *, rating: int = 1, body: str = "Sold me a broken kettle") -> dict:
    """An owner's shop with one VERIFIED review: the buyer of a settled order wrote it."""
    owner, buyer = f"{tag}-owner", f"{tag}-buyer"
    biz = business(client, owner, f"{tag} Traders")
    sh = shop(client, owner, f"{tag} shop", biz["business_id"])
    listing = ok(client.post(f"{API}/shops/{sh['id']}/listings",
                             json={"title": "Kettle", "price_cents": 10000, "stock_qty": 5, "pricing_mode": "fixed"},
                             headers=auth(owner)), 201)
    order = ok(client.post(f"{API}/orders", json={"listing_id": listing["id"]},
                           headers={**auth(buyer), **idem(f"o-{uuid.uuid4().hex}")}), 201)
    settled = ok(client.post(f"{API}/orders/{order['id']}/settle",
                             headers={**auth(buyer), **idem(f"s-{uuid.uuid4().hex}")}))
    assert settled["status"] == "SETTLED"
    review = ok(client.post(f"{API}/orders/{order['id']}/review", json={"rating": rating, "body": body},
                            headers=auth(buyer)), 201)
    return {"owner": owner, "buyer": buyer, "business_id": biz["business_id"], "shop_id": sh["id"],
            "seller_id": review["seller_id"], "review_id": review["id"]}


def public(client, w) -> dict:
    return ok(client.get(f"{API}/sellers/{w['seller_id']}/reviews", headers=auth("c13-anyone")))


def report(client, who, w, reason="abusive", note=None, status=201):
    body = {"reason": reason} if note is None else {"reason": reason, "note": note}
    r = client.post(f"{API}/reviews/{w['review_id']}/reports", json=body, headers=auth(who))
    assert r.status_code == status, r.text
    return r.json()


def all_strings(value, out=None) -> set:
    out = set() if out is None else out
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(str(k))
            all_strings(v, out)
    elif isinstance(value, list):
        for v in value:
            all_strings(v, out)
    elif isinstance(value, str):
        out.add(value)
    return out


# ----------------------------- a report enters moderation (and hides nothing) -----------------------------

def test_a_reported_review_enters_moderation_and_stays_visible_and_counted_until_a_person_decides(client, db_session):
    w = reviewed_shop(client, "c13a")
    before = public(client, w)
    assert before["summary"]["count"] == 1 and before["items"][0]["under_review"] is False

    out = report(client, "c13a-neighbour", w, "false_or_misleading", "  This   never happened ")
    assert out["review_id"] == w["review_id"] and out["review_state"] == "under_review"

    # the case is open, in the queue, with the report — and nothing was hidden
    queue = ok(client.get(f"{API}/moderation/review-cases", params={"view": "open"}, headers=staff()))
    (case,) = [c for c in queue["items"] if c["review"]["id"] == w["review_id"]]
    assert case["id"] == out["case_id"] and case["state"] == "open" and case["review_visible"] is True
    assert case["report_count"] == 1 and case["report_reasons"] == {"false_or_misleading": 1}
    assert case["review"]["verified"] is True and case["review"]["basis"] == "verified_purchase"
    after = public(client, w)
    assert after["summary"] == before["summary"]                               # still counted
    assert [(i["id"], i["under_review"]) for i in after["items"]] == [(w["review_id"], True)]

    # a second reporter joins the SAME case; the shop owner may report too (a report decides nothing)
    second = report(client, w["owner"], w, "spam")
    assert second["case_id"] == out["case_id"]
    detail_ = ok(client.get(f"{API}/moderation/review-cases/{out['case_id']}", headers=staff()))
    assert detail_["report_count"] == 2 and [r["reason"] for r in detail_["reports"]] == ["false_or_misleading", "spam"]
    assert detail_["reports"][0]["note"] == "This never happened"              # cleaned, kept
    assert detail_["audit"] == [] and detail_["decision"] is None
    db_session.expire_all()
    assert db_session.query(ReviewModerationCase).count() == 1 and db_session.query(ReviewReport).count() == 2


def test_report_refusals_own_review_twice_unknown_bad_reason(client):
    w = reviewed_shop(client, "c13b")
    assert detail(client.post(f"{API}/reviews/{w['review_id']}/reports", json={"reason": "spam"},
                              headers=auth(w["buyer"]))) == "own-review"
    report(client, "c13b-x", w)
    assert detail(client.post(f"{API}/reviews/{w['review_id']}/reports", json={"reason": "spam"},
                              headers=auth("c13b-x"))) == "already-reported"
    r = client.post(f"{API}/reviews/no-such-review/reports", json={"reason": "spam"}, headers=auth("c13b-x"))
    assert r.status_code == 404
    r = client.post(f"{API}/reviews/{w['review_id']}/reports", json={"reason": "i-dislike-it"},
                    headers=auth("c13b-y"))
    assert r.status_code == 422


def test_only_platform_moderation_reads_the_queue_or_decides(client):
    w = reviewed_shop(client, "c13c")
    case_id = report(client, "c13c-x", w)["case_id"]
    for who in (w["owner"], w["buyer"], "c13c-x", "c13c-stranger"):
        assert client.get(f"{API}/moderation/review-cases", headers=auth(who)).status_code == 403
        assert client.get(f"{API}/moderation/review-cases/{case_id}", headers=auth(who)).status_code == 403
        r = client.post(f"{API}/moderation/review-cases/{case_id}/decision",
                        json={"decision": "hide", "reason": "I do not like it"}, headers=auth(who))
        assert r.status_code == 403, who
    # the admin role moderates too (settings.admin_roles: staff, admin)
    assert client.get(f"{API}/moderation/review-cases", headers=staff("c13c-admin", "admin")).status_code == 200


# ----------------------------- a decision and its reason are in the audit log -----------------------------

def test_a_decision_needs_its_reason(client):
    w = reviewed_shop(client, "c13d")
    case_id = report(client, "c13d-x", w)["case_id"]
    url = f"{API}/moderation/review-cases/{case_id}/decision"
    assert client.post(url, json={"decision": "hide"}, headers=staff()).status_code == 422
    assert client.post(url, json={"decision": "hide", "reason": "   "}, headers=staff()).status_code == 422
    assert client.post(url, json={"decision": "delete", "reason": "gone"}, headers=staff()).status_code == 422
    still = ok(client.get(f"{API}/moderation/review-cases/{case_id}", headers=staff()))
    assert still["state"] == "open" and still["audit"] == []


def test_hide_decision_soft_hides_and_its_reason_is_in_the_business_audit_log(client, db_session):
    w = reviewed_shop(client, "c13e", rating=1)
    other = reviewed_shop(client, "c13e2", rating=5)                 # another shop: untouched
    case_id = report(client, "c13e-x", w, "abusive")["case_id"]
    reason = "Insults a named member of staff; personal attack, not about the purchase."

    out = ok(client.post(f"{API}/moderation/review-cases/{case_id}/decision",
                         json={"decision": "hide", "reason": reason}, headers=staff()))
    assert (out["state"], out["decision"], out["decision_reason"], out["review_visible"]) == \
        ("decided", "hide", reason, False)
    # the audit trail the moderator reads back is the business audit log's row
    (entry,) = out["audit"]
    assert (entry["event"], entry["actor"], entry["actor_kind"]) == ("review_moderation_decided", MODERATOR, "platform")
    assert entry["detail"]["reason"] == reason and entry["detail"]["decision"] == "hide"
    assert entry["detail"]["case_id"] == case_id and entry["detail"]["review_id"] == w["review_id"]
    assert entry["detail"]["reports"] == 1 and entry["detail"]["review_visible"] is False

    # … recorded in business_identity_events, of THIS business, read independently of the API
    db_session.expire_all()
    rows = db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "review_moderation_decided").all()
    assert [(r.business_id, r.shop_id, r.actor, r.actor_kind) for r in rows] == \
        [(w["business_id"], w["shop_id"], MODERATOR, "platform")]
    assert json.loads(rows[0].detail)["reason"] == reason

    # soft-hidden: out of the public list and the rating — the row is still there
    page = public(client, w)
    assert page["items"] == [] and page["summary"]["count"] == 0 and page["summary"]["average"] is None
    assert db_session.query(Review).filter(Review.id == w["review_id"]).count() == 1
    profile = ok(client.get(f"{API}/shops/{w['shop_id']}/profile", headers=auth("c13-anyone")))
    assert profile["review_count"] == 0
    assert public(client, other)["summary"]["count"] == 1
    # a hidden review is no longer reportable (it is not shown)
    assert client.post(f"{API}/reviews/{w['review_id']}/reports", json={"reason": "spam"},
                       headers=auth("c13e-late")).status_code == 404
    # decided once: a second decision is refused and nothing more is logged
    r = client.post(f"{API}/moderation/review-cases/{case_id}/decision",
                    json={"decision": "keep", "reason": "changed my mind"}, headers=staff(SECOND_MODERATOR))
    assert (r.status_code, detail(r)) == (409, "already-decided")
    db_session.expire_all()
    assert db_session.query(BusinessIdentityEvent).filter(
        BusinessIdentityEvent.event == "review_moderation_decided").count() == 1
    # the queue moved: not open any more, in the decided view
    assert case_id not in {c["id"] for c in ok(client.get(f"{API}/moderation/review-cases",
                                                          headers=staff()))["items"]}
    assert case_id in {c["id"] for c in ok(client.get(f"{API}/moderation/review-cases", params={"view": "decided"},
                                                      headers=staff()))["items"]}


def test_keep_decision_leaves_the_review_shown_and_logs_the_reason(client, db_session):
    w = reviewed_shop(client, "c13f", rating=2, body="Slow, but honest")
    case_id = report(client, w["owner"], w, "false_or_misleading")["case_id"]
    out = ok(client.post(f"{API}/moderation/review-cases/{case_id}/decision",
                         json={"decision": "keep", "reason": "An honest account of a real purchase."},
                         headers=staff()))
    assert out["review_visible"] is True and out["audit"][0]["detail"]["decision"] == "keep"
    page = public(client, w)
    assert [(i["id"], i["under_review"]) for i in page["items"]] == [(w["review_id"], False)]
    assert page["summary"]["count"] == 1


def test_each_party_sees_what_was_decided_and_why_never_by_whom(client):
    w = reviewed_shop(client, "c13g")
    case_id = report(client, "c13g-reporter", w, "abusive")["case_id"]
    reason = "Contains a phone number of a third person."
    ok(client.post(f"{API}/moderation/review-cases/{case_id}/decision", json={"decision": "hide", "reason": reason},
                   headers=staff()))
    seen = {}
    for who in (w["buyer"], w["owner"], "c13g-reporter", "c13g-stranger"):
        seen[who] = ok(client.get(f"{API}/me/review-moderation", headers=auth(who)))["items"]
    assert seen["c13g-stranger"] == []
    expect = {w["buyer"]: (["reviewer"], True), w["owner"]: (["shop"], False), "c13g-reporter": (["reporter"], False)}
    for who, (roles, can_dispute) in expect.items():
        (item,) = seen[who]
        assert (item["id"], item["my_roles"], item["can_dispute"]) == (case_id, roles, can_dispute), who
        assert (item["decision"], item["decision_reason"], item["review_visible"]) == ("hide", reason, False)
        strings = all_strings(item)
        # identities: no moderator, no reporter, no reviewer account in any party's view
        assert not strings & {MODERATOR, "c13g-reporter", w["buyer"], w["owner"]}, who
    # the moderators' queue carries no reporter or reviewer account either
    queue = ok(client.get(f"{API}/moderation/review-cases", params={"view": "decided"}, headers=staff()))
    assert not all_strings(queue) & {"c13g-reporter", w["buyer"]}


def test_a_decision_is_never_rewritten_in_the_database(client, db_session, request):
    """Below the API: the decided case is guarded (PostgreSQL: review_moderation_case_guard, run here as the OWNER —
    which no row policy exempts from the guard; SQLite: the trigger). Reports are append-only."""
    w = reviewed_shop(client, "c13h")
    case_id = report(client, "c13h-x", w)["case_id"]
    ok(client.post(f"{API}/moderation/review-cases/{case_id}/decision", json={"decision": "hide", "reason": "abuse"},
                   headers=staff()))
    statements = [f"UPDATE review_moderation_cases SET decision_reason = 'rewritten' WHERE id = '{case_id}'",
                  f"UPDATE review_moderation_cases SET decision = 'keep' WHERE id = '{case_id}'",
                  f"DELETE FROM review_moderation_cases WHERE id = '{case_id}'",
                  f"UPDATE review_reports SET reason = 'spam' WHERE case_id = '{case_id}'",
                  f"DELETE FROM review_reports WHERE case_id = '{case_id}'"]
    if db_session.get_bind().dialect.name == "postgresql":
        from .conftest import owner_engine_for
        engine = owner_engine_for(request, db_session)
        statements.append(f"UPDATE review_moderation_cases SET hidden = false WHERE id = '{case_id}'")  # no dispute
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
    case = db_session.query(ReviewModerationCase).filter(ReviewModerationCase.id == case_id).one()
    assert (case.decision, case.decision_reason, case.hidden) == ("hide", "abuse", True)
