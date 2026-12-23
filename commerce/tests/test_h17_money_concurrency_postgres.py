"""Hardening pass 2 (H17, 2026-12-23) — the legacy money path and the non-financial Idempotency-Keys under
simultaneous actors, on PostgreSQL as the restricted runtime role and — for the sweeper — on ``commerce_sweeper``
with ITS policies (tests/operations_pg_support.py). Record: docs/commerce/concurrency-and-load.md §7.

    H17-B1  the upgrade of a database WITH existing orders and keys: additive, backfilled, idempotent, the policies,
            the CHECK and the indexes installed, nothing left for the audit to find
    H17-B3  a settlement and the expiry of its price lock at the same instant: exactly one outcome, every round; a
            settlement that decided before the deadline and reaches the row after the sweeper is refused and takes
            nothing; a settlement that BEGAN is never expired; the sweeper's role moves a lock past its time to
            EXPIRED and nothing else
    H17-B4  while the rail is called, no transaction of the runtime role is open and neither the listing's nor the
            order's row is locked; N simultaneous settlements (one key, and the seller's) are one unit, one receipt,
            one charge — with a slow rail, with a failing rail, and for an order a dead request left in SETTLING
    H17-F1  one key sent at the same instant for two DIFFERENT requests: one request is applied, the other is
            refused (409 idempotency-key-reused) — never answered with the first one's result
    H17-F2  the sweeper's role reads and deletes the expired NON-financial keys and no other row; a financial key
            cannot be given an expiry; the tick on its own role expires, deletes and records its purpose
"""
from __future__ import annotations

import os
import threading
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings
from PE.commerce.services import expiry_sweeper, payment_rail, settlement

from .finance_support import authority, build, place
from .governance_support import API, auth, idem
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import basket_put, create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ROUNDS = int(os.environ.get("H16_ROUNDS", "20"))


@pytest.fixture(scope="module")
def it():
    db = build_database("h17m")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    try:
        with serving(db) as clients:
            db.w = build(clients(), "hn")
        tenancy.override_purpose_engines({"sweeper": db.engine("commerce_sweeper")})
        yield db
    finally:
        tenancy.override_purpose_engines({})
        settings.admission_max_inflight = previous
        drop_database(db)


def _exec(it, sql, **params):
    """A change with the OWNER's rights (what no route does: a deadline moved for the test)."""
    with it.engine("owner").begin() as c:
        return c.execute(text(sql), params).rowcount


def _sweeper(it) -> Session:
    return Session(bind=it.engine("commerce_sweeper"), autoflush=False)


def _no_server_error(results):
    bad = [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
           if not hasattr(r, "status_code") or r.status_code >= 500]
    assert not bad, bad[:5]


def _codes(results):
    return sorted(getattr(r, "status_code", repr(r)) for r in results)


def _legacy_listing(client, w, *, price=10000, stock=5):
    return ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                          json={"title": f"Legacy {uuid.uuid4().hex[:6]}", "price_cents": price, "stock_qty": stock,
                                "pricing_mode": "fixed"}), 201)["id"]


def _open(client, who, listing):
    return ok(client.post(f"{API}/orders", json={"listing_id": listing},
                          headers={**auth(who), **idem(f"o-{uuid.uuid4().hex}")}), 201)["id"]


def _settle(client, who, order, key):
    return client.post(f"{API}/orders/{order}/settle", headers={**auth(who), **idem(key)})


def _state(it, order, listing):
    return {"status": scalar(it, "SELECT status FROM orders WHERE id = :o", o=order),
            "stock": scalar(it, "SELECT stock_qty FROM listings WHERE id = :l", l=listing),
            "receipts": scalar(it, "SELECT count(*) FROM receipts WHERE order_id = :o", o=order),
            "ledger": [r[0] for r in rows(it, "SELECT delta FROM inventory_ledger WHERE reference_id = :o "
                                              "ORDER BY id", o=order)],
            "events": [r[0] for r in rows(it, "SELECT event_type FROM order_events WHERE order_id = :o ORDER BY seq",
                                          o=order)]}


class Rail:
    """A fake rail, idempotent on the order id as the contract demands (payment_rail.PaymentRail)."""

    def __init__(self, *, ok=True, raises=0, delay=0.0, during=None):
        self.ok, self.raises, self.delay, self.during = ok, raises, delay, during
        self.lock = threading.Lock()
        self.calls, self.charged, self.commissions = [], {}, {}

    def record_obligation(self, *, order_id, locked_price_cents, seller_id):
        with self.lock:
            self.calls.append(order_id)
            raising = self.raises > 0
            self.raises -= 1 if raising else 0
        if self.during:
            self.during(order_id)
        if self.delay:
            time.sleep(self.delay)
        if raising:
            raise TimeoutError("the rail did not answer")
        with self.lock:
            self.charged.setdefault(order_id, []).append(locked_price_cents)
        return payment_rail.RailResult(ok=self.ok, ref=f"fake-obl-{order_id}")

    def collect_commission(self, *, order_id, commission_cents):
        with self.lock:
            self.commissions.setdefault(order_id, []).append(commission_cents)
        return payment_rail.RailResult(ok=True, ref=f"fake-com-{order_id}")


# ----------------------------- H17-B3: a settlement against the expiry of its lock -----------------------------

def test_h17_b3_a_settlement_and_the_expiry_of_its_lock_at_the_same_instant_have_one_outcome(it):
    w, outcomes = it.w, {"SETTLED": 0, "EXPIRED": 0}
    leads = (0.12, 0.08, 0.05, 0.03, 0.01)
    with serving(it, pool_size=6) as clients:
        setup, buyer_client = clients(), clients()
        listing = _legacy_listing(setup, w, stock=ROUNDS + 15)
        for round_no in range(max(10, ROUNDS)):
            who = f"hn-exp-{uuid.uuid4().hex[:8]}"
            order = _open(setup, who, listing)
            before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :l", l=listing)
            _exec(it, "UPDATE orders SET lock_expires_at = now() + interval '600 milliseconds' WHERE id = :o", o=order)
            deadline = time.monotonic() + 0.6
            lead = leads[round_no % len(leads)]

            def work(i):
                if i == 0:                                     # the buyer, a moment before the deadline
                    time.sleep(max(0.0, deadline - lead - time.monotonic()))
                    return _settle(buyer_client, who, order, f"s-{who}")
                expired = 0                                    # the sweeper, on its own role, from the deadline on
                time.sleep(max(0.0, deadline - 0.02 - time.monotonic()))
                with _sweeper(it) as sdb:
                    while time.monotonic() < deadline + 0.6:
                        expired += settlement.expire_stale(sdb)
                        sdb.rollback()
                return expired
            answer, expired = together(2, work)
            _no_server_error([answer])
            state = _state(it, order, listing)
            assert state["status"] in outcomes, state
            outcomes[state["status"]] += 1
            if state["status"] == "SETTLED":
                assert answer.status_code == 200 and answer.json()["status"] == "SETTLED", answer.text
                assert expired == 0 and state["stock"] == before - 1 and state["receipts"] == 1, (state, expired)
                assert state["events"] == ["open", "lock", "settle_record", "settle_ok"] and state["ledger"] == [-1]
            else:
                assert answer.status_code == 409, answer.text
                assert expired == 1 and state["stock"] == before and state["receipts"] == 0, (state, expired)
                assert state["events"] == ["open", "lock", "expire"] and state["ledger"] == []
    assert sum(outcomes.values()) == max(10, ROUNDS)
    print(f"H17-B3 outcomes over {sum(outcomes.values())} rounds: {outcomes}")


def test_h17_b3_a_settlement_that_decided_before_the_deadline_and_arrives_after_the_sweeper_takes_nothing(
        it, monkeypatch):
    w = it.w
    entered, release, real = threading.Event(), threading.Event(), settlement.commission_cents

    def gated(amount):                       # between the settlement's deadline check and its write of the order
        entered.set()
        release.wait(30)
        return real(amount)
    with serving(it, pool_size=4) as clients:
        setup, buyer_client = clients(), clients()
        listing = _legacy_listing(setup, w)
        who = f"hn-late-{uuid.uuid4().hex[:8]}"
        order = _open(setup, who, listing)
        _exec(it, "UPDATE orders SET lock_expires_at = now() + interval '700 milliseconds' WHERE id = :o", o=order)
        monkeypatch.setattr(settlement, "commission_cents", gated)
        answers = []
        thread = threading.Thread(target=lambda: answers.append(_settle(buyer_client, who, order, f"s-{who}")))
        thread.start()
        assert entered.wait(30), "the settlement never reached its write"
        time.sleep(0.9)                                        # the deadline passes while it is held there
        with _sweeper(it) as sdb:
            assert settlement.expire_stale(sdb) == 1
        release.set()
        thread.join(60)
        monkeypatch.setattr(settlement, "commission_cents", real)
        assert answers and answers[0].status_code == 409, answers and answers[0].text
        state = _state(it, order, listing)
        assert state == {"status": "EXPIRED", "stock": 5, "receipts": 0, "ledger": [],
                         "events": ["open", "lock", "expire"]}, state


def test_h17_b3_a_settlement_that_began_is_never_expired(it, monkeypatch):
    w = it.w
    at_rail, release = threading.Event(), threading.Event()

    def hold(_order):
        at_rail.set()
        release.wait(30)
    rail = Rail(during=hold)
    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
    with serving(it, pool_size=4) as clients:
        setup, buyer_client = clients(), clients()
        listing = _legacy_listing(setup, w)
        who = f"hn-begun-{uuid.uuid4().hex[:8]}"
        order = _open(setup, who, listing)
        _exec(it, "UPDATE orders SET lock_expires_at = now() + interval '900 milliseconds' WHERE id = :o", o=order)
        answers = []
        thread = threading.Thread(target=lambda: answers.append(_settle(buyer_client, who, order, f"s-{who}")))
        thread.start()
        assert at_rail.wait(30)
        time.sleep(1.1)                                        # the deadline passes while the rail is asked
        assert scalar(it, "SELECT status FROM orders WHERE id = :o", o=order) == "SETTLING"
        with _sweeper(it) as sdb:
            assert settlement.expire_stale(sdb) == 0
            assert sdb.execute(text("SELECT count(*) FROM orders WHERE id = :o"), {"o": order}).scalar() == 0
        release.set()
        thread.join(60)
        assert answers and answers[0].status_code == 200 and answers[0].json()["status"] == "SETTLED"
        state = _state(it, order, listing)
        assert state["status"] == "SETTLED" and state["stock"] == 4 and state["receipts"] == 1, state


def test_h17_b3_the_sweeper_role_expires_a_lock_past_its_time_and_nothing_else(it):
    w = it.w
    with serving(it) as clients:
        setup = clients()
        listing = _legacy_listing(setup, w)
        inside = _open(setup, f"hn-in-{uuid.uuid4().hex[:8]}", listing)
        past = _open(setup, f"hn-past-{uuid.uuid4().hex[:8]}", listing)
    _exec(it, "UPDATE orders SET lock_expires_at = now() - interval '5 seconds' WHERE id = :o", o=past)
    with it.engine("commerce_sweeper").connect() as c:
        with c.begin() as tx:
            seen = {r[0] for r in c.execute(text("SELECT id FROM orders WHERE status = 'PRICE_LOCKED'"))}
            assert past in seen and inside not in seen                 # a lock inside its time is no row of the role
            assert c.execute(text("UPDATE orders SET status = 'EXPIRED', version = version + 1 WHERE id = :o"),
                             {"o": inside}).rowcount == 0
            assert c.execute(text("UPDATE orders SET status = 'EXPIRED', version = version + 1 WHERE id = :o"),
                             {"o": past}).rowcount == 1
            tx.rollback()
        for stmt in ("UPDATE orders SET status = 'CANCELLED' WHERE id = :o",           # only → EXPIRED
                     "UPDATE orders SET status = 'SETTLED' WHERE id = :o",
                     "UPDATE orders SET lock_expires_at = now() + interval '1 day' WHERE id = :o"):
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    c.execute(text(stmt), {"o": past})
            assert exc.value.orig.pgcode == "42501", stmt
        with c.begin() as tx:                                          # nothing of the settlement is in its reach
            assert c.execute(text("UPDATE listings SET stock_qty = stock_qty + 1 WHERE id = :l"),
                             {"l": listing}).rowcount == 0
            assert c.execute(text("SELECT count(*) FROM receipts")).scalar() == 0
            tx.rollback()
    assert scalar(it, "SELECT status FROM orders WHERE id = :o", o=past) == "PRICE_LOCKED"


# ----------------------------- H17-B4: the rail outside the transaction -----------------------------

def test_h17_b4_no_transaction_is_open_and_no_row_is_locked_while_the_rail_is_called(it, monkeypatch):
    w, seen = it.w, {}
    with serving(it, pool_size=3) as clients:
        setup = clients()
        listing = _legacy_listing(setup, w)
        who = f"hn-rail-{uuid.uuid4().hex[:8]}"
        order = _open(setup, who, listing)

        def probe(order_id):                  # from ANOTHER connection (the cluster's administrator), mid-call
            with it.engine(None).connect() as c:
                try:
                    c.execute(text("SELECT 1 FROM listings WHERE id = :l FOR UPDATE NOWAIT"), {"l": listing})
                    c.execute(text("SELECT 1 FROM orders WHERE id = :o FOR UPDATE NOWAIT"), {"o": order_id})
                    seen["locks"] = "free"
                except DBAPIError as exc:
                    seen["locks"] = exc.orig.pgcode
                c.rollback()
                seen["open"] = c.execute(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename = :r AND datname = current_database() "
                    "AND xact_start IS NOT NULL"), {"r": it.role("commerce_app")}).scalar()
                seen["status"] = c.execute(text("SELECT status FROM orders WHERE id = :o"), {"o": order_id}).scalar()
                c.rollback()
        rail = Rail(during=probe)
        monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
        answer = _settle(setup, who, order, f"s-{who}")
        assert answer.status_code == 200 and answer.json()["status"] == "SETTLED", answer.text
    assert seen == {"locks": "free", "open": 0, "status": "SETTLING"}, (
        f"while the rail was called: {seen} (55P03 = a row was locked; open = transactions of the runtime role)")
    assert rail.charged == {order: [10000]} and rail.commissions == {order: [300]}


def _race_settlement(it, clients, w, rail, *, stranded=False):
    setup = clients()
    thread_clients = [clients() for _ in range(12)]
    listing = _legacy_listing(setup, w, stock=ROUNDS + 5)
    for round_no in range(max(5, ROUNDS // 2)):
        who = f"hn-set-{uuid.uuid4().hex[:8]}"
        order = _open(setup, who, listing)
        before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :l", l=listing)
        buyer_key, seller_key = f"sb-{who}", f"ss-{who}"
        if stranded:                              # a request that died at the rail left the order in SETTLING
            rail.raises = 1
            assert _settle(setup, who, order, buyer_key).status_code == 503
            assert _state(it, order, listing)["status"] == "SETTLING"

        def work(i):
            if i < 8:                                  # the buyer's retries: ONE key
                return _settle(thread_clients[i], who, order, buyer_key)
            return _settle(thread_clients[i], w["owner"], order, seller_key)           # the seller, its own key
        results = together(12, work)
        _no_server_error(results)
        assert {r.status_code for r in results} <= {200, 409}, _codes(results)
        # every answer under the key whose request RECORDED the settlement is the order as recorded (H16-08);
        # the other key's requests completed nothing and are told so
        winners = results[:8] if any(r.status_code == 200 for r in results[:8]) else results[8:]
        assert [r.status_code for r in winners] == [200] * len(winners), _codes(results)
        yield order, listing, before, winners


def test_h17_b4_simultaneous_settlements_through_a_slow_rail_are_one_unit_one_receipt_one_charge(it, monkeypatch):
    rail = Rail(delay=0.05)
    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
    with serving(it, pool_size=14) as clients:
        for order, listing, before, winners in _race_settlement(it, clients, it.w, rail):
            assert {r.json()["status"] for r in winners} == {"SETTLED"}
            state = _state(it, order, listing)
            assert state == {"status": "SETTLED", "stock": before - 1, "receipts": 1, "ledger": [-1],
                             "events": ["open", "lock", "settle_record", "settle_ok"]}, state
            # asked more than once, perhaps — charged ONCE per reference
            assert len(set(rail.charged[order])) == 1 and len(set(rail.commissions[order])) == 1
            assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE order_id = :o AND scope LIKE "
                              "'settle:%'", o=order) == 1


def test_h17_b4_an_order_left_settling_is_completed_once_by_simultaneous_retries(it, monkeypatch):
    rail = Rail()
    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
    with serving(it, pool_size=14) as clients:
        for order, listing, before, winners in _race_settlement(it, clients, it.w, rail, stranded=True):
            assert {r.json()["status"] for r in winners} == {"SETTLED"}
            assert len(set(rail.charged[order])) == 1 and len(set(rail.commissions[order])) == 1
            state = _state(it, order, listing)
            assert state == {"status": "SETTLED", "stock": before - 1, "receipts": 1, "ledger": [-1],
                             "events": ["open", "lock", "settle_record", "settle_ok"]}, state


def test_h17_b4_simultaneous_settlements_through_a_failing_rail_return_the_unit_once(it, monkeypatch):
    rail = Rail(ok=False, delay=0.02)
    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
    with serving(it, pool_size=14) as clients:
        for order, listing, before, winners in _race_settlement(it, clients, it.w, rail):
            assert {r.json()["status"] for r in winners} == {"SETTLEMENT_FAILED"}
            state = _state(it, order, listing)
            assert state == {"status": "SETTLEMENT_FAILED", "stock": before, "receipts": 0, "ledger": [-1, 1],
                             "events": ["open", "lock", "settle_record", "settle_fail"]}, state
            assert order not in rail.commissions


# ----------------------------- H17-F1: one key, two different requests, at the same instant ------------------------

def test_h17_f1_one_key_sent_at_once_for_two_different_requests_applies_one_and_refuses_the_other(it):
    w, n = it.w, 8
    with serving(it, pool_size=10) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(n)]
        for round_no in range(max(5, ROUNDS // 2)):
            item = create_item(setup, w["manager"], w["a"], f"Two {uuid.uuid4().hex[:6]}", stock_qty=10)["id"]
            key = f"two-{uuid.uuid4().hex}"
            results = together(n, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/inventory/adjustments", headers={**auth(w["manager"]), **idem(key)},
                json={"listing_id": item, "delta": -1 if i % 2 == 0 else -2, "reason": "damaged"}))
            _no_server_error(results)
            stock = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=item)
            assert stock in (9, 8), stock
            applied, refused = (results[0::2], results[1::2]) if stock == 9 else (results[1::2], results[0::2])
            assert sorted(r.status_code for r in applied) == [200] * (n // 2 - 1) + [201], _codes(results)
            assert len({r.json()["entry"]["id"] for r in applied}) == 1
            assert [r.status_code for r in refused] == [409] * (n // 2), _codes(results)
            assert {r.json()["detail"]["code"] for r in refused} == {"idempotency-key-reused"}
            assert scalar(it, "SELECT count(*) FROM inventory_ledger WHERE listing_id = :i AND reason = 'damaged'",
                          i=item) == 1
            # a checkout: one key, two notes
            who = f"hn-two-{uuid.uuid4().hex[:8]}"
            basket_put(setup, who, w["a"], w["item"], 1)
            key = f"twoc-{uuid.uuid4().hex}"
            results = together(6, lambda i: thread_clients[i].post(
                f"{API}/shops/{w['a']}/basket/checkout", headers={**auth(who), **idem(key)},
                json={"fulfilment_method": "collection", "customer_note": "gate A" if i % 2 == 0 else "gate B"}))
            _no_server_error(results)
            placed = [r for r in results if r.status_code in (200, 201)]
            assert len(placed) == 3 and len({r.json()["id"] for r in placed}) == 1, _codes(results)
            assert len({r.json()["customer_note"] for r in placed}) == 1
            others = [r for r in results if r.status_code not in (200, 201)]
            assert {r.status_code for r in others} == {409}, _codes(results)
            assert {r.json()["detail"]["code"] for r in others} == {"idempotency-key-reused"}
            assert scalar(it, "SELECT count(*) FROM shop_orders WHERE buyer_uuid = :u", u=who) == 1


# ----------------------------- H17-F2: the sweeper and the keys -----------------------------

def _fin_key(it, clients, w):
    with authority():
        setup = clients()
        order = place(setup, w, customer=f"hn-fin-{uuid.uuid4().hex[:8]}", quantity=1)
        key = "h17-fin-" + uuid.uuid4().hex
        ok(setup.post(f"{API}/shops/{w['a']}/shop-orders/{order['id']}/payments/cash",
                      json={"amount_cents": order["total_cents"]}, headers={**auth(w["manager"]), **idem(key)}), 201)
    return key


def test_h17_f2_the_sweeper_role_deletes_expired_non_financial_keys_and_nothing_else(it):
    w = it.w
    with serving(it) as clients:
        setup = clients()
        fin = _fin_key(it, clients, w)
        old, live = f"old-{uuid.uuid4().hex}", f"live-{uuid.uuid4().hex}"
        for key in (old, live):
            ok(setup.post(f"{API}/shops/{w['a']}/inventory/adjustments", headers={**auth(w["manager"]), **idem(key)},
                          json={"listing_id": w["item"], "delta": 1, "reason": "received"}), 201)
    assert scalar(it, "SELECT expires_at FROM idempotency_keys WHERE idem_key = :k", k=fin) is None
    assert scalar(it, "SELECT expires_at > now() + interval '23 hours' FROM idempotency_keys WHERE idem_key = :k",
                  k=live) is True
    # a financial key cannot be given an expiry — by anyone
    with pytest.raises(DBAPIError) as exc:
        _exec(it, "UPDATE idempotency_keys SET expires_at = now() - interval '1 day' WHERE idem_key = :k", k=fin)
    assert exc.value.orig.pgcode == "23514", exc.value
    _exec(it, "UPDATE idempotency_keys SET created_at = now() - interval '400 days' WHERE idem_key = :k", k=fin)
    _exec(it, "UPDATE idempotency_keys SET expires_at = now() - interval '1 minute' WHERE idem_key = :k", k=old)
    expired_total = scalar(it, "SELECT count(*) FROM idempotency_keys WHERE expires_at <= now()")
    with it.engine("commerce_sweeper").connect() as c:
        with c.begin() as tx:
            seen = {r[0] for r in c.execute(text("SELECT idem_key FROM idempotency_keys"))}
            assert old in seen and live not in seen and fin not in seen and len(seen) == expired_total
            assert c.execute(text("DELETE FROM idempotency_keys")).rowcount == expired_total      # all it can reach
            tx.rollback()
        for stmt in ("INSERT INTO idempotency_keys (id, scope, idem_key, order_id, status_code) "
                     "VALUES ('x', 'shop-order:u:s', 'x', 'x', 201)",):
            with pytest.raises(DBAPIError) as exc:
                with c.begin():
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", stmt
        with c.begin() as tx:                                              # no UPDATE policy: no row
            assert c.execute(text("UPDATE idempotency_keys SET order_id = 'y'")).rowcount == 0
            tx.rollback()
    # the runtime role (a person) cannot delete a key at all — its own included
    with it.engine("commerce_app").connect() as c:
        with c.begin() as tx:
            from .operations_pg_support import establish
            establish(it, c, w["manager"])
            assert c.execute(text("DELETE FROM idempotency_keys")).rowcount == 0
            tx.rollback()
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key IN (:a, :b, :c)", a=old, b=live,
                  c=fin) == 3


def test_h17_f2_the_tick_on_its_own_role_expires_deletes_and_records_its_purpose(it):
    w = it.w
    with serving(it) as clients:
        setup = clients()
        listing = _legacy_listing(setup, w)
        order = _open(setup, f"hn-tick-{uuid.uuid4().hex[:8]}", listing)
        key = f"tick-{uuid.uuid4().hex}"
        ok(setup.post(f"{API}/shops/{w['a']}/inventory/adjustments", headers={**auth(w["manager"]), **idem(key)},
                      json={"listing_id": w["item"], "delta": 1, "reason": "received"}), 201)
    _exec(it, "UPDATE orders SET lock_expires_at = now() - interval '5 seconds' WHERE id = :o", o=order)
    _exec(it, "UPDATE idempotency_keys SET expires_at = now() - interval '1 minute' WHERE idem_key = :k", k=key)
    fin_before = scalar(it, "SELECT count(*) FROM idempotency_keys WHERE scope LIKE 'fin-%'")
    assert expiry_sweeper._tick() >= 1
    assert scalar(it, "SELECT status FROM orders WHERE id = :o", o=order) == "EXPIRED"
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key) == 0
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE expires_at <= now()") == 0
    assert scalar(it, "SELECT count(*) FROM idempotency_keys WHERE scope LIKE 'fin-%'") == fin_before
    for operation in ("orders.expire_stale", "idempotency_keys.purge_expired"):
        assert scalar(it, "SELECT count(*) FROM service_purpose_records WHERE purpose = 'sweeper' AND operation = :p "
                          "AND db_role = :r", p=operation, r=it.role("commerce_sweeper")) >= 1, operation
    assert expiry_sweeper._tick() == 0


# ----------------------------- H17-B1 / 03 / 08: the upgrade of a database with existing rows ----------------------

def test_h17_the_upgrade_of_a_database_with_existing_orders_and_keys_is_additive_backfilled_and_idempotent():
    from PE.commerce.core import rls
    from PE.commerce.core.database import create_tables
    from PE.ops.db import privileges as P
    db = build_database("h17u")
    try:
        with serving(db) as clients:
            setup = clients()
            w = build(setup, "hu")
            fin = _fin_key(db, clients, w)
            listing = _legacy_listing(setup, w)
            locked = _open(setup, "hu-buyer-1", listing)
            settled = _open(setup, "hu-buyer-2", listing)
            assert _settle(setup, "hu-buyer-2", settled, "hu-s").status_code == 200
        _exec(db, "UPDATE listings SET currency = 'USD' WHERE id = :l", l=w["item"])     # (no order on it: unused)
        with db.engine("owner").begin() as c:                  # … as the release before left it
            c.execute(text("ALTER TABLE orders DROP COLUMN lock_expires_at CASCADE"))
            c.execute(text("ALTER TABLE orders DROP COLUMN currency CASCADE"))
            c.execute(text("ALTER TABLE idempotency_keys DROP COLUMN expires_at CASCADE"))
            names = {r[0] for r in c.execute(text("SELECT polname FROM pg_policy"))}
            assert not names & {"pe_sweeper_locked_select", "pe_sweeper_locked_expire",
                                "pe_sweeper_expired_select", "pe_sweeper_expired_delete"}
        keys_before = scalar(db, "SELECT count(*) FROM idempotency_keys")
        orders_before = rows(db, "SELECT id, status, version, locked_price_cents FROM orders ORDER BY id")

        snapshots = []
        for run in (1, 2):                                                 # the upgrade, twice: idempotent
            create_tables(bind=db.engine("owner"), model=db.model)
            with db.engine("owner").begin() as c:
                P.apply_grants(c, db.model)
                assert P.audit(c, db.model) == [] and rls.findings(c) == [], run
            assert rows(db, "SELECT id, status, version, locked_price_cents FROM orders ORDER BY id") == orders_before
            assert scalar(db, "SELECT count(*) FROM idempotency_keys") == keys_before
            assert {r[0] for r in rows(db, "SELECT DISTINCT currency FROM orders")} == {"KES"}
            assert scalar(db, "SELECT lock_expires_at FROM orders WHERE id = :o", o=settled) is None
            assert scalar(db, "SELECT lock_expires_at BETWEEN now() + make_interval(secs => :t - 120) AND "
                              "now() + make_interval(secs => :t + 5) FROM orders WHERE id = :o",
                          t=settings.locked_ttl_seconds, o=locked) is True
            assert scalar(db, "SELECT expires_at FROM idempotency_keys WHERE idem_key = :k", k=fin) is None
            assert scalar(db, "SELECT count(*) FROM idempotency_keys WHERE scope NOT LIKE 'fin-%' AND "
                              "expires_at IS DISTINCT FROM created_at + make_interval(secs => :t)",
                          t=settings.idempotency_key_ttl_seconds) == 0
            assert scalar(db, "SELECT count(*) FROM idempotency_keys WHERE scope NOT LIKE 'fin-%'") > 0
            names = {r[0] for r in rows(db, "SELECT polname FROM pg_policy")}
            assert {"pe_sweeper_locked_select", "pe_sweeper_locked_expire", "pe_sweeper_expired_select",
                    "pe_sweeper_expired_delete", "pe_sweeper_expire", "pe_actor_select"} <= names
            assert scalar(db, "SELECT count(*) FROM pg_constraint WHERE conname = "
                              "'ck_idempotency_financial_no_expiry'") == 1
            assert {r[0] for r in rows(db, "SELECT indexname FROM pg_indexes WHERE indexname IN "
                                           "('ix_orders_lock_expires_at', 'ix_idempotency_keys_expires_at')")} == {
                "ix_orders_lock_expires_at", "ix_idempotency_keys_expires_at"}
            snapshots.append(rows(db, "SELECT id, currency, lock_expires_at FROM orders ORDER BY id")
                             + rows(db, "SELECT id, expires_at FROM idempotency_keys ORDER BY id"))
        assert snapshots[0] == snapshots[1]
        # the application runs on it: the order locked before the upgrade settles, in ITS currency
        with serving(db) as clients:
            answer = _settle(clients(), "hu-buyer-1", locked, "hu-s1")
            assert answer.status_code == 200 and answer.json()["status"] == "SETTLED", answer.text
        assert scalar(db, "SELECT currency FROM receipts WHERE order_id = :o", o=locked) == "KES"
    finally:
        drop_database(db)
