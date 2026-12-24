"""M17-B — the person's location choices, append-only (24 §3; m17-location-data-flow.md).

One row per decision: a device (session) before sign-in, an account after. Purposes are bound (`discovery`,
`shop_insights`); a decision names the notice version it was made under. Nothing here holds a coordinate: a manual
choice records the AREA's name only. Append-only for every role (the trigger below, installed by migration
d0e1f2a3b4c5 on an upgraded database and on create for a fresh one): a choice is changed by a newer row, never by
rewriting the history. No foreign key to users: the consent history is accountability evidence that outlives a
session; an account's erasure decision for it follows the retention schedule (OD-24).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Column, DateTime, Index, String, func

from PE.weespas.core.database import Base, guard_on_create

PURPOSES = ("discovery", "shop_insights")
DECISIONS = ("granted", "declined", "manual", "revoked")
SUBJECT_KINDS = ("user", "session")


class LocationConsentEvent(Base):
    __tablename__ = "location_consent_events"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    subject_kind = Column(String(8), nullable=False)
    subject_id = Column(String(64), nullable=False)
    purpose = Column(String(24), nullable=False)
    decision = Column(String(12), nullable=False)
    notice_version = Column(String(32), nullable=False)
    area = Column(String(80), nullable=True)          # a manual choice: the area's NAME, never coordinates
    # M17 closure (2026-12-24): stamped by the application to the microsecond (a server default has one-second
    # resolution on SQLite, where a grant and its revocation in the same second tied); a remaining tie is resolved
    # fail-closed by services/location_consent.py (_latest: a withdrawal wins)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=func.now(),
                        nullable=False)

    __table_args__ = (
        CheckConstraint("subject_kind IN ('user', 'session')", name="ck_location_consent_subject_kind"),
        CheckConstraint("purpose IN ('discovery', 'shop_insights')", name="ck_location_consent_purpose"),
        CheckConstraint("decision IN ('granted', 'declined', 'manual', 'revoked')", name="ck_location_consent_decision"),
        CheckConstraint("area IS NULL OR decision = 'manual'", name="ck_location_consent_area_only_manual"),
        Index("ix_location_consent_subject", "subject_kind", "subject_id", "purpose", "created_at"),
    )


APPEND_ONLY_SQL = (
    """
        CREATE OR REPLACE FUNCTION location_consent_events_append_only()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'location_consent_events is append-only: % is not permitted (a choice is changed by a newer row)', TG_OP;
        END;
        $$ LANGUAGE plpgsql;
    """,
    """
        CREATE TRIGGER trg_location_consent_events_append_only
        BEFORE UPDATE OR DELETE OR TRUNCATE ON location_consent_events
        FOR EACH STATEMENT EXECUTE FUNCTION location_consent_events_append_only();
    """,
)

guard_on_create(LocationConsentEvent.__table__, *APPEND_ONLY_SQL)
