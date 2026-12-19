"""shop floor: database authority from the VERIFIED assertion only — sf_member_grants retired (H13-SF)

The defect (M12 / WP-C12, e3f4a5b6c7d8): a shop member's database authority was a row of ``sf_member_grants``, and the
policies on that table let the member's OWN transaction insert, update and delete its own rows. Whoever could run a
statement in a member's transaction — any code path of the API acting for that person — could therefore make any user
a member of any shop, with any right, in the database.

This revision:

  * replaces ``sf_member(shop, right)``: the right is read ONLY from the transaction's verified assertion — the claim
    ``sfa`` {shop id: [right, ...]} that the API writes into the assertion it signs right after Commerce answered
    "allowed" for this person, shop and permission in that request (weespas/shopfloor/authority.py,
    core/db_context.py). PostgreSQL verifies the signature, issuer, audience, purpose and presenting role and binds
    the claims to the one transaction that presented them with a proof over its challenge (ops/db/assertions.py): a
    copy is useless in any other transaction. The claim must be well formed (an object of at most 16 shops, each an
    array of known rights) and the assertion's account epoch (``ae``) must equal the account's current
    ``users.auth_epoch`` — a sign-out-everywhere or a password change ends the access at once;
  * makes ``sf_member_grants`` owner-only (its four policies now admit the table owner alone) and removes its rows (they
    were seconds-long caches of Commerce answers, no record of anything). The role model lists the table
    migration-only and restricted-read (ops/db/privileges.py): `db_migrate` revokes every write of the runtime roles
    and the session authority's read. The table itself stays (account erasure still deletes from it; a later cleanup
    may drop it);
  * makes the identity / ownership columns of the shop-floor rows immutable through a permitted UPDATE: one BEFORE
    UPDATE trigger per table (function ``sf_keep_columns``, invoker rights; the table owner — migrations, the erasure
    trigger — is exempt). A member who may mark a conversation read cannot move it to another customer or shop; a
    call's accepting member can be set once, and only to the verified user of the transaction (AC-13H-5).

The statements are, verbatim, ``VERIFIED_AUTHORITY_SQL`` of weespas/shopfloor/security.py (a migration does not import
application code); tests/postgres/test_shop_floor_row_security.py asserts the equality and that a database upgraded
through this revision equals a fresh install.

Downgrade RETAINS the protection (the pattern of c1d2e3f4a5b6): the previous release would write grant rows nobody may
write any more, so a member of the previous release sees no shop-floor row (fail closed) until this revision is applied
again. Restoring the self-maintained grants would reopen the defect; a DBA does that explicitly if ever intended.

Revision ID: a5b6c7d8e9f0
Revises: f4a5b6c7d8e9
Create Date: 2026-12-19
"""
import logging
from typing import Sequence, Union

from alembic import op


revision: str = 'a5b6c7d8e9f0'
down_revision: Union[str, Sequence[str], None] = 'f4a5b6c7d8e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

VERIFIED_AUTHORITY_SQL = ('\n'
 'CREATE OR REPLACE FUNCTION sf_member(p_shop text, p_right text) RETURNS boolean\n'
 '    LANGUAGE plpgsql STABLE\n'
 '    AS $$\n'
 'DECLARE\n'
 '    u text := weespas_doc_user();\n'
 '    c jsonb;\n'
 '    rights jsonb;\n'
 'BEGIN\n'
 '    IF u IS NULL OR p_shop IS NULL THEN\n'
 '        RETURN false;\n'
 '    END IF;\n'
 "    c := pe_auth.claims('pe-db:weespas');\n"
 "    IF jsonb_typeof(c -> 'sfa') IS DISTINCT FROM 'object'\n"
 "       OR (SELECT count(*) FROM jsonb_object_keys(c -> 'sfa')) > 16 THEN\n"
 '        RETURN false;\n'
 '    END IF;\n'
 "    rights := c -> 'sfa' -> p_shop;\n"
 "    IF jsonb_typeof(rights) IS DISTINCT FROM 'array' OR jsonb_array_length(rights) > 4\n"
 '       OR EXISTS (SELECT 1 FROM jsonb_array_elements(rights) r\n'
 "                   WHERE jsonb_typeof(r) <> 'string' OR (r #>> '{}') NOT IN ('read', 'reply', 'prompt', 'answer')) "
 'THEN\n'
 '        RETURN false;\n'
 '    END IF;\n'
 "    -- the account epoch the request was authenticated at must still be the account's (sign-out-everywhere, "
 'password)\n'
 "    IF coalesce(c ->> 'ae', '') !~ '^[0-9]{1,9}$'\n"
 '       OR NOT EXISTS (SELECT 1 FROM users a\n'
 "                       WHERE a.id = u AND coalesce(a.auth_epoch, 0) = (c ->> 'ae')::integer) THEN\n"
 '        RETURN false;\n'
 '    END IF;\n'
 "    IF p_right = 'any' THEN\n"
 '        RETURN jsonb_array_length(rights) > 0;\n'
 '    END IF;\n'
 '    RETURN rights ? p_right;\n'
 'END;\n'
 '$$;\n',
 'ALTER TABLE sf_member_grants ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_member_grants FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfg_read ON sf_member_grants',
 'CREATE POLICY sfg_read ON sf_member_grants FOR SELECT USING ((SELECT weespas_doc_is_table_owner()))',
 'DROP POLICY IF EXISTS sfg_create ON sf_member_grants',
 'CREATE POLICY sfg_create ON sf_member_grants FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()))',
 'DROP POLICY IF EXISTS sfg_change ON sf_member_grants',
 'CREATE POLICY sfg_change ON sf_member_grants FOR UPDATE USING ((SELECT weespas_doc_is_table_owner())) WITH CHECK '
 '((SELECT weespas_doc_is_table_owner()))',
 'DROP POLICY IF EXISTS sfg_remove ON sf_member_grants',
 'CREATE POLICY sfg_remove ON sf_member_grants FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))',
 'DELETE FROM sf_member_grants',
 '\n'
 'CREATE OR REPLACE FUNCTION sf_keep_columns() RETURNS trigger\n'
 '    LANGUAGE plpgsql\n'
 '    AS $$\n'
 'DECLARE\n'
 '    o jsonb := to_jsonb(OLD);\n'
 '    n jsonb := to_jsonb(NEW);\n'
 '    col text;\n'
 'BEGIN\n'
 '    IF (SELECT weespas_doc_is_table_owner()) THEN\n'
 '        RETURN NEW;\n'
 '    END IF;\n'
 "    FOREACH col IN ARRAY string_to_array(TG_ARGV[0], ',') LOOP\n"
 '        IF (o -> col) IS DISTINCT FROM (n -> col) THEN\n'
 "            RAISE EXCEPTION 'shop floor: %.% cannot be changed', TG_TABLE_NAME, col USING ERRCODE = '42501';\n"
 '        END IF;\n'
 '    END LOOP;\n'
 "    FOREACH col IN ARRAY string_to_array(TG_ARGV[1], ',') LOOP\n"
 '        IF (o -> col) IS DISTINCT FROM (n -> col) AND (o ->> col) IS NOT NULL THEN\n'
 "            RAISE EXCEPTION 'shop floor: %.% is already set', TG_TABLE_NAME, col USING ERRCODE = '42501';\n"
 '        END IF;\n'
 '    END LOOP;\n'
 "    FOREACH col IN ARRAY string_to_array(TG_ARGV[2], ',') LOOP\n"
 '        IF (o -> col) IS DISTINCT FROM (n -> col)\n'
 '           AND ((o ->> col) IS NOT NULL OR (n ->> col) IS DISTINCT FROM weespas_doc_user()) THEN\n'
 "            RAISE EXCEPTION 'shop floor: %.% may be set once, to yourself', TG_TABLE_NAME, col USING ERRCODE = "
 "'42501';\n"
 '        END IF;\n'
 '    END LOOP;\n'
 '    RETURN NEW;\n'
 'END;\n'
 '$$;\n',
 'DROP TRIGGER IF EXISTS trg_sf_conversations_keep_columns ON sf_conversations',
 'CREATE TRIGGER trg_sf_conversations_keep_columns BEFORE UPDATE ON sf_conversations FOR EACH ROW EXECUTE FUNCTION '
 "sf_keep_columns('id,shop_id,customer_user_id,created_at', '', '')",
 'DROP TRIGGER IF EXISTS trg_sf_prompts_keep_columns ON sf_prompts',
 'CREATE TRIGGER trg_sf_prompts_keep_columns BEFORE UPDATE ON sf_prompts FOR EACH ROW EXECUTE FUNCTION '
 "sf_keep_columns('id,shop_id,customer_user_id,sender_user_id,created_at', 'conversation_id', '')",
 'DROP TRIGGER IF EXISTS trg_sf_attachments_keep_columns ON sf_attachments',
 'CREATE TRIGGER trg_sf_attachments_keep_columns BEFORE UPDATE ON sf_attachments FOR EACH ROW EXECUTE FUNCTION '
 "sf_keep_columns('id,conversation_id,shop_id,uploader_user_id,kind,content_type,size_bytes,sha256,created_at', '', "
 "'')",
 'DROP TRIGGER IF EXISTS trg_sf_calls_keep_columns ON sf_calls',
 'CREATE TRIGGER trg_sf_calls_keep_columns BEFORE UPDATE ON sf_calls FOR EACH ROW EXECUTE FUNCTION '
 "sf_keep_columns('id,conversation_id,shop_id,customer_user_id,initiated_by,created_at', '', 'accepted_by_user_id')",
 'DROP TRIGGER IF EXISTS trg_sf_reports_keep_columns ON sf_reports',
 'CREATE TRIGGER trg_sf_reports_keep_columns BEFORE UPDATE ON sf_reports FOR EACH ROW EXECUTE FUNCTION '
 "sf_keep_columns('id,conversation_id,prompt_id,message_id,shop_id,customer_user_id,reporter_user_id,reporter_side,reason,note,created_at', "
 "'', '')",
 'REVOKE ALL ON FUNCTION sf_keep_columns() FROM PUBLIC')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return              # row-level security is PostgreSQL's; SQLite has none to change
    if bind.exec_driver_sql("SELECT to_regclass('sf_member_grants')").scalar() is None:
        raise RuntimeError("shop-floor authority: table sf_member_grants does not exist. This revision changes what "
                           "e3f4a5b6c7d8 created; it does not create it.")
    for stmt in VERIFIED_AUTHORITY_SQL:
        op.execute(stmt)
    log.info("shop-floor authority: sf_member reads the verified assertion only; sf_member_grants is owner-only")


def downgrade() -> None:
    log.warning("downgrade below a5b6c7d8e9f0: the verified shop-floor authority and the owner-only sf_member_grants "
                "are RETAINED (the previous release's self-maintained grants were the defect this revision closes). "
                "A member of the previous release sees no shop-floor row (fail closed) until this revision is applied "
                "again.")
