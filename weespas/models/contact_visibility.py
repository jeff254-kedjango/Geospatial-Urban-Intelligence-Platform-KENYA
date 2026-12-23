"""Who may see a person's FULL phone number (Owner direction of 2026-12-22) — the record AT THE SOURCE of the number.

A person's phone number lives in Weespas (``users.phone``). A shop sees it in full only while the person SUBSCRIBES to
the shop and accepted the notice that says so; a shop the person merely bought from sees the partial form
(services/phone_masking.py). The subscription itself is Commerce's row (``shop_subscriptions``: when the notice was
accepted, which version). THIS table is Weespas's own half of it, without which no full number leaves Weespas
(services/contact_visibility.py):

  * ``active``     Commerce reported the subscription and its accepted notice; in the SAME transaction Weespas filed
                   the person's inbox notification ("… can now see your phone number"). ``subscription_ref`` is that
                   subscription: a later subscription (after an unsubscribe) is another reference and needs its own
                   notice — an old grant never serves a new subscription.
  * ``withdrawn``  the person unsubscribed (Commerce reported it), or unblocked a shop they had blocked. Nothing is
                   visible; a new subscription with a new notice makes it ``active`` again.
  * ``blocked``    the person blocked the shop (the shop floor's customer block, ``sf_blocks``) — written in the same
                   transaction as the block. Nothing is visible and NO grant is accepted while it stands: a blocked
                   shop cannot be subscribed to until the person unblocks it.

One row per (person, party). ``party_kind`` is ``shop`` — the only thing that can be subscribed to today (there are
no channels and no following of a person in the product; the column exists so that a second kind is a CHECK change,
not a new table).

A plain per-user table like ``notifications``: no row-level security (the service-to-service lookup that reads it has
no signed-in person; the API scopes every user-facing read to the caller). ON DELETE CASCADE: erasing the account
removes its rows in the same transaction. It holds no phone number.
"""
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, String
from sqlalchemy.sql import func

from PE.weespas.core.database import Base

PARTY_SHOP = "shop"
PARTY_KINDS = (PARTY_SHOP,)
ACTIVE, WITHDRAWN, BLOCKED = "active", "withdrawn", "blocked"
STATES = (ACTIVE, WITHDRAWN, BLOCKED)


class PhoneVisibilityGrant(Base):
    __tablename__ = "phone_visibility_grants"

    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    party_kind = Column(String(8), primary_key=True, default=PARTY_SHOP)
    party_id = Column(String(64), primary_key=True)             # a Commerce shop id (no FK: another service's row)
    state = Column(String(12), nullable=False)
    subscription_ref = Column(String(64), nullable=True)        # Commerce shop_subscriptions.id
    notice_version = Column(String(32), nullable=True)
    party_name = Column(String(120), nullable=True)             # the shop's published name when the grant was made
    accepted_at = Column(DateTime(timezone=True), nullable=True)   # when the person accepted the notice (Commerce)
    granted_at = Column(DateTime(timezone=True), nullable=True)    # when Weespas recorded it and notified the person
    ended_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("party_kind IN ('shop')", name="ck_phone_visibility_party_kind"),
        CheckConstraint("state IN ('active', 'withdrawn', 'blocked')", name="ck_phone_visibility_state"),
        # an active grant always names its subscription, its notice and when it was made
        CheckConstraint("state <> 'active' OR (subscription_ref IS NOT NULL AND notice_version IS NOT NULL "
                        "AND granted_at IS NOT NULL)", name="ck_phone_visibility_active_complete"),
        # the lookup of a shop's reads: WHERE party_kind = ? AND party_id = ? AND user_id IN (…)
        Index("idx_phone_visibility_party", "party_kind", "party_id", "state"),
    )
