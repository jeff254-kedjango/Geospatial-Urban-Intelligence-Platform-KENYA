"""The Weespas consumer of Commerce's ``commerce.receipt.issued`` (Commerce M10 / WP-C10; integration contract
IC-6): POST /internal/commerce/receipt-issued — and of ``commerce.shop_order.notice`` (Commerce closed-shop
acceptance, Owner instruction of 2026-12-20): POST /internal/commerce/order-notice (services/order_notices.py; same
trust boundary, same exactly-once rule, in-app only).

Commerce's receipt outbox (commerce/services/receipt_outbox.py) calls it once per event — and again after any
failure, so it must be safe to call any number of times: the inbox notification is filed ONCE per event id
(services/receipt_channels.py) and a repeated delivery is answered ``duplicate``.

Trust boundary (the pattern of routers/internal_auth.py):
  * the caller authenticates with COMMERCE's own service secret (X-Service-Secret = COMMERCE_INTROSPECTION_SECRET —
    the credential that identifies the Commerce service to Weespas), compared in constant time. InSAR's or the
    twin's secret is refused: only Commerce files receipt notices. No secret configured → 503 (fail closed);
  * not under /api/v1: the gateway does not route /internal/ from the internet;
  * the event is CLOSED (extra fields are refused, 422): who, which receipt, the shop's name, when, where the app
    opens it. An event carrying an amount, items or a payment detail is not accepted — what Weespas never receives
    it cannot put in a preview;
  * ``link`` is a relative in-app path (never an external URL).

Answer: 200 {"event_id", "channels": [{"channel", "status"[, "failure_code"]} …]} — one entry for EVERY channel
(in_app, push, sms, whatsapp), which Commerce records as the attempt's per-channel status. An unknown recipient is
an ``in_app`` failure (``recipient-unknown``), not an error: Commerce records it and retries within its bound.
"""
from __future__ import annotations

import hmac
import logging
import re
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from PE.weespas.core import db_assertions
from PE.weespas.core.config import settings
from PE.weespas.core.database import get_db
from PE.weespas.models.user import User
from PE.weespas.services import contact_visibility
from PE.weespas.services import order_notices
from PE.weespas.services import receipt_channels as channels

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/commerce", tags=["internal-commerce"])

_LINK = re.compile(r"^/[A-Za-z0-9/_\-]{0,200}$")


class ReceiptIssued(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: str = Field(pattern="^commerce\\.receipt\\.issued$")
    event_id: str = Field(min_length=3, max_length=64, pattern="^[A-Za-z0-9_:\\-]+$")
    receipt_kind: str = Field(pattern="^(shop_order|order)$")
    receipt_id: str = Field(min_length=1, max_length=64, pattern="^[A-Za-z0-9\\-]+$")
    recipient_user_uuid: str = Field(min_length=1, max_length=64)
    shop_name: str = Field(default="", max_length=255)
    issued_at: datetime
    link: Optional[str] = Field(default=None, max_length=201)

    @field_validator("link")
    @classmethod
    def _relative(cls, value):
        if value is not None and (not _LINK.fullmatch(value) or "//" in value):
            raise ValueError("link is a relative in-app path")
        return value


def require_commerce_service(x_service_secret: Optional[str] = Header(default=None)) -> None:
    """Commerce, by its own secret. 503 unset (fail closed), 401 otherwise."""
    expected = settings.commerce_introspection_secret
    if not expected:
        raise HTTPException(status_code=503, detail="Receipt consumer not configured")
    if not x_service_secret or not hmac.compare_digest(expected.encode(), x_service_secret.encode()):
        raise HTTPException(status_code=401, detail="Invalid service credentials")


@router.post("/receipt-issued", dependencies=[Depends(require_commerce_service)])
def receipt_issued(event: ReceiptIssued, db: Session = Depends(get_db)) -> dict:
    if event.event_id != f"{event.receipt_kind}:{event.receipt_id}":
        raise HTTPException(status_code=422, detail="event_id is <receipt_kind>:<receipt_id>")
    user = db.query(User).filter(User.id == event.recipient_user_uuid, User.is_active.is_(True)).first()
    if user is None:
        logger.warning("commerce.receipt_issued recipient unknown event=%s", event.event_id)
        return {"event_id": event.event_id, "channels": [
            channels.ChannelResult(channels.IN_APP, channels.FAILED, "recipient-unknown").as_dict(),
            *(channels.ChannelResult(c, channels.NOT_ATTEMPTED).as_dict() for c in channels.EXTERNAL)]}
    results = channels.deliver(db, user, event.model_dump(mode="json"))
    logger.info("commerce.receipt_issued event=%s %s", event.event_id,
                " ".join(f"{r.channel}={r.status}" for r in results))
    return {"event_id": event.event_id, "channels": [r.as_dict() for r in results]}


class OrderNotice(BaseModel):
    """Closed: who, which order, which notice, the shop's name, the deadline, where the app opens it — no amount, no
    item."""
    model_config = ConfigDict(extra="forbid")

    event: str = Field(pattern="^commerce\\.shop_order\\.notice$")
    event_id: str = Field(min_length=3, max_length=80, pattern="^[A-Za-z0-9_:\\-]+$")
    notice: str = Field(pattern="^(awaiting_acceptance|declined|cancelled_by_shop|expired)$")
    shop_order_id: str = Field(min_length=1, max_length=64, pattern="^[A-Za-z0-9\\-]+$")
    recipient_user_uuid: str = Field(min_length=1, max_length=64)
    shop_name: str = Field(default="", max_length=255)
    deadline_at: Optional[datetime] = None
    link: Optional[str] = Field(default=None, max_length=201)

    @field_validator("link")
    @classmethod
    def _relative(cls, value):
        if value is not None and (not _LINK.fullmatch(value) or "//" in value):
            raise ValueError("link is a relative in-app path")
        return value


_NOTICE_KIND = {"awaiting_acceptance": "awaiting", "declined": "declined", "cancelled_by_shop": "cancelled",
                "expired": "expired"}


@router.post("/order-notice", dependencies=[Depends(require_commerce_service)])
def order_notice(event: OrderNotice, db: Session = Depends(get_db)) -> dict:
    if event.event_id != f"{_NOTICE_KIND[event.notice]}:{event.shop_order_id}":
        raise HTTPException(status_code=422, detail="event_id is <kind>:<shop_order_id>")
    user = db.query(User).filter(User.id == event.recipient_user_uuid, User.is_active.is_(True)).first()
    if user is None:
        logger.warning("commerce.order_notice recipient unknown event=%s", event.event_id)
        return {"event_id": event.event_id, "channels": [
            channels.ChannelResult(channels.IN_APP, channels.FAILED, "recipient-unknown").as_dict(),
            *(channels.ChannelResult(c, channels.NOT_ATTEMPTED).as_dict() for c in channels.EXTERNAL)]}
    results = order_notices.deliver(db, user, event.model_dump(mode="json"))
    logger.info("commerce.order_notice event=%s %s", event.event_id,
                " ".join(f"{r.channel}={r.status}" for r in results))
    return {"event_id": event.event_id, "channels": [r.as_dict() for r in results]}


# ----------------------------- contact visibility (Owner direction of 2026-12-22) -----------------------------
# What a shop may learn of a person's phone number is decided by Weespas, where the number lives
# (services/contact_visibility.py). Commerce — and only Commerce, by its own service secret, on this internal prefix
# the gateway does not route from the internet — reports subscriptions and asks for contacts. A browser token opens
# none of these routes.

_MAX_SUBJECTS = 100
_ID = "^[A-Za-z0-9][A-Za-z0-9._@+\\-]{0,63}$"


class PhoneVisibilityEvent(BaseModel):
    """Closed: who, which shop, which subscription, which notice. No phone number travels in either direction."""
    model_config = ConfigDict(extra="forbid")

    event: str = Field(pattern="^commerce\\.phone_visibility$")
    kind: str = Field(pattern="^(granted|withdrawn|rule_change)$")
    event_id: str = Field(min_length=3, max_length=120, pattern="^[A-Za-z0-9_:.\\-]+$")
    user_uuid: str = Field(pattern=_ID)
    shop_id: Optional[str] = Field(default=None, pattern=_ID)
    shop_name: str = Field(default="", max_length=255)
    subscription_ref: Optional[str] = Field(default=None, pattern=_ID)
    notice_version: Optional[str] = Field(default=None, min_length=1, max_length=32, pattern="^[A-Za-z0-9._\\-]+$")
    accepted_at: Optional[datetime] = None
    # M17 closure (2026-12-24): what the signed proof is bound to besides the subscription — the row's current grant
    # generation and the shop's business (Commerce's own record; the proof is useless against another row)
    grant_generation: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    business_id: Optional[str] = Field(default=None, pattern=_ID)


@router.post("/phone-visibility/events", dependencies=[Depends(require_commerce_service)])
def phone_visibility_event(event: PhoneVisibilityEvent, db: Session = Depends(get_db)) -> dict:
    """``granted``: record the grant of one subscription and file the person's notification (one transaction) —
    answered ``blocked`` when the person blocks the shop. ``withdrawn``: end it. ``rule_change``: the one notice to a
    person who followed shops before the rule. Every kind is idempotent."""
    if event.kind == contact_visibility.RULE_CHANGE:
        status = contact_visibility.note_rule_change(db, user_id=event.user_uuid, event_id=event.event_id)
    elif not event.shop_id:
        raise HTTPException(status_code=422, detail="shop_id is required")
    elif event.kind == contact_visibility.GRANTED:
        if (not event.subscription_ref or not event.notice_version or event.accepted_at is None
                or event.grant_generation is None or not event.business_id):
            raise HTTPException(status_code=422, detail="a grant names its subscription, notice version, time, "
                                                        "grant generation and business")
        status = contact_visibility.grant(
            db, user_id=event.user_uuid, shop_id=event.shop_id, shop_name=event.shop_name,
            subscription_ref=event.subscription_ref, notice_version=event.notice_version,
            accepted_at=event.accepted_at, event_id=event.event_id)
    else:
        status = contact_visibility.withdraw(db, user_id=event.user_uuid, shop_id=event.shop_id,
                                             subscription_ref=event.subscription_ref)
    logger.info("commerce.phone_visibility kind=%s event=%s status=%s", event.kind, event.event_id, status)
    answer = {"event_id": event.event_id, "status": status}
    # What Weespas RECORDED, signed: Commerce's database records the confirmation only with it (hardening 2026-12-23)
    if status == contact_visibility.ST_GRANTED:
        answer["statement"] = db_assertions.phone_visibility_statement(
            kind="granted", user_id=event.user_uuid, shop_id=event.shop_id, subscription_ref=event.subscription_ref,
            notice_version=event.notice_version, grant_generation=event.grant_generation,
            business_id=event.business_id)
    elif status == contact_visibility.ST_NOTED:
        answer["statement"] = db_assertions.phone_visibility_statement(kind="rule_change", user_id=event.user_uuid)
    if answer.get("statement") is None:
        answer.pop("statement", None)
    return answer


class PhoneVisibilityStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_uuid: str = Field(pattern=_ID)
    shop_ids: list[str] = Field(min_length=1, max_length=200)


@router.post("/phone-visibility/state", dependencies=[Depends(require_commerce_service)])
def phone_visibility_state(body: PhoneVisibilityStateRequest, db: Session = Depends(get_db)) -> dict:
    """The grant state of ONE person towards the named shops (for that person's own "who can see my number" list in
    Commerce). No phone number."""
    return {"user_uuid": body.user_uuid, "states": contact_visibility.states(db, body.user_uuid, body.shop_ids)}


class LocationConsentStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_uuid: str = Field(pattern=_ID)
    purpose: str = Field(pattern="^(shop_insights)$")


@router.post("/location-consent/state", dependencies=[Depends(require_commerce_service)])
def location_consent_state(body: LocationConsentStateRequest, db: Session = Depends(get_db)) -> dict:
    """M17-B follow-up: whether this ACCOUNT's current choice for `purpose` is "Allow location" — asked by Commerce
    before it stores a signed-in viewer's position (shop_insights). Only the account's own record counts; no
    location is in the request or the answer."""
    from PE.weespas.services import location_consent as LC
    out = LC.granted_for_user(db, purpose=body.purpose, user_id=body.user_uuid)
    if out["granted"]:
        # M17 closure: the SIGNED, short-lived attestation Commerce verifies before it stores anything
        att = db_assertions.location_consent_attestation(user_id=body.user_uuid, purpose=body.purpose,
                                                         notice_version=out["notice_version"])
        if att:
            out["attestation"] = att
    return out


class FullSubject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uuid: str = Field(pattern=_ID)
    subscription_ref: str = Field(pattern=_ID)


class ContactsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_id: str = Field(pattern=_ID)
    # buyers of the shop: name + the PARTIAL number
    masked: list[str] = Field(default_factory=list, max_length=_MAX_SUBJECTS)
    # subscribers of the shop with an accepted notice: name + the FULL number, where Weespas's own grant is active
    full: list[FullSubject] = Field(default_factory=list, max_length=_MAX_SUBJECTS)


class Contact(BaseModel):
    uuid: str
    display_name: str
    phone_masked: Optional[str] = None
    phone: Optional[str] = None


class ContactsResponse(BaseModel):
    items: list[Contact]


@router.post("/contacts", response_model=ContactsResponse, dependencies=[Depends(require_commerce_service)])
def contacts(body: ContactsRequest, db: Session = Depends(get_db)) -> ContactsResponse:
    """What ONE shop may know of the named people (services/contact_visibility.py ``contacts``). At most 100 of each
    kind per call. Nothing about the answer is logged."""
    items = contact_visibility.contacts(
        db, shop_id=body.shop_id, masked=[u for u in body.masked if u],
        full=[(s.uuid, s.subscription_ref) for s in body.full])
    return ContactsResponse(items=[Contact(**i) for i in items])
