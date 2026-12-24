"""Contact visibility at the DATABASE boundary (hardening of 2026-12-23; the rule: services/contact_visibility.py).

The defect this closes
----------------------
``shop_subscriptions`` carries the CONSENT RECORD of the Owner's rule of 2026-12-22 — which notice the follower
accepted (``phone_notice_version``), when (``phone_notice_accepted_at``), where (``phone_notice_source``), when Weespas
confirmed that it recorded the grant and notified the person (``phone_notified_at``) and when a follower of a shop
from before the rule was told of the change (``phone_change_notified_at``). Its only UPDATE policy (core/rls.py
``pe_user_update``) checks WHOSE row it is, not WHICH COLUMNS change: holding the runtime credential, a follower's
transaction could set its own ``phone_notified_at`` (a Weespas confirmation that never happened), back-date or
re-version its notice, or move its confirmed row to another shop (``shop_id``). The CHECKs held the notice whole, no
more. (Weespas still decides at the source whether a number leaves it — its own grant of exactly that subscription
must be active — and that check is unchanged; this makes the consent record in this database trustworthy too.)

The guard (``shop_subscription_consent_guard``, BEFORE INSERT OR UPDATE, every writer)
--------------------------------------------------------------------------------------
  * what a subscription IS never changes: ``id``, ``user_uuid``, ``shop_id``, ``created_at``;
  * the NOTICE is written once and never changed or removed (an unfollow deletes the row; a new follow is a new row).
    It must be the CURRENT notice (``commerce_phone_notice_version()`` — equal to the service's ``NOTICE_VERSION``,
    tests keep them equal) from a known source, and its time is the DATABASE's clock (a supplied time is replaced);
  * a subscription starts UNCONFIRMED. ``phone_notified_at`` is set (from NULL) only in a transaction that carries a
    statement signed by the Weespas API (``pe_auth.statement``, ops/db/assertions.py — signature, key in force,
    lifetime, issuer, audience, purpose ``phone_visibility``, presenter ``commerce_app``) whose claims name THIS
    subscription: ``pvk`` = granted, ``sub`` = its follower, ``shp`` = its shop, ``ref`` = its id, ``nv`` = its notice
    version. The time is the database's clock. A confirmation is never re-dated; CLEARING one (the grant is no longer
    held at Weespas — it reduces what is exposed) is allowed;
  * ``phone_change_notified_at`` (a pre-rule follower was told of the change) likewise needs a statement with
    ``pvk`` = rule_change for the follower, is stamped by the database and never changes afterwards; it is ROW-scoped
    (follow-up 2026-12-23): only a follow with no accepted notice, created before the statement was issued;
  * replay (follow-up 2026-12-23): a confirmation must be issued for the CURRENT acceptance (iat not before
    ``phone_notice_accepted_at`` − 60 s) and after the row's last clearing (``phone_confirmation_cleared_at``, stamped
    by the database when a confirmation is cleared) — a captured statement cannot re-confirm a cleared row. (iat has
    whole-second resolution: a statement issued in the SAME second as the clearing is accepted — the residual replay
    window is under one second, the price of letting the immediate re-report after a clear confirm.)

The statement travels in the transaction-local setting ``pe.phone_visibility_statement``. A setting is not an
authenticator — anyone may set it — the SIGNATURE is: the private key is the Weespas API's and never enters Commerce.
Replay is bounded to what the statement names (one subscription row, the same consent) and to its lifetime (≤ the
key's ``max_lifetime_s``); the row it names cannot be re-created (a new follow is a new id).

PostgreSQL only (production). SQLite (development / tests) has no trigger: the service applies the same rules.
"""
from __future__ import annotations

# The notice text's version (services/contact_visibility.py NOTICE_VERSION — tests keep the two equal). Changing ANY
# word of the notice means a new version in BOTH places.
NOTICE_VERSION_SQL = "2026-12-22"
STATEMENT_SETTING = "pe.phone_visibility_statement"
STATEMENT_PURPOSE = "phone_visibility"
GUARD_TRIGGER, GUARD_FUNCTION = "trg_shop_subscriptions_consent_guard", "shop_subscription_consent_guard"
NOTICE_FUNCTION = "commerce_phone_notice_version"

# (table, trigger, function, tgtype) — ROW 1 | BEFORE 2 | INSERT 4 | UPDATE 16. ops/db/privileges.py lists it too
# (start-up refuses a database where it is missing, disabled or firing on fewer events).
CONTACT_VISIBILITY_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("shop_subscriptions", GUARD_TRIGGER, GUARD_FUNCTION, 1 | 2 | 4 | 16),
    ("shop_view_events", "trg_shop_view_location_guard", "shop_view_location_guard", 1 | 2 | 16),
    # M17 closure (2026-12-24): the single-use proof register — append-only for every role
    ("phone_grant_proofs", "trg_phone_grant_proofs_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    # M17 closure (2026-12-24; OD-41): the seller's listing translations — versions are added, never rewritten
    ("listing_translations", "trg_listing_translations_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
)

# M17-B follow-up (2026-12-23): a signed-in viewer withdraws ITS shop-view positions across all of its view rows
# (policy pe_viewer_location_clear, core/rls.py). Through that path ONLY the location columns may change, and only to
# NULL: what was viewed, when and by which session never changes outside the heartbeat's own session row.
SHOP_VIEW_LOCATION_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION shop_view_location_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
BEGIN
    IF NEW.session_id IS NOT DISTINCT FROM commerce_view_session() THEN
        RETURN NEW;                                   -- the heartbeat's own session row (its own policy)
    END IF;
    IF (to_jsonb(NEW) - 'last_lat' - 'last_lng' - 'location_consent_basis')
       IS DISTINCT FROM (to_jsonb(OLD) - 'last_lat' - 'last_lng' - 'location_consent_basis')
       OR NEW.last_lat IS NOT NULL OR NEW.last_lng IS NOT NULL OR NEW.location_consent_basis IS NOT NULL THEN
        RAISE EXCEPTION 'shop views: outside its heartbeat session a view row only loses its position'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END $fn$""",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_view_location_guard' "
    "AND tgrelid = 'shop_view_events'::regclass AND NOT tgisinternal) THEN "
    "CREATE TRIGGER trg_shop_view_location_guard BEFORE UPDATE ON shop_view_events "
    "FOR EACH ROW EXECUTE FUNCTION shop_view_location_guard(); END IF; END $$",
)

# Plain literals (no SQL is built by formatting): tests keep them equal to the constants above.
CONTACT_VISIBILITY_GUARD_DDL: tuple[str, ...] = (
    r"""
CREATE OR REPLACE FUNCTION commerce_phone_notice_version() RETURNS text LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog AS $fn$ SELECT '2026-12-22'::text $fn$""",
    r"""
CREATE OR REPLACE FUNCTION shop_subscription_consent_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $fn$
DECLARE
    v_claims jsonb;
    v_had_notice boolean := false;
    v_business text;
    v_consumed integer;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_uuid IS DISTINCT FROM OLD.user_uuid
           OR NEW.shop_id IS DISTINCT FROM OLD.shop_id OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'contact visibility: a subscription never changes its follower, its shop or its time'
                USING ERRCODE = '42501';
        END IF;
        v_had_notice := OLD.phone_notice_version IS NOT NULL OR OLD.phone_notice_accepted_at IS NOT NULL
                        OR OLD.phone_notice_source IS NOT NULL;
    END IF;

    -- the notice: once, the current text, a known source, the database's clock
    IF v_had_notice THEN
        IF NEW.phone_notice_version IS DISTINCT FROM OLD.phone_notice_version
           OR NEW.phone_notice_accepted_at IS DISTINCT FROM OLD.phone_notice_accepted_at
           OR NEW.phone_notice_source IS DISTINCT FROM OLD.phone_notice_source THEN
            RAISE EXCEPTION 'contact visibility: an accepted notice is never changed or removed'
                USING ERRCODE = '42501';
        END IF;
    ELSIF NEW.phone_notice_version IS NOT NULL OR NEW.phone_notice_accepted_at IS NOT NULL
          OR NEW.phone_notice_source IS NOT NULL THEN
        IF NEW.phone_notice_version IS DISTINCT FROM commerce_phone_notice_version()
           OR NEW.phone_notice_source IS NULL OR NEW.phone_notice_source NOT IN ('subscribe', 'existing') THEN
            RAISE EXCEPTION 'contact visibility: only the current notice, accepted by subscribing or at the prompt'
                USING ERRCODE = '42501';
        END IF;
        NEW.phone_notice_accepted_at := statement_timestamp();
    END IF;

    -- the confirmation of Weespas: from NULL only, only with its signed statement naming this subscription
    IF TG_OP = 'INSERT' THEN
        IF NEW.phone_notified_at IS NOT NULL OR NEW.phone_change_notified_at IS NOT NULL
           OR NEW.phone_confirmation_cleared_at IS NOT NULL OR COALESCE(NEW.phone_grant_generation, 0) <> 0 THEN
            RAISE EXCEPTION 'contact visibility: a subscription starts unconfirmed' USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    -- (2026-12-24) the grant generation is the database's: it moves only with a clear, by one
    IF NEW.phone_grant_generation IS DISTINCT FROM OLD.phone_grant_generation THEN
        RAISE EXCEPTION 'contact visibility: the grant generation is the database''s' USING ERRCODE = '42501';
    END IF;
    -- a confirmation that is CLEARED (Weespas no longer holds the grant) is stamped: a statement issued before that
    -- instant can never confirm the row again (replay after a clear is refused deterministically)
    IF OLD.phone_notified_at IS NOT NULL AND NEW.phone_notified_at IS NULL THEN
        NEW.phone_confirmation_cleared_at := statement_timestamp();
        NEW.phone_grant_generation := OLD.phone_grant_generation + 1;     -- every earlier proof is now void
    ELSIF NEW.phone_confirmation_cleared_at IS DISTINCT FROM OLD.phone_confirmation_cleared_at THEN
        RAISE EXCEPTION 'contact visibility: the clearing time is the database''s' USING ERRCODE = '42501';
    END IF;
    IF NEW.phone_notified_at IS DISTINCT FROM OLD.phone_notified_at AND NEW.phone_notified_at IS NOT NULL THEN
        IF OLD.phone_notified_at IS NOT NULL THEN
            RAISE EXCEPTION 'contact visibility: a confirmation is never re-dated' USING ERRCODE = '42501';
        END IF;
        v_claims := pe_auth.statement(current_setting('pe.phone_visibility_statement', true), 'pe-db:commerce',
                                      'phone_visibility');
        SELECT s.business_id INTO v_business FROM shops s WHERE s.id = NEW.shop_id;
        IF v_claims ->> 'pvk' IS DISTINCT FROM 'granted' OR v_claims ->> 'sub' IS DISTINCT FROM NEW.user_uuid
           OR v_claims ->> 'shp' IS DISTINCT FROM NEW.shop_id OR v_claims ->> 'ref' IS DISTINCT FROM NEW.id
           OR v_claims ->> 'nv' IS DISTINCT FROM NEW.phone_notice_version
           OR v_claims ->> 'biz' IS DISTINCT FROM v_business
           OR v_claims ->> 'pur' IS DISTINCT FROM 'phone_visibility' THEN
            RAISE EXCEPTION 'contact visibility: the confirmation does not name this subscription'
                USING ERRCODE = '42501';
        END IF;
        -- (2026-12-24) bound to the CURRENT grant generation: a proof issued before a clear never confirms again
        IF jsonb_typeof(v_claims -> 'gen') IS DISTINCT FROM 'number'
           OR (v_claims ->> 'gen')::numeric IS DISTINCT FROM OLD.phone_grant_generation::numeric THEN
            RAISE EXCEPTION 'contact visibility: the confirmation is of another grant generation'
                USING ERRCODE = '42501';
        END IF;
        -- issued for THIS acceptance (not before it, 60 s clock skew)
        IF to_timestamp((v_claims ->> 'iat')::numeric) < NEW.phone_notice_accepted_at - interval '60 seconds' THEN
            RAISE EXCEPTION 'contact visibility: the confirmation predates this subscription''s current state'
                USING ERRCODE = '42501';
        END IF;
        -- single use: the proof's jti is consumed for THIS subscription (concurrent uses: the key decides)
        INSERT INTO phone_grant_proofs (jti, subscription_id, user_uuid, kind, generation, consumed_at)
        VALUES (v_claims ->> 'jti', NEW.id, NEW.user_uuid, 'granted', OLD.phone_grant_generation, statement_timestamp())
        ON CONFLICT DO NOTHING;
        GET DIAGNOSTICS v_consumed = ROW_COUNT;
        IF v_consumed <> 1 THEN
            RAISE EXCEPTION 'contact visibility: this proof was already used' USING ERRCODE = '42501';
        END IF;
        NEW.phone_notified_at := statement_timestamp();
    END IF;
    IF NEW.phone_change_notified_at IS DISTINCT FROM OLD.phone_change_notified_at THEN
        IF OLD.phone_change_notified_at IS NOT NULL THEN
            RAISE EXCEPTION 'contact visibility: the notice of the rule change is recorded once'
                USING ERRCODE = '42501';
        END IF;
        v_claims := pe_auth.statement(current_setting('pe.phone_visibility_statement', true), 'pe-db:commerce',
                                      'phone_visibility');
        IF v_claims ->> 'pvk' IS DISTINCT FROM 'rule_change' OR v_claims ->> 'sub' IS DISTINCT FROM NEW.user_uuid THEN
            RAISE EXCEPTION 'contact visibility: the notice of the rule change does not name this follower'
                USING ERRCODE = '42501';
        END IF;
        -- (follow-up 2026-12-23) row-scoped: the notice of the rule change is for a follow that PREDATES the rule —
        -- one with no accepted notice, created before Weespas issued the statement
        IF NEW.phone_notice_accepted_at IS NOT NULL
           OR NEW.created_at > to_timestamp((v_claims ->> 'iat')::numeric) + interval '60 seconds' THEN
            RAISE EXCEPTION 'contact visibility: the notice of the rule change is for a follow from before the rule'
                USING ERRCODE = '42501';
        END IF;
        INSERT INTO phone_grant_proofs (jti, subscription_id, user_uuid, kind, generation, consumed_at)
        VALUES (v_claims ->> 'jti', NEW.id, NEW.user_uuid, 'rule_change', OLD.phone_grant_generation,
                statement_timestamp())
        ON CONFLICT DO NOTHING;
        GET DIAGNOSTICS v_consumed = ROW_COUNT;
        IF v_consumed <> 1 THEN
            RAISE EXCEPTION 'contact visibility: this proof was already used' USING ERRCODE = '42501';
        END IF;
        NEW.phone_change_notified_at := statement_timestamp();
    END IF;
    RETURN NEW;
END $fn$""",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_subscriptions_consent_guard' "
    "AND tgrelid = 'shop_subscriptions'::regclass AND NOT tgisinternal) THEN "
    "CREATE TRIGGER trg_shop_subscriptions_consent_guard BEFORE INSERT OR UPDATE ON shop_subscriptions "
    "FOR EACH ROW EXECUTE FUNCTION shop_subscription_consent_guard(); END IF; END $$",
) + SHOP_VIEW_LOCATION_GUARD_DDL + (
    # M17 closure (2026-12-24): the single-use proof register is append-only for every role
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_phone_grant_proofs_append_only' "
    "AND tgrelid = 'phone_grant_proofs'::regclass AND NOT tgisinternal) THEN "
    "CREATE TRIGGER trg_phone_grant_proofs_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON phone_grant_proofs "
    "FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only(); END IF; END $$",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_listing_translations_append_only' "
    "AND tgrelid = 'listing_translations'::regclass AND NOT tgisinternal) THEN "
    "CREATE TRIGGER trg_listing_translations_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON listing_translations "
    "FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only(); END IF; END $$",
)
