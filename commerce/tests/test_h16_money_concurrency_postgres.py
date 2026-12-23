"""Hardening round 2026-12-22 (H16) — retries, legacy orders and financial writes under 10–20 simultaneous actors,
on PostgreSQL as the restricted runtime role (tests/operations_pg_support.py). Record:
docs/commerce/concurrency-and-load.md.

    H16-07  a legacy order opened N times at once under ONE Idempotency-Key is one order, and every answer names it
            (never a 500); two different keys racing for the one open negotiation: one 201, the others 409
    H16-08  a legacy settlement sent N times at once under one key — by the buyer and by the seller — takes one
            unit, issues one receipt, and every same-key answer is the settled order
    H16-09  an inventory adjustment / transfer sent N times at once under one key is applied once and every answer
            is that one result — also when the first application leaves nothing for a second (the last unit)
    H16-10  a Staff member's delegated payment racing the revocation of its delegation: paid or refused (403), never
            a 500, and refused once the revocation is answered; a delegation's use limit holds under simultaneous
            uses on different orders
    H16-11  20 simultaneous financial writes on one shop (payments on 10 orders, each twice under different keys, and
            partial refunds beyond the paid amount): one payment and one receipt per order, net never below zero
"""
from __future__ import annotations

import os
import uuid

import pytest

from .finance_support import CASH, REFUND, authority, build, delegate, place, revoke
from .governance_support import API, auth, idem
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ROUNDS = int(os.environ.get("H16_ROUNDS", "20"))


@pytest.fixture(scope="module")
def it():
    from PE.commerce.core.config import settings
    db = build_database("h16m")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    try:
        with serving(db) as clients:
            db.w = build(clients(), "hm")
        yield db
    finally:
        settings.admission_max_inflight = previous
        drop_database(db)


def _codes(results):
    return sorted(getattr(r, "status_code", repr(r)) for r in results)


def _no_server_error(results):
    bad = [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
           if not hasattr(r, "status_code") or r.status_code >= 500]
    assert not bad, bad[:5]


def _legacy_listing(client, w, *, price=10000, mode="fixed", stock=5):
    return ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                          json={"title": f"Legacy {uuid.uuid4().hex[:6]}", "price_cents": price, "stock_qty": stock,
                                "pricing_mode": mode}), 201)["id"]


# ----------------------------- H16-07: the legacy order, opened N times at once -----------------------------

def test_h16_07_a_legacy_order_opened_under_one_key_many_times_at_once_is_one_order(it):
    w, n = it.w, 12
    with serving(it, pool_size=14) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(n)]
        for mode in ("fixed", "bargain"):
            listing = _legacy_listing(setup, w, mode=mode, stock=50)
            for round_no in range(max(3, ROUNDS // 2)):
                who, key = f"hm-open-{uuid.uuid4().hex[:8]}", f"open-{uuid.uuid4().hex}"
                body = {"listing_id": listing, **({"offer_cents": 9000} if mode == "bargain" else {})}
                results = together(n, lambda i: thread_clients[i].post(
                    f"{API}/orders", json=body, headers={**auth(who), **idem(key)}))
                _no_server_error(results)
                assert _codes(results) == [201] * n, (mode, _codes(results), results[0].text[:200])
                assert len({r.json()["id"] for r in results}) == 1
                assert scalar(it, "SELECT count(*) FROM orders WHERE buyer_uuid = :u", u=who) == 1
                assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key) == 1


def test_h16_07_two_keys_racing_for_the_one_open_negotiation_one_opens_the_others_are_told(it):
    w, n = it.w, 8
    with serving(it, pool_size=10) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(n)]
        listing = _legacy_listing(setup, w, mode="bargain", stock=50)
        for round_no in range(max(3, ROUNDS // 2)):
            who = f"hm-neg-{uuid.uuid4().hex[:8]}"
            results = together(n, lambda i: thread_clients[i].post(
                f"{API}/orders", json={"listing_id": listing, "offer_cents": 9000 + i},
                headers={**auth(who), **idem(f"neg-{round_no}-{i}-{who}")}))
            _no_server_error(results)
            assert _codes(results) == [201] + [409] * (n - 1), _codes(results)
            assert scalar(it, "SELECT count(*) FROM orders WHERE buyer_uuid = :u", u=who) == 1


# ----------------------------- H16-08: the legacy settlement -----------------------------

def test_h16_08_a_settlement_sent_many_times_at_once_takes_one_unit_and_issues_one_receipt(it):
    w = it.w
    with serving(it, pool_size=14) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(12)]
        listing = _legacy_listing(setup, w, stock=ROUNDS + 5)
        for round_no in range(ROUNDS):
            who = f"hm-settle-{uuid.uuid4().hex[:8]}"
            order = ok(setup.post(f"{API}/orders", json={"listing_id": listing},
                                  headers={**auth(who), **idem(f"so-{who}")}), 201)["id"]
            before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=listing)
            buyer_key, seller_key = f"sb-{who}", f"ss-{who}"

            def work(i):
                if i < 8:                                  # the buyer's retries: ONE key
                    return thread_clients[i].post(f"{API}/orders/{order}/settle",
                                                  headers={**auth(who), **idem(buyer_key)})
                return thread_clients[i].post(f"{API}/orders/{order}/settle",       # the seller, its own key
                                              headers={**auth(w["owner"]), **idem(seller_key)})
            results = together(12, work)
            _no_server_error(results)
            assert {r.status_code for r in results} <= {200, 409}, _codes(results)
            # every answer under the key whose request settled the order IS the settled order
            winners = results[:8] if any(r.status_code == 200 for r in results[:8]) else results[8:]
            assert [r.status_code for r in winners] == [200] * len(winners), _codes(results)
            assert {r.json()["status"] for r in winners} == {"SETTLED"}
            assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=listing) == before - 1
            assert scalar(it, "SELECT count(*) FROM receipts WHERE order_id = :o", o=order) == 1
            assert scalar(it, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o", o=order) == 1
            seqs = [r[0] for r in rows(it, "SELECT seq FROM order_events WHERE order_id = :o ORDER BY seq", o=order)]
            assert seqs == list(range(len(seqs)))


# ----------------------------- H16-09: inventory writes under one key -----------------------------

def test_h16_09_an_adjustment_or_transfer_sent_many_times_under_one_key_is_one_result_for_every_caller(it):
    w, n = it.w, 8
    with serving(it, pool_size=10) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(n)]
        for round_no in range(max(3, ROUNDS // 2)):
            # 1. the LAST unit written off: a second application would be "insufficient stock"
            item = create_item(setup, w["manager"], w["a"], f"Last {uuid.uuid4().hex[:6]}", stock_qty=1)["id"]
            key = f"adj-{uuid.uuid4().hex}"
            results = together(n, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/inventory/adjustments", headers={**auth(w["manager"]), **idem(key)},
                json={"listing_id": item, "delta": -1, "reason": "damaged"}))
            _no_server_error(results)
            assert set(_codes(results)) <= {200, 201} and _codes(results).count(201) == 1, (
                _codes(results), [r.text[:120] for r in results if r.status_code >= 400][:2])
            assert len({r.json()["entry"]["id"] for r in results}) == 1
            assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == 0
            # 2. a stock-take to a count: a second application would be "no change"
            key = f"take-{uuid.uuid4().hex}"
            results = together(n, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/inventory/adjustments", headers={**auth(w["manager"]), **idem(key)},
                json={"listing_id": item, "set_to": 7, "reason": "stock_take"}))
            _no_server_error(results)
            assert set(_codes(results)) <= {200, 201} and _codes(results).count(201) == 1, _codes(results)
            assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=item) == 7
            # 3. a transfer of everything the source holds
            target = create_item(setup, w["manager"], w["b"], f"Target {uuid.uuid4().hex[:6]}", stock_qty=0)["id"]
            key = f"tr-{uuid.uuid4().hex}"
            results = together(n, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/inventory/transfers", headers={**auth(w["manager"]), **idem(key)},
                json={"from": {"listing_id": item}, "to": {"shop_id": w["b"], "listing_id": target},
                      "quantity": 7}))
            _no_server_error(results)
            assert set(_codes(results)) <= {200, 201} and _codes(results).count(201) == 1, _codes(results)
            assert len({r.json()["id"] for r in results}) == 1
            assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=target) == 7


# ----------------------------- H16-10 / H16-11: financial writes -----------------------------

def _pay(client, who, shop, order, key=None):
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/payments/cash",
                       json={"amount_cents": order["total_cents"]},
                       headers={**auth(who), **idem(key or ("h16-" + uuid.uuid4().hex))})


def test_h16_10_a_delegated_payment_racing_the_revocation_is_paid_or_refused_never_a_500(it):
    w = it.w
    with serving(it, pool_size=12) as clients, authority():
        setup = clients()
        thread_clients = [clients() for _ in range(8)]
        seen = set()
        for round_no in range(ROUNDS):
            grant = delegate(setup, w["manager_a"], w["a"], w["cashier"], [CASH]).json()["id"]
            orders = [place(setup, w, customer=f"hm-dl-{uuid.uuid4().hex[:8]}", quantity=1) for _ in range(7)]

            def work(i):
                if i == 7:
                    return thread_clients[i].post(
                        f"{API}/shops/{w['a']}/financial-delegations/{grant}/revoke",
                        json={"reason": "synthetic end of duty"}, headers=auth(w["manager_a"]))
                return _pay(thread_clients[i], w["cashier"], w["a"], orders[i])
            results = together(8, work)
            _no_server_error(results)
            assert results[7].status_code == 200, results[7].text
            assert {r.status_code for r in results[:7]} <= {201, 403}, _codes(results)
            seen |= {r.status_code for r in results[:7]}
            # after the revocation: refused, cleanly
            after = _pay(setup, w["cashier"], w["a"], place(setup, w, customer=f"hm-dl-{uuid.uuid4().hex[:8]}", quantity=1))
            assert after.status_code == 403, after.text
        assert seen <= {201, 403}


def test_h16_10_a_delegation_use_limit_holds_under_simultaneous_uses_on_different_orders(it, monkeypatch):
    """OD-31's mechanism (off in production; exercised here switched on): a delegation limited to 3 uses, used on 10
    different orders at the same instant — each request holds only ITS order's row lock, so each counted the uses
    before any other committed. Exactly 3 go through."""
    from PE.commerce.core.config import settings
    monkeypatch.setattr(settings, "financial_delegation_limits_enabled", True)
    w = it.w
    with serving(it, pool_size=12) as clients, authority():
        setup = clients()
        thread_clients = [clients() for _ in range(10)]
        for round_no in range(max(3, ROUNDS // 4)):
            grant = delegate(setup, w["manager_a"], w["a"], w["cashier"], [CASH], limits={"max_uses": 3}).json()["id"]
            orders = [place(setup, w, customer=f"hm-lim-{uuid.uuid4().hex[:8]}", quantity=1) for _ in range(10)]
            results = together(10, lambda i: _pay(thread_clients[i], w["cashier"], w["a"], orders[i]))
            _no_server_error(results)
            assert _codes(results) == [201] * 3 + [403] * 7, _codes(results)
            assert {r.json()["detail"]["code"] for r in results if r.status_code == 403} == {
                "delegation-limit-exceeded"}
            assert scalar(it, "SELECT count(*) FROM financial_records WHERE delegation_id = :d AND record_type = "
                              "'payment'", d=grant) == 3
            revoke(setup, w["manager_a"], w["a"], grant)


def test_h16_11_twenty_simultaneous_financial_writes_on_one_shop(it):
    w = it.w
    with serving(it, pool_size=20) as clients, authority():
        setup = clients()
        thread_clients = [clients() for _ in range(20)]
        for round_no in range(max(3, ROUNDS // 4)):
            orders = [place(setup, w, customer=f"hm-fin-{uuid.uuid4().hex[:8]}", quantity=1) for _ in range(10)]
            payers = (w["manager"], w["manager_a"])           # (the Owner is not a financial writer: OD of WP-C10)
            results = together(20, lambda i: _pay(thread_clients[i], payers[i % 2], w["a"], orders[i // 2]))
            _no_server_error(results)
            for k, order in enumerate(orders):
                pair = sorted(r.status_code for r in results[2 * k: 2 * k + 2])
                assert pair == [201, 409], pair
                assert scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o AND "
                                  "record_type = 'payment'", o=order["id"]) == 1
                assert scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order["id"]) == 1
            # 20 partial refunds of 40 % each on ONE paid order, by two writers: at most two go through
            order = orders[0]
            part = (order["total_cents"] * 2) // 5
            results = together(20, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/shop-orders/{order['id']}/refunds",
                json={"amount_cents": part, "reason": "synthetic partial refund"},
                headers={**auth(payers[i % 2]), **idem("h16-rf-" + uuid.uuid4().hex)}))
            _no_server_error(results)
            assert {r.status_code for r in results} <= {201, 409}, _codes(results)
            assert [r.status_code for r in results].count(201) == 2, _codes(results)
            net = scalar(it, "SELECT sum(effect_cents) FROM financial_records WHERE shop_order_id = :o", o=order["id"])
            assert net == order["total_cents"] - 2 * part and net >= 0
            seqs = [r[0] for r in rows(it, "SELECT seq FROM financial_records WHERE shop_order_id = :o ORDER BY seq",
                                       o=order["id"])]
            assert seqs == list(range(len(seqs)))
