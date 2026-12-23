"""M12 — building condition and owner BIM in the twin API (twin/condition, twin/bim; twin 0028).

    GET  /v1/condition/vocabulary                          the controlled vocabulary, the precedence, the disclaimers
    GET  /v1/condition/bim/profile                         the supported IFC profile (what is accepted, what is rejected)
    GET  /v1/assets/{wsp_id}/condition                     scope=public (default): public-class current values + the InSAR
                                                           dependency state. scope=owner: [owner link] every assertion
                                                           with provenance, history, conflicts, submissions — audited
    POST /v1/assets/{wsp_id}/condition/owner-link          [ownership attestation] record / renew the ownership link
    POST /v1/assets/{wsp_id}/condition/submissions         [ownership attestation] submit condition assertions + evidence refs
    GET  /v1/assets/{wsp_id}/bim                           [owner link] every IFC submission and the current product — audited
    POST /v1/condition/bim                                 [ownership attestation] the IFC file (body), validated, converted
                                                           to OGC 3D Tiles and recorded — or rejected / quarantined
    POST /v1/assets/{wsp_id}/bim/{product_uid}/withdrawal  [ownership attestation] withdraw the current product
    GET  /v1/assets/{wsp_id}/bim/tiles/{name}              [owner link] a file of the current accepted product — audited

WHO. Every route needs a Weespas session (auth.authenticate). The owner routes additionally need an OWNERSHIP LINK in
force for the session's subject and the building — recorded by this API only after it verified a Weespas ownership
attestation (twin/condition/attestation.py; header X-Weespas-Ownership-Attestation), and enforced by the DATABASE: the
five SECURITY DEFINER functions take the caller from the session authority's database assertion and refuse without a
link. No role grants it: staff and admin sessions get the same 403 as anyone else. A browser never holds an
attestation — the Weespas API (the ownership authority) proxies the owner's writes.

WHICH BUILDINGS (the two-tap rule; this service's EXISTING TWIN_ENV): the identity must pass the discovery eligibility
rule of twin/api/discovery_eligibility.py — production: a genuine, active, admitted, real-data identity only;
development: also development identities, and then EVERY payload carries development_data = true and the label
"Development data".

WHAT IS NEVER SERVED HERE: an owner-controlled record to anyone but its verified owner; the original IFC file (it
stays in the Weespas private document store); any BIM product through a public or ordinary map / tile route — there
is NO public BIM product (not even the exterior shell: that needs an Owner decision, document 26 M12-D2).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from PE.twin.condition import attestation as AT
from PE.twin.condition import insar as INSAR
from PE.twin.condition import service as S
from PE.twin.condition import vocabulary as V

from . import audit, limits, queries as Q
from . import discovery_eligibility as discovery_rule
from .auth import Principal, authenticate
from .errors import ApiError

logger = logging.getLogger("twin.api")

BIM_PATH = "/v1/condition/bim"                   # the one M12 path whose body is a file (app.py: per-path body limit)
OWNER_READ_REASON = "owner view of own building records"
POSITION_TOLERANCE_M = 25.0
_DECLARATION_HEADER_MAX = 2_048
_TILE_MEDIA = {".json": "application/json", ".glb": "model/gltf-binary"}
_PRIVATE_FACTS = ("building_name", "originating_system", "file_description", "project_name", "site_name")
_REFUSAL_STATUS = {"forbidden": 403, "invalid": 422, "conflict": 409, "not_found": 404, "unsupported": 422}


def bim_max_bytes() -> int:
    from PE.twin import bim
    return bim.MAX_BYTES


def _settings(env) -> dict:
    """The M12 settings, read from the API's environment (no second configuration authority).

        TWIN_BIM_ROOT                  directory of accepted BIM products (one sub-directory per product). Unset: the
                                       BIM routes answer 503 — nothing is converted or served.
        TWIN_CONDITION_OWNER_LINK_S    how long a verified ownership attestation keeps the owner link in force
                                       (60 … 86400 s, default 3600). The database caps it at 24 h.
        TWIN_BIM_STAGE_TIMEOUTS, TWIN_BIM_TOTAL_TIMEOUT_S, TWIN_BIM_MEMORY_MB, TWIN_BIM_OUTPUT_MAX_BYTES
                                       M15 limits of the BIM pipeline worker (twin/bim/worker.py; derived defaults in
                                       twin/bim/FIXTURES.md). A nonsense value is refused here, at start-up.
        TWIN_BIM_MAX_CONCURRENT, TWIN_BIM_QUEUE_MAX, TWIN_BIM_QUEUE_WAIT_S, TWIN_BIM_MEMORY_BUDGET_MB,
        TWIN_BIM_UPLOAD_TIMEOUT_S, TWIN_BIM_DISK_RESERVE_BYTES
                                       H16 admission control and budgets, shared by every API process of the host
                                       (twin/bim/admission.py; derivation in twin/bim/FIXTURES.md). Nonsense — e.g. more
                                       workers than the memory budget holds — is refused here, at start-up.
        TWIN_BIM_SANDBOX               required | preferred (default: required in production) — twin/bim/sandbox.py
    """
    from PE.twin import bim
    from PE.twin.bim import admission as BA
    from PE.twin.bim import sandbox as BSB
    from PE.twin.bim.worker import Limits
    root = (env.get("TWIN_BIM_ROOT") or "").strip()
    try:
        link_s = int((env.get("TWIN_CONDITION_OWNER_LINK_S") or "3600").strip())
    except ValueError:
        link_s = 3600
    production = (env.get("TWIN_ENV") or "development").strip().lower() == "production"
    limits = Limits.from_env(env)
    return {"bim_root": Path(root) if root else None, "owner_link_s": min(86400, max(60, link_s)),
            "bim_limits": limits,
            "bim_admission": BA.Settings.from_env(env, limits, production=production, max_bytes=bim.MAX_BYTES),
            "bim_sandbox": BSB.mode_from_env(env, production=production)}


_SANDBOX_REPORTS: dict = {}
_SANDBOX_LOCK = threading.Lock()
BIM_READY_CACHE_S = 5.0


def _sandbox_report(mode: str) -> dict:
    """One worker start per process and mode: what the sandbox establishes on this host. `required` and incomplete:
    raises (the API refuses to start)."""
    from PE.twin.bim import worker
    key = (mode, tuple(worker.SANDBOX_DENY))
    with _SANDBOX_LOCK:
        if key not in _SANDBOX_REPORTS:
            _SANDBOX_REPORTS[key] = worker.selftest(mode)
        return _SANDBOX_REPORTS[key]


def _root_problem(root: Optional[Path]) -> Optional[str]:
    """Why the BIM root cannot be used (None: usable). A real write is attempted — permission bits can lie."""
    if root is None:
        return "TWIN_BIM_ROOT is not set"
    if not root.is_dir():
        return "TWIN_BIM_ROOT is not a directory"
    from PE.twin.bim import admission as BA
    try:
        state = BA.state_dir(root)
        state.mkdir(exist_ok=True)
        probe = state / f".writable-{os.getpid()}-{threading.get_ident()}"
        with open(probe, "wb") as fh:
            fh.write(b"x")
        probe.unlink()
    except OSError as exc:
        return f"TWIN_BIM_ROOT is not writable ({type(exc).__name__})"
    return None


def _vocabulary(status: str, ledger: Optional[list], facts: dict, *, stored: bool) -> dict:
    """M15 payload vocabulary (both screens): an upload is never reported as an import, a conversion never as a correct
    georeference. uploaded: bytes were received; imported: accepted AND stored; converted: the product stage passed."""
    from PE.twin.bim import stages as BS
    by = {s.get("stage"): s for s in (ledger or []) if isinstance(s, dict)}
    product = by.get("product")
    converted = (product.get("outcome") == "passed") if product else (status == "accepted" and not ledger)
    return {"uploaded": status != "withdrawn", "imported": status == "accepted" and stored,
            "converted": bool(converted), "withdrawn": status == "withdrawn",
            "georeference": BS.georeference_view(facts, ledger)}


def _ledger_intact(ledger: Optional[list]) -> Optional[bool]:
    """The persistence stage records the digest of the stage records before it; re-checked on every read."""
    from PE.twin.bim import stages as BS
    if not ledger:
        return None
    persistence = next((s for s in ledger if isinstance(s, dict) and s.get("stage") == "persistence"), None)
    if persistence is None:
        return False
    return persistence.get("input_sha256") == BS.ledger_sha256(ledger)


def register(app, settings, *, env, reading, review_engine, rid, audit_fields, json_response, responses=None) -> None:
    cfg = _settings(env)
    try:   # host-wide per-subject quota when TWIN_API_LIMIT_DIR is set (2026-12-23: was per process)
        app.state.condition_writes = limits.subject_limit(env, "twin.condition_writes", settings.contributions_per_minute)
    except limits.LimiterUnavailable as exc:
        from PE.twin import db as twin_db
        raise twin_db.ConfigurationError(f"TWIN_API_LIMIT_DIR: {exc}") from None
    bim_state = _bim_startup(cfg, production=settings.production)
    app.state.bim_admission = bim_state["controller"]
    app.state.bim_readiness = lambda: _bim_readiness(cfg, bim_state)

    # ---- helpers ------------------------------------------------------------------------------------------------------
    async def _allow_write(subject: str) -> bool:
        """One owner write of this subject, counted host-wide (in the thread pool: the shared limiter reads a file
        under a lock). The limiter unreadable → 503, nothing done."""
        try:
            return await run_in_threadpool(app.state.condition_writes.allow, subject)
        except limits.LimiterUnavailable:
            raise ApiError(503, "rate_limit_unavailable", "The request limit cannot be checked; nothing was done",
                           headers={"Retry-After": "5"}, audit={"reason": "limiter_unavailable"}) from None

    def _building(cur, wsp_id: str) -> tuple[dict, dict]:
        """The building and its eligibility in THIS environment (twin/api/discovery_eligibility.py)."""
        if not discovery_rule._CANONICAL_BUILDING.match(wsp_id or ""):
            raise ApiError(422, "invalid_input", "wsp_id is not the permanent identifier of a building (wsp:building:<ULID>)")
        a = Q.asset(cur, wsp_id)
        if a is None:
            raise ApiError(404, "not_found", "No building has this identifier")
        verdict = discovery_rule.evaluate(a, Q.successors(cur, a["asset_uid"]), production=settings.production)
        return a, verdict

    def _block(verdict: dict) -> dict:
        return {"eligible": verdict["eligible"], "environment": verdict["environment"], "development_data": verdict["development_data"],
                "origin_class": verdict["origin_class"], "reasons": verdict["reasons"], "rule": verdict["contract"]}

    def _require_eligible(verdict: dict) -> None:
        if not verdict["eligible"]:
            raise ApiError(409, "building_not_eligible",
                           "Condition records attach only to an active, admitted building identity that this environment accepts",
                           details={"building": _block(verdict)}, audit={"reason": "condition_building_not_eligible"})

    def _envelope(wsp_id: str, verdict: dict, scope: str) -> dict:
        dev = bool(verdict["development_data"])
        return {"contract": V.CONTRACT, "wsp_id": wsp_id, "scope": scope, "building": _block(verdict),
                "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None,
                "development_note": V.DEVELOPMENT_NOTE if dev else None,
                "disclaimer": V.DISCLAIMER, "precedence": list(V.PRECEDENCE), "recency_rule": V.RECENCY_RULE,
                "professional_verification": dict(V.PROFESSIONAL_VERIFICATION), "unknown_confidence": V.UNKNOWN_CONFIDENCE,
                "provenance_missing_label": V.PROVENANCE_MISSING}

    def _owner_engine(p: Principal):
        if review_engine is None:
            raise ApiError(503, "owner_path_unavailable", "The owner path is not configured on this instance")
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion"})
        return review_engine

    def _refused(exc: S.OwnerPathRefused, action: str) -> ApiError:
        if exc.kind == "forbidden":
            # no link in force, no verified session — or no such building: one answer
            return ApiError(403, "forbidden", "These records are available to the verified owner of the building only",
                            audit={"reason": "condition_owner_path_refused_by_database", "action": action})
        code = {"invalid": "invalid_input", "conflict": "conflict", "not_found": "not_found", "unsupported": "not_supported"}[exc.kind]
        return ApiError(_REFUSAL_STATUS[exc.kind], code, exc.message)

    def _bim_refused(exc: S.OwnerPathRefused, request: Request, action: str) -> ApiError:
        """A refusal of twin_bim_record / twin_bim_withdraw. SQLSTATE 0A000 there is NOT about the caller: the function's
        lock refuses any transaction that is not READ COMMITTED (twin 0031) — the API's engines never change the
        isolation level, so it is a fault of this service: 500, logged, nothing said about it to the caller."""
        if exc.pgcode == "0A000":
            logger.error("twin.api.bim_isolation_refused request_id=%s action=%s", rid(request), action)
            return ApiError(500, "internal_error", "The request could not be processed", audit={"reason": "bim_isolation_refused", "action": action})
        return _refused(exc, action)

    def _attest(p: Principal, request: Request, wsp_id: str, token: Optional[str], *, required: bool) -> Optional[dict]:
        """Verify the Weespas ownership attestation and record / renew the link. Without one: None (reads rely on a
        link already in force) — or 403 when the route needs it."""
        action = "condition.owner_link.attest"
        if not token:
            if required:
                raise ApiError(403, "forbidden", "This action needs a Weespas ownership attestation: use the Weespas property owner area",
                               audit={"reason": "condition_attestation_missing", "action": action})
            return None
        eng = _owner_engine(p)
        try:
            att = AT.verify(token, public_key=settings.jwt_public_key, algorithm=settings.jwt_algorithm, subject=p.subject, wsp_id=wsp_id)
        except AT.AttestationRefused as exc:
            raise ApiError(403, "forbidden", "The ownership attestation is not valid for this session and building",
                           audit={"reason": exc.reason, "action": action}) from None
        with reading() as cur:
            _a, verdict = _building(cur, wsp_id)
        _require_eligible(verdict)
        try:
            link = S.owner_attest(eng, p.db_assertion, wsp_id=wsp_id, property_ref=att.property_ref, attestation_sha256=att.sha256,
                                  valid_seconds=cfg["owner_link_s"], allow_development=not settings.production, request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _refused(exc, action) from None
        if link.get("renewed"):
            audit.emit("condition.owner_link", action=action, wsp_id=wsp_id, outcome="attested", **audit_fields(request))
        return link

    def _owner_read(p: Principal, request: Request, wsp_id: str, section: str) -> dict:
        eng = _owner_engine(p)
        try:
            doc = S.read_owner(eng, p.db_assertion, wsp_id=wsp_id, section=section, reason=OWNER_READ_REASON, request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _refused(exc, f"condition.{section}.read_owner") from None
        audit.emit("condition.owner_read", action=f"condition.{section}.read_owner", wsp_id=wsp_id, **audit_fields(request))
        return doc

    def _bim_view(doc: dict) -> dict:
        from PE.twin.bim import stages as BS
        data = doc["data"] or {}
        products = []
        for b in data.get("products") or []:
            raw = b.pop("provenance", None)
            prov = S.shape_provenance(raw) if b["status"] == "accepted" else None
            facts = dict(b.get("facts") or {})
            pipeline = facts.pop("pipeline", None)
            ledger = (pipeline or {}).get("stages") if isinstance(pipeline, dict) else None
            products.append({**b, "facts": facts, "provenance": prov,
                             "provenance_state": None if prov is None else prov["state"],
                             "original_retained": b["status"] in ("accepted", "quarantined", "withdrawn"),
                             "published": bool(b.get("current")),
                             **_vocabulary(b["status"], ledger, facts, stored=True),
                             "pipeline": None if not pipeline else {k: v for k, v in pipeline.items() if k != "stages"},
                             "stages": ledger,
                             "ledger_intact": _ledger_intact(ledger),
                             "ledger_note": None if ledger else "no stage record: recorded before the M15 staged pipeline"})
        current = next((b for b in products if b.get("current")), None)
        return {"contract": V.BIM_CONTRACT, "current_product_uid": data.get("current_product_uid"), "current": current,
                "products": products,
                "access": "owner-controlled (C3): the verified owner only; there is no public BIM product",
                "tiles": None if current is None else {
                    "tileset": None, "files": sorted((current.get("product_files") or {}))},
                "note": "a rejected or quarantined file never becomes a product; the previous accepted product stays "
                        "current until a new one validates"}

    # ---- vocabulary and profile ---------------------------------------------------------------------------------------
    @app.get("/v1/condition/vocabulary", tags=["condition"], responses=responses,
             summary="The controlled vocabulary of building condition attributes, the precedence rule and what a record is not")
    def condition_vocabulary(p: Principal = Depends(authenticate)):
        with reading() as cur:
            voc = S.vocabulary(cur)
        return {"contract": V.CONTRACT, "attributes": voc, "precedence": list(V.PRECEDENCE), "recency_rule": V.RECENCY_RULE,
                "evidence_states": V.EVIDENCE_STATE_LABELS, "source_categories": V.SOURCE_CATEGORIES,
                "submission_bases": ["owner_knowledge", "document", "photograph", "professional_report_unverified"],
                "disclaimer": V.DISCLAIMER, "professional_verification": dict(V.PROFESSIONAL_VERIFICATION),
                "unknown_confidence": V.UNKNOWN_CONFIDENCE, "provenance_missing_label": V.PROVENANCE_MISSING,
                "note": "every attribute is a fact or an observation with its unit — never an engineering conclusion"}

    @app.get("/v1/condition/bim/profile", tags=["condition"], responses=responses,
             summary="The supported IFC profile: what is accepted, what is rejected or quarantined, and why")
    def bim_profile(p: Principal = Depends(authenticate)):
        from PE.twin import bim
        return {"contract": V.BIM_CONTRACT, "profile": bim.describe_profile(), "max_bytes": bim.MAX_BYTES,
                "configured": cfg["bim_root"] is not None,
                "note": "an evidence-based subset of IFC; everything outside it is rejected with a reason — nothing is "
                        "silently dropped. Compatibility beyond this profile needs an Owner decision (document 26, M12-D1)."}

    # ---- condition ----------------------------------------------------------------------------------------------------
    @app.get("/v1/assets/{wsp_id}/condition", tags=["condition"], responses=responses,
             summary="Building condition: current values with provenance, confidence, evidence state, conflicts. scope=owner: the owner's records (audited)")
    def building_condition(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                           scope: Literal["public", "owner"] = Query("public"),
                           x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        with reading() as cur:
            a, verdict = _building(cur, wsp_id)
            out = _envelope(wsp_id, verdict, scope)
            out["remote_sensing"] = {"insar": {**INSAR.building_state(cur, a["asset_uid"]), "rule": V.INSAR_RULE}}
            if scope == "public":
                out["attributes"] = S.public_condition(cur, a["asset_uid"])
                out["note"] = ("public scope: measured / reference values only. Owner-controlled records are shown to the "
                               "verified owner of the building only — this answer does not say whether any exist. "
                               "An attribute that is not recorded was not observed: never 'good' or 'safe'.")
                return out
            voc = S.vocabulary(cur)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        doc = _owner_read(p, request, wsp_id, "condition")
        view = S.owner_condition(doc["data"], voc)
        out.update(attributes=view["attributes"], submissions=view["submissions"], audited=True,
                   note="owner scope: every assertion recorded for this building, including superseded ones. Conflicting "
                        "live values are all listed; the current value follows the precedence rule. This read was recorded.")
        out["development_data"] = bool(out["development_data"] or doc.get("development_data"))
        if out["development_data"]:
            out["development_label"], out["development_note"] = V.DEVELOPMENT_LABEL, V.DEVELOPMENT_NOTE
        return out

    @app.post("/v1/assets/{wsp_id}/condition/owner-link", tags=["condition"], responses=responses,
              summary="[ownership attestation] Record or renew the ownership link of the session's subject to the building")
    def owner_link(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                   x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        link = _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
        dev = bool(link["development_data"])
        return {"contract": V.CONTRACT, "wsp_id": wsp_id, "link": {"in_force": True, "valid_until": link["valid_until"]},
                "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None}

    @app.post("/v1/assets/{wsp_id}/condition/submissions", tags=["condition"], responses=responses, status_code=201,
              summary="[ownership attestation] Submit condition assertions with evidence references. Idempotent on the key.")
    async def submit_condition(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                               x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                               idempotency_key: Optional[str] = Header(None, max_length=100)):
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(422, "invalid_input", "The submission is not valid JSON") from None
        if isinstance(body, dict) and idempotency_key and not body.get("idempotency_key"):
            body["idempotency_key"] = idempotency_key
        try:
            document = S.clean_submission(body)
        except ValueError as exc:
            raise ApiError(422, "invalid_input", f"The submission is not valid: {exc}") from None
        if not await _allow_write(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "condition_limit"})

        def work():
            link = _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
            try:
                return S.submit(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, document=document, request_id=rid(request)), link
            except S.OwnerPathRefused as exc:
                raise _refused(exc, "condition.submit") from None
        done, link = await run_in_threadpool(work)
        audit.emit("condition.submitted", action="condition.submit", wsp_id=wsp_id, submission_uid=done["submission_uid"],
                   replay=done["replay"], outcome="recorded", **audit_fields(request))
        dev = bool(done["development_data"])
        out = {"contract": V.CONTRACT, "wsp_id": wsp_id, "submission": done, "evidence_state": "submitted",
               "evidence_state_label": V.EVIDENCE_STATE_LABELS["submitted"], "verified": False,
               "development_data": dev, "development_label": V.DEVELOPMENT_LABEL if dev else None,
               "disclaimer": V.DISCLAIMER, "professional_verification": dict(V.PROFESSIONAL_VERIFICATION),
               "links": {"condition": f"/v1/assets/{wsp_id}/condition?scope=owner"}}
        return json_response(out, status_code=200 if done["replay"] else 201)

    # ---- BIM ----------------------------------------------------------------------------------------------------------
    def _bim_root() -> Path:
        root = cfg["bim_root"]
        if root is None or not root.is_dir():
            raise ApiError(503, "bim_unavailable", "BIM ingestion is not configured on this instance (TWIN_BIM_ROOT)")
        return root

    def _declaration(header: Optional[str]) -> dict:
        if not header:
            raise ApiError(400, "invalid_request", "A BIM-Declaration header is required (base64url of a JSON object: wsp_id, original_ref)")
        try:
            doc = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)).decode("utf-8"))
        except (binascii.Error, ValueError, UnicodeDecodeError):
            raise ApiError(400, "invalid_request", "BIM-Declaration is not base64url of a JSON object") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("wsp_id"), str) or not isinstance(doc.get("original_ref"), str):
            raise ApiError(400, "invalid_request", "BIM-Declaration names wsp_id and original_ref")
        return doc

    def _position_check(asset_uid: str, facts: dict) -> tuple[list[dict], dict]:
        """The identity reference of a BIM file is WHERE it is: the model must stand on the registered footprint
        (centre of the model's bounding box within POSITION_TOLERANCE_M of it). -> (reasons, check facts)."""
        box = facts.get("footprint_lonlat_bbox")
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            return [{"code": "bim.identity_position_unknown", "message": "The position of the model could not be determined, so it cannot be tied to this building."}], {}
        lon, lat = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        with reading() as cur:
            cur.execute("""SELECT ST_Distance(v.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography)
                             FROM asset_geometry_version v WHERE v.asset_uid = %s AND v.superseded_at IS NULL""", (lon, lat, asset_uid))
            row = cur.fetchone()
        if row is None or row[0] is None:
            return [{"code": "bim.identity_no_registered_footprint", "message": "This building has no registered footprint to check the model against."}], \
                {"registered_footprint_check": {"registered_footprint": False}}
        distance = float(row[0])
        check = {"registered_footprint": True, "distance_m": round(distance, 3), "tolerance_m": POSITION_TOLERANCE_M,
                 "within_tolerance": distance <= POSITION_TOLERANCE_M,
                 "method": "distance from the centre of the model's bounding box to the registered footprint (geodesic)"}
        if distance > POSITION_TOLERANCE_M:
            return [{"code": "bim.identity_position_mismatch",
                     "message": f"The model is georeferenced {distance:.0f} m from the registered footprint of this building "
                                f"(tolerance {POSITION_TOLERANCE_M:.0f} m). Check IfcMapConversion / IfcProjectedCRS or IfcSite RefLatitude / "
                                "RefLongitude, and that the file is for this building."}], {"registered_footprint_check": check}
        return [], {"registered_footprint_check": check}

    def _residuals(asset_uid: str, facts: dict) -> Optional[dict]:
        """AC-15H-3: the residuals of the model's ground outline against the REGISTERED footprint, measured by PostGIS
        in the metric UTM zone of the building — reported, never an accuracy claim (OD-61 option (a))."""
        from PE.twin.bim.stages import RESIDUAL_LABEL as BS_RESIDUAL_LABEL
        outline = facts.get("footprint_outline_lonlat")
        if not (isinstance(outline, list) and len(outline) >= 3):
            return None
        ring = [(float(x), float(y)) for x, y in outline] + [(float(outline[0][0]), float(outline[0][1]))]
        wkt = "POLYGON((" + ",".join(f"{x!r} {y!r}" for x, y in ring) + "))"
        srid = 32736 if ring[0][0] < 36.0 else 32737
        with reading() as cur:
            cur.execute("""WITH f AS (SELECT ST_Transform(v.geom, %(srid)s) AS g FROM asset_geometry_version v
                                       WHERE v.asset_uid = %(a)s AND v.superseded_at IS NULL LIMIT 1),
                                m AS (SELECT ST_Transform(ST_SetSRID(ST_GeomFromText(%(wkt)s), 4326), %(srid)s) AS g)
                           SELECT ST_Distance(ST_Centroid(f.g), ST_Centroid(m.g)),
                                  ST_HausdorffDistance(CASE WHEN ST_Dimension(f.g) = 2 THEN ST_Boundary(f.g) ELSE f.g END,
                                                       ST_Boundary(m.g), 0.1),
                                  ST_Area(f.g), ST_Area(m.g),
                                  CASE WHEN ST_Dimension(f.g) = 2 THEN ST_Area(ST_Intersection(f.g, m.g)) END
                             FROM f, m""", {"srid": srid, "a": asset_uid, "wkt": wkt})
            row = cur.fetchone()
        if row is None or row[0] is None:
            return None
        centroid, hausdorff, area_reg, area_model, overlap = row
        return {"centroid_offset_m": round(float(centroid), 3), "hausdorff_m": round(float(hausdorff), 3),
                "registered_area_m2": round(float(area_reg), 2), "model_outline_area_m2": round(float(area_model), 2),
                "overlap_area_m2": None if overlap is None else round(float(overlap), 2),
                "crs": f"EPSG:{srid}", "against": "the registered footprint (asset_geometry_version, current version)",
                "model_outline": "convex hull of the model's vertices projected to the ground",
                "method": "PostGIS ST_Distance of the centroids; ST_HausdorffDistance of the outlines (densify 0.1)",
                "label": BS_RESIDUAL_LABEL}

    def _georeference_check(asset_uid: str, facts: dict) -> tuple[list[dict], dict]:
        reasons, extra = _position_check(asset_uid, facts)
        residuals = _residuals(asset_uid, facts)
        if residuals is not None:
            extra["residuals"] = residuals
        return reasons, extra

    def _authorise(p: Principal, request: Request, declaration: dict) -> dict:
        """Before a byte of the body is read or a place is taken: the caller owns the building (attestation)."""
        wsp_id = declaration["wsp_id"]
        _attest(p, request, wsp_id, request.headers.get(AT.HEADER), required=True)
        with reading() as cur:
            a, _verdict = _building(cur, wsp_id)
        return a

    def _ingest(p: Principal, request: Request, declaration: dict, a: dict, job, declared_sha: Optional[str]) -> dict:
        from PE.twin import bim
        from PE.twin.bim import sandbox as BSB
        from PE.twin.bim import stages as BS
        from PE.twin.bim import worker
        wsp_id = declaration["wsp_id"]
        limits = cfg["bim_limits"]
        # the upload's filename only classifies the file (profiling); storage is named by the product uid alone
        product_uid = job.product_uid
        try:
            res = worker.run(job.upload, declared_sha256=declared_sha, filename=declaration.get("filename"), max_bytes=bim.MAX_BYTES,
                             limits=limits, position=lambda f: _georeference_check(a["asset_uid"], f), out_dir=job.out_dir,
                             product_id=product_uid, sandbox_mode=cfg["bim_sandbox"], work_dir=job.work / "run")
        except BSB.SandboxError:
            logger.error("twin.api.bim_sandbox_unavailable request_id=%s", rid(request))
            raise ApiError(503, "bim_unavailable", "BIM ingestion is not available on this instance: the worker's sandbox could "
                                                   "not be established", headers={"Retry-After": "300"}) from None
        status, reasons = res.status, list(res.reasons)
        if any(r.get("code") == "bim.conversion_failed" for r in reasons):
            logger.warning("twin.api.bim_conversion_failed request_id=%s", rid(request))
        if any(r.get("code") in BS.LIMIT_CODES for r in reasons):
            logger.warning("twin.api.bim_limit request_id=%s code=%s stage=%s", rid(request), reasons[0].get("code"), reasons[0].get("stage"))
        # what an author typed (names, the authoring system, the header description) is never recorded or returned
        facts = {k: v for k, v in (res.facts or {}).items() if k not in _PRIVATE_FACTS and k != "footprint_outline_lonlat"}
        profile = bim.describe_profile()
        converter = profile.get("converter") or {}
        product = res.product if status == "accepted" else None
        if status == "accepted" and product is None:                    # never an accepted record without its product
            status, reasons = "rejected", [{"code": "bim.conversion_failed", "message": "The 3D Tiles output was not produced, so nothing was published."}]
        out_dir = res.out_dir if product is not None else None
        ledger = list(res.stages)
        ledger_sha = BS.ledger_sha256(ledger)
        persistence = BS.record("persistence", "passed", started_at=BS.now_iso(), input_sha256=ledger_sha, facts={
            "function": "twin_bim_record", "ledger_sha256": ledger_sha,
            "atomic": "the stage records are written in the same transaction as the product record and its provenance"})
        pipeline = {"id": BS.PIPELINE_ID, "stages": ledger + [persistence], "limits": limits.describe(),
                    "worker": {"peak_rss_mib": res.peak_rss_mib, "isolated_process": True, "sandbox": res.sandbox}}
        document = {"product_uid": product_uid, "status": status, "reasons": reasons, "ifc_sha256": res.sha256,
                    "ifc_bytes": res.bytes, "profile": bim.PROFILE_ID, "converter": converter.get("name", "PE.twin.bim"),
                    "converter_version": str(converter.get("version", "unknown")), "facts": {**facts, "pipeline": pipeline},
                    "original_ref": declaration["original_ref"] if status != "rejected" else "not_retained"}
        if product is not None:
            document.update(product_manifest_sha256=product["manifest_sha256"], product_files=product["files"],
                            limitations=list(product.get("limitations") or []))

        def record() -> dict:
            return S.bim_record(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, document=document, request_id=rid(request))

        # H16 (BIM-H11): the directory is published, the row is not yet committed — the marker of this job (job.marker)
        # says so on disk. A directory is discarded ONLY on a definite "not recorded"; see twin/bim/recovery.py.
        try:
            done = record()
        except S.OwnerPathRefused as exc:                              # the database refused: the transaction rolled back
            if out_dir is not None:
                shutil.rmtree(out_dir, ignore_errors=True)             # never an unrecorded product on disk
            raise _bim_refused(exc, request, "bim.record") from None
        except Exception:
            if out_dir is None:
                raise                                                  # nothing on disk depends on the answer
            # AMBIGUOUS: the commit may have happened and only its acknowledgement was lost. Ask again on a fresh
            # transaction — the function answers `replay` for a product it has already recorded.
            logger.warning("twin.api.bim_record_uncertain request_id=%s product_uid=%s — asking again", rid(request), product_uid)
            try:
                done = record()
            except Exception:
                job.keep_marker = True                                 # undecided: the reconciler decides, with the database
                logger.error("twin.api.bim_record_undecided request_id=%s product_uid=%s — the product directory is KEPT "
                             "(python -m PE.twin.bim reconcile)", rid(request), product_uid)
                raise ApiError(503, "bim_record_uncertain", "The file was processed, but recording it could not be confirmed. "
                                                            "Nothing was lost; submit the file again.",
                               headers={"Retry-After": "30"}, audit={"reason": "bim_record_uncertain"}) from None
            if done["product_uid"] == product_uid:
                done = {**done, "replay": False}                       # this request's own record, confirmed
            else:
                # another product is current for these bytes; whether THIS one was committed before it is not known
                # here — the directory is kept for the reconciler (an orphan is removed after the grace period)
                job.keep_marker = True
                out_dir = None
        if done["replay"] and done["product_uid"] != product_uid:
            if out_dir is not None:
                shutil.rmtree(out_dir, ignore_errors=True)             # the recorded product stays; this copy is not needed
            persistence = BS.record("persistence", "skipped", started_at=persistence["started_at"], input_sha256=ledger_sha, facts={
                "function": "twin_bim_record", "replay": True, "recorded_product_uid": done["product_uid"],
                "note": "the same bytes, converted by the same converter version, are already the current product; nothing new was recorded"})
        stages_out = ledger + [persistence]
        return {"contract": V.BIM_CONTRACT, "wsp_id": wsp_id, "product_uid": done["product_uid"], "status": done["status"],
                "replay": done["replay"], "reasons": reasons, "ifc_sha256": res.sha256, "ifc_bytes": res.bytes,
                "profile": bim.PROFILE_ID, "facts": facts, "published": done["status"] == "accepted",
                "original_retained": status != "rejected", "provenance_uid": done.get("provenance_uid"),
                "development_data": bool(done["development_data"]),
                "development_label": V.DEVELOPMENT_LABEL if done["development_data"] else None,
                "limitations": document.get("limitations", []), "disclaimer": V.DISCLAIMER,
                **_vocabulary(done["status"], stages_out, facts, stored=True),
                "stages": stages_out, "ledger_intact": _ledger_intact(stages_out),
                "pipeline": {k: v for k, v in pipeline.items() if k != "stages"}}

    async def _spool(request: Request, path: Path, declared: int, timeout_s: float) -> None:
        """The body, straight to disk in the pieces the server hands over (never held): exactly `declared` bytes,
        within the upload time limit."""
        from starlette.requests import ClientDisconnect
        received = 0
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            async with asyncio.timeout(timeout_s):
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > declared:
                        raise ApiError(400, "invalid_request", "The body is longer than its Content-Length")
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(fd, view):]
        except TimeoutError:
            raise ApiError(408, "upload_timeout", "The file did not arrive within the upload time limit; submit it again",
                           audit={"reason": "bim_upload_timeout"}) from None
        except ClientDisconnect:
            raise ApiError(400, "invalid_request", "The upload was interrupted") from None
        finally:
            os.close(fd)
        if received != declared:
            raise ApiError(400, "invalid_request", "The body is shorter than its Content-Length")

    @app.post(BIM_PATH, tags=["condition"], responses=responses, status_code=201,
              summary="[ownership attestation] Submit an IFC file for a building: validated, converted to OGC 3D Tiles and recorded — or rejected / quarantined")
    async def submit_bim(request: Request, p: Principal = Depends(authenticate),
                         bim_declaration: Optional[str] = Header(None, max_length=_DECLARATION_HEADER_MAX),
                         content_sha256: Optional[str] = Header(None, max_length=128)):
        from PE.twin.bim import admission as BA
        from PE.twin.bim import recovery as BR
        declaration = _declaration(bim_declaration)
        if not await _allow_write(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "bim_limit"})
        root = _bim_root()
        # the size is known BEFORE the body is read: a body without a length is refused, one over the limit never arrives
        # (app.py _BodyLimit answered 413)
        try:
            declared = int(request.headers.get("content-length", ""))
            if declared < 0 or declared > bim_max_bytes():
                raise ValueError
        except ValueError:
            raise ApiError(411, "length_required", "A BIM upload states its size (Content-Length); chunked bodies are not accepted") from None
        a = await run_in_threadpool(_authorise, p, request, declaration)
        controller = app.state.bim_admission
        if controller is None:
            raise ApiError(503, "bim_unavailable", "BIM ingestion is not configured on this instance (TWIN_BIM_ROOT)")
        try:
            ticket = controller.enter()                          # a place — or 503 before the body is read
        except BA.Busy as busy:
            raise ApiError(503, busy.code, busy.message, headers={"Retry-After": str(busy.retry_after)},
                           audit={"reason": busy.code}) from None
        job = None
        try:
            job = BR.Job(root, str(uuid.uuid4()), rid(request))
            await _spool(request, job.upload, declared, controller.settings.upload_timeout_s)
            end = time.monotonic() + controller.settings.queue_wait_s
            while not ticket.try_slot():                         # a slot — the pipeline itself
                if time.monotonic() >= end:
                    busy = controller.no_slot()
                    raise ApiError(503, busy.code, busy.message, headers={"Retry-After": str(busy.retry_after)},
                                   audit={"reason": busy.code})
                await asyncio.sleep(0.05)
            out = await run_in_threadpool(_ingest, p, request, declaration, a, job, (content_sha256 or "").strip().lower() or None)
        finally:
            if job is not None:
                job.close()
            ticket.release()
        audit.emit("bim.submitted", action="bim.submit", wsp_id=out["wsp_id"], outcome=out["status"], replay=out["replay"],
                   **audit_fields(request))
        if out["status"] != "accepted":
            raise ApiError(422, f"bim_{out['status']}", "The file was not accepted and nothing from it was published; see details.bim.reasons",
                           details={"bim": json.loads(json.dumps(out, default=str))})
        return json_response(out, status_code=200 if out["replay"] else 201)

    @app.get("/readyz/bim", tags=["service"], summary="Readiness of BIM ingestion: the product store is present and writable, the sandbox is established")
    def bim_readyz():
        body, status = app.state.bim_readiness()
        return json_response(body, status_code=status)

    @app.get("/v1/assets/{wsp_id}/bim", tags=["condition"], responses=responses,
             summary="[owner link] Every IFC submission of the building and its current BIM product, with provenance (audited)")
    def building_bim(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                     x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        with reading() as cur:
            _a, verdict = _building(cur, wsp_id)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        doc = _owner_read(p, request, wsp_id, "bim")
        out = {**_envelope(wsp_id, verdict, "owner"), **_bim_view(doc), "audited": True, "configured": cfg["bim_root"] is not None}
        if out.get("tiles"):
            out["tiles"]["tileset"] = f"/v1/assets/{wsp_id}/bim/tiles/tileset.json"
        return out

    @app.post("/v1/assets/{wsp_id}/bim/{product_uid}/withdrawal", tags=["condition"], responses=responses,
              summary="[ownership attestation] Withdraw the current BIM product of the building (history is kept)")
    def withdraw_bim(wsp_id: str, product_uid: str, request: Request, p: Principal = Depends(authenticate),
                     x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                     x_access_reason: Optional[str] = Header(None, max_length=300)):
        try:
            product_uid = str(uuid.UUID(product_uid))
        except ValueError:
            raise ApiError(422, "invalid_input", "product_uid is not an identifier of this API") from None
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
        try:
            done = S.bim_withdraw(_owner_engine(p), p.db_assertion, wsp_id=wsp_id, product_uid=product_uid,
                                  reason=(x_access_reason or "withdrawn by the owner").strip(), request_id=rid(request))
        except S.OwnerPathRefused as exc:
            raise _bim_refused(exc, request, "bim.withdraw") from None
        if not done.get("replay"):                                   # a repeated withdrawal (twin 0031) changed nothing: one event
            audit.emit("bim.withdrawn", action="bim.withdraw", wsp_id=wsp_id, outcome="withdrawn", **audit_fields(request))
        return {"contract": V.BIM_CONTRACT, "wsp_id": wsp_id, **done,
                "note": "the product is no longer displayed; its record and provenance are kept as history"}

    @app.get("/v1/assets/{wsp_id}/bim/tiles/{name}", tags=["condition"], responses=responses,
             summary="[owner link] A file of the current accepted BIM product (tileset.json, shell.glb, interior.glb) — audited")
    def bim_tile(wsp_id: str, name: str, request: Request, p: Principal = Depends(authenticate)):
        root = _bim_root()
        if not discovery_rule._CANONICAL_BUILDING.match(wsp_id or ""):
            raise ApiError(422, "invalid_input", "wsp_id is not the permanent identifier of a building (wsp:building:<ULID>)")
        doc = _owner_read(p, request, wsp_id, "bim_tiles")
        cur = doc["data"]
        files = (cur or {}).get("product_files") or {}
        suffix = Path(name).suffix
        if cur is None or name not in files or suffix not in _TILE_MEDIA or "/" in name or name.startswith("."):
            raise ApiError(404, "not_found", "The building has no such BIM product file")
        path = root / cur["storage_key"] / name
        try:
            data = path.read_bytes()
        except OSError:
            raise ApiError(503, "bim_product_unavailable", "The BIM product is recorded but its files are not available on this instance") from None
        if hashlib.sha256(data).hexdigest() != (files[name] or {}).get("sha256"):
            logger.error("twin.api.bim_file_mismatch request_id=%s", rid(request))
            raise ApiError(503, "bim_product_unavailable", "The BIM product file does not match its recorded checksum; it is not served")
        return Response(content=data, media_type=_TILE_MEDIA[suffix],
                        headers={"X-PE-Development-Data": "true" if cur.get("development_data") else "false",
                                 "X-PE-BIM-Product": cur["product_uid"]})


def _bim_startup(cfg: dict, *, production: bool) -> dict:
    """H16 start-up of BIM ingestion (only when TWIN_BIM_ROOT is set): the root is usable (production: or the API does
    not start), the sandbox the mode requires can be established (required: or the API does not start), what dead jobs
    left behind is swept (twin/bim/recovery.py), and the admission controller of this process is made."""
    from PE.twin import db as twin_db
    from PE.twin.bim import admission as BA
    from PE.twin.bim import recovery as BR
    state = {"controller": None, "sandbox": None, "recovery": None, "cache": {"at": None, "body": None, "status": 503},
             "lock": threading.Lock()}
    root = cfg["bim_root"]
    if root is None:
        return state
    problem = _root_problem(root)
    if problem is not None:
        if production:
            raise twin_db.ConfigurationError(f"BIM ingestion: {problem} (set TWIN_BIM_ROOT to a writable local directory, "
                                             f"or leave it unset to switch BIM ingestion off)")
        logger.warning("twin.api.bim_root_unusable %s — the BIM routes answer 503", problem)
        return state
    state["sandbox"] = _sandbox_report(cfg["bim_sandbox"])
    if not state["sandbox"].get("complete"):
        logger.warning("twin.api.bim_sandbox_incomplete mode=%s missing=%s", cfg["bim_sandbox"], state["sandbox"].get("missing"))
    adm = cfg["bim_admission"]
    controller = BA.Controller(root, adm)
    controller.prepare()
    BR.prepare(root)
    state["recovery"] = BR.startup(root, stale_after_s=cfg["bim_limits"].total_s + adm.queue_wait_s + adm.upload_timeout_s)
    state["controller"] = controller
    return state


def _bim_readiness(cfg: dict, state: dict) -> tuple:
    """(body, status) of GET /readyz/bim — cached for BIM_READY_CACHE_S like /readyz. Not configured is not a failure
    (the feature is off); configured and unusable is."""
    now = time.monotonic()
    cache = state["cache"]
    with state["lock"]:
        if cache["at"] is not None and now - cache["at"] < BIM_READY_CACHE_S:
            return cache["body"], cache["status"]
    root = cfg["bim_root"]
    if root is None:
        body, status = {"status": "not_configured", "checks": {"bim_root": {"ok": True, "state": "not configured"}}}, 200
    else:
        checks = {}
        problem = _root_problem(root)
        checks["bim_root"] = {"ok": problem is None, "state": "writable" if problem is None else problem.replace("TWIN_BIM_ROOT ", "")}
        controller = state["controller"]
        checks["admission"] = {"ok": controller is not None}
        if controller is not None:
            try:
                controller.check_disk()
                checks["free_space"] = {"ok": True}
            except Exception as exc:                              # noqa: BLE001 — Busy: below the reserve
                checks["free_space"] = {"ok": False, "state": getattr(exc, "code", "unavailable")}
            checks["admission"].update(max_concurrent=controller.settings.max_concurrent, queue_max=controller.settings.queue_max)
        sb = state["sandbox"] or {}
        from PE.twin.bim import worker as BW
        last = BW.last_worker()
        # the EFFECTIVE state: the start-up self-test AND the last real worker (2026-12-23) — in `required` mode a
        # worker that came up without a layer makes the host not ready, whatever the start-up said
        effective = bool(sb.get("complete")) and (last["complete"] is not False)
        checks["sandbox"] = {"ok": effective or cfg["bim_sandbox"] == "preferred", "mode": cfg["bim_sandbox"],
                             "complete": bool(sb.get("complete")), "architecture": sb.get("architecture"),
                             "seccomp_verified": bool(sb.get("seccomp_verified")),
                             "last_worker": {"complete": last["complete"], "seccomp_verified": last["seccomp_verified"],
                                             "refused_since_start": last["refused"]},
                             "missing": list(sb.get("missing") or [])[:8] if not effective else []}
        rec = state["recovery"] or {}
        checks["recovery"] = {"ok": True, "undecided_directories": len(rec.get("undecided") or [])}
        ready = all(c["ok"] for c in checks.values())
        body, status = {"status": "ready" if ready else "not_ready", "checks": checks}, 200 if ready else 503
    with state["lock"]:
        cache.update(at=now, body=body, status=status)
    return body, status
