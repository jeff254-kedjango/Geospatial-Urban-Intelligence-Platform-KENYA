"""What a shop may learn of a person's phone number — decided HERE, where the number lives (Owner direction of
2026-12-22; it replaces the account-wide setting ``users.share_phone_with_shops`` of WP-C12, which is retired: no
code reads it, see ``RETIRED_SETTING``).

  * TRANSACTION. A shop the person placed an order with sees the person's NAME and the PARTIAL number
    (services/phone_masking.py ``mask_for_shop``). Commerce says which people are buyers of the asking shop; the
    full number is not in the answer, so it cannot reach the shop's browser.
  * SUBSCRIPTION. A shop the person subscribes to sees the FULL number — only while this service holds an ``active``
    grant for exactly that subscription (models/contact_visibility.py). A grant is made by ``grant`` alone: Commerce
    reports the subscription and the accepted notice (when, which version), and the SAME transaction files the
    person's inbox notification. No grant, another subscription's grant, a withdrawn or a blocked one → no number.
  * WITHDRAWAL. Unsubscribing (Commerce reports it; and Commerce stops asking the moment its row is gone) or blocking
    the shop (``on_customer_block``, called in the transaction that writes the block) ends it at once. While a block
    stands no grant is accepted: a blocked shop cannot be subscribed to again without the person unblocking it and
    accepting the notice anew.
  * Nothing else: no e-mail, no number for a person who neither bought from nor subscribed to the asking shop.

This module never logs a phone number, and puts none in a notification.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Iterable, Mapping, Optional, Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.models.contact_visibility import ACTIVE, BLOCKED, PARTY_SHOP, WITHDRAWN, PhoneVisibilityGrant
from PE.weespas.models.notification import Notification
from PE.weespas.models.user import User
from PE.weespas.services.phone_masking import mask_for_shop

logger = logging.getLogger(__name__)

EVENT = "commerce.phone_visibility"
KIND_PHONE_VISIBILITY = "phone_visibility"            # notifications.kind (extensible: no migration)
GRANTED, WITHDRAWN_KIND, RULE_CHANGE = "granted", "withdrawn", "rule_change"
EVENT_KINDS = (GRANTED, WITHDRAWN_KIND, RULE_CHANGE)
# Where the app shows "who can see my number" — every notification of this kind opens it (unsubscribe / block there).
VISIBILITY_SCREEN = "/account/phone-visibility"
SHOP_NAME_MAX = 60
# users.share_phone_with_shops (WP-C12, PRIV-SHOP-07 of 2026-12-17): RETIRED by the Owner direction of 2026-12-22.
# Per-subscription consent replaced it. The column stays (additive schema); revision c7d8e9f0a1b2 cleared it; nothing
# reads it, and the settings API no longer offers it.
RETIRED_SETTING = "share_phone_with_shops"
_NAMESPACE = uuid.UUID("5b0e2a7c-3f1d-5e4b-8a6f-0c0ffee0cc22")

# answers of ``grant`` / ``withdraw``
ST_GRANTED, ST_BLOCKED, ST_WITHDRAWN, ST_NOTED, ST_UNKNOWN, ST_SUPERSEDED = (
    "granted", "blocked", "withdrawn", "noted", "recipient-unknown", "superseded")

TEMPLATES: Mapping[str, tuple[str, str]] = {
    GRANTED: ("{shop} can now see your phone number",
              "You subscribed to {shop}, so the people who run it can see your full phone number. You can withdraw "
              "this at any time: unsubscribe from the shop or block it, and it can no longer see your number. Open "
              "“Who can see my number” to do either."),
    RULE_CHANGE: ("Shops you follow and your phone number",
                  "Subscribing to a shop now lets that shop see your phone number. The shops you already follow "
                  "cannot see it unless you agree. Open “Who can see my number” to keep following a shop and share "
                  "your number with it, or to unfollow it. You can unsubscribe or block a shop at any time to "
                  "withdraw this."),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """A timestamp as aware UTC (SQLite hands back naive values of what was stored as UTC)."""
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def notification_id(event_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{EVENT}:{event_id}"))


def _shop_label(name: Optional[str]) -> str:
    return " ".join(str(name or "").split())[:SHOP_NAME_MAX] or "A shop"


_I18N_KEYS = {GRANTED: "notify.phone_visibility.granted", RULE_CHANGE: "notify.phone_visibility.rule_change"}


def render(kind: str, shop_name: Optional[str], locale: Optional[str] = None) -> tuple[str, str]:
    """(title, body) of a notification — from the shop's name alone; never a phone number. M17-A4: in the recipient's
    chosen language (services/i18n_text.py — the source text is TEMPLATES, byte for byte)."""
    from PE.weespas.services import i18n_text
    shop = _shop_label(shop_name)
    base = _I18N_KEYS[kind]
    return i18n_text.text(f"{base}.title", locale, shop=shop)[:160], i18n_text.text(f"{base}.body", locale, shop=shop)


def _file_notification(db: Session, user_id: str, kind: str, event_id: str, shop_name: Optional[str]) -> bool:
    """Add the inbox notification of ``event_id`` to the transaction unless it exists. True = added."""
    nid = notification_id(event_id)
    if db.query(Notification.id).filter(Notification.id == nid).first() is not None:
        return False
    from PE.weespas.services import i18n_text
    title, body = render(kind, shop_name, i18n_text.locale_of(db, user_id))
    db.add(Notification(id=nid, user_id=user_id, kind=KIND_PHONE_VISIBILITY, title=title, body=body,
                        link=VISIBILITY_SCREEN))
    return True


def _locked(db: Session, user_id: str, shop_id: str) -> Optional[PhoneVisibilityGrant]:
    return db.query(PhoneVisibilityGrant).filter(
        PhoneVisibilityGrant.user_id == str(user_id), PhoneVisibilityGrant.party_kind == PARTY_SHOP,
        PhoneVisibilityGrant.party_id == str(shop_id)).populate_existing().with_for_update().one_or_none()


def _active_user(db: Session, user_id: str) -> Optional[User]:
    return db.query(User).filter(User.id == str(user_id), User.is_active.is_(True)).first()


# ----------------------------- Commerce reports: a subscription with its accepted notice -----------------------------

def grant(db: Session, *, user_id: str, shop_id: str, shop_name: Optional[str], subscription_ref: str,
          notice_version: str, accepted_at: Optional[datetime], event_id: str) -> str:
    """Record that ``shop_id`` may see the person's full number for THIS subscription, and notify the person — one
    transaction: there is no grant without its notification and no notification of a grant that was not made.
    ``blocked`` (nothing recorded, nothing notified) while the person blocks the shop. ``superseded`` (likewise) for
    a late report of a subscription OLDER than the one whose grant stands. Idempotent per subscription: a repeated
    report changes nothing and files nothing."""
    for attempt in (0, 1):
        if _active_user(db, user_id) is None:
            db.rollback()
            return ST_UNKNOWN
        try:
            row = _locked(db, user_id, shop_id)
            if row is not None and row.state == BLOCKED:
                db.rollback()
                return ST_BLOCKED
            if (row is not None and row.state == ACTIVE and row.subscription_ref != subscription_ref
                    and _utc(row.accepted_at) is not None and _utc(accepted_at) is not None
                    and _utc(accepted_at) < _utc(row.accepted_at)):
                # a LATE report of an older subscription (the person unsubscribed and subscribed again meanwhile,
                # and this report was overtaken): the grant of the newer subscription stands
                db.rollback()
                return ST_SUPERSEDED
            now = _now()
            if row is None:
                row = PhoneVisibilityGrant(user_id=str(user_id), party_kind=PARTY_SHOP, party_id=str(shop_id))
                db.add(row)
            if not (row.state == ACTIVE and row.subscription_ref == subscription_ref):
                row.state, row.subscription_ref, row.notice_version = ACTIVE, subscription_ref, notice_version
                row.accepted_at, row.granted_at, row.ended_at = accepted_at, now, None
            row.party_name, row.updated_at = _shop_label(shop_name)[:120], now
            _file_notification(db, str(user_id), GRANTED, event_id, shop_name)
            db.commit()
            return ST_GRANTED
        except IntegrityError:
            # a concurrent report (or the person's block) inserted the row, or the same notification, first — the
            # insert waited for that transaction and lost: read again, now behind the row's lock
            db.rollback()
            if attempt:
                raise
    return ST_GRANTED                                   # pragma: no cover - the loop returns or raises


def withdraw(db: Session, *, user_id: str, shop_id: str, subscription_ref: Optional[str]) -> str:
    """The person unsubscribed. Ends the grant of that subscription (or whatever grant stands, when Commerce names
    none). A block is left as it is. Idempotent."""
    row = _locked(db, user_id, shop_id)
    if row is not None and row.state == ACTIVE and (subscription_ref is None
                                                   or row.subscription_ref == subscription_ref):
        now = _now()
        row.state, row.ended_at, row.updated_at = WITHDRAWN, now, now
    db.commit()
    return ST_WITHDRAWN


def note_rule_change(db: Session, *, user_id: str, event_id: str) -> str:
    """The one notification that tells a person who followed shops BEFORE the rule what changed. Filed once."""
    if _active_user(db, user_id) is None:
        return ST_UNKNOWN
    _file_notification(db, str(user_id), RULE_CHANGE, event_id, None)
    try:
        db.commit()
    except IntegrityError:                              # a concurrent delivery of the same event filed it
        db.rollback()
    return ST_NOTED


# ----------------------------- the person blocks / unblocks a shop -----------------------------

def on_customer_block(db: Session, user_id: str, shop_id: str, on: bool) -> None:
    """Called by the shop floor IN THE TRANSACTION that writes (or removes) the person's block of a shop. A block
    ends whatever grant stands and refuses every new one; removing the block leaves the grant WITHDRAWN — the shop
    sees nothing until the person subscribes again and accepts the notice again. Does not commit."""
    row = _locked(db, user_id, shop_id)
    now = _now()
    if on:
        if row is None:
            values = dict(user_id=str(user_id), party_kind=PARTY_SHOP, party_id=str(shop_id), state=BLOCKED,
                          ended_at=now, updated_at=now)
            if db.get_bind().dialect.name == "postgresql":
                # a grant arriving at this instant may insert the row first: the primary key decides, nobody fails
                from sqlalchemy.dialects.postgresql import insert as pg_insert
                db.execute(pg_insert(PhoneVisibilityGrant.__table__).values(**values).on_conflict_do_nothing(
                    index_elements=["user_id", "party_kind", "party_id"]))
            else:
                db.add(PhoneVisibilityGrant(**values))
                db.flush()
            row = _locked(db, user_id, shop_id)
        if row.state != BLOCKED:
            row.state = BLOCKED
        row.ended_at, row.updated_at = row.ended_at or now, now
    elif row is not None and row.state == BLOCKED:
        row.state, row.updated_at = WITHDRAWN, now
    db.flush()


# ----------------------------- what Commerce is told -----------------------------

def states(db: Session, user_id: str, shop_ids: Iterable[str]) -> dict[str, dict]:
    """The grant state of one person towards each of ``shop_ids`` (absent: no row). For Commerce's reconciliation of
    the person's own "who can see my number" list — it carries no phone number."""
    wanted = list(dict.fromkeys(str(s) for s in shop_ids))
    if not wanted:
        return {}
    rows = db.query(PhoneVisibilityGrant).filter(
        PhoneVisibilityGrant.user_id == str(user_id), PhoneVisibilityGrant.party_kind == PARTY_SHOP,
        PhoneVisibilityGrant.party_id.in_(wanted)).all()
    return {r.party_id: {"state": r.state, "subscription_ref": r.subscription_ref if r.state == ACTIVE else None}
            for r in rows}


def contacts(db: Session, *, shop_id: str, masked: Sequence[str], full: Sequence[tuple[str, str]]) -> list[dict]:
    """What ``shop_id`` may know of these people. ``masked``: its buyers — name and the partial number. ``full``:
    (person, subscription reference) pairs Commerce holds an accepted notice for — name and the FULL number, only
    where this service's own grant for exactly that subscription is active. One query for the people, one for the
    grants. A person who does not exist or is inactive is absent from the answer."""
    masked_ids = list(dict.fromkeys(str(u) for u in masked))
    full_refs = {str(u): str(ref) for u, ref in full}
    wanted = list(dict.fromkeys(masked_ids + list(full_refs)))
    if not wanted:
        return []
    granted: set[str] = set()
    if full_refs:
        for g in db.query(PhoneVisibilityGrant).filter(
                PhoneVisibilityGrant.party_kind == PARTY_SHOP, PhoneVisibilityGrant.party_id == str(shop_id),
                PhoneVisibilityGrant.user_id.in_(list(full_refs)), PhoneVisibilityGrant.state == ACTIVE).all():
            if g.subscription_ref and g.subscription_ref == full_refs.get(g.user_id):
                granted.add(g.user_id)
    masked_set = set(masked_ids)
    out = []
    for u in db.query(User).filter(User.id.in_(wanted), User.is_active.is_(True)).all():
        out.append({"uuid": u.id, "display_name": u.name,
                    "phone_masked": mask_for_shop(u.phone) if u.id in masked_set else None,
                    "phone": u.phone if u.id in granted else None})
    return out
