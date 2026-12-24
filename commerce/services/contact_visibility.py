"""Contact visibility (Owner direction of 2026-12-22): what a shop learns of a customer's phone number, and when.

    "when a user does transactions with the shop they can see the name of the buyer and partial phone numbers of the
     buyer … but when users subscribe to a shop … then their phone numbers can be seen by the shop … and they should
     be notified of this. They should however be told that they can always block, or unsubscribe … to withdraw this
     access / visibility."

It replaces the rule of 2026-12-17 (OD-25 / PRIV-SHOP-07: an account-wide setting; "following is not consent").

WHO HOLDS WHAT. The phone number is Weespas's (``users.phone``) and never enters this database. Weespas decides what
leaves it (weespas/services/contact_visibility.py, asked service to service — services/weespas_client.py):

  * TRANSACTION — the buyer of an order: the people who may read the shop's orders (``sales.order.read``) see the
    buyer's NAME and the PARTIAL number. Weespas masks it (one function, weespas/services/phone_masking.py); the full
    number is not in its answer.
  * SUBSCRIPTION — a follower of the shop: the people who hold ``customers.phone.read`` see the follower's NAME and
    FULL number in the shop's subscribers list, when ALL of these hold:
      1. the follower ACCEPTED THE NOTICE with this subscription (``phone_notice_version`` /
         ``phone_notice_accepted_at`` on its row — the current ``NOTICE_VERSION``, sent by the client only after the
         confirmation dialog; a follow request without it creates nothing);
      2. Weespas CONFIRMED that it recorded the grant of exactly this subscription and filed the follower's inbox
         notification (``phone_notified_at``);
      3. the subscription still exists when the answer is built (re-read after Weespas answered);
      4. Weespas's own grant for this subscription is active (not withdrawn, not blocked) — its decision, at the
         source.
    A subscription that existed before the rule has no notice: it exposes nothing until its follower accepts the
    one-time prompt (``my_visibility`` → ``undecided``) or unfollows.
  * WITHDRAWAL — unfollowing deletes the row (the next read does not ask for the number) and tells Weespas; blocking
    the shop (Weespas, the shop floor's block) ends the grant at the source at once, and a blocked shop cannot be
    followed (``shop-blocked``) until the person unblocks it.
  * EVERY DISCLOSURE of a full number is attributed: the route's permission is sensitive, and its
    ``permission_decisions`` row names the member, the shop, the time and the subscribers served — never a number.

Nothing here caches a number, a masked number or a name; nothing here logs one.
"""
from __future__ import annotations

import base64
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Optional

from sqlalchemy import and_, or_, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.core.rls_contact_visibility import STATEMENT_SETTING
from PE.commerce.models import aggregates
from PE.commerce.models.seller import Shop, ShopSubscription
from PE.commerce.services import weespas_client

logger = logging.getLogger(__name__)

# ----------------------------- the notice -----------------------------
# The text a person confirms before a subscription takes effect. Changing ANY word of it means a new version: an
# acceptance is of the text of its version.
NOTICE_VERSION = "2026-12-22"
SOURCE_SUBSCRIBE, SOURCE_EXISTING = "subscribe", "existing"
SOURCES = (SOURCE_SUBSCRIBE, SOURCE_EXISTING)
VISIBILITY_SCREEN = "/account/phone-visibility"

NOTICE = {
    "version": NOTICE_VERSION,
    "title": "This shop will see your phone number",
    "body": [
        "When you subscribe to a shop, the people who run it can see your full phone number, together with your "
        "name.",
        "You can withdraw this at any time: unsubscribe from the shop, or block it, and it can no longer see your "
        "number.",
        "Shops you only buy from never see your full number — only your name and a partly hidden number on the "
        "order.",
    ],
    "confirm_label": "Subscribe and share my number",
    "cancel_label": "Cancel",
    "existing": {
        "title": "Shops you follow and your phone number",
        "body": [
            "Subscribing to a shop now lets that shop see your full phone number, together with your name.",
            "You followed these shops before this change, so none of them can see your number. Choose for each one: "
            "keep following and let it see your number, or unfollow.",
            "You can unsubscribe from a shop or block it at any time to withdraw this.",
        ],
        "keep_label": "Keep following — they can see my number",
        "unfollow_label": "Unfollow",
    },
    "manage_path": VISIBILITY_SCREEN,
}

# what a follow answers about the number
VISIBLE, PENDING, NEEDS_NOTICE = "visible", "pending-notification", "needs-notice"

_MAX_SUBSCRIPTIONS_LISTED = 500         # one person's own list
_RETRY_PENDING_PER_READ = 20            # grants reported again in one read of the person's own list
SUBSCRIBERS_PAGE_MAX = 50
_FOLLOW_ATTEMPTS = 8                    # a follow racing unfollows of the same person (see ``follow``)


class FollowError(Exception):
    def __init__(self, status_code: int, code: str):
        super().__init__(code)
        self.status_code, self.code = status_code, code


@dataclass(frozen=True)
class FollowState:
    following: bool
    follower_count: int
    phone_visibility: Optional[str]         # None when not following


def notice() -> dict:
    return NOTICE


def _count(db: Session, shop_id: str) -> int:
    v = aggregates.shop_follower_counts
    return int(db.execute(select(v.c.followers).where(v.c.shop_id == shop_id)).scalar() or 0)


def visibility_of(row: Optional[ShopSubscription]) -> Optional[str]:
    if row is None:
        return None
    if row.phone_notice_accepted_at is None:
        return NEEDS_NOTICE
    return VISIBLE if row.phone_notified_at is not None else PENDING


def _own(db: Session, user_uuid: str, shop_id: str, *, lock: bool = False) -> Optional[ShopSubscription]:
    q = db.query(ShopSubscription).filter(ShopSubscription.user_uuid == user_uuid,
                                          ShopSubscription.shop_id == shop_id)
    if lock:
        q = q.populate_existing().with_for_update()
    return q.one_or_none()


def state_of(db: Session, user_uuid: str, shop_id: str) -> FollowState:
    row = _own(db, user_uuid, shop_id)
    return FollowState(row is not None, _count(db, shop_id), visibility_of(row))


# ----------------------------- follow / unfollow (the follower's own actions) -----------------------------

def _event_id(kind: str, subscription_id: str) -> str:
    return f"pv-{kind}:{subscription_id}"


# Weespas said ``granted`` but its confirmation could not be recorded here (no signed statement, or the database
# refused it): the subscription stays pending and exposes nothing; the next read of the follower retries.
UNCONFIRMED = "unconfirmed"


def _with_statement(db: Session, statement: str) -> None:
    """Carry Weespas's signed statement in THIS transaction (PostgreSQL: the consent guard verifies it —
    core/rls_contact_visibility.py). Transaction-local: gone at the commit / rollback."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT set_config(:n, :v, true)"), {"n": STATEMENT_SETTING, "v": statement})


def _record_confirmation(db: Session, subscription_id: str, user_uuid: str, statement: Optional[str]) -> bool:
    """Record Weespas's confirmation of ONE subscription — only with its signed statement (no statement: nothing is
    recorded). The database stamps the time and checks that the statement names this very row; a refusal leaves the
    subscription pending (never an error for the follower: its follow stands, it is just not confirmed yet)."""
    if not statement:
        logger.warning("contact_visibility.confirmation_without_statement subscription=%s", subscription_id)
        return False
    try:
        _with_statement(db, statement)
        # only the row that was reported, and only while its notice stands (an unfollow in between: no row)
        updated = db.query(ShopSubscription).filter(
            ShopSubscription.id == subscription_id, ShopSubscription.user_uuid == user_uuid,
            ShopSubscription.phone_notice_accepted_at.isnot(None),
            ShopSubscription.phone_notified_at.is_(None),
        ).update({ShopSubscription.phone_notified_at: utcnow()}, synchronize_session=False)
        db.commit()
    except DBAPIError as exc:
        db.rollback()
        if not _guard_refusal(exc):
            raise                       # (follow-up 2026-12-23) a database FAILURE is not a "pending" answer
        logger.warning("contact_visibility.confirmation_refused subscription=%s sqlstate=%s", subscription_id,
                       getattr(getattr(exc, "orig", None), "pgcode", None))
        return False
    if updated == 1:
        return True
    # nothing updated: either a simultaneous report confirmed it first (deterministic: confirmed) or the row is gone /
    # its notice was not accepted (not confirmed) — read it, never assume
    row = db.query(ShopSubscription.phone_notified_at).filter(ShopSubscription.id == subscription_id,
                                                             ShopSubscription.user_uuid == user_uuid).first()
    db.commit()
    return bool(row and row[0] is not None)


# The SQLSTATEs the consent guard and the statement verifier refuse with (core/rls_contact_visibility.py,
# ops/db/assertions.py): an ordinary "not confirmed" — everything else is a failure and propagates (503 upstream).
_REFUSAL_SQLSTATES = ("42501", "28000")


def _guard_refusal(exc: DBAPIError) -> bool:
    return getattr(getattr(exc, "orig", None), "pgcode", None) in _REFUSAL_SQLSTATES


def _report_grant(db: Session, *, subscription_id: str, user_uuid: str, shop_id: str, shop_name: str,
                  notice_version: str, accepted_at: datetime) -> Optional[str]:
    """Tell Weespas of the accepted notice of ONE subscription and record its confirmation. Returns Weespas's status
    (None: it did not answer — the subscription stays ``pending-notification`` and exposes nothing; ``unconfirmed``:
    it answered ``granted`` but its confirmation could not be recorded — likewise pending). ``blocked``: the person
    blocks this shop — the subscription is removed."""
    # M17 closure (2026-12-24): the proof Weespas signs is bound to the row's CURRENT grant generation and to the
    # shop's business — read now (a clear just before this call bumped the generation), no transaction held after.
    current = (db.query(ShopSubscription.phone_grant_generation, Shop.business_id)
               .join(Shop, Shop.id == ShopSubscription.shop_id)
               .filter(ShopSubscription.id == subscription_id, ShopSubscription.user_uuid == user_uuid).first())
    db.commit()
    if current is None:
        return None                                    # the subscription is gone (an unfollow in between)
    status, statement = weespas_client.phone_visibility_report({
        "event": "commerce.phone_visibility", "kind": "granted",
        "event_id": _event_id("grant", subscription_id), "user_uuid": user_uuid, "shop_id": shop_id,
        "shop_name": (shop_name or "")[:120], "subscription_ref": subscription_id,
        "notice_version": notice_version, "accepted_at": accepted_at.isoformat(),
        "grant_generation": int(current[0] or 0), "business_id": str(current[1])})
    if status == "granted":
        if not _record_confirmation(db, subscription_id, user_uuid, statement):
            return UNCONFIRMED
    elif status == "blocked":
        db.query(ShopSubscription).filter(ShopSubscription.id == subscription_id,
                                          ShopSubscription.user_uuid == user_uuid).delete(synchronize_session=False)
        db.commit()
    return status


def _insert_if_absent(db: Session, user_uuid: str, shop_id: str) -> None:
    """The subscription row of (person, shop), created unless it exists — decided by the unique index, so that any
    number of simultaneous follows leave ONE row and none of them fails."""
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        db.execute(pg_insert(ShopSubscription.__table__).values(
            id=str(uuid.uuid4()), user_uuid=user_uuid, shop_id=shop_id, created_at=utcnow(),
        ).on_conflict_do_nothing(index_elements=["user_uuid", "shop_id"]))
        return
    if _own(db, user_uuid, shop_id) is None:            # SQLite (development / tests): one writer at a time
        db.add(ShopSubscription(user_uuid=user_uuid, shop_id=shop_id))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()


def follow(db: Session, user_uuid: str, shop_id: str, *, notice_version: Optional[str],
           source: str = SOURCE_SUBSCRIBE) -> Optional[FollowState]:
    """Subscribe ``user_uuid`` to the shop WITH the accepted notice. None: no such shop (router → 404).

    ``notice_version`` must be the current one: the client sends it only after the person confirmed the notice. A
    request without it (an old client, a script) creates nothing — ``phone-notice-required``. Following a shop the
    person already follows is the same subscription (idempotent); if that subscription has no accepted notice yet (it
    predates the rule), this accepts it. One row per (person, shop), whatever arrives at once: the unique index
    decides the insert, and the row is locked while its notice is written."""
    shop = db.query(Shop).filter(Shop.id == shop_id).one_or_none()
    if shop is None:
        return None
    if notice_version != NOTICE_VERSION:
        raise FollowError(409, "phone-notice-required")
    if source not in SOURCES:
        source = SOURCE_SUBSCRIBE
    shop_name = shop.name
    row = None
    for _attempt in range(_FOLLOW_ATTEMPTS):
        _insert_if_absent(db, user_uuid, shop_id)
        row = _own(db, user_uuid, shop_id, lock=True)
        if row is not None:
            break
        # the row that made the insert a no-op was removed by a simultaneous unfollow before it could be locked:
        # once more — the next insert is this request's own row unless yet another follow / unfollow pair cuts in
        db.rollback()
    if row is None:
        raise FollowError(409, "follow-conflict")
    if row.phone_notice_accepted_at is None:
        row.phone_notice_version, row.phone_notice_accepted_at = NOTICE_VERSION, utcnow()
        row.phone_notice_source, row.phone_notified_at = source, None
    subscription_id, accepted_at, version = str(row.id), row.phone_notice_accepted_at, row.phone_notice_version
    confirmed = row.phone_notified_at is not None
    db.commit()
    if not confirmed:
        status = _report_grant(db, subscription_id=subscription_id, user_uuid=user_uuid, shop_id=shop_id,
                               shop_name=shop_name, notice_version=version, accepted_at=accepted_at)
        if status == "blocked":
            raise FollowError(409, "shop-blocked")
    return state_of(db, user_uuid, shop_id)


def unfollow(db: Session, user_uuid: str, shop_id: str) -> Optional[FollowState]:
    """Unsubscribe. The row is deleted in this transaction — from its commit on, no read of the shop asks for the
    person's number — and Weespas is told to end the grant (best effort: the grant names the subscription that no
    longer exists, so it can serve nothing either way). Idempotent. None: no such shop."""
    if db.query(Shop.id).filter(Shop.id == shop_id).first() is None:
        return None
    ids = [r.id for r in db.query(ShopSubscription.id).filter(ShopSubscription.user_uuid == user_uuid,
                                                               ShopSubscription.shop_id == shop_id)]
    db.query(ShopSubscription).filter(ShopSubscription.user_uuid == user_uuid,
                                      ShopSubscription.shop_id == shop_id).delete(synchronize_session=False)
    db.commit()
    for subscription_id in ids:
        weespas_client.phone_visibility_event({
            "event": "commerce.phone_visibility", "kind": "withdrawn",
            "event_id": _event_id("withdraw", str(subscription_id)), "user_uuid": user_uuid, "shop_id": shop_id,
            "subscription_ref": str(subscription_id)})
    return state_of(db, user_uuid, shop_id)


# ----------------------------- the follower's own view: who can see my number -----------------------------

def _shop_card(shop: Shop, development: Optional[bool]) -> dict:
    return {"shop_id": str(shop.id), "name": shop.name, "handle": shop.handle, "avatar_url": shop.avatar_url,
            "development_data": development}


def my_visibility(db: Session, user_uuid: str) -> dict:
    """Exactly which shops can see the caller's phone number now (``visible``), which subscriptions wait for
    Weespas's confirmation (``pending``) and which predate the rule and wait for the caller's decision
    (``undecided``). Reconciled with Weespas on every read:

      * a shop the person blocked → the subscription is removed (a block unsubscribes);
      * a confirmed subscription whose grant Weespas no longer holds → its confirmation is cleared and reported
        again (it is ``pending`` until Weespas confirms);
      * a pending subscription → reported again (at most 20 per read);
      * subscriptions that predate the rule → their follower is notified of the change, once.

    ``verified`` False: Weespas did not answer — the lists are this service's own record, and nothing was changed."""
    from PE.commerce.services import discovery

    rows = (db.query(ShopSubscription, Shop).join(Shop, Shop.id == ShopSubscription.shop_id)
            .filter(ShopSubscription.user_uuid == user_uuid)
            .order_by(ShopSubscription.created_at.desc(), ShopSubscription.id.desc())
            .limit(_MAX_SUBSCRIPTIONS_LISTED).all())
    snapshot = [{"id": str(sub.id), "shop_id": str(shop.id), "shop_name": shop.name, "card": None, "shop": shop,
                 "created_at": sub.created_at, "version": sub.phone_notice_version,
                 "accepted_at": sub.phone_notice_accepted_at, "notified_at": sub.phone_notified_at,
                 "change_notified_at": sub.phone_change_notified_at} for sub, shop in rows]
    synthetic = discovery.recorded_synthetic(db, {"shop": [s["shop_id"] for s in snapshot]}) if snapshot else set()
    for s in snapshot:
        s["card"] = _shop_card(s.pop("shop"), None if synthetic is None else ("shop", s["shop_id"]) in synthetic)
    db.commit()                                         # no transaction is held across the calls to Weespas

    states = weespas_client.phone_visibility_states(user_uuid, [s["shop_id"] for s in snapshot]) if snapshot else {}
    verified = states is not None
    if verified:
        retried = 0
        for s in list(snapshot):
            held = states.get(s["shop_id"]) or {}
            if held.get("state") == "blocked":
                db.query(ShopSubscription).filter(ShopSubscription.id == s["id"],
                                                  ShopSubscription.user_uuid == user_uuid
                                                  ).delete(synchronize_session=False)
                db.commit()
                snapshot.remove(s)
                continue
            if s["accepted_at"] is None:
                continue
            active = held.get("state") == "active" and held.get("subscription_ref") == s["id"]
            if s["notified_at"] is not None and not active:
                db.query(ShopSubscription).filter(ShopSubscription.id == s["id"],
                                                  ShopSubscription.user_uuid == user_uuid
                                                  ).update({ShopSubscription.phone_notified_at: None},
                                                           synchronize_session=False)
                db.commit()
                s["notified_at"] = None
            if s["notified_at"] is None and retried < _RETRY_PENDING_PER_READ:
                retried += 1
                status = _report_grant(db, subscription_id=s["id"], user_uuid=user_uuid, shop_id=s["shop_id"],
                                       shop_name=s["shop_name"], notice_version=s["version"],
                                       accepted_at=s["accepted_at"])
                if status == "granted":
                    s["notified_at"] = utcnow()
                elif status == "blocked":
                    snapshot.remove(s)
        legacy = [s for s in snapshot if s["accepted_at"] is None and s["change_notified_at"] is None]
        if legacy:
            status, statement = weespas_client.phone_visibility_report({
                "event": "commerce.phone_visibility", "kind": "rule_change",
                "event_id": f"pv-change:{NOTICE_VERSION}:{user_uuid}", "user_uuid": user_uuid})
            if status == "noted" and statement:
                # recorded only with Weespas's statement that it notified this person (the database checks it)
                try:
                    _with_statement(db, statement)
                    db.query(ShopSubscription).filter(
                        ShopSubscription.user_uuid == user_uuid, ShopSubscription.id.in_([s["id"] for s in legacy]),
                        ShopSubscription.phone_notice_accepted_at.is_(None),
                        ShopSubscription.phone_change_notified_at.is_(None),
                    ).update({ShopSubscription.phone_change_notified_at: utcnow()}, synchronize_session=False)
                    db.commit()
                except DBAPIError as exc:
                    db.rollback()
                    if not _guard_refusal(exc):
                        raise
                    logger.warning("contact_visibility.rule_change_record_refused sqlstate=%s",
                                   getattr(getattr(exc, "orig", None), "pgcode", None))

    def item(s: dict) -> dict:
        return {**s["card"], "subscribed_at": s["created_at"], "notice_version": s["version"],
                "notice_accepted_at": s["accepted_at"], "confirmed_at": s["notified_at"]}

    return {
        "notice": NOTICE, "verified": verified,
        "visible": [item(s) for s in snapshot if s["accepted_at"] is not None and s["notified_at"] is not None],
        "pending": [item(s) for s in snapshot if s["accepted_at"] is not None and s["notified_at"] is None],
        "undecided": [item(s) for s in snapshot if s["accepted_at"] is None],
    }


# ----------------------------- the shop's view: its subscribers who share their number -----------------------------

def subscribers(db: Session, shop_id: str, *, limit: int = SUBSCRIBERS_PAGE_MAX,
                cursor: Optional[str] = None) -> dict:
    """One page of the shop's subscribers WHO SHARE THEIR NUMBER (newest first), each with the name and the full
    number Weespas answered, and the counts of the shop's subscriptions. A subscriber whose number is not visible
    (no accepted notice, not confirmed, withdrawn or blocked at the source, Weespas unreachable) is NOT listed and is
    told apart from nobody: the shop sees one number, ``not_sharing``.

    ``served``: the people whose full number is in the answer — the caller attributes exactly these."""
    limit = max(1, min(int(limit or SUBSCRIBERS_PAGE_MAX), SUBSCRIBERS_PAGE_MAX))
    q = db.query(ShopSubscription).filter(
        ShopSubscription.shop_id == shop_id, ShopSubscription.phone_notice_accepted_at.isnot(None),
        ShopSubscription.phone_notified_at.isnot(None))
    if cursor:
        try:
            stamp, _, last_id = base64.urlsafe_b64decode(cursor.encode("ascii") + b"==").decode("utf-8").partition("|")
            at = datetime.fromisoformat(stamp)
        except (ValueError, UnicodeError):
            raise FollowError(422, "cursor-invalid") from None
        q = q.filter(or_(ShopSubscription.phone_notified_at < at,
                         and_(ShopSubscription.phone_notified_at == at, ShopSubscription.id < last_id)))
    rows = q.order_by(ShopSubscription.phone_notified_at.desc(), ShopSubscription.id.desc()).limit(limit + 1).all()
    page, more = rows[:limit], len(rows) > limit
    candidates = [(r.user_uuid, str(r.id), r.created_at, r.phone_notice_accepted_at, r.phone_notified_at)
                  for r in page]
    total = _count(db, shop_id)
    next_cursor = (base64.urlsafe_b64encode(f"{candidates[-1][4].isoformat()}|{candidates[-1][1]}".encode("utf-8"))
                   .decode("ascii").rstrip("=") if more and candidates else None)
    # (No commit here: the caller's attribution row is written with this read's transaction. READ COMMITTED: the
    # re-read below sees every unfollow committed while Weespas answered.)

    answered = weespas_client.contacts(shop_id, full=[(u, ref) for u, ref, *_ in candidates]) if candidates else {}
    reachable = answered is not None
    answered = answered or {}
    # the subscriptions that STILL exist, read after Weespas answered: a person who unfollowed while the answer was
    # on its way is not in it
    alive = {str(i) for (i,) in db.query(ShopSubscription.id).filter(
        ShopSubscription.shop_id == shop_id, ShopSubscription.id.in_([ref for _u, ref, *_ in candidates]),
        ShopSubscription.phone_notified_at.isnot(None))} if candidates else set()
    items, served = [], []
    for user_uuid, ref, created_at, accepted_at, _notified in candidates:
        contact = answered.get(user_uuid)
        if ref not in alive or contact is None or not contact.phone:
            continue
        served.append(user_uuid)
        items.append({"subscription_id": ref, "name": contact.display_name or "Subscriber", "phone": contact.phone,
                      "subscribed_at": created_at, "notice_accepted_at": accepted_at})
    # how many share a number: the confirmed subscriptions, less those of this page the source did not serve — so
    # that the count and the list agree and a subscriber who withdrew at the source is not singled out by a gap
    sharing = max(0, int(db.query(ShopSubscription.id).filter(
        ShopSubscription.shop_id == shop_id, ShopSubscription.phone_notice_accepted_at.isnot(None),
        ShopSubscription.phone_notified_at.isnot(None)).count()) - (len(candidates) - len(items))) if reachable else 0
    return {"shop_id": shop_id, "items": items, "next_cursor": next_cursor, "subscriber_count": total,
            "sharing_count": sharing, "source_available": reachable, "served": served}


# ----------------------------- the shop's view of a buyer: name + partial number -----------------------------

def buyer_contacts(shop_id: str, buyer_uuids: Iterable[str]) -> dict[str, dict]:
    """{buyer uuid: {"name", "phone_masked"}} for the buyers of ``shop_id``'s orders — the name as the account holds
    it and the PARTIAL number, both from Weespas. A buyer Weespas does not answer for is absent (the caller shows the
    name the order recorded, and no number). Never a full number: Weespas is asked for the partial form only."""
    wanted = [u for u in dict.fromkeys(buyer_uuids) if u]
    if not wanted:
        return {}
    answered = weespas_client.contacts(shop_id, masked=wanted) or {}
    return {u: {"name": c.display_name or None, "phone_masked": c.phone_masked} for u, c in answered.items()}


def with_buyer_contacts(shop_id: str, payload):
    """PRESENTATION of a shop's order(s) to its members: add ``buyer_contact`` — {"name", "phone_masked"} — to a
    member-view order dict, or to every order of a page ({"items": [...]}). The name is the account's as Weespas
    holds it (falling back to the name the order recorded); the number is the PARTIAL one, or None when Weespas did
    not answer. An order without ``buyer_uuid`` (a customer's own view) is left untouched."""
    orders = payload.get("items") if isinstance(payload, dict) and "items" in payload else [payload]
    orders = [o for o in orders if isinstance(o, dict) and o.get("buyer_uuid")]
    if not orders:
        return payload
    known = buyer_contacts(shop_id, [o["buyer_uuid"] for o in orders])
    for o in orders:
        contact = known.get(o["buyer_uuid"]) or {}
        o["buyer_contact"] = {"name": contact.get("name") or o.get("buyer_name"),
                              "phone_masked": contact.get("phone_masked")}
    return payload


def legacy_buyer_contacts(db: Session, seller_user_uuid: str, orders: Iterable) -> dict[str, dict]:
    """{order id: {"name", "phone_masked"}} for the legacy single-listing orders (models/order.py) of which
    ``seller_user_uuid`` is the SELLER — never for an order the caller bought, never for somebody else's. One query
    for the seller, one for the listings' shops, one call to Weespas per shop."""
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.seller import Seller

    orders = list(orders)
    if not orders:
        return {}
    seller = db.query(Seller.id).filter(Seller.user_uuid == seller_user_uuid).first()
    if seller is None:
        return {}
    mine = [o for o in orders if o.seller_id == seller.id and o.buyer_uuid != seller_user_uuid]
    if not mine:
        return {}
    shops = dict(db.query(Listing.id, Listing.shop_id).filter(Listing.id.in_({o.listing_id for o in mine})).all())
    by_shop: dict[str, list] = {}
    for o in mine:
        by_shop.setdefault(str(shops.get(o.listing_id) or f"seller-{seller.id}"), []).append(o)
    out: dict[str, dict] = {}
    for shop_id, rows in by_shop.items():
        known = buyer_contacts(shop_id, [o.buyer_uuid for o in rows])
        for o in rows:
            contact = known.get(o.buyer_uuid) or {}
            out[str(o.id)] = {"name": contact.get("name"), "phone_masked": contact.get("phone_masked")}
    return out
