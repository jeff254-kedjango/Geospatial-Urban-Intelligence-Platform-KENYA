"""Review / rating schemas (§8).

A review exposes only opaque ids + the reviewer's own ``sub`` and their rating/note (no PII,
S6). The public seller view pairs a paginated list of reviews with an aggregate summary so a
buyer sees both the score and the evidence behind it.
"""
from __future__ import annotations

from datetime import datetime

from typing import Literal

from pydantic import BaseModel, Field

# AC-C13-1 (WP-C13): every review says whether it is VERIFIED and on what basis, in every response, so no screen can
# present an unverified opinion as a verified one. Today the only way to write a review is the buyer of a SETTLED
# order, once per order (services/reviews.py) — so every stored review is a verified purchase. Unverified reviews are
# NOT created: whether and how they may exist (and how they rank) is OD-38, open; this is its safe default.
VERIFIED_PURCHASE = "verified_purchase"


# ----------------------------- requests -----------------------------

class ReviewCreate(BaseModel):
    rating: int = Field(ge=1, le=5)                       # bounded at the boundary + in the DB
    body: str | None = Field(default=None, max_length=1000)


# ----------------------------- responses -----------------------------

class ReviewOut(BaseModel):
    id: str
    order_id: str
    seller_id: str
    listing_id: str
    reviewer_uuid: str
    rating: int
    body: str | None = None
    created_at: datetime
    verified: bool
    basis: Literal["verified_purchase"] | None = None


class PublicReviewOut(BaseModel):
    """A review as anyone browsing a storefront sees it. Neither the reviewer's account id nor the order it
    rests on is shown: both are customer information (a buyer's identity and their purchase), and no client
    uses them. The reviewer's own POST response keeps ReviewOut — it is their review. (2026-12-05: the public
    list returned both until then.)"""
    id: str
    seller_id: str
    listing_id: str
    rating: int
    body: str | None = None
    created_at: datetime
    verified: bool
    basis: Literal["verified_purchase"] | None = None
    # M13 / WP-C13 (AC-C13-2): the review was reported and awaits a moderator's decision. It stays shown (and counted)
    # meanwhile — a report alone hides nothing (OD-38 safe default); a review a decision hid is not in the list at all.
    under_review: bool = False


class RatingSummary(BaseModel):
    """Aggregate for a seller. ``average`` is None when ``count`` is 0 (unrated, not zero-star). ``basis``: the
    aggregate is over verified purchases only (AC-C13-1)."""
    average: float | None = None
    count: int = 0
    basis: Literal["verified_purchase"] = VERIFIED_PURCHASE


class SellerReviewsPage(BaseModel):
    summary: RatingSummary
    items: list[PublicReviewOut]
    next_cursor: str | None = None


# ----------------------------- mappers -----------------------------

def _verification(review) -> dict:
    """A review rests on an order (the only creation path checks the order was SETTLED and the reviewer its buyer):
    verified, basis verified_purchase. A review without an order would be unverified — none can be created today."""
    verified = getattr(review, "order_id", None) is not None
    return {"verified": verified, "basis": VERIFIED_PURCHASE if verified else None}


def to_public_review_out(review, *, under_review: bool = False) -> PublicReviewOut:
    return PublicReviewOut(id=str(review.id), seller_id=str(review.seller_id), listing_id=str(review.listing_id),
                           rating=review.rating, body=review.body, created_at=review.created_at,
                           under_review=under_review, **_verification(review))


def to_review_out(review) -> ReviewOut:
    return ReviewOut(
        id=str(review.id),
        order_id=str(review.order_id),
        seller_id=str(review.seller_id),
        listing_id=str(review.listing_id),
        reviewer_uuid=review.reviewer_uuid,
        rating=review.rating,
        body=review.body,
        created_at=review.created_at,
        **_verification(review),
    )
