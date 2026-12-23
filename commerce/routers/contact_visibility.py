"""Contact visibility (Owner direction of 2026-12-22; services/contact_visibility.py) — following a shop with the
phone-number notice, the follower's own "who can see my number", and the shop's subscribers who share their number.

  GET    /phone-visibility/notice          the notice a person confirms before a subscription takes effect (versioned)
  POST   /shops/{shop_id}/follow           {"follow": true, "phone_notice_version": "<version>"} — subscribe, with the
                                           accepted notice; {"follow": false} — unsubscribe. A request WITHOUT a body
                                           (the released toggle) only ever unsubscribes: when the caller does not
                                           follow the shop it creates nothing and answers 409 ``phone-notice-required``
  DELETE /shops/{shop_id}/follow           unsubscribe (idempotent)
  GET    /me/phone-visibility              the caller's own list: which shops can see the number now, which
                                           subscriptions wait for a decision; withdraw each with the two routes above
  GET    /shops/{shop_id}/subscribers      the shop's subscribers who share their number, WITH the number — for a
                                           member who holds ``customers.phone.read`` (Owner, Manager; Staff: default
                                           deny). Every answer is attributed: who was served whose number, when.

The request models are CLOSED (extra fields → 422): a client cannot set when a notice was accepted, that Weespas
confirmed it, or anybody else's subscription — the server writes those, for the verified caller only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from PE.commerce.core.auth import CommercePrincipal, get_current_principal
from PE.commerce.core.permissions import MEMBERSHIP, SCOPE_SHOP, SELF, declare
from PE.commerce.core.shop_context import Authorised, authorised
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.services import contact_visibility as cv

router = APIRouter(tags=["contact-visibility"])

_NO_STORE = "no-store"          # a phone number, or who can see one, is never kept by a cache


class ExistingNoticeOut(BaseModel):
    title: str
    body: list[str]
    keep_label: str
    unfollow_label: str


class NoticeOut(BaseModel):
    version: str
    title: str
    body: list[str]
    confirm_label: str
    cancel_label: str
    existing: ExistingNoticeOut
    manage_path: str


class FollowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    follow: bool
    # The version of the notice the person CONFIRMED. Required to subscribe; ignored when unsubscribing.
    phone_notice_version: Optional[str] = Field(default=None, min_length=1, max_length=32)
    # 'existing': the acceptance comes from the one-time prompt of a subscription that predates the rule.
    source: Optional[str] = Field(default=None, pattern="^(subscribe|existing)$")


class FollowOut(BaseModel):
    shop_id: str
    following: bool
    follower_count: int
    # None: not following. "visible": the shop can see the caller's number. "pending-notification": the notice is
    # accepted, Weespas has not confirmed yet — nothing is visible. "needs-notice": a subscription that predates the
    # rule — nothing is visible until the caller accepts the notice.
    phone_visibility: Optional[str] = None


class VisibilityShop(BaseModel):
    shop_id: str
    name: str
    handle: Optional[str] = None
    avatar_url: Optional[str] = None
    # True: the shop is recorded as development-generated; None: the provenance could not be read
    development_data: Optional[bool] = None
    subscribed_at: Optional[datetime] = None
    notice_version: Optional[str] = None
    notice_accepted_at: Optional[datetime] = None
    confirmed_at: Optional[datetime] = None


class MyVisibilityOut(BaseModel):
    notice: NoticeOut
    verified: bool
    visible: list[VisibilityShop]
    pending: list[VisibilityShop]
    undecided: list[VisibilityShop]


class SubscriberOut(BaseModel):
    subscription_id: str
    name: str
    phone: str
    subscribed_at: Optional[datetime] = None
    notice_accepted_at: Optional[datetime] = None


class SubscribersOut(BaseModel):
    shop_id: str
    items: list[SubscriberOut]
    next_cursor: Optional[str] = None
    subscriber_count: int                   # every subscription of the shop
    sharing_count: int                      # those whose number the shop can see
    source_available: bool                  # False: Weespas did not answer — no number is shown


def _out(shop_id: str, state: cv.FollowState) -> FollowOut:
    return FollowOut(shop_id=shop_id, following=state.following, follower_count=state.follower_count,
                     phone_visibility=state.phone_visibility)


def _refused(exc: cv.FollowError) -> HTTPException:
    detail = {"code": exc.code}
    if exc.code == "phone-notice-required":
        detail["notice"] = cv.notice()
    return HTTPException(status_code=exc.status_code, detail=detail)


@router.get("/phone-visibility/notice", response_model=NoticeOut)
@declare(SELF)
def phone_visibility_notice(_principal: CommercePrincipal = Depends(get_current_principal)) -> dict:
    return cv.notice()


@router.post("/shops/{shop_id}/follow", response_model=FollowOut)
@declare(SELF)
def set_follow(
    shop_id: str,
    response: Response,
    body: Optional[FollowIn] = Body(default=None),
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> FollowOut:
    """Subscribe to a shop ("Notify") with the accepted phone-number notice, or unsubscribe. 404: no such shop. 409
    ``phone-notice-required`` (with the notice): a subscribe request without the current notice version — nothing is
    created. 409 ``shop-blocked``: the caller blocks this shop (unblock it first)."""
    response.headers["Cache-Control"] = _NO_STORE
    try:
        if body is None:
            # the released client's toggle: it may end a subscription, never start one without the notice
            if cv.state_of(db, principal.sub, shop_id).following:
                state = cv.unfollow(db, principal.sub, shop_id)
            else:
                state = cv.follow(db, principal.sub, shop_id, notice_version=None)   # 404, or the notice is required
        elif body.follow:
            state = cv.follow(db, principal.sub, shop_id, notice_version=body.phone_notice_version,
                              source=body.source or cv.SOURCE_SUBSCRIBE)
        else:
            state = cv.unfollow(db, principal.sub, shop_id)
    except cv.FollowError as exc:
        raise _refused(exc) from None
    if state is None:
        raise HTTPException(status_code=404, detail="Shop not found")
    return _out(shop_id, state)


@router.delete("/shops/{shop_id}/follow", response_model=FollowOut)
@declare(SELF)
def unfollow(
    shop_id: str,
    response: Response,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> FollowOut:
    """Unsubscribe: from the next read on, the shop no longer sees the caller's number. Idempotent."""
    response.headers["Cache-Control"] = _NO_STORE
    state = cv.unfollow(db, principal.sub, shop_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Shop not found")
    return _out(shop_id, state)


@router.get("/me/phone-visibility", response_model=MyVisibilityOut)
@declare(SELF)
def my_phone_visibility(
    response: Response,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> dict:
    """Who can see the caller's phone number now — and the subscriptions that wait for the caller's decision."""
    response.headers["Cache-Control"] = _NO_STORE
    return cv.my_visibility(db, principal.sub)


@router.get("/shops/{shop_id}/subscribers", response_model=SubscribersOut)
@declare("customers.phone.read", binding=MEMBERSHIP, scope=SCOPE_SHOP)
def shop_subscribers(
    shop_id: str,
    response: Response,
    limit: int = Query(default=cv.SUBSCRIBERS_PAGE_MAX, ge=1, le=cv.SUBSCRIBERS_PAGE_MAX),
    cursor: Optional[str] = Query(default=None, max_length=120),
    db: Session = Depends(scoped_db),
    ctx: Authorised = Depends(authorised),
) -> dict:
    """The shop's subscribers who share their phone number, with the number. Not the Owner and no membership in
    force → 404; a member without ``customers.phone.read`` → 403 (recorded). The attribution row of this read names
    the subscribers whose number was served (never a number) and commits before the answer leaves."""
    response.headers["Cache-Control"] = _NO_STORE
    try:
        # the attribution row is pending (shop_context.authorised added it); it is written ONCE, with what was
        # served — the table is append-only, so it must not be flushed before its detail is known
        with db.no_autoflush:
            page = cv.subscribers(db, shop_id, limit=limit, cursor=cursor)
    except cv.FollowError as exc:
        db.rollback()                                   # nothing was served: no attribution row of a disclosure
        raise _refused(exc) from None
    served = page.pop("served")
    ctx.attribute(shop_id=shop_id, subscribers_served=served, count=len(served))
    db.commit()
    return page
