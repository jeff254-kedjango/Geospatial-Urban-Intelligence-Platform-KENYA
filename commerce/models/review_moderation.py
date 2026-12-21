"""Review moderation and disputes (M13 / WP-C13, AC-C13-2) — reports, moderation cases, disputes.

The criterion (15 §11 item 10): "A reported review enters moderation; a decision and its reason are in the audit log;
a dispute follows the M13 workflow to a recorded outcome." OD-38 (moderation, disputes) and Q-06 (dispute SLA and
adjudicator) are OPEN Owner decisions; what is built is their SAFE DEFAULT (docs/commerce/review-moderation.md):

  * ``review_reports``           a signed-in person reports a review, once per review (UNIQUE review + reporter), with
                                 a reason code and an optional note. APPEND-ONLY. A report changes NOTHING by itself:
                                 the review stays visible, marked "under review", until a person decides.
  * ``review_moderation_cases``  the moderation queue. One OPEN case per review at a time (partial UNIQUE); the first
                                 report opens it, later reports join it. A platform moderator (Weespas staff / admin)
                                 decides ``hide`` or ``keep`` with a REQUIRED reason; the decision is never rewritten
                                 (database guard). ``hidden`` is the review's effective visibility: a hidden review is
                                 soft-hidden — never deleted — and is excluded from every public list and rating.
  * ``review_disputes``          the party a decision went against (the reviewer of a hidden review; the shop of a
                                 kept one) disputes it ONCE, with a statement. A DIFFERENT platform moderator records
                                 the outcome — ``upheld`` (the decision stands) or ``overturned`` (the visibility is
                                 reversed) — with a required reason. Final; never rewritten.

THE AUDIT LOG is not here: every decision and every dispute outcome is ALSO appended to ``business_identity_events``
(the existing append-only audit log of the review's business, models/business.py), with the reason, in the same
transaction (services/review_moderation.py). No second audit log exists.

``*_uuid`` / ``*_by`` values are Weespas identities (the token ``sub``) — never a foreign key (separate database).
"""
import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.sql import func

from PE.commerce.core.database import Base, utcnow

# Reason codes of a report (what the reporter says is wrong). Engineering vocabulary, not a policy: OD-38 open.
REPORT_REASONS = ("abusive", "false_or_misleading", "personal_information", "spam", "other")
CASE_OPEN, CASE_DECIDED = "open", "decided"
DECISION_HIDE, DECISION_KEEP = "hide", "keep"
DISPUTE_OPEN, DISPUTE_RESOLVED = "open", "resolved"
OUTCOME_UPHELD, OUTCOME_OVERTURNED = "upheld", "overturned"
ROLE_REVIEWER, ROLE_SHOP = "reviewer", "shop"
NOTE_MAX = 500
REASON_MAX = 1000
STATEMENT_MAX = 1000


def _id() -> str:
    return str(uuid.uuid4())


class ReviewModerationCase(Base):
    __tablename__ = "review_moderation_cases"

    id = Column(String, primary_key=True, default=_id)
    review_id = Column(String, ForeignKey("reviews.id"), nullable=False, index=True)
    # Denormalised from the review (and its listing's shop) when the case opens: the moderator's queue and the
    # shop's own view read the case alone; business_id names the audit log the decision is appended to.
    seller_id = Column(String, ForeignKey("sellers.id"), nullable=False, index=True)
    shop_id = Column(String, ForeignKey("shops.id"), nullable=False)
    business_id = Column(String, ForeignKey("businesses.id"), nullable=False)
    opened_by = Column(String, nullable=False)                  # the first reporter
    opened_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    state = Column(String(16), nullable=False, default=CASE_OPEN, server_default=CASE_OPEN)
    decision = Column(String(8), nullable=True)                 # hide | keep
    decision_reason = Column(Text, nullable=True)
    decided_by = Column(String, nullable=True)
    decided_role = Column(String(16), nullable=True)            # the Weespas role at the decision (staff | admin)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    # The review's effective visibility from this case: true only after a ``hide`` decision (or a ``keep`` overturned
    # on dispute). A report alone never sets it.
    hidden = Column(Boolean, nullable=False, default=False, server_default=text("false"))

    __table_args__ = (
        CheckConstraint("state IN ('open', 'decided')", name="ck_review_moderation_cases_state"),
        CheckConstraint("decision IS NULL OR decision IN ('hide', 'keep')", name="ck_review_moderation_cases_decision"),
        CheckConstraint(
            "(state = 'open' AND decision IS NULL AND decision_reason IS NULL AND decided_by IS NULL "
            "AND decided_at IS NULL AND NOT hidden) OR "
            "(state = 'decided' AND decision IS NOT NULL AND decision_reason IS NOT NULL AND decided_by IS NOT NULL "
            "AND decided_at IS NOT NULL)", name="ck_review_moderation_cases_decided"),
        CheckConstraint("decision_reason IS NULL OR length(trim(decision_reason)) > 0",
                        name="ck_review_moderation_cases_reason"),
        # one OPEN case per review: later reports join it
        Index("uq_review_moderation_cases_open", "review_id", unique=True,
              postgresql_where=text("state = 'open'"), sqlite_where=text("state = 'open'")),
        Index("ix_review_moderation_cases_state", "state", "opened_at"),
    )


class ReviewReport(Base):
    __tablename__ = "review_reports"

    id = Column(String, primary_key=True, default=_id)
    review_id = Column(String, ForeignKey("reviews.id"), nullable=False, index=True)
    case_id = Column(String, ForeignKey("review_moderation_cases.id"), nullable=False, index=True)
    reporter_uuid = Column(String, nullable=False, index=True)
    reason = Column(String(32), nullable=False)
    note = Column(String(NOTE_MAX), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("review_id", "reporter_uuid", name="uq_review_reports_once"),
        CheckConstraint("reason IN ('abusive', 'false_or_misleading', 'personal_information', 'spam', 'other')",
                        name="ck_review_reports_reason"),
    )


class ReviewDispute(Base):
    __tablename__ = "review_disputes"

    id = Column(String, primary_key=True, default=_id)
    case_id = Column(String, ForeignKey("review_moderation_cases.id"), nullable=False)
    review_id = Column(String, ForeignKey("reviews.id"), nullable=False, index=True)
    opened_by = Column(String, nullable=False, index=True)
    opened_role = Column(String(16), nullable=False)            # reviewer | shop
    statement = Column(Text, nullable=False)
    opened_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())
    # The provisional first-response date (06 §7: "a provisional SLA of 30 days for first response is a product
    # decision (Q-06)"). Shown, never enforced: nothing happens automatically when it passes.
    respond_by = Column(DateTime(timezone=True), nullable=False)
    state = Column(String(16), nullable=False, default=DISPUTE_OPEN, server_default=DISPUTE_OPEN)
    outcome = Column(String(16), nullable=True)                 # upheld | overturned
    outcome_reason = Column(Text, nullable=True)
    resolved_by = Column(String, nullable=True)
    resolved_role = Column(String(16), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("case_id", name="uq_review_disputes_case"),        # a decision is disputed once
        CheckConstraint("opened_role IN ('reviewer', 'shop')", name="ck_review_disputes_role"),
        CheckConstraint("state IN ('open', 'resolved')", name="ck_review_disputes_state"),
        CheckConstraint("outcome IS NULL OR outcome IN ('upheld', 'overturned')", name="ck_review_disputes_outcome"),
        CheckConstraint(
            "(state = 'open' AND outcome IS NULL AND outcome_reason IS NULL AND resolved_by IS NULL "
            "AND resolved_at IS NULL) OR "
            "(state = 'resolved' AND outcome IS NOT NULL AND outcome_reason IS NOT NULL AND resolved_by IS NOT NULL "
            "AND resolved_at IS NOT NULL)", name="ck_review_disputes_resolved"),
        CheckConstraint("length(trim(statement)) > 0", name="ck_review_disputes_statement"),
        CheckConstraint("outcome_reason IS NULL OR length(trim(outcome_reason)) > 0",
                        name="ck_review_disputes_reason"),
        # nobody resolves a dispute they opened
        CheckConstraint("resolved_by IS NULL OR resolved_by <> opened_by", name="ck_review_disputes_not_self"),
        Index("ix_review_disputes_state", "state", "opened_at"),
    )
