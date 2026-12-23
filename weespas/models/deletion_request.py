from sqlalchemy import Column, String, DateTime, Text, ForeignKey, Index, text
from sqlalchemy.sql import func
import uuid
from PE.weespas.core.database import Base


class DeletionRequest(Base):
    """Staff requests to delete a user/agent — requires admin approval."""
    __tablename__ = "deletion_requests"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    target_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    target_user_name_snapshot = Column(String, nullable=True)
    requested_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    reason = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="pending", index=True)  # "pending", "approved", "rejected"
    reviewed_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # The database's own word (hardening round 2026-12-22; revision c7d8e9f0a1b2 adds it to an existing
        # database, after closing duplicates): one PENDING deletion request per target account. (A request whose
        # target was erased — target_user_id NULL — is outside it: NULLs never collide.)
        Index("uq_deletion_requests_one_pending", "target_user_id", unique=True,
              postgresql_where=text("status = 'pending'"), sqlite_where=text("status = 'pending'")),
    )
