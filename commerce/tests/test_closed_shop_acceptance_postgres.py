"""Closed-shop acceptance (Owner instruction of 2026-12-20) — the races, on PostgreSQL, as production runs them.

A production-provisioned database (tests/operations_pg_support.py), the REAL application on the restricted runtime
role through one connection pool (each request its own session and verified principal), and the system cancellation
on the background-job role ``commerce_sweeper`` with ITS policies (core/rls_acceptance.py) — the role the worker and
the lazy path use. Threads are released at the same instant:

    accept at 4:59.999 vs the sweep at 5:00     exactly one outcome per order; the stock consistent with it
    decline vs the sweep                        exactly one outcome; no deadlock between the order and the stock rows
    six workers on one due order                one cancellation, one history row, one stock return, one notice
    lazy reads (buyer + shop) and a worker      the same: once
    the sweeper role reaches nothing else       a person can never cancel as the system; the role cannot move an
                                                order that needed no acceptance, nor accept one

After every race the balances are compared with the append-only ledger (``inventory.reconcile``).
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.database import utcnow
from PE.commerce.services import inventory
from PE.commerce.services import order_acceptance as oa

from .governance_support import API, auth, business, idem, member, shop
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import basket_put, create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, MANAGER = "csr-owner", "csr-manager"


@pytest.fixture(scope="module")
def it():
    db = build_database("csra")
    try:
        with serving(db) as clients:
            client = clients()
            db.business_id = business(client, OWNER, "Closed Race Traders")["business_id"]
            db.a = shop(client, OWNER, "Closed Branch", db.business_id, lat=-1.292, lng=36.8219)["id"]
            db.b = shop(client, OWNER, "Unset Branch", db.business_id, lat=-1.302, lng=36.8219)["id"]
            member(client, OWNER, db.business_id, MANAGER, "manager")
            tz = ZoneInfo(ok(client.get(f"{API}/shops/{db.a}/hours", headers=auth(OWNER)))["timezone"])
            today = utcnow().astimezone(tz).date()
            for d in (today - timedelta(days=1), today, today + timedelta(days=1)):
                ok(client.put(f"{API}/shops/{db.a}/hours/exceptions/{d.isoformat()}", json={"closed": True},
                              headers=auth(OWNER)))
            assert ok(client.get(f"{API}/shops/{db.a}/hours", headers=auth(OWNER)))["status"]["state"] == "closed"
            db.item = create_item(client, MANAGER, db.a, "Race rice", price_cents=10000, stock_qty=500)["id"]
            db.item_b = create_item(client, MANAGER, db.b, "Unset rice", price_cents=10000, stock_qty=50)["id"]
        tenancy.override_purpose_engines({"sweeper": db.engine("commerce_sweeper")})
        yield db
    finally:
        tenancy.override_purpose_engines({})
        oa.set_clock(None)
        drop_database(db)


def _place(client, who, shop_id, item, qty=2) -> dict:
    basket_put(client, who, shop_id, item, qty)
    r = client.post(f"{API}/shops/{shop_id}/basket/checkout", json={"fulfilment_method": "collection"},
                    headers={**auth(who), **idem("k-" + uuid.uuid4().hex)})
    assert r.status_code == 201, r.text
    return r.json()


def _deadline(it, order_id):
    from datetime import timezone
    value = scalar(it, "SELECT acceptance_deadline FROM shop_orders WHERE id = :o", o=order_id)
    return value.astimezone(timezone.utc)


def _sweeper(it) -> Session:
    return Session(bind=it.engine("commerce_sweeper"), autoflush=False)


def _reconciled(it):
    with Session(bind=it.engine("owner")) as db:
        assert inventory.reconcile(db, it.a) == []


def _outcome(it, order_id):
    status, role = rows(it, "SELECT fulfilment_status, cancelled_role FROM shop_orders WHERE id = :o", o=order_id)[0]
    returned = scalar(it, "SELECT count(*) FROM inventory_ledger WHERE reference_id = :o AND reason = 'order_cancelled'",
                      o=order_id)
    events = scalar(it, "SELECT count(*) FROM shop_order_events WHERE order_id = :o AND event = 'cancelled'", o=order_id)
    notices = scalar(it, "SELECT count(*) FROM shop_order_notices WHERE shop_order_id = :o AND kind <> 'awaiting'",
                     o=order_id)
    return status, role, returned, events, notices


def _evidence(name, payload):
    root = os.environ.get("PE_EVIDENCE_DIR")
    if root:
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, f"closed-shop-race-{name}.json"), "w") as fh:
            json.dump(payload, fh, indent=2, default=str)


def test_accept_at_4_59_against_the_sweep_at_5_00_has_exactly_one_outcome(it):
    rounds, seen = 8, {"accepted": 0, "expired": 0}
    try:
        with serving(it, pool_size=6) as clients:
            setup = clients()
            for i in range(rounds):
                before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item)
                order = _place(setup, f"csr-buyer-{uuid.uuid4().hex[:6]}", it.a, it.item)
                assert order["acceptance"]["state"] == "awaiting"
                deadline = _deadline(it, order["id"])
                oa.set_clock(lambda d=deadline: d - timedelta(milliseconds=1))       # the accept's clock: 4:59.999
                accept_client = clients()

                def work(n, order_id=order["id"], deadline=deadline, accept_client=accept_client):
                    if n == 0:
                        return accept_client.post(f"{API}/shops/{it.a}/shop-orders/{order_id}/fulfilment",
                                                  json={"to": "accepted"}, headers=auth(MANAGER))
                    with _sweeper(it) as sdb:
                        return oa.expire_order(sdb, order_id, deadline)              # the sweep's clock: 5:00.000
                accepted, cancelled = together(2, work)
                assert not isinstance(accepted, Exception) and not isinstance(cancelled, Exception), (accepted, cancelled)
                status, role, returned, events, notices = _outcome(it, order["id"])
                after = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item)
                if accepted.status_code == 200:
                    assert cancelled is False and status == "accepted" and role is None
                    assert (returned, events, notices) == (0, 0, 0) and after == before - 2
                    seen["accepted"] += 1
                else:
                    assert accepted.status_code == 409, accepted.text
                    assert cancelled is True and status == "cancelled" and role == "system"
                    assert (returned, events, notices) == (1, 1, 1) and after == before
                    seen["expired"] += 1
                oa.set_clock(None)
    finally:
        oa.set_clock(None)
    assert seen["accepted"] + seen["expired"] == rounds
    _reconciled(it)
    _evidence("accept-vs-sweep", {"rounds": rounds, **seen})


def test_a_decline_racing_the_sweep_has_one_outcome_and_never_deadlocks(it):
    rounds, seen = 6, {"declined": 0, "expired": 0}
    try:
        with serving(it, pool_size=6) as clients:
            setup = clients()
            for _ in range(rounds):
                before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item)
                order = _place(setup, f"csr-dbuyer-{uuid.uuid4().hex[:6]}", it.a, it.item, qty=3)
                deadline = _deadline(it, order["id"])
                oa.set_clock(lambda d=deadline: d - timedelta(milliseconds=1))
                decline_client = clients()

                def work(n, order_id=order["id"], deadline=deadline, c=decline_client):
                    if n == 0:
                        return c.post(f"{API}/shops/{it.a}/shop-orders/{order_id}/cancel",
                                      json={"reason": "Closed for stock-taking"}, headers=auth(MANAGER))
                    with _sweeper(it) as sdb:
                        return oa.expire_order(sdb, order_id, deadline)
                declined, cancelled = together(2, work)
                assert not isinstance(declined, Exception) and not isinstance(cancelled, Exception), (declined, cancelled)
                assert declined.status_code in (200, 409), declined.text            # never a 500 (a deadlock)
                status, role, returned, events, notices = _outcome(it, order["id"])
                assert status == "cancelled" and (returned, events, notices) == (1, 1, 1)
                assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item) == before
                if declined.status_code == 200:
                    assert cancelled is False and role == "manager"
                    seen["declined"] += 1
                else:
                    assert cancelled is True and role == "system"
                    seen["expired"] += 1
                oa.set_clock(None)
    finally:
        oa.set_clock(None)
    _reconciled(it)
    _evidence("decline-vs-sweep", {"rounds": rounds, **seen})


def test_six_workers_and_lazy_reads_on_one_due_order_cancel_it_once(it):
    with serving(it, pool_size=10) as clients:
        setup = clients()
        buyer = f"csr-lbuyer-{uuid.uuid4().hex[:6]}"
        before = scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item)
        order = _place(setup, buyer, it.a, it.item, qty=4)
        deadline = _deadline(it, order["id"])
        try:
            oa.set_clock(lambda: deadline + timedelta(seconds=1))
            readers = [clients() for _ in range(4)]

            def work(n):
                if n < 6:
                    with _sweeper(it) as sdb:
                        return oa.expire_order(sdb, order["id"], deadline + timedelta(seconds=1))
                c = readers[n - 6]
                if n % 2:
                    return c.get(f"{API}/me/shop-orders/{order['id']}", headers=auth(buyer))
                return c.get(f"{API}/shops/{it.a}/shop-orders", headers=auth(MANAGER))
            results = together(10, work)
        finally:
            oa.set_clock(None)
    assert not [r for r in results if isinstance(r, Exception)], results
    assert sum(1 for r in results[:6] if r is True) <= 1
    assert all(r.status_code == 200 for r in results[6:])
    status, role, returned, events, notices = _outcome(it, order["id"])
    assert (status, role, returned, events, notices) == ("cancelled", "system", 1, 1, 1)
    assert scalar(it, "SELECT stock_qty FROM listings WHERE id = :i", i=it.item) == before
    _reconciled(it)
    _evidence("many-cancellers", {"workers": 6, "readers": 4, "cancellations": events})


def test_the_worker_tick_on_its_own_role_and_the_purpose_record(it):
    with serving(it) as clients:
        order = _place(clients(), f"csr-wbuyer-{uuid.uuid4().hex[:6]}", it.a, it.item)
    deadline = _deadline(it, order["id"])
    from .test_closed_shop_acceptance import _FakeTransport
    fake = _FakeTransport()
    previous = oa.set_transport(fake)                       # no real delivery: a fake transport only
    try:
        oa.set_clock(lambda: deadline + timedelta(seconds=5))
        counts = oa._tick()
    finally:
        oa.set_clock(None)
        oa.set_transport(previous)
    assert counts.get("delivered", 0) >= 1 and any(e["notice"] == "expired" for e in fake.events), counts
    assert counts.get("expired", 0) >= 1, counts
    assert _outcome(it, order["id"])[:2] == ("cancelled", "system")
    assert scalar(it, "SELECT count(*) FROM service_purpose_records WHERE purpose = 'sweeper' "
                      "AND operation = 'shop_orders.order_acceptance' AND db_role = :r",
                  r=it.role("commerce_sweeper")) >= 1
    _reconciled(it)


def test_the_sweeper_role_cancels_only_what_the_rule_allows_and_no_person_cancels_as_the_system(it):
    with serving(it) as clients:
        c = clients()
        unset = _place(c, f"csr-ubuyer-{uuid.uuid4().hex[:6]}", it.b, it.item_b, qty=1)        # hours unknown
        waiting = _place(c, f"csr-pbuyer-{uuid.uuid4().hex[:6]}", it.a, it.item, qty=1)
    assert unset["acceptance"] is None and waiting["acceptance"]["state"] == "awaiting"
    far = utcnow() + timedelta(days=1)
    with _sweeper(it) as sdb:
        # an order that needed no acceptance is invisible to the role: nothing to cancel
        assert oa.expire_order(sdb, unset["id"], far) is False
        assert sdb.execute(text("SELECT count(*) FROM shop_orders WHERE id = :o"), {"o": unset["id"]}).scalar() == 0
        sdb.rollback()
        # the role cannot accept an order, nor write any other cancellation than the system's
        for stmt in ("UPDATE shop_orders SET fulfilment_status = 'accepted', version = version + 1 WHERE id = :o",
                     "UPDATE shop_orders SET fulfilment_status = 'cancelled', cancel_reason = 'x', cancelled_by = "
                     "'someone', cancelled_role = 'manager', cancelled_at = now(), version = version + 1 WHERE id = :o"):
            with pytest.raises(DBAPIError):
                sdb.execute(text(stmt), {"o": waiting["id"]})
                sdb.flush()
            sdb.rollback()
        # nor touch the stock of an item no system-cancelled order holds
        assert sdb.execute(text("UPDATE listings SET stock_qty = stock_qty + 100 WHERE id = :i"),
                           {"i": it.item_b}).rowcount == 0
        sdb.rollback()
    # a PERSON (the shop's manager, verified principal) can never record a cancellation as the system
    from .operations_pg_support import establish
    eng = it.engine("commerce_app")
    with eng.connect() as conn:
        trans = conn.begin()
        establish(it, conn, MANAGER)
        with pytest.raises(DBAPIError, match="only the system cancels"):
            conn.execute(text("UPDATE shop_orders SET fulfilment_status = 'cancelled', cancel_reason = 'x', "
                              "cancelled_by = 'system', cancelled_role = 'system', cancelled_at = now(), "
                              "version = version + 1 WHERE id = :o"), {"o": waiting["id"]})
        trans.rollback()
    assert _outcome(it, waiting["id"])[0] == "placed"
