"""M17 closure (2026-12-24; OD-41 decided by the Owner's direction of 2026-12-24, assignment §9.3; AC-17A-6) — a
SELLER's translation of a listing, versioned and append-only (services/listing_translation.py).

Only translations the SELLER wrote, or a machine draft the seller explicitly APPROVED, are stored — machine
translations are computed on request and never stored, so nothing machine-made is ever filed as the seller's words.
Each row is bound to the digest of the original it translates (``source_digest``): when the seller edits the original,
the translation is stale and is not served until the seller provides a new version. The original listing is never
written by this feature (byte-identical before and after).
"""
from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func

from PE.commerce.core.database import Base

ORIGINS = ("seller", "seller_approved_machine")


class ListingTranslation(Base):
    __tablename__ = "listing_translations"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    listing_id = Column(String, ForeignKey("listings.id"), nullable=False, index=True)
    locale = Column(String(16), nullable=False)
    version = Column(Integer, nullable=False)
    origin = Column(String(32), nullable=False)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    source_digest = Column(String(64), nullable=False)       # sha256 of the original title + description translated
    approved_by = Column(String, nullable=False)              # the seller account that wrote / approved it
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("listing_id", "locale", "version", name="uq_listing_translation_version"),
        CheckConstraint("origin IN ('seller', 'seller_approved_machine')", name="ck_listing_translation_origin"),
        CheckConstraint("version >= 1", name="ck_listing_translation_version"),
        Index("ix_listing_translation_lookup", "listing_id", "locale", "version"),
    )
