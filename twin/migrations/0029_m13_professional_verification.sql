-- twin 0029 — M13 Field Intelligence and Professional Verification: credential records, inspector assignments, the
-- inspection evidence workflow (2026-12-21). Forward-only and ADDITIVE; 0001–0028 and their checksums are untouched.
-- Added: six tables, helper functions, eight SECURITY DEFINER functions, BEFORE INSERT triggers on
-- the new tables and on attribute_assertion / observation_review / provenance, EXECUTE grants. ONE existing object
-- changes, by widening only: the CHECK of twin_operator_designation.capability gains the value 'credential_review' (no
-- row changes; every value that was valid stays valid).
--
-- Design: docs/insar-city-digital-twin/m13/core-evidence-inventory.md; 05 §6.9 (inspection evidence quality); 06 §2
-- (C2 / C3 / C5), §3 (assigned professional: verified credential + active assignment, time-boxed), §4 (audit), §6.1
-- (credential record, periodic re-verification, automatic suspension on lapse), §6.2 (evidence states).
--
-- THE FOUR 05 §6.9 REQUIREMENTS, AS THE DATABASE ENFORCES THEM (whoever writes)
--   1 required-field completeness  inspection_record: asset (asset_uid + wsp_id, cross-checked), inspector (the verified
--                                  subject), credential ref (credential_uid + the verification in force), date, method,
--                                  findings — NOT NULL + CHECK; evidence files: a DEFERRED constraint trigger refuses
--                                  to commit an inspection without at least one evidence file.
--   2 evidence integrity           evidence_file.sha256 NOT NULL CHECK (64 hex), bytes > 0, uploaded_at stamped. The API
--                                  computes the hash from the bytes it received (never a client value) before storing.
--   3 credential before verified   inspection_event 'professionally_verified' must name the credential verification it
--                                  relies on: the LATEST review of the actor's own credential, decision 'verified',
--                                  recorded before the event, not due for re-verification, the credential not expired,
--                                  the verifier not the professional; and an assignment of the actor to the building in
--                                  force, made on that same credential (another credential of the same person does not
--                                  stand in for a suspended or lapsed one). A trigger checks it on every insert. attribute_assertion, observation_review
--                                  and provenance can no longer be written 'professionally_verified' at all (except a
--                                  simulated record, which is never genuine): professional verification is recorded on
--                                  inspections only.
--   4 location consistency         evidence_file: the photo's GPS position (read from the file by the API) is compared by
--                                  THIS database with the building's current geometry (PostGIS, geography distance);
--                                  location_check / gps_distance_m are computed by a trigger, never taken from the caller:
--                                  within_tolerance (≤ 100 m), flagged_beyond_tolerance, flagged_no_asset_geometry,
--                                  no_gps (no position in the file: nothing to compare — 05 §6.9 "if present").
--
-- WHO MAY DO WHAT (the verified session of 0021 is WHO; no argument is an identity)
--   any signed-in account         records its OWN credential claim with its document (credential_document, C2).
--   designated credential reviewer (session role staff / admin AND an Owner designation 'credential_review' in force —
--                                 the table is migration-only and EMPTY here: nobody is designated)
--                                 verifies / rejects / suspends / revokes a credential (never its own), reads the queue
--                                 and the credential documents, moves an inspection under review or rejects it, reads
--                                 C5 evidence, and C3 photos only as an audited break-glass read with a reason.
--   building owner                (an M12 ownership link in force) assigns a credentialed professional to the building
--                                 for a time box and withdraws it; reads the building's inspections and every file;
--                                 contests a verified inspection.
--   assigned professional         (assignment in force + credential VERIFIED and in force) submits an inspection with its
--                                 evidence, reads the building's inspections and files while the assignment lasts,
--                                 attests an inspection under review as professionally_verified.
--   anyone else                   nothing; one answer for "no such record" and "not yours".
-- Every write and every read of C2 / C3 / C5 writes restricted_access_audit in the same transaction (06 §4).
--
-- WHAT IS NOT HERE. No check against a professional body's register: verification is a HUMAN reviewer action recorded
-- with its method (document review / a manual look-up of the public register), never automatic. An automated registry
-- check is an external integration (R-04, DS-PRO-005; NOT VERIFIED as an API source) and stays open. The Weespas
-- `professional` role is not consulted: it is admin-granted without credential evidence and is not in the session
-- assertion (the role there is user / agent / staff / admin) — the verified credential is the evidence instead.
-- Requires 0021 (verified session) and 0028 (ownership links). Run as <prefix>twin_owner.

DO $check$
BEGIN
    IF to_regprocedure('pe_auth.version()') IS NULL OR pe_auth.version() <> 1 THEN
        RAISE EXCEPTION 'twin 0029: the database assertion verifier (schema pe_auth, version 1) is not installed — provision the role model first (python -m PE.ops.db provision --service twin)';
    END IF;
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0029: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    IF to_regprocedure('public.twin_property_owner_link_in_force(uuid, text)') IS NULL THEN
        RAISE EXCEPTION 'twin 0029: migration 0028 is required';
    END IF;
END
$check$;

-- =====================================================================================================================
-- 1. The reviewer capability, the tolerance, the evidence categories
-- =====================================================================================================================
ALTER TABLE twin_operator_designation DROP CONSTRAINT twin_operator_designation_capability_check;
ALTER TABLE twin_operator_designation ADD CONSTRAINT twin_operator_designation_capability_check
    CHECK (capability IN ('identity_review', 'data_contribution', 'credential_review'));

-- 05 §6.9: photo GPS within 100 m of the asset, otherwise flagged
CREATE FUNCTION twin_inspection_gps_tolerance_m() RETURNS double precision LANGUAGE sql IMMUTABLE AS $$ SELECT 100.0::double precision $$;

-- The category of an evidence file and its data class (06 §2). Reference data in code: the access rules below use it.
CREATE FUNCTION twin_evidence_category_class(p_category text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE p_category WHEN 'credential_document' THEN 'C2' WHEN 'site_photo' THEN 'C3'
                           WHEN 'inspection_report' THEN 'C5' WHEN 'measurement_record' THEN 'C5' END
$$;

-- =====================================================================================================================
-- 2. Tables (written ONLY by the SECURITY DEFINER functions of §4; append-only; no runtime credential reads them)
-- =====================================================================================================================
CREATE TABLE professional_credential (
    credential_uid      uuid PRIMARY KEY,
    subject             text NOT NULL CHECK (subject ~ '^[[:graph:]]{1,200}$'),     -- the professional's Weespas subject
    role                text NOT NULL CHECK (role <> ''),
    profession          text NOT NULL CHECK (profession IN ('civil_engineer', 'structural_engineer', 'geotechnical_engineer',
                                                            'architect', 'quantity_surveyor', 'building_surveyor', 'other')),
    body                text NOT NULL CHECK (length(btrim(body)) BETWEEN 3 AND 200),  -- e.g. "Engineers Board of Kenya"
    registration_number text NOT NULL CHECK (registration_number ~ '^[A-Za-z0-9/ ._-]{2,60}$'),
    expires_on          date NOT NULL,
    development_data    boolean NOT NULL,
    request_id          text NOT NULL,
    recorded_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by         text NOT NULL DEFAULT session_user
);
CREATE INDEX ix_professional_credential_subject ON professional_credential (subject, recorded_at);
COMMENT ON TABLE professional_credential IS
    'M13: a professional''s claim of a registration with a professional body (06 §6.1). A claim until a designated reviewer verifies it (professional_credential_review).';

CREATE TABLE professional_credential_review (
    review_uid       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    credential_uid   uuid NOT NULL REFERENCES professional_credential,
    decision         text NOT NULL CHECK (decision IN ('verified', 'rejected', 'suspended', 'revoked')),
    method           text NOT NULL CHECK (method IN ('document_review', 'manual_register_lookup')),   -- a person did it
    reviewer_subject text NOT NULL CHECK (reviewer_subject ~ '^[[:graph:]]{1,200}$'),
    reviewer_role    text NOT NULL CHECK (reviewer_role IN ('staff', 'admin')),
    reason           text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500),
    reverify_by      date,                                                      -- periodic re-verification (06 §6.1)
    development_data boolean NOT NULL,
    request_id       text NOT NULL,
    recorded_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by      text NOT NULL DEFAULT session_user,
    CHECK ((decision = 'verified') = (reverify_by IS NOT NULL))
);
CREATE INDEX ix_professional_credential_review ON professional_credential_review (credential_uid, recorded_at DESC);
COMMENT ON TABLE professional_credential_review IS
    'M13: every reviewer decision on a credential. The latest row decides. verified = a designated reviewer checked it by hand (method), never the professional, never automatic.';

CREATE TABLE inspection_assignment (
    assignment_uid       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_uid            uuid NOT NULL REFERENCES asset,
    professional_subject text NOT NULL CHECK (professional_subject ~ '^[[:graph:]]{1,200}$'),
    credential_uid       uuid NOT NULL REFERENCES professional_credential,
    action               text NOT NULL CHECK (action IN ('assign', 'withdraw')),
    valid_from           timestamptz NOT NULL DEFAULT clock_timestamp(),
    valid_until          timestamptz,
    scope                text NOT NULL CHECK (length(btrim(scope)) BETWEEN 3 AND 500),
    assigned_by_subject  text NOT NULL CHECK (assigned_by_subject ~ '^[[:graph:]]{1,200}$'),
    assigned_by_role     text NOT NULL CHECK (assigned_by_role <> ''),
    basis                text NOT NULL CHECK (basis = 'owner_link'),            -- an institution's agreement: not built
    link_uid             uuid NOT NULL REFERENCES property_owner_link,
    development_data     boolean NOT NULL,
    request_id           text NOT NULL,
    recorded_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((action = 'assign') = (valid_until IS NOT NULL)),
    CHECK (valid_until IS NULL OR valid_until > valid_from),
    CHECK (assigned_by_subject <> professional_subject)
);
CREATE INDEX ix_inspection_assignment ON inspection_assignment (asset_uid, professional_subject, recorded_at DESC);
COMMENT ON TABLE inspection_assignment IS
    'M13: the building owner assigns a credentialed professional to a building for a time box (06 §3). The latest row per (building, professional) decides.';

CREATE TABLE inspection_record (
    inspection_uid        uuid PRIMARY KEY,
    asset_uid             uuid NOT NULL REFERENCES asset,
    wsp_id                text NOT NULL CHECK (wsp_id ~ '^wsp:building:[0-9A-HJKMNP-TV-Z]{26}$'),
    inspector_subject     text NOT NULL CHECK (inspector_subject ~ '^[[:graph:]]{1,200}$'),
    inspector_role        text NOT NULL CHECK (inspector_role <> ''),
    credential_uid        uuid NOT NULL REFERENCES professional_credential,
    credential_review_uid uuid NOT NULL REFERENCES professional_credential_review,
    assignment_uid        uuid NOT NULL REFERENCES inspection_assignment,
    inspected_on          date NOT NULL CHECK (inspected_on >= DATE '2000-01-01'),
    method                text NOT NULL CHECK (method IN ('visual_external', 'visual_internal', 'non_destructive_testing',
                                                          'measured_survey', 'document_review')),
    findings              text NOT NULL CHECK (length(btrim(findings)) BETWEEN 10 AND 5000),
    scope                 text NOT NULL CHECK (length(btrim(scope)) BETWEEN 3 AND 500),
    idempotency_key       text NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9_.:-]{8,100}$'),
    document_sha256       text NOT NULL CHECK (document_sha256 ~ '^[0-9a-f]{64}$'),
    development_data      boolean NOT NULL,
    request_id            text NOT NULL,
    submitted_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    recorded_by           text NOT NULL DEFAULT session_user,
    UNIQUE (inspector_subject, idempotency_key)
);
CREATE INDEX ix_inspection_record_asset ON inspection_record (asset_uid, submitted_at);
COMMENT ON TABLE inspection_record IS
    'M13: an inspection of a building by an assigned, credential-verified professional (05 §6.9 required fields). Its state is the latest inspection_event; its files are evidence_file rows.';

CREATE TABLE evidence_file (
    file_uid        uuid PRIMARY KEY,
    inspection_uid  uuid REFERENCES inspection_record,
    credential_uid  uuid REFERENCES professional_credential,
    category        text NOT NULL CHECK (category IN ('credential_document', 'site_photo', 'inspection_report', 'measurement_record')),
    data_class      text NOT NULL CHECK (data_class IN ('C2', 'C3', 'C5')),
    sha256          text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),            -- computed from the bytes at upload
    bytes           bigint NOT NULL CHECK (bytes > 0),
    media_type      text NOT NULL CHECK (media_type IN ('image/jpeg', 'image/png', 'application/pdf', 'text/csv')),
    storage_key     text NOT NULL UNIQUE CHECK (storage_key ~ '^[0-9a-f-]{36}$'),  -- where the object store keeps it
    gps             geometry(Point, 4326) CHECK (gps IS NULL OR (ST_X(gps) BETWEEN -180 AND 180 AND ST_Y(gps) BETWEEN -90 AND 90)),
    gps_source      text NOT NULL CHECK (gps_source IN ('exif', 'none')),
    gps_distance_m  double precision CHECK (gps_distance_m >= 0),
    location_check  text NOT NULL CHECK (location_check IN ('within_tolerance', 'flagged_beyond_tolerance',
                                                            'flagged_no_asset_geometry', 'no_gps', 'not_applicable')),
    uploaded_by     text NOT NULL CHECK (uploaded_by ~ '^[[:graph:]]{1,200}$'),
    development_data boolean NOT NULL,
    request_id      text NOT NULL,
    uploaded_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((inspection_uid IS NULL) <> (credential_uid IS NULL)),
    CHECK ((category = 'credential_document') = (credential_uid IS NOT NULL)),
    CHECK (data_class = twin_evidence_category_class(category)),
    CHECK ((gps IS NULL) = (gps_source = 'none')),
    CHECK (category <> 'site_photo' OR media_type IN ('image/jpeg', 'image/png')),
    CHECK (category <> 'inspection_report' OR media_type = 'application/pdf'),
    CHECK (category <> 'measurement_record' OR media_type IN ('text/csv', 'application/pdf')),
    CHECK (category <> 'credential_document' OR media_type IN ('application/pdf', 'image/jpeg', 'image/png'))
);
CREATE INDEX ix_evidence_file_inspection ON evidence_file (inspection_uid) WHERE inspection_uid IS NOT NULL;
CREATE INDEX ix_evidence_file_credential ON evidence_file (credential_uid) WHERE credential_uid IS NOT NULL;
COMMENT ON TABLE evidence_file IS
    'M13: every evidence file — its category and data class, the SHA-256 recorded at upload, where the object store keeps it, and for an inspection file the location check against the building computed by the database.';

CREATE TABLE inspection_event (
    event_uid             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    inspection_uid        uuid NOT NULL REFERENCES inspection_record,
    state                 text NOT NULL CHECK (state IN ('submitted', 'under_review', 'professionally_verified', 'contested', 'rejected')),
    actor_subject         text NOT NULL CHECK (actor_subject ~ '^[[:graph:]]{1,200}$'),
    actor_role            text NOT NULL CHECK (actor_role <> ''),
    actor_capacity        text NOT NULL CHECK (actor_capacity IN ('inspector', 'assigned_professional', 'credential_reviewer', 'owner')),
    reason                text NOT NULL CHECK (length(btrim(reason)) BETWEEN 3 AND 500),
    credential_uid        uuid REFERENCES professional_credential,
    credential_review_uid uuid REFERENCES professional_credential_review,
    assignment_uid        uuid REFERENCES inspection_assignment,
    location_flags        integer NOT NULL DEFAULT 0 CHECK (location_flags >= 0),
    request_id            text NOT NULL,
    recorded_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (state <> 'professionally_verified'
           OR (credential_uid IS NOT NULL AND credential_review_uid IS NOT NULL AND assignment_uid IS NOT NULL
               AND actor_capacity IN ('inspector', 'assigned_professional')))
);
CREATE INDEX ix_inspection_event ON inspection_event (inspection_uid, recorded_at DESC);
COMMENT ON TABLE inspection_event IS
    'M13: the evidence-state history of an inspection (06 §6.2). The latest row is the state; nothing is edited.';

CREATE TRIGGER trg_professional_credential_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON professional_credential
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_professional_credential_review_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON professional_credential_review
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_inspection_assignment_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON inspection_assignment
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_inspection_record_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON inspection_record
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_evidence_file_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON evidence_file
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();
CREATE TRIGGER trg_inspection_event_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON inspection_event
    FOR EACH STATEMENT EXECUTE FUNCTION twin_append_only();

-- =====================================================================================================================
-- 3. Rules every writer is bound by (triggers)
-- =====================================================================================================================
-- the verification in force of a credential (latest review 'verified', not due, credential not expired) — or NULL
CREATE FUNCTION twin_credential_in_force(p_credential uuid) RETURNS uuid LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT r.review_uid
      FROM public.professional_credential c
      JOIN LATERAL (SELECT x.* FROM public.professional_credential_review x WHERE x.credential_uid = c.credential_uid
                     ORDER BY x.recorded_at DESC, x.review_uid DESC LIMIT 1) r ON true
     WHERE c.credential_uid = p_credential AND r.decision = 'verified'
       AND r.reverify_by >= current_date AND c.expires_on >= current_date
$$;
REVOKE ALL ON FUNCTION twin_credential_in_force(uuid) FROM PUBLIC;

-- the assignment of (building, professional) in force now — or NULL
CREATE FUNCTION twin_assignment_in_force(p_asset uuid, p_subject text) RETURNS uuid LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT CASE WHEN l.action = 'assign' AND l.valid_from <= statement_timestamp() AND l.valid_until > statement_timestamp()
                THEN l.assignment_uid END
      FROM (SELECT x.* FROM public.inspection_assignment x WHERE x.asset_uid = p_asset AND x.professional_subject = p_subject
             ORDER BY x.recorded_at DESC, x.assignment_uid DESC LIMIT 1) l
$$;
REVOKE ALL ON FUNCTION twin_assignment_in_force(uuid, text) FROM PUBLIC;

-- a credential review: never by the professional; a verification states when it must be re-verified (not after expiry)
CREATE FUNCTION twin_credential_review_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    c public.professional_credential%ROWTYPE;
BEGIN
    SELECT * INTO c FROM public.professional_credential WHERE credential_uid = NEW.credential_uid;
    IF NEW.reviewer_subject = c.subject THEN
        RAISE EXCEPTION 'twin professional: a credential is never verified by its own holder' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.decision = 'verified' AND (NEW.reverify_by <= current_date OR NEW.reverify_by > c.expires_on OR c.expires_on < current_date) THEN
        RAISE EXCEPTION 'twin professional: a verification needs a re-verification date after today and not after the credential expiry (%)', c.expires_on
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_professional_credential_review_check BEFORE INSERT ON professional_credential_review
    FOR EACH ROW EXECUTE FUNCTION twin_credential_review_check();

-- 05 §6.9 (1): an inspection is never committed without evidence files (deferred to the end of the transaction). A
-- deferred trigger fires at COMMIT as the session's role, which reads none of these tables: the check runs with the
-- owner's rights (SECURITY DEFINER, search_path pinned, EXECUTE revoked from PUBLIC — only the trigger calls it).
CREATE FUNCTION twin_inspection_files_required() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.evidence_file f WHERE f.inspection_uid = NEW.inspection_uid) THEN
        RAISE EXCEPTION 'twin inspection: an inspection carries at least one evidence file (05 §6.9 required fields)'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.inspection_event e WHERE e.inspection_uid = NEW.inspection_uid AND e.state = 'submitted') THEN
        RAISE EXCEPTION 'twin inspection: an inspection starts as submitted' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION twin_inspection_files_required() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER trg_inspection_record_files_required AFTER INSERT ON inspection_record
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION twin_inspection_files_required();

-- 05 §6.9 (1): the record is consistent — the wsp_id is the asset's, the credential and the assignment are the
-- inspector's, the assignment is for this building
CREATE FUNCTION twin_inspection_record_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.asset a WHERE a.asset_uid = NEW.asset_uid AND a.wsp_id = NEW.wsp_id AND a.kind = 'building') THEN
        RAISE EXCEPTION 'twin inspection: wsp_id is not the identifier of the inspected building' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.professional_credential c WHERE c.credential_uid = NEW.credential_uid AND c.subject = NEW.inspector_subject)
       OR NOT EXISTS (SELECT 1 FROM public.professional_credential_review r WHERE r.review_uid = NEW.credential_review_uid
                         AND r.credential_uid = NEW.credential_uid AND r.decision = 'verified')
       OR NOT EXISTS (SELECT 1 FROM public.inspection_assignment s WHERE s.assignment_uid = NEW.assignment_uid AND s.action = 'assign'
                         AND s.asset_uid = NEW.asset_uid AND s.professional_subject = NEW.inspector_subject
                         AND s.credential_uid = NEW.credential_uid) THEN
        RAISE EXCEPTION 'twin inspection: the credential, its verification and the assignment must be the inspector''s, for this building'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.inspected_on > current_date THEN
        RAISE EXCEPTION 'twin inspection: the inspection date has not happened yet' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_inspection_record_check BEFORE INSERT ON inspection_record
    FOR EACH ROW EXECUTE FUNCTION twin_inspection_record_check();

-- 05 §6.9 (4): the location check is computed HERE, against the building's current geometry — never taken from a caller
CREATE FUNCTION twin_evidence_file_location() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    d double precision;
BEGIN
    NEW.uploaded_at := clock_timestamp();
    IF NEW.inspection_uid IS NULL THEN
        NEW.gps := NULL; NEW.gps_source := 'none'; NEW.gps_distance_m := NULL; NEW.location_check := 'not_applicable';
        RETURN NEW;
    END IF;
    IF NEW.gps IS NULL THEN
        NEW.gps_distance_m := NULL; NEW.location_check := 'no_gps';
        RETURN NEW;
    END IF;
    SELECT min(ST_Distance(v.geom::geography, NEW.gps::geography)) INTO d
      FROM public.inspection_record r JOIN public.asset_geometry_version v ON v.asset_uid = r.asset_uid
     WHERE r.inspection_uid = NEW.inspection_uid AND v.superseded_at IS NULL;
    NEW.gps_distance_m := d;
    NEW.location_check := CASE WHEN d IS NULL THEN 'flagged_no_asset_geometry'
                               WHEN d <= public.twin_inspection_gps_tolerance_m() THEN 'within_tolerance'
                               ELSE 'flagged_beyond_tolerance' END;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_evidence_file_location BEFORE INSERT ON evidence_file
    FOR EACH ROW EXECUTE FUNCTION twin_evidence_file_location();

-- 05 §6.9 (3): 'professionally_verified' only on a verification of the actor's own credential that is in force, recorded
-- BEFORE this event, by someone else, and with an assignment of the actor to the building in force
CREATE FUNCTION twin_inspection_event_check() RETURNS trigger LANGUAGE plpgsql AS $$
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
    IF public.twin_assignment_in_force(rec.asset_uid, NEW.actor_subject) IS DISTINCT FROM NEW.assignment_uid
       OR NOT EXISTS (SELECT 1 FROM public.inspection_assignment s WHERE s.assignment_uid = NEW.assignment_uid
                         AND s.credential_uid = NEW.credential_uid) THEN
        RAISE EXCEPTION 'twin inspection: professionally_verified needs an assignment of the attesting professional to this building in force'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_inspection_event_check BEFORE INSERT ON inspection_event
    FOR EACH ROW EXECUTE FUNCTION twin_inspection_event_check();

-- 05 §6.9 (3) everywhere else: no assertion, observation review or provenance declares professional verification. A
-- simulated record is exempt (it is never genuine — every surface says so); professional verification is an inspection.
CREATE FUNCTION twin_professional_verification_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    simulated boolean;
BEGIN
    IF TG_TABLE_NAME = 'attribute_assertion' THEN
        IF NEW.evidence_state <> 'professionally_verified' THEN RETURN NEW; END IF;
        simulated := NEW.origin_class = 'simulated';
    ELSIF TG_TABLE_NAME = 'provenance' THEN
        IF NEW.review_state <> 'professionally_verified' THEN RETURN NEW; END IF;
        simulated := NEW.origin_class = 'simulated';
    ELSE                                                  -- observation_review
        IF NEW.state <> 'professionally_verified' THEN RETURN NEW; END IF;
        simulated := EXISTS (SELECT 1 FROM public.observation o WHERE o.observation_uid = NEW.observation_uid AND o.origin_class = 'simulated');
    END IF;
    IF NOT simulated THEN
        RAISE EXCEPTION 'twin %: professional verification is recorded on an inspection by a credential-verified, assigned professional (twin 0029) — a record cannot declare it', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_attribute_assertion_professional_guard BEFORE INSERT ON attribute_assertion
    FOR EACH ROW EXECUTE FUNCTION twin_professional_verification_guard();
CREATE TRIGGER trg_observation_review_professional_guard BEFORE INSERT ON observation_review
    FOR EACH ROW EXECUTE FUNCTION twin_professional_verification_guard();
CREATE TRIGGER trg_provenance_professional_guard BEFORE INSERT ON provenance
    FOR EACH ROW EXECUTE FUNCTION twin_professional_verification_guard();

-- =====================================================================================================================
-- 4. The audited paths (SECURITY DEFINER, owner rights, search_path pinned, EXECUTE for the review credential only)
-- =====================================================================================================================
-- the verified caller, or an exception (invoker: called from the definer functions)
CREATE FUNCTION twin_m13_session() RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    c jsonb := public.twin_verified_session();
BEGIN
    IF c IS NULL THEN
        RAISE EXCEPTION 'twin professional: no verified session (the caller presented no valid database assertion)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN c;
END $$;
REVOKE ALL ON FUNCTION twin_m13_session() FROM PUBLIC;

-- is the verified caller a designated credential reviewer (staff / admin + an Owner designation in force)?
CREATE FUNCTION twin_is_credential_reviewer(c jsonb) RETURNS boolean LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT (c ->> 'rol') = ANY (ARRAY['staff', 'admin']) AND public.twin_designation_in_force(c ->> 'sub', 'credential_review')
$$;
REVOKE ALL ON FUNCTION twin_is_credential_reviewer(jsonb) FROM PUBLIC;

-- the building (active, kind building) of a wsp_id, or an exception; whether it is a development identity
CREATE FUNCTION twin_m13_building(p_wsp_id text, OUT asset_uid uuid, OUT development_data boolean)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, public, pg_temp AS $fn$
DECLARE
    a public.asset%ROWTYPE;
BEGIN
    IF p_wsp_id IS NULL OR p_wsp_id !~ '^wsp:building:[0-9A-HJKMNP-TV-Z]{26}$' THEN
        RAISE EXCEPTION 'twin inspection: not the permanent identifier of a building' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO a FROM public.asset s WHERE s.wsp_id = p_wsp_id AND s.kind = 'building';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    asset_uid := a.asset_uid;
    development_data := a.origin_class = 'simulated' OR NOT EXISTS (
        SELECT 1 FROM public.v_identity_admission ad WHERE ad.asset_uid = a.asset_uid AND ad.evidence_class = 'real_data');
END
$fn$;
REVOKE ALL ON FUNCTION twin_m13_building(text) FROM PUBLIC;

-- validate one file record of a document: {file_uid, category, sha256, bytes, media_type, storage_key, gps?: {lon, lat}}
CREATE FUNCTION twin_m13_file_valid(f jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_typeof(f) = 'object'
       AND coalesce(f ->> 'file_uid', '') ~ '^[0-9a-f-]{36}$' AND coalesce(f ->> 'storage_key', '') ~ '^[0-9a-f-]{36}$'
       AND coalesce(f ->> 'sha256', '') ~ '^[0-9a-f]{64}$' AND jsonb_typeof(f -> 'bytes') = 'number'
       AND coalesce(f ->> 'media_type', '') <> '' AND coalesce(f ->> 'category', '') <> ''
       AND (f -> 'gps' IS NULL OR jsonb_typeof(f -> 'gps') = 'null'
            OR (jsonb_typeof(f -> 'gps' -> 'lon') = 'number' AND jsonb_typeof(f -> 'gps' -> 'lat') = 'number'))
$$;

-- (a) A professional records their own credential claim with its document.
--   p_document: {credential_uid, profession, body, registration_number, expires_on, file: {...}}
CREATE FUNCTION twin_professional_credential_submit(p_document jsonb, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c     jsonb := public.twin_m13_session();
    v_uid uuid;
    f     jsonb := p_document -> 'file';
BEGIN
    IF p_document IS NULL OR jsonb_typeof(p_document) <> 'object' OR p_request_id IS NULL OR p_request_id = '' OR p_allow_development IS NULL
       OR coalesce(p_document ->> 'credential_uid', '') !~ '^[0-9a-f-]{36}$' OR NOT public.twin_m13_file_valid(f)
       OR f ->> 'category' <> 'credential_document'
       OR coalesce(p_document ->> 'profession', '') = '' OR coalesce(p_document ->> 'body', '') = ''
       OR coalesce(p_document ->> 'registration_number', '') = '' OR coalesce(p_document ->> 'expires_on', '') = '' THEN
        RAISE EXCEPTION 'twin professional: the credential record is not valid (credential_uid, profession, body, registration_number, expires_on and one credential document)'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    v_uid := (p_document ->> 'credential_uid')::uuid;
    BEGIN
        INSERT INTO public.professional_credential (credential_uid, subject, role, profession, body, registration_number, expires_on,
                                                    development_data, request_id)
        VALUES (v_uid, c ->> 'sub', c ->> 'rol', p_document ->> 'profession', btrim(p_document ->> 'body'),
                btrim(p_document ->> 'registration_number'), (p_document ->> 'expires_on')::date, p_allow_development, p_request_id);
    EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
        RAISE EXCEPTION 'twin professional: expires_on is a date (YYYY-MM-DD)' USING ERRCODE = 'invalid_parameter_value';
    END;
    IF (p_document ->> 'expires_on')::date < current_date THEN
        RAISE EXCEPTION 'twin professional: the credential has expired' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO public.evidence_file (file_uid, credential_uid, category, data_class, sha256, bytes, media_type, storage_key,
                                      gps_source, location_check, uploaded_by, development_data, request_id)
    VALUES ((f ->> 'file_uid')::uuid, v_uid, 'credential_document', 'C2', f ->> 'sha256', (f ->> 'bytes')::bigint, f ->> 'media_type',
            f ->> 'storage_key', 'none', 'not_applicable', c ->> 'sub', p_allow_development, p_request_id);
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'professional.credential.submitted', NULL, 'credential claim ' || v_uid::text, p_request_id);
    RETURN jsonb_build_object('credential_uid', v_uid::text, 'status', 'pending_verification', 'development_data', p_allow_development);
END
$fn$;

-- (b) A designated reviewer decides on a credential. p_document: {decision, method, reason, reverify_by?}
CREATE FUNCTION twin_professional_credential_review(p_credential uuid, p_document jsonb, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c     jsonb := public.twin_m13_session();
    cr    public.professional_credential%ROWTYPE;
    v_uid uuid;
    v_rev date;
BEGIN
    IF NOT public.twin_is_credential_reviewer(c) THEN
        RAISE EXCEPTION 'twin professional: only a designated credential reviewer decides on a credential' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_credential IS NULL OR p_document IS NULL OR jsonb_typeof(p_document) <> 'object' OR p_request_id IS NULL OR p_request_id = '' THEN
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
    IF p_document ->> 'decision' = 'verified' AND EXISTS (
        SELECT 1 FROM public.professional_credential o
         WHERE o.subject <> cr.subject AND lower(o.body) = lower(cr.body) AND lower(o.registration_number) = lower(cr.registration_number)
           AND public.twin_credential_in_force(o.credential_uid) IS NOT NULL) THEN
        RAISE EXCEPTION 'twin professional: this registration is already verified for another account' USING ERRCODE = 'unique_violation';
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
                              'in_force', public.twin_credential_in_force(cr.credential_uid) IS NOT NULL);
END
$fn$;

-- (c) The building owner (ownership link in force) assigns a professional — named by their credential — or withdraws.
--   p_document: {action: assign|withdraw, credential_uid, valid_until?, scope}
CREATE FUNCTION twin_inspection_assign(p_wsp_id text, p_document jsonb, p_allow_development boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c      jsonb := public.twin_m13_session();
    b      record;
    v_link uuid;
    cr     public.professional_credential%ROWTYPE;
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
        IF v_until IS NULL OR v_until <= clock_timestamp() THEN
            RAISE EXCEPTION 'twin inspection: an assignment is time-boxed: valid_until is required and in the future' USING ERRCODE = 'invalid_parameter_value';
        END IF;
    ELSIF public.twin_assignment_in_force(b.asset_uid, cr.subject) IS NULL THEN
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
                              'development_data', b.development_data);
END
$fn$;

-- (d) An assigned professional with a verified credential submits an inspection with its evidence files.
--   p_document: {inspection_uid, idempotency_key, credential_uid, inspected_on, method, findings, scope, files: [...]}
CREATE FUNCTION twin_inspection_submit(p_wsp_id text, p_document jsonb, p_allow_development boolean, p_request_id text)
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
    v_sha := encode(sha256(convert_to(p_document::text, 'UTF8')), 'hex');
    SELECT * INTO v_prev FROM public.inspection_record r WHERE r.inspector_subject = c ->> 'sub' AND r.idempotency_key = v_key;
    IF FOUND THEN
        IF v_prev.document_sha256 <> v_sha THEN
            RAISE EXCEPTION 'twin inspection: this idempotency key was used for a different inspection' USING ERRCODE = 'unique_violation';
        END IF;
        RETURN jsonb_build_object('inspection_uid', v_prev.inspection_uid::text, 'replay', true, 'state', 'submitted',
                                  'development_data', v_prev.development_data);
    END IF;
    v_cred := (p_document ->> 'credential_uid')::uuid;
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
CREATE FUNCTION twin_inspection_transition(p_inspection uuid, p_to text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c       jsonb := public.twin_m13_session();
    rec     public.inspection_record%ROWTYPE;
    v_from  text;
    v_asg   uuid;
    v_cred  uuid;
    v_rev   uuid;
    v_cap   text;
    v_flags integer;
    reviewer boolean;
BEGIN
    SELECT * INTO rec FROM public.inspection_record r WHERE r.inspection_uid = p_inspection;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin inspection: these records are not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_to IS NULL OR p_to NOT IN ('under_review', 'professionally_verified', 'rejected', 'contested')
       OR p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin inspection: a transition names its target state and a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT e.state INTO v_from FROM public.inspection_event e WHERE e.inspection_uid = p_inspection
     ORDER BY e.recorded_at DESC, e.event_uid DESC LIMIT 1;
    reviewer := public.twin_is_credential_reviewer(c);
    v_asg := public.twin_assignment_in_force(rec.asset_uid, c ->> 'sub');
    IF v_asg IS NOT NULL THEN                             -- the credential the owner assigned the professional on
        SELECT s.credential_uid INTO v_cred FROM public.inspection_assignment s WHERE s.assignment_uid = v_asg;
        v_rev := public.twin_credential_in_force(v_cred);
    END IF;
    -- who is acting, in which capacity
    IF p_to = 'professionally_verified' THEN
        IF v_asg IS NULL OR v_rev IS NULL THEN
            RAISE EXCEPTION 'twin inspection: professionally_verified needs a credential verified by a reviewer and in force, and an assignment to this building in force'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        v_cap := CASE WHEN rec.inspector_subject = c ->> 'sub' THEN 'inspector' ELSE 'assigned_professional' END;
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
                              'location_flags', v_flags);
END
$fn$;

-- (f) The inspections of a building, for its owner, an assigned professional or a designated reviewer (audited).
CREATE FUNCTION twin_inspection_read(p_wsp_id text, p_reason text, p_request_id text)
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
               'inspection_uid', r.inspection_uid::text, 'wsp_id', r.wsp_id, 'inspector_subject', r.inspector_subject,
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

-- (g) Access to ONE evidence file's bytes, per category (06 §2, §3). Returns where the object store keeps it and the
-- SHA-256 the API must find there. C2 credential document: its holder, a designated reviewer. C3 photo: the owner, an
-- assigned professional; a reviewer only as a break-glass read with a reason. C5 report / measurement: the owner, an
-- assigned professional, a reviewer. Everyone else: refused (one answer).
CREATE FUNCTION twin_evidence_file_access(p_file uuid, p_reason text, p_break_glass boolean, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    c     jsonb := public.twin_m13_session();
    f     public.evidence_file%ROWTYPE;
    v_asset uuid;
    v_cap text;
    reviewer boolean;
BEGIN
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin evidence: a read states its reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO f FROM public.evidence_file x WHERE x.file_uid = p_file;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'twin evidence: this file is not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    reviewer := public.twin_is_credential_reviewer(c);
    IF f.category = 'credential_document' THEN
        v_cap := CASE WHEN EXISTS (SELECT 1 FROM public.professional_credential x WHERE x.credential_uid = f.credential_uid AND x.subject = c ->> 'sub')
                      THEN 'holder' WHEN reviewer THEN 'credential_reviewer' END;
    ELSE
        SELECT r.asset_uid INTO v_asset FROM public.inspection_record r WHERE r.inspection_uid = f.inspection_uid;
        v_cap := CASE WHEN public.twin_property_owner_link_in_force(v_asset, c ->> 'sub') IS NOT NULL THEN 'owner'
                      WHEN public.twin_assignment_in_force(v_asset, c ->> 'sub') IS NOT NULL THEN 'assigned_professional'
                      WHEN reviewer AND f.data_class = 'C5' THEN 'credential_reviewer'
                      WHEN reviewer AND f.data_class = 'C3' AND coalesce(p_break_glass, false) AND length(btrim(p_reason)) >= 10 THEN 'break_glass' END;
    END IF;
    IF v_cap IS NULL THEN
        RAISE EXCEPTION 'twin evidence: this file is not available to this account' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (c ->> 'sub', c ->> 'rol', 'evidence.file.read.' || v_cap, v_asset,
            f.category || ' ' || f.file_uid::text || ': ' || left(btrim(p_reason), 200), p_request_id);
    RETURN jsonb_build_object('file_uid', f.file_uid::text, 'category', f.category, 'data_class', f.data_class, 'sha256', f.sha256,
                              'bytes', f.bytes, 'media_type', f.media_type, 'storage_key', f.storage_key, 'capacity', v_cap,
                              'development_data', f.development_data);
END
$fn$;

-- (h) What a professional sees of their own records (section 'mine') and the reviewer's queue (section 'review_queue').
CREATE FUNCTION twin_professional_read(p_section text, p_reason text, p_request_id text)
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
               'latest_review', (SELECT jsonb_build_object('decision', r.decision, 'method', r.method, 'reason', r.reason,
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

REVOKE ALL ON FUNCTION twin_professional_credential_submit(jsonb, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_professional_credential_review(uuid, jsonb, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_inspection_assign(text, jsonb, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_inspection_submit(text, jsonb, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_inspection_transition(uuid, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_inspection_read(text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_evidence_file_access(uuid, text, boolean, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION twin_professional_read(text, text, text) FROM PUBLIC;
DO $grant$
DECLARE
    reviewer text := left(current_user, length(current_user) - length('twin_owner')) || 'twin_reviewer';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = reviewer) THEN
        RAISE EXCEPTION 'twin 0029: role % must exist (provision the role model first)', reviewer;
    END IF;
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_professional_credential_submit(jsonb, boolean, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_professional_credential_review(uuid, jsonb, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_inspection_assign(text, jsonb, boolean, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_inspection_submit(text, jsonb, boolean, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_inspection_transition(uuid, text, text, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_inspection_read(text, text, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_evidence_file_access(uuid, text, boolean, text) TO %I', reviewer);
    EXECUTE format('GRANT EXECUTE ON FUNCTION public.twin_professional_read(text, text, text) TO %I', reviewer);
END
$grant$;
