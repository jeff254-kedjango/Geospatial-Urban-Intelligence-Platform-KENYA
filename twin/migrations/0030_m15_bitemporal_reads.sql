-- 0030 — M15: the 4D twin. Bi-temporal reads ("what did we believe at known_at about valid_at") over the tables that
-- already carry both times, the current-value view redefined ON those reads (one rule, not two), the coverage of a
-- layer as believed at an instant, and the precedence tier of an owner's unverified declaration (M12-D4).
--
-- Specification: 04 §6 (valid_from / valid_to = when the fact was true in the world; recorded_at / superseded_at = when
-- Weespas knew it; "what did we believe on date X about date Y" can always be answered); 02 §7.1, §7.3 (the time
-- slider binds valid_at and an optional known_at; history and layer-state APIs; a comparison is computed from
-- versions, never interpolated); 04 §5 (precedence, recency within a tier, conflicts visible); ADR-0004 (bi-temporal
-- assertions; OD-57 DECIDED 2026-12-22: validated as implemented, with M12-D4 answered — owner-decision register).
--
-- Additive: no table, column, constraint, policy or grant is changed or dropped. Every function here is
-- SECURITY INVOKER and LANGUAGE sql with no SET clause, so (a) the planner inlines it into the caller's query (a
-- predicate on asset_uid reaches the indexes — the history views' P-03 risk named by ADR-0004) and (b) row-level
-- security applies exactly as it does to the caller's own SELECT: a dwelling's rows (0018) and an owner's private
-- assertions (0028 RESTRICTIVE policy) are no more visible through a past instant than through the present one.
--
-- Semantics of an ASSERTION (append-only but for superseded_at; valid_to is never closed in place — a real change is a
-- new assertion with a later valid_from, and precedence + recency decide; a superseded assertion is RETRACTED):
--   believed at K   recorded_at <= K AND (superseded_at IS NULL OR superseded_at > K)
--   valid at V      (valid_from IS NULL OR valid_from <= V) AND (valid_to IS NULL OR valid_to > V)
-- A GEOMETRY version differs (a supersession closes it rather than retracting it) — §3 below.
-- evidence_state is never updated in place (trg_attribute_assertion_guard: close-only on superseded_at), so a rejected
-- or superseded assertion is one in that state from its recording on — the as-of read needs no state history.
--
-- One deliberate change of the CURRENT value (04 §6): v_attribute_current is now the belief at (now(), now()), so an
-- assertion whose valid_from lies in the future is not "current" before that instant (0009 omitted the valid_from
-- bound). No existing writer records a future valid_from for a current attribute.

-- =====================================================================================================================
-- 1. M12-D4 (DECIDED 2026-12-22, derived — 26 §10 recommendation, decided with OD-57): an owner's unverified declaration
--    ranks BELOW measured remote sensing. A field observation / external reference whose provenance is not public
--    (access_class 'owner' — the M12 owner path) is tier 4; public field / authoritative evidence stays tier 2.
--      1 professionally verified · 2 surveyed or authoritative (public provenance) · 3 measured remote sensing ·
--      4 owner declaration (not verified) · 5 model-derived · 6 imputed or simulated
-- =====================================================================================================================
CREATE FUNCTION twin_attribute_tier(p_evidence_state text, p_origin data_origin, p_access_class text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN p_evidence_state = 'professionally_verified' THEN 1
                WHEN p_origin IN ('field_observation', 'external_reference') AND coalesce(p_access_class, 'public') = 'public' THEN 2
                WHEN p_origin = 'satellite_derived' THEN 3
                WHEN p_origin IN ('field_observation', 'external_reference') THEN 4
                WHEN p_origin = 'derived' THEN 5
                ELSE 6 END
$$;
-- the two-argument form (0028) is the tier of a PUBLIC-provenance assertion — the only one its callers can see
CREATE OR REPLACE FUNCTION twin_attribute_tier(p_evidence_state text, p_origin data_origin) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT public.twin_attribute_tier(p_evidence_state, p_origin, 'public')
$$;

-- =====================================================================================================================
-- 2. Attributes believed at known_at about valid_at (04 §5, §6) — every asset; the caller filters (inlined)
-- =====================================================================================================================
CREATE FUNCTION twin_attribute_belief(p_valid_at timestamptz, p_known_at timestamptz)
RETURNS TABLE (asset_uid uuid, attribute text, assertion_uid uuid, value jsonb, unit text, provenance_uid uuid,
               origin_class data_origin, confidence double precision, evidence_state text, tier integer,
               valid_from timestamptz, valid_to timestamptz, recorded_at timestamptz, live_assertions bigint,
               has_conflict boolean)
LANGUAGE sql STABLE AS $$
    WITH live AS (
        SELECT a.asset_uid, a.attribute, a.assertion_uid, a.value, a.unit, a.provenance_uid, a.origin_class, a.confidence,
               a.evidence_state, a.valid_from, a.valid_to, a.recorded_at,
               public.twin_attribute_tier(a.evidence_state, a.origin_class, pr.access_class) AS tier
          FROM public.attribute_assertion a JOIN public.provenance pr ON pr.provenance_uid = a.provenance_uid
         WHERE a.recorded_at <= p_known_at AND (a.superseded_at IS NULL OR a.superseded_at > p_known_at)
           AND a.evidence_state NOT IN ('rejected', 'superseded')
           AND (a.valid_from IS NULL OR a.valid_from <= p_valid_at) AND (a.valid_to IS NULL OR a.valid_to > p_valid_at)),
    ranked AS (
        SELECT l.*, row_number() OVER (PARTITION BY l.asset_uid, l.attribute ORDER BY l.tier, l.recorded_at DESC, l.assertion_uid) AS rn,
               min(l.value::text) OVER (PARTITION BY l.asset_uid, l.attribute) AS lo,
               max(l.value::text) OVER (PARTITION BY l.asset_uid, l.attribute) AS hi,
               count(*) OVER (PARTITION BY l.asset_uid, l.attribute) AS live_assertions
          FROM live l)
    SELECT r.asset_uid, r.attribute, r.assertion_uid, r.value, r.unit, r.provenance_uid, r.origin_class, r.confidence,
           r.evidence_state, r.tier, r.valid_from, r.valid_to, r.recorded_at, r.live_assertions, r.lo <> r.hi
      FROM ranked r WHERE r.rn = 1
$$;

-- the current value IS the belief now about now — one definition (columns, names and types unchanged)
CREATE OR REPLACE VIEW v_attribute_current AS
SELECT asset_uid, attribute, assertion_uid, value, unit, provenance_uid, origin_class, confidence, evidence_state, tier,
       valid_from, valid_to, recorded_at, live_assertions, has_conflict
  FROM public.twin_attribute_belief(now(), now());

-- =====================================================================================================================
-- 3. Geometry believed at known_at about valid_at. The registry records a new footprint version by SUPERSEDING the
--    current one AND closing its valid_to in the same statement (twin/identity/lifecycle.py _new_geometry_version;
--    0009 ux_asset_geometry_current: one non-superseded version per asset). So a superseded version is not retracted —
--    it remains the footprint of the period before the change — and its valid_to was unknown (open) until then:
--      at K BEFORE its supersession   the version was current and open-ended
--      at K AFTER it                  its closed interval [valid_from, valid_to) applies
--    A correction of a wrong footprint closes it at its own valid_from (an empty interval): never valid again.
--    Per asset the highest version that satisfies both is the belief (a correction recorded later does not change
--    what was believed before it).
-- =====================================================================================================================
CREATE FUNCTION twin_geometry_belief(p_valid_at timestamptz, p_known_at timestamptz)
RETURNS TABLE (asset_uid uuid, version integer, geom geometry, provenance_uid uuid, valid_from timestamptz,
               valid_to timestamptz, recorded_at timestamptz, superseded_at timestamptz)
LANGUAGE sql STABLE AS $$
    SELECT DISTINCT ON (v.asset_uid) v.asset_uid, v.version, v.geom, v.provenance_uid, v.valid_from, v.valid_to,
           v.recorded_at, v.superseded_at
      FROM public.asset_geometry_version v
     WHERE v.recorded_at <= p_known_at
       AND (v.valid_from IS NULL OR v.valid_from <= p_valid_at)
       AND CASE WHEN v.superseded_at IS NOT NULL AND v.superseded_at > p_known_at THEN true     -- still current at K
                ELSE (v.valid_to IS NULL OR v.valid_to > p_valid_at) END
     ORDER BY v.asset_uid, v.version DESC
$$;

-- =====================================================================================================================
-- 4. The coverage of a layer believed at known_at about valid_at (02 §4.4, §7.3 GET /layers/{id}/state): per
--    (layer, admin unit, dimension) the latest evaluation made by V and recorded by K — v_coverage_current's rule at
--    an instant. A unit with no such record has NO state (the API answers the contract default, never "low").
-- =====================================================================================================================
CREATE FUNCTION twin_coverage_belief(p_valid_at timestamptz, p_known_at timestamptz)
RETURNS TABLE (layer text, admin_unit_uid uuid, dimension coverage_dimension, state coverage_state, fraction double precision,
               rests_on_simulation boolean, generation_uid uuid, evaluated_at timestamptz, evidence_ref text,
               limitations text[], recorded_at timestamptz)
LANGUAGE sql STABLE AS $$
    SELECT DISTINCT ON (c.layer, c.admin_unit_uid, c.dimension) c.layer, c.admin_unit_uid, c.dimension, c.state, c.fraction,
           c.rests_on_simulation, c.generation_uid, c.evaluated_at, c.evidence_ref, c.limitations, c.recorded_at
      FROM public.coverage_record c
     WHERE c.evaluated_at <= p_valid_at AND c.recorded_at <= p_known_at
     ORDER BY c.layer, c.admin_unit_uid, c.dimension, c.evaluated_at DESC, c.recorded_at DESC
$$;

-- =====================================================================================================================
-- 5. The owner's read (0028) reports each assertion's tier with the M12-D4 rule, and calls an assertion "live" by the
--    same valid-time rule as the current value. Body otherwise identical to 0028 (grants are kept by OR REPLACE).
-- =====================================================================================================================
CREATE OR REPLACE FUNCTION twin_condition_read(p_wsp_id text, p_section text, p_reason text, p_request_id text)
RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
    ctx     record;
    v_body  jsonb;
    v_audit uuid;
    v_cur   public.bim_product%ROWTYPE;
BEGIN
    SELECT * INTO ctx FROM public.twin_condition_owner_context(p_wsp_id);
    IF p_section IS NULL OR p_section NOT IN ('condition', 'bim', 'bim_tiles') THEN
        RAISE EXCEPTION 'twin condition: unknown section' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    IF p_reason IS NULL OR length(btrim(p_reason)) < 3 OR p_request_id IS NULL OR p_request_id = '' THEN
        RAISE EXCEPTION 'twin condition: a read of owner-controlled records needs a reason' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    INSERT INTO public.restricted_access_audit (subject, role, action, asset_uid, reason, request_id)
    VALUES (ctx.claims ->> 'sub', ctx.claims ->> 'rol', 'condition.' || p_section || '.read_owner', ctx.asset_uid, btrim(p_reason), p_request_id)
    RETURNING audit_uid INTO v_audit;

    -- the current product: the latest accepted / withdrawn row, when it is accepted
    SELECT * INTO v_cur FROM public.bim_product b WHERE b.asset_uid = ctx.asset_uid AND b.status IN ('accepted', 'withdrawn')
     ORDER BY b.recorded_at DESC, b.product_uid DESC LIMIT 1;
    IF FOUND AND v_cur.status <> 'accepted' THEN
        v_cur := NULL;
    END IF;

    IF p_section = 'condition' THEN
        SELECT jsonb_build_object(
            'current', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'attribute', c.attribute, 'assertion_uid', c.assertion_uid::text, 'value', c.value, 'unit', c.unit,
                    'confidence', c.confidence, 'evidence_state', c.evidence_state, 'origin_class', c.origin_class::text,
                    'precedence_tier', c.tier, 'has_conflict', c.has_conflict, 'live_assertions', c.live_assertions,
                    'valid_from', c.valid_from, 'valid_to', c.valid_to, 'recorded_at', c.recorded_at) ORDER BY c.attribute)
                 FROM public.v_attribute_current c JOIN public.condition_attribute v ON v.attribute = c.attribute
                WHERE c.asset_uid = ctx.asset_uid), '[]'),
            'assertions', coalesce((SELECT jsonb_agg(r.doc ORDER BY r.attribute, r.recorded_at DESC, r.assertion_uid) FROM (
                SELECT x.attribute, x.recorded_at, x.assertion_uid, jsonb_build_object(
                    'assertion_uid', x.assertion_uid::text, 'attribute', x.attribute, 'value', x.value, 'unit', x.unit,
                    'confidence', x.confidence, 'evidence_state', x.evidence_state, 'origin_class', x.origin_class::text,
                    'precedence_tier', public.twin_attribute_tier(x.evidence_state, x.origin_class, pr.access_class),
                    'valid_from', x.valid_from, 'valid_to', x.valid_to, 'recorded_at', x.recorded_at, 'superseded_at', x.superseded_at,
                    'live', x.superseded_at IS NULL AND x.evidence_state NOT IN ('rejected', 'superseded') AND (x.valid_from IS NULL OR x.valid_from <= now()) AND (x.valid_to IS NULL OR x.valid_to > now()),
                    'provenance', CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'provenance_uid', pr.provenance_uid::text, 'source_id', pr.source_id, 'source_name', ds.name,
                        'source_classification', pr.source_classification, 'source_ref', pr.source_ref, 'layer', pr.layer,
                        'origin_class', pr.origin_class::text, 'rests_on_simulation', pr.rests_on_simulation, 'method', pr.method,
                        'limitations', to_jsonb(pr.limitations), 'review_state', pr.review_state, 'access_class', pr.access_class,
                        'recorded_at', pr.recorded_at, 'observed_from', lower(pr.observed_range), 'observed_to', upper(pr.observed_range),
                        'source_version', g.external_generation_id, 'source_system', g.source_system, 'quality', pr.quality) END,
                    'submission', CASE WHEN s.submission_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'submission_uid', s.submission_uid::text, 'submitted_by_caller', s.subject = ctx.claims ->> 'sub',
                        'basis', s.basis, 'evidence_items', jsonb_array_length(s.evidence), 'submitted_at', s.submitted_at,
                        'development_data', s.development_data) END) AS doc
                  FROM public.attribute_assertion x
                  JOIN public.condition_attribute v ON v.attribute = x.attribute
                  LEFT JOIN public.provenance pr ON pr.provenance_uid = x.provenance_uid
                  LEFT JOIN public.dataset_generation g ON g.generation_uid = pr.generation_uid
                  LEFT JOIN public.data_source ds ON ds.source_id = pr.source_id
                  LEFT JOIN public.condition_submission s ON s.provenance_uid = x.provenance_uid
                 WHERE x.asset_uid = ctx.asset_uid ORDER BY x.attribute, x.recorded_at DESC, x.assertion_uid LIMIT 2000) r), '[]'),
            'submissions', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'submission_uid', s.submission_uid::text, 'submitted_by_caller', s.subject = ctx.claims ->> 'sub', 'basis', s.basis,
                    'statement', s.document ->> 'statement', 'evidence', s.evidence, 'submitted_at', s.submitted_at,
                    'provenance_uid', s.provenance_uid::text, 'document_sha256', s.document_sha256,
                    'development_data', s.development_data) ORDER BY s.submitted_at DESC, s.submission_uid)
                 FROM (SELECT * FROM public.condition_submission q WHERE q.asset_uid = ctx.asset_uid
                        ORDER BY q.submitted_at DESC, q.submission_uid LIMIT 200) s), '[]'))
          INTO v_body;
    ELSIF p_section = 'bim' THEN
        SELECT jsonb_build_object(
            'current_product_uid', v_cur.product_uid::text,
            'products', coalesce((SELECT jsonb_agg(jsonb_build_object(
                    'product_uid', b.product_uid::text, 'status', b.status, 'reasons', b.reasons, 'ifc_sha256', b.ifc_sha256,
                    'ifc_bytes', b.ifc_bytes, 'original_ref', b.original_ref, 'profile', b.profile, 'converter', b.converter,
                    'converter_version', b.converter_version, 'facts', b.facts, 'product_manifest_sha256', b.product_manifest_sha256,
                    'product_files', b.product_files, 'supersedes_product_uid', b.supersedes_product_uid::text,
                    'development_data', b.development_data, 'recorded_at', b.recorded_at,
                    'submitted_by_caller', b.subject = ctx.claims ->> 'sub',
                    'current', coalesce(b.product_uid = v_cur.product_uid, false),
                    'provenance', CASE WHEN pr.provenance_uid IS NULL THEN NULL ELSE jsonb_build_object(
                        'provenance_uid', pr.provenance_uid::text, 'source_id', pr.source_id, 'source_name', ds.name,
                        'source_classification', pr.source_classification, 'layer', pr.layer, 'origin_class', pr.origin_class::text,
                        'method', pr.method, 'limitations', to_jsonb(pr.limitations), 'review_state', pr.review_state,
                        'access_class', pr.access_class, 'crs', pr.crs, 'recorded_at', pr.recorded_at, 'quality', pr.quality,
                        'processing_run', (SELECT jsonb_build_object('run_uid', r.run_uid::text, 'tool', r.tool, 'tool_version', r.tool_version,
                                                                     'config_id', r.config_id, 'recorded_at', r.recorded_at,
                                                                     'inputs', (SELECT coalesce(jsonb_agg(jsonb_build_object('role', i.role, 'sha256', i.sha256, 'bytes', i.bytes)), '[]')
                                                                                  FROM public.processing_input i WHERE i.run_uid = r.run_uid))
                                             FROM public.processing_run r WHERE r.run_uid = pr.run_uid)) END)
                    ORDER BY b.recorded_at DESC, b.product_uid)
                 FROM (SELECT * FROM public.bim_product q WHERE q.asset_uid = ctx.asset_uid ORDER BY q.recorded_at DESC, q.product_uid LIMIT 200) b
                 LEFT JOIN public.provenance pr ON pr.provenance_uid = b.provenance_uid
                 LEFT JOIN public.data_source ds ON ds.source_id = pr.source_id), '[]'))
          INTO v_body;
    ELSE
        v_body := CASE WHEN v_cur.product_uid IS NULL THEN NULL ELSE jsonb_build_object(
            'product_uid', v_cur.product_uid::text, 'storage_key', v_cur.storage_key, 'product_files', v_cur.product_files,
            'product_manifest_sha256', v_cur.product_manifest_sha256, 'development_data', v_cur.development_data) END;
    END IF;
    RETURN jsonb_build_object('audit_uid', v_audit::text, 'section', p_section, 'development_data', ctx.development_data,
                              'link_uid', ctx.link_uid::text, 'data', v_body);
END
$fn$;
