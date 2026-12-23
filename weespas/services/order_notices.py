"""Shop-order notices (Commerce closed-shop acceptance, Owner instruction of 2026-12-20): what Weespas does with a
``commerce.shop_order.notice`` event (routers/internal_commerce.py ``POST /internal/commerce/order-notice``).

Commerce owns the order; Weespas owns the person's inbox. Commerce's order-acceptance worker
(commerce/services/order_acceptance.py) sends one event per notice, again after any failure:

  awaiting_acceptance   → the shop's seller account: an order placed while the shop was closed awaits its acceptance
                          (the deadline is in the text, as a time — the shop has five minutes)
  declined              → the buyer: the shop declined the order while it awaited acceptance
  cancelled_by_shop     → the buyer: the shop cancelled the order
  expired               → the buyer: the shop was closed and did not accept within five minutes; the system cancelled

IN-APP ONLY, exactly once: the inbox row's id is derived from the event id, so a repeated or concurrent delivery
files nothing and is answered ``duplicate`` (the receipt notices' rule — services/receipt_channels.py). No external
channel is driven for these notices (OD-33 is open: channel precedence and consent are undecided) — every external
channel is answered ``not_attempted``. The texts carry the shop's name and the deadline only: no amount, no item.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Mapping, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.weespas.models.notification import Notification
from PE.weespas.models.user import User
from PE.weespas.services import receipt_channels as channels

EVENT = "commerce.shop_order.notice"
KIND_COMMERCE_ORDER = "commerce_order"                # notifications.kind (extensible: no migration)
NOTICES = ("awaiting_acceptance", "declined", "cancelled_by_shop", "expired")
_NAMESPACE = uuid.UUID("2d7d3c55-0b3e-5f0e-9d5c-0c0ffee00e20")
# The deadline is shown in East Africa Time: the pilot's shops and people are in Nairobi (the Commerce default shop
# timezone). The app shows the order's own countdown in the viewer's clock.
_DISPLAY_TZ = ZoneInfo("Africa/Nairobi")

TEMPLATES: Mapping[str, tuple[str, str]] = {
    "awaiting_acceptance": ("New order waiting for you at {shop}",
                            "Your shop is closed. Accept the order by {deadline} or it is cancelled automatically."),
    "declined": ("{shop} declined your order", "Open the order to see the shop's reason. Its stock was released."),
    "cancelled_by_shop": ("{shop} cancelled your order", "Open the order to see the shop's reason."),
    "expired": ("Your order at {shop} was cancelled",
                "The shop was closed and did not accept within 5 minutes, so the order was cancelled automatically."),
}


def notification_id(event_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"{EVENT}:{event_id}"))


def _deadline_text(value) -> str:
    if not value:
        return "the deadline"
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(_DISPLAY_TZ).strftime("%H:%M") + " EAT"


def render(event: Mapping, locale: Optional[str] = None) -> tuple[str, str]:
    """(title, body) of ``event``. Reads the notice word, the shop's name and the deadline — nothing else. M17-A4: in
    the recipient's chosen language (services/i18n_text.py — the source text is TEMPLATES, byte for byte)."""
    from PE.weespas.services import i18n_text
    if event["notice"] not in TEMPLATES:
        raise KeyError(event["notice"])
    shop = " ".join(str(event.get("shop_name") or "").split())[:channels.SHOP_NAME_MAX] or "a shop"
    deadline = _deadline_text(event.get("deadline_at"))
    key = f"notify.order.{event['notice']}"
    return (i18n_text.text(f"{key}.title", locale, shop=shop, deadline=deadline)[:160],
            i18n_text.text(f"{key}.body", locale, shop=shop, deadline=deadline))


def deliver(db: Session, user: User, event: Mapping) -> list[channels.ChannelResult]:
    """File the inbox notification once; every external channel ``not_attempted`` (none is driven for orders)."""
    nid = notification_id(event["event_id"])
    rest = [channels.ChannelResult(c, channels.NOT_ATTEMPTED) for c in channels.EXTERNAL]
    if db.query(Notification.id).filter(Notification.id == nid).first() is not None:
        return [channels.ChannelResult(channels.IN_APP, channels.DUPLICATE)] + rest
    title, body = render(event, getattr(user, "preferred_locale", None))
    db.add(Notification(id=nid, user_id=user.id, kind=KIND_COMMERCE_ORDER, title=title, body=body,
                        link=event.get("link")))
    try:
        db.commit()
    except IntegrityError:                                # a concurrent delivery of the same event filed it
        db.rollback()
        return [channels.ChannelResult(channels.IN_APP, channels.DUPLICATE)] + rest
    return [channels.ChannelResult(channels.IN_APP, channels.DELIVERED)] + rest
