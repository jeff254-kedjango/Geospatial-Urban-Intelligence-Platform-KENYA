"""Contact visibility (Owner direction of 2026-12-22) — Commerce's half, through the API, on both engines.

    "when a user does transactions with the shop they can see the name of the buyer and partial phone numbers of the
     buyer … but when users subscribe to a shop … then their phone numbers can be seen by the shop … and they should
     be notified of this. They should however be told that they can always block, or unsubscribe … to withdraw this."

Weespas — where the numbers live — is the stand-in of tests/contact_visibility_support.py (the door's contract and
the REAL masking function); everything of Commerce is the real application. The adversarial cases are tests:

    CV-01  a shop's order views (list, detail, after a fulfilment move / note / cancel) show the buyer's name and
           the PARTIAL number; the full number is in no answer; the customer's own view carries no contact block
    CV-02  the legacy single-listing order: the seller sees name + partial number; the buyer and a stranger do not
    CV-03  a follow needs the CONFIRMED notice: no body, a wrong version → 409 and nothing is created; a client
           cannot set the notice / confirmation fields or follow for somebody else (422)
    CV-04  subscribing with the notice: recorded with the subscription, Weespas confirms + notifies, the shop's
           subscribers list shows name + full number
    CV-05  who may read it: the Owner and a Manager; Staff → 403 (recorded); a member of ANOTHER shop, another
           business's owner, the customer → 404
    CV-06  every disclosure is attributed (who, which shop, which subscribers, when) and no audit row holds a number
    CV-07  unsubscribing withdraws at once — even when Weespas never hears of it
    CV-08  a subscription that predates the rule exposes nothing until its follower accepts the one-time prompt; the
           follower is notified of the change once
    CV-09  a blocked shop: nothing is served, the subscription goes, it cannot be followed again until unblocked —
           and unblocking does not bring the old consent back
    CV-10  Weespas unreachable: the follow is kept but exposes nothing (pending) until Weespas confirms
    CV-11  another shop sees nothing; a shop learns no full number from an order alone; Commerce asks Weespas for
           exactly the buyers / subscribers of the asking shop — never for anybody else
    CV-12  RESPONSE SCAN: no seller-facing GET of the application carries more of the number than the mask shows
    CV-13  no number in logs
    CV-14  the SQLite upgrade of a database that predates the rule keeps every follow and exposes none
"""
from __future__ import annotations

import json
import logging
import re
import uuid

import pytest
from sqlalchemy import create_engine, text

from PE.commerce.models.governance import PermissionDecision
from PE.commerce.models.seller import ShopSubscription
from PE.commerce.services import contact_visibility as cv

from .contact_visibility_support import ACTIVE, WITHDRAWN, install, mask_for_shop
from .governance_support import API, auth, business, code, idem, shop
from .operations_support import basket_put, build_world, checkout, create_item, move, ok, ops_client

PHONE = "+254798641357"                 # synthetic; chosen so that no 6-digit run of it occurs by accident
NAME = "Francis Nganga Ojwando"
MASKED = "+2547X86X13XX"
NATIONAL = "798641357"
RUNS = [NATIONAL[i:i + 6] for i in range(len(NATIONAL) - 5)]
FOLLOW = {"follow": True, "phone_notice_version": cv.NOTICE_VERSION}


def _leaks(body: str) -> list[str]:
    """Every 6-digit run of the number's national part found in ``body`` — the mask shows at most 2 adjacent digits
    of it after the prefix, so ANY such run is more than the rule allows."""
    return [run for run in RUNS if run in body]


@pytest.fixture
def world(db_session, monkeypatch):
    assert mask_for_shop(PHONE) == MASKED
    client = ops_client(db_session)
    w = build_world(client, "cv" + uuid.uuid4().hex[:6])
    w["client"], w["db"] = client, db_session
    w["weespas"] = install(monkeypatch)
    w["weespas"].person(w["customer"], NAME, PHONE)
    w["weespas"].person(w["customer2"], "Grace Kariuki", "+254711222333")
    w["item"] = create_item(client, w["manager"], w["a"], "Unga 2kg", price_cents=20000, stock_qty=50)["id"]
    return w


def _order(w, who=None) -> str:
    who = who or w["customer"]
    basket_put(w["client"], who, w["a"], w["item"], 1)
    return checkout(w["client"], who, w["a"]).json()["id"]


def _follow(w, who=None, shop_id=None, **body):
    return w["client"].post(f"{API}/shops/{shop_id or w['a']}/follow", headers=auth(who or w["customer"]),
                            json={**FOLLOW, **body})


def _subscribers(w, who=None, shop_id=None):
    return w["client"].get(f"{API}/shops/{shop_id or w['a']}/subscribers", headers=auth(who or w["owner"]))


def _row(w, who=None, shop_id=None):
    w["db"].expire_all()
    return w["db"].query(ShopSubscription).filter(ShopSubscription.user_uuid == (who or w["customer"]),
                                                  ShopSubscription.shop_id == (shop_id or w["a"])).one_or_none()


# ----------------------------- CV-01 / CV-02: a transaction → name + partial number -----------------------------

def test_cv01_a_shops_order_views_show_the_buyers_name_and_the_partial_number_only(world):
    w, c = world, world["client"]
    oid = _order(w)
    listed = c.get(f"{API}/shops/{w['a']}/shop-orders", headers=auth(w["manager"]))
    detail = c.get(f"{API}/shops/{w['a']}/shop-orders/{oid}", headers=auth(w["manager_a"]))
    moved = c.post(f"{API}/shops/{w['a']}/shop-orders/{oid}/fulfilment", json={"to": "accepted"},
                   headers=auth(w["manager"]))
    noted = c.post(f"{API}/shops/{w['a']}/shop-orders/{oid}/notes", json={"note": "ready soon"},
                   headers=auth(w["manager"]))
    cancelled = c.post(f"{API}/shops/{w['a']}/shop-orders/{oid}/cancel", json={"reason": "out of stock today"},
                       headers=auth(w["manager"]))
    for r in (listed, detail, moved, noted, cancelled):
        assert r.status_code == 200, r.text
        assert PHONE not in r.text and not _leaks(r.text), r.request.url
    assert [o["buyer_contact"] for o in listed.json()["items"]] == [{"name": NAME, "phone_masked": MASKED}]
    for r in (detail, moved, noted, cancelled):
        assert r.json()["buyer_contact"] == {"name": NAME, "phone_masked": MASKED}
    # the customer's own view of the same order: no contact block (it is what a SHOP sees of a buyer)
    mine = ok(c.get(f"{API}/me/shop-orders/{oid}", headers=auth(w["customer"])))
    assert mine.get("buyer_contact") is None
    # Weespas was asked for the PARTIAL form only, and only for this order's buyer
    for call in w["weespas"].asked("/contacts"):
        assert call["full"] == [] and call["masked"] == [w["customer"]] and call["shop_id"] == w["a"]


def test_cv01_weespas_unreachable_the_order_still_reads_with_the_recorded_name_and_no_number(world):
    w = world
    oid = _order(w)
    w["weespas"].down = True
    r = ok(w["client"].get(f"{API}/shops/{w['a']}/shop-orders/{oid}", headers=auth(w["owner"])))
    assert r["buyer_contact"] == {"name": r["buyer_name"], "phone_masked": None}


def test_cv02_the_legacy_order_shows_its_seller_the_partial_number_and_nobody_else(world):
    w, c = world, world["client"]
    seller, buyer = "cv-legacy-seller-" + uuid.uuid4().hex[:6], w["customer"]
    s = ok(c.post(f"{API}/shops", json={"name": "Legacy", "lat": -1.292, "lng": 36.8219, "display_name": "L"},
                  headers=auth(seller)), 201)
    listing = ok(c.post(f"{API}/shops/{s['id']}/listings", headers=auth(seller),
                        json={"title": "Thing", "price_cents": 10000, "stock_qty": 5, "pricing_mode": "fixed"}), 201)
    order = ok(c.post(f"{API}/orders", json={"listing_id": listing["id"]},
                      headers={**auth(buyer), **idem("cv-" + uuid.uuid4().hex)}), 201)
    assert order.get("buyer_contact") is None                               # the buyer placed it: no contact block
    as_seller = c.get(f"{API}/orders/{order['id']}", headers=auth(seller))
    assert as_seller.status_code == 200 and as_seller.json()["order"]["buyer_contact"] == {
        "name": NAME, "phone_masked": MASKED}
    listed = c.get(f"{API}/me/orders?role=seller", headers=auth(seller))
    assert [o["buyer_contact"] for o in listed.json()["items"]] == [{"name": NAME, "phone_masked": MASKED}]
    for r in (as_seller, listed):
        assert PHONE not in r.text and not _leaks(r.text)
    as_buyer = ok(c.get(f"{API}/orders/{order['id']}", headers=auth(buyer)))
    assert as_buyer["order"].get("buyer_contact") is None
    assert ok(c.get(f"{API}/me/orders?role=buyer", headers=auth(buyer)))["items"][0].get("buyer_contact") is None
    assert c.get(f"{API}/orders/{order['id']}", headers=auth(w["outsider"])).status_code == 404


# ----------------------------- CV-03: the notice is a condition of the subscription -----------------------------

def test_cv03_a_follow_without_the_confirmed_notice_creates_nothing(world):
    w, c = world, world["client"]
    url, me = f"{API}/shops/{w['a']}/follow", auth(w["customer"])
    bare = c.post(url, headers=me)
    assert bare.status_code == 409 and code(bare) == "phone-notice-required"
    assert bare.json()["detail"]["notice"]["version"] == cv.NOTICE_VERSION        # the notice comes with the refusal
    for body in ({"follow": True}, {"follow": True, "phone_notice_version": "2020-01-01"}):
        r = c.post(url, headers=me, json=body)
        assert r.status_code == 409 and code(r) == "phone-notice-required", r.text
    # mass assignment: the client names neither the acceptance time, nor the confirmation, nor another person
    for extra in ({"phone_notified_at": "2026-12-22T00:00:00Z"}, {"phone_notice_accepted_at": "2020-01-01T00:00:00Z"},
                  {"user_uuid": w["customer2"]}, {"phone_visibility": "visible"}, {"subscription_id": "x"}):
        assert c.post(url, headers=me, json={**FOLLOW, **extra}).status_code == 422
    assert _row(w) is None and _row(w, w["customer2"]) is None
    assert w["weespas"].asked("/phone-visibility/events") == []
    assert ok(c.get(f"{API}/shops/{w['a']}/profile", headers=me))["following"] is False


def test_cv03_the_notice_says_what_is_shared_and_how_to_withdraw(world):
    n = ok(world["client"].get(f"{API}/phone-visibility/notice", headers=auth(world["customer"])))
    text_ = " ".join(n["body"]).lower()
    assert n["version"] == cv.NOTICE_VERSION and "phone number" in n["title"].lower()
    assert "full phone number" in text_ and "unsubscribe" in text_ and "block" in text_ and "at any time" in text_
    assert world["client"].get(f"{API}/phone-visibility/notice").status_code in (401, 403)


# ----------------------------- CV-04 … CV-06: the subscription → the full number -----------------------------

def test_cv04_subscribing_with_the_notice_is_recorded_confirmed_notified_and_shown_to_the_shop(world):
    w = world
    r = ok(_follow(w))
    assert r == {"shop_id": w["a"], "following": True, "follower_count": 1, "phone_visibility": cv.VISIBLE}
    row = _row(w)
    assert row.phone_notice_version == cv.NOTICE_VERSION and row.phone_notice_source == "subscribe"
    assert row.phone_notice_accepted_at is not None and row.phone_notified_at is not None
    # Weespas holds the grant of THIS subscription and filed ONE notification naming the shop
    assert w["weespas"].grant(w["customer"], w["a"]) == {"state": ACTIVE, "ref": str(row.id),
                                                         "version": cv.NOTICE_VERSION}
    assert [n["kind"] for n in w["weespas"].notified(w["customer"])] == ["granted"]
    # a second follow is the same subscription: no second notice, no second notification
    assert ok(_follow(w))["phone_visibility"] == cv.VISIBLE
    assert _row(w).phone_notice_accepted_at == row.phone_notice_accepted_at
    assert len(w["weespas"].notified(w["customer"])) == 1
    page = ok(_subscribers(w))
    assert page["subscriber_count"] == 1 and page["sharing_count"] == 1 and page["source_available"] is True
    assert [(i["name"], i["phone"]) for i in page["items"]] == [(NAME, PHONE)]
    assert "served" not in page and w["customer"] not in json.dumps(page)        # no user id leaves with the list
    assert ok(w["client"].get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))[
        "phone_visibility"] == cv.VISIBLE


def test_cv05_only_the_owner_and_a_manager_of_this_shop_read_the_subscribers(world):
    w = world
    ok(_follow(w))
    for who in (w["owner"], w["manager"], w["manager_a"]):
        assert [i["phone"] for i in ok(_subscribers(w, who))["items"]] == [PHONE]
    staff = _subscribers(w, w["staff_a"])                                   # Staff: default deny (OD-29)
    assert staff.status_code == 403 and code(staff) == "permission-denied" and PHONE not in staff.text
    refusal = w["db"].query(PermissionDecision).filter(
        PermissionDecision.actor_user_uuid == w["staff_a"], PermissionDecision.permission == "customers.phone.read",
    ).one()
    assert refusal.effect == "refused" and refusal.outcome == "denied"
    other_business = business(w["client"], w["outsider"], "Elsewhere")["business_id"]
    other_shop = shop(w["client"], w["outsider"], "Elsewhere shop", other_business)["id"]
    for who in (w["manager_b"],           # a member of ANOTHER shop of the same business
                w["outsider"],            # another business's owner
                w["customer"],            # the subscriber
                w["customer2"]):
        r = _subscribers(w, who)
        assert r.status_code == 404 and PHONE not in r.text, (who, r.text)
    assert w["client"].get(f"{API}/shops/{w['a']}/subscribers").status_code in (401, 403)
    # … and the other shop's own list is empty: the subscription is not theirs
    assert ok(_subscribers(w, w["outsider"], other_shop))["items"] == []


def test_cv06_every_disclosure_is_attributed_and_no_audit_row_holds_a_number(world):
    w = world
    ok(_follow(w))
    ok(_follow(w, w["customer2"]))
    ok(_subscribers(w, w["manager"]))
    ok(_subscribers(w, w["owner"]))
    w["db"].expire_all()
    rows = w["db"].query(PermissionDecision).filter(
        PermissionDecision.permission == "customers.phone.read", PermissionDecision.shop_id == w["a"],
    ).order_by(PermissionDecision.created_at).all()
    assert [(r.actor_user_uuid, r.actor_role, r.effect) for r in rows] == [
        (w["manager"], "manager", "performed"), (w["owner"], "owner", "performed")]
    for r in rows:
        detail = json.loads(r.detail)
        assert sorted(detail["subscribers_served"]) == sorted([w["customer"], w["customer2"]])
        assert detail["count"] == 2 and detail["shop_id"] == w["a"] and r.created_at is not None
        assert r.operation_ref == f"GET {API}/shops/{w['a']}/subscribers"
    everything = " ".join(str(v) for r in w["db"].query(PermissionDecision).all() for v in vars(r).values())
    assert PHONE not in everything and "711222333" not in everything and not _leaks(everything)


# ----------------------------- CV-07 … CV-10: withdrawal, old subscriptions, blocks, outages -----------------------------

def test_cv07_unsubscribing_withdraws_at_once_even_when_weespas_never_hears_of_it(world):
    w = world
    ok(_follow(w))
    assert [i["phone"] for i in ok(_subscribers(w))["items"]] == [PHONE]
    asked_before = len(w["weespas"].asked("/contacts"))
    w["weespas"].down_paths = {"/phone-visibility/events"}                  # the withdrawal never reaches Weespas
    gone = ok(w["client"].delete(f"{API}/shops/{w['a']}/follow", headers=auth(w["customer"])))
    assert gone == {"shop_id": w["a"], "following": False, "follower_count": 0, "phone_visibility": None}
    w["weespas"].down_paths = set()
    assert w["weespas"].state(w["customer"], w["a"]) == ACTIVE              # the stale grant is still there …
    page = ok(_subscribers(w))                                              # … and serves nothing: Commerce does
    assert page["items"] == [] and page["subscriber_count"] == 0 and PHONE not in json.dumps(page)   # not ask
    assert len(w["weespas"].asked("/contacts")) == asked_before
    # following again is a NEW subscription with a new notice; the old grant does not serve it by itself
    w["weespas"].down = True
    assert ok(_follow(w))["phone_visibility"] == cv.PENDING
    w["weespas"].down = False
    assert ok(_subscribers(w))["items"] == []
    # unsubscribing twice is not an error
    for _ in range(2):
        assert ok(w["client"].post(f"{API}/shops/{w['a']}/follow", headers=auth(w["customer"]),
                                   json={"follow": False}))["following"] is False


def test_cv08_a_subscription_that_predates_the_rule_exposes_nothing_until_its_follower_accepts(world):
    w, c = world, world["client"]
    w["db"].add(ShopSubscription(user_uuid=w["customer"], shop_id=w["a"]))           # as it was before the rule
    w["db"].commit()
    page = ok(_subscribers(w))
    assert page["items"] == [] and page["subscriber_count"] == 1 and page["sharing_count"] == 0
    assert w["weespas"].asked("/contacts") == []                                     # the number was not even asked
    assert ok(c.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))["phone_visibility"] == cv.NEEDS_NOTICE
    mine = ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert mine["verified"] is True and mine["visible"] == [] and mine["pending"] == []
    assert [s["shop_id"] for s in mine["undecided"]] == [w["a"]]
    assert "before this change" in " ".join(mine["notice"]["existing"]["body"])
    # the follower is told of the change ONCE, however often the list is read
    ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert [n["kind"] for n in w["weespas"].notified(w["customer"])] == ["rule_change"]
    assert _row(w).phone_change_notified_at is not None and _row(w).phone_notice_accepted_at is None
    assert ok(_subscribers(w))["items"] == []
    # "keep following — they can see my number"
    kept = ok(_follow(w, source="existing"))
    assert kept["phone_visibility"] == cv.VISIBLE and kept["follower_count"] == 1
    assert _row(w).phone_notice_source == "existing"
    assert [i["phone"] for i in ok(_subscribers(w))["items"]] == [PHONE]
    mine = ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert [s["shop_id"] for s in mine["visible"]] == [w["a"]] and mine["undecided"] == []
    assert [n["kind"] for n in w["weespas"].notified(w["customer"])] == ["rule_change", "granted"]


def test_cv09_a_blocked_shop_is_served_nothing_loses_the_subscription_and_cannot_be_followed_again(world):
    w, c = world, world["client"]
    ok(_follow(w))
    first = str(_row(w).id)
    w["weespas"].block(w["customer"], w["a"])                               # the person blocks the shop (in Weespas)
    page = ok(_subscribers(w))                                              # the shop's very next read
    assert page["items"] == [] and PHONE not in json.dumps(page)
    # the person's own list reconciles: a block unsubscribes
    mine = ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert mine["visible"] == [] and mine["pending"] == [] and mine["undecided"] == [] and _row(w) is None
    # no silent re-subscription while the block stands
    again = _follow(w)
    assert again.status_code == 409 and code(again) == "shop-blocked" and _row(w) is None
    assert ok(c.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["customer"])))["following"] is False
    assert ok(_subscribers(w))["items"] == []
    # unblocking does not bring the old consent back: a new subscription, a new notice, a new notification
    w["weespas"].unblock(w["customer"], w["a"])
    assert w["weespas"].state(w["customer"], w["a"]) == WITHDRAWN and ok(_subscribers(w))["items"] == []
    assert ok(_follow(w))["phone_visibility"] == cv.VISIBLE and str(_row(w).id) != first
    assert [n["kind"] for n in w["weespas"].notified(w["customer"])] == ["granted", "granted"]


def test_cv09_a_block_then_an_unblock_without_a_new_notice_leaves_the_old_subscription_blind(world):
    """The person blocks and unblocks in Weespas while Commerce still holds the confirmed subscription (the person's
    list was not read in between): the shop is served nothing, and the person's next read shows the subscription as
    waiting — never as visible."""
    w = world
    ok(_follow(w))
    w["weespas"].block(w["customer"], w["a"])
    w["weespas"].unblock(w["customer"], w["a"])
    assert _row(w).phone_notified_at is not None                           # Commerce has not heard of it yet
    assert ok(_subscribers(w))["items"] == []                               # the source refuses
    w["weespas"].down_paths = {"/phone-visibility/events"}
    mine = ok(w["client"].get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert mine["visible"] == [] and [s["shop_id"] for s in mine["pending"]] == [w["a"]]
    assert _row(w).phone_notified_at is None


def test_cv10_weespas_unreachable_the_follow_is_kept_but_exposes_nothing_until_confirmed(world):
    w, c = world, world["client"]
    w["weespas"].down = True
    r = ok(_follow(w))
    assert r["following"] is True and r["phone_visibility"] == cv.PENDING
    assert _row(w).phone_notice_accepted_at is not None and _row(w).phone_notified_at is None
    mine = ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    assert mine["verified"] is False and [s["shop_id"] for s in mine["pending"]] == [w["a"]]
    w["weespas"].down = False
    page = ok(_subscribers(w))
    assert page["items"] == [] and page["sharing_count"] == 0               # not confirmed: not even asked
    assert w["weespas"].asked("/contacts") == [] and w["weespas"].notified(w["customer"]) == []
    mine = ok(c.get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))      # the person's next read retries
    assert mine["verified"] is True and [s["shop_id"] for s in mine["visible"]] == [w["a"]]
    assert [n["kind"] for n in w["weespas"].notified(w["customer"])] == ["granted"]
    assert [i["phone"] for i in ok(_subscribers(w))["items"]] == [PHONE]
    # the source goes away again: the list says so and shows no number
    w["weespas"].down = True
    page = ok(_subscribers(w))
    assert page["items"] == [] and page["source_available"] is False and PHONE not in json.dumps(page)


# ----------------------------- CV-11: enumeration -----------------------------

def test_cv11_another_shop_sees_nothing_and_an_order_alone_reveals_no_full_number(world):
    w, c = world, world["client"]
    _order(w)                                                               # customer bought from A …
    ok(_follow(w, w["customer2"]))                                          # … customer2 subscribed to A
    assert [i["phone"] for i in ok(_subscribers(w))["items"]] == ["+254711222333"]   # the buyer is not a subscriber
    # shop B (same business, its own manager) has neither
    assert ok(_subscribers(w, w["manager_b"], w["b"]))["items"] == []
    listed = ok(c.get(f"{API}/shops/{w['b']}/shop-orders", headers=auth(w["manager_b"])))
    assert listed["items"] == []
    # what Commerce asked of Weespas: the partial form for A's buyer, the full form for A's subscriber — each with
    # the asking shop, the subscriber with its own subscription id; never a person of no relation to the shop
    ok(c.get(f"{API}/shops/{w['a']}/shop-orders", headers=auth(w["owner"])))
    sub_id = str(_row(w, w["customer2"]).id)
    for call in w["weespas"].asked("/contacts"):
        assert call["shop_id"] == w["a"]
        assert set(call["masked"]) <= {w["customer"]}
        assert call["full"] in ([], [{"uuid": w["customer2"], "subscription_ref": sub_id}])
    # a shop cannot make somebody a subscriber: the follow acts for the token's person only, and a member's token
    # following its own shop exposes that member — nobody else
    ok(_follow(w, w["owner"]))
    assert _row(w, w["customer"]) is None
    # paging / filtering parameters open nothing
    assert _subscribers(w).status_code == 200
    bad = c.get(f"{API}/shops/{w['a']}/subscribers?cursor=not-a-cursor", headers=auth(w["owner"]))
    assert bad.status_code == 422 and code(bad) == "cursor-invalid"
    assert c.get(f"{API}/shops/{w['a']}/subscribers?limit=500", headers=auth(w["owner"])).status_code == 422


def test_cv11_the_subscribers_list_pages_without_repeating_or_skipping(world):
    w = world
    people = []
    for i in range(7):
        who = f"{w['customer']}-p{i}"
        w["weespas"].person(who, f"Person {i}", f"+2547000001{i:02d}")
        ok(_follow(w, who))
        people.append(who)
    seen, cursor = [], None
    for _ in range(5):
        page = ok(w["client"].get(f"{API}/shops/{w['a']}/subscribers", headers=auth(w["owner"]),
                                  params={"limit": 3, **({"cursor": cursor} if cursor else {})}))
        assert len(page["items"]) <= 3
        seen += [i["name"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted(f"Person {i}" for i in range(7)) and len(seen) == 7


# ----------------------------- CV-12: the response scan -----------------------------

def test_cv12_no_seller_facing_get_carries_more_of_a_number_than_the_mask_shows(world):
    """Every GET route of the application whose path the suite can fill, asked as the Owner and as a Manager of a
    shop whose customer BOUGHT (never subscribed): no answer contains the number, or any 6-digit run of it. Then the
    customer subscribes: the ONLY answer that carries the number is the subscribers list."""
    from PE.commerce.main import app
    w, c = world, world["client"]
    oid = _order(w)
    move(c, w["manager"], w["a"], oid, "accepted")
    c.post(f"{API}/shops/{w['a']}/heartbeat", json={"session_id": "cv-scan"}, headers=auth(w["customer"]))
    seller_id = ok(c.get(f"{API}/shops/{w['a']}/profile", headers=auth(w["owner"])))["seller_id"]
    known = {"shop_id": w["a"], "business_id": w["business_id"], "shop_order_id": oid, "listing_id": w["item"],
             "item_id": w["item"], "order_id": oid, "seller_id": seller_id}
    paths = sorted(path for path, methods in app.openapi()["paths"].items() if "get" in methods)
    urls = []
    for path in paths:
        names = re.findall(r"{(\w+)(?::\w+)?}", path)
        if all(n in known for n in names):
            urls.append(re.sub(r"{(\w+)(?::\w+)?}", lambda m: known[m.group(1)], path))
    urls.append(f"{API}/me/orders?role=seller")

    def scan(expect_number_at: tuple = ()) -> int:
        answered = 0
        for url in urls:
            for who in (w["owner"], w["manager"]):
                r = c.get(url, headers=auth(who))
                if r.status_code != 200:
                    continue
                answered += 1
                if url.endswith(expect_number_at) and expect_number_at:
                    continue
                assert PHONE not in r.text and not _leaks(r.text), (url, who, _leaks(r.text))
        return answered

    answered = scan()
    assert answered >= 25, f"only {answered} seller-facing answers were scanned: the scan lost its routes"
    # the partial form is where it belongs, and is the rule's
    listed = ok(c.get(f"{API}/shops/{w['a']}/shop-orders", headers=auth(w["owner"])))
    assert listed["items"][0]["buyer_contact"]["phone_masked"] == MASKED
    ok(_follow(w))
    scan(expect_number_at=("/subscribers",))
    assert [i["phone"] for i in ok(_subscribers(w))["items"]] == [PHONE]


# ----------------------------- CV-13: logs -----------------------------

def test_cv13_no_number_reaches_a_log(world, caplog):
    w = world
    caplog.set_level(logging.DEBUG)
    _order(w)
    ok(_follow(w))
    ok(_subscribers(w))
    ok(w["client"].get(f"{API}/shops/{w['a']}/shop-orders", headers=auth(w["owner"])))
    ok(w["client"].get(f"{API}/me/phone-visibility", headers=auth(w["customer"])))
    _subscribers(w, w["staff_a"])
    ok(w["client"].delete(f"{API}/shops/{w['a']}/follow", headers=auth(w["customer"])))
    logged = caplog.text + " ".join(str(r.args) for r in caplog.records)
    assert PHONE not in logged and MASKED not in logged and not _leaks(logged)


# ----------------------------- CV-14: the SQLite upgrade -----------------------------

def test_cv14_the_sqlite_upgrade_keeps_every_follow_and_exposes_none(tmp_path):
    from PE.commerce.core import database

    engine = create_engine(f"sqlite:///{tmp_path}/before.sqlite3")
    with engine.begin() as conn:                                            # the table as it was before the rule
        conn.exec_driver_sql("CREATE TABLE shop_subscriptions (id VARCHAR PRIMARY KEY, user_uuid VARCHAR NOT NULL, "
                             "shop_id VARCHAR NOT NULL, created_at DATETIME)")
        conn.exec_driver_sql("INSERT INTO shop_subscriptions VALUES ('s1', 'u1', 'shop1', '2026-12-01 10:00:00'), "
                             "('s2', 'u2', 'shop1', '2026-12-02 10:00:00')")
    for _ in range(2):                                                      # idempotent
        database._upgrade_sqlite_contact_visibility(engine)
    with engine.connect() as conn:
        columns = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(shop_subscriptions)")]
        # (follow-up 2026-12-23: a sixth column, phone_confirmation_cleared_at — the list is the source of truth)
        n = len(database.CONTACT_VISIBILITY_COLUMNS)
        assert [c for c, *_ in database.CONTACT_VISIBILITY_COLUMNS] == columns[-n:]
        rows = conn.execute(text("SELECT id, user_uuid, shop_id, phone_notice_version, phone_notice_accepted_at, "
                                 "phone_notice_source, phone_notified_at, phone_change_notified_at "
                                 "FROM shop_subscriptions ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [("s1", "u1", "shop1", None, None, None, None, None),
                                        ("s2", "u2", "shop1", None, None, None, None, None)]
    engine.dispose()
