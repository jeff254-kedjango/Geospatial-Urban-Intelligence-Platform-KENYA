"""Closed-shop order acceptance (Owner instruction of 2026-12-20; the contract: docs/commerce/shop-operations.md §9.7).

THE RULE (the Owner's words): "Shops that are closed should not receive an order unless the owner accepts the order
within five minutes. If a shop is closed they have up to 5 minutes to accept an order before the order is
automatically cancelled. When an order is cancelled you must notify the buyer who made the order."

  * At checkout the SERVER evaluates the shop's opening hours at that instant (core/opening_hours.py,
    services/branches.py ``status_of`` — never the device clock). ``closed`` → the order is created AWAITING THE
    SHOP'S ACCEPTANCE: ``placed`` with ``acceptance_deadline = placed_at + closed_shop_acceptance_seconds`` (300 s, the
    Owner's value; core/config.py refuses another value in production). ``open`` → unchanged. ``unknown`` (a shop
    that never configured hours) → unchanged: the documented rule of §4.7 is that a shop without hours is NOT closed,
    and nothing here presents it as closed (§9.7 records the reasoning; a different treatment is the Owner's call).
  * The shop ACCEPTS with the existing fulfilment move ``placed → accepted`` (``sales.fulfilment.update``) — only
    while ``now < deadline``; it DECLINES with the existing cancellation (``sales.order.cancel``, a reason). No new
    permission exists. The customer may still withdraw its order while it waits (the existing customer cancel).
  * When the deadline passes without acceptance the SYSTEM cancels the order — reason ``EXPIRY_REASON``, attributed
    to ``system`` — returns the stock of every line with a compensating ``order_cancelled`` ledger row (exactly the
    existing cancellation's semantics; the basket stays checked out, as after every cancellation) and writes the
    buyer's notice, all in ONE transaction.

EXACTLY ONCE, RACE-SAFE. The cancellation is ONE conditional statement — ``UPDATE … WHERE id = :id AND
fulfilment_status = 'placed' AND acceptance_deadline <= :now`` — issued BEFORE anything else of the transaction; the
acceptance is the same kind of statement with ``acceptance_deadline > :now`` (services/shop_orders.py). On PostgreSQL
the first takes the row lock; the other waits, re-evaluates its condition against the committed row and updates
nothing — one wins, the loser is told (409 ``order-changed`` / ``acceptance-window-closed``) or skips. Two workers,
or a worker and a lazy read, racing to cancel the same order: the same statement — one row, once.

WHO CANCELS. The worker and the lazy path run on the background-job credential (purpose ``sweeper`` →
``commerce_sweeper``; no principal): its policies admit exactly the orders that required acceptance, their lines and
history, the stock of the items of the orders it cancelled and the notices (core/rls_acceptance.py); the database guard
refuses the system's cancellation to every person and every other move to the system. Production without that
credential: the worker refuses to run (core/tenancy.py) and a read still SHOWS the order as expired (``acceptance``
below is computed from the deadline and the server's clock) — it is never shown as waiting after its deadline.

LAZY ON READ. Every read and write of an order (the customer's and the shop's) first cancels, on that credential, the
visible orders of its scope whose deadline has passed — so nobody ever sees a stale "waiting" between two ticks, and
the rule holds with no worker running.

NOTICES. ``shop_order_notices`` (append-only, one per kind and order) — the shop's seller account is told an order
awaits its acceptance (written with the order, by the buyer's checkout); the buyer is told whenever an order it made
is cancelled by someone else: the shop declined it while it awaited acceptance, the shop cancelled it later, or the
system cancelled it — each notice written in the transaction of the cancellation. The worker delivers them to the person's
Weespas inbox (``POST /internal/commerce/order-notice``, the receipt outbox's service-to-service pattern; in-app only
— no external channel is driven here: OD-33 stays open) and records every attempt. The payload carries the shop's name
and the deadline: no amount, no item.

Run the worker:  python -m PE.commerce.services.order_acceptance [--once]
"""
from __future__ import annotations

import json
import logging
import signal
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

import httpx
from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings
from PE.commerce.core.database import SessionLocal, utcnow  # noqa: F401  (SessionLocal: tenancy's dev fallback)
from PE.commerce.models.operations import (
    ACTOR_SYSTEM, NOTICE_AWAITING, NOTICE_CANCELLED, NOTICE_DECLINED, NOTICE_EXPIRED, ORDER_CANCELLED, ORDER_PLACED,
    REASON_ORDER_CANCELLED, REF_SHOP_ORDER, ROLE_SYSTEM, SYSTEM_ACTOR, ShopOrder, ShopOrderEvent, ShopOrderLine,
    ShopOrderNotice, ShopOrderNoticeAttempt,
)

from PE.commerce.services.operations import OperationError

logger = logging.getLogger(__name__)

EXPIRY_REASON = "The shop was closed and did not accept within 5 minutes"
STATE_AWAITING, STATE_ACCEPTED, STATE_DECLINED, STATE_EXPIRED, STATE_WITHDRAWN = (
    "awaiting", "accepted", "declined", "expired", "withdrawn")
SOURCE = "Owner instruction of 2026-12-20"
EVENT = "commerce.shop_order.notice"
CONSUMER_PATH = "/internal/commerce/order-notice"
NOTICE_WORDS = {NOTICE_AWAITING: "awaiting_acceptance", NOTICE_DECLINED: "declined",
                NOTICE_CANCELLED: "cancelled_by_shop", NOTICE_EXPIRED: "expired"}
_ADVISORY_LOCK_KEY = 0x0C0FFEE5E55E0003           # distinct from the expiry sweep's and the receipt outbox's
_LAZY_LIMIT = 50


# ----------------------------- the clock (one source; tests replace it) -----------------------------

_clock: Callable[[], datetime] = utcnow


def now() -> datetime:
    return _aware(_clock())


def set_clock(clock: Optional[Callable[[], datetime]]) -> Callable[[], datetime]:
    """Tests: replace the service clock (None restores the real one). Returns the previous clock."""
    global _clock
    previous, _clock = _clock, (clock or utcnow)
    return previous


def _aware(value: datetime) -> datetime:
    """UTC, aware (SQLite gives a naive value back: it is UTC — every value here is written in UTC)."""
    return value.astimezone(timezone.utc) if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def window_seconds() -> int:
    return int(settings.closed_shop_acceptance_seconds)


# ----------------------------- checkout: does this order need the shop's acceptance? -----------------------------

def deadline_at_checkout(db: Session, shop_id: str, at: datetime) -> Optional[datetime]:
    """The acceptance deadline of an order placed at ``at``: ``at`` + the window when the shop is CLOSED at that
    instant (server evaluation), else None (open, or hours unknown — §4.7: unknown is not closed)."""
    from PE.commerce.core import opening_hours as oh
    from PE.commerce.services import branches
    status = branches.status_of(db, shop_id, at)
    if status["state"] != oh.STATE_CLOSED:
        return None
    return _aware(at) + timedelta(seconds=window_seconds())


# ----------------------------- the derived view of an order -----------------------------

_READ = object()                                          # "read the history row here" (one order, not a page)


def reads_cancellation_origin(order: ShopOrder) -> bool:
    """Does ``acceptance_of`` need the state this order was cancelled FROM (its history row)? Only an order that
    required acceptance and was cancelled by a person."""
    return (order.acceptance_deadline is not None and order.fulfilment_status == ORDER_CANCELLED
            and order.cancelled_role != ROLE_SYSTEM)


def acceptance_of(db: Session, order: ShopOrder, at: Optional[datetime] = None, *, cancelled_from=_READ
                  ) -> Optional[dict]:
    """The acceptance block of an order's answer — None when the order needed no acceptance. The state is derived
    from the order, its history and the server's clock: an order past its deadline is ``expired`` even before the
    system's cancellation is written. ``cancelled_from``: the state a cancelled order was cancelled from, when the
    caller already read it for a whole page (services/shop_orders.py ``page_context``)."""
    if order.acceptance_deadline is None:
        return None
    at = _aware(at or now())
    deadline = _aware(order.acceptance_deadline)
    status = order.fulfilment_status
    if status == ORDER_PLACED:
        state = STATE_AWAITING if at < deadline else STATE_EXPIRED
    elif status == ORDER_CANCELLED:
        if order.cancelled_role == ROLE_SYSTEM:
            state = STATE_EXPIRED
        else:
            came_from = cancelled_from if cancelled_from is not _READ else db.query(
                ShopOrderEvent.from_status).filter(
                ShopOrderEvent.order_id == order.id, ShopOrderEvent.event == ORDER_CANCELLED).limit(1).scalar()
            if came_from == ORDER_PLACED:
                state = STATE_WITHDRAWN if order.cancelled_role == "customer" else STATE_DECLINED
            else:
                state = STATE_ACCEPTED
    else:
        state = STATE_ACCEPTED
    placed = _aware(order.created_at)
    return {"state": state, "deadline": deadline, "placed_at": placed,
            "window_seconds": max(0, int(round((deadline - placed).total_seconds()))),
            "seconds_left": max(0, int((deadline - at).total_seconds())) if state == STATE_AWAITING else 0,
            "evaluated_at": at, "reason_if_expired": EXPIRY_REASON, "source": SOURCE}


def is_expired_unsettled(order: ShopOrder, at: Optional[datetime] = None) -> bool:
    """Placed, required acceptance, deadline passed — the system's cancellation is due (or being written)."""
    return (order.fulfilment_status == ORDER_PLACED and order.acceptance_deadline is not None
            and _aware(order.acceptance_deadline) <= _aware(at or now()))


# ----------------------------- notices (written in the transaction of what they report) -----------------------------

def _shop_name(db: Session, shop_id: str) -> str:
    from PE.commerce.models.seller import Shop
    return db.query(Shop.name).filter(Shop.id == shop_id).scalar() or ""


def _insert_notice(db: Session, kind: str, order: ShopOrder, recipient: str, *, link: str,
                   deadline: Optional[datetime] = None) -> None:
    from sqlalchemy import insert
    nid = f"{kind}:{order.id}"
    payload = {"event": EVENT, "event_id": nid, "notice": NOTICE_WORDS[kind], "shop_order_id": str(order.id),
               "recipient_user_uuid": recipient, "shop_name": _shop_name(db, str(order.shop_id))[:120],
               "deadline_at": _aware(deadline).isoformat() if deadline is not None else None, "link": link}
    db.execute(insert(ShopOrderNotice).values(
        id=nid, kind=kind, shop_order_id=str(order.id), shop_id=str(order.shop_id), recipient_user_uuid=recipient,
        payload=json.dumps(payload, sort_keys=True), created_at=utcnow()))


def notify_shop_awaiting(db: Session, order: ShopOrder) -> None:
    """With the checkout of an order that awaits acceptance: tell the shop's seller account (the Owner who opened the
    shop; the shop's members see it in the Orders section). No seller account: nothing to send."""
    from PE.commerce.models.seller import Seller, Shop
    recipient = db.query(Seller.user_uuid).join(Shop, Shop.seller_id == Seller.id).filter(
        Shop.id == order.shop_id).scalar()
    if recipient:
        _insert_notice(db, NOTICE_AWAITING, order, recipient, deadline=order.acceptance_deadline,
                       link=f"/trade/sell/shops/{order.shop_id}/orders")


def notify_buyer_cancelled_by_shop(db: Session, order: ShopOrder, *, was_awaiting: bool) -> None:
    """With the shop's cancellation of an order: "declined" when it was still awaiting the shop's acceptance, else
    "cancelled". The Owner's instruction — "when an order is cancelled you must notify the buyer" — covers every
    cancellation the buyer did not make itself (the shop's, and the system's: ``expire_order``)."""
    _insert_notice(db, NOTICE_DECLINED if was_awaiting else NOTICE_CANCELLED, order, order.buyer_uuid,
                   link=f"/trade/orders/{order.id}")


def _notify_buyer_expired(db: Session, order: ShopOrder) -> None:
    _insert_notice(db, NOTICE_EXPIRED, order, order.buyer_uuid, link=f"/trade/orders/{order.id}")


# ----------------------------- the system's cancellation -----------------------------

def expire_order(db: Session, order_id: str, at: Optional[datetime] = None) -> bool:
    """Cancel ONE order whose acceptance window has passed — in ONE transaction, the conditional move FIRST. True when
    this call cancelled it; False when it was not due, already moved, or another process won."""
    from PE.commerce.services import inventory
    at = _aware(at or now())
    res = db.execute(update(ShopOrder).where(
        ShopOrder.id == order_id, ShopOrder.fulfilment_status == ORDER_PLACED,
        ShopOrder.acceptance_deadline.isnot(None), ShopOrder.acceptance_deadline <= at,
    ).values(version=ShopOrder.version + 1, updated_at=utcnow(), fulfilment_status=ORDER_CANCELLED,
             cancel_reason=EXPIRY_REASON, cancelled_by=SYSTEM_ACTOR, cancelled_role=ROLE_SYSTEM, cancelled_at=at)
        .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        return False
    order = db.query(ShopOrder).populate_existing().filter(ShopOrder.id == order_id).one()
    lines = db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order_id).all()
    inventory.change_units(db, [inventory.Movement(
        str(order.business_id), str(order.shop_id), str(ln.listing_id), ln.variant_id, int(ln.quantity),
        REASON_ORDER_CANCELLED, SYSTEM_ACTOR, ACTOR_SYSTEM, REF_SHOP_ORDER, str(order_id)) for ln in lines],
        returning=True, rows_wanted=False)
    last = db.query(ShopOrderEvent.seq).filter(ShopOrderEvent.order_id == order_id).order_by(
        ShopOrderEvent.seq.desc()).first()
    db.add(ShopOrderEvent(order_id=str(order_id), shop_id=str(order.shop_id), seq=(last[0] + 1) if last else 0,
                          event=ORDER_CANCELLED, from_status=ORDER_PLACED, to_status=ORDER_CANCELLED,
                          actor_user_uuid=SYSTEM_ACTOR, actor_role=ROLE_SYSTEM, note=EXPIRY_REASON,
                          created_at=utcnow()))
    db.flush()
    _notify_buyer_expired(db, order)
    db.commit()
    logger.info("order_acceptance.expired order=%s", order_id)
    return True


def due_ids(db: Session, at: datetime, limit: int, *, scope=None) -> list[str]:
    q = db.query(ShopOrder.id).filter(ShopOrder.fulfilment_status == ORDER_PLACED,
                                      ShopOrder.acceptance_deadline.isnot(None),
                                      ShopOrder.acceptance_deadline <= at)
    if scope is not None:
        q = scope(q)
    return [r[0] for r in q.order_by(ShopOrder.acceptance_deadline, ShopOrder.id).limit(limit).all()]


def expire_due(db: Session, at: Optional[datetime] = None, *, limit: int = 200,
               ids: Optional[Iterable[str]] = None) -> int:
    """Cancel every due order (or the given ones), each in its own transaction. Returns how many THIS call cancelled.
    A failure of one order is logged and rolled back; the others proceed."""
    at = _aware(at or now())
    targets = list(ids) if ids is not None else due_ids(db, at, limit)
    done = 0
    for order_id in targets:
        try:
            done += 1 if expire_order(db, order_id, at) else 0
        except (SQLAlchemyError, OperationError):         # (a refused stock return is one order's failure, not the pass's)
            db.rollback()
            logger.exception("order_acceptance.expire_failed order=%s", order_id)
    return done


def settle_due(db: Session, scope) -> int:
    """LAZY EVALUATION — called by every read / write of orders before it reads. ``scope`` narrows a query of
    ``ShopOrder`` to what the caller may see (its own orders, or its shop's). When some of them are past their
    deadline, the system cancels them on the background-job credential (its own session and transaction). Never
    raises: a read is not refused because the cancellation could not be written (the answer still shows the order
    expired — ``acceptance_of``)."""
    at = now()
    ids = due_ids(db, at, _LAZY_LIMIT, scope=scope)
    if not ids:
        return 0
    try:
        with tenancy.purpose_session("sweeper", fallback=db, record=False) as sdb:
            n = expire_due(sdb, at, ids=ids)
            if n and tenancy.purpose_of(sdb) == "sweeper":
                tenancy.record_purpose(sdb, "sweeper", "shop_orders.expire_unaccepted", {"expired": n, "lazy": True})
            return n
    except tenancy.PurposeUnavailable as exc:
        logger.error("order_acceptance.lazy_refused %s", exc)
    except SQLAlchemyError:
        logger.exception("order_acceptance.lazy_failed")
    return 0


# ----------------------------- delivery of the notices (Commerce → Weespas) -----------------------------

class WeespasNoticeTransport:
    """POST a notice to the Weespas consumer with Commerce's own service secret (the receipt outbox's pattern).
    Never raises."""

    def __init__(self, client: Optional[httpx.Client] = None):
        self._client = client

    def deliver(self, event: dict):
        from PE.commerce.services.receipt_outbox import DeliveryResult, parse_answer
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


_TRANSPORT = None                                         # tests install a fake; None = the Weespas transport


def set_transport(transport):
    global _TRANSPORT
    previous, _TRANSPORT = _TRANSPORT, transport
    return previous


def notice_state(db: Session, notice_id: str) -> str:
    """delivered | pending | failed — derived from the attempts, as for the receipt outbox."""
    from PE.commerce.services.receipt_outbox import DONE
    rows = db.query(ShopOrderNoticeAttempt).filter(ShopOrderNoticeAttempt.notice_id == notice_id).all()
    if any(a.channel == "in_app" and a.status in DONE for a in rows):
        return "delivered"
    return "failed" if len({a.attempt for a in rows}) >= settings.order_notice_max_attempts else "pending"


def _queue():
    """The notices' delivery queue — the receipt outbox's mechanism (services/receipt_outbox.py ``run_pass``: claim
    with ``FOR UPDATE SKIP LOCKED`` under a lease, send outside any transaction, settle each notice on its own) over
    the notices' own tables."""
    from PE.commerce.models.operations import ShopOrderNoticeDue
    from PE.commerce.services.receipt_outbox import Queue
    return Queue(name="order_notice", event=ShopOrderNotice, work=ShopOrderNoticeDue, attempt=ShopOrderNoticeAttempt,
                 fk="notice_id", max_attempts=lambda: int(settings.order_notice_max_attempts))


def dispatch_once(db: Session, *, transport=None, at: Optional[datetime] = None, limit: Optional[int] = None) -> dict:
    """One pass over the notices that are due (H17-01, 2026-12-23: the work table ``shop_order_notice_due`` — a pass
    costs the same however many notices were ever delivered, notices in backoff no longer starve newer ones, a
    database error on one notice does not end the pass, and several workers deliver in parallel). Never raises for a
    delivery failure: it is a recorded attempt."""
    from PE.commerce.services.receipt_outbox import run_pass
    counts = run_pass(db, _queue(), transport or _TRANSPORT or WeespasNoticeTransport(), _aware(at or utcnow()),
                      limit or settings.order_notice_batch)
    return {"due": counts["due"], "delivered": counts["delivered"], "failed_attempts": counts["failed_attempts"]}


# ----------------------------- the worker -----------------------------

def _try_lock(db: Session) -> bool:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return True
    return bool(db.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY}).scalar())


def _unlock(db: Session) -> None:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return
    try:
        db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
    except Exception:                                     # noqa: BLE001 - an aborted transaction: end it, then unlock
        db.rollback()
        db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})


def run_once(db: Session, *, at: Optional[datetime] = None, transport=None) -> dict:
    """One tick on ``db``: cancel the due orders, then deliver the pending notices. The advisory lock only saves a
    second worker the redundant cancellation scan — correctness never depends on it (the conditional move is
    exactly-once). The DELIVERY is outside it (H17-01): every worker delivers, each its own claimed notices."""
    expired = None
    if _try_lock(db):
        try:
            expired = expire_due(db, at)
        finally:
            _unlock(db)
    sent = dispatch_once(db, transport=transport)
    return {"expired": expired, **sent} if expired is not None else {"skipped": True, **sent}


def _tick() -> dict:
    try:
        with tenancy.purpose_session("sweeper", record=False) as db:
            try:
                counts = run_once(db)
                if (counts.get("expired") or counts.get("due")) and tenancy.purpose_of(db) == "sweeper":
                    tenancy.record_purpose(db, "sweeper", "shop_orders.order_acceptance", counts)
                return counts
            except Exception:                             # noqa: BLE001 - one bad tick must not kill the loop
                logger.exception("order acceptance tick failed; will retry next interval")
                try:
                    db.rollback()
                except Exception:                         # noqa: BLE001  # pragma: no cover
                    logger.warning("order acceptance: rollback after a failed tick failed", exc_info=True)
                return {}
    except tenancy.PurposeUnavailable as exc:
        logger.error("order acceptance refused: %s", exc)
        return {}


def run_forever(interval_seconds: Optional[int] = None) -> None:        # pragma: no cover - process loop
    interval = interval_seconds or settings.order_acceptance_interval_seconds
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    if not settings.order_acceptance_enabled:
        logger.warning("order acceptance worker started but ORDER_ACCEPTANCE_ENABLED is false — idling")
        stop.wait()
        return
    logger.info("order acceptance worker started (interval=%ds, window=%ds)", interval, window_seconds())
    while not stop.is_set():
        counts = _tick()
        if counts.get("expired") or counts.get("due"):
            logger.info("order acceptance: %s", counts)
        stop.wait(interval)


def main(argv=None) -> int:                               # pragma: no cover - process entrypoint
    import argparse
    ap = argparse.ArgumentParser(prog="python -m PE.commerce.services.order_acceptance", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--once", action="store_true", help="one tick, then exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.once:
        print(json.dumps(_tick()))
        return 0
    run_forever()
    return 0


if __name__ == "__main__":                                # pragma: no cover
    import sys
    sys.exit(main())
