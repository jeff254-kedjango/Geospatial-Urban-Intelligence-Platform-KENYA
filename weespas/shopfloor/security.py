"""The DATABASE boundary of the shop floor: row-level security on every ``sf_*`` table (AC-C12-2 "at database level").

WHO IS ASKING is the database-verified principal of the property documents (models/property_document_security.py,
ops/db/assertions.py): an RS256 assertion the API signs for the signed-in user, which PostgreSQL verifies and binds to
one transaction. ``weespas_doc_user()`` is that user — never a setting a credential holder could type. A transaction
without one (no assertion key, a bare ``psql`` with the runtime credential, the read-only authority role) sees NO
shop-floor row and can write none.

WHAT A PERSON MAY TOUCH:

  * a CUSTOMER: their own conversations, messages, attachments, calls, prompts addressed to them, their blocks, their
    reports. Only a customer creates a conversation (by writing first, or by opening a prompt) and only a customer
    creates a call (OD-37 interim; also a CHECK constraint);
  * a SHOP MEMBER: the rows of the shop(s) whose rights the transaction's VERIFIED assertion carries (``sfa``:
    {shop id: [right, …]}, core/db_context.py) for the right the operation needs (read conversations / reply / prompt /
    answer calls). The API writes a right into the assertion it signs ONLY right after Commerce answered "allowed" for
    this person, this shop and this permission in THIS request (authority.py); PostgreSQL verifies the signature, the
    issuer, audience, purpose and presenting role, binds the claims to the one transaction that presented them (a copy is
    useless in any other transaction), and ``sf_member`` additionally requires the assertion's account epoch (``ae``) to
    be the account's current one — "sign out everywhere" / a password change ends the access at once. Shop A's member
    holds no right for shop B, so shop B's rows do not exist for them. H13-SF, 2026-12-19: until then the authority was
    a row of ``sf_member_grants`` that the member's OWN transaction could insert, change and delete — no runtime
    credential can write that table any more (owner-only policies, migration-only in the role model), and nothing
    reads it as authority;
  * a platform MODERATOR (Weespas staff / admin): the reports — and nothing else here;
  * ACCOUNT ERASURE: the deletion of a ``users`` row removes / anonymises that person's shop-floor rows through a
    trigger that runs as the owner (erasure.py) — the one SECURITY DEFINER function here, with no EXECUTE for anyone.

What this does NOT defend against, stated plainly: a process that holds the API's assertion signing key can assert any
user AND any shop right (the limit of the whole mechanism, 18-m7-security-hardening) — Commerce's decision is enforced
by that process, not re-verified by the database; a compromised credential WITHOUT the key gains nothing, and neither
does code running in a member's transaction (it can no longer write authority for itself).

A development database with one role (the tables' owner is the connecting role) is open to that owner, exactly as
the property documents are: the policies carry ``weespas_doc_is_table_owner()``. A provisioned role model
(<prefix>weespas_owner / weespas_app) — every disposable test stack and production — is enforced.

The SQL below is THE definition: a fresh install runs ``ROW_SECURITY_SQL`` after create_all. A migrated database gets
the released revision e3f4a5b6c7d8 (its statements are frozen here as ``ROW_SECURITY_SQL_E3F4A5B6C7D8``, generated into
that file by dev/scripts/sync_weespas_shop_floor_migration.py) and then revision a5b6c7d8e9f0
(``VERIFIED_AUTHORITY_SQL``); tests/postgres/test_shop_floor_row_security.py asserts both files equal these tuples and
that an upgraded database equals a fresh one.
"""
from __future__ import annotations

from sqlalchemy import event, text

from PE.weespas.core.database import Base
from PE.weespas.shopfloor import models as m

O = "(SELECT weespas_doc_is_table_owner())"
U = "(SELECT weespas_doc_user())"

FUNCTIONS = ("sf_member", "sf_moderator", "sf_keep_columns", "sf_scanner", "sf_right_columns")

# table → ((policy, command letter of pg_policy.polcmd, SQL command, USING, WITH CHECK) …)
_SEES_CONVERSATION = "EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id)"
# sf_member_grants as released in e3f4a5b6c7d8: a member's own transaction could write its own authority (the defect).
_SFG_E3F4A5B6C7D8 = (
    ("sfg_read", "r", "SELECT", f"{O} OR user_id = {U}", ""),
    ("sfg_create", "a", "INSERT", "", f"{O} OR user_id = {U}"),
    ("sfg_change", "w", "UPDATE", f"{O} OR user_id = {U}", f"{O} OR user_id = {U}"),
    ("sfg_remove", "d", "DELETE", f"{O} OR user_id = {U}", ""),
)
# a5b6c7d8e9f0 (H13-SF): retired as a source of authority — the owner only (migrations, account erasure); no runtime
# credential reads or writes a row of it (the role model also lists it migration-only).
_SFG = (
    ("sfg_read", "r", "SELECT", O, ""),
    ("sfg_create", "a", "INSERT", "", O),
    ("sfg_change", "w", "UPDATE", O, O),
    ("sfg_remove", "d", "DELETE", O, ""),
)
# The policies as revisions e3f4a5b6c7d8 + a5b6c7d8e9f0 left them (frozen: both revisions are released; the generator
# renders e3f4a5b6c7d8 from them). The CURRENT policies (``_POLICIES``, below) are these with revision b6c7d8e9f0a1's
# changes applied over them.
_POLICIES_A5B6C7D8E9F0: dict[str, tuple[tuple[str, str, str, str, str], ...]] = {
    "sf_member_grants": _SFG,
    "sf_conversations": (
        ("sfc_read", "r", "SELECT", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')", ""),
        ("sfc_create", "a", "INSERT", "", f"{O} OR customer_user_id = {U}"),
        ("sfc_change", "w", "UPDATE", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read')"),
        ("sfc_remove", "d", "DELETE", O, ""),
    ),
    "sf_prompts": (
        ("sfp_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'prompt') OR sf_member(shop_id, 'read')", ""),
        ("sfp_create", "a", "INSERT", "", f"{O} OR (sender_user_id = {U} AND sf_member(shop_id, 'prompt'))"),
        ("sfp_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt')",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt')"),
        ("sfp_remove", "d", "DELETE", O, ""),
    ),
    "sf_messages": (
        ("sfm_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION}", ""),
        ("sfm_create", "a", "INSERT", "", f"""{O} OR (
        EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.shop_id = sf_messages.shop_id)
        AND (
            (sender_kind IN ('customer', 'system') AND sender_user_id = {U}
             AND EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.customer_user_id = {U}))
            OR (sender_kind IN ('shop', 'system') AND sender_user_id = {U} AND sf_member(shop_id, 'reply'))
            OR (sender_kind = 'system' AND sender_user_id = {U}
                AND (sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer')))
            OR (sender_kind = 'shop' AND from_prompt_id IS NOT NULL
                AND EXISTS (SELECT 1 FROM sf_prompts p WHERE p.id = from_prompt_id AND p.customer_user_id = {U}
                               AND p.sender_user_id = sf_messages.sender_user_id
                               AND p.shop_id = sf_messages.shop_id))
        ))"""),
        ("sfm_change", "w", "UPDATE", O, O),
        ("sfm_remove", "d", "DELETE", O, ""),
    ),
    "sf_attachments": (
        ("sfa_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION}", ""),
        ("sfa_create", "a", "INSERT", "", f"{O} OR (uploader_user_id = {U} AND {_SEES_CONVERSATION})"),
        ("sfa_change", "w", "UPDATE", f"{O} OR uploader_user_id = {U}", f"{O} OR uploader_user_id = {U}"),
        ("sfa_remove", "d", "DELETE", O, ""),
    ),
    "sf_calls": (
        ("sfk_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer')", ""),
        ("sfk_create", "a", "INSERT", "", f"{O} OR customer_user_id = {U}"),
        ("sfk_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') OR sf_member(shop_id, 'read')",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') OR sf_member(shop_id, 'read')"),
        ("sfk_remove", "d", "DELETE", O, ""),
    ),
    "sf_blocks": (
        ("sfb_read", "r", "SELECT", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'any')", ""),
        ("sfb_create", "a", "INSERT", "", f"""{O} OR (actor_user_id = {U} AND (
        (blocked_by = 'customer' AND customer_user_id = {U}) OR (blocked_by = 'shop' AND sf_member(shop_id, 'reply'))))"""),
        ("sfb_change", "w", "UPDATE", O, O),
        ("sfb_remove", "d", "DELETE", f"""{O} OR (blocked_by = 'customer' AND customer_user_id = {U})
        OR (blocked_by = 'shop' AND sf_member(shop_id, 'reply'))""", ""),
    ),
    "sf_reports": (
        ("sfr_read", "r", "SELECT", f"{O} OR reporter_user_id = {U} OR sf_moderator()", ""),
        ("sfr_create", "a", "INSERT", "", f"{O} OR reporter_user_id = {U}"),
        ("sfr_change", "w", "UPDATE", f"{O} OR sf_moderator()", f"{O} OR sf_moderator()"),
        ("sfr_remove", "d", "DELETE", O, ""),
    ),
    # The erasure to-do list (erasure.py): attachment ids whose files are still to be deleted. No personal data, so
    # it is readable and its rows removable by the API (which deletes the files) — but ONLY the erasure trigger
    # (running as the owner) can put an id there: a credential holder cannot make the API delete a live file.
    "sf_erased_files": (
        ("sfe_read", "r", "SELECT", "true", ""),
        ("sfe_create", "a", "INSERT", "", O),
        ("sfe_change", "w", "UPDATE", O, O),
        ("sfe_remove", "d", "DELETE", "true", ""),
    ),
}

_POLICIES_E3F4A5B6C7D8 = {**_POLICIES_A5B6C7D8E9F0, "sf_member_grants": _SFG_E3F4A5B6C7D8}

# Revision b6c7d8e9f0a1 (M13 / H13-SF, AC-13H-4 and gap register SF-4 / SF-5): the nine capabilities are distinct in
# the database too — read-only authority performs no write. Until then a member holding only ``read`` could change a
# call's state (sfk_change admitted 'read'), write call system lines (sfm_create), and end a conversation; replying
# opened attachments and blocking; and an UPLOADER could rewrite its own attachment's scan verdict (sfa_change admitted
# uploader_user_id = U — the scanner ran with the uploader's authority, SF-5). Now:
#   * a call changes only for its customer, a member holding ``answer`` (accept / decline), THE member who accepted it
#     holding ``manage`` (connected, end), or a member holding ``control`` (a block / an end closes the live call);
#   * a member's call / control system line needs ``answer``, ``manage`` or ``control`` — never ``read``;
#   * an attachment is created only QUARANTINED and unscanned, by the conversation's customer or a member holding
#     ``attach``; its scan verdict is written only under the SCANNER principal (purpose ``attachment_scan``, bound to
#     that one attachment id — ``sf_scanner``), never by the uploader, and only from quarantined / scan_failed;
#   * a shop-side block is created / removed only with ``control`` (it was ``reply``); ``control`` may also close the
#     shop's pending prompts of the customer it blocks;
#   * on sf_conversations the trigger ``sf_right_columns`` (below) requires ``control`` to end / reopen a conversation
#     and a write right to move its sequence, for everyone but the table owner and the conversation's own customer.
_SEES_CONVERSATION_TO_UPLOAD = f"""EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id
            AND c.shop_id = sf_attachments.shop_id
            AND (c.customer_user_id = {U} OR sf_member(c.shop_id, 'attach')))"""
_CAPABILITY_POLICIES: dict[str, tuple[tuple[str, str, str, str, str], ...]] = {
    "sf_prompts": (
        ("sfp_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'prompt') OR sf_member(shop_id, 'read')", ""),
        ("sfp_create", "a", "INSERT", "", f"{O} OR (sender_user_id = {U} AND sf_member(shop_id, 'prompt'))"),
        ("sfp_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt') "
         f"OR sf_member(shop_id, 'control')",
         f"{O} OR customer_user_id = {U} OR sender_user_id = {U} OR sf_member(shop_id, 'prompt') "
         f"OR sf_member(shop_id, 'control')"),
        ("sfp_remove", "d", "DELETE", O, ""),
    ),
    "sf_messages": (
        ("sfm_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION}", ""),
        ("sfm_create", "a", "INSERT", "", f"""{O} OR (
        EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.shop_id = sf_messages.shop_id)
        AND (
            (sender_kind IN ('customer', 'system') AND sender_user_id = {U}
             AND EXISTS (SELECT 1 FROM sf_conversations c WHERE c.id = conversation_id AND c.customer_user_id = {U}))
            OR (sender_kind IN ('shop', 'system') AND sender_user_id = {U} AND sf_member(shop_id, 'reply'))
            OR (sender_kind = 'system' AND sender_user_id = {U}
                AND (sf_member(shop_id, 'answer') OR sf_member(shop_id, 'manage') OR sf_member(shop_id, 'control')))
            OR (sender_kind = 'shop' AND from_prompt_id IS NOT NULL
                AND EXISTS (SELECT 1 FROM sf_prompts p WHERE p.id = from_prompt_id AND p.customer_user_id = {U}
                               AND p.sender_user_id = sf_messages.sender_user_id
                               AND p.shop_id = sf_messages.shop_id))
        ))"""),
        ("sfm_change", "w", "UPDATE", O, O),
        ("sfm_remove", "d", "DELETE", O, ""),
    ),
    "sf_attachments": (
        ("sfa_read", "r", "SELECT", f"{O} OR {_SEES_CONVERSATION} OR sf_scanner(id)", ""),
        ("sfa_create", "a", "INSERT", "", f"""{O} OR (uploader_user_id = {U} AND state = 'quarantined'
            AND scanner IS NULL AND scan_detail IS NULL AND scanned_at IS NULL
            AND {_SEES_CONVERSATION_TO_UPLOAD})"""),
        ("sfa_change", "w", "UPDATE", f"{O} OR (sf_scanner(id) AND state IN ('quarantined', 'scan_failed'))",
         f"{O} OR sf_scanner(id)"),
        ("sfa_remove", "d", "DELETE", O, ""),
    ),
    "sf_calls": (
        ("sfk_read", "r", "SELECT",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'read') OR sf_member(shop_id, 'answer') "
         f"OR sf_member(shop_id, 'manage')", ""),
        ("sfk_create", "a", "INSERT", "", f"{O} OR customer_user_id = {U}"),
        ("sfk_change", "w", "UPDATE",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') "
         f"OR (sf_member(shop_id, 'manage') AND accepted_by_user_id = {U}) OR sf_member(shop_id, 'control')",
         f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'answer') "
         f"OR (sf_member(shop_id, 'manage') AND accepted_by_user_id = {U}) OR sf_member(shop_id, 'control')"),
        ("sfk_remove", "d", "DELETE", O, ""),
    ),
    "sf_blocks": (
        ("sfb_read", "r", "SELECT", f"{O} OR customer_user_id = {U} OR sf_member(shop_id, 'any')", ""),
        ("sfb_create", "a", "INSERT", "", f"""{O} OR (actor_user_id = {U} AND (
        (blocked_by = 'customer' AND customer_user_id = {U}) OR (blocked_by = 'shop' AND sf_member(shop_id, 'control'))))"""),
        ("sfb_change", "w", "UPDATE", O, O),
        ("sfb_remove", "d", "DELETE", f"""{O} OR (blocked_by = 'customer' AND customer_user_id = {U})
        OR (blocked_by = 'shop' AND sf_member(shop_id, 'control'))""", ""),
    ),
}
_POLICIES: dict[str, tuple[tuple[str, str, str, str, str], ...]] = {**_POLICIES_A5B6C7D8E9F0, **_CAPABILITY_POLICIES}

ROW_SECURITY_TABLES = tuple(_POLICIES)
POLICY_SPEC = {table: tuple((name, letter) for name, letter, *_ in rows) for table, rows in _POLICIES.items()}


def _policy_sql(policies=None) -> tuple[str, ...]:
    out: list[str] = []
    for table, rows in (_POLICIES if policies is None else policies).items():
        out.append(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        out.append(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        for name, _letter, command, using, check in rows:
            out.append(f"DROP POLICY IF EXISTS {name} ON {table}")
            clause = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
            out.append(f"CREATE POLICY {name} ON {table} FOR {command}{clause}")
    return tuple(out)


def _erasure_sql() -> tuple[str, ...]:
    from PE.weespas.shopfloor import erasure
    return erasure.TRIGGER_SQL


# released in e3f4a5b6c7d8 — authority read from sf_member_grants (kept verbatim: that revision is frozen)
_SF_MEMBER_E3F4A5B6C7D8 = (
    r"""
CREATE OR REPLACE FUNCTION sf_member(p_shop text, p_right text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    u text := weespas_doc_user();
BEGIN
    IF u IS NULL OR p_shop IS NULL THEN
        RETURN false;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM sf_member_grants g
         WHERE g.shop_id = p_shop AND g.user_id = u AND g.expires_at > now()
           AND (p_right = 'any' OR g.right_name = p_right));
END;
$$;
"""
)
# a5b6c7d8e9f0 (H13-SF) — authority read ONLY from the transaction's verified assertion: ``sfa`` {shop: [right, …]},
# well formed, at most 16 shops, known rights only, AND the assertion's account epoch still the account's. A plain
# plpgsql function with the caller's rights (not SECURITY DEFINER): it reads pe_auth.claims (the caller's own verified
# claims, nothing else) and the caller's own users row.
_SF_MEMBER_A5B6C7D8E9F0 = r"""
CREATE OR REPLACE FUNCTION sf_member(p_shop text, p_right text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    u text := weespas_doc_user();
    c jsonb;
    rights jsonb;
BEGIN
    IF u IS NULL OR p_shop IS NULL THEN
        RETURN false;
    END IF;
    c := pe_auth.claims('pe-db:weespas');
    IF jsonb_typeof(c -> 'sfa') IS DISTINCT FROM 'object'
       OR (SELECT count(*) FROM jsonb_object_keys(c -> 'sfa')) > 16 THEN
        RETURN false;
    END IF;
    rights := c -> 'sfa' -> p_shop;
    IF jsonb_typeof(rights) IS DISTINCT FROM 'array' OR jsonb_array_length(rights) > 4
       OR EXISTS (SELECT 1 FROM jsonb_array_elements(rights) r
                   WHERE jsonb_typeof(r) <> 'string' OR (r #>> '{}') NOT IN ('read', 'reply', 'prompt', 'answer')) THEN
        RETURN false;
    END IF;
    -- the account epoch the request was authenticated at must still be the account's (sign-out-everywhere, password)
    IF coalesce(c ->> 'ae', '') !~ '^[0-9]{1,9}$'
       OR NOT EXISTS (SELECT 1 FROM users a
                       WHERE a.id = u AND coalesce(a.auth_epoch, 0) = (c ->> 'ae')::integer) THEN
        RETURN false;
    END IF;
    IF p_right = 'any' THEN
        RETURN jsonb_array_length(rights) > 0;
    END IF;
    RETURN rights ? p_right;
END;
$$;
"""
# b6c7d8e9f0a1 (M13 / H13-SF, AC-13H-4): the same function with the seven rights of the nine distinct capabilities —
# read, reply, prompt, answer (accept / decline a call), manage (the call the member answered), attach (send an
# attachment), control (block, end a conversation) — at most once each (a repeated right refuses the whole claim).
# Everything else is unchanged.
_SF_MEMBER = (_SF_MEMBER_A5B6C7D8E9F0
              .replace("jsonb_array_length(rights) > 4",
                       "jsonb_array_length(rights) > 7\n"
                       "       OR (SELECT count(DISTINCT r) FROM jsonb_array_elements(rights) r) <> jsonb_array_length(rights)")
              .replace("NOT IN ('read', 'reply', 'prompt', 'answer')",
                       "NOT IN ('read', 'reply', 'prompt', 'answer', 'manage', 'attach', 'control')"))
assert _SF_MEMBER != _SF_MEMBER_A5B6C7D8E9F0
# b6c7d8e9f0a1 (SF-5): the SCANNER principal — an assertion of purpose ``attachment_scan`` signed by the API for ONE
# attachment (claim ``att``), presented by the API credential, with no subject: no user, no shop right. The
# attachment pipeline binds it only for the statement that records the verdict (shopfloor/attachments.py); the
# uploader's own transaction can no longer write a verdict. Plain invoker plpgsql (it reads the caller's own verified
# claims only); not SECURITY DEFINER.
_SF_SCANNER = r"""
CREATE OR REPLACE FUNCTION sf_scanner(p_attachment text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    c jsonb := pe_auth.claims('pe-db:weespas');
BEGIN
    IF c IS NULL OR p_attachment IS NULL THEN
        RETURN false;
    END IF;
    RETURN coalesce(c ->> 'pur', '') = 'attachment_scan' AND NOT c ? 'sub'
       AND current_user::text = weespas_doc_runtime_role('app')
       AND coalesce(c ->> 'att', '') ~ '^[A-Za-z0-9_-]{1,64}$' AND (c ->> 'att') = p_attachment;
END;
$$;
"""
_SF_MODERATOR = (
    r"""
CREATE OR REPLACE FUNCTION sf_moderator() RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    u text := weespas_doc_user();
BEGIN
    IF u IS NULL THEN
        RETURN false;
    END IF;
    RETURN EXISTS (SELECT 1 FROM users x
                    WHERE x.id = u AND x.is_active AND lower(x.role::text) IN ('staff', 'admin'));
END;
$$;
"""
)

# The statements of the released revision e3f4a5b6c7d8, verbatim (the generator renders that file from this).
ROW_SECURITY_SQL_E3F4A5B6C7D8: tuple[str, ...] = (
    _SF_MEMBER_E3F4A5B6C7D8,
    _SF_MODERATOR,
    *_policy_sql(_POLICIES_E3F4A5B6C7D8),
    # account erasure reaches the shop floor through the existing path — the deletion of the users row (erasure.py)
    *_erasure_sql(),
)

# H13-SF (AC-13H-5): a permitted UPDATE changes state, never WHO or WHERE. Row security decides which rows a
# transaction may update; it cannot say which COLUMNS — a member allowed to mark a conversation read could otherwise
# move it to another customer or shop. One BEFORE UPDATE trigger per table refuses, for everyone but the table owner
# (migrations, the account-erasure trigger), any change of the identity / ownership / authorship columns; "set once"
# columns may go from empty to a value once (a prompt's conversation when opened); "set once, by yourself" columns
# only to the verified user of the transaction (the member who accepts a call). A plain invoker function, no
# SECURITY DEFINER. sf_messages and sf_blocks are not listed: their UPDATE policies admit the owner only.
KEEP_COLUMNS: dict[str, tuple[str, str, str]] = {
    # table: (immutable, set once, set once by the verified user)
    "sf_conversations": ("id,shop_id,customer_user_id,created_at", "", ""),
    "sf_prompts": ("id,shop_id,customer_user_id,sender_user_id,created_at", "conversation_id", ""),
    "sf_attachments": ("id,conversation_id,shop_id,uploader_user_id,kind,content_type,size_bytes,sha256,created_at",
                       "", ""),
    "sf_calls": ("id,conversation_id,shop_id,customer_user_id,initiated_by,created_at", "", "accepted_by_user_id"),
    "sf_reports": ("id,conversation_id,prompt_id,message_id,shop_id,customer_user_id,reporter_user_id,reporter_side,"
                   "reason,note,created_at", "", ""),
}
KEEP_FUNCTION = "sf_keep_columns"
KEEP_TRIGGERS = {table: f"trg_{table}_keep_columns" for table in KEEP_COLUMNS}
KEEP_TGTYPE = 1 | 2 | 16                    # ROW, BEFORE, UPDATE (pg_trigger.tgtype)
_SF_KEEP_COLUMNS = r"""
CREATE OR REPLACE FUNCTION sf_keep_columns() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    o jsonb := to_jsonb(OLD);
    n jsonb := to_jsonb(NEW);
    col text;
BEGIN
    IF (SELECT weespas_doc_is_table_owner()) THEN
        RETURN NEW;
    END IF;
    FOREACH col IN ARRAY string_to_array(TG_ARGV[0], ',') LOOP
        IF (o -> col) IS DISTINCT FROM (n -> col) THEN
            RAISE EXCEPTION 'shop floor: %.% cannot be changed', TG_TABLE_NAME, col USING ERRCODE = '42501';
        END IF;
    END LOOP;
    FOREACH col IN ARRAY string_to_array(TG_ARGV[1], ',') LOOP
        IF (o -> col) IS DISTINCT FROM (n -> col) AND (o ->> col) IS NOT NULL THEN
            RAISE EXCEPTION 'shop floor: %.% is already set', TG_TABLE_NAME, col USING ERRCODE = '42501';
        END IF;
    END LOOP;
    FOREACH col IN ARRAY string_to_array(TG_ARGV[2], ',') LOOP
        IF (o -> col) IS DISTINCT FROM (n -> col)
           AND ((o ->> col) IS NOT NULL OR (n ->> col) IS DISTINCT FROM weespas_doc_user()) THEN
            RAISE EXCEPTION 'shop floor: %.% may be set once, to yourself', TG_TABLE_NAME, col USING ERRCODE = '42501';
        END IF;
    END LOOP;
    RETURN NEW;
END;
$$;
"""


def _keep_sql() -> tuple[str, ...]:
    out = [_SF_KEEP_COLUMNS]
    for table, (fixed, once, own) in KEEP_COLUMNS.items():
        trigger = KEEP_TRIGGERS[table]
        out.append(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
        out.append(f"CREATE TRIGGER {trigger} BEFORE UPDATE ON {table} FOR EACH ROW "
                   f"EXECUTE FUNCTION sf_keep_columns('{fixed}', '{once}', '{own}')")
    out.append("REVOKE ALL ON FUNCTION sf_keep_columns() FROM PUBLIC")
    return tuple(out)


# Revision a5b6c7d8e9f0 (H13-SF): the verified authority, sf_member_grants owner-only, its stale rows gone, and the
# identity / ownership columns of the shop-floor rows immutable through a permitted UPDATE. (Frozen: released.)
VERIFIED_AUTHORITY_SQL: tuple[str, ...] = (
    _SF_MEMBER_A5B6C7D8E9F0,
    *_policy_sql({"sf_member_grants": _SFG}),
    "DELETE FROM sf_member_grants",
    *_keep_sql(),
)

# b6c7d8e9f0a1 (AC-13H-4): row security says which ROWS a member may update, not which COLUMNS — a member holding only
# ``read`` (it marks messages read) could otherwise end the conversation. ``sf_right_columns`` (BEFORE UPDATE, invoker
# rights, owner exempt, the conversation's own customer exempt) takes groups "col,col:right,right;…": a change of a
# group's columns needs one of its rights in the row's shop (an empty right list: nobody but the owner / the customer).
RIGHT_COLUMNS: dict[str, str] = {
    "sf_conversations": ("state,ended_by,ended_at:control;"
                         "last_seq,last_message_at:reply,answer,manage,control;"
                         "customer_read_seq,customer_delivered_seq:"),
}
RIGHT_FUNCTION = "sf_right_columns"
RIGHT_TRIGGERS = {table: f"trg_{table}_right_columns" for table in RIGHT_COLUMNS}
RIGHT_TGTYPE = 1 | 2 | 16                   # ROW, BEFORE, UPDATE
_SF_RIGHT_COLUMNS = r"""
CREATE OR REPLACE FUNCTION sf_right_columns() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    o jsonb := to_jsonb(OLD);
    n jsonb := to_jsonb(NEW);
    grp text;
    col text;
    r text;
    ok boolean;
BEGIN
    IF (SELECT weespas_doc_is_table_owner()) THEN
        RETURN NEW;
    END IF;
    IF (o ->> 'customer_user_id') IS NOT DISTINCT FROM weespas_doc_user() THEN
        RETURN NEW;
    END IF;
    FOREACH grp IN ARRAY string_to_array(TG_ARGV[0], ';') LOOP
        FOREACH col IN ARRAY string_to_array(split_part(grp, ':', 1), ',') LOOP
            IF (o -> col) IS DISTINCT FROM (n -> col) THEN
                ok := false;
                FOREACH r IN ARRAY string_to_array(split_part(grp, ':', 2), ',') LOOP
                    IF sf_member(o ->> 'shop_id', r) THEN
                        ok := true;
                        EXIT;
                    END IF;
                END LOOP;
                IF NOT ok THEN
                    RAISE EXCEPTION 'shop floor: changing %.% needs a shop-floor right this transaction does not hold',
                        TG_TABLE_NAME, col USING ERRCODE = '42501';
                END IF;
            END IF;
        END LOOP;
    END LOOP;
    RETURN NEW;
END;
$$;
"""


def _right_sql() -> tuple[str, ...]:
    out = [_SF_RIGHT_COLUMNS]
    for table, groups in RIGHT_COLUMNS.items():
        trigger = RIGHT_TRIGGERS[table]
        out.append(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
        out.append(f"CREATE TRIGGER {trigger} BEFORE UPDATE ON {table} FOR EACH ROW "
                   f"EXECUTE FUNCTION sf_right_columns('{groups}')")
    out.append("REVOKE ALL ON FUNCTION sf_right_columns() FROM PUBLIC")
    return tuple(out)


# Revision b6c7d8e9f0a1 (M13 / H13-SF, AC-13H-4, SF-4, SF-5): seven rights, the scanner principal, the per-capability
# policies and the column-right trigger. The migration carries these statements verbatim.
CAPABILITY_RIGHTS_SQL: tuple[str, ...] = (
    _SF_MEMBER,
    _SF_SCANNER,
    *_policy_sql(_CAPABILITY_POLICIES),
    *_right_sql(),
)

# THE current definition (a fresh install): what e3f4a5b6c7d8 + a5b6c7d8e9f0 + b6c7d8e9f0a1 leave a migrated database
# with.
ROW_SECURITY_SQL: tuple[str, ...] = (
    _SF_MEMBER,
    _SF_MODERATOR,
    _SF_SCANNER,
    *_policy_sql(),
    *_erasure_sql(),
    *_keep_sql(),
    *_right_sql(),
)

_PENDING = "pe_shop_floor_row_security_pending"


def _mark_pending(_table, connection, **_kw) -> None:
    if connection.dialect.name == "postgresql":
        connection.info[_PENDING] = True


def _install(_metadata, connection, **_kw) -> None:
    """After a create_all that created a shop-floor table (a fresh install): install the row security — when the
    verified-principal functions it reads exist (the property documents' hook installs them just before)."""
    if connection.dialect.name != "postgresql" or not connection.info.pop(_PENDING, False):
        return
    present = {r[0] for r in connection.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname = ANY(:t)"), {"t": ["users", *ROW_SECURITY_TABLES]})}
    ready = connection.execute(text(
        "SELECT to_regprocedure('public.weespas_doc_user()') IS NOT NULL "
        "AND to_regprocedure('public.weespas_doc_is_table_owner()') IS NOT NULL")).scalar()
    if not ready or not {"users", *ROW_SECURITY_TABLES} <= present:
        return
    for stmt in ROW_SECURITY_SQL:
        connection.execute(text(stmt))


for _model in (m.MemberGrant, m.Conversation, m.Prompt, m.Message, m.Attachment, m.Call, m.Block, m.Report,
               m.ErasedFile):
    event.listen(_model.__table__, "after_create", _mark_pending)
event.listen(Base.metadata, "after_create", _install)


def findings(conn, *, owner=None) -> list[str]:
    """Every deviation of this database from the declared shop-floor row security (catalog reads only)."""
    from PE.ops.db import privileges as P
    specs = tuple(P.RowSecurity(table, policies) for table, policies in POLICY_SPEC.items())
    out = list(P.row_security_findings(conn, specs, functions=FUNCTIONS, owner=owner))
    out.extend(authority_findings(conn))
    return out


def authority_findings(conn) -> list[str]:
    """H13-SF: names alone do not show WHERE a member's authority comes from. The released e3f4a5b6c7d8 bodies keep
    every name and read sf_member_grants rows a member's own transaction could write — refuse them by body."""
    out: list[str] = []
    src = conn.execute(text("SELECT p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                            "WHERE n.nspname = 'public' AND p.proname = 'sf_member'")).scalars().all()
    if len(src) == 1:
        body = src[0]
        if "sf_member_grants" in body or "pe_auth.claims" not in body or "auth_epoch" not in body:
            out.append("sf_member() does not read the verified assertion (sfa + account epoch) only — the released "
                       "grant-row authority is still installed (apply revision a5b6c7d8e9f0)")
        elif "'control'" not in body:
            out.append("sf_member() knows only the four rights of revision a5b6c7d8e9f0 — the distinct shop-floor "
                       "capabilities are not installed (apply revision b6c7d8e9f0a1)")
    rows = conn.execute(text("SELECT polname, coalesce(pg_get_expr(polqual, polrelid), ''), "
                             "coalesce(pg_get_expr(polwithcheck, polrelid), '') FROM pg_policy "
                             "WHERE polrelid = to_regclass('sf_member_grants')")).all()
    for name, using, check in rows:
        if "user_id" in using or "user_id" in check or "weespas_doc_user" in using + check:
            out.append(f"sf_member_grants policy {name} admits a user's own transaction (it must be owner-only: "
                       "apply revision a5b6c7d8e9f0)")
    # b6c7d8e9f0a1 (SF-4 / SF-5): the two policies whose released bodies let the wrong principal write — refused by
    # expression (the names stayed the same)
    for table, policy, must, must_not, problem in (
            ("sf_attachments", "sfa_change", "sf_scanner", "uploader_user_id",
             "lets the uploader record its own scan verdict"),
            ("sf_calls", "sfk_change", "'control'", "'read'", "lets read-only authority change a call")):
        row = conn.execute(text("SELECT coalesce(pg_get_expr(polqual, polrelid), '') || ' ' || "
                                "coalesce(pg_get_expr(polwithcheck, polrelid), '') FROM pg_policy "
                                "WHERE polrelid = to_regclass(:t) AND polname = :p"), {"t": table, "p": policy}).first()
        if row is not None and (must not in row[0] or must_not in row[0]):
            out.append(f"{table} policy {policy} {problem} (apply revision b6c7d8e9f0a1)")
    for table, trigger in RIGHT_TRIGGERS.items():
        row = conn.execute(text("SELECT t.tgenabled, t.tgtype, p.proname, encode(t.tgargs, 'escape') FROM pg_trigger t "
                                "JOIN pg_proc p ON p.oid = t.tgfoid WHERE t.tgrelid = to_regclass(:t) "
                                "AND t.tgname = :n AND NOT t.tgisinternal"), {"t": table, "n": trigger}).first()
        if row is None:
            out.append(f"trigger {trigger} on {table} is MISSING (a read-only member could end a conversation)")
        elif row[0] != "O" or row[1] != RIGHT_TGTYPE or row[2] != RIGHT_FUNCTION or row[3] != RIGHT_COLUMNS[table] + "\\000":
            out.append(f"trigger {trigger} on {table} is not the declared one (enabled, BEFORE UPDATE FOR EACH ROW, "
                       f"{RIGHT_FUNCTION} with the declared column rights)")
    for table, trigger in KEEP_TRIGGERS.items():
        row = conn.execute(text("SELECT t.tgenabled, t.tgtype, p.proname, encode(t.tgargs, 'escape') FROM pg_trigger t "
                                "JOIN pg_proc p ON p.oid = t.tgfoid WHERE t.tgrelid = to_regclass(:t) "
                                "AND t.tgname = :n AND NOT t.tgisinternal"), {"t": table, "n": trigger}).first()
        want = "\\000".join(KEEP_COLUMNS[table]) + "\\000"
        if row is None:
            out.append(f"trigger {trigger} on {table} is MISSING (its ownership columns could be changed)")
        elif row[0] != "O" or row[1] != KEEP_TGTYPE or row[2] != KEEP_FUNCTION or row[3] != want:
            out.append(f"trigger {trigger} on {table} is not the declared one (enabled, BEFORE UPDATE FOR EACH ROW, "
                       f"{KEEP_FUNCTION} with the declared columns)")
    return out
