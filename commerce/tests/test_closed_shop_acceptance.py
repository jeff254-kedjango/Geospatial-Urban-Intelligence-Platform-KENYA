"""Closed-shop order acceptance (Owner instruction of 2026-12-20; docs/commerce/shop-operations.md §9.7).

"Shops that are closed should not receive an order unless the owner accepts the order within five minutes. If a shop
is closed they have up to 5 minutes to accept an order before the order is automatically cancelled. When an order is
cancelled you must notify the buyer who made the order."

Driven through the API as a client drives it (real RS256 tokens), on SQLite and — with COMMERCE_TEST_DB=postgres — on
PostgreSQL as the restricted runtime role under the production row-level security, where the lazy system
cancellation of a request runs on the background-job role (commerce_sweeper) and its own policies. The clock is the
service's (order_acceptance.set_clock): nothing sleeps five minutes. SYNTHETIC rows in DISPOSABLE databases only.
"""
from __future__ import annotations

import json
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from PE.commerce.core.config import OWNER_ACCEPTANCE_WINDOW_SECONDS, Settings, settings
from PE.commerce.core.database import utcnow
from PE.commerce.main import app
from PE.commerce.models.operations import InventoryLedger, ShopOrder, ShopOrderEvent, ShopOrderNotice
from PE.commerce.services import order_acceptance as oa

from .governance_support import API, auth, idem
from .operations_support import basket_put, build_world, checkout, create_item, detail_code, ok, ops_client, stock_of


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def clock():
    """Move the service clock: ``clock(seconds)`` puts it ``seconds`` after real time (0: real time)."""
    offset = {"s": 0.0}
    previous = oa.set_clock(lambda: utcnow() + timedelta(seconds=offset["s"]))

    def move(seconds: float) -> None:
        offset["s"] = seconds
    yield move
    oa.set_clock(previous)


def _close(client, who, shop_id):
    """Make the shop CLOSED now and for the next day: a closed exception on yesterday, today and tomorrow (the
    shop's local dates) and no weekly schedule — a configured shop that is closed (not ``unknown``)."""
    tz = ZoneInfo(ok(client.get(f"{API}/shops/{shop_id}/hours", headers=auth(who)))["timezone"])
    today = utcnow().astimezone(tz).date()
    for d in (today - timedelta(days=1), today, today + timedelta(days=1)):
        ok(client.put(f"{API}/shops/{shop_id}/hours/exceptions/{d.isoformat()}", json={"closed": True},
                      headers=auth(who)))
    status = ok(client.get(f"{API}/shops/{shop_id}/hours", headers=auth(who)))["status"]
    assert status["state"] == "closed", status


def _open_all_day(client, who, shop_id):
    weekly = [{"weekday": d, "opens": "00:00", "closes": "00:00"} for d in range(7)]       # 24 h every day
    ok(client.put(f"{API}/shops/{shop_id}/hours", json={"weekly": weekly}, headers=auth(who)))
    assert ok(client.get(f"{API}/shops/{shop_id}/hours", headers=auth(who)))["status"]["state"] == "open"


@pytest.fixture
def world(client):
    w = build_world(client, "cs")
    w["rice"] = create_item(client, w["manager"], w["a"], "Rice 2kg", price_cents=30000, stock_qty=10)["id"]
    w["oil"] = create_item(client, w["manager"], w["a"], "Cooking oil", price_cents=45000, stock_qty=5)["id"]
    w["beans"] = create_item(client, w["manager"], w["b"], "Beans", price_cents=20000, stock_qty=5)["id"]
    _close(client, w["owner"], w["a"])
    return w


def _order(client, w, who=None, shop=None, **kw):
    who, shop = who or w["customer"], shop or w["a"]
    if shop == w["a"]:
        basket_put(client, who, shop, w["rice"], 2)
        basket_put(client, who, shop, w["oil"], 1)
    else:
        basket_put(client, who, shop, w["beans"], 1)
    return checkout(client, who, shop, **kw).json()


def _row(db_session, order_id) -> ShopOrder:
    db_session.rollback()
    row = db_session.query(ShopOrder).filter(ShopOrder.id == order_id).one()
    db_session.rollback()
    return row


def _notices(db_session, order_id) -> list[tuple[str, str]]:
    db_session.rollback()
    rows = [(n.kind, n.recipient_user_uuid) for n in db_session.query(ShopOrderNotice).filter(
        ShopOrderNotice.shop_order_id == order_id).order_by(ShopOrderNotice.kind).all()]
    db_session.rollback()
    return rows


def _accept(client, who, shop_id, order_id):
    return client.post(f"{API}/shops/{shop_id}/shop-orders/{order_id}/fulfilment", json={"to": "accepted"},
                       headers=auth(who))


# ----------------------------- the rule's source and setting -----------------------------

def test_the_window_is_the_owners_five_minutes_and_production_refuses_another():
    assert OWNER_ACCEPTANCE_WINDOW_SECONDS == 300
    assert Settings.model_fields["closed_shop_acceptance_seconds"].default == 300
    assert oa.EXPIRY_REASON == "The shop was closed and did not accept within 5 minutes"
    with pytest.raises(ValueError, match="Owner's five minutes"):
        Settings(commerce_env="production", closed_shop_acceptance_seconds=60, database_schema_startup="verify")
    with pytest.raises(ValueError):
        Settings(closed_shop_acceptance_seconds=0)
    Settings(closed_shop_acceptance_seconds=40)                       # a test / development stack may shorten it


# ----------------------------- open and unknown shops: unchanged -----------------------------

def test_an_open_shop_and_a_shop_without_hours_are_unchanged(client, world, db_session):
    w = world
    unknown = _order(client, w, shop=w["b"])                            # branch B never configured hours
    assert ok(client.get(f"{API}/shops/{w['b']}/hours", headers=auth(w["customer"])))["status"]["state"] == "unknown"
    assert unknown["fulfilment_status"] == "placed" and unknown["acceptance"] is None
    assert _row(db_session, unknown["id"]).acceptance_deadline is None
    _open_all_day(client, w["owner"], w["b"])
    opened = _order(client, w, who=w["customer2"], shop=w["b"])
    assert opened["acceptance"] is None and _notices(db_session, opened["id"]) == []
    # the open order is accepted at any time, as before
    assert ok(_accept(client, w["manager"], w["b"], opened["id"]))["fulfilment_status"] == "accepted"


# ----------------------------- a closed shop: the order awaits the shop's acceptance -----------------------------

def test_a_closed_shop_order_awaits_acceptance_with_a_stored_server_deadline(client, world, db_session):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    acc = order["acceptance"]
    assert order["fulfilment_status"] == "placed" and acc["state"] == "awaiting"
    assert acc["window_seconds"] == settings.closed_shop_acceptance_seconds == 300
    assert 290 <= acc["seconds_left"] <= 300 and acc["reason_if_expired"] == oa.EXPIRY_REASON
    assert acc["source"] == "Owner instruction of 2026-12-20"
    row = _row(db_session, order["id"])
    assert oa._aware(row.acceptance_deadline) - oa._aware(row.created_at) == timedelta(seconds=300)
    # the stock is held (decremented) exactly as for every order
    after = stock_of(client, w["manager"], w["a"])
    assert after[(w["rice"], None)] == before[(w["rice"], None)] - 2
    # the customer may still withdraw it; the shop sees it awaiting, with Accept / Cancel offered by its permissions
    assert order["allowed_transitions"] == ["cancelled"]
    member = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{order['id']}", headers=auth(w["manager"])))
    assert member["acceptance"]["state"] == "awaiting" and member["allowed_transitions"] == ["accepted", "cancelled"]
    # the shop's seller account is told, in the checkout's own transaction
    assert _notices(db_session, order["id"]) == [("awaiting", w["owner"])]
    # the shop's list of orders awaiting acceptance carries exactly it
    page = ok(client.get(f"{API}/shops/{w['a']}/shop-orders", params={"awaiting": "true"}, headers=auth(w["manager"])))
    assert [o["id"] for o in page["items"]] == [order["id"]]


def test_an_idempotent_checkout_of_a_closed_shop_creates_one_order_and_one_notice(client, world, db_session):
    w = world
    basket_put(client, w["customer"], w["a"], w["rice"], 1)
    headers = idem("closed-once")
    first = checkout(client, w["customer"], w["a"], headers=headers).json()
    again = checkout(client, w["customer"], w["a"], headers=headers, expect=200).json()
    assert again["id"] == first["id"] and again["acceptance"]["state"] == "awaiting"
    db_session.rollback()
    assert db_session.query(ShopOrder).count() == 1 and db_session.query(ShopOrderNotice).count() == 1
    db_session.rollback()


def test_the_shop_accepts_within_the_window_and_the_order_continues(client, world, db_session, clock):
    w = world
    order = _order(client, w)
    # 4:59 — one second before the STORED deadline (relative to it, not to now: the checkout took some time)
    deadline = oa._aware(_row(db_session, order["id"]).acceptance_deadline)
    clock((deadline - utcnow()).total_seconds() - 1)
    accepted = ok(_accept(client, w["manager_a"], w["a"], order["id"]))
    assert accepted["fulfilment_status"] == "accepted" and accepted["acceptance"]["state"] == "accepted"
    clock(3600)                                                         # long after: nothing expires it
    mine = ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))
    assert mine["fulfilment_status"] == "accepted" and mine["acceptance"]["state"] == "accepted"
    assert oa.expire_due(db_session) == 0
    # the normal flow continues
    assert ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/fulfilment", json={"to": "prepared"},
                          headers=auth(w["manager_a"])))["fulfilment_status"] == "prepared"
    assert [k for k, _ in _notices(db_session, order["id"])] == ["awaiting"]          # no cancellation notice


def test_the_shop_declines_with_a_reason_and_the_buyer_is_told(client, world, db_session):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel", json={"reason": "No"},
                    headers=auth(w["manager"]))
    assert r.status_code == 422                                          # a reason is mandatory, as for every cancel
    declined = ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel",
                              json={"reason": "We are closed for stock-taking today"}, headers=auth(w["manager"])))
    assert declined["fulfilment_status"] == "cancelled" and declined["acceptance"]["state"] == "declined"
    mine = ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))
    assert mine["cancellation"]["reason"] == "We are closed for stock-taking today"
    assert mine["cancellation"]["by_role"] == "shop" and mine["acceptance"]["state"] == "declined"
    assert stock_of(client, w["manager"], w["a"]) == before                # the stock came back
    assert _notices(db_session, order["id"]) == [("awaiting", w["owner"]), ("declined", w["customer"])]


def test_the_customer_may_withdraw_while_it_waits_and_is_not_notified_of_its_own_act(client, world, db_session):
    w = world
    order = _order(client, w)
    out = ok(client.post(f"{API}/me/shop-orders/{order['id']}/cancel", json={"reason": "Changed my mind"},
                         headers=auth(w["customer"])))
    assert out["fulfilment_status"] == "cancelled" and out["acceptance"]["state"] == "withdrawn"
    assert [k for k, _ in _notices(db_session, order["id"])] == ["awaiting"]


# ----------------------------- the deadline passes: the system cancels, exactly once -----------------------------

def _assert_expired(client, w, db_session, order_id, before_stock):
    mine = ok(client.get(f"{API}/me/shop-orders/{order_id}", headers=auth(w["customer"])))
    assert mine["fulfilment_status"] == "cancelled" and mine["acceptance"]["state"] == "expired"
    assert mine["cancellation"]["reason"] == oa.EXPIRY_REASON
    assert mine["allowed_transitions"] == []
    member = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{order_id}", headers=auth(w["manager"])))
    assert member["cancellation"]["by_role"] == "system" and member["cancellation"]["by_user_uuid"] == "system"
    last = member["history"][-1]
    assert (last["event"], last["actor_role"], last["from_status"], last["note"]) == (
        "cancelled", "system", "placed", oa.EXPIRY_REASON)
    assert stock_of(client, w["manager"], w["a"]) == before_stock           # every line's stock came back
    db_session.rollback()
    rows = db_session.query(InventoryLedger).filter(InventoryLedger.reference_id == order_id,
                                                    InventoryLedger.reason == "order_cancelled").all()
    assert sorted((r.delta, r.actor_kind, r.actor_user_uuid) for r in rows) == [(1, "system", "system"),
                                                                              (2, "system", "system")]
    assert db_session.query(ShopOrderEvent).filter(ShopOrderEvent.order_id == order_id,
                                                   ShopOrderEvent.event == "cancelled").count() == 1
    db_session.rollback()
    assert _notices(db_session, order_id) == [("awaiting", w["owner"]), ("expired", w["customer"])]


def test_after_the_deadline_a_read_cancels_it_lazily_once_with_the_reason(client, world, db_session, clock):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    clock(150)
    assert ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))["acceptance"][
        "state"] == "awaiting"
    clock(301)                                                          # nobody has the page open; no worker ran
    page = ok(client.get(f"{API}/me/shop-orders", headers=auth(w["customer"])))
    assert [(o["id"], o["fulfilment_status"]) for o in page["items"]] == [(order["id"], "cancelled")]
    _assert_expired(client, w, db_session, order["id"], before)
    # reading again, and the worker after it, change nothing: once
    _assert_expired(client, w, db_session, order["id"], before)
    assert oa.expire_due(db_session) == 0
    assert oa.expire_order(db_session, order["id"]) is False


def test_the_worker_cancels_with_nobody_reading(client, world, db_session, clock):
    w = world
    before = stock_of(client, w["manager"], w["a"])
    order = _order(client, w)
    assert oa.expire_due(db_session) == 0                                # not due yet
    assert oa.expire_due(db_session, at=utcnow() + timedelta(seconds=299)) == 0
    assert oa.run_once(db_session, at=utcnow() + timedelta(seconds=301), transport=_FakeTransport())["expired"] == 1
    assert oa.expire_due(db_session, at=utcnow() + timedelta(seconds=400)) == 0       # exactly once
    clock(301)
    _assert_expired(client, w, db_session, order["id"], before)


def test_the_shop_cannot_accept_or_decline_after_the_deadline(client, world, db_session, clock):
    w = world
    order = _order(client, w)
    clock(300)                                                          # 5:00 exactly: the window is closed
    r = _accept(client, w["manager"], w["a"], order["id"])
    assert r.status_code == 409 and detail_code(r) == "acceptance-window-closed"
    assert _row(db_session, order["id"]).cancelled_role == "system"     # the refusal wrote the system's cancellation
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel", json={"reason": "Too late now"},
                    headers=auth(w["manager"]))
    assert r.status_code == 409
    second = _order(client, w, who=w["customer2"])
    clock(301 + 300)
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{second['id']}/cancel", json={"reason": "Too late now"},
                    headers=auth(w["manager"]))
    assert r.status_code == 409 and detail_code(r) == "acceptance-window-closed"
    row = _row(db_session, second["id"])
    assert row.cancelled_role == "system" and row.cancel_reason == oa.EXPIRY_REASON


def test_an_order_past_its_deadline_is_never_shown_waiting_even_if_the_cancellation_cannot_be_written(
        client, world, db_session, clock, monkeypatch):
    w = world
    order = _order(client, w)
    monkeypatch.setattr(oa, "settle_due", lambda db, scope: 0)          # e.g. production without the credential
    clock(301)
    mine = ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))
    assert mine["fulfilment_status"] == "placed" and mine["acceptance"]["state"] == "expired"
    assert mine["allowed_transitions"] == []
    member = ok(client.get(f"{API}/shops/{w['a']}/shop-orders/{order['id']}", headers=auth(w["manager"])))
    assert member["acceptance"]["state"] == "expired" and member["allowed_transitions"] == []


# ----------------------------- who may accept -----------------------------

def test_only_a_member_with_the_fulfilment_permission_of_this_shop_accepts(client, world, db_session):
    w = world
    order = _order(client, w)
    r = _accept(client, w["staff_a"], w["a"], order["id"])                # a stock assistant: no sales.fulfilment
    assert r.status_code == 403 and detail_code(r) == "permission-denied"
    r = _accept(client, w["manager_b"], w["a"], order["id"])              # another branch's manager
    assert r.status_code in (403, 404)
    r = _accept(client, w["manager_b"], w["b"], order["id"])              # … through its own branch: not its order
    assert r.status_code == 404
    r = _accept(client, w["outsider"], w["a"], order["id"])
    assert r.status_code in (403, 404)
    r = _accept(client, w["customer"], w["a"], order["id"])               # the buyer cannot accept its own order
    assert r.status_code in (403, 404)
    assert _row(db_session, order["id"]).fulfilment_status == "placed"
    r = client.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/cancel", json={"reason": "Not mine to decline"},
                    headers=auth(w["staff_a"]))
    assert r.status_code == 403
    assert ok(_accept(client, w["owner"], w["a"], order["id"]))["fulfilment_status"] == "accepted"


# ----------------------------- every cancellation the buyer did not make: the buyer is told -----------------------------

def test_a_shop_cancellation_of_an_accepted_order_tells_the_buyer_too(client, world, db_session):
    w = world
    _open_all_day(client, w["owner"], w["b"])
    order = _order(client, w, shop=w["b"])
    ok(_accept(client, w["manager"], w["b"], order["id"]))
    ok(client.post(f"{API}/shops/{w['b']}/shop-orders/{order['id']}/cancel", json={"reason": "Out of stock after all"},
                   headers=auth(w["manager"])))
    assert _notices(db_session, order["id"]) == [("cancelled", w["customer"])]


# ----------------------------- delivery of the notices (fake transport only) -----------------------------

class _FakeTransport:
    def __init__(self, answer="delivered"):
        self.events, self.answer = [], answer

    def deliver(self, event):
        from PE.commerce.services.receipt_outbox import DeliveryResult
        self.events.append(event)
        if self.answer == "down":
            return DeliveryResult(False, failure_code="unreachable")
        return DeliveryResult(True, channels=[("in_app", self.answer, None), ("push", "not_attempted", None),
                                              ("sms", "not_attempted", None), ("whatsapp", "not_attempted", None)])


def test_the_notices_are_delivered_once_and_carry_no_amount_or_item(client, world, db_session, clock):
    w = world
    order = _order(client, w)
    clock(301)
    ok(client.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(w["customer"])))           # lazily expired
    down = _FakeTransport("down")
    assert oa.dispatch_once(db_session, transport=down)["failed_attempts"] == 2
    assert oa.notice_state(db_session, f"expired:{order['id']}") == "pending"
    up = _FakeTransport()
    later = utcnow() + timedelta(hours=2)                                  # after the backoff
    counts = oa.dispatch_once(db_session, transport=up, at=later)
    assert counts["delivered"] == 2
    by_notice = {e["notice"]: e for e in up.events}
    assert set(by_notice) == {"awaiting_acceptance", "expired"}
    assert by_notice["expired"]["recipient_user_uuid"] == w["customer"]
    assert by_notice["expired"]["link"] == f"/trade/orders/{order['id']}"
    assert by_notice["awaiting_acceptance"]["recipient_user_uuid"] == w["owner"]
    assert by_notice["awaiting_acceptance"]["deadline_at"] is not None
    assert by_notice["awaiting_acceptance"]["link"] == f"/trade/sell/shops/{w['a']}/orders"
    text = json.dumps(up.events)
    for leak in ("30000", "45000", "Rice", "oil", "total", "cents"):
        assert leak not in text, leak
    assert oa.dispatch_once(db_session, transport=up, at=later + timedelta(hours=3))["due"] == 0    # delivered: done
    assert oa.notice_state(db_session, f"expired:{order['id']}") == "delivered"
