"""Settlement service — the server-authoritative order/bargain state machine + 3% ledger.

This is the trust core (§7). The CLIENT sends intents (open, offer, counter, accept, settle);
the SERVER owns every transition and the final number. The client never computes a price.

Guarantees enforced here:
  * **Compare-and-swap** every transition: ``UPDATE orders SET ... WHERE id=? AND version=?``.
    Two racing accepts (or accept-vs-expire) → exactly one bumps the version and wins; the
    loser's UPDATE matches 0 rows → ``ConflictError`` (router → 409).
  * **accept is the SOLE writer of locked_price_cents** — the sacred settlement input.
  * **3% is integer-floored** from the locked price only: ``locked * bps // 10_000``.
  * **Append-only hash chain**: every transition appends an ``OrderEvent`` whose ``row_hash``
    covers the prior ``prev_hash`` — tamper-evident, dispute-resolving.
  * **Bounds**: offers ∈ [1, max_multiple × reference]; counters capped at ``bargain_max_rounds``;
    one open negotiation per (buyer, listing).

Return convention: services return the Order (or raise a typed error); the router maps errors
to status codes. ``None`` is never used for "conflict"/"forbidden" — those are explicit raises
so a money path can't silently mis-handle them.
"""
from __future__ import annotations

import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.models.listing import POST_KIND_PRODUCT, Listing
from PE.commerce.models.order import (
    OPEN_STATUSES,
    STATUS_CANCELLED,
    STATUS_COUNTERED,
    STATUS_EXPIRED,
    STATUS_OFFERED,
    STATUS_PRICE_LOCKED,
    STATUS_SETTLED,
    STATUS_SETTLEMENT_FAILED,
    STATUS_SETTLING,
    Order,
    OrderEvent,
)
from PE.commerce.models.seller import Seller
from PE.commerce.services import flash_sales, operations, payment_rail, receipts

logger = logging.getLogger(__name__)


# ----------------------------- typed errors (router maps to status codes) -----------------------------

class SettlementError(Exception):
    """Base for settlement errors carrying an HTTP status + message."""
    status_code = 400

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class NotFoundError(SettlementError):
    status_code = 404


class ConflictError(SettlementError):
    """A CAS transition lost the race, or an invariant (one-open-per-pair) is violated."""
    status_code = 409


class ForbiddenError(SettlementError):
    status_code = 403


class ValidationError(SettlementError):
    status_code = 422


class RailUnavailableError(SettlementError):
    """No payment rail that moves money (production with only the inert stub): nothing is settled. Also (H17-B4):
    the rail did not ANSWER a settlement that had begun — the order stays SETTLING and the same request, sent again,
    completes it."""
    status_code = 503


class IdempotencyKeyReused(ConflictError):
    """The Idempotency-Key already stands for ANOTHER request of this caller (H17-F1): refused, never answered with
    that other request's order."""


# ----------------------------- pure money math -----------------------------

def commission_cents(locked_price_cents: int) -> int:
    """Our commission on a locked price: ``locked * bps // 10_000`` — integer floor, never a
    float (S9). Deterministic: 300 bps of 100 → 3; of 999 → 29; of 1 → 0."""
    return locked_price_cents * settings.commission_bps // 10_000


# ----------------------------- hash-chained event log -----------------------------

def _event_hash(order_id: str, seq: int, event_type: str, actor_uuid: str | None,
                amount_cents: int | None, prev_hash: str | None) -> str:
    """SHA-256 over the event's canonical content + the previous row's hash. Any edit/delete of
    a past event breaks every subsequent hash (tamper-evident, §7)."""
    canonical = "|".join([
        order_id,
        str(seq),
        event_type,
        actor_uuid or "",
        "" if amount_cents is None else str(amount_cents),
        prev_hash or "",
    ])
    return hashlib.sha256(canonical.encode()).hexdigest()


def _append_event(db: Session, order: Order, *, event_type: str, actor: str,
                  actor_uuid: str | None, amount_cents: int | None) -> OrderEvent:
    """Append one immutable event to the order's chain. seq is the next per-order index; the
    prev_hash is the last event's row_hash (None for the genesis event)."""
    last = (
        db.query(OrderEvent)
        .filter(OrderEvent.order_id == order.id)
        .order_by(OrderEvent.seq.desc())
        .first()
    )
    seq = 0 if last is None else last.seq + 1
    prev_hash = None if last is None else last.row_hash
    row_hash = _event_hash(order.id, seq, event_type, actor_uuid, amount_cents, prev_hash)
    event = OrderEvent(
        order_id=order.id,
        seq=seq,
        event_type=event_type,
        actor=actor,
        actor_uuid=actor_uuid,
        amount_cents=amount_cents,
        prev_hash=prev_hash,
        row_hash=row_hash,
    )
    db.add(event)
    # Flush immediately so a second append in the SAME transaction (e.g. open+lock, or
    # settle_record+settle_ok) sees this row when computing the next seq and prev_hash. Without
    # this, SQLAlchemy 2.0 batches both inserts into one insertmanyvalues statement on Postgres
    # and both rows compute seq=0 → unique-violation on (order_id, seq). Each link of the
    # tamper-evident chain must be persisted before the next is built.
    db.flush()
    return event


AMOUNT_MAX_CENTS = 2_000_000_000          # the bound of every price and payment amount (schemas/operations.py, finance.py)


# ----------------------------- compare-and-swap helper -----------------------------

def _cas(db: Session, order: Order, *, expected_status: str, expected_version: int,
         changes: dict) -> None:
    """Apply ``changes`` to the order ONLY IF its (status, version) still match what we read —
    an optimistic UPDATE ... WHERE. Bumps version. Raises ConflictError if 0 rows matched (a
    concurrent transition won). Refreshes the in-memory object on success."""
    changes = {**changes, "version": expected_version + 1}
    result = db.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.status == expected_status,
            Order.version == expected_version,
        )
        .values(**changes)
    )
    if result.rowcount != 1:
        db.rollback()
        raise ConflictError("Order changed concurrently; reload and retry")
    # Reflect the change on the in-memory instance for event-append + return.
    for k, v in changes.items():
        setattr(order, k, v)


# ----------------------------- idempotency -----------------------------

def _fingerprint(action: str, **request) -> str:
    """What a legacy key stands for (H17-F1): the action and its request — the listing and the opening offer of an
    open, the order and the amount of a counter-offer, the order of an acceptance / a settlement."""
    return operations.fingerprint("legacy-" + action, **request)


def _replay(db: Session, scope: str, idem_key: str, fingerprint: str | None = None) -> str | None:
    """If this (scope, key) was already processed, return the order_id it produced (replay). Else None (first
    time). With ``fingerprint`` (H17-F1, 2026-12-23): only for the SAME request — a key that stood for another
    request (another listing, offer or amount) is refused, 409 ``idempotency-key-reused``; a row written before
    fingerprints existed replays (services/operations.py ``replayed`` has the reasoning)."""
    try:
        return operations.replayed(db, scope, idem_key, fingerprint)
    except operations.OperationError as exc:
        raise IdempotencyKeyReused(
            f"{exc.code}: this Idempotency-Key was already used for a different request") from exc


def _first_or_raise(db: Session, scope: str, idem_key: str, exc: Exception,
                    fingerprint: str | None = None) -> Order:
    """A request lost a race (a unique index at flush / commit, or the order's version check) — to a CONCURRENT
    REQUEST UNDER THE SAME KEY? Then that request is the first one and this is its retry: answer with its order
    (H16-07 / H16-08, 2026-12-22: the double tap the key exists for answered 500 on ``POST /orders`` and 409 on a
    settlement). Otherwise the refusal stands. A transaction the database aborted (the unique index) is ended
    here; a refusal of the service itself left nothing pending that this would keep."""
    if isinstance(exc, IdempotencyKeyReused):
        raise exc                                    # a refusal of the KEY itself is never answered with an order
    if isinstance(exc, IntegrityError):
        db.rollback()
    first = _replay(db, scope, idem_key, fingerprint)    # (another request under this key: IdempotencyKeyReused)
    order = get_order(db, first) if first else None
    if order is None:
        raise exc
    return order


def _record_idem(db: Session, scope: str, idem_key: str, order_id: str, status_code: int,
                 fingerprint: str | None = None) -> None:
    """Persist the outcome of a state-changing request so a retry replays it. Caller commits. (H17-F1 / H17-F2:
    with the request's fingerprint and the time after which the row may be deleted — services/operations.py.)"""
    operations.remember(db, scope, idem_key, order_id, status_code, fingerprint)


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes also for ``DateTime(timezone=True)``: read them as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _lock_deadline(now: datetime | None = None) -> datetime:
    """Until when a price locked now stands (H17-B3; config ``locked_ttl_seconds`` has the derivation)."""
    return (now or utcnow()) + timedelta(seconds=int(settings.locked_ttl_seconds))


# ----------------------------- helpers -----------------------------

def _active_listing(db: Session, listing_id: str) -> Listing | None:
    return (
        db.query(Listing)
        .filter(Listing.id == listing_id, Listing.is_public_clause())    # M9: active AND published
        .one_or_none()
    )


def _seller_for(db: Session, user_uuid: str) -> Seller | None:
    return db.query(Seller).filter(Seller.user_uuid == user_uuid).one_or_none()


def get_order(db: Session, order_id: str) -> Order | None:
    return db.query(Order).filter(Order.id == order_id).one_or_none()


def order_events(db: Session, order_id: str) -> list[OrderEvent]:
    return (
        db.query(OrderEvent)
        .filter(OrderEvent.order_id == order_id)
        .order_by(OrderEvent.seq.asc())
        .all()
    )


def _encode_cursor(created_at: datetime, row_id: str) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{row_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, str] | None:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts_str, row_id = raw.split("|", 1)
        return datetime.fromisoformat(ts_str), row_id
    except (ValueError, TypeError):
        return None


def list_my_orders(db: Session, user_uuid: str, *, as_seller: bool = False,
                   cursor: str | None = None, limit: int = 20) -> tuple[list[Order], str | None]:
    """The caller's orders newest-first, keyset-paginated. ``as_seller`` lists orders on the
    caller's shops (their sales) instead of orders they placed as a buyer. A seller view with no
    Seller row yields an empty page (never sold)."""
    if as_seller:
        seller = _seller_for(db, user_uuid)
        if seller is None:
            return [], None
        q = db.query(Order).filter(Order.seller_id == seller.id)
    else:
        q = db.query(Order).filter(Order.buyer_uuid == user_uuid)

    anchor = _decode_cursor(cursor) if cursor else None
    if anchor is not None:
        ts, rid = anchor
        q = q.filter(tuple_(Order.created_at, Order.id) < (ts, rid))
    rows = (
        q.order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit + 1)
        .all()
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        next_cursor = _encode_cursor(page[-1].created_at, page[-1].id)
    return page, next_cursor


def _ledger(db: Session, order: Order, delta: int, reason: str, actor_uuid: str, actor_kind: str) -> None:
    """M9 (WP-C9, F-22): the unit a settlement takes (or returns) is a stock change like any other — it leaves its
    inventory-ledger row (delta, the resulting balance, who settled, the order) in the same transaction."""
    from PE.commerce.models.operations import InventoryLedger, REF_ORDER
    from PE.commerce.models.seller import Shop
    row = db.execute(
        select(Listing.stock_qty, Listing.shop_id, Shop.business_id)
        .join(Shop, Shop.id == Listing.shop_id).where(Listing.id == order.listing_id)
    ).one()
    db.add(InventoryLedger(
        business_id=row.business_id, shop_id=row.shop_id, listing_id=order.listing_id, variant_id=None,
        delta=delta, balance_after=row.stock_qty, reason=reason, actor_user_uuid=actor_uuid,
        actor_kind=actor_kind, reference_type=REF_ORDER, reference_id=order.id, created_at=utcnow()))
    db.flush()


def _take_unit(db: Session, order: Order, actor_uuid: str, actor_kind: str) -> bool:
    """Decrement the listing's stock by one iff a unit is left. A single conditional UPDATE, so
    concurrent settles serialise on the row (Postgres row lock) and never drive stock below 0.
    Caller commits. (M9: with its ``sale`` ledger row.)"""
    res = db.execute(
        update(Listing)
        # ``has_variants = false`` (H16-13): an order locked BEFORE the item got variants must not take its unit from
        # what is now the aggregate of the variants (services/inventory.py: a unit is the variant or the item)
        .where(Listing.id == order.listing_id, Listing.stock_qty >= 1, Listing.has_variants.is_(False))
        .values(stock_qty=Listing.stock_qty - 1)
        .execution_options(synchronize_session=False)
    )
    if res.rowcount != 1:
        return False
    _ledger(db, order, -1, "sale", actor_uuid, actor_kind)
    return True


def _return_unit(db: Session, order: Order, actor_uuid: str, actor_kind: str) -> None:
    """Undo ``_take_unit`` when the settlement did not go through. Caller commits. (M9: with its
    compensating ``sale_reversal`` ledger row — the ledger is never edited.)"""
    db.execute(
        update(Listing)
        .where(Listing.id == order.listing_id)
        .values(stock_qty=Listing.stock_qty + 1)
        .execution_options(synchronize_session=False)
    )
    _ledger(db, order, 1, "sale_reversal", actor_uuid, actor_kind)


def _party_role(order: Order, user_uuid: str, seller: Seller | None) -> str | None:
    """Which side the caller is on for this order: 'buyer', 'seller', or None (not a party)."""
    if order.buyer_uuid == user_uuid:
        return "buyer"
    if seller is not None and order.seller_id == seller.id:
        return "seller"
    return None


def _validate_offer(amount_cents: int, reference_price_cents: int) -> None:
    """Bounds-check a bargain number (§7): ≥ 1 cent and ≤ max_multiple × reference. Rejects
    negative / fat-finger / fraud offers."""
    if amount_cents < 1:
        raise ValidationError("Offer must be at least 1 cent")
    # ≤ AMOUNT_MAX_CENTS (H16-12): 10 × a dear reference passes what a 32-bit column holds — the offer was accepted
    # by this check and then refused by PostgreSQL ("integer out of range": a 500)
    ceiling = min(int(reference_price_cents * settings.bargain_max_multiple), AMOUNT_MAX_CENTS)
    if amount_cents > ceiling:
        raise ValidationError(
            f"Offer {amount_cents} exceeds the maximum {ceiling} "
            f"({settings.bargain_max_multiple}× the reference price)"
        )


# ----------------------------- transitions -----------------------------

def open_order(db: Session, buyer_uuid: str, listing_id: str, *, offer_cents: int | None,
               idem_key: str) -> Order:
    """Open an order on a listing. Fixed-price → locks immediately at the list price. Bargain →
    opens a negotiation at the buyer's first offer (bounds-checked). Idempotent on idem_key — also for requests
    that arrive TOGETHER (H16-07): the unique indexes decide, and the loser is answered with the first order (the
    same key) or told there is an open order already (another key: 409)."""
    scope = f"open:{buyer_uuid}"
    fingerprint = _fingerprint("open", listing_id=listing_id, offer_cents=offer_cents)
    try:
        return _open_order(db, buyer_uuid, listing_id, offer_cents=offer_cents, idem_key=idem_key, scope=scope,
                           fingerprint=fingerprint)
    except ConflictError as exc:
        # "you already have an open order" — the one this very key opened a moment ago (its retry arrived while the
        # first request was committing)? Then this is the retry: the same order. Otherwise the refusal stands.
        return _first_or_raise(db, scope, idem_key, exc, fingerprint)
    except IntegrityError as exc:
        try:
            return _first_or_raise(db, scope, idem_key, exc, fingerprint)
        except IntegrityError:
            if "uq_orders_open_per_buyer_listing" not in str(exc.orig):
                raise
            raise ConflictError("You already have an open order on this listing") from exc


def _open_order(db: Session, buyer_uuid: str, listing_id: str, *, offer_cents: int | None, idem_key: str,
                scope: str, fingerprint: str | None = None) -> Order:
    replayed = _replay(db, scope, idem_key, fingerprint)
    if replayed:
        existing = get_order(db, replayed)
        if existing:
            return existing

    listing = _active_listing(db, listing_id)
    if listing is None:
        raise NotFoundError("Listing not found")
    # Only a sellable product can be ordered: a social post has no price and no inventory.
    if listing.post_kind != POST_KIND_PRODUCT or listing.price_cents <= 0:
        raise ValidationError("This listing is not for sale")
    # A seller can't buy from their own shop: a self-sale would mint a receipt (and so a
    # review and "verified revenue" for the credit score) without any real buyer.
    own = _seller_for(db, buyer_uuid)
    if own is not None and listing.seller_id == own.id:
        raise ForbiddenError("You cannot order from your own shop")
    # M9 (WP-C9): an item with variants is priced and stocked per variant — it is ordered from the shop basket
    # (services/shop_orders.py), never as a single-listing order (which could not say WHICH variant was sold).
    if listing.has_variants:
        raise ConflictError("This listing has variants: order it from the shop basket")
    if listing.stock_qty <= 0:
        raise ConflictError("This listing is out of stock")

    # One open negotiation per (buyer, listing) — service guard (the prod partial-unique index is
    # the hard backstop; this makes the SQLite test path correct too and yields a clean 409).
    open_existing = (
        db.query(Order)
        .filter(
            Order.buyer_uuid == buyer_uuid,
            Order.listing_id == listing_id,
            Order.status.in_(OPEN_STATUSES),
        )
        .first()
    )
    if open_existing is not None:
        raise ConflictError("You already have an open order on this listing")

    mode = listing.pricing_mode
    order = Order(
        listing_id=listing.id,
        seller_id=listing.seller_id,
        buyer_uuid=buyer_uuid,
        pricing_mode=mode,
        reference_price_cents=listing.price_cents,
        currency=listing.currency,          # H17-B1: the currency these prices are in — the receipt's, whatever later
        status="REQUESTED",
        version=0,
        round_count=0,
    )

    if mode == "fixed":
        # Fixed: lock immediately at the EFFECTIVE price. If a §8 flash-sale window is open right
        # now, the buyer pays the (lower) flash price; otherwise the list price. active_flash_price
        # is a pure read of the stored window, so a sale that later expires can't un-lock this
        # already-placed order (the amount is captured here), and the listing's normal price is
        # untouched throughout (it reverts by itself once the window closes).
        # … and never ABOVE the list price (H16-14): a flash price is a reduction, whatever was stored.
        effective = min(flash_sales.active_flash_price(listing) or listing.price_cents, listing.price_cents)
        order.status = STATUS_PRICE_LOCKED
        order.locked_price_cents = effective
        order.lock_expires_at = _lock_deadline()     # H17-B3: the lock stands for a bounded time
        db.add(order)
        db.flush()
        _append_event(db, order, event_type="open", actor="buyer",
                      actor_uuid=buyer_uuid, amount_cents=effective)
        _append_event(db, order, event_type="lock", actor="system",
                      actor_uuid=None, amount_cents=effective)
    else:
        # Bargain: a first offer is required and bounds-checked; status OFFERED awaiting seller.
        if offer_cents is None:
            raise ValidationError("A bargain order requires an opening offer_cents")
        _validate_offer(offer_cents, listing.price_cents)
        order.status = STATUS_OFFERED
        order.current_offer_cents = offer_cents
        order.current_offer_by = "buyer"
        db.add(order)
        db.flush()
        _append_event(db, order, event_type="open", actor="buyer",
                      actor_uuid=buyer_uuid, amount_cents=offer_cents)
        _append_event(db, order, event_type="offer", actor="buyer",
                      actor_uuid=buyer_uuid, amount_cents=offer_cents)

    _record_idem(db, scope, idem_key, order.id, 201, fingerprint)
    db.commit()
    db.refresh(order)
    return order


def counter(db: Session, user_uuid: str, order_id: str, amount_cents: int, *,
            idem_key: str) -> Order:
    """``_counter`` — and, when it lost a race to a concurrent request under the SAME Idempotency-Key (the order's
    version check, or the unique key at commit), the answer of that first request instead of a refusal (H16-08)."""
    try:
        return _counter(db, user_uuid, order_id, amount_cents, idem_key=idem_key)
    except (SettlementError, IntegrityError) as exc:      # any refusal: was it this key's own first request?
        return _first_or_raise(db, f"counter:{user_uuid}:{order_id}", idem_key, exc,
                               _fingerprint("counter", order_id=order_id, amount_cents=amount_cents))


def _counter(db: Session, user_uuid: str, order_id: str, amount_cents: int, *,
            idem_key: str) -> Order:
    """A bargain counter-offer. Alternates buyer/seller, bounds-checked, capped at
    ``bargain_max_rounds``. CAS on the current pending status."""
    scope = f"counter:{user_uuid}:{order_id}"
    fingerprint = _fingerprint("counter", order_id=order_id, amount_cents=amount_cents)
    if _replay(db, scope, idem_key, fingerprint):
        return get_order(db, order_id)

    order = get_order(db, order_id)
    if order is None:
        raise NotFoundError("Order not found")
    seller = _seller_for(db, user_uuid)
    role = _party_role(order, user_uuid, seller)
    if role is None:
        raise NotFoundError("Order not found")  # non-party: no existence leak

    if order.status not in (STATUS_OFFERED, STATUS_COUNTERED):
        raise ConflictError(f"Cannot counter an order in state {order.status}")
    # The party to act is the one who did NOT make the current offer.
    if order.current_offer_by == role:
        raise ForbiddenError("It is the other party's turn")
    if order.round_count >= settings.bargain_max_rounds:
        raise ValidationError(
            f"Bargaining is capped at {settings.bargain_max_rounds} counters — accept or cancel"
        )
    _validate_offer(amount_cents, order.reference_price_cents)

    new_status = STATUS_COUNTERED if role == "seller" else STATUS_OFFERED
    _cas(db, order, expected_status=order.status, expected_version=order.version, changes={
        "status": new_status,
        "current_offer_cents": amount_cents,
        "current_offer_by": role,
        "round_count": order.round_count + 1,
    })
    _append_event(db, order, event_type="counter", actor=role,
                  actor_uuid=user_uuid, amount_cents=amount_cents)
    _record_idem(db, scope, idem_key, order.id, 200, fingerprint)
    db.commit()
    db.refresh(order)
    return order


def accept(db: Session, user_uuid: str, order_id: str, *, idem_key: str) -> Order:
    """``_accept`` — and, when it lost a race to a concurrent request under the SAME Idempotency-Key (the order's
    version check, or the unique key at commit), the answer of that first request instead of a refusal (H16-08)."""
    try:
        return _accept(db, user_uuid, order_id, idem_key=idem_key)
    except (SettlementError, IntegrityError) as exc:      # any refusal: was it this key's own first request?
        return _first_or_raise(db, f"accept:{user_uuid}:{order_id}", idem_key, exc,
                               _fingerprint("accept", order_id=order_id))


def _accept(db: Session, user_uuid: str, order_id: str, *, idem_key: str) -> Order:
    """Accept the current offer → PRICE_LOCKED. The accepting party locks the OTHER party's
    standing number. This is the ONLY writer of locked_price_cents."""
    scope = f"accept:{user_uuid}:{order_id}"
    fingerprint = _fingerprint("accept", order_id=order_id)
    if _replay(db, scope, idem_key, fingerprint):
        return get_order(db, order_id)

    order = get_order(db, order_id)
    if order is None:
        raise NotFoundError("Order not found")
    seller = _seller_for(db, user_uuid)
    role = _party_role(order, user_uuid, seller)
    if role is None:
        raise NotFoundError("Order not found")

    if order.status not in (STATUS_OFFERED, STATUS_COUNTERED):
        raise ConflictError(f"Cannot accept an order in state {order.status}")
    # You can only accept the OTHER party's offer, not your own standing one.
    if order.current_offer_by == role:
        raise ForbiddenError("You cannot accept your own offer; await the other party")

    locked = order.current_offer_cents
    _cas(db, order, expected_status=order.status, expected_version=order.version, changes={
        "status": STATUS_PRICE_LOCKED,
        "locked_price_cents": locked,
        "lock_expires_at": _lock_deadline(),         # H17-B3: counted from the lock, not from the opening
    })
    _append_event(db, order, event_type="accept", actor=role,
                  actor_uuid=user_uuid, amount_cents=locked)
    _append_event(db, order, event_type="lock", actor="system",
                  actor_uuid=None, amount_cents=locked)
    _record_idem(db, scope, idem_key, order.id, 200, fingerprint)
    db.commit()
    db.refresh(order)
    return order


def cancel(db: Session, user_uuid: str, order_id: str) -> Order:
    """Cancel a pending negotiation (either party). CAS pending→CANCELLED."""
    order = get_order(db, order_id)
    if order is None:
        raise NotFoundError("Order not found")
    seller = _seller_for(db, user_uuid)
    role = _party_role(order, user_uuid, seller)
    if role is None:
        raise NotFoundError("Order not found")
    if order.status not in OPEN_STATUSES:
        raise ConflictError(f"Cannot cancel an order in state {order.status}")

    _cas(db, order, expected_status=order.status, expected_version=order.version, changes={
        "status": STATUS_CANCELLED,
    })
    _append_event(db, order, event_type="cancel", actor=role,
                  actor_uuid=user_uuid, amount_cents=None)
    db.commit()
    db.refresh(order)
    return order


def settle(db: Session, user_uuid: str, order_id: str, *, idem_key: str) -> Order:
    """``_settle`` — and, when it lost a race to a concurrent request under the SAME Idempotency-Key (the order's
    version check, or the unique key at commit), the answer of that first request instead of a refusal (H16-08)."""
    try:
        return _settle(db, user_uuid, order_id, idem_key=idem_key)
    except (SettlementError, IntegrityError) as exc:      # any refusal: was it this key's own first request?
        return _first_or_raise(db, f"settle:{user_uuid}:{order_id}", idem_key, exc,
                               _fingerprint("settle", order_id=order_id))


def _rail_or_refuse(db: Session):
    """The rail, resolved BEFORE anything is taken or recorded: in production the inert stub is refused
    (payment_rail.RailUnavailable, SR-C13-01) and the order stays as it is — no stock, no event, no receipt."""
    try:
        return payment_rail.get_rail()
    except payment_rail.RailUnavailable as exc:
        db.rollback()
        raise RailUnavailableError("payment-rail-unavailable: no rail that moves money is configured") from exc


def _settle(db: Session, user_uuid: str, order_id: str, *, idem_key: str) -> Order:
    """Settle a locked order — in THREE steps, so that the rail is never called while a row is locked or a
    transaction is open (H17-B4, 2026-12-23: the call sat inside the transaction that held the listing's row lock and
    the order's version; with a rail that is a network call, every other buyer of that listing would have waited for
    it, and a time-out would have left the database deciding what the rail had done):

      1. ONE transaction: PRICE_LOCKED → SETTLING (version check; the commission from the SACRED locked price), one
         unit of stock taken, the ``settle_record`` event. COMMIT. The intent is durable; nothing is locked.
      2. The rail, with the ORDER ID as its idempotency reference (payment_rail.PaymentRail): asked twice about one
         order, it charges once and answers the same.
      3. ONE transaction (``_record_settlement``): SETTLING → SETTLED + ``settle_ok`` + the receipt, or
         SETTLING → SETTLEMENT_FAILED + the unit returned + ``settle_fail`` — and the idempotency row. Under the
         order's row lock, on the row then read: recorded once, whoever arrives (a request that finds it recorded
         is answered as the loser of the version check always was: the first request's order under the same key,
         409 under another).

    RECOVERY. An order left in SETTLING (the process died between 1 and 3, the rail did not answer, a second request
    arrived while the first was at the rail) is completed by the NEXT settlement request of either party — same key
    or another: it finds SETTLING, asks the rail again under the same reference and records the result (step 2 + 3;
    step 1 is never repeated: no second unit, no second commission). A rail that RAISES leaves the order in SETTLING
    (what it did is unknown) and the request answers 503: the same request, sent again, completes it.

    Lock order: the order, then the stock — in step 1 and in step 3. Either party may trigger settlement of their
    locked order; a party can never be both buyer and seller (``open_order``)."""
    scope = f"settle:{user_uuid}:{order_id}"
    fingerprint = _fingerprint("settle", order_id=order_id)
    if _replay(db, scope, idem_key, fingerprint):
        return get_order(db, order_id)

    order = get_order(db, order_id)
    if order is None:
        raise NotFoundError("Order not found")
    seller = _seller_for(db, user_uuid)
    if _party_role(order, user_uuid, seller) is None:
        raise NotFoundError("Order not found")
    actor_kind = "customer" if order.buyer_uuid == user_uuid else "owner"

    if order.status == STATUS_PRICE_LOCKED:
        rail = _rail_or_refuse(db)
        # H17-B3: a locked price stands until ``lock_expires_at``; after it the sweeper moves the order to EXPIRED and
        # no settlement begins (the version check below decides a settlement and an expiry at the same instant)
        deadline = _aware(order.lock_expires_at)
        if deadline is not None and deadline <= utcnow():
            db.rollback()
            raise ConflictError("price-lock-expired: the locked price is no longer available; open a new order")
        # 3% from the sacred locked price — the ONLY settlement input.
        commission = commission_cents(order.locked_price_cents)
        try:
            _cas(db, order, expected_status=STATUS_PRICE_LOCKED, expected_version=order.version, changes={
                "status": STATUS_SETTLING,
                "commission_cents": commission,
            })
        except ConflictError:
            # another request moved the order first (``_cas`` rolled this one back). If it BEGAN the settlement, this
            # request completes it with it (step 2 + 3 are idempotent); anything else is the refusal it was.
            order = get_order(db, order_id)
            if order is None or order.status != STATUS_SETTLING:
                raise
        else:
            # The sale takes one unit, atomically — two buyers racing for the last unit can't both settle. No unit
            # left: the whole step is rolled back and the order is PRICE_LOCKED as before.
            if not _take_unit(db, order, user_uuid, actor_kind):
                db.rollback()
                raise ConflictError("This listing is out of stock")
            _append_event(db, order, event_type="settle_record", actor="system",
                          actor_uuid=None, amount_cents=commission)
            db.commit()                      # step 1 is durable — and no lock is held from here
    elif order.status == STATUS_SETTLING:
        rail = _rail_or_refuse(db)           # a settlement that began and was not recorded: complete it
    else:
        raise ConflictError(f"Cannot settle an order in state {order.status}")

    return _complete_settlement(db, rail, order_id, user_uuid, actor_kind, scope, idem_key, fingerprint)


def _complete_settlement(db: Session, rail, order_id: str, user_uuid: str, actor_kind: str, scope: str,
                         idem_key: str, fingerprint: str) -> Order:
    """Steps 2 and 3 of ``_settle`` for an order in SETTLING: ask the rail (no transaction open, no row locked),
    then record what it answered."""
    order = get_order(db, order_id)
    if order is None or order.status != STATUS_SETTLING:
        raise _settled_elsewhere(db)
    locked, seller_id, commission = order.locked_price_cents, order.seller_id, order.commission_cents
    db.rollback()                            # end the read: the rail is called OUTSIDE any transaction of this session
    try:
        # order_id IS the rail's idempotency reference: a repeated call for one order is one obligation / one
        # collection (payment_rail.PaymentRail). The commission is never collected on an obligation that failed.
        obligation = rail.record_obligation(order_id=order_id, locked_price_cents=locked, seller_id=seller_id)
        commission_res = (rail.collect_commission(order_id=order_id, commission_cents=commission)
                          if obligation.ok else None)
    except Exception as exc:                 # noqa: BLE001 - whatever the rail raised, its outcome is UNKNOWN
        logger.exception("settlement of order %s: the rail raised; the order stays SETTLING", order_id)
        raise RailUnavailableError(
            "settlement-in-progress: the payment rail did not answer; send the same request again") from exc
    ok = bool(obligation.ok and commission_res is not None and commission_res.ok)
    return _record_settlement(db, order_id, ok, obligation.ref, user_uuid, actor_kind, scope, idem_key, fingerprint)


def _record_settlement(db: Session, order_id: str, ok: bool, rail_ref: str | None, user_uuid: str, actor_kind: str,
                       scope: str, idem_key: str, fingerprint: str) -> Order:
    """Step 3 of ``_settle``: record the rail's answer ONCE. The order row is locked first and judged as then read:
    a request that finds it no longer SETTLING (another request recorded the answer) records nothing."""
    order = (db.query(Order).filter(Order.id == order_id).populate_existing().with_for_update().one_or_none())
    if order is None or order.status != STATUS_SETTLING:
        raise _settled_elsewhere(db)
    commission = order.commission_cents
    if ok:
        _cas(db, order, expected_status=STATUS_SETTLING, expected_version=order.version, changes={
            "status": STATUS_SETTLED,
            "rail_ref": rail_ref,
        })
        settle_ok = _append_event(db, order, event_type="settle_ok", actor="system",
                                  actor_uuid=None, amount_cents=commission)
        # Issue the immutable digital receipt (§8) in THIS transaction — a receipt exists iff
        # the sale settled. Bound to the settle_ok event's row_hash (the order's chain tip) so
        # it is verifiable against the tamper-evident event log. Idempotent on re-settle.
        receipts.issue_receipt(db, order, chain_tip_hash=settle_ok.row_hash)
    else:
        # nothing was sold: the unit goes back BEFORE the order leaves SETTLING (the buyer's stock policy,
        # core/rls.py pe_buyer_stock_update, reads the order's state)
        _return_unit(db, order, user_uuid, actor_kind)
        _cas(db, order, expected_status=STATUS_SETTLING, expected_version=order.version, changes={
            "status": STATUS_SETTLEMENT_FAILED,
        })
        _append_event(db, order, event_type="settle_fail", actor="system",
                      actor_uuid=None, amount_cents=commission)

    _record_idem(db, scope, idem_key, order.id, 200, fingerprint)
    db.commit()
    db.refresh(order)
    return order


def _settled_elsewhere(db: Session) -> ConflictError:
    """Another request recorded this settlement while this one was at the rail. The refusal a request that lost
    the order's version check has always had — ``settle`` then answers a request under the SAME key with the first
    request's order (H16-08) and tells any other that the order changed. Nothing of this request is pending."""
    db.rollback()
    return ConflictError("Order changed concurrently; reload and retry")


# ----------------------------- TTL sweep (run by the expiry_sweeper process) -----------------------------

def expire_stale(db: Session, *, now: datetime | None = None) -> int:
    """Expire pending negotiations older than the TTL — and (H17-B3, 2026-12-23) LOCKED prices whose time has
    passed (``Order.lock_expires_at``: a fixed-price order is locked the moment it is opened and was never expired; a
    lock taken at a flash price was kept for ever). Returns the count actually expired.

    Run periodically by ``services.expiry_sweeper`` (a standalone process). Designed for safe
    concurrency with live user transitions:

      * **Each expiry commits independently.** A pending order a user accepts/cancels in the
        same instant loses the CAS race here — and ``_cas`` calls ``db.rollback()`` on a lost
        race, which rolls back the WHOLE session transaction. If the loop committed only once at
        the end, that single conflict would silently discard EVERY prior (successful) expiry in
        the batch. So we commit per order: each expiry is durable before the next is attempted,
        and a conflict rolls back only that one order's (empty) change. ``count`` is then the
        true number persisted.
      * **Conflicts are expected, not errors.** A lost CAS (concurrent accept/cancel) or a row
        already expired by an overlapping sweep is skipped — the user/other-sweep handled it.

    Re-reads the candidate ``(status, version)`` per row inside the loop is unnecessary: the CAS
    WHERE clause already guards on the version we read, so a stale read just yields a clean skip.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=settings.pending_ttl_seconds)
    stale = (
        db.query(Order)
        .filter(Order.status.in_(OPEN_STATUSES), Order.created_at < cutoff)
        .all()
    )
    # a locked order holds no stock (the unit is taken when the settlement begins) — it holds a PRICE. A settlement
    # that began (SETTLING) is not touched: its version moved, and this role does not reach it (core/rls.py).
    stale += (
        db.query(Order)
        .filter(Order.status == STATUS_PRICE_LOCKED, Order.lock_expires_at.isnot(None),
                Order.lock_expires_at <= now)
        .all()
    )
    count = 0
    for order in stale:
        try:
            _cas(db, order, expected_status=order.status, expected_version=order.version,
                 changes={"status": STATUS_EXPIRED})
        except ConflictError:
            # A concurrent transition (user accept/cancel, or an overlapping sweep) won. _cas
            # already rolled back this order's change; nothing of ours is pending. Skip it.
            continue
        _append_event(db, order, event_type="expire", actor="system",
                      actor_uuid=None, amount_cents=None)
        # Commit THIS expiry before moving on, so a conflict on a later order can never roll it
        # back. Per-order durability is the whole point of the sweep being concurrency-safe.
        db.commit()
        count += 1
    return count
