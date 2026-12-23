"""M17 follow-up: the security-event / alert store, AI-tool approvals, privacy-cleanup evidence, and the cleanup of
historical browser coordinates that have no recorded consent

ONE forward migration on the single head d0e1f2a3b4c5 (the published M17 revision is not rewritten).

1. Tables (models/security_events.py — the same definitions and guard SQL a fresh install gets from create_all):
   security_events, security_alerts, security_scan_runs, ai_tool_approvals, privacy_cleanup_events.
2. Historical cleanup (M17-B, AC-17B-6). WHERE: `user_sessions.geo_lat / geo_lng` with `geo_source = 'browser'` —
   written ONLY by POST /api/v1/sessions/geo (routers/sessions.py), which before M17 accepted a position from the
   silent on-load read without any choice (m17-location-data-flow.md L1 / L2b). WHAT: those coordinates are cleared
   (`geo_source` too) unless the LATEST `discovery` decision recorded for the session or its account is `granted`
   under any notice. NOT TOUCHED: `geo_source = 'ip'` (network-derived, a different provenance), NULL sources, every
   other column of the session, search logs (their provenance is mixed: a typed place, a map centre or a device
   position — not established as browser-derived), properties, shops, buildings. Deterministic (one statement over a
   fixed rule), idempotent and safe to re-run (a cleared row no longer matches). No consent is fabricated. Evidence: one
   `privacy_cleanup_events` row with the COUNT; nothing of the coordinates is logged or kept.

Downgrade: the tables are dropped only when empty (migrations/data_guard.py — a security event, an alert history or a
cleanup record is evidence); the cleared coordinates are NOT restored (they are gone by design) and the downgrade says
so.

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import logging

from alembic import op
import sqlalchemy as sa

revision: str = 'e1f2a3b4c5d6'
down_revision: Union[str, Sequence[str], None] = 'd0e1f2a3b4c5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")
CLEANUP = "m17-unconsented-browser-coordinates"
CRITERIA = ("user_sessions.geo_lat/geo_lng/geo_source cleared where geo_source = 'browser' and the latest 'discovery' "
            "decision recorded for the session or its account is not 'granted' (or none exists)")
TABLES = ("security_events", "security_alerts", "security_scan_runs", "ai_tool_approvals", "privacy_cleanup_events")

CLEANUP_SQL = """
WITH latest AS (
    SELECT DISTINCT ON (subject_kind, subject_id) subject_kind, subject_id, decision
      FROM location_consent_events
     WHERE purpose = 'discovery'
     ORDER BY subject_kind, subject_id, created_at DESC, id DESC
)
UPDATE user_sessions s
   SET geo_lat = NULL, geo_lng = NULL, geo_source = NULL
 WHERE s.geo_source = 'browser'
   AND NOT EXISTS (
        SELECT 1 FROM latest l
         WHERE l.decision = 'granted'
           AND ((l.subject_kind = 'session' AND l.subject_id = s.id)
                OR (l.subject_kind = 'user' AND s.user_id IS NOT NULL AND l.subject_id = s.user_id)))
"""


def upgrade() -> None:
    bind = op.get_bind()
    from PE.weespas.models import security_events as SE
    for table in (SE.SecurityEvent, SE.SecurityAlert, SE.SecurityScanRun, SE.AiToolApproval, SE.PrivacyCleanupEvent):
        table.__table__.create(bind, checkfirst=True)        # after_create installs the guard (PostgreSQL)
    if bind.dialect.name != "postgresql":
        return
    cleared = bind.execute(sa.text(CLEANUP_SQL)).rowcount
    bind.execute(sa.text("INSERT INTO privacy_cleanup_events (id, cleanup, table_name, rows_affected, criteria) "
                         "VALUES (gen_random_uuid()::text, :c, 'user_sessions', :n, :k)"),
                 {"c": CLEANUP, "n": int(cleared or 0), "k": CRITERIA})
    log.info("%s: %d session row(s) cleared (count only; no coordinate is logged)", CLEANUP, int(cleared or 0))


def downgrade() -> None:
    from PE.weespas.migrations.data_guard import refuse_data_loss
    refuse_data_loss('e1f2a3b4c5d6', tables=TABLES, columns=())
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{t}_append_only ON {t}")
        op.execute("DROP TRIGGER IF EXISTS trg_security_alerts_guard ON security_alerts")
        op.execute("DROP TRIGGER IF EXISTS trg_security_alerts_no_truncate ON security_alerts")
        op.execute("DROP TRIGGER IF EXISTS trg_ai_tool_approvals_guard ON ai_tool_approvals")
        op.execute("DROP TRIGGER IF EXISTS trg_ai_tool_approvals_no_truncate ON ai_tool_approvals")
    for t in reversed(TABLES):
        op.drop_table(t)
    if bind.dialect.name == "postgresql":
        for f in ("security_events_append_only", "security_scan_runs_append_only", "privacy_cleanup_events_append_only",
                  "security_alerts_guard", "ai_tool_approvals_guard"):
            op.execute(f"DROP FUNCTION IF EXISTS {f}()")
    log.warning("downgrade below e1f2a3b4c5d6: the browser coordinates cleared by %s are NOT restored — the cleanup "
                "is irreversible by design (no consent existed for them)", CLEANUP)
