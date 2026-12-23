"""Hardening round 2026-12-22 (H16) — the "looks right" class, no race needed: money and quantity bounds, and the
stock-holding unit of an item that gets variants. Runs on SQLite and — with COMMERCE_TEST_DB=postgres — on PostgreSQL
as the restricted runtime role. Record: docs/commerce/concurrency-and-load.md.

    H16-12  every amount of an order fits the 32-bit columns that hold it: a basket above the largest payable amount
            is refused at checkout with a clear answer (PostgreSQL answered 500 "integer out of range"; SQLite stored
            a total nothing could ever pay), and the legacy routes bound price, stock and offers like the M9 ones
    H16-13  the unit of an order placed before an item got variants: the conversion waits for open orders; a legacy
            locked order of an item that now has variants is not settled against the aggregate
    H16-14  a flash price is a reduction of the item's OWN price — never above it — and a legacy order never locks
            above the list price
"""
import uuid

import pytest

from PE.commerce.main import app
from PE.commerce.models.listing import Listing
from PE.commerce.services import inventory

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    add_variant, basket_put, build_world, checkout, create_item, detail_code, ok,
)

MAX_AMOUNT = 2_000_000_000                      # schemas/finance.py: the largest amount a payment can record


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    return build_world(client, "hb")


def _stock(db_session, listing_id) -> int:
    db_session.expire_all()
    return int(db_session.query(Listing.stock_qty).filter(Listing.id == listing_id).scalar())


# ----------------------------- H16-12: amounts fit their columns -----------------------------

def test_h16_12_a_basket_above_the_largest_payable_amount_is_refused_at_checkout(client, world, db_session):
    w = world
    dear = create_item(client, w["manager"], w["a"], "Excavator", price_cents=MAX_AMOUNT, stock_qty=5)["id"]
    basket = basket_put(client, w["customer"], w["a"], dear, 2)
    assert basket["total_cents"] == 2 * MAX_AMOUNT                      # the basket itself is only arithmetic
    r = checkout(client, w["customer"], w["a"], expect=None)
    assert r.status_code == 409 and detail_code(r) == "order-total-too-large", r.text
    assert r.json()["detail"]["max_total_cents"] == MAX_AMOUNT
    assert _stock(db_session, dear) == 5                                # nothing of the refused checkout stayed
    # one unit is exactly the limit: it is an order
    basket_put(client, w["customer"], w["a"], dear, 1)
    order = checkout(client, w["customer"], w["a"]).json()
    assert order["total_cents"] == MAX_AMOUNT
    # … and a single line whose own total passes the limit (999 × a modest price) is refused the same way
    bulk = create_item(client, w["manager"], w["a"], "Cement pallet", price_cents=3_000_000, stock_qty=999)["id"]
    basket_put(client, w["customer2"], w["a"], bulk, 999)
    r = checkout(client, w["customer2"], w["a"], expect=None)
    assert r.status_code == 409 and detail_code(r) == "order-total-too-large", r.text


def test_h16_12_the_legacy_routes_bound_price_stock_and_offers(client, world):
    w = world
    listings = f"{API}/shops/{w['a']}/listings"
    head = auth(w["owner"])
    for body in ({"title": "Too dear", "price_cents": 3_000_000_000, "stock_qty": 1},
                 {"title": "Too many", "price_cents": 1000, "stock_qty": 3_000_000_000},
                 {"title": "Threshold", "price_cents": 1000, "stock_qty": 1, "low_stock_threshold": 3_000_000_000}):
        r = client.post(listings, json=body, headers=head)
        assert r.status_code == 422, (body, r.status_code, r.text[:200])
    listing = ok(client.post(listings, json={"title": "Plot", "price_cents": 300_000_000, "stock_qty": 3,
                                             "pricing_mode": "bargain"}, headers=head), 201)["id"]
    for body in ({"price_cents": 3_000_000_000}, {"low_stock_threshold": 3_000_000_000}):
        assert client.patch(f"{API}/listings/{listing}", json=body, headers=head).status_code == 422, body
    for body in ({"stock_qty": 3_000_000_000}, {"delta": 3_000_000_000}, {"delta": -3_000_000_000}):
        assert client.patch(f"{API}/listings/{listing}/stock", json=body, headers=head).status_code == 422, body
    # a delta inside the bound whose RESULT would pass it: refused, the stock unchanged
    client.patch(f"{API}/listings/{listing}/stock", json={"stock_qty": 1_500_000_000}, headers=head)
    r = client.patch(f"{API}/listings/{listing}/stock", json={"delta": 1_000_000_000}, headers=head)
    assert r.status_code == 422, r.text
    # the bulk CSV
    r = client.post(f"{API}/sellers/me/stock/bulk-csv", headers=head,
                    json={"csv": f"listing_id,stock_qty\n{listing},3000000000\n"})
    assert r.status_code == 422, r.text
    # a bargain offer the reference ceiling (10 × the price) admits but no column holds
    r = client.post(f"{API}/orders", json={"listing_id": listing, "offer_cents": 2_500_000_000},
                    headers={**auth(w["customer"]), **idem("hb-" + uuid.uuid4().hex)})
    assert r.status_code == 422, r.text
    opened = ok(client.post(f"{API}/orders", json={"listing_id": listing, "offer_cents": 250_000_000},
                            headers={**auth(w["customer"]), **idem("hb-" + uuid.uuid4().hex)}), 201)
    r = client.post(f"{API}/orders/{opened['id']}/counter", json={"amount_cents": 2_500_000_000},
                    headers={**auth(w["owner"]), **idem("hb-" + uuid.uuid4().hex)})
    assert r.status_code == 422, r.text


# ----------------------------- H16-13: the unit of an order and the conversion to variants -----------------------------

def test_h16_13_the_conversion_to_variants_waits_for_the_open_orders_of_the_item(client, world, db_session):
    w = world
    item = create_item(client, w["manager"], w["a"], "Kettle", price_cents=250000, stock_qty=5)["id"]
    basket_put(client, w["customer"], w["a"], item, 2)
    order = checkout(client, w["customer"], w["a"]).json()["id"]
    r = client.post(f"{API}/shops/{w['a']}/catalogue/items/{item}/variants", headers=auth(w["manager"]),
                    json={"name": "1.7 L", "price_cents": 250000, "stock_qty": 4})
    assert r.status_code == 409 and detail_code(r) == "item-has-open-orders", r.text
    ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order}/cancel", json={"reason": "supplier delay"},
                   headers=auth(w["manager"])))
    assert _stock(db_session, item) == 5
    add_variant(client, w["manager"], w["a"], item, "1.7 L", price_cents=250000, stock_qty=4)
    assert _stock(db_session, item) == 4                                # the item shows what its variants hold
    assert inventory.reconcile(db_session, w["a"]) == []


def test_h16_13_an_archived_variant_never_receives_the_stock_of_a_cancelled_order(client, world, db_session):
    w = world
    shirt = create_item(client, w["manager"], w["a"], "Polo", price_cents=90000, publish=False)
    for name, stock in (("S", 2), ("M", 3)):
        shirt = add_variant(client, w["manager"], w["a"], shirt["id"], name, price_cents=90000, stock_qty=stock)
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/publish", headers=auth(w["manager"])))
    small = next(v["id"] for v in shirt["variants"] if v["name"] == "S")
    basket_put(client, w["customer"], w["a"], shirt["id"], 2, small)
    order = checkout(client, w["customer"], w["a"]).json()["id"]          # S is at 0 now
    r = client.delete(f"{API}/shops/{w['a']}/catalogue/items/{shirt['id']}/variants/{small}",
                      headers=auth(w["manager"]))
    assert r.status_code == 409 and detail_code(r) == "variant-has-open-orders", r.text
    ok(client.post(f"{API}/me/shop-orders/{order}/cancel", json={"reason": "changed my mind"},
                   headers=auth(w["customer"])))
    assert _stock(db_session, shirt["id"]) == 5
    assert inventory.reconcile(db_session, w["a"]) == []


def test_h16_13_a_legacy_locked_order_is_not_settled_against_an_item_that_now_has_variants(client, world, db_session):
    w = world
    listing = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                             json={"title": "Lamp", "price_cents": 5000, "stock_qty": 3}), 201)["id"]
    order = ok(client.post(f"{API}/orders", json={"listing_id": listing},
                           headers={**auth(w["customer"]), **idem("hb-" + uuid.uuid4().hex)}), 201)
    assert order["status"] == "PRICE_LOCKED"
    add_variant(client, w["manager"], w["a"], listing, "Brass", price_cents=5000, stock_qty=4)
    r = client.post(f"{API}/orders/{order['id']}/settle",
                    headers={**auth(w["customer"]), **idem("hb-" + uuid.uuid4().hex)})
    assert r.status_code == 409, r.text
    assert _stock(db_session, listing) == 4                             # still the sum of its variants
    assert inventory.reconcile(db_session, w["a"]) == []


# ----------------------------- H16-14: a flash price is a reduction of the item's own price -----------------------------

def test_h16_14_a_flash_price_is_never_above_the_items_own_price(client, world, db_session):
    w = world
    head = auth(w["owner"])
    # the comparable market is DEAR (three other items of the shop at 10,000) …
    for i in range(3):
        ok(client.post(f"{API}/shops/{w['a']}/listings", headers=head,
                       json={"title": f"Sneaker {i}", "price_cents": 1_000_000, "stock_qty": 5}), 201)
    # … and this one is cheap: a "flash price" above its own price is no reduction, whatever the market average
    cheap = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=head,
                           json={"title": "Sneaker laces", "price_cents": 10_000, "stock_qty": 5}), 201)["id"]
    for price in (50_000, 10_000):
        r = client.post(f"{API}/listings/{cheap}/flash-sale", headers=head,
                        json={"flash_price_cents": price, "duration_seconds": 3600})
        assert r.status_code == 422, (price, r.status_code, r.text[:200])
    ok(client.post(f"{API}/listings/{cheap}/flash-sale", headers=head,
                   json={"flash_price_cents": 6_000, "duration_seconds": 3600}))
    # the price drops below the running flash price: the order locks at the LOWER of the two
    ok(client.patch(f"{API}/listings/{cheap}", json={"price_cents": 4_000}, headers=head))
    order = ok(client.post(f"{API}/orders", json={"listing_id": cheap},
                           headers={**auth(w["customer"]), **idem("hb-" + uuid.uuid4().hex)}), 201)
    assert order["locked_price_cents"] == 4_000, order


# ----------------------------- H16-16: a malformed delivery answer is a bounded, recorded failure -----------------------------

def test_h16_16_an_answer_naming_a_channel_twice_is_a_recorded_failed_attempt_not_an_endless_resend(
        client, db_session, monkeypatch):
    from datetime import timedelta

    from PE.commerce.core.config import settings
    from PE.commerce.core.database import utcnow
    from PE.commerce.models.finance import ReceiptDeliveryAttempt
    from PE.commerce.services import receipt_outbox

    from .finance_support import authority, build, pay, place

    w = build(client, "hx")
    order = place(client, w)
    with authority():
        pay(client, w["manager"], w["a"], order["id"], order["total_cents"])
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 4)

    class Twice:
        calls = 0

        def deliver(self, event):
            Twice.calls += 1
            return receipt_outbox.DeliveryResult(True, channels=[("in_app", "delivered", None),
                                                                 ("in_app", "delivered", None)])
    now = utcnow()
    for _ in range(10):                                   # ten ticks, each after every backoff has passed
        receipt_outbox.dispatch_once(db_session, transport=Twice(), now=now)
        now += timedelta(seconds=4000)
    attempts = db_session.query(ReceiptDeliveryAttempt).all()
    assert Twice.calls == 4, "the event is sent at most max-attempts times"
    assert sorted((a.attempt, a.channel, a.status, a.failure_code) for a in attempts) == [
        (n, "transport", "failed", "answer-invalid") for n in (1, 2, 3, 4)]
    # the contract's own parser says the same of such an answer
    answer = receipt_outbox.parse_answer({"channels": [{"channel": "in_app", "status": "delivered"},
                                                       {"channel": "in_app", "status": "delivered"}]})
    assert receipt_outbox.attempt_rows(answer) == [("transport", "failed", "answer-invalid")]


# ----------------------------- H16-18: an order's history is bounded -----------------------------

def test_h16_18_the_notes_of_one_order_are_bounded(client, world):
    from PE.commerce.models import operations as models
    ORDER_NOTE_LIMIT = getattr(models, "ORDER_NOTE_LIMIT", 100)        # (100: the bound this round introduced)
    w = world
    item = create_item(client, w["manager"], w["a"], "Notebook", price_cents=20000, stock_qty=5)["id"]
    basket_put(client, w["customer"], w["a"], item, 1)
    order = checkout(client, w["customer"], w["a"]).json()["id"]
    for n in range(ORDER_NOTE_LIMIT):
        who, url = (w["customer"], f"{API}/me/shop-orders/{order}/notes") if n % 2 else (
            w["manager"], f"{API}/shops/{w['a']}/shop-orders/{order}/notes")
        assert client.post(url, json={"note": f"note {n}"}, headers=auth(who)).status_code == 200, n
    for who, url in ((w["customer"], f"{API}/me/shop-orders/{order}/notes"),
                     (w["manager"], f"{API}/shops/{w['a']}/shop-orders/{order}/notes")):
        r = client.post(url, json={"note": "one more"}, headers=auth(who))
        assert r.status_code == 409 and detail_code(r) == "order-notes-limit", r.text
        assert r.json()["detail"]["limit"] == ORDER_NOTE_LIMIT
    # the order itself still moves: the bound is on notes, not on the order
    ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{order}/fulfilment", json={"to": "accepted"},
                   headers=auth(w["manager"])))
    detail = ok(client.get(f"{API}/me/shop-orders/{order}", headers=auth(w["customer"])))
    assert len(detail["history"]) == ORDER_NOTE_LIMIT + 2
