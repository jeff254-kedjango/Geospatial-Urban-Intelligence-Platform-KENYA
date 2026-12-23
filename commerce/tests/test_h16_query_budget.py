"""Hardening round 2026-12-22 (H16) — what a request costs the database, pinned (SQLite and PostgreSQL). Record:
docs/commerce/concurrency-and-load.md.

    H16-15  an order LIST costs the same number of statements whatever the page holds (it asked three more per order)
    H16-20  a checkout holds the row locks of the units it buys for as few statements as it can: the stock is moved
            LAST, and at most three statements per line run between the first unit's lock and the commit (it locked
            the units first and wrote the history, the notice, the basket and the idempotency row under them)
"""
import re

import pytest
from sqlalchemy import event

from PE.commerce.main import app

from .governance_support import API, auth
from .operations_support import (  # noqa: I001
    ops_client,
    basket_put, build_world, checkout, create_item, ok,
)

_CONTEXT = re.compile(r"pe_auth\.|set_config|SAVEPOINT|RELEASE|SHOW |SELECT 1$", re.I)


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    return build_world(client, "hq")


class Statements:
    """The statements the application sends while the block runs (the database context's own are left out)."""

    def __init__(self, db_session):
        self.bind, self.seen = db_session.get_bind(), []

    def _on(self, conn, cursor, statement, parameters, context, executemany):
        if not _CONTEXT.search(statement):
            self.seen.append(" ".join(statement.split()))

    def __enter__(self):
        event.listen(self.bind, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *exc):
        event.remove(self.bind, "before_cursor_execute", self._on)


def _orders(client, w, item, n):
    out = []
    for i in range(n):
        who = f"hq-buyer-{i}"
        basket_put(client, who, w["a"], item, 1)
        out.append(checkout(client, who, w["a"]).json()["id"])
    return out


def test_h16_15_an_order_list_costs_the_same_whatever_the_page_holds(client, world, db_session):
    w = world
    item = create_item(client, w["manager"], w["a"], "Soap", price_cents=5000, stock_qty=100)["id"]
    orders = _orders(client, w, item, 12)
    # some of every kind the list words differently: cancelled by the shop, by the customer, accepted
    ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{orders[0]}/cancel", json={"reason": "out of soap"},
                   headers=auth(w["manager"])))
    ok(client.post(f"{API}/me/shop-orders/{orders[1]}/cancel", json={"reason": "changed my mind"},
                   headers=auth("hq-buyer-1")))
    ok(client.post(f"{API}/shops/{w['a']}/shop-orders/{orders[2]}/fulfilment", json={"to": "accepted"},
                   headers=auth(w["manager"])))

    def cost(limit):
        with Statements(db_session) as s:
            page = ok(client.get(f"{API}/shops/{w['a']}/shop-orders", params={"limit": limit},
                                 headers=auth(w["manager"])))
        assert len(page["items"]) == limit
        return len(s.seen)
    small, large = cost(2), cost(12)
    assert large == small, f"2 orders: {small} statements; 12 orders: {large}"
    # the customer's list: one buyer with several orders
    for _ in range(5):
        basket_put(client, "hq-regular", w["a"], item, 1)
        checkout(client, "hq-regular", w["a"])

    def mine(limit):
        with Statements(db_session) as s:
            page = ok(client.get(f"{API}/me/shop-orders", params={"limit": limit}, headers=auth("hq-regular")))
        assert len(page["items"]) == limit
        return len(s.seen)
    assert mine(5) == mine(1)


def test_h16_20_a_checkout_moves_the_stock_last_and_holds_the_unit_locks_for_few_statements(client, world,
                                                                                            db_session):
    w = world
    items = [create_item(client, w["manager"], w["a"], f"Thing {i}", price_cents=1000 * (i + 1), stock_qty=10)["id"]
             for i in range(3)]
    for item in items:
        basket_put(client, w["customer"], w["a"], item, 2)
    with Statements(db_session) as s:
        order = checkout(client, w["customer"], w["a"]).json()
    assert order["line_count"] == 3
    moves = [i for i, st in enumerate(s.seen) if re.match(r"UPDATE listings SET stock_qty", st)]
    commits = [i for i, st in enumerate(s.seen) if st.upper().startswith("COMMIT")]
    assert len(moves) == 3, s.seen
    # everything of the order that is not stock was written BEFORE the first unit was locked …
    written_before = " | ".join(s.seen[:moves[0]])
    for table in ("shop_orders", "shop_order_lines", "shop_order_events", "idempotency_keys"):
        assert f"INSERT INTO {table}" in written_before, (table, s.seen)
    assert "UPDATE baskets" in written_before, s.seen
    # … and from the first unit's lock to the end of the transaction: the three moves and their ledger rows
    held = [st for st in s.seen[moves[0]:] if not st.upper().startswith(("COMMIT", "BEGIN"))]
    end = next((k for k, st in enumerate(held) if "FROM shop_orders" in st and st.upper().startswith("SELECT")),
               len(held))                                 # (the answer is read after the commit)
    under_lock = held[:end]
    assert len(under_lock) <= 3 * 3, under_lock
    assert sum(1 for st in under_lock if st.startswith("INSERT INTO inventory_ledger")) == 3, under_lock
    assert not [st for st in under_lock if st.startswith(("INSERT INTO shop_order", "UPDATE baskets",
                                                          "INSERT INTO idempotency_keys"))], under_lock
    del commits
