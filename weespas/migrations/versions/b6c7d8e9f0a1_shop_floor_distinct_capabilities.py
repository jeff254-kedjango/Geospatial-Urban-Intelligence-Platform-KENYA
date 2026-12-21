"""shop floor: the nine capabilities distinct in the database; the attachment scanner is its own principal (M13 / H13-SF)

The defects (gap register docs/insar-city-digital-twin/m13/gap-register.md, SF-4 and SF-5; AC-13H-4, AC-13H-5):

  * SF-4 — read-only authority could write. A member whose verified assertion carried only ``read`` (conversation
    read: it marks messages read) could change a call's state (``sfk_change`` admitted 'read'), write a call's system
    line (``sfm_create`` admitted 'read' for system lines) and end a customer's conversation (``sfc_change`` admitted
    'read' for every column). Attachments and the shop's customer controls (block) rode on ``reply``;
  * SF-5 — the uploader could rewrite its own attachment's scan verdict: ``sfa_change`` admitted
    ``uploader_user_id = weespas_doc_user()`` because the scanner ran with the uploader's authority, and
    ``sfa_create`` accepted any state — an uploader could insert or mark an attachment ``clean`` itself.

This revision:

  * ``sf_member(shop, right)`` accepts seven rights — read, reply, prompt, answer (accept / decline a call), manage
    (the call the member answered: connected, end), attach (send an attachment), control (block a customer, end a
    conversation) — each opened in the verified assertion only after Commerce answered "allowed" for ITS permission
    (customers.conversation.read / .reply, customers.prompt.send, customers.call.answer / .manage,
    customers.attachment.send, customers.control.manage; weespas/shopfloor/authority.py);
  * per-capability policies: a call changes only for its customer, an ``answer`` member, THE accepting member with
    ``manage``, or a ``control`` member; a member's system line needs answer / manage / control; a shop-side block
    needs ``control``; an attachment is created only quarantined and unscanned, by the conversation's customer or an
    ``attach`` member;
  * ``sf_scanner(attachment)`` and the scanner principal: the verdict of a scan is written only under an assertion of
    purpose ``attachment_scan`` naming that one attachment (no subject, presented by the API credential; registered
    with the API key's profile, ops/db/assertions.py), and only from quarantined / scan_failed — never by the
    uploader's principal;
  * ``sf_right_columns`` — a BEFORE UPDATE trigger on sf_conversations (invoker rights; the owner and the
    conversation's own customer exempt): ending / reopening needs ``control``, moving the sequence needs a write right,
    the customer's read markers belong to the customer.

The statements are, verbatim, ``CAPABILITY_RIGHTS_SQL`` of weespas/shopfloor/security.py (a migration does not import
application code); tests/postgres/test_shop_floor_row_security.py asserts the equality and that a database upgraded
through this revision equals a fresh install.

Downgrade RETAINS the protection (the pattern of a5b6c7d8e9f0): the previous release would ask the database for the
four rights only, so a member of the previous release can still read conversations, reply, prompt and answer calls;
what it can no longer do — manage a call after accepting it, block, end a conversation, send an attachment, record a
scan verdict as the uploader — fails closed until this revision is applied again.

Revision ID: b6c7d8e9f0a1
Revises: a5b6c7d8e9f0
Create Date: 2026-12-20
"""
import logging
from typing import Sequence, Union

from alembic import op


revision: str = 'b6c7d8e9f0a1'
down_revision: Union[str, Sequence[str], None] = 'a5b6c7d8e9f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

CAPABILITY_RIGHTS_SQL = ('\n'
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
 "    IF jsonb_typeof(rights) IS DISTINCT FROM 'array' OR jsonb_array_length(rights) > 7\n"
 '       OR (SELECT count(DISTINCT r) FROM jsonb_array_elements(rights) r) <> jsonb_array_length(rights)\n'
 '       OR EXISTS (SELECT 1 FROM jsonb_array_elements(rights) r\n'
 "                   WHERE jsonb_typeof(r) <> 'string' OR (r #>> '{}') NOT IN ('read', 'reply', 'prompt', 'answer', "
 "'manage', 'attach', 'control')) THEN\n"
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
 '\n'
 'CREATE OR REPLACE FUNCTION sf_scanner(p_attachment text) RETURNS boolean\n'
 '    LANGUAGE plpgsql STABLE\n'
 '    AS $$\n'
 'DECLARE\n'
 "    c jsonb := pe_auth.claims('pe-db:weespas');\n"
 'BEGIN\n'
 '    IF c IS NULL OR p_attachment IS NULL THEN\n'
 '        RETURN false;\n'
 '    END IF;\n'
 "    RETURN coalesce(c ->> 'pur', '') = 'attachment_scan' AND NOT c ? 'sub'\n"
 "       AND current_user::text = weespas_doc_runtime_role('app')\n"
 "       AND coalesce(c ->> 'att', '') ~ '^[A-Za-z0-9_-]{1,64}$' AND (c ->> 'att') = p_attachment;\n"
 'END;\n'
 '$$;\n',
 'ALTER TABLE sf_prompts ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_prompts FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfp_read ON sf_prompts',
 'CREATE POLICY sfp_read ON sf_prompts FOR SELECT USING ((SELECT weespas_doc_is_table_owner()) OR customer_user_id = '
 "(SELECT weespas_doc_user()) OR sf_member(shop_id, 'prompt') OR sf_member(shop_id, 'read'))",
 'DROP POLICY IF EXISTS sfp_create ON sf_prompts',
 'CREATE POLICY sfp_create ON sf_prompts FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR '
 "(sender_user_id = (SELECT weespas_doc_user()) AND sf_member(shop_id, 'prompt')))",
 'DROP POLICY IF EXISTS sfp_change ON sf_prompts',
 'CREATE POLICY sfp_change ON sf_prompts FOR UPDATE USING ((SELECT weespas_doc_is_table_owner()) OR customer_user_id '
 "= (SELECT weespas_doc_user()) OR sender_user_id = (SELECT weespas_doc_user()) OR sf_member(shop_id, 'prompt') OR "
 "sf_member(shop_id, 'control')) WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR customer_user_id = (SELECT "
 "weespas_doc_user()) OR sender_user_id = (SELECT weespas_doc_user()) OR sf_member(shop_id, 'prompt') OR "
 "sf_member(shop_id, 'control'))",
 'DROP POLICY IF EXISTS sfp_remove ON sf_prompts',
 'CREATE POLICY sfp_remove ON sf_prompts FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))',
 'ALTER TABLE sf_messages ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_messages FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfm_read ON sf_messages',
 'CREATE POLICY sfm_read ON sf_messages FOR SELECT USING ((SELECT weespas_doc_is_table_owner()) OR EXISTS (SELECT 1 '
 'FROM sf_conversations c WHERE c.id = conversation_id))',
 'DROP POLICY IF EXISTS sfm_create ON sf_messages',
 'CREATE POLICY sfm_create ON sf_messages FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR (\n'
 '        EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.shop_id = '
 'sf_messages.shop_id)\n'
 '        AND (\n'
 "            (sender_kind IN ('customer', 'system') AND sender_user_id = (SELECT weespas_doc_user())\n"
 '             AND EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.customer_user_id = '
 '(SELECT weespas_doc_user())))\n'
 "            OR (sender_kind IN ('shop', 'system') AND sender_user_id = (SELECT weespas_doc_user()) AND "
 "sf_member(shop_id, 'reply'))\n"
 "            OR (sender_kind = 'system' AND sender_user_id = (SELECT weespas_doc_user())\n"
 "                AND (sf_member(shop_id, 'answer') OR sf_member(shop_id, 'manage') OR sf_member(shop_id, "
 "'control')))\n"
 "            OR (sender_kind = 'shop' AND from_prompt_id IS NOT NULL\n"
 '                AND EXISTS (SELECT 1 FROM sf_prompts p WHERE p.id = from_prompt_id AND p.customer_user_id = '
 '(SELECT weespas_doc_user())\n'
 '                               AND p.sender_user_id = sf_messages.sender_user_id\n'
 '                               AND p.shop_id = sf_messages.shop_id))\n'
 '        )))',
 'DROP POLICY IF EXISTS sfm_change ON sf_messages',
 'CREATE POLICY sfm_change ON sf_messages FOR UPDATE USING ((SELECT weespas_doc_is_table_owner())) WITH CHECK '
 '((SELECT weespas_doc_is_table_owner()))',
 'DROP POLICY IF EXISTS sfm_remove ON sf_messages',
 'CREATE POLICY sfm_remove ON sf_messages FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))',
 'ALTER TABLE sf_attachments ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_attachments FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfa_read ON sf_attachments',
 'CREATE POLICY sfa_read ON sf_attachments FOR SELECT USING ((SELECT weespas_doc_is_table_owner()) OR EXISTS (SELECT '
 '1 FROM sf_conversations c WHERE c.id = conversation_id) OR sf_scanner(id))',
 'DROP POLICY IF EXISTS sfa_create ON sf_attachments',
 'CREATE POLICY sfa_create ON sf_attachments FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR '
 "(uploader_user_id = (SELECT weespas_doc_user()) AND state = 'quarantined'\n"
 '            AND scanner IS NULL AND scan_detail IS NULL AND scanned_at IS NULL\n'
 '            AND EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id\n'
 '            AND c.shop_id = sf_attachments.shop_id\n'
 "            AND (c.customer_user_id = (SELECT weespas_doc_user()) OR sf_member(c.shop_id, 'attach')))))",
 'DROP POLICY IF EXISTS sfa_change ON sf_attachments',
 'CREATE POLICY sfa_change ON sf_attachments FOR UPDATE USING ((SELECT weespas_doc_is_table_owner()) OR '
 "(sf_scanner(id) AND state IN ('quarantined', 'scan_failed'))) WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR "
 'sf_scanner(id))',
 'DROP POLICY IF EXISTS sfa_remove ON sf_attachments',
 'CREATE POLICY sfa_remove ON sf_attachments FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))',
 'ALTER TABLE sf_calls ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_calls FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfk_read ON sf_calls',
 'CREATE POLICY sfk_read ON sf_calls FOR SELECT USING ((SELECT weespas_doc_is_table_owner()) OR customer_user_id = '
 "(SELECT weespas_doc_user()) OR sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer') OR sf_member(shop_id, "
 "'manage'))",
 'DROP POLICY IF EXISTS sfk_create ON sf_calls',
 'CREATE POLICY sfk_create ON sf_calls FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR '
 'customer_user_id = (SELECT weespas_doc_user()))',
 'DROP POLICY IF EXISTS sfk_change ON sf_calls',
 'CREATE POLICY sfk_change ON sf_calls FOR UPDATE USING ((SELECT weespas_doc_is_table_owner()) OR customer_user_id = '
 "(SELECT weespas_doc_user()) OR sf_member(shop_id, 'answer') OR (sf_member(shop_id, 'manage') AND "
 "accepted_by_user_id = (SELECT weespas_doc_user())) OR sf_member(shop_id, 'control')) WITH CHECK ((SELECT "
 "weespas_doc_is_table_owner()) OR customer_user_id = (SELECT weespas_doc_user()) OR sf_member(shop_id, 'answer') OR "
 "(sf_member(shop_id, 'manage') AND accepted_by_user_id = (SELECT weespas_doc_user())) OR sf_member(shop_id, "
 "'control'))",
 'DROP POLICY IF EXISTS sfk_remove ON sf_calls',
 'CREATE POLICY sfk_remove ON sf_calls FOR DELETE USING ((SELECT weespas_doc_is_table_owner()))',
 'ALTER TABLE sf_blocks ENABLE ROW LEVEL SECURITY',
 'ALTER TABLE sf_blocks FORCE ROW LEVEL SECURITY',
 'DROP POLICY IF EXISTS sfb_read ON sf_blocks',
 'CREATE POLICY sfb_read ON sf_blocks FOR SELECT USING ((SELECT weespas_doc_is_table_owner()) OR customer_user_id = '
 "(SELECT weespas_doc_user()) OR sf_member(shop_id, 'any'))",
 'DROP POLICY IF EXISTS sfb_create ON sf_blocks',
 'CREATE POLICY sfb_create ON sf_blocks FOR INSERT WITH CHECK ((SELECT weespas_doc_is_table_owner()) OR '
 '(actor_user_id = (SELECT weespas_doc_user()) AND (\n'
 "        (blocked_by = 'customer' AND customer_user_id = (SELECT weespas_doc_user())) OR (blocked_by = 'shop' AND "
 "sf_member(shop_id, 'control')))))",
 'DROP POLICY IF EXISTS sfb_change ON sf_blocks',
 'CREATE POLICY sfb_change ON sf_blocks FOR UPDATE USING ((SELECT weespas_doc_is_table_owner())) WITH CHECK ((SELECT '
 'weespas_doc_is_table_owner()))',
 'DROP POLICY IF EXISTS sfb_remove ON sf_blocks',
 'CREATE POLICY sfb_remove ON sf_blocks FOR DELETE USING ((SELECT weespas_doc_is_table_owner()) OR (blocked_by = '
 "'customer' AND customer_user_id = (SELECT weespas_doc_user()))\n"
 "        OR (blocked_by = 'shop' AND sf_member(shop_id, 'control')))",
 '\n'
 'CREATE OR REPLACE FUNCTION sf_right_columns() RETURNS trigger\n'
 '    LANGUAGE plpgsql\n'
 '    AS $$\n'
 'DECLARE\n'
 '    o jsonb := to_jsonb(OLD);\n'
 '    n jsonb := to_jsonb(NEW);\n'
 '    grp text;\n'
 '    col text;\n'
 '    r text;\n'
 '    ok boolean;\n'
 'BEGIN\n'
 '    IF (SELECT weespas_doc_is_table_owner()) THEN\n'
 '        RETURN NEW;\n'
 '    END IF;\n'
 "    IF (o ->> 'customer_user_id') IS NOT DISTINCT FROM weespas_doc_user() THEN\n"
 '        RETURN NEW;\n'
 '    END IF;\n'
 "    FOREACH grp IN ARRAY string_to_array(TG_ARGV[0], ';') LOOP\n"
 "        FOREACH col IN ARRAY string_to_array(split_part(grp, ':', 1), ',') LOOP\n"
 '            IF (o -> col) IS DISTINCT FROM (n -> col) THEN\n'
 '                ok := false;\n'
 "                FOREACH r IN ARRAY string_to_array(split_part(grp, ':', 2), ',') LOOP\n"
 "                    IF sf_member(o ->> 'shop_id', r) THEN\n"
 '                        ok := true;\n'
 '                        EXIT;\n'
 '                    END IF;\n'
 '                END LOOP;\n'
 '                IF NOT ok THEN\n'
 "                    RAISE EXCEPTION 'shop floor: changing %.% needs a shop-floor right this transaction does not "
 "hold',\n"
 "                        TG_TABLE_NAME, col USING ERRCODE = '42501';\n"
 '                END IF;\n'
 '            END IF;\n'
 '        END LOOP;\n'
 '    END LOOP;\n'
 '    RETURN NEW;\n'
 'END;\n'
 '$$;\n',
 'DROP TRIGGER IF EXISTS trg_sf_conversations_right_columns ON sf_conversations',
 'CREATE TRIGGER trg_sf_conversations_right_columns BEFORE UPDATE ON sf_conversations FOR EACH ROW EXECUTE FUNCTION '
 "sf_right_columns('state,ended_by,ended_at:control;last_seq,last_message_at:reply,answer,manage,control;customer_read_seq,customer_delivered_seq:')",
 'REVOKE ALL ON FUNCTION sf_right_columns() FROM PUBLIC')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return              # row-level security is PostgreSQL's; SQLite has none to change
    for table in ("sf_conversations", "sf_attachments", "sf_calls", "sf_messages", "sf_blocks", "sf_prompts"):
        if bind.exec_driver_sql(f"SELECT to_regclass('{table}')").scalar() is None:
            raise RuntimeError(f"shop-floor capabilities: table {table} does not exist. This revision changes what "
                               "e3f4a5b6c7d8 created; it does not create it.")
    for stmt in CAPABILITY_RIGHTS_SQL:
        op.execute(stmt)
    log.info("shop-floor capabilities: seven distinct rights, the scanner principal, the column-right trigger")


def downgrade() -> None:
    log.warning("downgrade below b6c7d8e9f0a1: the distinct shop-floor rights, the scanner principal and the column-right "
                "trigger are RETAINED (removing them would let read-only authority write again and the uploader record "
                "its own scan verdict). A member of the previous release fails closed on call management, blocks, "
                "conversation ends and attachments until this revision is applied again.")
