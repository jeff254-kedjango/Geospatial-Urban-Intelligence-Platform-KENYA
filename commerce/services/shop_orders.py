"""Shop orders (M9 / WP-C9, F-23): a basket becomes ONE multi-line order with a FULFILMENT state machine.

LEGACY ORDERS AND SHOP ORDERS (the contract: docs/commerce/shop-operations.md §9.6). The legacy ``orders`` aggregate
(models/order.py, services/settlement.py) is one listing, a price negotiation and the 3 % settlement: it is
unchanged. A SHOP ORDER is what a basket becomes: many lines, each with its price snapshot, moving through
fulfilment states. It is NOT money: no payment, receipt, commission, settlement or financial record is created
here, and ``delivered`` / ``collected`` do not mean paid (WP-C10 attaches payment to a shop order).

CHECKOUT — one transaction, all or nothing:
  1. the basket row is locked (a second checkout of the same basket waits, then finds it checked out);
  2. every line is priced by the server (services/pricing.py) — the client sends no price;
  3. the order and its lines (the price snapshot) are written;
  4. the stock of every line is DECREMENTED (services/inventory.py ``change_units``: one conditional statement per
     unit in a fixed lock order; a unit that would go below zero refuses the whole checkout — no overselling under
     concurrency) and one ``sale`` ledger row per line is written;
  5. the first history row (``placed``), the idempotency row and the basket's ``checked_out`` state.
A retry with the same ``Idempotency-Key`` returns the first order and changes nothing.

THE FULFILMENT MACHINE (the server's; the database guard of core/rls_operations.py repeats it):

    placed → accepted → prepared → ready → collected                 (collection)
                                         → dispatched → delivered    (delivery)
    placed | accepted | prepared | ready → cancelled   (reason and responsible person mandatory; the stock of every
                                                        line is returned with a compensating ledger row)

CLOSED-SHOP ACCEPTANCE (Owner instruction of 2026-12-20; services/order_acceptance.py). An order placed while the shop
is CLOSED (server evaluation at checkout) is ``placed`` with an ``acceptance_deadline`` (placed + 5 minutes): the shop
accepts it (``placed → accepted``) only before the deadline, may decline it (the cancellation, with a reason), and
once the deadline passes the SYSTEM cancels it — exactly once, its stock returned, the buyer told. Every read and
write of orders first settles, lazily, the visible orders whose deadline has passed. Every cancellation the buyer did
not make itself writes the buyer's notice in its own transaction.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import permissions as perms
from PE.commerce.core.database import utcnow
from PE.commerce.models.operations import (
    ACTOR_CUSTOMER, BASKET_ACTIVE, BASKET_CHECKED_OUT, Basket, FULFILMENT_COLLECTION, FULFILMENT_DELIVERY,
    FULFILMENT_METHODS, ORDER_ACCEPTED, ORDER_CANCELLABLE, ORDER_CANCELLED, ORDER_COLLECTED, ORDER_DELIVERED,
    ORDER_DISPATCHED, ORDER_EVENT_NOTE, ORDER_NOTE_LIMIT, ORDER_PLACED, ORDER_PREPARED, ORDER_READY, ORDER_STATES,
    ORDER_TERMINAL,
    ORDER_TOTAL_MAX_CENTS, REASON_ORDER_CANCELLED, REASON_SALE, REF_SHOP_ORDER, ShopOrder, ShopOrderEvent,
    ShopOrderLine,
)
from PE.commerce.models.seller import Shop
from PE.commerce.services import baskets, branches, inventory, operations, order_acceptance
from PE.commerce.services.operations import OperationError

ROLE_CUSTOMER, ROLE_SHOP = "customer", "shop"
FINANCIAL_STATE_NONE = "none"          # no financial record yet (WP-C10 owns payment and financial records)


def transitions_from(status: str, method: str) -> tuple[str, ...]:
    """The states a shop order may move to from ``status`` (cancellation included where it is allowed)."""
    if status == ORDER_PLACED:
        return (ORDER_ACCEPTED, ORDER_CANCELLED)
    if status == ORDER_ACCEPTED:
        return (ORDER_PREPARED, ORDER_CANCELLED)
    if status == ORDER_PREPARED:
        return (ORDER_READY, ORDER_CANCELLED)
    if status == ORDER_READY:
        return ((ORDER_COLLECTED,) if method == FULFILMENT_COLLECTION else (ORDER_DISPATCHED,)) + (ORDER_CANCELLED,)
    if status == ORDER_DISPATCHED:
        return (ORDER_DELIVERED,)
    return ()


# ----------------------------- shapes -----------------------------

def _events(db: Session, order_id: str) -> list[ShopOrderEvent]:
    return db.query(ShopOrderEvent).filter(ShopOrderEvent.order_id == order_id).order_by(ShopOrderEvent.seq).all()


def financial_state_of(db: Session, shop_order_id: str) -> str:
    """The financial state WORD of a shop order as its last financial record left it (``none``: no record) — WP-C10
    stays the source of truth; nothing here writes or copies a financial record. PostgreSQL: through the
    owner-owned view ``commerce_shop_order_financial_states`` (core/rls_financial.py), which answers only for the
    order's customer and the shop's people — so a member who may not read financial records still sees "paid".
    SQLite (tests / development): the last record's state."""
    from sqlalchemy import text
    if db.get_bind().dialect.name == "postgresql":
        state = db.execute(text("SELECT financial_state FROM commerce_shop_order_financial_states "
                                "WHERE shop_order_id = :o"), {"o": str(shop_order_id)}).scalar()
        return state or FINANCIAL_STATE_NONE
    from PE.commerce.models.finance import FinancialRecord
    state = db.query(FinancialRecord.state_after).filter(FinancialRecord.shop_order_id == str(shop_order_id)).order_by(
        FinancialRecord.seq.desc()).limit(1).scalar()
    return state or FINANCIAL_STATE_NONE


def financial_states_of(db: Session, order_ids: list[str]) -> dict[str, str]:
    """``financial_state_of`` for a PAGE of orders in ONE statement (the same view / the same last record)."""
    from sqlalchemy import bindparam, text
    if not order_ids:
        return {}
    if db.get_bind().dialect.name == "postgresql":
        stmt = text("SELECT shop_order_id, financial_state FROM commerce_shop_order_financial_states "
                    "WHERE shop_order_id IN :ids").bindparams(bindparam("ids", expanding=True))
        return {str(o): state or FINANCIAL_STATE_NONE for o, state in db.execute(stmt, {"ids": order_ids})}
    from PE.commerce.models.finance import FinancialRecord
    out: dict[str, str] = {}
    for o, state in db.query(FinancialRecord.shop_order_id, FinancialRecord.state_after).filter(
            FinancialRecord.shop_order_id.in_(order_ids)).order_by(FinancialRecord.seq):
        out[str(o)] = state                              # ascending seq: the last one stays
    return out


def page_context(db: Session, rows: list[ShopOrder]) -> dict:
    """What ``order_out`` reads beside each order, for a whole PAGE in three statements (H16-15, 2026-12-22: the
    order lists asked three statements PER ORDER — the shop's name, the financial state, the history row of a
    cancellation — so a seller's page of 100 orders cost 300 round trips under the shop's busiest screen)."""
    ids = [str(r.id) for r in rows]
    shop_ids = list({str(r.shop_id) for r in rows})
    names = {str(i): n for i, n in db.query(Shop.id, Shop.name).filter(Shop.id.in_(shop_ids)).all()} if rows else {}
    cancelled = [str(r.id) for r in rows if order_acceptance.reads_cancellation_origin(r)]
    origins = {str(o): f for o, f in db.query(ShopOrderEvent.order_id, ShopOrderEvent.from_status).filter(
        ShopOrderEvent.order_id.in_(cancelled), ShopOrderEvent.event == ORDER_CANCELLED)} if cancelled else {}
    return {"shop_names": names, "financial_states": financial_states_of(db, ids), "cancelled_from": origins}


def order_out(db: Session, order: ShopOrder, *, viewer: str, authority=None, full: bool = True,
              context: Optional[dict] = None) -> dict:
    """``viewer``: 'customer' (the buyer: the shop's people are shown as "shop") or 'member' (``authority``: what
    this member may do next). ``context``: ``page_context`` of the page this order is on (a list); None → read here."""
    member = viewer == "member"
    lines = history = None
    if full:
        rows = db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order.id).order_by(
            ShopOrderLine.position, ShopOrderLine.id).all()
        lines = [{"line_id": str(r.id), "listing_id": str(r.listing_id), "variant_id": r.variant_id,
                  "title": r.title, "variant_name": r.variant_name, "quantity": int(r.quantity),
                  "list_price_cents": int(r.list_price_cents), "unit_price_cents": int(r.unit_price_cents),
                  "offer": {"kind": r.offer_kind, "id": r.offer_id, "name": r.offer_name} if r.offer_kind else None,
                  "discount_cents": int(r.discount_cents), "line_total_cents": int(r.line_total_cents)}
                 for r in rows]
        history = []
        for e in _events(db, str(order.id)):
            by_customer = e.actor_role == ROLE_CUSTOMER
            history.append({"seq": int(e.seq), "event": e.event, "from_status": e.from_status,
                            "to_status": e.to_status,
                            "actor_role": e.actor_role if (member or by_customer) else ROLE_SHOP,
                            "actor_user_uuid": e.actor_user_uuid if (member or by_customer) else None,
                            "note": e.note, "at": e.created_at})
    at = order_acceptance.now()
    oid = str(order.id)
    if context is not None:
        acceptance = order_acceptance.acceptance_of(db, order, at, cancelled_from=context["cancelled_from"].get(oid))
    else:
        acceptance = order_acceptance.acceptance_of(db, order, at)
    allowed = list(transitions_from(order.fulfilment_status, order.fulfilment_method))
    if order_acceptance.is_expired_unsettled(order, at):
        allowed = []                                     # the system's cancellation is due: nothing else may happen
    if member:
        permitted = []
        for state in allowed:
            key = "sales.order.cancel" if state == ORDER_CANCELLED else "sales.fulfilment.update"
            if authority is not None and authority.outcome(key) == perms.ALLOWED:
                permitted.append(state)
        allowed = permitted
    else:
        allowed = [ORDER_CANCELLED] if ORDER_CANCELLED in allowed and order.fulfilment_status == ORDER_PLACED else []
    cancellation = None
    if order.fulfilment_status == ORDER_CANCELLED:
        by_customer = order.cancelled_role == ROLE_CUSTOMER
        cancellation = {"reason": order.cancel_reason,
                        "by_role": order.cancelled_role if (member or by_customer) else ROLE_SHOP,
                        "by_user_uuid": order.cancelled_by if (member or by_customer) else None,
                        "at": order.cancelled_at}
    if context is not None:
        shop_name = context["shop_names"].get(str(order.shop_id))
        financial_state = context["financial_states"].get(oid, FINANCIAL_STATE_NONE)
    else:
        shop_name = db.query(Shop.name).filter(Shop.id == order.shop_id).scalar()
        financial_state = financial_state_of(db, order.id)
    return {"id": str(order.id), "shop_id": str(order.shop_id), "business_id": str(order.business_id),
            "shop_name": shop_name, "fulfilment_method": order.fulfilment_method,
            "fulfilment_status": order.fulfilment_status, "currency": order.currency,
            "subtotal_cents": int(order.subtotal_cents), "discount_cents": int(order.discount_cents),
            "total_cents": int(order.total_cents), "line_count": int(order.line_count),
            "customer_note": order.customer_note, "lines": lines, "allowed_transitions": allowed,
            "cancellation": cancellation, "history": history, "financial_state": financial_state,
            "acceptance": acceptance,
            "created_at": order.created_at, "updated_at": order.updated_at,
            "buyer_uuid": order.buyer_uuid if member else None, "buyer_name": order.buyer_name if member else None}


# ----------------------------- checkout -----------------------------

def _append_event(db: Session, order: ShopOrder, event: str, *, actor_user_uuid: str, actor_role: str,
                  from_status: Optional[str] = None, to_status: Optional[str] = None,
                  note: Optional[str] = None) -> None:
    last = db.query(ShopOrderEvent.seq).filter(ShopOrderEvent.order_id == order.id).order_by(
        ShopOrderEvent.seq.desc()).first()
    db.add(ShopOrderEvent(order_id=str(order.id), shop_id=str(order.shop_id), seq=(last[0] + 1) if last else 0,
                          event=event, from_status=from_status, to_status=to_status,
                          actor_user_uuid=actor_user_uuid, actor_role=actor_role,
                          note=(note or None), created_at=utcnow()))
    db.flush()


def checkout(db: Session, user_uuid: str, user_name: str, shop_id: str, *, fulfilment_method: str,
             customer_note: Optional[str], idem_key: str) -> tuple[dict, bool]:
    """POST /shops/{shop_id}/basket/checkout → (order, replayed)."""
    scope = operations.scope("shop-order", user_uuid, shop_id)
    # H17-F1: the key stands for THIS request — the fulfilment method and the note; never the basket's contents (the
    # retry of a checkout whose answer was lost finds the basket checked out and is still the same request)
    fingerprint = operations.fingerprint("shop-order", shop_id=shop_id, fulfilment_method=fulfilment_method,
                                         customer_note=(customer_note or "").strip() or None)
    first = operations.replayed(db, scope, idem_key, fingerprint)
    if first is not None:
        return _mine(db, user_uuid, first), True
    shop = operations.shop_or_404(db, shop_id)
    baskets.refuse_own_shop(db, user_uuid, shop)
    if fulfilment_method not in FULFILMENT_METHODS:
        raise OperationError(422, "fulfilment-method-unknown")
    offered = branches.fulfilment_of(db, shop_id)
    if not offered["collection_offered" if fulfilment_method == FULFILMENT_COLLECTION else "delivery_offered"]:
        raise OperationError(409, "fulfilment-method-not-offered")
    basket = baskets.active_basket(db, user_uuid, shop_id, for_update=True)
    now = order_acceptance.now()
    priced = baskets.priced_lines(db, basket, now) if basket is not None else []
    if not priced:
        db.rollback()
        # a concurrent request with the same key may have just checked this basket out
        first = operations.replayed(db, scope, idem_key, fingerprint)
        if first is not None:
            return _mine(db, user_uuid, first), True
        raise OperationError(409, "basket-empty")
    broken = [p for p in priced if p["problem"] == baskets.PROBLEM_UNAVAILABLE]
    if broken:
        db.rollback()
        raise OperationError(409, "basket-unavailable", lines=[_problem(p) for p in broken])
    currencies = {p["listing"].currency for p in priced}
    if len(currencies) != 1:
        db.rollback()
        raise OperationError(409, "basket-mixed-currency")
    # closed-shop acceptance: the SERVER evaluates the shop's hours at this instant (never the device clock)
    acceptance_deadline = order_acceptance.deadline_at_checkout(db, str(shop.id), now)
    subtotal = sum(p["price"].list_price_cents * int(p["line"].quantity) for p in priced)
    total = sum(p["price"].unit_price_cents * int(p["line"].quantity) for p in priced)
    if subtotal > ORDER_TOTAL_MAX_CENTS:
        # H16-12: no column could hold it and no payment could ever record it — refused here, with the limit, instead
        # of PostgreSQL's "integer out of range" (a 500) or, on SQLite, an order nothing could pay
        db.rollback()
        raise OperationError(409, "order-total-too-large", max_total_cents=ORDER_TOTAL_MAX_CENTS)
    order = ShopOrder(
        shop_id=str(shop.id), business_id=str(shop.business_id), buyer_uuid=user_uuid,
        buyer_name=(user_name or "").strip()[:255] or basket.customer_name, basket_id=str(basket.id),
        fulfilment_method=fulfilment_method, fulfilment_status=ORDER_PLACED, currency=currencies.pop(),
        subtotal_cents=subtotal, discount_cents=subtotal - total, total_cents=total, line_count=len(priced),
        customer_note=(customer_note or "").strip() or None, created_at=now, updated_at=now,
        acceptance_deadline=acceptance_deadline)
    db.add(order)
    db.flush()
    order_id = str(order.id)
    movements = []
    for position, p in enumerate(priced):
        line, listing, variant, price = p["line"], p["listing"], p["variant"], p["price"]
        db.add(ShopOrderLine(
            order_id=order_id, shop_id=str(shop.id), listing_id=str(listing.id),
            variant_id=str(variant.id) if variant is not None else None, position=position, title=listing.title,
            variant_name=variant.name if variant is not None else None, quantity=int(line.quantity),
            list_price_cents=price.list_price_cents, unit_price_cents=price.unit_price_cents,
            offer_kind=price.kind, offer_id=price.offer_id, offer_name=price.name,
            discount_cents=price.discount_cents, line_total_cents=price.unit_price_cents * int(line.quantity)))
        movements.append(inventory.Movement(
            str(shop.business_id), str(shop.id), str(listing.id), str(variant.id) if variant is not None else None,
            -int(line.quantity), REASON_SALE, user_uuid, ACTOR_CUSTOMER, REF_SHOP_ORDER, order_id))
    db.flush()                                           # the order and its lines exist before any stock moves
    line_keys = {m.key: p for m, p in zip(movements, priced)}
    # EVERYTHING OF THE ORDER THAT IS NOT STOCK IS WRITTEN FIRST — the first history row, the shop's notice, the
    # basket's state, the idempotency row: rows only this customer touches — and the stock is moved LAST, right before
    # the commit (H16-20, 2026-12-22). A unit's row lock is held until the commit and every other buyer of that unit
    # waits for it: with the stock moved first, each checkout kept the shop's hot rows locked across ten more
    # statements, and twenty simultaneous checkouts of the same few items queued behind one another for seconds
    # (measured: docs/commerce/concurrency-and-load.md). A refused stock move still rolls ALL of it back.
    basket_id = str(basket.id)
    _append_event(db, order, ORDER_PLACED, actor_user_uuid=user_uuid, actor_role=ROLE_CUSTOMER,
                  to_status=ORDER_PLACED)
    if acceptance_deadline is not None:
        order_acceptance.notify_shop_awaiting(db, order)
    db.execute(update(Basket).where(Basket.id == basket_id, Basket.status == BASKET_ACTIVE)
               .values(status=BASKET_CHECKED_OUT, shop_order_id=order_id, updated_at=now)
               .execution_options(synchronize_session=False))
    operations.remember(db, scope, idem_key, order_id, 201, fingerprint)
    try:
        inventory.change_units(db, movements, rows_wanted=False)   # (flushes what is pending, then locks the units)
    except inventory.InsufficientStock as exc:
        db.rollback()                                    # nothing of this checkout stays: no order, no stock moved
        from PE.commerce.models.operations import item_key
        short = line_keys[item_key(exc.listing_id, exc.variant_id)]
        raise OperationError(409, "insufficient-stock", lines=[_problem(short, baskets.PROBLEM_STOCK)])
    except IntegrityError:
        # the idempotency row was refused when it was written (before the stock moved): this key already stands for
        # a committed checkout — answer with that order, exactly as at commit (``commit_or_replay``)
        db.rollback()
        first = operations.replayed(db, scope, idem_key, fingerprint)
        if first is None:
            raise
        return _mine(db, user_uuid, first), True
    first = operations.commit_or_replay(db, scope, idem_key, fingerprint)
    if first is not None:
        return _mine(db, user_uuid, first), True
    return _mine(db, user_uuid, order_id), False


def _problem(priced: dict, problem: Optional[str] = None) -> dict:
    view = priced["view"]
    return {"line_id": view["line_id"], "listing_id": view["listing_id"], "variant_id": view["variant_id"],
            "problem": problem or priced["problem"]}


# ----------------------------- reads -----------------------------

def _mine(db: Session, user_uuid: str, order_id: str) -> dict:
    order = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order_out(db, order, viewer="customer")


def mine(db: Session, user_uuid: str, order_id: str) -> dict:
    order_acceptance.settle_due(db, lambda q: q.filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid))
    return _mine(db, user_uuid, order_id)


def _page(q, limit: int, cursor: Optional[str]):
    before = operations.decode_cursor(cursor, 2)
    if before is not None:
        when = inventory._dt(before[0])
        q = q.filter(or_(ShopOrder.created_at < when, (ShopOrder.created_at == when) & (ShopOrder.id < before[1])))
    rows = q.order_by(ShopOrder.created_at.desc(), ShopOrder.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    return rows, (operations.encode_cursor(rows[-1].created_at.isoformat(), rows[-1].id) if more and rows else None)


def _awaiting_filter(q, awaiting: bool):
    """Only the orders awaiting the shop's acceptance right now (closed-shop acceptance)."""
    if not awaiting:
        return q
    return q.filter(ShopOrder.fulfilment_status == ORDER_PLACED, ShopOrder.acceptance_deadline.isnot(None),
                    ShopOrder.acceptance_deadline > order_acceptance.now())


def _status_filter(q, status: Optional[str]):
    if status is None:
        return q
    if status not in ORDER_STATES:
        raise OperationError(422, "state-unknown")
    return q.filter(ShopOrder.fulfilment_status == status)


def my_orders(db: Session, user_uuid: str, *, status: Optional[str] = None, limit: int = 20,
              cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    order_acceptance.settle_due(db, lambda q: q.filter(ShopOrder.buyer_uuid == user_uuid))
    q = _status_filter(db.query(ShopOrder).filter(ShopOrder.buyer_uuid == user_uuid), status)
    rows, next_cursor = _page(q, limit, cursor)
    context = page_context(db, rows)
    return [order_out(db, r, viewer="customer", full=False, context=context) for r in rows], next_cursor


def shop_orders(db: Session, authority, *, status: Optional[str] = None, limit: int = 20,
                cursor: Optional[str] = None, awaiting: bool = False) -> tuple[list[dict], Optional[str]]:
    order_acceptance.settle_due(db, lambda q: q.filter(ShopOrder.shop_id == authority.shop_id))
    q = _awaiting_filter(_status_filter(db.query(ShopOrder).filter(ShopOrder.shop_id == authority.shop_id), status),
                         awaiting)
    rows, next_cursor = _page(q, limit, cursor)
    context = page_context(db, rows)
    return [order_out(db, r, viewer="member", authority=authority, full=False, context=context)
            for r in rows], next_cursor


def _locked(q):
    """The order row, LOCKED for this transaction and read as it is NOW (H16-06, 2026-12-22). Every write of an order
    — a move, a cancellation, a note — takes this lock first and decides on the row it then reads: two writers of one
    order run one after the other, each on the state the other left. Before, each decided on an unlocked read and
    the loser of the version check was told ``order-changed`` — so a customer's NOTE made a simultaneous acceptance
    fail (and the reverse), and three members noting one order at once lost two of the notes. The version check of
    the write (``_cas``) stays as the last line. Lock order: the order row first, then stock (``_cancel``)."""
    return q.populate_existing().with_for_update()


def _shop_order(db: Session, authority, order_id: str, *, for_update: bool = False) -> ShopOrder:
    q = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.shop_id == authority.shop_id)
    order = (_locked(q) if for_update else q).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order


def _my_order(db: Session, user_uuid: str, order_id: str, *, for_update: bool = False) -> ShopOrder:
    q = db.query(ShopOrder).filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid)
    order = (_locked(q) if for_update else q).one_or_none()
    if order is None:
        raise OperationError(404, "order-not-found")
    return order


def shop_order(db: Session, authority, order_id: str) -> dict:
    order_acceptance.settle_due(db, lambda q: q.filter(ShopOrder.id == order_id,
                                                       ShopOrder.shop_id == authority.shop_id))
    return order_out(db, _shop_order(db, authority, order_id), viewer="member", authority=authority)


# ----------------------------- transitions -----------------------------

def _window_closed(db: Session, order: ShopOrder, settle) -> None:
    """The order awaited the shop's acceptance and its deadline has passed: nothing the request left pending is kept,
    the system's cancellation is written (lazily, on the background-job credential) and the caller is told."""
    deadline = order.acceptance_deadline
    db.rollback()
    order_acceptance.settle_due(db, settle)
    raise OperationError(409, "acceptance-window-closed", deadline=deadline.isoformat() if deadline else None,
                         reason=order_acceptance.EXPIRY_REASON)


def _cas(db: Session, order: ShopOrder, changes: dict, *conditions) -> None:
    """Move the order under a version check: of two concurrent moves, one wins and the other is told to re-read.
    ``conditions``: more of the same statement's WHERE (the acceptance window)."""
    res = db.execute(update(ShopOrder).where(ShopOrder.id == order.id, ShopOrder.version == order.version,
                                             ShopOrder.fulfilment_status == order.fulfilment_status, *conditions)
                     .values(version=ShopOrder.version + 1, updated_at=utcnow(), **changes)
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()
        raise OperationError(409, "order-changed")


def advance(db: Session, authority, order_id: str, to: str, note: Optional[str] = None) -> dict:
    """POST …/shop-orders/{id}/fulfilment — a member moves the order ONE legal step. The state is validated against
    the machine here (and again by the database guard); a client cannot set an arbitrary state."""
    if to not in ORDER_STATES:
        raise OperationError(422, "state-unknown")
    if to == ORDER_CANCELLED:
        raise OperationError(409, "use-cancel-route")
    order = _shop_order(db, authority, order_id, for_update=True)
    at = order_acceptance.now()
    if order_acceptance.is_expired_unsettled(order, at):
        _window_closed(db, order, lambda q: q.filter(ShopOrder.id == order_id, ShopOrder.shop_id == authority.shop_id))
    current, allowed = order.fulfilment_status, transitions_from(order.fulfilment_status, order.fulfilment_method)
    if to not in allowed:
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": current, "to": to,
                                                           "allowed": [s for s in allowed if s != ORDER_CANCELLED]})
    # closed-shop acceptance: the acceptance holds only while the window is open — in the SAME conditional statement
    # as the move, so an acceptance and the system's cancellation can never both happen (one waits for the other's
    # row lock, re-reads, and changes nothing)
    window = (ShopOrder.acceptance_deadline.is_(None) | (ShopOrder.acceptance_deadline > at),) \
        if current == ORDER_PLACED else ()
    _cas(db, order, {"fulfilment_status": to}, *window)
    _append_event(db, order, to, actor_user_uuid=authority.user_uuid, actor_role=authority.role,
                  from_status=current, to_status=to, note=" ".join((note or "").split()) or None)
    db.commit()
    return shop_order(db, authority, order_id)


def _clean_reason(reason: Optional[str]) -> str:
    reason = " ".join((reason or "").split())
    if len(reason) < 3:
        raise OperationError(422, "reason-required")
    return reason[:300]


def _cancel(db: Session, order: ShopOrder, *, user_uuid: str, role: str, actor_kind: str, reason: str,
            notify_buyer: bool = False) -> None:
    """Cancel in ONE transaction: return every line's quantity to the unit it was taken from (a compensating
    ``order_cancelled`` ledger row each), then move the order — recording the reason and the responsible person."""
    current = order.fulfilment_status
    order_id, shop_id, business_id = str(order.id), str(order.shop_id), str(order.business_id)
    lines = db.query(ShopOrderLine).filter(ShopOrderLine.order_id == order_id).all()
    movements = [inventory.Movement(business_id, shop_id, str(ln.listing_id), ln.variant_id, int(ln.quantity),
                                    REASON_ORDER_CANCELLED, user_uuid, actor_kind, REF_SHOP_ORDER, order_id)
                 for ln in lines]
    version = order.version
    # the ORDER row is locked first (as the system's cancellation and the payment take it first): a cancellation
    # racing an acceptance window's end waits for the system's move, or the system for it — never a deadlock between
    # the order row and the stock rows
    if db.query(ShopOrder.id).filter(ShopOrder.id == order_id, ShopOrder.version == version,
                                     ShopOrder.fulfilment_status == current).with_for_update().first() is None:
        db.rollback()
        raise OperationError(409, "order-changed")
    try:
        inventory.change_units(db, movements, returning=True, rows_wanted=False)   # (an increase is never refused …)
    except inventory.InsufficientStock:
        # … but the DATABASE refuses a customer's stock return once the order is no longer `placed` (a concurrent
        # acceptance won the race: core/rls_operations.py): the order changed under this request
        db.rollback()
        raise OperationError(409, "order-changed")
    res = db.execute(update(ShopOrder).where(ShopOrder.id == order_id, ShopOrder.version == version,
                                             ShopOrder.fulfilment_status == current)
                     .values(version=ShopOrder.version + 1, updated_at=utcnow(), fulfilment_status=ORDER_CANCELLED,
                             cancel_reason=reason, cancelled_by=user_uuid, cancelled_role=role,
                             cancelled_at=utcnow())
                     .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        db.rollback()                                    # a concurrent move won: the stock return is undone with it
        raise OperationError(409, "order-changed")
    order = db.query(ShopOrder).populate_existing().filter(ShopOrder.id == order_id).one()
    _append_event(db, order, ORDER_CANCELLED, actor_user_uuid=user_uuid, actor_role=role, from_status=current,
                  to_status=ORDER_CANCELLED, note=reason)
    if notify_buyer:                                     # the Owner's rule: the buyer is told of every cancellation
        order_acceptance.notify_buyer_cancelled_by_shop(            # it did not make itself, in this transaction
            db, order, was_awaiting=current == ORDER_PLACED and order.acceptance_deadline is not None)
    db.commit()


def cancel_by_shop(db: Session, authority, order_id: str, reason: Optional[str]) -> dict:
    reason = _clean_reason(reason)
    order = _shop_order(db, authority, order_id, for_update=True)
    if order_acceptance.is_expired_unsettled(order):
        _window_closed(db, order, lambda q: q.filter(ShopOrder.id == order_id, ShopOrder.shop_id == authority.shop_id))
    if order.fulfilment_status not in ORDER_CANCELLABLE:
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": order.fulfilment_status, "to": ORDER_CANCELLED,
                                                           "allowed": []})
    _cancel(db, order, user_uuid=authority.user_uuid, role=authority.role,
            actor_kind=operations.actor_kind(authority), reason=reason, notify_buyer=True)
    return shop_order(db, authority, order_id)


def cancel_by_customer(db: Session, user_uuid: str, order_id: str, reason: Optional[str]) -> dict:
    reason = _clean_reason(reason)
    order = _my_order(db, user_uuid, order_id, for_update=True)
    if order_acceptance.is_expired_unsettled(order):
        _window_closed(db, order, lambda q: q.filter(ShopOrder.id == order_id, ShopOrder.buyer_uuid == user_uuid))
    if order.fulfilment_status != ORDER_PLACED:           # once accepted, the shop cancels
        db.rollback()
        raise OperationError(409, "invalid-transition", **{"from": order.fulfilment_status, "to": ORDER_CANCELLED,
                                                           "allowed": []})
    _cancel(db, order, user_uuid=user_uuid, role=ROLE_CUSTOMER, actor_kind=ACTOR_CUSTOMER, reason=reason)
    return _mine(db, user_uuid, order_id)


# ----------------------------- notes (F-25: operational assistance on an order) -----------------------------

def _note(db: Session, order: ShopOrder, *, user_uuid: str, role: str, note: Optional[str]) -> None:
    note = " ".join((note or "").split())
    if not note:
        raise OperationError(422, "note-required")
    if order_acceptance.is_expired_unsettled(order):
        oid = str(order.id)
        db.rollback()
        order_acceptance.settle_due(db, lambda q: q.filter(ShopOrder.id == oid))
        raise OperationError(409, "order-closed")
    if order.fulfilment_status in ORDER_TERMINAL:
        db.rollback()
        raise OperationError(409, "order-closed")
    if db.query(ShopOrderEvent.id).filter(ShopOrderEvent.order_id == order.id,
                                          ShopOrderEvent.event == ORDER_EVENT_NOTE).count() >= ORDER_NOTE_LIMIT:
        db.rollback()                                    # (counted under the order's row lock: exact — H16-18)
        raise OperationError(409, "order-notes-limit", limit=ORDER_NOTE_LIMIT)
    _cas(db, order, {})                                  # the version moves with every write of the history
    _append_event(db, order, ORDER_EVENT_NOTE, actor_user_uuid=user_uuid, actor_role=role, note=note[:500])
    db.commit()


def note_by_shop(db: Session, authority, order_id: str, note: Optional[str]) -> dict:
    _note(db, _shop_order(db, authority, order_id, for_update=True), user_uuid=authority.user_uuid,
          role=authority.role, note=note)
    return shop_order(db, authority, order_id)


def note_by_customer(db: Session, user_uuid: str, order_id: str, note: Optional[str]) -> dict:
    _note(db, _my_order(db, user_uuid, order_id, for_update=True), user_uuid=user_uuid, role=ROLE_CUSTOMER, note=note)
    return _mine(db, user_uuid, order_id)
