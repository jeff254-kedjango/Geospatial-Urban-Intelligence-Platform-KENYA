"""Review moderation and disputes (M13 / WP-C13, AC-C13-2) — the only writer of the moderation tables.

"A reported review enters moderation; a decision and its reason are in the audit log; a dispute follows the M13
workflow to a recorded outcome." (15 §11 item 10.) OD-38 and Q-06 are OPEN Owner decisions: this is their SAFE DEFAULT
— conservative and reversible — recorded in docs/commerce/review-moderation.md and in the decision register. In short:

  REPORT     Any signed-in person but the reviewer reports a review once (reason code + optional note). The first
             report opens the review's moderation case; later reports join it. A report changes NOTHING about the
             review: it stays visible — marked "under review" — and keeps counting. A single report (a competitor, the
             shop itself) can therefore never suppress a verified-purchase review; nothing happens automatically.
  DECIDE     A platform moderator (Weespas staff / admin — require_staff; the staff purpose credential, OD-28) decides
             ``hide`` or ``keep`` with a REQUIRED reason. ``hide`` soft-hides the review (never deleted: the row and
             every report stay) — it leaves every public list and every rating. The decision and its reason are
             appended to the business's existing audit log (``business_identity_events``, event
             ``review_moderation_decided``, actor = the moderator's verified subject, actor_kind ``platform``) in the
             same transaction; a decision is never rewritten (database guard).
  DISPUTE    The party the decision went against — the reviewer of a hidden review, the shop's seller account of a kept
             one — disputes it once, with a statement. The provisional first-response date (06 §7: 30 days, Q-06 open)
             is recorded and shown, never enforced.
  OUTCOME    A platform moderator OTHER than the one who decided (and never the person who disputed) records
             ``upheld`` or ``overturned`` with a REQUIRED reason; overturned reverses the visibility. Appended to the
             same audit log (``review_dispute_resolved``). Final.

Typed errors carry an HTTP status and a fixed code; a case or dispute the caller may not see is ``not-found``.
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Optional

from sqlalchemy import and_, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core.database import utcnow
from PE.commerce.models import aggregates
from PE.commerce.models.business import BusinessIdentityEvent
from PE.commerce.models.listing import Listing
from PE.commerce.models.review import Review
from PE.commerce.models.review_moderation import (
    CASE_DECIDED, CASE_OPEN, DECISION_HIDE, DECISION_KEEP, DISPUTE_OPEN, DISPUTE_RESOLVED, OUTCOME_OVERTURNED,
    ROLE_REVIEWER, ROLE_SHOP, ReviewDispute, ReviewModerationCase, ReviewReport,
)
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.services import businesses

# 06 §7: "A provisional SLA of 30 days for first response is a product decision (Q-06)." Recorded and shown on every
# dispute as provisional; nothing is triggered by it (no automatic outcome, no escalation).
DISPUTE_FIRST_RESPONSE_DAYS = 30
EVENT_DECIDED, EVENT_RESOLVED = "review_moderation_decided", "review_dispute_resolved"
AUDIT_EVENTS = (EVENT_DECIDED, EVENT_RESOLVED)
ACTOR_KIND = "platform"
QUEUE_MAX = 100

flags = aggregates.review_moderation_flags


class ModerationError(Exception):
    def __init__(self, status_code: int, code: str):
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def _not_found() -> ModerationError:
    return ModerationError(404, "not-found")


# ----------------------------- visibility (used by every public review read) -----------------------------

def visible_clause():
    """SQL: the review is not hidden by a moderation decision. Applied to every public review list and rating."""
    return ~exists().where(and_(flags.c.review_id == Review.id, flags.c.hidden == 1))


def under_review_ids(db: Session, review_ids: list[str]) -> set[str]:
    """Which of ``review_ids`` have an OPEN moderation case — shown, marked "under review"."""
    if not review_ids:
        return set()
    rows = db.execute(select(flags.c.review_id).where(flags.c.review_id.in_(review_ids),
                                                      flags.c.open_case_id.isnot(None))).all()
    return {r[0] for r in rows}


def _flag(db: Session, review_id: str):
    return db.execute(select(flags.c.open_case_id, flags.c.hidden).where(flags.c.review_id == review_id)).first()


# ----------------------------- report -----------------------------

def report_review(db: Session, reporter_uuid: str, review_id: str, *, reason: str,
                  note: Optional[str]) -> ReviewReport:
    review = db.query(Review).filter(Review.id == review_id).one_or_none()
    if review is None:
        raise _not_found()
    flag = _flag(db, review_id)
    if flag is not None and int(flag[1] or 0) == 1:
        raise _not_found()                                  # a hidden review is no longer shown: nothing to report
    if review.reviewer_uuid == reporter_uuid:
        raise ModerationError(422, "own-review")
    if db.query(ReviewReport.id).filter(ReviewReport.review_id == review_id,
                                        ReviewReport.reporter_uuid == reporter_uuid).first() is not None:
        raise ModerationError(409, "already-reported")
    cleaned_note = " ".join(note.split()) if note else None
    for attempt in (1, 2):
        flag = _flag(db, review_id)
        case_id = flag[0] if flag is not None else None
        try:
            if case_id is None:
                shop_id, business_id = db.query(Shop.id, Shop.business_id).join(
                    Listing, Listing.shop_id == Shop.id).filter(Listing.id == review.listing_id).one()
                case = ReviewModerationCase(review_id=review.id, seller_id=review.seller_id, shop_id=shop_id,
                                            business_id=business_id, opened_by=reporter_uuid, state=CASE_OPEN,
                                            hidden=False)
                db.add(case)
                db.flush()
                case_id = case.id
            report = ReviewReport(review_id=review.id, case_id=case_id, reporter_uuid=reporter_uuid, reason=reason,
                                  note=cleaned_note or None)
            db.add(report)
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.query(ReviewReport.id).filter(ReviewReport.review_id == review_id,
                                                ReviewReport.reporter_uuid == reporter_uuid).first() is not None:
                raise ModerationError(409, "already-reported")
            if attempt == 2:
                raise ModerationError(409, "concurrent-report")
            continue                                        # another person opened the case first: join it
        db.refresh(report)
        return report
    raise ModerationError(409, "concurrent-report")         # pragma: no cover - the loop returns or raises


# ----------------------------- reads -----------------------------

def _review_out(review: Review, shop_name: Optional[str], shop_id: str) -> dict:
    from PE.commerce.schemas.review import _verification
    return {"id": str(review.id), "seller_id": str(review.seller_id), "shop_id": shop_id, "shop_name": shop_name,
            "rating": review.rating, "body": review.body, "created_at": review.created_at, **_verification(review)}


def _dispute_out(d: Optional[ReviewDispute]) -> Optional[dict]:
    if d is None:
        return None
    return {"id": d.id, "case_id": d.case_id, "opened_role": d.opened_role, "statement": d.statement,
            "opened_at": d.opened_at, "respond_by": d.respond_by, "state": d.state, "outcome": d.outcome,
            "outcome_reason": d.outcome_reason, "resolved_at": d.resolved_at}


def _case_out(db: Session, case: ReviewModerationCase, review: Review, shop_name: Optional[str],
              dispute: Optional[ReviewDispute], reasons: dict[str, int]) -> dict:
    return {"id": case.id, "state": case.state, "opened_at": case.opened_at,
            "report_count": sum(reasons.values()), "report_reasons": reasons,
            "review": _review_out(review, shop_name, case.shop_id), "review_visible": not case.hidden,
            "decision": case.decision, "decision_reason": case.decision_reason, "decided_at": case.decided_at,
            "dispute": _dispute_out(dispute)}


def _reasons(db: Session, case_ids: list[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {c: {} for c in case_ids}
    if case_ids:
        for case_id, reason, n in db.query(ReviewReport.case_id, ReviewReport.reason, func.count(ReviewReport.id)) \
                .filter(ReviewReport.case_id.in_(case_ids)).group_by(ReviewReport.case_id, ReviewReport.reason):
            out[case_id][reason] = int(n)
    return out


def _hydrate(db: Session, cases: list[ReviewModerationCase]) -> list[tuple]:
    """(case, review, shop name, dispute, reasons) for a page of cases — four batched queries, no N+1."""
    if not cases:
        return []
    ids = [c.id for c in cases]
    reviews = {r.id: r for r in db.query(Review).filter(Review.id.in_({c.review_id for c in cases}))}
    names = dict(db.query(Shop.id, Shop.name).filter(Shop.id.in_({c.shop_id for c in cases})).all())
    disputes = {d.case_id: d for d in db.query(ReviewDispute).filter(ReviewDispute.case_id.in_(ids))}
    reasons = _reasons(db, ids)
    return [(c, reviews[c.review_id], names.get(c.shop_id), disputes.get(c.id), reasons[c.id]) for c in cases]


def list_cases(sdb: Session, view: str, *, limit: int = QUEUE_MAX) -> list[dict]:
    """Platform moderation's queue: ``open`` (awaiting a decision, oldest first), ``disputed`` (a dispute awaiting
    its outcome, oldest first) or ``decided`` (most recent decisions first)."""
    q = sdb.query(ReviewModerationCase)
    if view == "open":
        q = q.filter(ReviewModerationCase.state == CASE_OPEN).order_by(ReviewModerationCase.opened_at,
                                                                       ReviewModerationCase.id)
    elif view == "disputed":
        q = q.join(ReviewDispute, ReviewDispute.case_id == ReviewModerationCase.id).filter(
            ReviewDispute.state == DISPUTE_OPEN).order_by(ReviewDispute.opened_at, ReviewDispute.id)
    else:
        q = q.filter(ReviewModerationCase.state == CASE_DECIDED).order_by(ReviewModerationCase.decided_at.desc(),
                                                                          ReviewModerationCase.id)
    return [_case_out(sdb, *row) for row in _hydrate(sdb, q.limit(min(limit, QUEUE_MAX)).all())]


def audit_trail(sdb: Session, case: ReviewModerationCase) -> list[dict]:
    """The rows of the business's audit log about this case, oldest first — as recorded."""
    out = []
    rows = (sdb.query(BusinessIdentityEvent)
            .filter(BusinessIdentityEvent.business_id == case.business_id,
                    BusinessIdentityEvent.event.in_(AUDIT_EVENTS))
            .order_by(BusinessIdentityEvent.created_at, BusinessIdentityEvent.id).all())
    for row in rows:
        detail = json.loads(row.detail) if row.detail else {}
        if detail.get("case_id") == case.id:
            out.append({"id": row.id, "event": row.event, "actor": row.actor, "actor_kind": row.actor_kind,
                        "created_at": row.created_at, "detail": detail})
    return out


def case_detail(sdb: Session, case_id: str, *, viewer: str) -> dict:
    case = sdb.query(ReviewModerationCase).filter(ReviewModerationCase.id == case_id).one_or_none()
    if case is None:
        raise _not_found()
    (row,) = _hydrate(sdb, [case])
    out = _case_out(sdb, *row)
    reports = (sdb.query(ReviewReport).filter(ReviewReport.case_id == case.id)
               .order_by(ReviewReport.created_at, ReviewReport.id).all())
    out["reports"] = [{"reason": r.reason, "note": r.note, "created_at": r.created_at} for r in reports]
    out["audit"] = audit_trail(sdb, case)
    out["decided_by_me"] = case.decided_by == viewer
    return out


def my_cases(db: Session, user_uuid: str) -> list[dict]:
    """The cases one person is a party to — as the reviewer, as the shop's seller account, or as a reporter — newest
    first. The same filter on both engines (PostgreSQL's row policy admits exactly these rows too)."""
    mine_seller = db.query(Seller.id).filter(Seller.user_uuid == user_uuid).scalar_subquery()
    reported = db.query(ReviewReport.case_id).filter(ReviewReport.reporter_uuid == user_uuid)
    cases = (db.query(ReviewModerationCase)
             .join(Review, Review.id == ReviewModerationCase.review_id)
             .filter((Review.reviewer_uuid == user_uuid) | (ReviewModerationCase.seller_id.in_(mine_seller))
                     | (ReviewModerationCase.id.in_(reported)))
             .order_by(ReviewModerationCase.opened_at.desc(), ReviewModerationCase.id)
             .limit(QUEUE_MAX).all())
    reported_ids = {r[0] for r in reported.all()}
    my_sellers = {r[0] for r in db.query(Seller.id).filter(Seller.user_uuid == user_uuid).all()}
    out = []
    for case, review, shop_name, dispute, _reasons_ in _hydrate(db, cases):
        roles = []
        if review.reviewer_uuid == user_uuid:
            roles.append(ROLE_REVIEWER)
        if case.seller_id in my_sellers:
            roles.append(ROLE_SHOP)
        if case.id in reported_ids:
            roles.append("reporter")
        against = _role_against(case)
        out.append({"id": case.id, "my_roles": roles, "state": case.state, "opened_at": case.opened_at,
                    "review": _review_out(review, shop_name, case.shop_id), "review_visible": not case.hidden,
                    "decision": case.decision, "decision_reason": case.decision_reason,
                    "decided_at": case.decided_at, "dispute": _dispute_out(dispute),
                    "can_dispute": case.state == CASE_DECIDED and dispute is None and against in roles})
    return out


def _role_against(case: ReviewModerationCase) -> Optional[str]:
    """The party a decision went against: the reviewer of a hidden review, the shop of a kept one."""
    if case.decision == DECISION_HIDE:
        return ROLE_REVIEWER
    if case.decision == DECISION_KEEP:
        return ROLE_SHOP
    return None


# ----------------------------- decide (platform moderation) -----------------------------

def decide(sdb: Session, moderator: str, moderator_role: str, case_id: str, *, decision: str,
           reason: str) -> ReviewModerationCase:
    if decision not in (DECISION_HIDE, DECISION_KEEP):
        raise ModerationError(422, "decision-invalid")
    if not reason or not reason.strip():
        raise ModerationError(422, "reason-required")
    # H17-03 (2026-12-23): the case row is LOCKED first and the decision is taken on the row then read (the pattern
    # of services/shop_orders.py ``_locked``). Two moderators deciding one case at the same instant both read "open";
    # the second UPDATE was refused by the guard ("a decision is never rewritten", SQLSTATE 42501) and answered 403
    # ``permission-denied`` — for what is a conflict. The second now waits, reads ``decided`` and is told so (409).
    case = (sdb.query(ReviewModerationCase).filter(ReviewModerationCase.id == case_id)
            .populate_existing().with_for_update().one_or_none())
    if case is None:
        raise _not_found()
    if case.state != CASE_OPEN:
        sdb.rollback()
        raise ModerationError(409, "already-decided")
    reports = sdb.query(func.count(ReviewReport.id)).filter(ReviewReport.case_id == case.id).scalar() or 0
    now = utcnow()
    case.state, case.decision, case.decision_reason = CASE_DECIDED, decision, reason
    case.decided_by, case.decided_role, case.decided_at = moderator, (moderator_role or "")[:16], now
    case.hidden = decision == DECISION_HIDE
    businesses.record_event(
        sdb, business_id=case.business_id, shop_id=case.shop_id, actor=moderator, actor_kind=ACTOR_KIND,
        event=EVENT_DECIDED,
        detail={"case_id": case.id, "review_id": case.review_id, "decision": decision, "reason": reason,
                "moderator_role": case.decided_role, "reports": int(reports),
                "review_visible": not case.hidden, "policy": "OD-38 safe default (open)"})
    try:
        sdb.commit()
    except IntegrityError:
        sdb.rollback()
        raise ModerationError(409, "already-decided")
    sdb.refresh(case)
    return case


# ----------------------------- dispute (a party) -----------------------------

def open_dispute(db: Session, user_uuid: str, case_id: str, *, statement: str) -> ReviewDispute:
    if not statement or not statement.strip():
        raise ModerationError(422, "statement-required")
    case = db.query(ReviewModerationCase).filter(ReviewModerationCase.id == case_id).one_or_none()
    if case is None:
        raise _not_found()
    review = db.query(Review).filter(Review.id == case.review_id).one()
    is_reviewer = review.reviewer_uuid == user_uuid
    is_shop = db.query(Seller.id).filter(Seller.id == case.seller_id, Seller.user_uuid == user_uuid).first() is not None
    reporter = db.query(ReviewReport.id).filter(ReviewReport.case_id == case.id,
                                                ReviewReport.reporter_uuid == user_uuid).first() is not None
    if not (is_reviewer or is_shop or reporter):
        raise _not_found()                                  # not a party: the case does not exist for this person
    if case.state != CASE_DECIDED:
        raise ModerationError(409, "not-decided")
    against = _role_against(case)
    role = ROLE_REVIEWER if (against == ROLE_REVIEWER and is_reviewer) else (
        ROLE_SHOP if (against == ROLE_SHOP and is_shop) else None)
    if role is None:
        raise ModerationError(403, "decision-not-against-you")
    if db.query(ReviewDispute.id).filter(ReviewDispute.case_id == case.id).first() is not None:
        raise ModerationError(409, "already-disputed")
    now = utcnow()
    dispute = ReviewDispute(case_id=case.id, review_id=case.review_id, opened_by=user_uuid, opened_role=role,
                            statement=statement, opened_at=now,
                            respond_by=now + timedelta(days=DISPUTE_FIRST_RESPONSE_DAYS), state=DISPUTE_OPEN)
    db.add(dispute)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ModerationError(409, "already-disputed")
    db.refresh(dispute)
    return dispute


# ----------------------------- outcome (platform moderation, another moderator) -----------------------------

def resolve_dispute(sdb: Session, moderator: str, moderator_role: str, dispute_id: str, *, outcome: str,
                    reason: str) -> ReviewDispute:
    if outcome not in ("upheld", OUTCOME_OVERTURNED):
        raise ModerationError(422, "outcome-invalid")
    if not reason or not reason.strip():
        raise ModerationError(422, "reason-required")
    # H17-03 (2026-12-23): the dispute row is LOCKED first, then its case (always in that order; ``decide`` takes the
    # case alone) — two moderators adjudicating one dispute at once: the second waits, reads ``resolved`` and is
    # answered 409 ``already-resolved`` (it was the guard's 42501 "a recorded outcome is never rewritten" → 403).
    dispute = (sdb.query(ReviewDispute).filter(ReviewDispute.id == dispute_id)
               .populate_existing().with_for_update().one_or_none())
    if dispute is None:
        raise _not_found()
    if dispute.state != DISPUTE_OPEN:
        sdb.rollback()
        raise ModerationError(409, "already-resolved")
    case = (sdb.query(ReviewModerationCase).filter(ReviewModerationCase.id == dispute.case_id)
            .populate_existing().with_for_update().one())
    if case.decided_by == moderator:
        sdb.rollback()
        raise ModerationError(403, "decider-cannot-adjudicate")
    if dispute.opened_by == moderator:
        sdb.rollback()
        raise ModerationError(403, "party-cannot-adjudicate")
    now = utcnow()
    dispute.state, dispute.outcome, dispute.outcome_reason = DISPUTE_RESOLVED, outcome, reason
    dispute.resolved_by, dispute.resolved_role, dispute.resolved_at = moderator, (moderator_role or "")[:16], now
    sdb.flush()                         # the dispute first: the case guard admits a visibility change only after it
    if outcome == OUTCOME_OVERTURNED:
        case.hidden = case.decision == DECISION_KEEP
        sdb.flush()
    businesses.record_event(
        sdb, business_id=case.business_id, shop_id=case.shop_id, actor=moderator, actor_kind=ACTOR_KIND,
        event=EVENT_RESOLVED,
        detail={"case_id": case.id, "dispute_id": dispute.id, "review_id": case.review_id, "outcome": outcome,
                "reason": reason, "decision": case.decision, "opened_role": dispute.opened_role,
                "moderator_role": dispute.resolved_role, "review_visible": not case.hidden,
                "policy": "OD-38 / Q-06 safe default (open)"})
    try:
        sdb.commit()
    except IntegrityError:
        sdb.rollback()
        raise ModerationError(409, "already-resolved")
    sdb.refresh(dispute)
    return dispute
