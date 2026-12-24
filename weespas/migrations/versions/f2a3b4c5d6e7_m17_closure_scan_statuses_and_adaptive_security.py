"""M17 closure: the H17 scan statuses as specified, and the adaptive-security decision / review records

ONE forward migration on the single head e1f2a3b4c5d6 (no published revision is rewritten; no second chain).

1. security_scan_runs.status (ck_security_scan_runs_status): adds drift_detected, baseline_missing, baseline_stale and
   pending_review (ops/db/drift.py STATUSES). The earlier spellings (drift, missing_baseline, stale_baseline) stay
   VALID — rows recorded before are history and are never rewritten (the table is append-only).
2. adaptive_security_decisions / adaptive_security_reviews (models/security_events.py; services/adaptive_security.py):
   append-only for every role (the same guard a fresh install gets from create_all). The CHECKs carry the safety
   rules into the database: a simulation decision is never applied; an enforcement-test decision is applied only to a
   synthetic subject; a hold or a restriction always requires a person's review.

Downgrade: refused while a decision or review exists (migrations/data_guard.py — they are evidence); the status
constraint returns to the earlier set only when no row uses a new status.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'f2a3b4c5d6e7'
down_revision: Union[str, Sequence[str], None] = 'e1f2a3b4c5d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("adaptive_security_decisions", "adaptive_security_reviews")
OLD_CHECK = ("status IN ('clean', 'drift', 'incomplete', 'failed', 'not_scanned', 'missing_baseline', "
             "'stale_baseline')")


def _set_check(sql: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE security_scan_runs DROP CONSTRAINT IF EXISTS ck_security_scan_runs_status")
        op.execute(f"ALTER TABLE security_scan_runs ADD CONSTRAINT ck_security_scan_runs_status CHECK ({sql})")
    else:                                                   # SQLite: a table rebuild (no guards exist there)
        with op.batch_alter_table("security_scan_runs") as b:
            b.drop_constraint("ck_security_scan_runs_status", type_="check")
            b.create_check_constraint("ck_security_scan_runs_status", sa.text(sql))


def upgrade() -> None:
    from PE.weespas.models import security_events as SE
    _set_check(SE.SCAN_STATUS_CHECK)
    bind = op.get_bind()
    for table in (SE.AdaptiveSecurityDecision, SE.AdaptiveSecurityReview):
        table.__table__.create(bind, checkfirst=True)        # after_create installs the guard (PostgreSQL)


def downgrade() -> None:
    from PE.weespas.migrations.data_guard import refuse_data_loss
    refuse_data_loss('f2a3b4c5d6e7', tables=TABLES, columns=())
    bind = op.get_bind()
    used = bind.execute(sa.text("SELECT count(*) FROM security_scan_runs WHERE status IN "
                                "('drift_detected', 'baseline_missing', 'baseline_stale', 'pending_review')")).scalar()
    if used:
        raise RuntimeError(f"downgrade below f2a3b4c5d6e7 refused: {used} scan run(s) carry a status the earlier "
                           "revision does not know (the run history is evidence and is never rewritten)")
    if bind.dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{t}_append_only ON {t}")
    for t in reversed(TABLES):
        op.drop_table(t)
    if bind.dialect.name == "postgresql":
        for t in TABLES:
            op.execute(f"DROP FUNCTION IF EXISTS {t}_append_only()")
    _set_check(OLD_CHECK)
