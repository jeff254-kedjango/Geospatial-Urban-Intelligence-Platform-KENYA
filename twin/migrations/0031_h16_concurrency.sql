-- twin 0031 — H16 hardening (2026-12-22): the owner path (M12, twin 0028) and professional verification (M13, twin
-- 0029) are made correct under CONCURRENCY. Forward-only and ADDITIVE; 0001–0030 and their checksums are untouched. No
-- table, column, constraint, policy or grant is changed or dropped, and no row is rewritten.
--
-- THE DEFECT CLASS. Every function below decided on "the latest row" (the current BIM product, the latest credential
-- review, the latest assignment row, the latest inspection event, the link in force, an idempotency key) and then
-- inserted — with nothing between the read and the write. Two sessions at once both read the same "latest" and both
-- wrote: ten identical uploads became ten accepted products (BIM-H01), ten withdrawals ten withdrawal rows (BIM-H02),
-- a suspension and an attestation both succeeded (M13-C5), "verified" and "rejected" both followed "under review"
-- (M13-C4), one registration was verified for two accounts (M13-C2), and the loser of an idempotency-key race was
-- answered with the code of "this key was used for something else" (M13-C1, M12 condition submission).
--
-- WHAT THIS MIGRATION DOES
--   1  twin_h16_lock(scope, key): a transaction-scoped advisory lock (pg_advisory_xact_lock on a hashed, namespaced
--      key; released at COMMIT / ROLLBACK). The function REFUSES to run outside READ COMMITTED: after the lock is held
--      every statement must see what the previous holder committed, which a REPEATABLE READ / SERIALIZABLE snapshot
--      would not (the API uses the default, READ COMMITTED).
--   2  Seven SECURITY DEFINER functions are re-issued with CREATE OR REPLACE — signature, owner, SECURITY DEFINER, the
--      pinned search_path and the EXECUTE grants unchanged (OR REPLACE keeps owner and grants; the attributes are
--      restated) — each body the latest definition (0028 / 0029; 0030 replaced only twin_condition_read, which is not
--      touched here) plus: the lock(s), the decision re-read under the lock, and a deterministic REPLAY answer for the
--      call that lost the race or is a retry. Answers keep their shape; they only gain keys (see ANSWERS).
--   3  Constraints as the guarantee, whoever writes (the lock only makes the answer clean):
--        ux_bim_product_one_withdrawal       UNIQUE (supersedes_product_uid) WHERE status = 'withdrawn'
--        ux_inspection_event_one_submitted   UNIQUE (inspection_uid) WHERE state = 'submitted'
--        trg_bim_product_h16_history         BEFORE INSERT: an accepted row never repeats the current product, a
--                                            withdrawal withdraws the current product (under the building's lock)
--        trg_inspection_event_h16_path       BEFORE INSERT: the new state is a transition of the evidence states from
--                                            the latest one (06 §6.2), under the inspection's lock
--        trg_twin_operator_designation_h16   BEFORE INSERT: a designation / withdrawal takes the subject's lock, so a
--                                            reviewer's decision is recorded before the withdrawal or refused
--      The identity of "the same product accepted twice in a row" cannot be a unique index (the same bytes are
--      legitimately accepted again after a withdrawal or after another product), hence the trigger.
--
-- LOCK ORDER — always this order, so two functions cannot deadlock (twin/tests/test_h16_db_migration_0031.py reads it
-- back from this file; test_h16_db_m13_concurrency.py hammers mixed operations for 40P01 / 40001):
--      1 designation  (subject)                 review, transition (a staff / admin caller), the designation trigger
--      2 m13_asset    (asset_uid)               assign, submit, transition
--      3 credential   (credential_uid)          review, submit, transition (the acting professional's credential)
--      4 registration (body | number, lowered)  review (decision verified)
--      5 inspection_key (subject | key)         submit
--      6 inspection   (inspection_uid)          transition, the event trigger
--    and, each the ONLY lock of its function:  bim (asset_uid) — twin_bim_record, twin_bim_withdraw, the product
--    trigger;  owner_link (asset_uid | subject) — twin_condition_owner_attest.
--    twin_condition_submit takes two, always in this order:  condition_key (subject | key), then condition_supersede
--    (asset_uid | subject) when an assertion supersedes another.
--
-- ANSWERS (backward compatible: existing keys and codes are unchanged)
--   twin_bim_record          unchanged shape. N identical simultaneous calls: one row, the others {replay: true} naming it.
--   twin_bim_withdraw        + "replay". A repeat of the withdrawal that is the latest row answers THAT withdrawal
--                            {replay: true} (it was 23001); a product that is not current is still 23001.
--   twin_condition_owner_attest, twin_condition_submit   unchanged shape; the race loser gets the replay / renewed:false.
--   twin_professional_credential_review   + "replay". The latest review repeated by the same reviewer (same decision,
--                            method, reason, reverify_by) answers that review. New OPTIONAL document key
--                            "if_latest_review": the review_uid the reviewer decided on, or "none" — refused with 23001
--                            when another decision was recorded since. Absent: the decision is recorded (as before).
--   twin_inspection_assign   + "replay". The latest row repeated (same credential, valid_until, scope, owner; a
--                            withdrawal of a withdrawn assignment) answers that row (a second withdrawal was P0002).
--   twin_inspection_submit   the replay answer gains "files" (the RECORDED files — the caller's freshly stored objects
--                            are not among them and must be discarded). document_sha256 is now computed over the
--                            content WITHOUT the identifiers the API issues per request (inspection_uid, file_uid,
--                            storage_key): a retry carries new ones and was refused as "a different inspection". A row
--                            recorded before this migration still replays on its byte-identical document.
--   twin_inspection_transition   + "replay". The latest event repeated by the same actor with the same reason answers
--                            it; another actor or reason is 23514 as before. Arguments are validated BEFORE the record
--                            is looked up: an invalid target answered 22023 for an existing inspection and 42501 for an
--                            unknown one; and "professionally_verified" by an account with no assignment answered its
--                            own sentence for an existing inspection — unknown and unauthorised are one answer now.
--   A replay records nothing and writes no audit row: nothing was read beyond the caller's own identifiers and nothing
--   changed. Every answer that is not a replay still writes its restricted_access_audit row in the same transaction.
--
-- TIME. An assignment "in force" is decided on the clock once the lock is held (twin_h16_assignment_in_force), not on
-- statement_timestamp(): a call that waited for the lock while its time box ended is refused, and an assignment
-- renewed while the call waited counts (twin_inspection_event_check, the 0029 trigger, is re-issued for that only).
-- The ownership link likewise (twin_h16_owner_link_in_force): twin_bim_record, twin_bim_withdraw, twin_condition_submit
-- and twin_inspection_assign re-check it on the clock once they hold their lock.
--
-- SECOND PASS (2026-12-22, same migration — it was not yet applied anywhere but disposable databases)
--   M13-H14  A decision 'verified' by method 'document_review' rests on the reviewer having READ the document (06 §6.1
--            "verification method"; 05 §6.9 (3)): twin_professional_credential_review refuses it (23001, the API's 409)
--            unless restricted_access_audit holds a read of one of THAT credential's document files by THIS reviewer
--            (the row twin_evidence_file_access wrote: action evidence.file.read.credential_reviewer) not older than
--            twin_credential_document_read_window() = 60 minutes — the lifetime of the reviewer's Weespas access token
--            (weespas/core/config.py access_token_expire_minutes = 60): the read was made in the session that decides.
--            'manual_register_lookup' is unchanged (its reason names the register; the contract states no minimum beyond
--            the 3 characters of the table); 'rejected' / 'suspended' / 'revoked' need no read; a replay needs none.
--   review_uid   twin_professional_read: "latest_review" gains "review_uid" in both sections (what a reviewer passes back
--            as if_latest_review).
--   inspector_subject   twin_inspection_read: an ASSIGNED PROFESSIONAL reads the building's inspections and files (the
--            access matrix: C3 / C5 of the assigned asset, 06 §3) but another professional's Weespas account id is not
--            among them: "inspector_subject" is null for an inspection that is not the caller's own in that capacity
--            (the owner and the reviewer still read it); "inspector_is_caller" is added for every capacity.
--   supersession   two submissions superseding the same earlier assertion at once: one lock per (building, subject)
--            ("condition_supersede", after "condition_key") — the second is refused with the function's own 23001.
--   designation   twin_verified_filer_check (0021: adjudication requests, contribution submissions) takes the filer's
--            designation lock before it reads the designation — the same key as lock 1 above, computed inline because
--            that trigger runs with the FILER's rights, which may not EXECUTE twin_h16_lock_key.
--   wording (M13-H21)   NEW rows and answers no longer say "M13 is not installed": the provenance limitation written by
--            twin_condition_submit and the refusal of twin_condition_assertion_check now say that professional
--            verification is recorded on inspection records, never on a condition assertion. Rows already written keep
--            their text (append-only).
--
-- UPGRADE PATH (30 → 31 on a database that already holds what the defects produced). Nothing is deleted or repaired:
--   * duplicate withdrawals of one product / duplicate 'submitted' events: the unique index EXCLUDES the surplus rows by
--     name (every one but the earliest of its group is listed in the index predicate) and a WARNING reports the count —
--     the index creation cannot fail, and no further duplicate can be recorded;
--   * repeated accepted rows and event histories that are not a legal path stay as history: the triggers bind NEW rows
--     only (the current product is still the latest accepted / withdrawn row).
-- Requires 0029 / 0030. Run as <prefix>twin_owner.

DO $check$
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0031: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    IF to_regprocedure('public.twin_inspection_transition(uuid, text, text, text)') IS NULL
       OR to_regprocedure('public.twin_bim_withdraw(text, uuid, text, text)') IS NULL
       OR to_regprocedure('public.twin_attribute_belief(timestamptz, timestamptz)') IS NULL THEN
        RAISE EXCEPTION 'twin 0031: migrations 0028, 0029 and 0030 are required';
    END IF;
END
$check$;

-- =====================================================================================================================
-- 1. The lock
-- =====================================================================================================================
CREATE FUNCTION twin_h16_lock_key(p_scope text, p_key text) RETURNS bigint LANGUAGE sql IMMUTABLE AS $$
    SELECT hashtextextended('twin.h16.' || p_scope || ':' || p_key, 0)
$$;
REVOKE ALL ON FUNCTION twin_h16_lock_key(text, text) FROM PUBLIC;

-- Invoker: called from the definer functions below (owner rights); no runtime role may EXECUTE it.
CREATE FUNCTION twin_h16_lock(p_scope text, p_key text) RETURNS void LANGUAGE plpgsql VOLATILE
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF p_scope IS NULL OR p_key IS NULL THEN
        RAISE EXCEPTION 'twin: a lock names its scope and key' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'twin: this operation is serialised by a lock and decides on what is committed once it holds it — it runs in a READ COMMITTED transaction, not %',
            upper(current_setting('transaction_isolation')) USING ERRCODE = 'feature_not_supported';
    END IF;
    PERFORM pg_advisory_xact_lock(public.twin_h16_lock_key(p_scope, p_key));
END $$;
REVOKE ALL ON FUNCTION twin_h16_lock(text, text) FROM PUBLIC;

-- the assignment of (building, professional) in force NOW, on the clock (0029's twin_assignment_in_force decides on
-- statement_timestamp(), which is before the lock wait) — or NULL
CREATE FUNCTION twin_h16_assignment_in_force(p_asset uuid, p_subject text) RETURNS uuid LANGUAGE sql VOLATILE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN l.action = 'assign' AND l.valid_from <= clock_timestamp() AND l.valid_until > clock_timestamp()
                THEN l.assignment_uid END
      FROM (SELECT x.* FROM public.inspection_assignment x WHERE x.asset_uid = p_asset AND x.professional_subject = p_subject
             ORDER BY x.recorded_at DESC, x.assignment_uid DESC LIMIT 1) l
$$;
REVOKE ALL ON FUNCTION twin_h16_assignment_in_force(uuid, text) FROM PUBLIC;

-- the ownership link of (building, subject) in force NOW, on the clock (0028's twin_property_owner_link_in_force decides
-- on statement_timestamp()) — or NULL
CREATE FUNCTION twin_h16_owner_link_in_force(p_asset uuid, p_subject text) RETURNS uuid LANGUAGE sql VOLATILE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN l.valid_until > clock_timestamp() THEN l.link_uid END
      FROM (SELECT x.link_uid, x.valid_until FROM public.property_owner_link x
             WHERE x.asset_uid = p_asset AND x.subject = p_subject
             ORDER BY x.recorded_at DESC, x.link_uid DESC LIMIT 1) l
$$;
REVOKE ALL ON FUNCTION twin_h16_owner_link_in_force(uuid, text) FROM PUBLIC;

-- M13-H14: how recent the reviewer's audited read of the credential document must be for a 'document_review'
-- verification — the lifetime of the reviewer's Weespas access token (the read belongs to the session that decides)
CREATE FUNCTION twin_credential_document_read_window() RETURNS interval LANGUAGE sql IMMUTABLE AS $$ SELECT interval '60 minutes' $$;
-- the read is looked up by who read and when
CREATE INDEX ix_restricted_access_audit_subject ON restricted_access_audit (subject, at);

-- =====================================================================================================================
-- 2. Constraints: unique indexes that tolerate what the defects already recorded (see UPGRADE PATH)
-- =====================================================================================================================
DO $indexes$
DECLARE
    v_surplus text;
    v_count   integer;
BEGIN
    -- a product is withdrawn at most once: every withdrawal but the earliest of a product is surplus
    SELECT string_agg(quote_literal(d.product_uid::text) || '::uuid', ', ' ORDER BY d.product_uid), count(*) INTO v_surplus, v_count
      FROM (SELECT b.product_uid, row_number() OVER (PARTITION BY b.supersedes_product_uid ORDER BY b.recorded_at, b.product_uid) AS n
              FROM public.bim_product b WHERE b.status = 'withdrawn') d
     WHERE d.n > 1;
    IF v_count > 0 THEN
        RAISE WARNING 'twin 0031: % duplicate BIM withdrawal row(s) recorded before this migration are kept as history and excluded from ux_bim_product_one_withdrawal', v_count;
    END IF;
    EXECUTE 'CREATE UNIQUE INDEX ux_bim_product_one_withdrawal ON public.bim_product (supersedes_product_uid) WHERE status = ''withdrawn'''
            || CASE WHEN v_count > 0 THEN ' AND product_uid NOT IN (' || v_surplus || ')' ELSE '' END;

    -- an inspection starts as submitted, once
    SELECT string_agg(quote_literal(d.event_uid::text) || '::uuid', ', ' ORDER BY d.event_uid), count(*) INTO v_surplus, v_count
      FROM (SELECT e.event_uid, row_number() OVER (PARTITION BY e.inspection_uid ORDER BY e.recorded_at, e.event_uid) AS n
              FROM public.inspection_event e WHERE e.state = 'submitted') d
     WHERE d.n > 1;
    IF v_count > 0 THEN
        RAISE WARNING 'twin 0031: % duplicate ''submitted'' inspection event(s) recorded before this migration are kept as history and excluded from ux_inspection_event_one_submitted', v_count;
    END IF;
    EXECUTE 'CREATE UNIQUE INDEX ux_inspection_event_one_submitted ON public.inspection_event (inspection_uid) WHERE state = ''submitted'''
            || CASE WHEN v_count > 0 THEN ' AND event_uid NOT IN (' || v_surplus || ')' ELSE '' END;
END
$indexes$;

-- =====================================================================================================================
-- 3. Rules every writer is bound by (triggers)
-- =====================================================================================================================
-- The BIM register: the accepted / withdrawn rows of a building are a history single calls could have produced.
CREATE FUNCTION twin_h16_bim_product_history() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_cur public.bim_product%ROWTYPE;
BEGIN
    IF NEW.status NOT IN ('accepted', 'withdrawn') THEN
        RETURN NEW;                                   -- a rejected / quarantined file never takes part in "current"
    END IF;
    PERFORM pg_advisory_xact_lock(public.twin_h16_lock_key('bim', NEW.asset_uid::text));
    NEW.recorded_at := clock_timestamp();             -- the order of the history IS the order of the lock
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = NEW.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF NEW.status = 'withdrawn' THEN
        IF NOT FOUND OR v_cur.status <> 'accepted' OR v_cur.product_uid IS DISTINCT FROM NEW.supersedes_product_uid THEN
            RAISE EXCEPTION 'twin bim: only the current accepted product of the building can be withdrawn' USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF FOUND AND v_cur.status = 'accepted' AND v_cur.ifc_sha256 = NEW.ifc_sha256 AND v_cur.converter = NEW.converter
          AND v_cur.converter_version = NEW.converter_version AND v_cur.profile = NEW.profile THEN
        RAISE EXCEPTION 'twin bim: these bytes, converted by this converter version, are already the current product of the building (%)', v_cur.product_uid
            USING ERRCODE = 'unique_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_bim_product_h16_history BEFORE INSERT ON bim_product
    FOR EACH ROW EXECUTE FUNCTION twin_h16_bim_product_history();

-- The evidence states of an inspection (06 §6.2) are a path. Fires after trg_inspection_event_check (name order).
CREATE FUNCTION twin_h16_inspection_event_path() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_from text;
BEGIN
    PERFORM pg_advisory_xact_lock(public.twin_h16_lock_key('inspection', NEW.inspection_uid::text));
    NEW.recorded_at := clock_timestamp();             -- the order of the history IS the order of the lock
    SELECT e.state INTO v_from FROM public.inspection_event e WHERE e.inspection_uid = NEW.inspection_uid
     ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1;
    IF NOT coalesce((v_from IS NULL AND NEW.state = 'submitted')
                    OR (v_from IN ('submitted', 'contested') AND NEW.state = 'under_review')
                    OR (v_from = 'under_review' AND NEW.state IN ('professionally_verified', 'rejected'))
                    OR (v_from = 'submitted' AND NEW.state = 'rejected')
                    OR (v_from = 'professionally_verified' AND NEW.state = 'contested'), false) THEN   -- (NULL is not a pass)
        RAISE EXCEPTION 'twin inspection: % → % is not a transition of the evidence states (06 §6.2)', coalesce(v_from, 'nothing'), NEW.state
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_inspection_event_h16_path BEFORE INSERT ON inspection_event
    FOR EACH ROW EXECUTE FUNCTION twin_h16_inspection_event_path();

-- A designation or its withdrawal waits for the decisions of that subject that are being recorded, and they for it.
-- Fires BEFORE trg_twin_operator_designation_stamp (name order): recorded_at is stamped once the lock is held.
CREATE FUNCTION twin_h16_designation_serialise() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(public.twin_h16_lock_key('designation', NEW.subject));
    RETURN NEW;
END $$;
CREATE TRIGGER trg_twin_operator_designation_h16 BEFORE INSERT ON twin_operator_designation
    FOR EACH ROW EXECUTE FUNCTION twin_h16_designation_serialise();

-- 0029's trigger, re-issued for ONE change: the assignment in force is decided on the clock (see TIME).
CREATE OR REPLACE FUNCTION twin_inspection_event_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rec public.inspection_record%ROWTYPE;
    rv  public.professional_credential_review%ROWTYPE;
    cr  public.professional_credential%ROWTYPE;
BEGIN
    NEW.recorded_at := clock_timestamp();
    IF NEW.state <> 'professionally_verified' THEN
        RETURN NEW;
    END IF;
    SELECT * INTO rec FROM public.inspection_record WHERE inspection_uid = NEW.inspection_uid;
    SELECT * INTO cr FROM public.professional_credential WHERE credential_uid = NEW.credential_uid;
    SELECT * INTO rv FROM public.professional_credential_review WHERE review_uid = NEW.credential_review_uid;
    IF cr.subject IS DISTINCT FROM NEW.actor_subject OR rv.credential_uid IS DISTINCT FROM NEW.credential_uid
       OR rv.decision IS DISTINCT FROM 'verified' OR rv.reviewer_subject = cr.subject
       OR public.twin_credential_in_force(NEW.credential_uid) IS DISTINCT FROM NEW.credential_review_uid
       OR rv.recorded_at >= NEW.recorded_at THEN
        RAISE EXCEPTION 'twin inspection: professionally_verified needs the attesting professional''s own credential, verified by a reviewer before this attestation and in force now'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF public.twin_h16_assignment_in_force(rec.asset_uid, NEW.actor_subject) IS DISTINCT FROM NEW.assignment_uid
       OR NOT EXISTS (SELECT 1 FROM public.inspection_assignment s WHERE s.assignment_uid = NEW.assignment_uid
                         AND s.credential_uid = NEW.credential_uid) THEN
        RAISE EXCEPTION 'twin inspection: professionally_verified needs an assignment of the attesting professional to this building in force'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

-- 0028's vocabulary trigger, re-issued for ONE sentence (M13-H21): M13 IS installed — professional verification is
-- recorded on inspections; a condition assertion is still never professionally verified (the check is unchanged).
CREATE OR REPLACE FUNCTION twin_condition_assertion_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v   public.condition_attribute%ROWTYPE;
    num numeric;
    txt text;
BEGIN
    SELECT * INTO v FROM public.condition_attribute WHERE attribute = NEW.attribute;
    IF NOT FOUND THEN
        RETURN NEW;                                   -- not an M12 condition attribute: 0002's rules only
    END IF;
    IF NEW.unit <> v.unit THEN
        RAISE EXCEPTION 'twin condition: % is recorded in unit % (got %)', NEW.attribute, v.unit, NEW.unit USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.valid_from IS NOT NULL AND NEW.valid_to IS NOT NULL AND NEW.valid_from > NEW.valid_to THEN
        RAISE EXCEPTION 'twin condition: valid_from is after valid_to' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.evidence_state = 'professionally_verified' AND NOT public.twin_professional_verification_available() THEN
        RAISE EXCEPTION 'twin condition: professional verification is recorded on an inspection by a credential-verified, assigned professional (M13, twin 0029), never on a condition assertion; % stays unverified', NEW.attribute
            USING ERRCODE = 'feature_not_supported';
    END IF;
    IF v.value_kind IN ('integer', 'number') THEN
        IF jsonb_typeof(NEW.value) <> 'number' THEN
            RAISE EXCEPTION 'twin condition: % takes a number', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        num := (NEW.value #>> '{}')::numeric;
        IF v.value_kind = 'integer' AND num <> trunc(num) THEN
            RAISE EXCEPTION 'twin condition: % takes a whole number', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        IF (v.min_value IS NOT NULL AND num < v.min_value::numeric) OR (v.max_value IS NOT NULL AND num > v.max_value::numeric) THEN
            RAISE EXCEPTION 'twin condition: % is outside the accepted range', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        IF v.unit = 'year' AND num > extract(year FROM now()) THEN
            RAISE EXCEPTION 'twin condition: % is a year that has not happened yet', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
    ELSIF v.value_kind = 'category' THEN
        IF jsonb_typeof(NEW.value) <> 'string' OR NOT (NEW.value #>> '{}') = ANY (v.allowed_values) THEN
            RAISE EXCEPTION 'twin condition: % takes one of: %', NEW.attribute, array_to_string(v.allowed_values, ', ') USING ERRCODE = 'check_violation';
        END IF;
    ELSE                                              -- date
        txt := NEW.value #>> '{}';
        IF jsonb_typeof(NEW.value) <> 'string' OR txt !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN
            RAISE EXCEPTION 'twin condition: % takes a date (YYYY-MM-DD)', NEW.attribute USING ERRCODE = 'check_violation';
        END IF;
        BEGIN
            IF txt::date > current_date THEN
                RAISE EXCEPTION 'twin condition: % is a date that has not happened yet', NEW.attribute USING ERRCODE = 'check_violation';
            END IF;
        EXCEPTION WHEN datetime_field_overflow OR invalid_datetime_format THEN
            RAISE EXCEPTION 'twin condition: % takes a date (YYYY-MM-DD)', NEW.attribute USING ERRCODE = 'check_violation';
        END;
    END IF;
    RETURN NEW;
END $$;

-- 0021's filer check (adjudication requests, contribution submissions), re-issued for ONE statement: the designation lock.
CREATE OR REPLACE FUNCTION twin_verified_filer_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    c   jsonb;
    cap text := TG_ARGV[0];
    who text;
    rol text;
BEGIN
    IF pg_has_role(session_user, (SELECT relowner FROM pg_class WHERE oid = TG_RELID), 'MEMBER') THEN
        RETURN NEW;                               -- the migration credential (fixtures, reviewed corrections)
    END IF;
    IF TG_TABLE_NAME = 'adjudication_request' THEN
        who := NEW.reviewer_subject; rol := NEW.reviewer_role;
    ELSE
        who := NEW.contributor_subject; rol := NEW.contributor_role;
    END IF;
    c := twin_verified_session();
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin %: no verified session (the caller presented no valid database assertion)', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF who IS DISTINCT FROM c ->> 'sub' OR rol IS DISTINCT FROM c ->> 'rol' THEN
        RAISE EXCEPTION 'twin %: the row names another account or role than the verified caller', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF cap = 'identity_review' AND NOT (c ->> 'rol') = ANY (ARRAY['staff', 'admin']) THEN
        RAISE EXCEPTION 'twin %: role % is not a reviewer role', TG_TABLE_NAME, c ->> 'rol' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- 0031: the filer's designation cannot be withdrawn while this row is being recorded (lock 1 "designation"; the key
    -- of twin_h16_lock_key('designation', subject), inline: this trigger runs with the filer's rights)
    PERFORM pg_advisory_xact_lock(hashtextextended('twin.h16.designation:' || (c ->> 'sub'), 0));
    IF NOT twin_designation_in_force(c ->> 'sub', cap) THEN
        RAISE EXCEPTION 'twin %: the account is not designated for %', TG_TABLE_NAME, cap USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

-- =====================================================================================================================
-- 4. M12 — the owner path (bodies of 0028 + the lock, the re-read under it, the replay)
-- =====================================================================================================================
CREATE OR REPLACE FUNCTION twin_condition_owner_attest(p_wsp_id text, p_property_ref text, p_attestation_sha256 text,
                                                       p_valid_seconds integer, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_verified_session();
    a      public.asset%ROWTYPE;
    v_dev  boolean;
    v_link uuid;
    v_until timestamptz;
BEGIN
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin condition: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:building:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin condition: not the permanent identifier of a building' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_property_ref IS NULL OR p_property_ref !~ '^[A-Za-z0-9_.:-]{1,100}$'
       OR p_attestation_sha256 IS NULL OR p_attestation_sha256 !~ '^[0-9a-f]{64}$'
       OR p_valid_seconds IS NULL OR p_valid_seconds < 60 OR p_valid_seconds > 86400
       OR p_request_id IS NULL OR p_request_id = '' OR p_allow_development IS NULL THEN
        RAISE EXCEPTION 'twin condition: the ownership attestation record is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO a FROM public.asset s WHERE s.wsp_id = p_wsp_id AND s.kind = 'building';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin condition: no building has this identifier' USING ERRCODE = 'no_data_found';
    END IF;
    IF a.status <> 'active' OR (a.valid_to IS NOT NULL AND a.valid_to <= current_date) THEN
        RAISE EXCEPTION 'twin condition: the building identity is % — condition records attach to an active identity only', a.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    v_dev := a.origin_class = 'simulated' OR NOT EXISTS (
        SELECT 1 FROM public.v_identity_admission ad WHERE ad.asset_uid = a.asset_uid AND ad.evidence_class = 'real_data');
    IF v_dev AND NOT p_allow_development THEN
        RAISE EXCEPTION 'twin condition: a development identity is refused in production (only a genuine, admitted, real-data building identity is eligible)'
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- 0031: one attestation of (building, subject) at a time — the check below sees the link the other one recorded
    PERFORM public.twin_h16_lock('owner_link', a.asset_uid::text || '|' || (c ->> 'sub'));
    -- a link of the same property that still has more than half of the requested validity is not recorded again
    SELECT l.link_uid, l.valid_until INTO v_link, v_until
      FROM (SELECT x.* FROM public.property_owner_link x WHERE x.asset_uid = a.asset_uid AND x.subject = c ->> 'sub'
             ORDER BY x.recorded_at DESC, x.link_uid DESC LIMIT 1) l
     WHERE l.property_ref = p_property_ref AND l.valid_until > clock_timestamp() + make_interval(secs => p_valid_seconds / 2.0);
    IF FOUND THEN
        RETURN jsonb_build_object('link_uid', v_link::text, 'valid_until', v_until, 'development_data', v_dev,
                                  'wsp_id', a.wsp_id, 'identity_origin_class', a.origin_class::text, 'renewed', false);
    END IF;
    v_until := clock_timestamp() + make_interval(secs => p_valid_seconds);
    INSERT INTO public.property_owner_link (asset_uid, subject, role, authority, property_ref, attestation_sha256,
                                            development_data, valid_until, request_id)
    VALUES (a.asset_uid, c ->> 'sub', c ->> 'rol', 'weespas_ownership_attestation', p_property_ref, p_attestation_sha256,
            v_dev, v_until, p_request_id)
    RETURNING link_uid INTO v_link;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'condition.owner_link.attested', a.asset_uid,
            'Weespas ownership attestation ' || left(p_attestation_sha256, 16), p_request_id);
    RETURN jsonb_build_object('link_uid', v_link::text, 'valid_until', v_until, 'development_data', v_dev,
                              'wsp_id', a.wsp_id, 'identity_origin_class', a.origin_class::text, 'renewed', true);
END
$fn$;

CREATE OR REPLACE FUNCTION twin_condition_submit(p_wsp_id text, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx        record;
    v_key      text := p_document ->> 'idempotency_key';
    v_basis    text := p_document ->> 'basis';
    v_sha      text;
    v_prev     public.condition_submission%ROWTYPE;
    v_sub      uuid := gen_random_uuid();
    v_gen      uuid;
    v_run      uuid;
    v_prov     uuid;
    v_item     jsonb;
    v_voc      public.condition_attribute%ROWTYPE;
    v_conf     double precision;
    v_old      uuid;
    v_new      uuid;
    v_out      jsonb := '[]'::jsonb;
    v_evidence jsonb := coalesce(p_document -> 'evidence', '[]'::jsonb);
    v_limits   text[];
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_request_id IS NULL OR p_request_id = '' OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object' THEN
        RAISE EXCEPTION 'twin condition: the submission is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.:-]{8,100}$' THEN
        RAISE EXCEPTION 'twin condition: an idempotency key of 8 to 100 characters is required' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_basis IS NULL OR v_basis NOT IN ('owner_knowledge', 'document', 'photograph', 'professional_report_unverified') THEN
        RAISE EXCEPTION 'twin condition: basis is one of owner_knowledge, document, photograph, professional_report_unverified'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF jsonb_typeof(p_document -> 'assertions') IS DISTINCT FROM 'array' OR jsonb_array_length(p_document -> 'assertions') NOT BETWEEN 1 AND 20 THEN
        RAISE EXCEPTION 'twin condition: a submission carries 1 to 20 assertions' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF jsonb_typeof(v_evidence) <> 'array' OR jsonb_array_length(v_evidence) > 10 THEN
        RAISE EXCEPTION 'twin condition: a submission carries at most 10 evidence references' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF v_basis <> 'owner_knowledge' AND jsonb_array_length(v_evidence) = 0 THEN
        RAISE EXCEPTION 'twin condition: basis % needs at least one evidence file', v_basis USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF length(coalesce(p_document ->> 'statement', '')) > 500 THEN
        RAISE EXCEPTION 'twin condition: the statement is at most 500 characters' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    FOR v_item IN SELECT * FROM jsonb_array_elements(v_evidence) LOOP
        IF jsonb_typeof(v_item) <> 'object' OR coalesce(v_item ->> 'ref', '') !~ '^[A-Za-z0-9_.:-]{1,160}$'
           OR coalesce(v_item ->> 'sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(v_item -> 'bytes') IS DISTINCT FROM 'number'
           OR coalesce(v_item ->> 'media_type', '') !~ '^[a-z0-9.+-]+/[a-z0-9.+-]+$' OR coalesce(v_item ->> 'kind', '') !~ '^[a-z_]{1,32}$' THEN
            RAISE EXCEPTION 'twin condition: an evidence reference names ref, sha256, bytes, media_type and kind' USING ERRCODE = 'invalid_parameter_value';
        END IF;
    END LOOP;
    v_sha := encode(sha256(convert_to(p_document::text, 'UTF8')), 'hex');

    -- 0031: one submission of (subject, key) at a time — the loser of the race reads the winner's row and replays it
    PERFORM public.twin_h16_lock('condition_key', (ctx.claims ->> 'sub') || '|' || v_key);
    IF public.twin_h16_owner_link_in_force(ctx.asset_uid, ctx.claims ->> 'sub') IS NULL THEN       -- on the clock, now that the lock is held
        RAISE EXCEPTION 'twin condition: the account holds no ownership link in force for this building'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- idempotent replay: the same key with the same content answers the recorded submission; with other content it is refused
    SELECT * INTO v_prev FROM public.condition_submission s WHERE s.subject = ctx.claims ->> 'sub' AND s.idempotency_key = v_key;
    IF FOUND THEN
        IF v_prev.document_sha256 <> v_sha OR v_prev.asset_uid <> ctx.asset_uid THEN
            RAISE EXCEPTION 'twin condition: this idempotency key was used for a different submission' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN jsonb_build_object('submission_uid', v_prev.submission_uid::text, 'replay', true, 'submitted_at', v_prev.submitted_at,
                                  'provenance_uid', v_prev.provenance_uid::text, 'development_data', v_prev.development_data,
                                  'assertions', (SELECT coalesce(jsonb_agg(jsonb_build_object('assertion_uid', x.assertion_uid::text, 'attribute', x.attribute)
                                                                           ORDER BY x.attribute, x.assertion_uid), '[]')
                                                   FROM public.attribute_assertion x WHERE x.provenance_uid = v_prev.provenance_uid));
    END IF;

    -- 0031: two submissions that supersede the same earlier assertion wait for each other — the second one reads it
    -- closed and is refused below ("supersedes only the submitter's own OPEN assertion")
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(p_document -> 'assertions') x WHERE jsonb_typeof(x) = 'object' AND (x ->> 'supersedes') IS NOT NULL) THEN
        PERFORM public.twin_h16_lock('condition_supersede', ctx.asset_uid::text || '|' || (ctx.claims ->> 'sub'));
    END IF;
    v_limits := ARRAY['declared by the property owner; received, unchecked (evidence state: submitted)',
                      'not a professional certification, not a regulatory determination and not a safety guarantee',
                      'professional verification is recorded on inspection records (M13), never on a condition assertion: nothing here is professionally verified'];
    IF ctx.development_data THEN
        v_limits := array_append(v_limits, 'DEVELOPMENT DATA: the building identity is a development identity, not a real-data admission');
    END IF;
    INSERT INTO public.dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                           created_at, producer, origin_summary, manifest)
    VALUES ('owner_condition', v_sub::text, v_sha, 1, clock_timestamp(),
            jsonb_build_object('service', 'weespas', 'path', 'property owner area → twin API'), '{field_observation}',
            jsonb_build_object('contract', 'pe-m12-condition-submission/1', 'kind', 'owner_condition_submission',
                               'development_data', ctx.development_data))
    RETURNING generation_uid INTO v_gen;
    INSERT INTO public.processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters, missing_metadata)
    VALUES (v_gen, 'building_condition', 'field_collection', 'weespas.property_condition', 'pe-m12-condition-submission/1', NULL,
            jsonb_build_object('basis', v_basis), '{config_id}')
    RETURNING run_uid INTO v_run;
    INSERT INTO public.provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                   source_ref, run_uid, run_kind, method, limitations, quality, review_state, access_class)
    VALUES (v_gen, 'building_condition', 'owner_declared', 'field_observation', '{field_observation}', 'owner.property_condition',
            'owner_declared_unverified', v_sub::text, v_run, 'field_collection',
            'declared by the verified owner of the Weespas property; basis: ' || v_basis, v_limits,
            jsonb_build_object('assessment', 'NOT ASSESSED', 'evidence_items', jsonb_array_length(v_evidence), 'basis', v_basis),
            'unreviewed', 'owner')
    RETURNING provenance_uid INTO v_prov;
    INSERT INTO public.condition_submission (submission_uid, asset_uid, subject, role, link_uid, provenance_uid, idempotency_key,
                                             basis, document, document_sha256, evidence, development_data, request_id)
    VALUES (v_sub, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, v_prov, v_key, v_basis, p_document,
            v_sha, v_evidence, ctx.development_data, p_request_id);

    FOR v_item IN SELECT * FROM jsonb_array_elements(p_document -> 'assertions') LOOP
        IF jsonb_typeof(v_item) <> 'object' OR (v_item ->> 'attribute') IS NULL OR (v_item -> 'value') IS NULL
           OR jsonb_typeof(v_item -> 'value') = 'null' OR (v_item ->> 'unit') IS NULL THEN
            RAISE EXCEPTION 'twin condition: an assertion names attribute, value and unit' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO v_voc FROM public.condition_attribute WHERE attribute = v_item ->> 'attribute';
        IF NOT FOUND THEN
            RAISE EXCEPTION 'twin condition: % is not an attribute of the controlled vocabulary', v_item ->> 'attribute' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT v_voc.owner_submittable THEN
            RAISE EXCEPTION 'twin condition: % is recorded from its measurement source, not declared by an owner', v_voc.attribute USING ERRCODE = 'check_violation';
        END IF;
        v_conf := NULL;                                   -- UNKNOWN unless the owner stated one
        IF (v_item -> 'confidence') IS NOT NULL AND jsonb_typeof(v_item -> 'confidence') <> 'null' THEN
            IF jsonb_typeof(v_item -> 'confidence') <> 'number' OR (v_item ->> 'confidence')::double precision NOT BETWEEN 0 AND 1 THEN
                RAISE EXCEPTION 'twin condition: confidence is a number from 0 to 1, or absent (unknown)' USING ERRCODE = 'check_violation';
            END IF;
            v_conf := (v_item ->> 'confidence')::double precision;
        END IF;
        INSERT INTO public.attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, confidence,
                                                evidence_state, valid_from, valid_to)
        VALUES (ctx.asset_uid, v_voc.attribute, v_item -> 'value', v_item ->> 'unit', v_prov, 'field_observation', v_conf, 'submitted',
                (v_item ->> 'valid_from')::timestamptz, (v_item ->> 'valid_to')::timestamptz)
        RETURNING assertion_uid INTO v_new;
        IF (v_item ->> 'supersedes') IS NOT NULL THEN
            v_old := (v_item ->> 'supersedes')::uuid;
            -- only the submitter's own earlier, still open assertion of the same attribute of the same building
            PERFORM 1 FROM public.attribute_assertion o JOIN public.condition_submission s ON s.provenance_uid = o.provenance_uid
              WHERE o.assertion_uid = v_old AND o.asset_uid = ctx.asset_uid AND o.attribute = v_voc.attribute
                AND o.superseded_at IS NULL AND s.subject = ctx.claims ->> 'sub';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'twin condition: an assertion supersedes only the submitter''s own open assertion of the same attribute'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            UPDATE public.attribute_assertion SET superseded_at = clock_timestamp() WHERE assertion_uid = v_old;
        END IF;
        v_out := v_out || jsonb_build_object('assertion_uid', v_new::text, 'attribute', v_voc.attribute,
                                             'supersedes', v_item ->> 'supersedes');
    END LOOP;

    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'condition.submitted', ctx.asset_uid,
            'owner condition submission ' || v_sub::text, p_request_id);
    RAISE LOG 'twin condition submitted: submission_uid=% asset_uid=% subject=% assertions=% request_id=% session_user=%',
        v_sub, ctx.asset_uid, ctx.claims ->> 'sub', jsonb_array_length(v_out), p_request_id, session_user;
    RETURN jsonb_build_object('submission_uid', v_sub::text, 'replay', false, 'provenance_uid', v_prov::text,
                              'development_data', ctx.development_data, 'assertions', v_out);
END
$fn$;

CREATE OR REPLACE FUNCTION twin_bim_record(p_wsp_id text, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx      record;
    v_status text := p_document ->> 'status';
    v_uid    uuid;
    v_cur    public.bim_product%ROWTYPE;
    v_gen    uuid;
    v_run    uuid;
    v_prov   uuid;
    v_limits text[];
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_request_id IS NULL OR p_request_id = '' OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object'
       OR v_status IS NULL OR v_status NOT IN ('accepted', 'rejected', 'quarantined')
       OR coalesce(p_document ->> 'ifc_sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(p_document -> 'ifc_bytes') IS DISTINCT FROM 'number'
       OR coalesce(p_document ->> 'product_uid', '') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       OR coalesce(p_document ->> 'profile', '') = '' OR coalesce(p_document ->> 'converter', '') = ''
       OR coalesce(p_document ->> 'converter_version', '') = ''
       OR jsonb_typeof(p_document -> 'reasons') IS DISTINCT FROM 'array' OR jsonb_typeof(p_document -> 'facts') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'twin bim: the product record is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_uid := (p_document ->> 'product_uid')::uuid;
    -- 0031 (BIM-H01): one writer of a building's product history at a time — the current product read below is the
    -- one the previous writer committed
    PERFORM public.twin_h16_lock('bim', ctx.asset_uid::text);
    IF public.twin_h16_owner_link_in_force(ctx.asset_uid, ctx.claims ->> 'sub') IS NULL THEN       -- on the clock, now that the lock is held
        RAISE EXCEPTION 'twin condition: the account holds no ownership link in force for this building'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF FOUND AND v_status = 'accepted' AND v_cur.status = 'accepted' AND v_cur.ifc_sha256 = p_document ->> 'ifc_sha256'
       AND v_cur.converter = p_document ->> 'converter' AND v_cur.converter_version = p_document ->> 'converter_version'
       AND v_cur.profile = p_document ->> 'profile' THEN
        RETURN jsonb_build_object('product_uid', v_cur.product_uid::text, 'status', 'accepted', 'replay', true,
                                  'storage_key', v_cur.storage_key, 'provenance_uid', v_cur.provenance_uid::text,
                                  'product_manifest_sha256', v_cur.product_manifest_sha256, 'development_data', v_cur.development_data);
    END IF;
    IF v_status = 'accepted' THEN
        IF coalesce(p_document ->> 'product_manifest_sha256', '') !~ '^[0-9a-f]{64}$' OR jsonb_typeof(p_document -> 'product_files') IS DISTINCT FROM 'object'
           OR jsonb_array_length(p_document -> 'reasons') <> 0 THEN
            RAISE EXCEPTION 'twin bim: an accepted product names its validated manifest and files, and no reason' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        v_limits := ARRAY['owner-submitted BIM (IFC) converted to OGC 3D Tiles; the file was checked against the supported profile only — it was not surveyed, not professionally verified, and is not an as-built certification',
                          'the vertical datum of the IFC file is not verified: heights are as declared in the file',
                          'interior detail is owner-controlled (C3): never public'];
        IF jsonb_typeof(p_document -> 'limitations') = 'array' THEN
            v_limits := v_limits || ARRAY(SELECT left(x, 400) FROM jsonb_array_elements_text(p_document -> 'limitations') x LIMIT 20);
        END IF;
        IF ctx.development_data THEN
            v_limits := array_append(v_limits, 'DEVELOPMENT DATA: the building identity is a development identity, not a real-data admission');
        END IF;
        INSERT INTO public.dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                               created_at, producer, origin_summary, manifest)
        VALUES ('owner_bim', v_uid::text, p_document ->> 'product_manifest_sha256', 1, clock_timestamp(),
                jsonb_build_object('service', 'twin', 'tool', p_document ->> 'converter', 'tool_version', p_document ->> 'converter_version'),
                '{external_reference}',
                jsonb_build_object('kind', 'bim_ifc_product', 'profile', p_document ->> 'profile', 'development_data', ctx.development_data))
        RETURNING generation_uid INTO v_gen;
        INSERT INTO public.processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters, missing_metadata)
        VALUES (v_gen, 'building_bim', 'ingest', p_document ->> 'converter', p_document ->> 'converter_version', p_document ->> 'profile',
                jsonb_build_object('output', 'OGC 3D Tiles 1.1'), '{}')
        RETURNING run_uid INTO v_run;
        INSERT INTO public.processing_input (run_uid, input_path, sha256, bytes, role)
        VALUES (v_run, 'owner-ifc-original', p_document ->> 'ifc_sha256', (p_document ->> 'ifc_bytes')::bigint, 'ifc_original');
        INSERT INTO public.provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                       source_ref, run_uid, run_kind, method, limitations, crs, quality, review_state, access_class)
        VALUES (v_gen, 'building_bim', 'bim_3dtiles', 'external_reference', '{external_reference}', 'owner.bim_ifc',
                'owner_submitted_unverified', v_uid::text, v_run, 'ingest',
                'IFC (' || (p_document ->> 'profile') || ') tessellated and converted to OGC 3D Tiles 1.1 by ' || (p_document ->> 'converter')
                    || ' ' || (p_document ->> 'converter_version') || '; output validated by the project 3D Tiles validator',
                v_limits, 'EPSG:4979',
                jsonb_build_object('assessment', 'NOT ASSESSED', 'validator', 'passed', 'height_reference', 'ifc_declared_unverified'),
                'auto_checked', 'owner')
        RETURNING provenance_uid INTO v_prov;
    END IF;
    INSERT INTO public.bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                    profile, converter, converter_version, facts, provenance_uid, product_manifest_sha256, product_files,
                                    storage_key, development_data, request_id)
    VALUES (v_uid, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, v_status, p_document -> 'reasons',
            p_document ->> 'ifc_sha256', (p_document ->> 'ifc_bytes')::bigint, coalesce(p_document ->> 'original_ref', 'not_retained'),
            p_document ->> 'profile', p_document ->> 'converter', p_document ->> 'converter_version', p_document -> 'facts', v_prov,
            CASE WHEN v_status = 'accepted' THEN p_document ->> 'product_manifest_sha256' END,
            CASE WHEN v_status = 'accepted' THEN p_document -> 'product_files' END,
            CASE WHEN v_status = 'accepted' THEN v_uid::text END, ctx.development_data, p_request_id);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'bim.' || v_status, ctx.asset_uid, 'IFC submission ' || v_uid::text, p_request_id);
    RAISE LOG 'twin bim recorded: product_uid=% status=% asset_uid=% subject=% request_id=% session_user=%',
        v_uid, v_status, ctx.asset_uid, ctx.claims ->> 'sub', p_request_id, session_user;
    RETURN jsonb_build_object('product_uid', v_uid::text, 'status', v_status, 'replay', false,
                              'storage_key', CASE WHEN v_status = 'accepted' THEN v_uid::text END,
                              'provenance_uid', v_prov::text, 'development_data', ctx.development_data,
                              'product_manifest_sha256', p_document ->> 'product_manifest_sha256');
END
$fn$;

CREATE OR REPLACE FUNCTION twin_bim_withdraw(p_wsp_id text, p_product uuid, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx   record;
    v_cur public.bim_product%ROWTYPE;
    v_uid uuid := gen_random_uuid();
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' OR p_product IS NULL THEN
        RAISE EXCEPTION 'twin bim: a withdrawal names the product and a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    -- 0031 (BIM-H02): one writer of a building's product history at a time
    PERFORM public.twin_h16_lock('bim', ctx.asset_uid::text);
    IF public.twin_h16_owner_link_in_force(ctx.asset_uid, ctx.claims ->> 'sub') IS NULL THEN       -- on the clock, now that the lock is held
        RAISE EXCEPTION 'twin condition: the account holds no ownership link in force for this building'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    -- the product was withdrawn and nothing happened since: the same withdrawal (a simultaneous call, or a retry)
    IF FOUND AND v_cur.status = 'withdrawn' AND v_cur.supersedes_product_uid = p_product THEN
        RETURN jsonb_build_object('withdrawal_uid', v_cur.product_uid::text, 'withdrawn_product_uid', p_product::text, 'status', 'withdrawn',
                                  'replay', true);
    END IF;
    IF NOT FOUND OR v_cur.status <> 'accepted' OR v_cur.product_uid <> p_product THEN
        RAISE EXCEPTION 'twin bim: only the current accepted product of the building can be withdrawn' USING ERRCODE = 'restrict_violation';
    END IF;
    BEGIN
        INSERT INTO public.bim_product (product_uid, asset_uid, subject, role, link_uid, status, reasons, ifc_sha256, ifc_bytes, original_ref,
                                        profile, converter, converter_version, facts, supersedes_product_uid, development_data, request_id)
        VALUES (v_uid, ctx.asset_uid, ctx.claims ->> 'sub', ctx.claims ->> 'rol', ctx.link_uid, 'withdrawn',
                jsonb_build_array(jsonb_build_object('code', 'bim.withdrawn_by_owner', 'message', left(btrim(p_reason), 300))),
                v_cur.ifc_sha256, v_cur.ifc_bytes, v_cur.original_ref, v_cur.profile, v_cur.converter, v_cur.converter_version, '{}'::jsonb,
                v_cur.product_uid, ctx.development_data, p_request_id);
    EXCEPTION WHEN unique_violation THEN
        -- the backstop (ux_bim_product_one_withdrawal) spoke: the product has its withdrawal — answer that one
        SELECT b.product_uid INTO v_uid FROM public.bim_product b
         WHERE b.asset_uid = ctx.asset_uid AND b.status = 'withdrawn' AND b.supersedes_product_uid = p_product
         ORDER BY b.recorded_at, b.product_uid LIMIT 1;
        IF v_uid IS NULL THEN
            RAISE;
        END IF;
        RETURN jsonb_build_object('withdrawal_uid', v_uid::text, 'withdrawn_product_uid', p_product::text, 'status', 'withdrawn',
                                  'replay', true);
    END;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'bim.withdrawn', ctx.asset_uid, 'withdrawal of ' || v_cur.product_uid::text, p_request_id);
    RETURN jsonb_build_object('withdrawal_uid', v_uid::text, 'withdrawn_product_uid', v_cur.product_uid::text, 'status', 'withdrawn',
                              'replay', false);
END
$fn$;

-- =====================================================================================================================
-- 5. M13 — professional verification (bodies of 0029 + the locks, the re-read under them, the replay)
-- =====================================================================================================================
-- (b) A designated reviewer decides on a credential. p_document: {decision, method, reason, reverify_by?, if_latest_review?}
CREATE OR REPLACE FUNCTION twin_professional_credential_review(p_credential uuid, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_m13_session();
    cr     public.professional_credential%ROWTYPE;
    v_last public.professional_credential_review%ROWTYPE;
    v_uid  uuid;
    v_rev  date;
    v_if   text := p_document ->> 'if_latest_review';
BEGIN
    -- 0031 lock 1: the reviewer's designation cannot be withdrawn while this decision is being recorded
    PERFORM public.twin_h16_lock('designation', c ->> 'sub');
    IF NOT public.twin_is_credential_reviewer(c) THEN
        RAISE EXCEPTION 'twin professional: only a designated credential reviewer decides on a credential' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_credential IS NULL OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object' OR p_request_id IS NULL OR p_request_id = ''
       OR (v_if IS NOT NULL AND v_if <> 'none' AND v_if !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') THEN
        RAISE EXCEPTION 'twin professional: the review is not valid' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO cr FROM public.professional_credential x WHERE x.credential_uid = p_credential;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin professional: no such credential' USING ERRCODE = 'no_data_found';
    END IF;
    BEGIN
        v_rev := nullif(p_document ->> 'reverify_by', '')::date;
    EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
        RAISE EXCEPTION 'twin professional: reverify_by is a date (YYYY-MM-DD)' USING ERRCODE = 'invalid_parameter_value';
    END;
    -- 0031 lock 3: the reviews of a credential are a sequence; an attestation or a submission that relies on the
    -- credential waits for this decision, and this decision for it
    PERFORM public.twin_h16_lock('credential', cr.credential_uid::text);
    SELECT * INTO v_last FROM public.professional_credential_review x WHERE x.credential_uid = cr.credential_uid
     ORDER BY x.recorded_at DESC, x.review_uid DESC LIMIT 1;
    -- the latest review, repeated by its reviewer (a simultaneous call, or a retry): that review
    IF v_last.review_uid IS NOT NULL AND v_last.reviewer_subject = c ->> 'sub' AND v_last.decision = p_document ->> 'decision'
       AND v_last.method = p_document ->> 'method' AND v_last.reason = coalesce(p_document ->> 'reason', '')
       AND v_last.reverify_by IS NOT DISTINCT FROM v_rev THEN
        RETURN jsonb_build_object('review_uid', v_last.review_uid::text, 'credential_uid', cr.credential_uid::text, 'decision', v_last.decision,
                                  'in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL, 'replay', true);
    END IF;
    -- a decision that states what it was made on is refused when another decision was recorded since
    IF v_if IS NOT NULL AND coalesce(v_last.review_uid::text, 'none') <> v_if THEN
        RAISE EXCEPTION 'twin professional: another decision on this credential was recorded since the one this decision was made on'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF p_document ->> 'decision' = 'verified' THEN
        IF cr.subject = c ->> 'sub' THEN                 -- (0029's trigger says the same at the insert; said here first)
            RAISE EXCEPTION 'twin professional: a credential is never verified by its own holder' USING ERRCODE = 'insufficient_privilege';
        END IF;
        -- M13-H14: a verification by document review rests on this reviewer's audited read of the document
        IF p_document ->> 'method' = 'document_review' AND NOT EXISTS (
            SELECT 1 FROM public.evidence_file f
              JOIN public.restricted_access_audit a
                ON a.subject = c ->> 'sub' AND a.action = 'evidence.file.read.credential_reviewer'
               AND a.reason LIKE 'credential_document ' || f.file_uid::text || ': %'
               AND a.at > clock_timestamp() - public.twin_credential_document_read_window() AND a.at < clock_timestamp()
             WHERE f.credential_uid = cr.credential_uid AND f.category = 'credential_document') THEN
            RAISE EXCEPTION 'twin professional: open the credential document before verifying it by document review — no read of it by this reviewer in the last 60 minutes is recorded'
                USING ERRCODE = 'restrict_violation';
        END IF;
        -- 0031 lock 4: one registration is verified for one account — two credentials of the same registration wait
        PERFORM public.twin_h16_lock('registration', lower(cr.body) || '|' || lower(cr.registration_number));
        IF EXISTS (
            SELECT 1 FROM public.professional_credential o
             WHERE o.subject <> cr.subject AND lower(o.body) = lower(cr.body) AND lower(o.registration_number) = lower(cr.registration_number)
               AND public.twin_credential_in_force(o.credential_uid) IS NOT NULL) THEN
            RAISE EXCEPTION 'twin professional: this registration is already verified for another account' USING ERRCODE = 'unique_violation';
        END IF;
    END IF;
    INSERT INTO public.professional_credential_review (credential_uid, decision, method, reviewer_subject, reviewer_role, reason,
                                                       reverify_by, development_data, request_id)
    VALUES (cr.credential_uid, p_document ->> 'decision', p_document ->> 'method', c ->> 'sub', c ->> 'rol',
            coalesce(p_document ->> 'reason', ''), v_rev, cr.development_data, p_request_id)
    RETURNING review_uid INTO v_uid;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'professional.credential.' || (p_document ->> 'decision'), NULL,
            'credential ' || cr.credential_uid::text || ' (' || (p_document ->> 'method') || '): ' || left(btrim(p_document ->> 'reason'), 200), p_request_id);
    RETURN jsonb_build_object('review_uid', v_uid::text, 'credential_uid', cr.credential_uid::text, 'decision', p_document ->> 'decision',
                              'in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL, 'replay', false);
END
$fn$;

-- (c) The building owner (ownership link in force) assigns a professional — named by their credential — or withdraws.
CREATE OR REPLACE FUNCTION twin_inspection_assign(p_wsp_id text, p_document jsonb, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_m13_session();
    b      record;
    v_link uuid;
    cr     public.professional_credential%ROWTYPE;
    v_last public.inspection_assignment%ROWTYPE;
    v_uid  uuid;
    v_act  text := p_document ->> 'action';
    v_until timestamptz;
BEGIN
    SELECT * INTO b FROM public.twin_m13_building(p_wsp_id);
    v_link := public.twin_property_owner_link_in_force(b.asset_uid, c ->> 'sub');
    IF v_link IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF b.development_data AND NOT coalesce(p_allow_development, false) THEN
        RAISE EXCEPTION 'twin inspection: a development identity is refused in production' USING ERRCODE = 'restrict_violation';
    END IF;
    IF p_document IS NULL OR jsonb_typeof(p_document) <> 'object' OR v_act IS NULL OR v_act NOT IN ('assign', 'withdraw')
       OR coalesce(p_document ->> 'credential_uid', '') !~ '^[0-9a-f-]{36}$' OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin inspection: the assignment is not valid (action assign | withdraw, credential_uid, scope, valid_until)'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO cr FROM public.professional_credential x WHERE x.credential_uid = (p_document ->> 'credential_uid')::uuid;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin inspection: no professional holds this credential reference' USING ERRCODE = 'no_data_found';
    END IF;
    IF v_act = 'assign' THEN
        BEGIN
            v_until := (p_document ->> 'valid_until')::timestamptz;
        EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
            RAISE EXCEPTION 'twin inspection: valid_until is a timestamp' USING ERRCODE = 'invalid_parameter_value';
        END;
    END IF;
    -- 0031 lock 2: the assignment rows of a building are a sequence; a submission or an attestation that relies on an
    -- assignment waits for this change, and this change for it
    PERFORM public.twin_h16_lock('m13_asset', b.asset_uid::text);
    v_link := public.twin_h16_owner_link_in_force(b.asset_uid, c ->> 'sub');                      -- on the clock, now that the lock is held
    IF v_link IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO v_last FROM public.inspection_assignment x WHERE x.asset_uid = b.asset_uid AND x.professional_subject = cr.subject
     ORDER BY x.recorded_at DESC, x.assignment_uid DESC LIMIT 1;
    IF v_act = 'assign' THEN
        IF v_until IS NULL OR v_until <= clock_timestamp() THEN
            RAISE EXCEPTION 'twin inspection: an assignment is time-boxed: valid_until is required and in the future' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        -- the latest row, repeated (a simultaneous call, or a retry): that assignment
        IF v_last.assignment_uid IS NOT NULL AND v_last.action = 'assign' AND v_last.credential_uid = cr.credential_uid
           AND v_last.valid_until = v_until AND v_last.scope = coalesce(btrim(p_document ->> 'scope'), '')
           AND v_last.assigned_by_subject = c ->> 'sub' THEN
            RETURN jsonb_build_object('assignment_uid', v_last.assignment_uid::text, 'action', v_act, 'valid_until', v_last.valid_until,
                                      'credential_uid', cr.credential_uid::text, 'credential_in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL,
                                      'development_data', b.development_data, 'replay', true);
        END IF;
    ELSIF v_last.assignment_uid IS NOT NULL AND v_last.action = 'withdraw' THEN
        -- already withdrawn and nothing happened since: that withdrawal
        RETURN jsonb_build_object('assignment_uid', v_last.assignment_uid::text, 'action', v_act, 'valid_until', NULL,
                                  'credential_uid', cr.credential_uid::text, 'credential_in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL,
                                  'development_data', b.development_data, 'replay', true);
    ELSIF public.twin_h16_assignment_in_force(b.asset_uid, cr.subject) IS NULL THEN
        RAISE EXCEPTION 'twin inspection: no assignment of this professional is in force' USING ERRCODE = 'no_data_found';
    END IF;
    INSERT INTO public.inspection_assignment (asset_uid, professional_subject, credential_uid, action, valid_until, scope,
                                              assigned_by_subject, assigned_by_role, basis, link_uid, development_data, request_id)
    VALUES (b.asset_uid, cr.subject, cr.credential_uid, v_act, v_until, coalesce(btrim(p_document ->> 'scope'), ''),
            c ->> 'sub', c ->> 'rol', 'owner_link', v_link, b.development_data, p_request_id)
    RETURNING assignment_uid INTO v_uid;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'inspection.assignment.' || v_act, b.asset_uid, 'professional credential ' || cr.credential_uid::text, p_request_id);
    RETURN jsonb_build_object('assignment_uid', v_uid::text, 'action', v_act, 'valid_until', v_until,
                              'credential_uid', cr.credential_uid::text, 'credential_in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL,
                              'development_data', b.development_data, 'replay', false);
END
$fn$;

-- (d) An assigned professional with a verified credential submits an inspection with its evidence files.
CREATE OR REPLACE FUNCTION twin_inspection_submit(p_wsp_id text, p_document jsonb, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_m13_session();
    b      record;
    v_asg  uuid;
    v_rev  uuid;
    v_cred uuid;
    v_uid  uuid;
    v_key  text := p_document ->> 'idempotency_key';
    v_sha  text;
    v_sha_full text;
    v_prev public.inspection_record%ROWTYPE;
    f      jsonb;
    v_out  jsonb;
BEGIN
    SELECT * INTO b FROM public.twin_m13_building(p_wsp_id);
    v_asg := public.twin_assignment_in_force(b.asset_uid, c ->> 'sub');
    IF v_asg IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF b.development_data AND NOT coalesce(p_allow_development, false) THEN
        RAISE EXCEPTION 'twin inspection: a development identity is refused in production' USING ERRCODE = 'restrict_violation';
    END IF;
    IF p_document IS NULL OR jsonb_typeof(p_document) <> 'object' OR p_request_id IS NULL OR p_request_id = ''
       OR coalesce(p_document ->> 'inspection_uid', '') !~ '^[0-9a-f-]{36}$' OR coalesce(p_document ->> 'credential_uid', '') !~ '^[0-9a-f-]{36}$'
       OR coalesce(p_document ->> 'inspected_on', '') = '' OR coalesce(p_document ->> 'method', '') = ''
       OR coalesce(p_document ->> 'findings', '') = '' OR coalesce(p_document ->> 'scope', '') = ''
       OR v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.:-]{8,100}$'
       OR jsonb_typeof(p_document -> 'files') IS DISTINCT FROM 'array' OR jsonb_array_length(p_document -> 'files') NOT BETWEEN 1 AND 10 THEN
        RAISE EXCEPTION 'twin inspection: the inspection is not valid (inspection_uid, idempotency_key, credential_uid, inspected_on, method, findings, scope and 1 to 10 evidence files)'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    FOR f IN SELECT * FROM jsonb_array_elements(p_document -> 'files') LOOP
        IF NOT public.twin_m13_file_valid(f) OR f ->> 'category' NOT IN ('site_photo', 'inspection_report', 'measurement_record') THEN
            RAISE EXCEPTION 'twin inspection: an evidence file names file_uid, category (site_photo | inspection_report | measurement_record), sha256, bytes, media_type and storage_key'
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
    END LOOP;
    v_cred := (p_document ->> 'credential_uid')::uuid;
    -- 0031 locks 2, 3, 5 (in that order): the assignment and the credential this submission relies on cannot change
    -- while it is recorded; one submission of (inspector, key) at a time
    PERFORM public.twin_h16_lock('m13_asset', b.asset_uid::text);
    PERFORM public.twin_h16_lock('credential', v_cred::text);
    PERFORM public.twin_h16_lock('inspection_key', (c ->> 'sub') || '|' || v_key);
    v_asg := public.twin_h16_assignment_in_force(b.asset_uid, c ->> 'sub');          -- on the clock, now that the lock is held
    IF v_asg IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- the content: the document without the identifiers the API issues per request (a retry carries new ones)
    v_sha := encode(sha256(convert_to(((p_document - 'inspection_uid') || jsonb_build_object('files',
                 (SELECT jsonb_agg(x.f - 'file_uid' - 'storage_key' ORDER BY x.n) FROM jsonb_array_elements(p_document -> 'files') WITH ORDINALITY x(f, n))))::text,
                 'UTF8')), 'hex');
    v_sha_full := encode(sha256(convert_to(p_document::text, 'UTF8')), 'hex');     -- what a row recorded before 0031 carries
    SELECT * INTO v_prev FROM public.inspection_record r WHERE r.inspector_subject = c ->> 'sub' AND r.idempotency_key = v_key;
    IF FOUND THEN
        IF v_prev.document_sha256 NOT IN (v_sha, v_sha_full) OR v_prev.asset_uid <> b.asset_uid THEN
            RAISE EXCEPTION 'twin inspection: this idempotency key was used for a different inspection' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN jsonb_build_object('inspection_uid', v_prev.inspection_uid::text, 'replay', true, 'state', 'submitted',
                                  'development_data', v_prev.development_data,
                                  'files', (SELECT coalesce(jsonb_agg(jsonb_build_object('file_uid', e.file_uid::text, 'category', e.category, 'sha256', e.sha256,
                                                                                         'location_check', e.location_check, 'gps_distance_m', e.gps_distance_m)
                                                                      ORDER BY e.file_uid), '[]')
                                              FROM public.evidence_file e WHERE e.inspection_uid = v_prev.inspection_uid));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.professional_credential x WHERE x.credential_uid = v_cred AND x.subject = c ->> 'sub')
       OR NOT EXISTS (SELECT 1 FROM public.inspection_assignment s WHERE s.assignment_uid = v_asg AND s.credential_uid = v_cred) THEN
        RAISE EXCEPTION 'twin inspection: the credential reference is not the one the inspector was assigned on' USING ERRCODE = 'insufficient_privilege';
    END IF;
    v_rev := public.twin_credential_in_force(v_cred);
    IF v_rev IS NULL THEN
        RAISE EXCEPTION 'twin inspection: the inspector''s credential is not verified, or it lapsed (expired, due for re-verification, suspended or revoked)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    v_uid := (p_document ->> 'inspection_uid')::uuid;
    BEGIN
        INSERT INTO public.inspection_record (inspection_uid, asset_uid, wsp_id, inspector_subject, inspector_role, credential_uid,
                                              credential_review_uid, assignment_uid, inspected_on, method, findings, scope,
                                              idempotency_key, document_sha256, development_data, request_id)
        VALUES (v_uid, b.asset_uid, p_wsp_id, c ->> 'sub', c ->> 'rol', v_cred, v_rev, v_asg, (p_document ->> 'inspected_on')::date,
                p_document ->> 'method', coalesce(p_document ->> 'findings', ''), coalesce(btrim(p_document ->> 'scope'), ''),
                v_key, v_sha, b.development_data, p_request_id);
    EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
        RAISE EXCEPTION 'twin inspection: inspected_on is a date (YYYY-MM-DD)' USING ERRCODE = 'invalid_parameter_value';
    END;
    INSERT INTO public.inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, credential_uid,
                                         credential_review_uid, assignment_uid, request_id)
    VALUES (v_uid, 'submitted', c ->> 'sub', c ->> 'rol', 'inspector', 'submitted by the assigned professional', v_cred, v_rev, v_asg, p_request_id);
    FOR f IN SELECT * FROM jsonb_array_elements(p_document -> 'files') LOOP
        INSERT INTO public.evidence_file (file_uid, inspection_uid, category, data_class, sha256, bytes, media_type, storage_key,
                                          gps, gps_source, location_check, uploaded_by, development_data, request_id)
        VALUES ((f ->> 'file_uid')::uuid, v_uid, f ->> 'category', public.twin_evidence_category_class(f ->> 'category'), f ->> 'sha256',
                (f ->> 'bytes')::bigint, f ->> 'media_type', f ->> 'storage_key',
                CASE WHEN jsonb_typeof(f -> 'gps') = 'object'
                     THEN ST_SetSRID(ST_MakePoint((f -> 'gps' ->> 'lon')::double precision, (f -> 'gps' ->> 'lat')::double precision), 4326) END,
                CASE WHEN jsonb_typeof(f -> 'gps') = 'object' THEN 'exif' ELSE 'none' END,
                'no_gps', c ->> 'sub', b.development_data, p_request_id);
    END LOOP;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'inspection.submitted', b.asset_uid, 'inspection ' || v_uid::text, p_request_id);
    SELECT coalesce(jsonb_agg(jsonb_build_object('file_uid', e.file_uid::text, 'category', e.category, 'sha256', e.sha256,
                                                 'location_check', e.location_check, 'gps_distance_m', e.gps_distance_m)
                              ORDER BY e.file_uid), '[]') INTO v_out
      FROM public.evidence_file e WHERE e.inspection_uid = v_uid;
    RETURN jsonb_build_object('inspection_uid', v_uid::text, 'replay', false, 'state', 'submitted', 'files', v_out,
                              'development_data', b.development_data);
END
$fn$;

-- (e) A change of evidence state (06 §6.2). p_to: under_review | professionally_verified | rejected | contested
CREATE OR REPLACE FUNCTION twin_inspection_transition(p_inspection uuid, p_to text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c       jsonb := public.twin_m13_session();
    rec     public.inspection_record%ROWTYPE;
    v_last  public.inspection_event%ROWTYPE;
    v_from  text;
    v_asg   uuid;
    v_cred  uuid;
    v_rev   uuid;
    v_cap   text;
    v_flags integer;
    reviewer boolean;
BEGIN
    -- 0031: the arguments first — an invalid call is answered the same for an inspection that exists and one that does not
    IF p_to IS NULL OR p_to NOT IN ('under_review', 'professionally_verified', 'rejected', 'contested')
       OR p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin inspection: a transition names its target state and a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO rec FROM public.inspection_record r WHERE r.inspection_uid = p_inspection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- 0031 locks 1, 2, 3, 6 (in that order): the designation, the assignment and the credential this transition relies
    -- on cannot change while it is recorded; the events of an inspection are a sequence
    IF (c ->> 'rol') = ANY (ARRAY['staff', 'admin']) THEN
        PERFORM public.twin_h16_lock('designation', c ->> 'sub');
    END IF;
    PERFORM public.twin_h16_lock('m13_asset', rec.asset_uid::text);
    v_asg := public.twin_h16_assignment_in_force(rec.asset_uid, c ->> 'sub');
    IF v_asg IS NOT NULL THEN                             -- the credential the owner assigned the professional on
        SELECT s.credential_uid INTO v_cred FROM public.inspection_assignment s WHERE s.assignment_uid = v_asg;
        PERFORM public.twin_h16_lock('credential', v_cred::text);
        v_rev := public.twin_credential_in_force(v_cred);
    END IF;
    PERFORM public.twin_h16_lock('inspection', p_inspection::text);
    SELECT * INTO v_last FROM public.inspection_event e WHERE e.inspection_uid = p_inspection
     ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1;
    v_from := v_last.state;
    reviewer := public.twin_is_credential_reviewer(c);
    -- who is acting, in which capacity
    IF p_to = 'professionally_verified' THEN
        -- 0031: an account with no assignment to the building gets the ONE answer of "no such record / not yours" (the
        -- sentence below told a stranger that the inspection exists); the assigned professional is told what is missing
        IF v_asg IS NOT NULL AND v_rev IS NULL THEN
            RAISE EXCEPTION 'twin inspection: professionally_verified needs a credential verified by a reviewer and in force, and an assignment to this building in force'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF v_asg IS NOT NULL THEN
            v_cap := CASE WHEN rec.inspector_subject = c ->> 'sub' THEN 'inspector' ELSE 'assigned_professional' END;
        END IF;
    ELSIF p_to = 'contested' THEN
        IF public.twin_property_owner_link_in_force(rec.asset_uid, c ->> 'sub') IS NOT NULL THEN
            v_cap := 'owner';
        ELSIF v_asg IS NOT NULL AND v_rev IS NOT NULL THEN
            v_cap := CASE WHEN rec.inspector_subject = c ->> 'sub' THEN 'inspector' ELSE 'assigned_professional' END;
        END IF;
    ELSE                                                  -- under_review, rejected
        IF reviewer THEN
            v_cap := 'credential_reviewer';
        ELSIF v_asg IS NOT NULL AND v_rev IS NOT NULL THEN
            v_cap := CASE WHEN rec.inspector_subject = c ->> 'sub' THEN 'inspector' ELSE 'assigned_professional' END;
        END IF;
    END IF;
    IF v_cap IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- the latest event, repeated by its actor with its reason (a simultaneous call, or a retry): that event
    IF v_last.state = p_to AND v_last.actor_subject = c ->> 'sub' AND v_last.reason = btrim(p_reason) THEN
        RETURN jsonb_build_object('inspection_uid', p_inspection::text,
                                  'from', (SELECT e.state FROM public.inspection_event e WHERE e.inspection_uid = p_inspection
                                              AND e.event_uid <> v_last.event_uid ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1),
                                  'state', p_to, 'actor_capacity', v_last.actor_capacity, 'location_flags', v_last.location_flags,
                                  'replay', true);
    END IF;
    IF NOT ((v_from IN ('submitted', 'contested') AND p_to = 'under_review')
            OR (v_from = 'under_review' AND p_to IN ('professionally_verified', 'rejected'))
            OR (v_from = 'submitted' AND p_to = 'rejected')
            OR (v_from = 'professionally_verified' AND p_to = 'contested')) THEN
        RAISE EXCEPTION 'twin inspection: % → % is not a transition of the evidence states (06 §6.2)', v_from, p_to USING ERRCODE = 'check_violation';
    END IF;
    SELECT count(*) INTO v_flags FROM public.evidence_file f WHERE f.inspection_uid = p_inspection AND f.location_check LIKE 'flagged%';
    INSERT INTO public.inspection_event (inspection_uid, state, actor_subject, actor_role, actor_capacity, reason, credential_uid,
                                         credential_review_uid, assignment_uid, location_flags, request_id)
    VALUES (p_inspection, p_to, c ->> 'sub', c ->> 'rol', v_cap, btrim(p_reason),
            CASE WHEN v_cap IN ('inspector', 'assigned_professional') THEN v_cred END,
            CASE WHEN v_cap IN ('inspector', 'assigned_professional') THEN v_rev END,
            CASE WHEN v_cap IN ('inspector', 'assigned_professional') THEN v_asg END, v_flags, p_request_id);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'inspection.state.' || p_to, rec.asset_uid, 'inspection ' || p_inspection::text || ': ' || left(btrim(p_reason), 200), p_request_id);
    RETURN jsonb_build_object('inspection_uid', p_inspection::text, 'from', v_from, 'state', p_to, 'actor_capacity', v_cap,
                              'location_flags', v_flags, 'replay', false);
END
$fn$;

-- =====================================================================================================================
-- 6. The two reads (bodies of 0029; each with ONE change — see SECOND PASS in the header)
-- =====================================================================================================================
CREATE OR REPLACE FUNCTION twin_inspection_read(p_wsp_id text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c     jsonb := public.twin_m13_session();
    b     record;
    v_cap text;
    v_out jsonb;
    v_asg jsonb;
BEGIN
    SELECT * INTO b FROM public.twin_m13_building(p_wsp_id);
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin inspection: a read states its reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_cap := CASE WHEN public.twin_property_owner_link_in_force(b.asset_uid, c ->> 'sub') IS NOT NULL THEN 'owner'
                  WHEN public.twin_assignment_in_force(b.asset_uid, c ->> 'sub') IS NOT NULL THEN 'assigned_professional'
                  WHEN public.twin_is_credential_reviewer(c) THEN 'credential_reviewer' END;
    IF v_cap IS NULL THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object(
               'inspection_uid', r.inspection_uid::text, 'wsp_id', r.wsp_id,
               -- 0031: another professional's account id is not an assigned professional's to read
               'inspector_subject', CASE WHEN v_cap <> 'assigned_professional' OR r.inspector_subject = c ->> 'sub' THEN r.inspector_subject END,
               'inspector_is_caller', r.inspector_subject = c ->> 'sub',
               'credential_uid', r.credential_uid::text, 'credential', jsonb_build_object('profession', cr.profession, 'body', cr.body,
                   'registration_number', cr.registration_number, 'expires_on', cr.expires_on, 'verified_at', rv.recorded_at,
                   'verification_method', rv.method, 'reverify_by', rv.reverify_by,
                   'in_force_now', public.twin_credential_in_force(r.credential_uid) IS NOT NULL),
               'inspected_on', r.inspected_on, 'method', r.method, 'findings', r.findings, 'scope', r.scope,
               'submitted_at', r.submitted_at, 'development_data', r.development_data,
               'state', (SELECT e.state FROM public.inspection_event e WHERE e.inspection_uid = r.inspection_uid ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1),
               'history', (SELECT jsonb_agg(jsonb_build_object('state', e.state, 'actor_capacity', e.actor_capacity, 'reason', e.reason,
                                                              'at', e.recorded_at, 'location_flags', e.location_flags,
                                                              'credential_review_uid', e.credential_review_uid::text) ORDER BY e.recorded_at, e.event_uid)
                             FROM public.inspection_event e WHERE e.inspection_uid = r.inspection_uid),
               'files', (SELECT jsonb_agg(jsonb_build_object('file_uid', f.file_uid::text, 'category', f.category, 'data_class', f.data_class,
                                                            'sha256', f.sha256, 'bytes', f.bytes, 'media_type', f.media_type,
                                                            'gps_source', f.gps_source, 'gps_distance_m', round(f.gps_distance_m::numeric, 1),
                                                            'location_check', f.location_check, 'uploaded_at', f.uploaded_at) ORDER BY f.uploaded_at, f.file_uid)
                           FROM public.evidence_file f WHERE f.inspection_uid = r.inspection_uid))
             ORDER BY r.submitted_at DESC, r.inspection_uid), '[]') INTO v_out
      FROM public.inspection_record r
      JOIN public.professional_credential cr ON cr.credential_uid = r.credential_uid
      JOIN public.professional_credential_review rv ON rv.review_uid = r.credential_review_uid
     WHERE r.asset_uid = b.asset_uid;
    IF v_cap = 'owner' THEN
        SELECT coalesce(jsonb_agg(jsonb_build_object('assignment_uid', s.assignment_uid::text, 'professional_subject', s.professional_subject,
                   'credential_uid', s.credential_uid::text, 'valid_until', s.valid_until, 'scope', s.scope,
                   'in_force', public.twin_assignment_in_force(b.asset_uid, s.professional_subject) = s.assignment_uid,
                   'credential_in_force', public.twin_credential_in_force(s.credential_uid) IS NOT NULL) ORDER BY s.recorded_at DESC), '[]')
          INTO v_asg
          FROM public.inspection_assignment s
         WHERE s.asset_uid = b.asset_uid AND s.action = 'assign'
           AND s.assignment_uid = (SELECT y.assignment_uid FROM public.inspection_assignment y WHERE y.asset_uid = s.asset_uid
                                     AND y.professional_subject = s.professional_subject ORDER BY y.recorded_at DESC, y.assignment_uid DESC LIMIT 1);
    END IF;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'inspection.read.' || v_cap, b.asset_uid, btrim(p_reason), p_request_id);
    RETURN jsonb_build_object('capacity', v_cap, 'development_data', b.development_data, 'inspections', v_out, 'assignments', v_asg,
                              'gps_tolerance_m', public.twin_inspection_gps_tolerance_m());
END
$fn$;

CREATE OR REPLACE FUNCTION twin_professional_read(p_section text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c     jsonb := public.twin_m13_session();
    v_out jsonb;
BEGIN
    IF p_section IS NULL OR p_section NOT IN ('mine', 'review_queue') OR p_reason IS NULL OR length(btrim(p_reason)) < 3
       OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin professional: section mine | review_queue and a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_section = 'review_queue' AND NOT public.twin_is_credential_reviewer(c) THEN
        RAISE EXCEPTION 'twin professional: only a designated credential reviewer reads the queue' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object(
               'credential_uid', x.credential_uid::text, 'subject', x.subject, 'profession', x.profession, 'body', x.body,
               'registration_number', x.registration_number, 'expires_on', x.expires_on, 'recorded_at', x.recorded_at,
               'development_data', x.development_data,
               'in_force', public.twin_credential_in_force(x.credential_uid) IS NOT NULL,
               'latest_review', (SELECT jsonb_build_object('review_uid', r.review_uid::text, 'decision', r.decision, 'method', r.method, 'reason', r.reason,
                                                          'reverify_by', r.reverify_by, 'at', r.recorded_at)
                                   FROM public.professional_credential_review r WHERE r.credential_uid = x.credential_uid
                                  ORDER BY r.recorded_at DESC, r.review_uid DESC LIMIT 1),
               'documents', (SELECT jsonb_agg(jsonb_build_object('file_uid', f.file_uid::text, 'sha256', f.sha256, 'bytes', f.bytes,
                                                                'media_type', f.media_type))
                               FROM public.evidence_file f WHERE f.credential_uid = x.credential_uid)) ORDER BY x.recorded_at DESC), '[]')
      INTO v_out
      FROM public.professional_credential x
     WHERE (p_section = 'mine' AND x.subject = c ->> 'sub')
        OR (p_section = 'review_queue' AND x.subject <> c ->> 'sub'
            AND coalesce((SELECT r.decision FROM public.professional_credential_review r WHERE r.credential_uid = x.credential_uid
                           ORDER BY r.recorded_at DESC, r.review_uid DESC LIMIT 1), 'pending') IN ('pending', 'verified', 'suspended')
            AND x.expires_on >= current_date);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'professional.read.' || p_section, NULL, btrim(p_reason), p_request_id);
    IF p_section = 'review_queue' THEN
        RETURN jsonb_build_object('section', p_section, 'credentials', v_out);
    END IF;
    RETURN jsonb_build_object('section', p_section, 'credentials', v_out,
        'assignments', (SELECT coalesce(jsonb_agg(jsonb_build_object('assignment_uid', s.assignment_uid::text, 'wsp_id', a.wsp_id,
                                                                     'valid_until', s.valid_until, 'scope', s.scope,
                                                                     'credential_uid', s.credential_uid::text) ORDER BY s.valid_until), '[]')
                          FROM public.inspection_assignment s JOIN public.asset a ON a.asset_uid = s.asset_uid
                         WHERE s.professional_subject = c ->> 'sub' AND public.twin_assignment_in_force(s.asset_uid, s.professional_subject) = s.assignment_uid),
        'inspections', (SELECT coalesce(jsonb_agg(jsonb_build_object('inspection_uid', r.inspection_uid::text, 'wsp_id', r.wsp_id,
                                                                     'inspected_on', r.inspected_on, 'submitted_at', r.submitted_at,
                                                                     'state', (SELECT e.state FROM public.inspection_event e WHERE e.inspection_uid = r.inspection_uid
                                                                                ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1))
                                                  ORDER BY r.submitted_at DESC), '[]')
                          FROM public.inspection_record r WHERE r.inspector_subject = c ->> 'sub'));
END
$fn$;
