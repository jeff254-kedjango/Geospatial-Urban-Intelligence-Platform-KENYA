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
    ``pvk`` = rule_change for the follower, is stamped by the database and never changes afterwards.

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
        IF NEW.phone_notified_at IS NOT NULL OR NEW.phone_change_notified_at IS NOT NULL THEN
            RAISE EXCEPTION 'contact visibility: a subscription starts unconfirmed' USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.phone_notified_at IS DISTINCT FROM OLD.phone_notified_at AND NEW.phone_notified_at IS NOT NULL THEN
        IF OLD.phone_notified_at IS NOT NULL THEN
            RAISE EXCEPTION 'contact visibility: a confirmation is never re-dated' USING ERRCODE = '42501';
        END IF;
        v_claims := pe_auth.statement(current_setting('pe.phone_visibility_statement', true), 'pe-db:commerce',
                                      'phone_visibility');
        IF v_claims ->> 'pvk' IS DISTINCT FROM 'granted' OR v_claims ->> 'sub' IS DISTINCT FROM NEW.user_uuid
           OR v_claims ->> 'shp' IS DISTINCT FROM NEW.shop_id OR v_claims ->> 'ref' IS DISTINCT FROM NEW.id
           OR v_claims ->> 'nv' IS DISTINCT FROM NEW.phone_notice_version THEN
            RAISE EXCEPTION 'contact visibility: the confirmation does not name this subscription'
                USING ERRCODE = '42501';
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
        NEW.phone_change_notified_at := statement_timestamp();
    END IF;
    RETURN NEW;
END $fn$""",
    "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_subscriptions_consent_guard' "
    "AND tgrelid = 'shop_subscriptions'::regclass AND NOT tgisinternal) THEN "
    "CREATE TRIGGER trg_shop_subscriptions_consent_guard BEFORE INSERT OR UPDATE ON shop_subscriptions "
    "FOR EACH ROW EXECUTE FUNCTION shop_subscription_consent_guard(); END IF; END $$",
)
