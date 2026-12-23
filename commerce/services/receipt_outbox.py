"""The receipt outbox (M10 / WP-C10, F-33, F-37; integration contract IC-6 ``commerce.receipt.issued``).

TRANSACTIONAL. ``enqueue_*`` adds ONE event row to the transaction that writes the receipt — for a shop order the
same transaction as its payment and settlement records (services/financial_records.py), for a legacy order the
settlement transaction (services/receipts.py). The sale, its receipt and the promise to tell the customer commit
together or not at all: there is no committed receipt without its event, and no event of a sale that rolled back.
The event id is derived from the receipt (``<kind>:<receipt id>``), so a receipt cannot have two events.

DELIVERY — at least once, made exactly-once by the consumer. A dispatcher (this module's loop: a standalone process,
like the expiry sweeper — no delivery depends on a browser session or on a staff action) hands each undelivered
event to Weespas, which OWNS the customer's inbox and the channel credentials: ``POST /internal/commerce/
receipt-issued``, authenticated service to service with Commerce's own secret (the existing X-Service-Secret
pattern of the session authority). Weespas files ONE inbox notification per event id — a repeated delivery is
answered ``duplicate`` and files nothing — runs whatever external channels are enabled, and answers with the status
of every channel. Commerce records them: one ``receipt_delivery_attempts`` row per channel per attempt, with a
failure code when it failed. An attempt that reached nobody is a ``transport`` row. Both tables are append-only: the
delivery state of an event is DERIVED (``state``), never a column somebody could set.

  delivered   an attempt reports the in-app channel ``delivered`` or ``duplicate`` — the durable receipt notice is in
              the customer's inbox. The event is done; external channels are never retried on their own.
  pending     not delivered, attempts left: retried after a backoff.
  failed      not delivered after ``receipt_outbox_max_attempts`` attempts: left for an operator (it is never
              deleted; ``python -m PE.commerce.services.receipt_outbox --status`` counts them).

OD-33 (OPEN: channel precedence, retry counts and windows, fallback, cost ceilings). In force: IN-APP ALWAYS, every
other channel OFF (they are Weespas's, disabled by configuration, and need the customer's recorded consent). The
retry bound and backoff here are ENGINEERING DEFAULTS (core/config.py) for the in-app channel only — not a channel
policy.

WHAT AN EVENT CARRIES: who the receipt is for, which receipt, the shop's name, when, and where the app opens it. NOT
the amount, the items or anything about the payment — a notification preview must not disclose them (AC-C10-5), and
what is not sent cannot leak.

Identity: the dispatcher is a cross-shop job. It runs on the background-job credential (purpose ``sweeper`` →
``commerce_sweeper``), whose policies let it read the outbox and append attempts — nothing else of these tables
(core/rls_financial.py) — and it records its purpose when it acted.

THE WORK (H17-01, 2026-12-23). What is left to do is ``receipt_outbox_due`` (models/finance.py): one small row per
event that still has work — written by the database with the event, claimed by a dispatcher with ``FOR UPDATE SKIP
LOCKED`` under a lease, deleted when the event reached the inbox, parked when its attempts are exhausted. A pass
costs the same however many events were ever delivered; events in backoff never hold up newer ones; any number of
dispatcher processes work in parallel; a database error on one event is that event's failed attempt. The mechanism
(``Queue`` / ``claim`` / ``run_pass`` below) is shared with the order notices (services/order_acceptance.py).
"""
from __future__ import annotations

import json
import logging
import signal
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional, Protocol

import httpx
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings
from PE.commerce.core.database import SessionLocal, utcnow  # noqa: F401  (SessionLocal: tenancy's dev fallback)
from PE.commerce.models.finance import (
    ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE, ATTEMPT_FAILED, ATTEMPT_STATUSES, CHANNEL_IN_APP, CHANNEL_TRANSPORT,
    CHANNELS, EVENT_RECEIPT_ISSUED, RECEIPT_KIND_ORDER, RECEIPT_KIND_SHOP_ORDER, ReceiptDeliveryAttempt,
    ReceiptOutbox, ReceiptOutboxDue,
)

logger = logging.getLogger(__name__)

STATE_PENDING, STATE_DELIVERED, STATE_FAILED = "pending", "delivered", "failed"
DONE = (ATTEMPT_DELIVERED, ATTEMPT_DUPLICATE)
CONSUMER_PATH = "/internal/commerce/receipt-issued"


def event_id(receipt_kind: str, receipt_id: str) -> str:
    return f"{receipt_kind}:{receipt_id}"


# ----------------------------- enqueue (in the receipt's transaction) -----------------------------

def _enqueue(db: Session, *, receipt_kind: str, receipt_id: str, recipient_user_uuid: str, shop_name: str,
             issued_at: datetime, link: str) -> ReceiptOutbox:
    eid = event_id(receipt_kind, receipt_id)
    existing = db.query(ReceiptOutbox).filter(ReceiptOutbox.id == eid).one_or_none()
    if existing is not None:
        return existing
    payload = {"event": EVENT_RECEIPT_ISSUED, "event_id": eid, "receipt_kind": receipt_kind,
               "receipt_id": receipt_id, "recipient_user_uuid": recipient_user_uuid,
               "shop_name": (shop_name or "")[:120], "issued_at": issued_at.isoformat(), "link": link}
    row = ReceiptOutbox(id=eid, event_type=EVENT_RECEIPT_ISSUED, receipt_kind=receipt_kind, receipt_id=receipt_id,
                        recipient_user_uuid=recipient_user_uuid, payload=json.dumps(payload, sort_keys=True),
                        created_at=utcnow())
    db.add(row)
    db.flush()
    return row


def enqueue_shop_receipt(db: Session, receipt) -> ReceiptOutbox:
    return _enqueue(db, receipt_kind=RECEIPT_KIND_SHOP_ORDER, receipt_id=str(receipt.id),
                    recipient_user_uuid=receipt.buyer_uuid, shop_name=receipt.shop_name,
                    issued_at=receipt.issued_at, link=f"/trade/orders/{receipt.shop_order_id}")


def enqueue_order_receipt(db: Session, receipt) -> ReceiptOutbox:
    """The receipt of a legacy single-listing order (models/receipt.py), from its settlement transaction."""
    from PE.commerce.models.seller import Seller
    name = db.query(Seller.display_name).filter(Seller.id == receipt.seller_id).scalar()
    return _enqueue(db, receipt_kind=RECEIPT_KIND_ORDER, receipt_id=str(receipt.id),
                    recipient_user_uuid=receipt.buyer_uuid, shop_name=name or "",
                    issued_at=receipt.issued_at or utcnow(), link="/trade")


# ----------------------------- the derived delivery state -----------------------------

def attempts_of(db: Session, outbox_id: str) -> list[ReceiptDeliveryAttempt]:
    return db.query(ReceiptDeliveryAttempt).filter(ReceiptDeliveryAttempt.outbox_id == outbox_id).order_by(
        ReceiptDeliveryAttempt.attempt, ReceiptDeliveryAttempt.channel).all()


def state(rows: list[ReceiptDeliveryAttempt], max_attempts: Optional[int] = None) -> str:
    if any(a.channel == CHANNEL_IN_APP and a.status in DONE for a in rows):
        return STATE_DELIVERED
    made = len({a.attempt for a in rows})
    return STATE_FAILED if made >= (max_attempts or settings.receipt_outbox_max_attempts) else STATE_PENDING


def status_of_receipt(db: Session, receipt_kind: str, receipt_id: str) -> Optional[dict]:
    """The delivery record of a receipt: its state, how many attempts, and every channel's latest status."""
    eid = event_id(receipt_kind, receipt_id)
    if db.query(ReceiptOutbox.id).filter(ReceiptOutbox.id == eid).first() is None:
        return None
    rows = attempts_of(db, eid)
    latest: dict[str, ReceiptDeliveryAttempt] = {}
    for a in rows:
        latest[a.channel] = a
    return {"event_id": eid, "state": state(rows), "attempts": len({a.attempt for a in rows}),
            "channels": [{"channel": a.channel, "status": a.status, "failure_code": a.failure_code,
                          "attempt": int(a.attempt), "at": a.attempted_at} for a in latest.values()]}


# ----------------------------- the transport (Commerce → Weespas) -----------------------------

@dataclass
class DeliveryResult:
    """What one delivery call came back with. ``ok`` False: nobody was reached (``failure_code`` says how)."""
    ok: bool
    channels: list = field(default_factory=list)          # [(channel, status, failure_code | None)]
    failure_code: Optional[str] = None


class Transport(Protocol):
    def deliver(self, event: dict) -> DeliveryResult: ...


def parse_answer(body) -> DeliveryResult:
    """The consumer's answer → DeliveryResult. Anything that is not the contract is a failed delivery."""
    try:
        channels = []
        for item in body["channels"]:
            channel, status = item["channel"], item["status"]
            if channel not in CHANNELS:
                return DeliveryResult(False, failure_code="answer-invalid")
            if status not in ATTEMPT_STATUSES:
                channel_status, code = ATTEMPT_FAILED, "status-unknown"
            else:
                channel_status = status
                code = (str(item.get("failure_code") or "failed")[:60]) if status == ATTEMPT_FAILED else None
            channels.append((channel, channel_status, code))
    except (KeyError, TypeError):
        return DeliveryResult(False, failure_code="answer-invalid")
    if not any(c == CHANNEL_IN_APP for c, _s, _f in channels):
        return DeliveryResult(False, failure_code="answer-invalid")
    return DeliveryResult(True, channels=channels)


class WeespasTransport:
    """POST the event to the Weespas consumer with Commerce's own service secret. Never raises.

    ``client``: the ``httpx.Client`` to send with (None: a one-off ``httpx.post``). The cross-service test
    (tests/test_receipt_integration_weespas.py) passes one whose transport is the REAL Weespas application in-process,
    behind a fault injector — the code path, the URL, the header and the answer handling are this class's own."""

    def __init__(self, client: Optional[httpx.Client] = None):
        self._client = client

    def deliver(self, event: dict) -> DeliveryResult:
        secret = settings.weespas_introspection_secret
        if not secret:
            return DeliveryResult(False, failure_code="not-configured")
        base = (settings.weespas_authority_url or settings.weespas_url or "").rstrip("/")
        post = self._client.post if self._client is not None else httpx.post
        try:
            r = post(base + CONSUMER_PATH, json=event, headers={"X-Service-Secret": secret},
                     timeout=settings.receipt_events_timeout_s)
        except httpx.TimeoutException:
            return DeliveryResult(False, failure_code="timeout")
        except httpx.HTTPError:
            return DeliveryResult(False, failure_code="unreachable")
        if r.status_code != 200:
            return DeliveryResult(False, failure_code=f"http-{r.status_code}")
        try:
            return parse_answer(r.json())
        except ValueError:
            return DeliveryResult(False, failure_code="answer-invalid")


_TRANSPORT: Optional[Transport] = None                    # tests install a fake; None = the Weespas transport


def get_transport() -> Transport:
    return _TRANSPORT if _TRANSPORT is not None else WeespasTransport()


def set_transport(transport: Optional[Transport]) -> Optional[Transport]:
    global _TRANSPORT
    previous, _TRANSPORT = _TRANSPORT, transport
    return previous


# ----------------------------- the dispatcher -----------------------------

def backoff(attempts_made: int) -> timedelta:
    """How long after attempt ``attempts_made`` the next one may run (engineering default: doubling, capped)."""
    seconds = settings.receipt_outbox_backoff_seconds * (2 ** max(0, attempts_made - 1))
    return timedelta(seconds=min(seconds, settings.receipt_outbox_backoff_max_seconds))


def _aware(value: datetime) -> datetime:
    from datetime import timezone
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


# The work of a delivery queue (H17-01, 2026-12-23). ONE mechanism for the receipt outbox and the order notices
# (services/order_acceptance.py builds its own ``Queue``): the event table and the attempt table stay APPEND-ONLY and
# the delivery state stays derived from the attempts; WHAT IS LEFT TO DO is the small mutable work table
# (models/finance.py ``ReceiptOutboxDue``: one row per event with work to do, written by the database with the event).
#
# What it replaced: a pass walked the whole event table oldest-first, evaluating a NOT EXISTS and two correlated
# sub-selects per row, and took ``limit * 4`` undelivered rows BEFORE it applied the backoff — so (1) every tick paid
# for every delivered event ever written, (2) ``limit * 4`` old events in backoff (or failing for good) at the head
# starved every newer event for up to the backoff cap, (3) a database error on one row ended the pass, and (4) two
# dispatchers could only exclude each other (a session advisory lock): no parallelism.
#
#   claim    one statement pair in ONE short transaction: the due rows in ``next_attempt_at`` order, ``FOR UPDATE SKIP
#            LOCKED`` (a second dispatcher takes the NEXT rows, it never waits and never takes the same), each given a
#            lease (``next_attempt_at`` = the lease's end, ``claim_token`` = this claim) — and COMMIT. No row lock and
#            no transaction is held while anything is sent.
#   send     outside any transaction.
#   settle   per event, in its OWN transaction: the attempt's rows are appended and the work row is deleted (the
#            event reached the inbox), or advanced to the end of its backoff with one more attempt, or parked
#            (``next_attempt_at`` NULL: the attempts are exhausted) — only if this claim still holds the row
#            (``claim_token``): a dispatcher that outlived its lease records nothing, the one that took over does. A
#            database error on one event is that event's failed attempt (``record-error``), never the end of the pass.
#   crash    between the send and the settlement: the lease lapses and the event is sent again — at least once, never
#            lost; the consumer answers ``duplicate`` (weespas/routers/internal_commerce.py: the notification's
#            primary key is derived from the event id).
# The unique index (event, attempt, channel) stays the last line of "one row per channel per attempt".

LEASE_MARGIN_SECONDS = 60          # on top of batch × the hard timeout of one delivery call (derivation: ``lease``)
RECORD_ERROR = "record-error"      # the failure code of an attempt whose own rows the database refused


@dataclass(frozen=True)
class Queue:
    """One delivery queue: its event, work and attempt tables and its bound."""
    name: str
    event: type                    # the event rows (``id``, ``payload``)
    work: type                     # the work table (``event_id``, ``next_attempt_at``, ``attempts``, ``claim_token``)
    attempt: type                  # the attempt rows
    fk: str                        # the attempt's column that names its event
    max_attempts: Callable[[], int]


@dataclass(frozen=True)
class Claim:
    event_id: str
    made: int                      # attempts recorded before this one
    token: str


def lease(batch: int) -> timedelta:
    """How long a claim holds its rows: the worst case of sending the whole batch one after the other (each call is
    cut at ``receipt_events_timeout_s``) plus a margin for recording. Derived, not a policy: it only bounds how long
    the events of a dispatcher that DIED wait for another one."""
    return timedelta(seconds=max(1, batch) * float(settings.receipt_events_timeout_s) + LEASE_MARGIN_SECONDS)


def claim(db: Session, queue: Queue, now: datetime, limit: int) -> list[Claim]:
    """Take up to ``limit`` due events for this dispatcher and commit: [(event id, attempts made, claim token)],
    in ``next_attempt_at`` order. Rows another dispatcher is claiming right now are skipped, not waited for."""
    W = queue.work
    rows = db.execute(select(W.event_id, W.attempts).where(W.next_attempt_at <= now)
                      .order_by(W.next_attempt_at, W.event_id).limit(limit)
                      .with_for_update(skip_locked=True)).all()
    if not rows:
        db.rollback()
        return []
    token = uuid.uuid4().hex
    db.execute(update(W).where(W.event_id.in_([r[0] for r in rows]))
               .values(next_attempt_at=now + lease(len(rows)), claim_token=token)
               .execution_options(synchronize_session=False))
    db.commit()
    return [Claim(event_id, int(made), token) for event_id, made in rows]


def _mine(queue: Queue, c: Claim) -> tuple:
    return (queue.work.event_id == c.event_id, queue.work.claim_token == c.token)


def _settle(db: Session, queue: Queue, c: Claim, rows: list, now: datetime) -> bool:
    """Append the rows of attempt ``c.made + 1`` and move the work row with them, in one transaction. False: this
    claim no longer holds the event (its lease lapsed and another dispatcher took it) — nothing was written."""
    W, n = queue.work, c.made + 1
    for channel, status, code in rows:
        db.add(queue.attempt(**{queue.fk: c.event_id}, attempt=n, channel=channel, status=status,
                             failure_code=(str(code)[:60] if code else None), attempted_at=now))
    db.flush()
    if reached(rows):
        moved = db.execute(delete(W).where(*_mine(queue, c)).execution_options(synchronize_session=False)).rowcount
    else:
        after = None if n >= queue.max_attempts() else now + backoff(n)
        moved = db.execute(update(W).where(*_mine(queue, c))
                           .values(attempts=n, next_attempt_at=after, claim_token=None)
                           .execution_options(synchronize_session=False)).rowcount
    if moved != 1:
        db.rollback()
        return False
    db.commit()
    return True


def _resync(db: Session, queue: Queue, c: Claim, now: datetime) -> None:
    """The attempt this claim was about to record exists already (the unique index refused it): the work row is
    behind the attempts — bring it back to what they say (delivered: done; else the attempts made, due now)."""
    A, W = queue.attempt, queue.work
    of_event = getattr(A, queue.fk) == c.event_id
    if db.query(A.id).filter(of_event, A.channel == CHANNEL_IN_APP, A.status.in_(DONE)).first() is not None:
        db.execute(delete(W).where(*_mine(queue, c)).execution_options(synchronize_session=False))
    else:
        made = int(db.query(func.max(A.attempt)).filter(of_event).scalar() or 0)
        db.execute(update(W).where(*_mine(queue, c))
                   .values(attempts=made, next_attempt_at=None if made >= queue.max_attempts() else now,
                           claim_token=None).execution_options(synchronize_session=False))
    db.commit()


def _record(db: Session, queue: Queue, c: Claim, rows: list, now: datetime) -> Optional[list]:
    """Record one attempt; returns the rows that were recorded, or None when nothing was (the claim was lost, or
    another dispatcher recorded this attempt first). Never raises for a database error on THIS event: the pass goes
    on (H17-01). Rows the database refuses (a channel or a status it does not know, a value too long) are recorded
    as ONE failed attempt — counted, backed off, bounded — instead of being sent again on every tick for ever."""
    try:
        return rows if _settle(db, queue, c, rows, now) else None
    except SQLAlchemyError as exc:
        db.rollback()
        first = exc
    try:
        A = queue.attempt
        if db.query(A.id).filter(getattr(A, queue.fk) == c.event_id, A.attempt == c.made + 1).first() is not None:
            _resync(db, queue, c, now)                    # another dispatcher recorded this attempt first
            return None
        db.rollback()
        logger.error("%s.record_error event=%s attempt=%d type=%s", queue.name, c.event_id, c.made + 1,
                     type(first).__name__)
        fallback = [(CHANNEL_TRANSPORT, ATTEMPT_FAILED, RECORD_ERROR)]
        return fallback if _settle(db, queue, c, fallback, now) else None
    except SQLAlchemyError as exc:                        # the database itself is failing: the lease will lapse
        db.rollback()
        logger.error("%s.record_failed event=%s type=%s", queue.name, c.event_id, type(exc).__name__)
        return None


def _park(db: Session, queue: Queue, c: Claim) -> None:
    """An event whose attempts are exhausted (an upgrade's backfill, a lowered bound): no further send."""
    try:
        db.execute(update(queue.work).where(*_mine(queue, c)).values(next_attempt_at=None, claim_token=None)
                   .execution_options(synchronize_session=False))
        db.commit()
    except SQLAlchemyError:
        db.rollback()


def run_pass(db: Session, queue: Queue, transport: Transport, now: datetime, limit: int) -> dict:
    """One pass of ``queue``: claim a batch, send each event, settle each on its own. Returns counts. Never raises
    for a delivery failure or for a database error on one event."""
    counts = {"due": 0, "delivered": 0, "failed_attempts": 0, "exhausted": 0}
    claims = claim(db, queue, now, limit)
    if not claims:
        return counts
    E = queue.event
    payloads = dict(db.execute(select(E.id, E.payload).where(E.id.in_([c.event_id for c in claims]))).all())
    db.rollback()                                         # nothing is held open while the events are sent
    started, held = time.monotonic(), lease(len(claims)).total_seconds() - LEASE_MARGIN_SECONDS / 2
    for c in claims:
        if c.made >= queue.max_attempts():
            _park(db, queue, c)
            continue
        if time.monotonic() - started > held:             # this claim's lease is about to lapse: the rest is
            break                                         # another dispatcher's (or the next pass's) — not sent twice
        counts["due"] += 1
        try:
            result = transport.deliver(json.loads(payloads[c.event_id]))
        except Exception as exc:                          # noqa: BLE001 - a transport must not kill the pass
            logger.error("%s.transport_error type=%s", queue.name, type(exc).__name__)
            result = DeliveryResult(False, failure_code="transport-error")
        recorded = _record(db, queue, c, attempt_rows(result), now)
        if recorded is None:
            continue
        if reached(recorded):
            counts["delivered"] += 1
        else:
            counts["failed_attempts"] += 1
            if c.made + 1 >= queue.max_attempts():
                counts["exhausted"] += 1
                logger.error("%s.exhausted event=%s attempts=%d", queue.name, c.event_id, c.made + 1)
    return counts


def attempt_rows(result: DeliveryResult) -> list:
    """The rows ONE attempt records: every channel of a clean answer, once — else the single ``transport`` failure.

    H16-16 (2026-12-22): an answer that names a channel TWICE is not the contract (``answer-invalid``). It was
    recorded as it came — two rows of one (event, attempt, channel) in one statement, which the unique index refuses;
    the dispatcher read that refusal as "another dispatcher recorded this attempt" and recorded NOTHING: the attempt
    count never rose, no backoff applied, and the event was re-sent on every tick, for ever. Now it is a failed
    attempt like any other: counted, backed off, bounded by the maximum."""
    if result.ok and len({channel for channel, _s, _f in result.channels}) == len(result.channels):
        return list(result.channels)
    code = result.failure_code or ("answer-invalid" if result.ok else "failed")
    return [(CHANNEL_TRANSPORT, ATTEMPT_FAILED, code)]


def reached(rows: list) -> bool:
    """Did this attempt reach the person's inbox (delivered now, or already there)?"""
    return any(channel == CHANNEL_IN_APP and status in DONE for channel, status, _f in rows)


RECEIPT_QUEUE = Queue(name="receipt_outbox", event=ReceiptOutbox, work=ReceiptOutboxDue,
                      attempt=ReceiptDeliveryAttempt, fk="outbox_id",
                      max_attempts=lambda: int(settings.receipt_outbox_max_attempts))


def dispatch_once(db: Session, *, transport: Optional[Transport] = None, now: Optional[datetime] = None,
                  limit: Optional[int] = None) -> dict:
    """One pass over the due events. Returns counts. Never raises for a delivery failure: it is a recorded attempt."""
    return run_pass(db, RECEIPT_QUEUE, transport or get_transport(), _aware(now or utcnow()),
                    limit or settings.receipt_outbox_batch)


def backlog(db: Session) -> dict:
    """{pending, delivered, failed} over every event (operator status)."""
    out = {STATE_PENDING: 0, STATE_DELIVERED: 0, STATE_FAILED: 0}
    for (eid,) in db.query(ReceiptOutbox.id).all():
        out[state(attempts_of(db, eid))] += 1
    return out


def _tick() -> dict:
    """One self-contained pass on the dispatcher's own session and database role. Errors are logged, never raised.
    Any number of dispatcher processes may tick at once (H17-01): each claims its own events (``claim``) — the
    session advisory lock that let only one of them work is gone."""
    try:
        with tenancy.purpose_session("sweeper", record=False) as db:
            try:
                counts = dispatch_once(db)
                if counts["due"]:
                    logger.info("receipt outbox: %s", counts)
                    if tenancy.purpose_of(db) == "sweeper":
                        tenancy.record_purpose(db, "sweeper", "receipt_outbox.dispatch", counts)
                return counts
            except Exception:                             # noqa: BLE001
                logger.exception("receipt outbox tick failed; will retry next interval")
                try:
                    db.rollback()
                except Exception:                         # noqa: BLE001  # pragma: no cover
                    logger.warning("receipt outbox: rollback after a failed tick failed", exc_info=True)
                return {}
    except tenancy.PurposeUnavailable as exc:
        logger.error("receipt outbox refused: %s", exc)
        return {}


def run_forever(interval_seconds: Optional[int] = None) -> None:        # pragma: no cover - process loop
    interval = interval_seconds or settings.receipt_outbox_interval_seconds
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    if not settings.receipt_outbox_enabled:
        logger.warning("receipt outbox dispatcher started but RECEIPT_OUTBOX_ENABLED is false — idling")
        stop.wait()
        return
    logger.info("receipt outbox dispatcher started (interval=%ds, max attempts=%d)", interval,
                settings.receipt_outbox_max_attempts)
    while not stop.is_set():
        _tick()
        stop.wait(interval)


def main(argv=None) -> int:                               # pragma: no cover - process entrypoint
    import argparse
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.services.receipt_outbox", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    ap.add_argument("--status", action="store_true", help="print the backlog counts, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.status:
        with tenancy.purpose_session("sweeper", record=False) as db:
            print(json.dumps(backlog(db)))
        return 0
    if a.once:
        print(json.dumps(_tick()))
        return 0
    run_forever()
    return 0


if __name__ == "__main__":                                # pragma: no cover
    import sys
    sys.exit(main())
