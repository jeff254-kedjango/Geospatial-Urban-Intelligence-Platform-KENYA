"""Hardening round 2026-12-22, pass 2 (H17-01, outbox-delivery) — the delivery dispatcher on PostgreSQL as production
provisions it (tests/operations_pg_support.py), every pass on the dispatcher's own restricted role
(``commerce_sweeper``), real threads. Record: docs/commerce/concurrency-and-load.md §7.

  * the cost of a pass does not depend on how many events were ever delivered: 50,000 delivered events (and their
    200,000 attempt rows) — an idle pass reads a handful of pages, and no statement of a pass scans the event or the
    attempt table sequentially (asserted on ``EXPLAIN (ANALYZE, BUFFERS)`` of the pass's own statements);
  * a poisoned event and 300 events in backoff at the head of the queue do not starve a new event: it is delivered
    on the next pass;
  * two — and four — dispatchers at once over 200 due events: each event is sent ONCE and has one recorded attempt;
  * a database error on one event's record does not end the pass;
  * the upgrade of a database that predates the work table backfills exactly the undelivered events;
  * the work table is bounded by the database: no role forges, moves or deletes the work of an undelivered event;
  * the order notices (services/order_acceptance.py) share the mechanism: the same starvation and the same
    parallel delivery, on real orders placed through the API while the shop is closed.

The 50,000 events are SYNTHETIC rows written by SQL with the owner's rights (no sale behind them); the consumer is
a fake with the contract of the real one. Nothing is sent anywhere.
"""
from __future__ import annotations

import json
import os
import re
import statistics
import threading
import time
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import rls, tenancy
from PE.commerce.core.config import settings
from PE.commerce.core.database import create_tables, utcnow
from PE.commerce.services import order_acceptance as oa
from PE.commerce.services import receipt_outbox
from PE.ops.db import privileges as P

from .governance_support import API, auth, business, idem, member, shop
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving, together
from .operations_support import basket_put, create_item, ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ROUNDS = int(os.environ.get("H16_ROUNDS", "20"))
DELIVERED = 50_000
RECIPIENT = "h17-synthetic-recipient"
BIG_TABLES = r"Seq Scan on (receipt_outbox|receipt_delivery_attempts)\b"


@pytest.fixture
def it():
    db = build_database("h17o")
    try:
        # the lazy cancellation of a request runs on the background-job credential, as in production
        tenancy.override_purpose_engines({"sweeper": db.engine("commerce_sweeper")})
        yield db
    finally:
        tenancy.override_purpose_engines({})
        drop_database(db)


def _own(it, sql: str, **params) -> int:
    """A statement with the OWNER's rights (seeding by SQL); the row count."""
    with it.engine("owner").begin() as c:
        return c.execute(text(sql), params).rowcount


def _has_work_table(it) -> bool:
    return bool(scalar(it, "SELECT to_regclass('receipt_outbox_due') IS NOT NULL"))


def _seed_events(it, tag: str, n: int, *, age: str = "0 seconds") -> None:
    """``n`` synthetic receipt events ``shop_order:<tag>-<i>``, the oldest ``age`` ago, one microsecond apart."""
    _own(it, """
        INSERT INTO receipt_outbox (id, event_type, receipt_kind, receipt_id, recipient_user_uuid, payload, created_at)
        SELECT 'shop_order:' || CAST(:tag AS text) || '-' || g, 'commerce.receipt.issued', 'shop_order',
               CAST(:tag AS text) || '-' || g, :who,
               json_build_object('event', 'commerce.receipt.issued',
                                 'event_id', 'shop_order:' || CAST(:tag AS text) || '-' || g,
                                 'receipt_kind', 'shop_order', 'receipt_id', CAST(:tag AS text) || '-' || g,
                                 'recipient_user_uuid', CAST(:who AS text), 'shop_name', 'Synthetic Shop',
                                 'issued_at', '2026-12-23T00:00:00+00:00', 'link', '/trade/orders/synthetic')::text,
               now() - CAST(:age AS interval) + g * interval '1 microsecond'
          FROM generate_series(1, :n) g""", tag=tag, who=RECIPIENT, n=n, age=age)


def _seed_attempt(it, tag: str, channels: list[tuple], *, attempt: int = 1, at: str = "0 seconds") -> None:
    """One attempt (its channel rows) for every event of ``tag``, ``at`` ago."""
    values = ", ".join(f"('{c}', '{s}', {('NULL' if f is None else repr(f))})" for c, s, f in channels)
    _own(it, f"""
        INSERT INTO receipt_delivery_attempts (id, outbox_id, attempt, channel, status, failure_code, attempted_at)
        SELECT gen_random_uuid()::text, o.id, :attempt, c.channel, c.status, c.failure_code,
               now() - CAST(:at AS interval)
          FROM receipt_outbox o CROSS JOIN (VALUES {values}) AS c(channel, status, failure_code)
         WHERE o.id LIKE :like""", attempt=attempt, at=at, like=f"shop_order:{tag}-%")  # nosec B608  # literals of this test


DELIVERED_CHANNELS = [("in_app", "delivered", None), ("push", "disabled", None), ("sms", "disabled", None),
                      ("whatsapp", "disabled", None)]


def _seed_delivered(it, tag: str, n: int) -> None:
    _seed_events(it, tag, n, age="30 days")
    _seed_attempt(it, tag, DELIVERED_CHANNELS, at="29 days")
    if _has_work_table(it):                               # their work is done: the dispatcher deleted the rows
        assert _own(it, "DELETE FROM receipt_outbox_due WHERE event_id LIKE :like", like=f"shop_order:{tag}-%") == n
    # what autovacuum does behind a dispatcher that has been running: the deleted work rows are reclaimed
    tables = ["receipt_outbox", "receipt_delivery_attempts"] + (["receipt_outbox_due"] if _has_work_table(it) else [])
    with it.engine("owner").connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        for table in tables:
            c.exec_driver_sql(f"VACUUM (ANALYZE) {table}")


def _seed_in_backoff(it, tag: str, n: int) -> None:
    """``n`` old events that failed once a moment ago (the backoff is an hour in these tests)."""
    _seed_events(it, tag, n, age="2 hours")
    _seed_attempt(it, tag, [("transport", "failed", "unreachable")])
    if _has_work_table(it):
        assert _own(it, "UPDATE receipt_outbox_due SET attempts = 1, next_attempt_at = now() + interval '1 hour' "
                        "WHERE event_id LIKE :like", like=f"shop_order:{tag}-%") == n


def _sweeper(it) -> Session:
    return Session(bind=it.engine("commerce_sweeper"), autoflush=False)


def _in_app(it, like: str) -> dict:
    """{event id: [(attempt, status) of its in_app rows]} — the truth, with the owner's rights."""
    out: dict = {}
    for eid, attempt, status in rows(it, "SELECT outbox_id, attempt, status FROM receipt_delivery_attempts "
                                         "WHERE channel = 'in_app' AND outbox_id LIKE :l ORDER BY 1, 2", l=like):
        out.setdefault(eid, []).append((int(attempt), status))
    return out


class Consumer:
    """The Weespas consumer's contract, thread-safe: ONE notification per event id, a repeat is ``duplicate``."""

    def __init__(self, *, fail: tuple = (), pause: float = 0.0):
        self.lock, self.seen, self.notifications = threading.Lock(), [], set()
        self.fail, self.pause = set(fail), pause

    def deliver(self, event):
        eid = event["event_id"]
        if self.pause:
            time.sleep(self.pause)
        with self.lock:
            self.seen.append(eid)
            if eid in self.fail:
                return receipt_outbox.DeliveryResult(False, failure_code="http-500")
            duplicate = eid in self.notifications
            self.notifications.add(eid)
        return receipt_outbox.DeliveryResult(True, channels=[
            ("in_app", "duplicate" if duplicate else "delivered", None), ("push", "disabled", None),
            ("sms", "disabled", None), ("whatsapp", "disabled", None)])


class Statements:
    """The statements a pass sends on the dispatcher's engine, to be explained afterwards."""

    def __init__(self, engine):
        self.engine, self.items = engine, []

    def __enter__(self):
        sa_event.listen(self.engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *_exc):
        sa_event.remove(self.engine, "before_cursor_execute", self._on)

    def _on(self, _conn, _cursor, statement, parameters, _context, executemany):
        if not executemany:
            self.items.append((statement, parameters))

    def explained(self) -> list[tuple[str, str, int]]:
        """[(statement, plan, shared buffers the statement touched)] of the reads and the work-table writes."""
        out = []
        with self.engine.connect() as c:
            for statement, parameters in self.items:
                head = statement.lstrip().split(None, 1)[0].upper()
                if head not in ("SELECT", "UPDATE", "DELETE") or not re.search(r"receipt_|shop_order_notice", statement):
                    continue
                tx = c.begin()
                try:
                    plan = "\n".join(r[0] for r in c.exec_driver_sql(
                        "EXPLAIN (ANALYZE, BUFFERS) " + statement, parameters))
                finally:
                    tx.rollback()
                first = re.search(r"Buffers: shared(?: hit=(\d+))?(?: read=(\d+))?", plan.split("Planning")[0])
                buffers = sum(int(g) for g in first.groups() if g) if first else 0
                out.append((statement, plan, buffers))
        return out


def _evidence(request, name: str, payload: dict) -> None:
    """Measurements go to the junit file (properties) and, when PE_EVIDENCE_DIR is set, to a file beside the log."""
    for key, value in payload.items():
        request.node.user_properties.append((f"{name}.{key}", value))
    root = os.environ.get("PE_EVIDENCE_DIR")
    if root:
        os.makedirs(root, exist_ok=True)
        mechanism = "work-table" if hasattr(receipt_outbox, "run_pass") else "scan"
        with open(os.path.join(root, f"h17-01-{name}-{mechanism}-{uuid.uuid4().hex[:6]}.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"mechanism": mechanism, **payload}, fh, indent=1, sort_keys=True, default=str)


def _timed(fn, repeats: int = 5) -> tuple[float, list]:
    """(median milliseconds, results) of ``repeats`` calls."""
    times, results = [], []
    for _ in range(repeats):
        started = time.perf_counter()
        results.append(fn())
        times.append((time.perf_counter() - started) * 1000)
    return round(statistics.median(times), 2), results


# ----------------------------- 50,000 delivered events, a poisoned head, a new event -----------------------------

def test_h17_01_a_pass_costs_the_same_whatever_was_delivered_and_a_new_event_is_never_starved(it, monkeypatch,
                                                                                               request):
    monkeypatch.setattr(settings, "receipt_outbox_backoff_seconds", 3600)
    monkeypatch.setattr(settings, "receipt_outbox_backoff_max_seconds", 3600)
    _seed_delivered(it, "done", DELIVERED)
    assert scalar(it, "SELECT count(*) FROM receipt_outbox") == DELIVERED
    assert scalar(it, "SELECT count(*) FROM receipt_delivery_attempts") == 4 * DELIVERED
    engine = it.engine("commerce_sweeper")
    consumer = Consumer()

    # (1) an idle pass: everything is delivered, nothing is due
    with _sweeper(it) as sdb:
        idle_ms, idle = _timed(lambda: receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow()))
        assert all(c["due"] == 0 for c in idle) and consumer.seen == []
        with Statements(engine) as st:
            receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow())
    idle_plans = st.explained()
    assert idle_plans, "the pass sent no statement that reads the queue"
    idle_buffers = sum(b for _s, _p, b in idle_plans)

    # (2) the head of the queue: one poisoned event (it fails every time) and 300 events in backoff — then ONE new event
    _seed_events(it, "poison", 1, age="3 hours")
    _seed_in_backoff(it, "wait", 300)
    _seed_events(it, "new", 1)
    poisoned, new = "shop_order:poison-1", "shop_order:new-1"
    consumer = Consumer(fail=(poisoned,))
    with _sweeper(it) as sdb:
        with Statements(engine) as st:
            started = time.perf_counter()
            counts = receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow())
            busy_ms = round((time.perf_counter() - started) * 1000, 2)
    busy_plans = st.explained()
    _evidence(request, "pass-latency", {
        "delivered_events": DELIVERED, "attempt_rows": 4 * DELIVERED, "idle_pass_ms_median_of_5": idle_ms,
        "idle_pass_shared_buffers": idle_buffers, "pass_with_poisoned_head_ms": busy_ms, "counts": counts,
        "idle_plans": [p for _s, p, _b in idle_plans], "busy_plans": [p for _s, p, _b in busy_plans]})
    print(f"H17-01 idle pass over {DELIVERED} delivered events: {idle_ms} ms (median of 5), "
          f"{idle_buffers} shared buffers; pass with the poisoned head: {busy_ms} ms; counts {counts}")

    # the new event is delivered on THIS pass — it was starved by the 200 oldest undelivered rows
    assert new in consumer.notifications, f"the new event was not delivered: {counts}, sent {consumer.seen[:5]}"
    assert _in_app(it, "shop_order:new-%") == {new: [(1, "delivered")]}
    assert counts["delivered"] == 1 and consumer.seen.count(new) == 1
    # the poisoned one was tried (a recorded failed attempt) and none of the 300 in backoff was sent
    assert consumer.seen.count(poisoned) == 1 and not [e for e in consumer.seen if e.startswith("shop_order:wait-")]
    assert rows(it, "SELECT attempt, channel, status, failure_code FROM receipt_delivery_attempts "
                    "WHERE outbox_id = :e", e=poisoned) == [(1, "transport", "failed", "http-500")]
    with _sweeper(it) as sdb:                             # … and it is in backoff now: the next pass is idle
        assert receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow())["due"] == 0

    # the plans: no statement of a pass scans the event table or the attempt table sequentially …
    for statement, plan, _buffers in idle_plans + busy_plans:
        assert not re.search(BIG_TABLES, plan), f"{statement}\n{plan}"
    # … and an idle pass touches a handful of pages, not one per delivered event (it was > 100,000)
    assert idle_buffers < 200, f"an idle pass touched {idle_buffers} shared buffers:\n" + "\n\n".join(
        p for _s, p, _b in idle_plans)


# ----------------------------- two (and four) dispatchers at once -----------------------------

@pytest.mark.parametrize("dispatchers", [2, 4])
def test_h17_01_dispatchers_at_once_send_each_event_once_and_record_one_attempt(it, dispatchers, request):
    """200 due events, ``dispatchers`` passes looping at the same instant, each on its own session of the
    dispatcher's role. Every event: sent ONCE (the consumer saw its id once), one in_app row, ``delivered``.
    (Before: the dispatchers could only exclude each other; two passes that did overlap sent every event twice.)"""
    for round_no in range(max(2, ROUNDS // 10)):
        tag = f"par{round_no}"
        _seed_events(it, tag, 200, age="10 minutes")
        like = f"shop_order:{tag}-%"
        consumer = Consumer(pause=0.002)

        def work(_i):
            totals = {"due": 0, "delivered": 0, "passes": 0}
            with _sweeper(it) as sdb:
                while True:
                    counts = receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow(), limit=25)
                    totals["passes"] += 1
                    if not counts["due"]:
                        return totals
                    totals["due"] += counts["due"]
                    totals["delivered"] += counts["delivered"]
        results = together(dispatchers, work)
        assert not [r for r in results if isinstance(r, Exception)], results
        seen = [e for e in consumer.seen if e.startswith(f"shop_order:{tag}-")]
        assert len(set(seen)) == 200, f"round {round_no}: {len(set(seen))} of 200 events were sent"
        assert len(seen) == 200, f"round {round_no}: {len(seen) - 200} event(s) were sent twice"
        in_app = _in_app(it, like)
        assert len(in_app) == 200 and all(v == [(1, "delivered")] for v in in_app.values()), \
            {k: v for k, v in in_app.items() if v != [(1, "delivered")]}
        assert sum(r["delivered"] for r in results) == 200
        assert scalar(it, "SELECT count(*) FROM receipt_delivery_attempts WHERE outbox_id LIKE :l", l=like) == 800
        assert scalar(it, "SELECT count(*) FROM receipt_outbox_due WHERE event_id LIKE :l", l=like) == 0
        # in parallel: more than one dispatcher delivered
        assert sum(1 for r in results if r["delivered"]) >= 2, results
        _evidence(request, f"parallel-{dispatchers}-round-{round_no}", {
            "dispatchers": dispatchers, "events": 200, "sends": len(seen),
            "delivered_per_dispatcher": [r["delivered"] for r in results]})


# ----------------------------- one event's database error is that event's -----------------------------

def test_h17_01_a_database_error_on_one_event_does_not_end_the_pass(it, monkeypatch):
    """The oldest event's failure code is longer than its column (a transport that does not go through
    ``parse_answer``): PostgreSQL refuses the row (22001 — not an integrity error). Before: the exception left the
    pass and no later event was served, on every tick. The second event's answer names an unknown channel (CHECK):
    it was read as "another dispatcher recorded it" and nothing was recorded. Both are ONE failed attempt now, and
    the third event is delivered in the same pass."""
    monkeypatch.setattr(settings, "receipt_outbox_backoff_seconds", 3600)
    monkeypatch.setattr(settings, "receipt_outbox_backoff_max_seconds", 3600)
    _seed_events(it, "err", 3, age="5 minutes")
    long_code, odd_channel, clean = (f"shop_order:err-{n}" for n in (1, 2, 3))
    inbox = Consumer()

    class Faulty:
        def deliver(self, event):
            eid = event["event_id"]
            if eid == long_code:
                inbox.seen.append(eid)
                return receipt_outbox.DeliveryResult(False, failure_code="x" * 100)
            if eid == odd_channel:
                inbox.seen.append(eid)
                return receipt_outbox.DeliveryResult(True, channels=[("in_app", "delivered", None),
                                                                     ("carrier-pigeon", "delivered", None)])
            return inbox.deliver(event)

    now = utcnow()
    with _sweeper(it) as sdb:
        counts = receipt_outbox.dispatch_once(sdb, transport=Faulty(), now=now)
        assert (counts["due"], counts["delivered"], counts["failed_attempts"]) == (3, 1, 2), counts
        assert _in_app(it, "shop_order:err-%") == {clean: [(1, "delivered")]}
        recorded = rows(it, "SELECT outbox_id, attempt, channel, status, failure_code FROM receipt_delivery_attempts "
                            "WHERE outbox_id IN (:a, :b) ORDER BY 1", a=long_code, b=odd_channel)
        assert recorded == [(long_code, 1, "transport", "failed", "x" * 60),
                            (odd_channel, 1, "transport", "failed", "record-error")]
        # both are counted and backed off: the same instant sends nothing again
        assert receipt_outbox.dispatch_once(sdb, transport=Faulty(), now=now)["due"] == 0
    assert inbox.seen.count(long_code) == 1 and inbox.seen.count(odd_channel) == 1


# ----------------------------- the upgrade path, and what the database allows on the work table -----------------------------

def test_h17_01_the_upgrade_backfills_the_undelivered_events_and_the_work_table_is_bounded(it, monkeypatch):
    bound = int(settings.receipt_outbox_max_attempts)
    # a database of the previous release: no work table, no enqueue trigger — with events in every state
    _own(it, "DROP TRIGGER IF EXISTS trg_receipt_outbox_due_enqueue ON receipt_outbox")
    _own(it, "DROP TABLE IF EXISTS receipt_outbox_due")
    _seed_events(it, "old-done", 40, age="2 days")
    _seed_attempt(it, "old-done", DELIVERED_CHANNELS, at="1 day")
    _seed_events(it, "old-never", 2, age="1 hour")
    _seed_events(it, "old-twice", 1, age="1 hour")
    for n in (1, 2):
        _seed_attempt(it, "old-twice", [("transport", "failed", "unreachable")], attempt=n, at="30 minutes")
    _seed_events(it, "old-spent", 1, age="1 hour")
    for n in range(1, bound + 1):
        _seed_attempt(it, "old-spent", [("transport", "failed", "unreachable")], attempt=n, at="30 minutes")
    assert scalar(it, "SELECT to_regclass('receipt_outbox_due')") is None

    owner = it.engine("owner")
    create_tables(bind=owner, model=it.model)              # THE UPGRADE: the migration path, as db_migrate runs it
    with owner.begin() as c:
        P.apply_grants(c, it.model)
    with it.engine(None).connect() as c:
        assert rls.findings(c) == [] and P.audit(c, it.model) == []
    for base in ("commerce_app", "commerce_sweeper"):
        with it.engine(base).connect() as c:
            assert P.runtime_self_check(c, append_only=it.model.append_only, guards=it.model.guards,
                                        migration_only=it.model.migration_only) == [], base
    work = {r[0]: (int(r[1]), r[2] is not None) for r in rows(
        it, "SELECT event_id, attempts, next_attempt_at FROM receipt_outbox_due")}
    assert work == {"shop_order:old-never-1": (0, True), "shop_order:old-never-2": (0, True),
                    "shop_order:old-twice-1": (2, True), "shop_order:old-spent-1": (bound, True)}
    create_tables(bind=owner, model=it.model)              # every later boot: nothing changes
    assert scalar(it, "SELECT count(*) FROM receipt_outbox_due") == 4

    _seed_events(it, "fresh", 1)                           # a new event: its work row comes from the trigger
    assert scalar(it, "SELECT attempts FROM receipt_outbox_due WHERE event_id = 'shop_order:fresh-1'") == 0

    # ---- what the database allows on the work table --------------------------------------------------------------
    def refused(base, sql, principal=None):
        with it.engine(base).connect() as c:
            tx = c.begin()
            try:
                if principal:
                    establish(it, c, principal)
                with pytest.raises(DBAPIError) as exc:
                    c.execute(text(sql))
                return exc.value.orig.pgcode
            finally:
                tx.rollback()

    forge = ("INSERT INTO receipt_outbox_due (event_id, next_attempt_at, attempts) "
             "VALUES ('shop_order:old-done-1', now(), 0)")
    # a person (the runtime role, a verified principal) cannot forge work, and reads none of it
    assert refused("commerce_app", forge, "h17-somebody") == "42501"
    with it.engine("commerce_app").connect() as c:
        with c.begin():
            establish(it, c, "h17-somebody")
            assert c.execute(text("SELECT count(*) FROM receipt_outbox_due")).scalar() == 0
            assert c.execute(text("UPDATE receipt_outbox_due SET next_attempt_at = NULL")).rowcount == 0
            assert c.execute(text("DELETE FROM receipt_outbox_due")).rowcount == 0
    # the dispatcher's role: no forged row, no row moved to another event, attempts never down, and the work of an
    # UNDELIVERED event is never deleted — by the owner either; TRUNCATE is refused
    assert refused("commerce_sweeper", forge) == "42501"
    assert refused("commerce_sweeper", "UPDATE receipt_outbox_due SET event_id = 'shop_order:old-done-2' "
                                       "WHERE event_id = 'shop_order:old-never-1'") == "42501"
    assert refused("commerce_sweeper", "UPDATE receipt_outbox_due SET attempts = attempts - 1 "
                                       "WHERE event_id = 'shop_order:old-twice-1'") == "42501"
    assert refused("commerce_sweeper", "DELETE FROM receipt_outbox_due "
                                       "WHERE event_id = 'shop_order:old-never-1'") == "42501"
    assert refused("owner", "DELETE FROM receipt_outbox_due WHERE event_id = 'shop_order:old-never-1'") == "42501"
    assert refused("owner", "TRUNCATE receipt_outbox_due") == "42501"
    assert refused("commerce_sweeper", "TRUNCATE receipt_outbox_due") == "42501"
    assert scalar(it, "SELECT count(*) FROM receipt_outbox_due") == 5

    # ---- the dispatcher after the upgrade: the bound holds, everything else is delivered -------------------------
    consumer = Consumer()
    with _sweeper(it) as sdb:
        counts = receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow())
    assert counts["delivered"] == 4 and counts["due"] == 4, counts
    assert sorted(consumer.seen) == ["shop_order:fresh-1", "shop_order:old-never-1", "shop_order:old-never-2",
                                     "shop_order:old-twice-1"]                # the exhausted one is NOT sent again
    assert _in_app(it, "shop_order:old-twice-%") == {"shop_order:old-twice-1": [(3, "delivered")]}
    assert rows(it, "SELECT event_id, attempts, next_attempt_at FROM receipt_outbox_due") == [
        ("shop_order:old-spent-1", bound, None)]                               # parked, kept for an operator
    with _sweeper(it) as sdb:
        assert receipt_outbox.backlog(sdb) == {"pending": 0, "delivered": 44, "failed": 1}
        assert receipt_outbox.dispatch_once(sdb, transport=consumer, now=utcnow() + timedelta(days=2))["due"] == 0


# ----------------------------- the order notices share the mechanism -----------------------------

OWNER, MANAGER = "h17n-owner", "h17n-manager"


def _closed_shop(it, client) -> None:
    it.business_id = business(client, OWNER, "H17 Closed Traders")["business_id"]
    it.a = shop(client, OWNER, "H17 Closed Branch", it.business_id, lat=-1.292, lng=36.8219)["id"]
    member(client, OWNER, it.business_id, MANAGER, "manager")
    tz = ZoneInfo(ok(client.get(f"{API}/shops/{it.a}/hours", headers=auth(OWNER)))["timezone"])
    today = utcnow().astimezone(tz).date()
    for d in (today - timedelta(days=1), today, today + timedelta(days=1)):
        ok(client.put(f"{API}/shops/{it.a}/hours/exceptions/{d.isoformat()}", json={"closed": True},
                      headers=auth(OWNER)))
    it.item = create_item(client, MANAGER, it.a, "H17 rice", price_cents=10000, stock_qty=900)["id"]


def _place(client, it) -> str:
    who = f"h17n-buyer-{uuid.uuid4().hex[:8]}"
    basket_put(client, who, it.a, it.item, 1)
    r = client.post(f"{API}/shops/{it.a}/basket/checkout", json={"fulfilment_method": "collection"},
                    headers={**auth(who), **idem("k-" + uuid.uuid4().hex)})
    assert r.status_code == 201, r.text
    return f"awaiting:{r.json()['id']}"


def test_h17_01_order_notices_are_not_starved_and_are_delivered_once_by_workers_in_parallel(it, monkeypatch,
                                                                                            request):
    """Real orders placed through the API while the shop is closed: each writes its ``awaiting`` notice (and, by
    the database, the notice's work row). Ten notices fail once and sit in their backoff; a new notice must be
    delivered by the next pass (batch of 2) — it was starved by the ``2 * 4`` oldest. Then every notice becomes due
    and three workers deliver at once: each notice is sent once and has one ``delivered`` in_app row."""
    monkeypatch.setattr(settings, "receipt_outbox_backoff_seconds", 3600)
    monkeypatch.setattr(settings, "receipt_outbox_backoff_max_seconds", 3600)
    with serving(it) as clients:
        client = clients()
        _closed_shop(it, client)
        old = [_place(client, it) for _ in range(10)]
        down = Consumer(fail=tuple(old))
        with _sweeper(it) as sdb:
            first = oa.dispatch_once(sdb, transport=down, at=utcnow(), limit=10)
        assert (first["due"], first["failed_attempts"]) == (10, 10), first
        new = _place(client, it)
        up = Consumer()
        with _sweeper(it) as sdb:
            counts = oa.dispatch_once(sdb, transport=up, at=utcnow(), limit=2)
        assert counts["delivered"] == 1 and up.seen == [new], f"the new notice was not delivered: {counts} {up.seen}"
        more = [_place(client, it) for _ in range(25)]

    everything = old + more
    consumer = Consumer(pause=0.002)
    later = utcnow() + timedelta(hours=2)                  # after every backoff

    def work(_i):
        delivered = 0
        with _sweeper(it) as sdb:
            while True:
                counts = oa.dispatch_once(sdb, transport=consumer, at=later, limit=5)
                if not counts["due"]:
                    return delivered
                delivered += counts["delivered"]
    results = together(3, work)
    assert not [r for r in results if isinstance(r, Exception)], results
    # (an order whose five minutes ran out meanwhile adds its own ``expired`` notice: not this test's subject)
    sent = [n for n in consumer.seen if n.startswith("awaiting:")]
    assert sorted(sent) == sorted(everything), "every pending notice is sent exactly once"
    assert sum(results) == len(consumer.seen) and sum(1 for r in results if r) >= 2, results
    delivered_rows = rows(it, "SELECT notice_id, count(*) FROM shop_order_notice_attempts WHERE channel = 'in_app' "
                              "AND status = 'delivered' AND notice_id LIKE 'awaiting:%' GROUP BY 1")
    assert sorted(delivered_rows) == sorted((n, 1) for n in everything + [new])
    assert scalar(it, "SELECT count(*) FROM shop_order_notice_due") == 0
    assert all(oa_state == "delivered" for oa_state in _notice_states(it, everything + [new]))
    _evidence(request, "order-notices", {"notices": len(everything) + 1, "workers": 3, "delivered_per_worker": results})


def _notice_states(it, notice_ids) -> list[str]:
    with _sweeper(it) as sdb:
        return [oa.notice_state(sdb, n) for n in notice_ids]
