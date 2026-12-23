"""M17: users.preferred_locale + location_consent_events (append-only)

M17-A: the language a person chose (NULL = never chosen; the default en-KE) — used for messages sent while they are
offline. M17-B: one append-only row per location decision (granted / declined / manual / revoked) per purpose
(discovery / shop_insights), for a session before sign-in and for the account after; the notice version it was made
under; a manual choice's AREA name only, never coordinates. Additive. `users` is a legacy table outside MANAGED_TABLES:
its column is hand-written here (the convention of c9d0e1f2a3b4); a fresh install gets both from create_all
(models/user.py, models/location_consent.py — the same trigger SQL via guard_on_create).

Revision ID: d0e1f2a3b4c5
Revises: c7d8e9f0a1b2
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd0e1f2a3b4c5'
down_revision: Union[str, Sequence[str], None] = 'c7d8e9f0a1b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("users")}
    if "preferred_locale" not in cols:
        op.add_column("users", sa.Column("preferred_locale", sa.String(length=16), nullable=True))
    op.create_table(
        "location_consent_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("subject_kind", sa.String(length=8), nullable=False),
        sa.Column("subject_id", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=24), nullable=False),
        sa.Column("decision", sa.String(length=12), nullable=False),
        sa.Column("notice_version", sa.String(length=32), nullable=False),
        sa.Column("area", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("subject_kind IN ('user', 'session')", name="ck_location_consent_subject_kind"),
        sa.CheckConstraint("purpose IN ('discovery', 'shop_insights')", name="ck_location_consent_purpose"),
        sa.CheckConstraint("decision IN ('granted', 'declined', 'manual', 'revoked')", name="ck_location_consent_decision"),
        sa.CheckConstraint("area IS NULL OR decision = 'manual'", name="ck_location_consent_area_only_manual"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_location_consent_subject", "location_consent_events",
                    ["subject_kind", "subject_id", "purpose", "created_at"])
    if bind.dialect.name == "postgresql":
        from PE.weespas.models.location_consent import APPEND_ONLY_SQL
        for stmt in APPEND_ONLY_SQL:
            op.execute(stmt)


def downgrade() -> None:
    # 2026-12-23: never destroy data by accident (weespas/migrations/data_guard.py)
    from PE.weespas.migrations.data_guard import refuse_data_loss
    refuse_data_loss('d0e1f2a3b4c5', tables=('location_consent_events',), columns=(('users', 'preferred_locale'),))
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_location_consent_events_append_only ON location_consent_events")
        op.execute("DROP FUNCTION IF EXISTS location_consent_events_append_only()")
    op.drop_index("ix_location_consent_subject", table_name="location_consent_events")
    op.drop_table("location_consent_events")
    op.drop_column("users", "preferred_locale")
