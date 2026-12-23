"""phone_visibility_grants: who may see a person's full phone number — per subscription, with a recorded notice;
and four one-row-only database backstops (unique partial indexes)

Owner direction of 2026-12-22 (contact visibility). It REPLACES the account-wide setting
``users.share_phone_with_shops`` of WP-C12 (PRIV-SHOP-07, 2026-12-17): a shop sees a person's FULL number only while
the person subscribes to the shop and accepted the notice that says so; a shop the person only bought from sees the
partial form (services/phone_masking.py).

ADDITIVE: one new table on the MANAGED_TABLES allow-list (migrations/env.py); no column or table is dropped.

  * phone_visibility_grants   PK (user_id, party_kind, party_id). state 'active' | 'withdrawn' | 'blocked';
                              subscription_ref (the Commerce subscription the grant belongs to), notice_version,
                              party_name, accepted_at, granted_at, ended_at, updated_at. CHECKs: the kinds, the
                              states, and "an active grant names its subscription, notice version and time".
                              user_id REFERENCES users ON DELETE CASCADE (account erasure removes the rows in the
                              same transaction, the pattern of `notifications`). It holds NO phone number.
                              No row-level security (models/contact_visibility.py says why); the runtime roles
                              receive their table privileges through the role model's default privileges
                              (ops/db/privileges.py), like `notifications` and `memos`.

THE MIGRATION OF MEANING (both statements are idempotent):

  1. EXISTING BLOCKS. Every customer block that stands (``sf_blocks``: blocked_by = 'customer', kind = 'block') gets
     a 'blocked' row: a shop a person blocked BEFORE this release is refused the number, and refused a new grant,
     exactly like one blocked after it. (No 'active' row is created by this revision for anybody: nobody has seen
     the notice yet, so no shop sees a full number after the upgrade until a person accepts it.)
  2. THE OLD SETTING. ``users.share_phone_with_shops`` is set to false for every account. Nothing reads the column
     any more, so this changes no behaviour — it removes a stale consent that no longer means anything (a person who
     had it ON is not exposed by it; a person who had it OFF is not exposed without the new notice). The column
     itself stays.

FOUR DATABASE BACKSTOPS (hardening round 2026-12-22, handed over by the Weespas concurrency hunt): partial UNIQUE
indexes for invariants the application already keeps with row locks — the database now refuses a writer that does
not go through them. Each index is declared on its model too (a fresh install gets it from create_all); a table that
does not exist in this database is skipped. Existing duplicates are resolved FIRST, keeping the OLDEST row and never
deleting one:

  * uq_role_apps_one_pending          role_applications (applicant_id, role_requested) WHERE status = 'pending'
        later duplicates → status 'rejected', reviewed_at now, review_note says it duplicates an earlier pending
        application (the earlier one stays pending for the reviewers);
  * uq_deletion_requests_one_pending  deletion_requests (target_user_id) WHERE status = 'pending'
        later duplicates → status 'rejected', reviewed_at now, review_note likewise (a request whose target was
        erased — target_user_id NULL — is not a duplicate of anything);
  * uq_property_images_one_main       property_images (property_id) WHERE is_main
        later main images → is_main false (the image stays; the oldest main image stays the main one);
  * uq_sf_calls_one_live              sf_calls (conversation_id) WHERE state IN ('ringing', 'accepted', 'connected')
        later live calls → state 'failed', ended_at now, ended_by 'system', end_reason 'duplicate-live-call'.

Idempotent (a development create_all may already have made the table and the indexes). On SQLite (tests / single-user
development) create_all builds them and there is no data to migrate; nothing to do here.

Downgrade drops the table and the four indexes (the previous release does not know them). It does NOT restore the
old setting's values — they are gone by design, and the previous release's default (false: no number leaves Weespas)
is the safe one — and it does not undo the duplicate resolution.

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1
Create Date: 2026-12-22
"""
import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c7d8e9f0a1b2'
down_revision: Union[str, Sequence[str], None] = 'b6c7d8e9f0a1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

BACKFILL_BLOCKS_SQL = (
    "INSERT INTO phone_visibility_grants (user_id, party_kind, party_id, state, ended_at, updated_at) "
    "SELECT b.customer_user_id, 'shop', b.shop_id, 'blocked', now(), now() FROM sf_blocks b "
    "JOIN users u ON u.id = b.customer_user_id "
    "WHERE b.blocked_by = 'customer' AND b.kind = 'block' "
    "ON CONFLICT (user_id, party_kind, party_id) DO UPDATE SET state = 'blocked', updated_at = now() "
    "WHERE phone_visibility_grants.state <> 'blocked'")
CLEAR_RETIRED_SETTING_SQL = "UPDATE users SET share_phone_with_shops = false WHERE share_phone_with_shops"


# (table, index, the rows the index constrains, how its duplicates are resolved — keeping the OLDEST)
_NOTE = "Closed by migration c7d8e9f0a1b2: a duplicate of an earlier pending "
ONE_ROW_BACKSTOPS: tuple[tuple[str, str, str, str], ...] = (
    ("role_applications", "uq_role_apps_one_pending",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_role_apps_one_pending ON role_applications (applicant_id, role_requested) "
     "WHERE status = 'pending'",
     "UPDATE role_applications r SET status = 'rejected', reviewed_at = now(), "
     f"review_note = '{_NOTE}application for the same role' "
     "FROM (SELECT id, row_number() OVER (PARTITION BY applicant_id, role_requested "
     "ORDER BY created_at ASC NULLS LAST, id ASC) AS n FROM role_applications WHERE status = 'pending') d "
     "WHERE r.id = d.id AND d.n > 1"),
    ("deletion_requests", "uq_deletion_requests_one_pending",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_deletion_requests_one_pending ON deletion_requests (target_user_id) "
     "WHERE status = 'pending'",
     "UPDATE deletion_requests r SET status = 'rejected', reviewed_at = now(), "
     f"review_note = '{_NOTE}deletion request for the same account' "
     "FROM (SELECT id, row_number() OVER (PARTITION BY target_user_id "
     "ORDER BY created_at ASC NULLS LAST, id ASC) AS n FROM deletion_requests "
     "WHERE status = 'pending' AND target_user_id IS NOT NULL) d WHERE r.id = d.id AND d.n > 1"),
    ("property_images", "uq_property_images_one_main",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_property_images_one_main ON property_images (property_id) WHERE is_main",
     "UPDATE property_images p SET is_main = false "
     "FROM (SELECT id, row_number() OVER (PARTITION BY property_id "
     'ORDER BY created_at ASC NULLS LAST, "order" ASC NULLS LAST, id ASC) AS n FROM property_images '
     "WHERE is_main) d WHERE p.id = d.id AND d.n > 1"),
    ("sf_calls", "uq_sf_calls_one_live",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_sf_calls_one_live ON sf_calls (conversation_id) "
     "WHERE state IN ('ringing', 'accepted', 'connected')",
     "UPDATE sf_calls c SET state = 'failed', ended_at = now(), ended_by = 'system', "
     "end_reason = 'duplicate-live-call' "
     "FROM (SELECT id, row_number() OVER (PARTITION BY conversation_id ORDER BY created_at ASC, id ASC) AS n "
     "FROM sf_calls WHERE state IN ('ringing', 'accepted', 'connected')) d WHERE c.id = d.id AND d.n > 1"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    have = set(sa.inspect(bind).get_table_names())
    if "phone_visibility_grants" not in have:
        op.create_table('phone_visibility_grants',
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('party_kind', sa.String(length=8), nullable=False),
        sa.Column('party_id', sa.String(length=64), nullable=False),
        sa.Column('state', sa.String(length=12), nullable=False),
        sa.Column('subscription_ref', sa.String(length=64), nullable=True),
        sa.Column('notice_version', sa.String(length=32), nullable=True),
        sa.Column('party_name', sa.String(length=120), nullable=True),
        sa.Column('accepted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('granted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("party_kind IN ('shop')", name='ck_phone_visibility_party_kind'),
        sa.CheckConstraint("state IN ('active', 'withdrawn', 'blocked')", name='ck_phone_visibility_state'),
        sa.CheckConstraint("state <> 'active' OR (subscription_ref IS NOT NULL AND notice_version IS NOT NULL "
                           "AND granted_at IS NOT NULL)", name='ck_phone_visibility_active_complete'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', 'party_kind', 'party_id')
        )
    op.execute("CREATE INDEX IF NOT EXISTS idx_phone_visibility_party "
               "ON phone_visibility_grants (party_kind, party_id, state)")
    if "sf_blocks" in have:
        blocked = bind.exec_driver_sql(BACKFILL_BLOCKS_SQL).rowcount
        log.info("phone visibility: %s standing customer block(s) carried over as 'blocked'", blocked)
    columns = {c["name"] for c in sa.inspect(bind).get_columns("users")}
    if "share_phone_with_shops" in columns:
        cleared = bind.exec_driver_sql(CLEAR_RETIRED_SETTING_SQL).rowcount
        log.info("phone visibility: the retired setting share_phone_with_shops cleared on %s account(s)", cleared)
    # the four database backstops: duplicates first (the oldest row is kept), then the unique index
    for table, index, create_sql, resolve_sql in ONE_ROW_BACKSTOPS:
        if table not in have:
            log.info("backstop %s: table %s is not in this database — skipped", index, table)
            continue
        resolved = bind.exec_driver_sql(resolve_sql).rowcount
        if resolved:
            log.warning("backstop %s: %s duplicate row(s) of %s resolved (the oldest of each kept)", index, resolved,
                        table)
        bind.exec_driver_sql(create_sql)


def downgrade() -> None:
    # 2026-12-23: never destroy data by accident (weespas/migrations/data_guard.py)
    from PE.weespas.migrations.data_guard import refuse_data_loss
    refuse_data_loss('c7d8e9f0a1b2', tables=('phone_visibility_grants',), columns=())
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("DROP TABLE IF EXISTS phone_visibility_grants")
    for _table, index, _create, _resolve in ONE_ROW_BACKSTOPS:
        op.execute(f"DROP INDEX IF EXISTS {index}")
    log.warning("downgrade below c7d8e9f0a1b2: phone_visibility_grants dropped. users.share_phone_with_shops stays "
                "false for every account (its old values are not restored): the previous release then lets no phone "
                "number leave Weespas.")
