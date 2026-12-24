"""M17 follow-up (2026-12-23) — the platform's persistent security-event and alerting store, and privacy-cleanup evidence.

ONE store, in the Weespas database (the platform authority that already holds the account, session and audit chains),
written by the Weespas WORKER credential (Celery: the scheduled H17 drift scan — ops/db/drift.py — and future
detectors), and by the API for AI-tool decisions (ops/ai_guardrails/runtime.py). Commerce and Twin are covered by the
scan through their own read-only inspection roles; their findings are recorded here, never in their own databases (the
inspector can write nothing there).

    security_events        append-only: every detection occurrence (source service, kind, severity, fingerprint,
                           non-sensitive subject, detail without secrets / personal data)
    security_alerts        one row per fingerprint: state open → acknowledged → resolved (re-opened on recurrence);
                           guarded — what an alert IS never changes, occurrences never decrease, nothing is deleted
    security_scan_runs     append-only: every scheduled scan of every database — clean / drift / incomplete /
                           failed / not_scanned / missing_baseline / stale_baseline — so a scan that did NOT happen is
                           visible (staleness is computed from the last run, not assumed)
    ai_tool_approvals      a human approval of ONE AI tool request (digest-bound, expiring, single use)
    privacy_cleanup_events append-only: aggregate evidence of a privacy cleanup (counts only — never the data removed)

Every append-only table: BEFORE UPDATE / DELETE / TRUNCATE refused for every role (statement trigger), installed by
migration e1f2a3b4c5d6 on an upgraded database and on create for a fresh one (core.database.guard_on_create), and
registered in ops/db/privileges.py WEESPAS (start-up refuses a database where one is missing or disabled).
"""
from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON

from PE.weespas.core.database import Base, guard_on_create

SEVERITIES = ("info", "low", "medium", "high", "critical")
ALERT_STATES = ("open", "acknowledged", "resolved")
SCAN_STATUSES = ("clean", "drift", "incomplete", "failed", "not_scanned", "missing_baseline", "stale_baseline")
_JSON = JSON().with_variant(JSONB(), "postgresql")


SCAN_STATUSES = ("clean", "drift_detected", "incomplete", "failed", "not_scanned", "baseline_missing", "baseline_stale",
                 "pending_review")
LEGACY_SCAN_STATUSES = ("drift", "missing_baseline", "stale_baseline")
SCAN_STATUS_CHECK = "status IN (" + ", ".join(f"'{x}'" for x in (*SCAN_STATUSES, *LEGACY_SCAN_STATUSES)) + ")"

# M17 closure (2026-12-24) — adaptive security (services/adaptive_security.py)
SECURITY_MODES = ("simulation", "enforcement_test", "operational")
SECURITY_ACTIONS = ("allow", "monitor", "step_up", "revoke_session", "hold_operation", "restrict")
REVIEW_OUTCOMES = ("upheld", "false_positive", "modified", "lifted")


def _uuid() -> str:
    return str(uuid.uuid4())


class SecurityEvent(Base):
    __tablename__ = "security_events"

    id = Column(String(36), primary_key=True, default=_uuid)
    source = Column(String(32), nullable=False)          # weespas | commerce | twin | platform
    kind = Column(String(64), nullable=False)            # e.g. drift.rls_disabled, ai.tool.denied
    severity = Column(String(8), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    subject = Column(String(200), nullable=True)         # an object / identifier, never a secret or a number
    detail = Column(_JSON, nullable=False, default=dict)
    occurred_at = Column(DateTime(timezone=True), nullable=False)
    recorded_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("severity IN ('info', 'low', 'medium', 'high', 'critical')", name="ck_security_events_severity"),
        Index("ix_security_events_fingerprint", "fingerprint", "occurred_at"),
        Index("ix_security_events_source_kind", "source", "kind", "occurred_at"),
    )


class SecurityAlert(Base):
    __tablename__ = "security_alerts"

    fingerprint = Column(String(64), primary_key=True)
    source = Column(String(32), nullable=False)
    kind = Column(String(64), nullable=False)
    severity = Column(String(8), nullable=False)
    state = Column(String(16), nullable=False, default="open")
    subject = Column(String(200), nullable=True)
    first_seen_at = Column(DateTime(timezone=True), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), nullable=False)
    occurrences = Column(Integer, nullable=False, default=1)
    last_event_id = Column(String(36), nullable=True)
    acknowledged_by = Column(String(64), nullable=True)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    notified_at = Column(DateTime(timezone=True), nullable=True)
    notify_attempts = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        CheckConstraint("state IN ('open', 'acknowledged', 'resolved')", name="ck_security_alerts_state"),
        CheckConstraint("occurrences >= 1", name="ck_security_alerts_occurrences"),
        Index("ix_security_alerts_state", "state", "severity", "last_seen_at"),
    )


class SecurityScanRun(Base):
    __tablename__ = "security_scan_runs"

    id = Column(String(36), primary_key=True, default=_uuid)
    scanner = Column(String(32), nullable=False)         # h17-drift
    target = Column(String(32), nullable=False)          # weespas | commerce | twin
    status = Column(String(20), nullable=False)
    baseline_version = Column(String(64), nullable=True)
    findings = Column(Integer, nullable=False, default=0)
    error_class = Column(String(64), nullable=True)      # an exception CLASS name, never its message
    started_at = Column(DateTime(timezone=True), nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        # M17 closure (f2a3b4c5d6e7, 2026-12-24): the statuses of ops/db/drift.py STATUSES; the earlier spellings stay
        # valid for the rows recorded before (history is append-only and never rewritten)
        CheckConstraint(SCAN_STATUS_CHECK, name="ck_security_scan_runs_status"),
        Index("ix_security_scan_runs_target", "scanner", "target", "finished_at"),
    )


class AiToolApproval(Base):
    __tablename__ = "ai_tool_approvals"

    id = Column(String(36), primary_key=True, default=_uuid)
    request_digest = Column(String(64), nullable=False, unique=True)   # SHA-256 of the exact request (tool + args + actor)
    tool = Column(String(64), nullable=False)
    actor_subject = Column(String(64), nullable=False)                 # the person the AI acts for
    approver_subject = Column(String(64), nullable=False)              # a HUMAN; never the actor's model
    decided_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("expires_at > decided_at", name="ck_ai_tool_approvals_window"),
    )


class PrivacyCleanupEvent(Base):
    __tablename__ = "privacy_cleanup_events"

    id = Column(String(36), primary_key=True, default=_uuid)
    cleanup = Column(String(64), nullable=False)        # e.g. m17-unconsented-browser-coordinates
    table_name = Column(String(64), nullable=False)
    rows_affected = Column(Integer, nullable=False)
    criteria = Column(Text, nullable=False)             # the rule applied, in words (no data)
    ran_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _append_only(table: str) -> tuple[str, str]:
    return (
        f"""
        CREATE OR REPLACE FUNCTION {table}_append_only()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '{table} is append-only: % is not permitted', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """,
        f"""
        CREATE TRIGGER trg_{table}_append_only
        BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
        FOR EACH STATEMENT EXECUTE FUNCTION {table}_append_only();
        """,
    )


class AdaptiveSecurityDecision(Base):
    """One decision of the adaptive-security policy engine (services/adaptive_security.py), append-only: which policy
    (id + version) in which MODE decided which graduated ACTION for which subject and scope, on which evidence
    CATEGORY, why, how to recover, whether it was APPLIED (never in simulation) and whether a person must review it.
    No raw IP address or credential: ``subject_ref`` is the account / session id or a keyed digest."""
    __tablename__ = "adaptive_security_decisions"

    id = Column(String(36), primary_key=True, default=_uuid)
    policy_id = Column(String(64), nullable=False)
    policy_version = Column(Integer, nullable=False)
    mode = Column(String(20), nullable=False)
    signal = Column(String(64), nullable=False)               # e.g. auth.failed_login
    evidence_category = Column(String(64), nullable=False)    # e.g. credential_failures
    subject_kind = Column(String(16), nullable=False)         # account | session | source
    subject_ref = Column(String(128), nullable=False)
    operation_class = Column(String(16), nullable=False)      # routine | sensitive | authority | financial
    action = Column(String(20), nullable=False)
    applied = Column(Integer, nullable=False, default=0)      # 1 only when the mode allows it (never simulation)
    scope = Column(String(160), nullable=False)
    reason = Column(Text, nullable=False)
    recovery = Column(Text, nullable=False)
    review_required = Column(Integer, nullable=False, default=0)
    synthetic = Column(Integer, nullable=False, default=0)    # an enforcement-test subject (development data)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("mode IN ('simulation', 'enforcement_test', 'operational')", name="ck_asd_mode"),
        CheckConstraint("action IN ('allow', 'monitor', 'step_up', 'revoke_session', 'hold_operation', 'restrict')",
                        name="ck_asd_action"),
        CheckConstraint("mode <> 'simulation' OR applied = 0", name="ck_asd_simulation_never_applied"),
        CheckConstraint("mode <> 'enforcement_test' OR applied = 0 OR synthetic = 1",
                        name="ck_asd_test_enforcement_only_on_synthetic"),
        CheckConstraint("action NOT IN ('hold_operation', 'restrict') OR review_required = 1",
                        name="ck_asd_serious_needs_review"),
        Index("ix_asd_subject", "subject_kind", "subject_ref", "created_at"),
    )


class AdaptiveSecurityReview(Base):
    """A person's review of a decision, append-only: outcome (upheld / false_positive / modified / lifted), note.
    ``test_only``: an isolated test reviewer (enforcement-test mode) — never counted in operation."""
    __tablename__ = "adaptive_security_reviews"

    id = Column(String(36), primary_key=True, default=_uuid)
    decision_id = Column(String(36), nullable=False, index=True)
    reviewer_ref = Column(String(128), nullable=False)
    outcome = Column(String(20), nullable=False)
    note = Column(Text, nullable=True)
    test_only = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("outcome IN ('upheld', 'false_positive', 'modified', 'lifted')", name="ck_asr_outcome"),
    )


APPEND_ONLY_TABLES = ("security_events", "security_scan_runs", "privacy_cleanup_events",
                      # M17 closure (f2a3b4c5d6e7): adaptive-security decisions and their reviews
                      "adaptive_security_decisions", "adaptive_security_reviews")

ALERT_GUARD_SQL = (
    r"""
    CREATE OR REPLACE FUNCTION security_alerts_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public AS $fn$
    BEGIN
        IF TG_OP <> 'UPDATE' THEN
            RAISE EXCEPTION 'security_alerts: % is not permitted (an alert is resolved, never removed)', TG_OP;
        END IF;
        IF NEW.fingerprint IS DISTINCT FROM OLD.fingerprint OR NEW.source IS DISTINCT FROM OLD.source
           OR NEW.kind IS DISTINCT FROM OLD.kind OR NEW.first_seen_at IS DISTINCT FROM OLD.first_seen_at THEN
            RAISE EXCEPTION 'security_alerts: what an alert is never changes';
        END IF;
        IF NEW.occurrences < OLD.occurrences OR NEW.last_seen_at < OLD.last_seen_at THEN
            RAISE EXCEPTION 'security_alerts: occurrences and last_seen_at never go back';
        END IF;
        RETURN NEW;
    END $fn$
    """,
    """
    CREATE TRIGGER trg_security_alerts_guard BEFORE UPDATE OR DELETE ON security_alerts
    FOR EACH ROW EXECUTE FUNCTION security_alerts_guard();
    """,
    """
    CREATE TRIGGER trg_security_alerts_no_truncate BEFORE TRUNCATE ON security_alerts
    FOR EACH STATEMENT EXECUTE FUNCTION security_alerts_guard();
    """,
)

APPROVAL_GUARD_SQL = (
    r"""
    CREATE OR REPLACE FUNCTION ai_tool_approvals_guard() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public AS $fn$
    BEGIN
        IF TG_OP <> 'UPDATE' THEN
            RAISE EXCEPTION 'ai_tool_approvals: % is not permitted', TG_OP;
        END IF;
        IF (to_jsonb(NEW) - 'used_at') IS DISTINCT FROM (to_jsonb(OLD) - 'used_at') THEN
            RAISE EXCEPTION 'ai_tool_approvals: an approval never changes (only its single use is recorded)';
        END IF;
        IF OLD.used_at IS NOT NULL THEN
            RAISE EXCEPTION 'ai_tool_approvals: an approval is used once';
        END IF;
        IF NEW.used_at IS NOT NULL AND NEW.used_at >= OLD.expires_at THEN
            RAISE EXCEPTION 'ai_tool_approvals: the approval expired';
        END IF;
        RETURN NEW;
    END $fn$
    """,
    """
    CREATE TRIGGER trg_ai_tool_approvals_guard BEFORE UPDATE OR DELETE ON ai_tool_approvals
    FOR EACH ROW EXECUTE FUNCTION ai_tool_approvals_guard();
    """,
    """
    CREATE TRIGGER trg_ai_tool_approvals_no_truncate BEFORE TRUNCATE ON ai_tool_approvals
    FOR EACH STATEMENT EXECUTE FUNCTION ai_tool_approvals_guard();
    """,
)

GUARD_SQL: dict[str, tuple[str, ...]] = {
    **{t: _append_only(t) for t in APPEND_ONLY_TABLES},
    "security_alerts": ALERT_GUARD_SQL,
    "ai_tool_approvals": APPROVAL_GUARD_SQL,
}

for _table, _sql in ((SecurityEvent.__table__, GUARD_SQL["security_events"]),
                     (SecurityScanRun.__table__, GUARD_SQL["security_scan_runs"]),
                     (PrivacyCleanupEvent.__table__, GUARD_SQL["privacy_cleanup_events"]),
                     (SecurityAlert.__table__, GUARD_SQL["security_alerts"]),
                     (AiToolApproval.__table__, GUARD_SQL["ai_tool_approvals"]),
                     (AdaptiveSecurityDecision.__table__, GUARD_SQL["adaptive_security_decisions"]),
                     (AdaptiveSecurityReview.__table__, GUARD_SQL["adaptive_security_reviews"])):
    guard_on_create(_table, *_sql)
