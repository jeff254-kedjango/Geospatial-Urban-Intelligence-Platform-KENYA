"""Hardening round 2026-12-22 (H16) — ONE shop under 10–20 simultaneous actors, on PostgreSQL as the restricted
runtime role (tests/operations_pg_support.py: production provisioning, the real application, one pool, every request
its own session and database-verified principal; threads released by a barrier; every race repeated ``ROUNDS``
times). Each test states the invariant it attacks. Record: docs/commerce/concurrency-and-load.md.

    H16-01  a stock-holding unit is the variant OR the item, never both: a checkout / a cancellation racing (or
            following) the conversion of an item to variants never moves the aggregate of an item with variants
    H16-02  an archived variant holds no stock: an open order of it keeps it from being archived
    H16-03  a mixed storm (multi-line checkouts in opposite line orders, staff adjusting, re-pricing, legacy stock
            writes, accepting and cancelling) ends with no 5xx, no deadlock, and stock exactly conserved
    H16-04  one customer's simultaneous basket writes: one basket, every line, no 5xx
    H16-05  an order is cancelled once: 3 staff + the customer at the same instant → the stock returns once
    H16-06  a note on an order never makes a simultaneous fulfilment move fail (and the reverse)
"""
from __future__ import annotations

import json
import os
import random
import uuid

import pytest
from sqlalchemy.orm import Session

from PE.commerce.services import inventory

from .governance_support import API, auth, business, idem, member, shop
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import add_variant, basket_put, create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

# three people who may act on the shop's orders and stock at once: the Owner, the business-wide Manager and the
# branch's Manager (a Staff duty profile holds no operation until the Owner approves its content — OD-29)
OWNER, MANAGER, MANAGER_A = "h16-owner", "h16-manager", "h16-manager-a"
STAFF = (MANAGER, MANAGER_A, OWNER)
ROUNDS = int(os.environ.get("H16_ROUNDS", "20"))


@pytest.fixture(scope="module")
def ops():
    from PE.commerce.core.config import settings
    it = build_database("h16c")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    try:
        with serving(it) as clients:
            client = clients()
            it.business_id = business(client, OWNER, "H16 Traders")["business_id"]
            it.a = shop(client, OWNER, "H16 Branch", it.business_id, lat=-1.292, lng=36.8219)["id"]
            member(client, OWNER, it.business_id, MANAGER, "manager")
            member(client, OWNER, it.business_id, MANAGER_A, "manager", shop_id=it.a)
        yield it
    finally:
        settings.admission_max_inflight = previous
        drop_database(it)


def _item(client, it, stock, price=10000, title=None, publish=True):
    return create_item(client, MANAGER, it.a, title or f"Item {uuid.uuid4().hex[:6]}", price_cents=price,
                       stock_qty=stock, publish=publish)["id"]


def _problems(it) -> list:
    with Session(bind=it.engine("owner")) as db:
        return inventory.reconcile(db, it.a)


def _checkout(client, who, shop_id, key):
    return client.post(f"{API}/shops/{shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                       headers={**auth(who), **idem(key)})


def _stock(it, listing_id):
    return scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=listing_id)


def _variants_total(it, listing_id):
    return scalar(it, "SELECT coalesce(sum(stock_qty), 0) FROM listing_variants WHERE listing_id = :i", i=listing_id)


def _codes(results):
    return sorted(getattr(r, "status_code", repr(r)) for r in results)


def _no_server_error(results):
    bad = [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
           if not hasattr(r, "status_code") or r.status_code >= 500]
    assert not bad, bad[:5]


def _evidence(name: str, data: dict) -> None:
    root = os.environ.get("PE_REPORTS")
    if root:
        with open(os.path.join(root, f"commerce-h16-{name}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)


# ----------------------------- H16-01: the conversion to variants -----------------------------

def test_h16_01_a_checkout_racing_the_conversion_to_variants_never_moves_the_aggregate(ops):
    """6 customers check out the last 5 units of an item WITHOUT variants at the instant the shop adds its first
    variant (the conversion: the item's own stock is written off, its ``stock_qty`` becomes the sum of its variants).
    Whatever the interleaving: the item shows exactly what its variants hold, and the ledger continues."""
    drift, outcomes = [], {"converted": 0, "waited": 0}
    with serving(ops, pool_size=12) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(7)]
        for round_no in range(ROUNDS):
            item = _item(setup, ops, 5)
            buyers = [f"h16-conv-{uuid.uuid4().hex[:8]}" for _ in range(6)]
            for who in buyers:
                basket_put(setup, who, ops.a, item, 1)

            def work(i):
                if i == 6:
                    return thread_clients[i].post(
                        f"{API}/shops/{ops.a}/catalogue/items/{item}/variants", headers=auth(MANAGER),
                        json={"name": "Large", "price_cents": 10000, "stock_qty": 4})
                return _checkout(thread_clients[i], buyers[i], ops.a, f"conv-{round_no}-{i}")
            results = together(7, work)
            _no_server_error(results)
            placed = [r.status_code for r in results[:6]].count(201)
            shown, held = _stock(ops, item), _variants_total(ops, item)
            if results[6].status_code == 201:
                # the conversion went through: the item shows what its variants hold — and no order holds units of
                # the item itself (a checkout that had read "no variants" and waited was refused)
                outcomes["converted"] += 1
                if shown != held or placed:
                    drift.append((round_no, shown, held, _codes(results[:6])))
            else:
                # … or it waited for the orders that were placed first: nothing changed but the units they took
                outcomes["waited"] += 1
                assert results[6].status_code == 409 and results[6].json()["detail"]["code"] == \
                    "item-has-open-orders", results[6].text
                assert placed >= 1 and (shown, held) == (5 - placed, 0), (shown, held, _codes(results))
            assert {r.status_code for r in results[:6]} <= {201, 409}, _codes(results)
    assert not drift, f"the item shows a stock its variants do not hold (round, shown, held, checkouts): {drift[:5]}"
    assert _problems(ops) == []
    _evidence("conversion-race", {"rounds": ROUNDS, **outcomes})


def test_h16_01_cancelling_an_order_placed_before_the_conversion_keeps_the_aggregate(ops):
    """Sequential (no race needed): an order of an item without variants is open; the shop tries to convert the item
    to variants. The conversion waits for the open order — the item's own units are still owed to it."""
    with serving(ops) as clients:
        c = clients()
        item = _item(c, ops, 5)
        who = f"h16-conv-seq-{uuid.uuid4().hex[:8]}"
        basket_put(c, who, ops.a, item, 2)
        order = ok(_checkout(c, who, ops.a, f"seq-{who}"), 201)["id"]
        r = c.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/variants", headers=auth(MANAGER),
                   json={"name": "Large", "price_cents": 10000, "stock_qty": 4})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "item-has-open-orders", r.text
        ok(c.post(f"{API}/me/shop-orders/{order}/cancel", json={"reason": "changed my mind"}, headers=auth(who)))
        assert _stock(ops, item) == 5
        # with no open order the conversion goes through, and the item shows what its variants hold
        ok(c.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/variants", headers=auth(MANAGER),
                  json={"name": "Large", "price_cents": 10000, "stock_qty": 4}), 201)
        assert _stock(ops, item) == _variants_total(ops, item) == 4
    assert _problems(ops) == []


def test_h16_01_upgrade_a_database_that_already_holds_an_open_order_of_a_converted_item(ops, monkeypatch):
    """THE UPGRADE PATH on violating development data. Before this round the conversion did not wait for open
    orders, so a database can hold an OPEN order whose line names an item WITHOUT a variant that has variants now.
    (Made here the way it was made then: the real conversion, with the new wait switched off.) The schema upgrade
    — ``create_tables`` again, as the migration runs it — goes through on that database; the order can still be
    cancelled; its units are NOT added to the aggregate of the variants (they were written off at the conversion);
    and the database's own guard refuses a new ledger row without a variant for that item."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from PE.commerce.core.database import create_tables
    from PE.commerce.services import catalogue_items
    from PE.ops.db import privileges as P
    with serving(ops) as clients:
        c = clients()
        item = _item(c, ops, 5)
        who = f"h16-legacy-{uuid.uuid4().hex[:8]}"
        basket_put(c, who, ops.a, item, 2)
        order = ok(_checkout(c, who, ops.a, f"legacy-{who}"), 201)["id"]
        with monkeypatch.context() as m:
            m.setattr(catalogue_items, "_open_orders_of_unit", lambda *a, **k: False)     # the pre-H16 behaviour
            ok(c.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/variants", headers=auth(MANAGER),
                      json={"name": "Large", "price_cents": 10000, "stock_qty": 4}), 201)
        assert (_stock(ops, item), _variants_total(ops, item)) == (4, 4)
        # the upgrade, on this data: idempotent, nothing refused, nothing rewritten
        owner = ops.engine("owner")
        create_tables(bind=owner, model=ops.model)
        with owner.begin() as conn:
            P.apply_grants(conn, ops.model)
        assert scalar(ops, "SELECT fulfilment_status FROM shop_orders WHERE id = :o", o=order) == "placed"
        # the order is cancelled; the aggregate stays what the variants hold
        ok(c.post(f"{API}/shops/{ops.a}/shop-orders/{order}/cancel", json={"reason": "item was reorganised"},
                  headers=auth(MANAGER)))
        assert scalar(ops, "SELECT fulfilment_status FROM shop_orders WHERE id = :o", o=order) == "cancelled"
        assert (_stock(ops, item), _variants_total(ops, item)) == (4, 4)
        assert scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o AND reason = "
                           "'order_cancelled'", o=order) == 0
        # the database's own line: no stock movement without a variant on an item that has variants
        with pytest.raises(DBAPIError) as refused:
            with owner.begin() as conn:
                conn.execute(text(
                    "INSERT INTO inventory_ledger (business_id, shop_id, listing_id, variant_id, delta, balance_after, "
                    "reason, actor_user_uuid, actor_kind, created_at) SELECT s.business_id, l.shop_id, l.id, NULL, 1, "
                    "l.stock_qty, 'found', 'h16', 'owner', now() FROM listings l JOIN shops s ON s.id = l.shop_id "
                    "WHERE l.id = :i"), {"i": item})
        assert "its stock moves on a variant" in str(refused.value)
    assert _problems(ops) == []


# ----------------------------- H16-02: archiving a variant -----------------------------

def test_h16_02_a_variant_with_an_open_order_is_not_archived_and_never_holds_stock_archived(ops):
    with serving(ops) as clients:
        c = clients()
        shirt = create_item(c, MANAGER, ops.a, f"Shirt {uuid.uuid4().hex[:6]}", price_cents=90000, publish=False)
        for name, stock in (("S", 2), ("M", 3)):
            shirt = add_variant(c, MANAGER, ops.a, shirt["id"], name, price_cents=90000, stock_qty=stock)
        ok(c.post(f"{API}/shops/{ops.a}/catalogue/items/{shirt['id']}/publish", headers=auth(MANAGER)))
        small = next(v["id"] for v in shirt["variants"] if v["name"] == "S")
        who = f"h16-arch-{uuid.uuid4().hex[:8]}"
        basket_put(c, who, ops.a, shirt["id"], 2, small)
        order = ok(_checkout(c, who, ops.a, f"arch-{who}"), 201)["id"]        # S is now at 0
        r = c.delete(f"{API}/shops/{ops.a}/catalogue/items/{shirt['id']}/variants/{small}", headers=auth(MANAGER))
        assert r.status_code == 409 and r.json()["detail"]["code"] == "variant-has-open-orders", r.text
        ok(c.post(f"{API}/shops/{ops.a}/shop-orders/{order}/cancel", json={"reason": "out of fabric"},
                  headers=auth(MANAGER)))
        assert rows(ops, "SELECT is_active, stock_qty FROM listing_variants WHERE id = :v", v=small) == [(True, 2)]
        assert _stock(ops, shirt["id"]) == 5
        assert scalar(ops, "SELECT count(*) FROM listing_variants WHERE listing_id = :i AND NOT is_active "
                           "AND stock_qty <> 0", i=shirt["id"]) == 0
    assert _problems(ops) == []


# ----------------------------- H16-03: the storm -----------------------------

def test_h16_03_a_mixed_storm_on_one_shop_conserves_stock_and_answers_no_5xx(ops):
    """Per round: 14 customers check out 3-line baskets (the lines in different orders), while 6 staff requests
    adjust stock, re-price an item, write the legacy stock endpoint and read the order list. Nothing answers 5xx
    (a deadlock or a lock wait would), and for every item: initial + adjustments − sold = the balance."""
    rng = random.Random(1622)
    with serving(ops, pool_size=20) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(20)]
        legacy = ok(setup.post(f"{API}/shops/{ops.a}/listings", headers=auth(OWNER),
                               json={"title": "H16 legacy", "price_cents": 5000, "stock_qty": 500}), 201)["id"]
        items = [_item(setup, ops, 500, price=1000 * (i + 1)) for i in range(5)] + [legacy]
        expected = {i: 500 for i in items}
        seen = []
        for round_no in range(ROUNDS):
            buyers = [f"h16-storm-{uuid.uuid4().hex[:8]}" for _ in range(14)]
            wanted = []
            for who in buyers:
                picks = rng.sample(items, 3)
                for listing_id in picks:
                    basket_put(setup, who, ops.a, listing_id, 1 + rng.randrange(2))
                wanted.append(picks)
            target = items[round_no % 5]

            def work(i):
                c = thread_clients[i]
                if i < 14:
                    return _checkout(c, buyers[i], ops.a, f"storm-{round_no}-{i}")
                if i in (14, 15):
                    return c.post(f"{API}/shops/{ops.a}/inventory/adjustments",
                                  headers={**auth(STAFF[i - 14]), **idem(f"storm-adj-{round_no}-{i}")},
                                  json={"listing_id": target, "delta": 3, "reason": "received"})
                if i == 16:
                    return c.patch(f"{API}/shops/{ops.a}/catalogue/items/{target}", headers=auth(MANAGER),
                                   json={"price_cents": 1000 + round_no})
                if i == 17:
                    return c.patch(f"{API}/listings/{legacy}/stock", json={"delta": 2}, headers=auth(OWNER))
                if i == 18:
                    return c.get(f"{API}/shops/{ops.a}/shop-orders", headers=auth(STAFF[2]))
                return c.get(f"{API}/shops/{ops.a}/inventory", headers=auth(STAFF[2]))
            results = together(20, work)
            _no_server_error(results)
            seen.append(_codes(results))
            assert [r.status_code for r in results[:14]] == [201] * 14, _codes(results)
            assert [r.status_code for r in results[14:]] == [201, 201, 200, 200, 200, 200], _codes(results)
            for r in results[:14]:
                for line in r.json()["lines"]:
                    expected[line["listing_id"]] -= line["quantity"]
            expected[target] += 6
            expected[legacy] += 2
        actual = {i: _stock(ops, i) for i in items}
        assert actual == expected
        assert scalar(ops, "SELECT count(*) FROM shop_orders o WHERE (SELECT count(*) FROM shop_order_lines l "
                           "WHERE l.order_id = o.id) <> o.line_count") == 0
        assert scalar(ops, "SELECT count(*) FROM shop_orders o WHERE o.total_cents <> (SELECT sum(l.line_total_cents) "
                           "FROM shop_order_lines l WHERE l.order_id = o.id)") == 0
    assert _problems(ops) == []
    _evidence("storm", {"rounds": ROUNDS, "actors": 20, "orders": ROUNDS * 14})


# ----------------------------- H16-04: one customer's simultaneous basket writes -----------------------------

def test_h16_04_one_customers_simultaneous_basket_writes_make_one_basket_with_every_line(ops):
    with serving(ops, pool_size=20) as clients:
        setup = clients()
        items = [_item(setup, ops, 50) for _ in range(16)]
        thread_clients = [clients() for _ in range(16)]
        for round_no in range(max(3, ROUNDS // 4)):
            who = f"h16-basket-{uuid.uuid4().hex[:8]}"
            results = together(16, lambda i: thread_clients[i].put(
                f"{API}/shops/{ops.a}/basket/items", headers=auth(who),
                json={"listing_id": items[i], "variant_id": None, "quantity": 1 + i % 3}))
            _no_server_error(results)
            assert _codes(results) == [200] * 16, [r.text[:160] for r in results if r.status_code != 200][:3]
            assert scalar(ops, "SELECT count(*) FROM baskets WHERE customer_uuid = :u", u=who) == 1
            assert scalar(ops, "SELECT count(*) FROM basket_lines l JOIN baskets b ON b.id = l.basket_id "
                               "WHERE b.customer_uuid = :u", u=who) == 16
            # the SAME line 16 times at once: one line, one of the quantities
            results = together(16, lambda i: thread_clients[i].put(
                f"{API}/shops/{ops.a}/basket/items", headers=auth(who),
                json={"listing_id": items[0], "variant_id": None, "quantity": 2 + i}))
            _no_server_error(results)
            assert _codes(results) == [200] * 16
            assert scalar(ops, "SELECT count(*) FROM basket_lines l JOIN baskets b ON b.id = l.basket_id "
                               "WHERE b.customer_uuid = :u AND l.listing_id = :i", u=who, i=items[0]) == 1


# ----------------------------- H16-05: one cancellation -----------------------------

def test_h16_05_three_staff_and_the_customer_cancel_at_once_the_stock_returns_once(ops):
    with serving(ops, pool_size=12) as clients:
        setup = clients()
        item = _item(setup, ops, 10 * ROUNDS + 5)
        thread_clients = [clients() for _ in range(8)]
        for round_no in range(ROUNDS):
            who = f"h16-cancel-{uuid.uuid4().hex[:8]}"
            basket_put(setup, who, ops.a, item, 3)
            order = ok(_checkout(setup, who, ops.a, f"cx-{who}"), 201)["id"]
            before = _stock(ops, item)

            def work(i):
                c = thread_clients[i]
                if i < 6:
                    return c.post(f"{API}/shops/{ops.a}/shop-orders/{order}/cancel",
                                  json={"reason": "cannot fulfil"}, headers=auth(STAFF[i % 3]))
                return c.post(f"{API}/me/shop-orders/{order}/cancel", json={"reason": "changed my mind"},
                              headers=auth(who))
            results = together(8, work)
            _no_server_error(results)
            assert [r.status_code for r in results].count(200) == 1, _codes(results)
            assert {r.status_code for r in results} <= {200, 409}, _codes(results)
            assert _stock(ops, item) == before + 3
            assert scalar(ops, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o AND reason = "
                               "'order_cancelled'", o=order) == 1
            assert rows(ops, "SELECT event, seq FROM shop_order_events WHERE order_id = :o ORDER BY seq",
                        o=order) == [("placed", 0), ("cancelled", 1)]
    assert _problems(ops) == []


# ----------------------------- H16-06: notes and moves -----------------------------

def test_h16_06_a_note_never_makes_a_simultaneous_move_fail(ops):
    """The customer and two members write notes on an order at the instant a third member accepts it: every note is
    kept, the move is made, the history is one gap-free sequence — nobody is told "the order changed" for a note."""
    with serving(ops, pool_size=12) as clients:
        setup = clients()
        item = _item(setup, ops, 10 * ROUNDS)
        thread_clients = [clients() for _ in range(6)]
        for round_no in range(ROUNDS):
            who = f"h16-note-{uuid.uuid4().hex[:8]}"
            basket_put(setup, who, ops.a, item, 1)
            order = ok(_checkout(setup, who, ops.a, f"nt-{who}"), 201)["id"]

            def work(i):
                c = thread_clients[i]
                if i == 0:
                    return c.post(f"{API}/shops/{ops.a}/shop-orders/{order}/fulfilment", json={"to": "accepted"},
                                  headers=auth(STAFF[0]))
                if i in (1, 2):
                    return c.post(f"{API}/shops/{ops.a}/shop-orders/{order}/notes", json={"note": f"staff {i}"},
                                  headers=auth(STAFF[i]))
                return c.post(f"{API}/me/shop-orders/{order}/notes", json={"note": f"customer {i}"},
                              headers=auth(who))
            results = together(6, work)
            _no_server_error(results)
            assert _codes(results) == [200] * 6, [(r.status_code, r.text[:120]) for r in results][:6]
            events = rows(ops, "SELECT seq, event FROM shop_order_events WHERE order_id = :o ORDER BY seq", o=order)
            assert [e[0] for e in events] == list(range(7))
            assert sorted(e[1] for e in events) == ["accepted", "note", "note", "note", "note", "note", "placed"]
            assert scalar(ops, "SELECT fulfilment_status FROM shop_orders WHERE id = :o", o=order) == "accepted"


# ----------------------------- H16-19: authority, revoked in the middle of a storm -----------------------------

def test_h16_19_a_membership_revoked_during_a_storm_of_its_holders_requests_opens_nothing_afterwards(ops):
    """The Manager of a branch asks the shop-floor authority door, lists orders and moves an order — 15 requests at
    the same instant — while the Owner removes that Manager. Every answer is the answer BEFORE the removal (200),
    AFTER it (the uniform 404), or a refusal of the request the removal caught in the middle (403) — never a 5xx —
    and once the removal is answered nothing more is opened or moved."""
    from .test_shop_floor_authority import door
    with serving(ops, pool_size=18) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(16)]
        for round_no in range(max(3, ROUNDS // 4)):
            owner, manager = f"h16-own-{uuid.uuid4().hex[:8]}", f"h16-mgr-{uuid.uuid4().hex[:8]}"
            business_id = business(setup, owner, f"H16 door {round_no}")["business_id"]
            branch = shop(setup, owner, f"H16 door branch {round_no}", business_id, lat=-1.31, lng=36.82)["id"]
            membership = member(setup, owner, business_id, manager, "manager")["membership_id"]
            item = create_item(setup, manager, branch, f"Door item {uuid.uuid4().hex[:6]}", stock_qty=20)["id"]
            orders = []
            for k in range(5):
                who = f"h16-door-buyer-{uuid.uuid4().hex[:8]}"
                basket_put(setup, who, branch, item, 1)
                orders.append(ok(_checkout(setup, who, branch, f"door-{who}"), 201)["id"])

            def work(i):
                c = thread_clients[i]
                if i == 15:
                    return c.post(f"{API}/businesses/{business_id}/members/{membership}/revoke",
                                  json={"reason": "left the business"}, headers=auth(owner))
                if i < 5:
                    return c.get(f"{API}/shops/{branch}/shop-floor/authority/presence", headers=door(manager))
                if i < 10:
                    return c.post(f"{API}/shops/{branch}/shop-orders/{orders[i - 5]}/fulfilment",
                                  json={"to": "accepted"}, headers=auth(manager))
                return c.get(f"{API}/shops/{branch}/shop-orders", headers=auth(manager))
            results = together(16, work)
            _no_server_error(results)
            assert results[15].status_code == 200, results[15].text
            # 403: admitted as a member, and the database refused the request's own write once the removal had
            # committed (nothing of it stays) — it was a 500
            # (409 ``order-changed``: the move's own conditional statement matched nothing — the order was no longer
            # this person's to move when it ran; the screen re-reads and gets the 404)
            assert {r.status_code for r in results[:15]} <= {200, 403, 404, 409}, _codes(results)
            assert {r.json()["detail"]["code"] for r in results[:15] if r.status_code in (403, 409)} <= {
                "permission-denied", "order-changed"}, [r.text[:120] for r in results[:15] if r.status_code >= 400]
            # after the removal: the door, the list and a move answer the uniform 404; no order moved since
            accepted = scalar(ops, "SELECT count(*) FROM shop_orders WHERE shop_id = :s AND fulfilment_status = "
                                   "'accepted'", s=branch)
            assert accepted == sum(1 for r in results[5:10] if r.status_code == 200)
            assert setup.get(f"{API}/shops/{branch}/shop-floor/authority/presence",
                             headers=door(manager)).status_code == 404
            assert setup.get(f"{API}/shops/{branch}/shop-orders", headers=auth(manager)).status_code == 404
            for order in orders:
                r = setup.post(f"{API}/shops/{branch}/shop-orders/{order}/fulfilment", json={"to": "prepared"},
                               headers=auth(manager))
                assert r.status_code == 404, r.text
            assert scalar(ops, "SELECT count(*) FROM shop_orders WHERE shop_id = :s AND fulfilment_status = "
                               "'prepared'", s=branch) == 0


# ----------------------------- H16-20: a lock wait has a bound -----------------------------

def test_h16_20_a_statement_of_a_runtime_connection_never_waits_for_a_row_lock_without_a_bound(ops, monkeypatch):
    """A runtime connection (core/database.py ``connect_args``) whose statement queues behind a locked row gives up
    after ``db_lock_timeout_ms`` with SQLSTATE 55P03 — which the application answers 503 with Retry-After (main.py:
    OperationalError), and the client repeats under its Idempotency-Key. Before: it waited for ever — under load,
    until its database assertion ran out (120 s) and the request died with a 500 (the load run of 2026-12-22)."""
    import threading
    import time

    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError

    from PE.commerce.core import database
    from PE.commerce.core.config import settings

    from .operations_pg_support import establish
    monkeypatch.setattr(settings, "db_lock_timeout_ms", 700, raising=False)
    with serving(ops) as clients:
        item = _item(clients(), ops, 5)
    url = ops.url(ops.role("commerce_app"))
    eng = create_engine(url, connect_args=database.connect_args(url.render_as_string(hide_password=False)))
    holder = ops.engine("owner").connect()
    tx = holder.begin()
    holder.execute(text("SELECT 1 FROM listings WHERE id = :i FOR UPDATE"), {"i": item})
    release = threading.Timer(6.0, tx.rollback)           # (so a tree WITHOUT the bound ends this test, by failing it)
    release.start()
    try:
        started = time.monotonic()
        with eng.connect() as c:
            establish(ops, c, MANAGER)
            with pytest.raises(OperationalError) as refused:
                c.execute(text("UPDATE listings SET low_stock_threshold = 1 WHERE id = :i"), {"i": item})
        waited = time.monotonic() - started
        assert getattr(refused.value.orig, "pgcode", None) == "55P03", refused.value
        assert waited < 4.0, waited
    finally:
        release.cancel()
        if tx.is_active:
            tx.rollback()
        holder.close()
        eng.dispose()
    # the answer of a request that hit it: 503 + Retry-After, never a 500
    import asyncio

    from PE.commerce import main
    response = asyncio.run(main.database_unavailable(type("R", (), {"url": type("U", (), {"path": "/x"})()})(),
                                                    refused.value))
    assert response.status_code == 503 and response.headers["retry-after"] == "2"
