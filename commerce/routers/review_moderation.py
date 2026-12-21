"""Review moderation and dispute endpoints (M13 / WP-C13, AC-C13-2). The workflow: services/review_moderation.py.

  POST /reviews/{review_id}/reports                        any signed-in person but the reviewer (SELF)
  GET  /me/review-moderation                               the cases one is a party to (SELF)
  POST /me/review-moderation/{case_id}/dispute             the party a decision went against (SELF)
  GET  /moderation/review-cases?view=open|disputed|decided platform moderation (PLATFORM: Weespas staff / admin)
  GET  /moderation/review-cases/{case_id}                  platform moderation — reports and the audit trail
  POST /moderation/review-cases/{case_id}/decision         platform moderation — hide / keep + REQUIRED reason
  POST /moderation/review-disputes/{dispute_id}/outcome    platform moderation, not the moderator who decided

Every platform route runs on the staff purpose credential (OD-28; core/tenancy.py), never as the runtime role with a
wider context; production without that credential answers 503 (main.py). A refusal carries a fixed code.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from PE.commerce.core import tenancy
from PE.commerce.core.auth import CommercePrincipal, get_current_principal, require_staff
from PE.commerce.core.permissions import PLATFORM, SELF, declare
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.schemas import review_moderation as schemas
from PE.commerce.services import review_moderation as moderation

router = APIRouter(tags=["review-moderation"])


def _refuse(exc: moderation.ModerationError):
    raise HTTPException(status_code=exc.status_code, detail=exc.code)


@router.post("/reviews/{review_id}/reports", response_model=schemas.ReportOut, status_code=201)
@declare(SELF)
def report_review(
    review_id: str,
    body: schemas.ReportCreate,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.ReportOut:
    """Report a review. It enters moderation (its case opens, or the report joins the open one) and stays visible,
    marked under review, until a platform moderator decides — a report alone hides nothing (OD-38 safe default)."""
    try:
        report = moderation.report_review(db, principal.sub, review_id, reason=body.reason, note=body.note)
    except moderation.ModerationError as exc:
        _refuse(exc)
    return schemas.ReportOut(id=report.id, review_id=report.review_id, case_id=report.case_id, reason=report.reason,
                             created_at=report.created_at)


@router.get("/me/review-moderation", response_model=schemas.MyCasesOut)
@declare(SELF)
def my_review_moderation(
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.MyCasesOut:
    """The moderation cases the caller is a party to (reviewer, shop, reporter): the decision, its reason, the dispute
    and its outcome — never who moderated or who reported."""
    return schemas.MyCasesOut(items=[schemas.MyCaseOut(**c) for c in moderation.my_cases(db, principal.sub)])


@router.post("/me/review-moderation/{case_id}/dispute", response_model=schemas.DisputeOut, status_code=201)
@declare(SELF)
def open_dispute(
    case_id: str,
    body: schemas.DisputeCreate,
    db: Session = Depends(scoped_db),
    principal: CommercePrincipal = Depends(get_current_principal),
) -> schemas.DisputeOut:
    """Dispute a decision that went against the caller (the reviewer of a hidden review, the shop of a kept one) —
    once per decision."""
    try:
        dispute = moderation.open_dispute(db, principal.sub, case_id, statement=body.statement)
    except moderation.ModerationError as exc:
        _refuse(exc)
    return schemas.DisputeOut(**moderation._dispute_out(dispute))


@router.get("/moderation/review-cases", response_model=schemas.CaseListOut)
@declare(PLATFORM)
def review_cases(
    view: str = Query(default="open", pattern="^(open|disputed|decided)$"),
    db: Session = Depends(scoped_db),
    staff: CommercePrincipal = Depends(require_staff),
) -> schemas.CaseListOut:
    with tenancy.purpose_session("staff", fallback=db, operation="review_moderation.queue") as sdb:
        items = moderation.list_cases(sdb, view)
    return schemas.CaseListOut(view=view, items=[schemas.CaseOut(**c) for c in items])


@router.get("/moderation/review-cases/{case_id}", response_model=schemas.CaseDetailOut)
@declare(PLATFORM)
def review_case(
    case_id: str,
    db: Session = Depends(scoped_db),
    staff: CommercePrincipal = Depends(require_staff),
) -> schemas.CaseDetailOut:
    with tenancy.purpose_session("staff", fallback=db, operation="review_moderation.read") as sdb:
        try:
            detail = moderation.case_detail(sdb, case_id, viewer=staff.sub)
        except moderation.ModerationError as exc:
            _refuse(exc)
    return schemas.CaseDetailOut(**detail)


@router.post("/moderation/review-cases/{case_id}/decision", response_model=schemas.CaseDetailOut)
@declare(PLATFORM)
def decide_case(
    case_id: str,
    body: schemas.DecisionCreate,
    db: Session = Depends(scoped_db),
    staff: CommercePrincipal = Depends(require_staff),
) -> schemas.CaseDetailOut:
    """Hide or keep the review, with a REQUIRED reason; the decision and its reason are appended to the business's
    audit log in the same transaction. Answers the case with its audit trail."""
    with tenancy.purpose_session("staff", fallback=db, operation="review_moderation.decide") as sdb:
        try:
            moderation.decide(sdb, staff.sub, staff.role, case_id, decision=body.decision, reason=body.reason)
            detail = moderation.case_detail(sdb, case_id, viewer=staff.sub)
        except moderation.ModerationError as exc:
            _refuse(exc)
    return schemas.CaseDetailOut(**detail)


@router.post("/moderation/review-disputes/{dispute_id}/outcome", response_model=schemas.CaseDetailOut)
@declare(PLATFORM)
def resolve_dispute(
    dispute_id: str,
    body: schemas.OutcomeCreate,
    db: Session = Depends(scoped_db),
    staff: CommercePrincipal = Depends(require_staff),
) -> schemas.CaseDetailOut:
    """Record the outcome of a dispute (upheld / overturned) with a REQUIRED reason — never by the moderator who made
    the decision. Appended to the audit log; answers the case with its audit trail."""
    with tenancy.purpose_session("staff", fallback=db, operation="review_moderation.resolve") as sdb:
        try:
            dispute = moderation.resolve_dispute(sdb, staff.sub, staff.role, dispute_id, outcome=body.outcome,
                                                 reason=body.reason)
            detail = moderation.case_detail(sdb, dispute.case_id, viewer=staff.sub)
        except moderation.ModerationError as exc:
            _refuse(exc)
    return schemas.CaseDetailOut(**detail)
