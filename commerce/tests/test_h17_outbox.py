"""Hardening round 2026-12-22, pass 2 (H17-01, outbox-delivery) — the delivery dispatcher, at unit level, on SQLite and
PostgreSQL (the ``db_session`` of the suite). Record: docs/commerce/concurrency-and-load.md §7.

The dispatcher of the receipt outbox (services/receipt_outbox.py) used to walk the event table oldest-first and take
``limit * 4`` undelivered rows BEFORE applying the backoff, and it read every database refusal of an attempt's rows
as "another dispatcher recorded it". These tests state what must hold instead:

  * events in backoff (or failing for good) at the head of the queue never starve a newer event;
  * an attempt whose rows the database refuses is ONE recorded failed attempt — counted, backed off, bounded — and
    the pass goes on to the next event;
  * a dispatcher that dies between the send and the record loses nothing: the event is sent again (at least once)
    and the consumer's ``duplicate`` closes it — one inbox notification, one recorded attempt;
  * an event enqueued under a clock that runs ahead is due at once;
  * a database that predates the work table gets one work row per UNDELIVERED event when it is upgraded, with the
    attempts each already made — and none for a delivered event.

Synthetic events written straight into the outbox (no sale behind them); a fake consumer; nothing is sent anywhere.
"""
from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.commerce.core.config import settings
from PE.commerce.core.database import Base, utcnow
from PE.commerce.models.finance import ReceiptDeliveryAttempt, ReceiptOutbox
from PE.commerce.services import receipt_outbox

from .finance_support import FakeInbox

RECIPIENT = "h17-synthetic-recipient"


def _enqueue(db, n: int = 1, *, created_at=None, tag: str | None = None) -> list[str]:
    """``n`` synthetic receipt events, committed; their ids, oldest first."""
    tag = tag or uuid.uuid4().hex[:10]
    ids, base = [], created_at or utcnow()
    for i in range(n):
        receipt_id = f"{tag}-{i:04d}"
        eid = f"shop_order:{receipt_id}"
        payload = {"event": "commerce.receipt.issued", "event_id": eid, "receipt_kind": "shop_order",
                   "receipt_id": receipt_id, "recipient_user_uuid": RECIPIENT, "shop_name": "Synthetic Shop",
                   "issued_at": base.isoformat(), "link": "/trade/orders/synthetic"}
        db.add(ReceiptOutbox(id=eid, receipt_kind="shop_order", receipt_id=receipt_id, recipient_user_uuid=RECIPIENT,
                             payload=json.dumps(payload, sort_keys=True),
                             created_at=base + timedelta(microseconds=i)))
        ids.append(eid)
    db.commit()
    return ids


def _attempts(db, eid: str) -> list[tuple]:
    db.rollback()
    return sorted((int(a.attempt), a.channel, a.status, a.failure_code) for a in
                  db.query(ReceiptDeliveryAttempt).filter(ReceiptDeliveryAttempt.outbox_id == eid).all())


class Down:
    """A consumer nobody reaches."""

    def __init__(self):
        self.calls: list[str] = []

    def deliver(self, event):
        self.calls.append(event["event_id"])
        return receipt_outbox.DeliveryResult(False, failure_code="unreachable")


# ----------------------------- head-of-line blocking -----------------------------

def test_h17_01_events_in_backoff_at_the_head_never_starve_a_newer_event(db_session, monkeypatch):
    """Nine old events fail once and sit in their backoff. A new event is enqueued. The next pass (batch of 2) must
    deliver it: before, the pass took the ``2 * 4`` oldest undelivered rows, found all of them in backoff and did
    nothing — for as long as the backoff of the oldest lasted (up to an hour), for every newer event."""
    monkeypatch.setattr(settings, "receipt_outbox_backoff_seconds", 3600)
    monkeypatch.setattr(settings, "receipt_outbox_backoff_max_seconds", 3600)
    old = _enqueue(db_session, 9, created_at=utcnow() - timedelta(hours=2))
    t0 = utcnow()
    down = Down()
    first = receipt_outbox.dispatch_once(db_session, transport=down, now=t0, limit=9)
    assert (first["due"], first["failed_attempts"]) == (9, 9) and sorted(down.calls) == sorted(old)
    (new,) = _enqueue(db_session, 1)
    inbox = FakeInbox()
    counts = receipt_outbox.dispatch_once(db_session, transport=inbox, now=utcnow(), limit=2)
    assert counts["delivered"] == 1 and list(inbox.notifications) == [new], counts
    assert _attempts(db_session, new) == [(1, "in_app", "delivered", None), (1, "push", "disabled", None),
                                          (1, "sms", "disabled", None), (1, "whatsapp", "disabled", None)]
    # the old ones are still pending, each with its one failed attempt — and due again after their backoff
    assert all(_attempts(db_session, eid) == [(1, "transport", "failed", "unreachable")] for eid in old)
    assert receipt_outbox.dispatch_once(db_session, transport=inbox, now=utcnow(), limit=50)["due"] == 0
    later = receipt_outbox.dispatch_once(db_session, transport=inbox, now=utcnow() + timedelta(hours=2), limit=50)
    assert later["delivered"] == 9 and set(inbox.notifications) == {new, *old}
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": 10, "failed": 0}
    db_session.rollback()


def test_h17_01_an_event_that_always_fails_does_not_stop_the_events_behind_it(db_session, monkeypatch):
    """A poisoned event (its delivery fails every time) is the oldest of the queue: every pass still delivers what
    is behind it, and the poisoned one stops at its attempt bound — it is kept, ``failed``."""
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 3)
    (poisoned,) = _enqueue(db_session, 1, created_at=utcnow() - timedelta(hours=3))
    inbox = FakeInbox()

    class Poison:
        calls = 0

        def deliver(self, event):
            if event["event_id"] == poisoned:
                Poison.calls += 1
                return receipt_outbox.DeliveryResult(False, failure_code="http-500")
            return inbox.deliver(event)

    now, delivered = utcnow(), []
    for _ in range(6):                                     # six passes, each after every backoff has passed
        delivered += _enqueue(db_session, 2)
        now = max(now, utcnow())                           # (the events just written are due: never before them)
        counts = receipt_outbox.dispatch_once(db_session, transport=Poison(), now=now, limit=2)
        assert counts["delivered"] >= 1, counts            # never a pass spent on the poisoned event alone
        now += timedelta(seconds=4000)
    for _ in range(4):
        receipt_outbox.dispatch_once(db_session, transport=Poison(), now=now, limit=2)
        now += timedelta(seconds=4000)
    assert set(inbox.notifications) == set(delivered)
    assert Poison.calls == 3 and _attempts(db_session, poisoned) == [
        (n, "transport", "failed", "http-500") for n in (1, 2, 3)]
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": len(delivered), "failed": 1}
    assert db_session.query(ReceiptOutbox).filter(ReceiptOutbox.id == poisoned).count() == 1     # kept
    db_session.rollback()


# ----------------------------- one event's failure is that event's -----------------------------

def test_h17_01_rows_the_database_refuses_are_one_failed_attempt_and_the_pass_goes_on(db_session, monkeypatch):
    """A consumer's answer names a channel the schema does not know (a transport that does not go through
    ``parse_answer``). The database refuses the attempt's rows (CHECK). Before: that refusal was read as "another
    dispatcher recorded this attempt" — NOTHING was recorded, no attempt counted, no backoff: the event was sent
    again on every tick, for ever. Now it is one failed attempt (``record-error``), and the next event is served."""
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 3)
    bad, good = _enqueue(db_session, 2, created_at=utcnow() - timedelta(minutes=5))
    inbox = FakeInbox()

    class Odd:
        calls: list[str] = []

        def deliver(self, event):
            Odd.calls.append(event["event_id"])
            if event["event_id"] == bad:
                return receipt_outbox.DeliveryResult(True, channels=[("in_app", "delivered", None),
                                                                     ("carrier-pigeon", "delivered", None)])
            return inbox.deliver(event)

    now = utcnow()
    counts = receipt_outbox.dispatch_once(db_session, transport=Odd(), now=now)
    assert (counts["due"], counts["delivered"], counts["failed_attempts"]) == (2, 1, 1), counts
    assert list(inbox.notifications) == [good]
    assert _attempts(db_session, bad) == [(1, "transport", "failed", "record-error")]
    # counted and backed off: not sent again at the same instant …
    assert receipt_outbox.dispatch_once(db_session, transport=Odd(), now=now)["due"] == 0
    # … and bounded: three attempts, then it is left for an operator
    for _ in range(6):
        now += timedelta(seconds=4000)
        receipt_outbox.dispatch_once(db_session, transport=Odd(), now=now)
    assert Odd.calls.count(bad) == 3 and Odd.calls.count(good) == 1
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": 1, "failed": 1}
    db_session.rollback()


# ----------------------------- at least once: a crash between the send and the record -----------------------------

class _Died(BaseException):
    """The dispatcher process dying (not an error the pass could handle)."""


def test_h17_01_a_dispatcher_that_dies_between_send_and_record_loses_nothing(db_session):
    """The consumer filed the notification; the dispatcher died before it recorded the attempt. The event is sent
    again and the consumer's ``duplicate`` closes it: one notification, one recorded attempt, state delivered."""
    (eid,) = _enqueue(db_session, 1)
    inbox = FakeInbox()

    class DiesAfterDelivery:
        def deliver(self, event):
            inbox.deliver(event)
            raise _Died()

    now = utcnow()
    with pytest.raises(_Died):
        receipt_outbox.dispatch_once(db_session, transport=DiesAfterDelivery(), now=now)
    db_session.rollback()
    assert list(inbox.notifications) == [eid] and _attempts(db_session, eid) == []
    if hasattr(receipt_outbox, "lease"):
        # the dead dispatcher's claim holds the event for its lease: another dispatcher does not send it meanwhile
        assert receipt_outbox.dispatch_once(db_session, transport=inbox, now=now)["due"] == 0
        assert inbox.calls == 1
        after = now + receipt_outbox.lease(1) + timedelta(seconds=1)
    else:
        after = now + timedelta(hours=2)
    counts = receipt_outbox.dispatch_once(db_session, transport=inbox, now=after)
    assert counts["delivered"] == 1 and list(inbox.notifications) == [eid]
    assert [a[:3] for a in _attempts(db_session, eid) if a[1] == "in_app"] == [(1, "in_app", "duplicate")]
    assert receipt_outbox.backlog(db_session) == {"pending": 0, "delivered": 1, "failed": 0}
    assert receipt_outbox.dispatch_once(db_session, transport=inbox, now=after + timedelta(hours=5))["due"] == 0
    db_session.rollback()


def test_h17_01_an_event_written_under_a_clock_that_runs_ahead_is_due_at_once(db_session):
    """The writer's clock is five minutes ahead of the dispatcher's: the event is delivered on the next pass (a new
    event is due when it is written, whatever its own timestamp says)."""
    (eid,) = _enqueue(db_session, 1, created_at=utcnow() + timedelta(minutes=5))
    inbox = FakeInbox()
    assert receipt_outbox.dispatch_once(db_session, transport=inbox, now=utcnow())["delivered"] == 1
    assert list(inbox.notifications) == [eid]
    db_session.rollback()


# ----------------------------- the upgrade of a database that predates the work table (SQLite) -----------------------------

def test_h17_01_the_upgrade_gives_every_undelivered_event_its_work_row_sqlite():
    """A SQLite (development) database written by the previous release — events and attempts, no work table, no
    enqueue trigger — is upgraded by the step that creates the missing tables (core/database.py ``create_tables`` →
    ``create_all``): exactly the undelivered events get a work row, with the attempts they already made; a new event
    gets its row from the trigger; the dispatcher then delivers them. (PostgreSQL: tests/test_h17_outbox_postgres.py.)
    """
    import PE.commerce.models  # noqa: F401

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        with engine.begin() as c:                          # back to the previous release's shape
            for stmt in ("DROP TRIGGER IF EXISTS trg_receipt_outbox_due_enqueue",
                         "DROP TABLE IF EXISTS receipt_outbox_due",
                         "DROP TRIGGER IF EXISTS trg_shop_order_notices_due_enqueue",
                         "DROP TABLE IF EXISTS shop_order_notice_due"):
                c.exec_driver_sql(stmt)
        never, failed_twice, exhausted, delivered = _enqueue(db, 4, created_at=utcnow() - timedelta(hours=1))
        at = utcnow() - timedelta(minutes=30)
        for eid, n in ((failed_twice, 2), (exhausted, settings.receipt_outbox_max_attempts)):
            for attempt in range(1, n + 1):
                db.add(ReceiptDeliveryAttempt(outbox_id=eid, attempt=attempt, channel="transport", status="failed",
                                              failure_code="unreachable", attempted_at=at))
        db.add(ReceiptDeliveryAttempt(outbox_id=delivered, attempt=1, channel="in_app", status="delivered",
                                      attempted_at=at))
        db.commit()

        Base.metadata.create_all(engine)                   # THE UPGRADE (what create_tables runs first)
        with engine.connect() as c:
            work = {r[0]: int(r[1]) for r in c.execute(text("SELECT event_id, attempts FROM receipt_outbox_due"))}
        assert work == {never: 0, failed_twice: 2, exhausted: settings.receipt_outbox_max_attempts}
        Base.metadata.create_all(engine)                   # every later boot: nothing changes
        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM receipt_outbox_due")).scalar() == 3

        (new,) = _enqueue(db, 1)                           # the trigger: a new event has its work row
        inbox = FakeInbox()
        counts = receipt_outbox.dispatch_once(db, transport=inbox, now=utcnow())
        # the exhausted event is NOT sent again (its bound holds across the upgrade); the three others are delivered
        assert counts["delivered"] == 3 and set(inbox.notifications) == {never, failed_twice, new}, counts
        assert [a for a in _attempts(db, failed_twice) if a[1] == "in_app"] == [(3, "in_app", "delivered", None)]
        assert receipt_outbox.backlog(db) == {"pending": 0, "delivered": 4, "failed": 1}
        assert receipt_outbox.dispatch_once(db, transport=inbox, now=utcnow() + timedelta(days=1))["due"] == 0
    finally:
        db.close()
        engine.dispose()
