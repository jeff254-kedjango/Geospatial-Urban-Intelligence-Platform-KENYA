"""Review moderation and dispute schemas (M13 / WP-C13, AC-C13-2).

Identity exposure follows the existing review attribution (schemas/review.py PublicReviewOut, OD-38 safe default):
no response carries the reviewer's account id, a reporter's account id or the moderator's account id to anyone but
platform moderation's audit view — a party learns WHAT was decided and WHY, never by whom. A party's own role on a
case (reviewer / shop / reporter) is said, because it decides what that party may do.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from PE.commerce.models.review_moderation import NOTE_MAX, REASON_MAX, STATEMENT_MAX

ReportReason = Literal["abusive", "false_or_misleading", "personal_information", "spam", "other"]


def _required_text(value: str) -> str:
    cleaned = " ".join((value or "").split())
    if not cleaned:
        raise ValueError("required: a reason in words")
    return cleaned


# ----------------------------- requests -----------------------------

class ReportCreate(BaseModel):
    reason: ReportReason
    note: Optional[str] = Field(default=None, max_length=NOTE_MAX)


class DecisionCreate(BaseModel):
    decision: Literal["hide", "keep"]
    reason: str = Field(max_length=REASON_MAX)                  # REQUIRED: a decision without its reason is refused

    @field_validator("reason")
    @classmethod
    def _clean(cls, value: str) -> str:
        return _required_text(value)


class DisputeCreate(BaseModel):
    statement: str = Field(max_length=STATEMENT_MAX)

    @field_validator("statement")
    @classmethod
    def _clean(cls, value: str) -> str:
        return _required_text(value)


class OutcomeCreate(BaseModel):
    outcome: Literal["upheld", "overturned"]
    reason: str = Field(max_length=REASON_MAX)

    @field_validator("reason")
    @classmethod
    def _clean(cls, value: str) -> str:
        return _required_text(value)


# ----------------------------- responses -----------------------------

class ReportOut(BaseModel):
    id: str
    review_id: str
    case_id: str
    reason: str
    created_at: datetime
    # what the report did: the review is now UNDER REVIEW — still shown, nothing hidden until a moderator decides
    review_state: Literal["under_review"] = "under_review"


class ModeratedReviewOut(BaseModel):
    """The review a case is about, as everyone may already read it on the storefront (+ its verification basis)."""
    id: str
    seller_id: str
    shop_id: str
    shop_name: Optional[str] = None
    rating: int
    body: Optional[str] = None
    created_at: datetime
    verified: bool
    basis: Optional[Literal["verified_purchase"]] = None


class CaseReportOut(BaseModel):
    """One report as a moderator reads it: what and when — not who."""
    reason: str
    note: Optional[str] = None
    created_at: datetime


class DisputeOut(BaseModel):
    id: str
    case_id: str
    opened_role: Literal["reviewer", "shop"]
    statement: str
    opened_at: datetime
    respond_by: datetime
    respond_by_basis: Literal["provisional (06 §7; Q-06 open)"] = "provisional (06 §7; Q-06 open)"
    state: Literal["open", "resolved"]
    outcome: Optional[Literal["upheld", "overturned"]] = None
    outcome_reason: Optional[str] = None
    resolved_at: Optional[datetime] = None


class AuditEntryOut(BaseModel):
    """A row of the business's audit log (business_identity_events) about this case — exactly as recorded."""
    id: str
    event: str
    actor: str
    actor_kind: str
    created_at: datetime
    detail: dict


class CaseOut(BaseModel):
    id: str
    state: Literal["open", "decided"]
    opened_at: datetime
    report_count: int
    report_reasons: dict[str, int]
    review: ModeratedReviewOut
    review_visible: bool
    decision: Optional[Literal["hide", "keep"]] = None
    decision_reason: Optional[str] = None
    decided_at: Optional[datetime] = None
    dispute: Optional[DisputeOut] = None


class CaseListOut(BaseModel):
    view: Literal["open", "decided", "disputed"]
    items: list[CaseOut]


class CaseDetailOut(CaseOut):
    """Platform moderation's view of one case: its reports and its audit trail. ``decided_by_me`` lets the screen say
    that the moderator who decided may not adjudicate the dispute (the server refuses it either way)."""
    reports: list[CaseReportOut]
    audit: list[AuditEntryOut]
    decided_by_me: bool = False


class MyCaseOut(BaseModel):
    """A case as one of its parties sees it."""
    id: str
    my_roles: list[Literal["reviewer", "shop", "reporter"]]
    state: Literal["open", "decided"]
    opened_at: datetime
    review: ModeratedReviewOut
    review_visible: bool
    decision: Optional[Literal["hide", "keep"]] = None
    decision_reason: Optional[str] = None
    decided_at: Optional[datetime] = None
    dispute: Optional[DisputeOut] = None
    # whether THIS person may dispute the decision now (the party it went against, no dispute yet)
    can_dispute: bool = False


class MyCasesOut(BaseModel):
    items: list[MyCaseOut]
