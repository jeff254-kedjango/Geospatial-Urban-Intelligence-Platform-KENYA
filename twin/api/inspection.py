"""M13 — professional credentials, inspector assignments and the inspection evidence workflow (twin/inspection; twin 0029).

    POST /v1/professional/credentials                       record MY credential claim with its document (C2)
    GET  /v1/professional/me                                my credentials (with their review state), assignments, inspections
    GET  /v1/professional/review-queue                      [designated credential reviewer] credentials to verify / re-verify
    POST /v1/professional/credentials/{uid}/reviews         [designated credential reviewer] verified | rejected | suspended | revoked
    POST /v1/assets/{wsp_id}/inspection-assignments         [ownership attestation] assign / withdraw a professional (time-boxed)
    POST /v1/inspections                                    [assigned professional, verified credential] an inspection + its files
    POST /v1/inspections/{uid}/transitions                  under_review | professionally_verified | rejected | contested
    GET  /v1/assets/{wsp_id}/inspections                    [owner | assigned professional | designated reviewer] — audited
    GET  /v1/evidence/{file_uid}                            one file's bytes, per category; checked against its SHA-256

WHO. The DATABASE decides (twin 0029: eight SECURITY DEFINER functions on the review credential, the caller taken from the
session authority's database assertion). This module never grants anything: it reads the files, computes their SHA-256
from the bytes received, reads a JPEG's GPS position, stores the objects, and carries the call.

WHAT A FILE IS. Its media type is read from its bytes (a declared type that disagrees is refused); its SHA-256 is computed
here at upload (a declared hash that disagrees is refused); a photo's position comes from its EXIF block, never from the
client. Every download recomputes the hash and refuses an object that no longer matches.

TWO TAPS (TWIN_ENV). Development: development building identities are accepted and every payload carries
development_data = true and "Development data". Production: the database refuses a development identity.
"""
from __future__ import annotations

import binascii
import base64
import json
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from PE.twin.condition import attestation as AT
from PE.twin.condition import service as CS
from PE.twin.inspection import contract as C
from PE.twin.inspection import files as F
from PE.twin.inspection import service as S
from PE.twin.inspection.store import EvidenceStore, IntegrityError

from . import audit, limits, queries as Q
from . import discovery_eligibility as discovery_rule
from .auth import Principal, authenticate
from .errors import ApiError

INSPECTION_PATH = "/v1/inspections"                         # bodies carry files: their own limit (app.py)
CREDENTIAL_PATH = "/v1/professional/credentials"
_STATUS = {"forbidden": 403, "invalid": 422, "conflict": 409, "not_found": 404, "unsupported": 422}
_CODES = {"forbidden": "forbidden", "invalid": "invalid_input", "conflict": "conflict", "not_found": "not_found",
          "unsupported": "not_supported"}


def body_limits() -> dict:
    return {INSPECTION_PATH: C.MAX_BODY_BYTES, CREDENTIAL_PATH: C.MAX_BODY_BYTES}


def register(app, settings, *, env, reading, review_engine, rid, audit_fields, json_response, responses=None) -> None:
    root = (env.get("TWIN_EVIDENCE_ROOT") or "").strip()
    store = EvidenceStore(Path(root)) if root else None
    allow_dev = not settings.production
    try:
        link_s = min(86400, max(60, int((env.get("TWIN_CONDITION_OWNER_LINK_S") or "3600").strip())))
    except ValueError:
        link_s = 3600
    writes = limits.WindowLimit(settings.contributions_per_minute)

    # ---- helpers ------------------------------------------------------------------------------------------------------
    def _engine(p: Principal):
        if review_engine is None:
            raise ApiError(503, "professional_path_unavailable", "The professional path is not configured on this instance")
        if not p.db_assertion:
            raise ApiError(503, "authorization_unavailable", "Authentication is temporarily unavailable",
                           headers={"Retry-After": "2"}, audit={"reason": "no_database_assertion"})
        return review_engine

    def _store() -> EvidenceStore:
        if store is None or not store.root.is_dir():
            raise ApiError(503, "evidence_store_unavailable", "Evidence storage is not configured on this instance (TWIN_EVIDENCE_ROOT)")
        return store

    def _refused(exc: S.Refused, action: str) -> ApiError:
        if exc.kind == "forbidden":
            return ApiError(403, "forbidden", exc.message, audit={"reason": "professional_path_refused_by_database", "action": action})
        return ApiError(_STATUS[exc.kind], _CODES[exc.kind], exc.message)

    def _limit(p: Principal) -> None:
        if not writes.allow(p.subject):
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": "professional_limit"})

    async def _json(request: Request) -> dict:
        try:
            doc = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(422, "invalid_input", "The body is not valid JSON") from None
        if not isinstance(doc, dict):
            raise ApiError(422, "invalid_input", "The body is a JSON object")
        return doc

    def _decode(item, categories: tuple) -> tuple[bytes, dict]:
        """One uploaded file → (bytes, the database record without its storage key). Everything from the bytes."""
        if not isinstance(item, dict):
            raise ApiError(422, "invalid_input", "Each file is an object: category, content_base64[, media_type, sha256]")
        cat = item.get("category")
        if cat not in categories:
            raise ApiError(422, "invalid_input", f"category is one of: {', '.join(categories)}")
        raw = item.get("content_base64")
        if not isinstance(raw, str) or not raw:
            raise ApiError(422, "invalid_input", "content_base64 is required")
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(422, "invalid_input", "content_base64 is not base64") from None
        if not data or len(data) > C.MAX_FILE_BYTES:
            raise ApiError(413 if data else 422, "file_too_large" if data else "invalid_input",
                           f"A file is 1 byte to {C.MAX_FILE_BYTES} bytes")
        media = F.sniff(data)
        allowed = C.CATEGORIES[cat][1]
        if media is None or media not in allowed:
            raise ApiError(422, "invalid_input", f"A {cat} file is one of: {', '.join(allowed)} (read from its content)")
        if item.get("media_type") not in (None, media):
            raise ApiError(422, "invalid_input", f"The declared media type does not match the content ({media})")
        digest = F.sha256(data)
        if item.get("sha256") not in (None, digest):
            raise ApiError(422, "integrity_mismatch", "The declared SHA-256 does not match the bytes received")
        rec = {"file_uid": str(uuid.uuid4()), "category": cat, "media_type": media, "sha256": digest, "bytes": len(data)}
        if cat == "site_photo" and media == "image/jpeg":
            pos = F.jpeg_gps(data)
            if pos is not None:
                rec["gps"] = {"lon": pos[0], "lat": pos[1]}
        return data, rec

    def _stored(pairs: list[tuple[bytes, dict]]) -> list[dict]:
        st = _store()
        out = []
        for data, rec in pairs:
            out.append({**rec, "storage_key": st.put(data)})
        return out

    def _discard(recs: list[dict]) -> None:
        for r in recs:
            store.discard(r["storage_key"])

    def _building(wsp_id: str) -> dict:
        if not discovery_rule._CANONICAL_BUILDING.match(wsp_id or ""):
            raise ApiError(422, "invalid_input", "wsp_id is not the permanent identifier of a building (wsp:building:<ULID>)")
        with reading() as cur:
            a = Q.asset(cur, wsp_id)
            if a is None:
                raise ApiError(404, "not_found", "No building has this identifier")
            verdict = discovery_rule.evaluate(a, Q.successors(cur, a["asset_uid"]), production=settings.production)
        if not verdict["eligible"]:
            raise ApiError(409, "building_not_eligible",
                           "Inspection records attach only to an active, admitted building identity that this environment accepts",
                           details={"reasons": verdict["reasons"]}, audit={"reason": "inspection_building_not_eligible"})
        return verdict

    def _attest(p: Principal, request: Request, wsp_id: str, token: Optional[str], *, required: bool) -> None:
        """The M12 ownership attestation → the ownership link (twin 0028), exactly as the condition routes record it."""
        if not token:
            if required:
                raise ApiError(403, "forbidden", "This action needs a Weespas ownership attestation: use the Weespas property owner area",
                               audit={"reason": "inspection_attestation_missing"})
            return
        try:
            att = AT.verify(token, public_key=settings.jwt_public_key, algorithm=settings.jwt_algorithm, subject=p.subject, wsp_id=wsp_id)
        except AT.AttestationRefused as exc:
            raise ApiError(403, "forbidden", "The ownership attestation is not valid for this session and building",
                           audit={"reason": exc.reason}) from None
        try:
            CS.owner_attest(_engine(p), p.db_assertion, wsp_id=wsp_id, property_ref=att.property_ref, attestation_sha256=att.sha256,
                            valid_seconds=link_s, allow_development=allow_dev, request_id=rid(request))
        except CS.OwnerPathRefused as exc:
            raise ApiError(403 if exc.kind == "forbidden" else _STATUS.get(exc.kind, 422), _CODES.get(exc.kind, "invalid_input"),
                           exc.message) from None

    def _dev(flag) -> dict:
        dev = bool(flag)
        return {"development_data": dev, "development_label": C.DEVELOPMENT_LABEL if dev else None,
                "development_note": C.DEVELOPMENT_NOTE if dev else None}

    def _envelope(**kw) -> dict:
        return {"contract": C.CONTRACT, "disclaimer": C.DISCLAIMER, "verification_note": C.VERIFICATION_NOTE, **kw}

    def _reason(header: Optional[str], default: str) -> str:
        r = (header or "").strip()
        return r if len(r) >= 3 else default

    def _shape_inspection(i: dict) -> dict:
        i = dict(i)
        i["state_label"] = C.EVIDENCE_STATE_LABELS.get(i.get("state"), i.get("state"))
        i["verified"] = i.get("state") == "professionally_verified"
        files = []
        for f in i.get("files") or []:
            files.append({**f, "location_label": C.LOCATION_LABELS.get(f.get("location_check"), f.get("location_check")),
                          "flagged": str(f.get("location_check", "")).startswith("flagged"),
                          "href": f"/v1/evidence/{f['file_uid']}"})
        i["files"] = files
        i["location_flags"] = sum(1 for f in files if f["flagged"])
        i.update(_dev(i.get("development_data")))
        return i

    # ---- credentials ----------------------------------------------------------------------------------------------------
    @app.post(CREDENTIAL_PATH, tags=["professional"], responses=responses, status_code=201,
              summary="Record my professional credential claim with its document (pending until a designated reviewer verifies it)")
    async def credential_submit(request: Request, p: Principal = Depends(authenticate)):
        body = await _json(request)
        _limit(p)
        data, rec = _decode({**(body.get("document") or {}), "category": "credential_document"}
                            if isinstance(body.get("document"), dict) else None, ("credential_document",))
        doc = {k: body.get(k) for k in ("profession", "body", "registration_number", "expires_on")}
        if doc["profession"] not in C.PROFESSIONS:
            raise ApiError(422, "invalid_input", f"profession is one of: {', '.join(C.PROFESSIONS)}")

        def work():
            [stored] = _stored([(data, rec)])
            try:
                return S.credential_submit(_engine(p), p.db_assertion, {**doc, "credential_uid": str(uuid.uuid4()), "file": stored},
                                           allow_development=allow_dev, request_id=rid(request))
            except BaseException as exc:
                _discard([stored])
                if isinstance(exc, S.Refused):
                    raise _refused(exc, "professional.credential.submit") from None
                raise
        out = await run_in_threadpool(work)
        audit.emit("professional.credential", action="professional.credential.submit", detail="credential " + out["credential_uid"],
                   outcome="recorded", **audit_fields(request))
        return json_response(_envelope(credential=out, document_sha256=rec["sha256"], **_dev(out["development_data"])), status_code=201)

    @app.get("/v1/professional/me", tags=["professional"], responses=responses,
             summary="My credentials with their review state, my assignments in force and my inspections")
    def professional_me(request: Request, p: Principal = Depends(authenticate)):
        try:
            out = S.professional_read(_engine(p), p.db_assertion, "mine", reason="own professional records", request_id=rid(request))
        except S.Refused as exc:
            raise _refused(exc, "professional.read.mine") from None
        for i in out.get("inspections") or []:
            i["state_label"] = C.EVIDENCE_STATE_LABELS.get(i.get("state"), i.get("state"))
        return _envelope(**out, professions=list(C.PROFESSIONS), methods=list(C.METHODS),
                         **_dev(any(c.get("development_data") for c in out.get("credentials") or [])))

    @app.get("/v1/professional/review-queue", tags=["professional"], responses=responses,
             summary="[designated credential reviewer] Credentials to verify or re-verify")
    def review_queue(request: Request, p: Principal = Depends(authenticate),
                     x_access_reason: Optional[str] = Header(None, max_length=300)):
        try:
            out = S.professional_read(_engine(p), p.db_assertion, "review_queue",
                                      reason=_reason(x_access_reason, "credential review queue"), request_id=rid(request))
        except S.Refused as exc:
            raise _refused(exc, "professional.read.review_queue") from None
        for c in out.get("credentials") or []:
            c.update(_dev(c.get("development_data")))
        return _envelope(**out, decisions=list(C.REVIEW_DECISIONS), methods=list(C.REVIEW_METHODS))

    @app.post("/v1/professional/credentials/{credential_uid}/reviews", tags=["professional"], responses=responses, status_code=201,
              summary="[designated credential reviewer] Record a decision on a credential (never one's own; never automatic)")
    async def credential_review(credential_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate)):
        body = await _json(request)
        doc = {k: body.get(k) for k in ("decision", "method", "reason", "reverify_by") if body.get(k) is not None}
        if doc.get("decision") not in C.REVIEW_DECISIONS or doc.get("method") not in C.REVIEW_METHODS:
            raise ApiError(422, "invalid_input", f"decision is one of {', '.join(C.REVIEW_DECISIONS)}; method one of {', '.join(C.REVIEW_METHODS)}")

        def work():
            try:
                return S.credential_review(_engine(p), p.db_assertion, str(credential_uid), doc, request_id=rid(request))
            except S.Refused as exc:
                raise _refused(exc, "professional.credential.review") from None
        out = await run_in_threadpool(work)
        audit.emit("professional.credential", action=f"professional.credential.{doc['decision']}", detail="credential " + str(credential_uid),
                   outcome="recorded", **audit_fields(request))
        return json_response(_envelope(review=out), status_code=201)

    # ---- assignments ----------------------------------------------------------------------------------------------------
    @app.post("/v1/assets/{wsp_id}/inspection-assignments", tags=["professional"], responses=responses, status_code=201,
              summary="[ownership attestation] Assign a credentialed professional to the building for a time box, or withdraw")
    async def assignment(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                         x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        body = await _json(request)
        doc = {k: body.get(k) for k in ("action", "credential_uid", "valid_until", "scope") if body.get(k) is not None}
        _limit(p)

        def work():
            _building(wsp_id)
            _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
            try:
                return S.assign(_engine(p), p.db_assertion, wsp_id, doc, allow_development=allow_dev, request_id=rid(request))
            except S.Refused as exc:
                raise _refused(exc, "inspection.assign") from None
        out = await run_in_threadpool(work)
        audit.emit("inspection.assignment", action=f"inspection.assignment.{out['action']}", wsp_id=wsp_id, outcome="recorded",
                   **audit_fields(request))
        return json_response(_envelope(wsp_id=wsp_id, assignment=out, **_dev(out["development_data"])), status_code=201)

    # ---- inspections ----------------------------------------------------------------------------------------------------
    @app.post(INSPECTION_PATH, tags=["professional"], responses=responses, status_code=201,
              summary="[assigned professional with a verified credential] Submit an inspection with its evidence files")
    async def inspection_submit(request: Request, p: Principal = Depends(authenticate),
                                idempotency_key: Optional[str] = Header(None, max_length=100)):
        body = await _json(request)
        wsp_id = body.get("wsp_id")
        raw_files = body.get("files")
        if not isinstance(raw_files, list) or not 1 <= len(raw_files) <= C.MAX_FILES:
            raise ApiError(422, "invalid_input", f"An inspection carries 1 to {C.MAX_FILES} evidence files (05 §6.9)")
        _limit(p)
        pairs = [_decode(f, C.INSPECTION_CATEGORIES) for f in raw_files]
        if sum(len(d) for d, _ in pairs) > C.MAX_TOTAL_BYTES:
            raise ApiError(413, "body_too_large", f"The files of one inspection total at most {C.MAX_TOTAL_BYTES} bytes")
        doc = {k: body.get(k) for k in ("credential_uid", "inspected_on", "method", "findings", "scope")}
        doc["idempotency_key"] = body.get("idempotency_key") or idempotency_key
        doc["inspection_uid"] = str(uuid.uuid4())

        def work():
            _building(wsp_id if isinstance(wsp_id, str) else "")
            recs = _stored(pairs)
            try:
                return S.submit(_engine(p), p.db_assertion, wsp_id, {**doc, "files": recs}, allow_development=allow_dev,
                                request_id=rid(request))
            except BaseException as exc:
                _discard(recs)
                if isinstance(exc, S.Refused):
                    raise _refused(exc, "inspection.submit") from None
                raise
        out = await run_in_threadpool(work)
        if out.get("replay"):
            pass                                            # the objects of a replay were discarded with nothing recorded
        audit.emit("inspection.submitted", action="inspection.submit", wsp_id=wsp_id, detail="inspection " + out["inspection_uid"],
                   replay=out.get("replay"), outcome="recorded", **audit_fields(request))
        files = [{**f, "location_label": C.LOCATION_LABELS.get(f["location_check"]), "flagged": f["location_check"].startswith("flagged")}
                 for f in out.get("files") or []]
        return json_response(_envelope(wsp_id=wsp_id, inspection={**out, "files": files,
                                                                  "state_label": C.EVIDENCE_STATE_LABELS["submitted"]},
                                       verified=False, gps_tolerance_m=C.GPS_TOLERANCE_M, **_dev(out["development_data"])),
                             status_code=200 if out.get("replay") else 201)

    @app.post("/v1/inspections/{inspection_uid}/transitions", tags=["professional"], responses=responses,
              summary="Change an inspection's evidence state (06 §6.2); professionally_verified needs a verified credential in force")
    async def inspection_transition(inspection_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate)):
        body = await _json(request)
        to, reason = body.get("to"), body.get("reason")
        if to not in C.TRANSITIONS or not isinstance(reason, str):
            raise ApiError(422, "invalid_input", f"to is one of {', '.join(C.TRANSITIONS)}, with a reason")

        def work():
            try:
                return S.transition(_engine(p), p.db_assertion, str(inspection_uid), to, reason, request_id=rid(request))
            except S.Refused as exc:
                raise _refused(exc, f"inspection.state.{to}") from None
        out = await run_in_threadpool(work)
        audit.emit("inspection.state", action=f"inspection.state.{to}", detail="inspection " + str(inspection_uid), outcome="recorded",
                   **audit_fields(request))
        return _envelope(transition={**out, "state_label": C.EVIDENCE_STATE_LABELS.get(out["state"])})

    @app.get("/v1/assets/{wsp_id}/inspections", tags=["professional"], responses=responses,
             summary="The inspections of a building with their evidence files — owner, assigned professional or designated reviewer; audited")
    def inspections(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                    x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                    x_access_reason: Optional[str] = Header(None, max_length=300)):
        _building(wsp_id)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        try:
            out = S.read(_engine(p), p.db_assertion, wsp_id, reason=_reason(x_access_reason, "inspection records view"),
                         request_id=rid(request))
        except S.Refused as exc:
            raise _refused(exc, "inspection.read") from None
        audit.emit("inspection.read", action=f"inspection.read.{out['capacity']}", wsp_id=wsp_id, **audit_fields(request))
        return _envelope(wsp_id=wsp_id, capacity=out["capacity"], inspections=[_shape_inspection(i) for i in out["inspections"]],
                         assignments=out.get("assignments"), gps_tolerance_m=out["gps_tolerance_m"],
                         evidence_states=C.EVIDENCE_STATE_LABELS, access_matrix=C.ACCESS_MATRIX, audited=True,
                         **_dev(out["development_data"]))

    @app.get("/v1/evidence/{file_uid}", tags=["professional"], responses=responses,
             summary="One evidence file — per category (C2 holder / reviewer; C3 owner / assigned, reviewer break-glass; C5 owner / assigned / reviewer); audited; integrity-checked")
    def evidence_file(file_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate),
                      break_glass: bool = Query(False), x_access_reason: Optional[str] = Header(None, max_length=300)):
        st = _store()
        try:
            meta = S.file_access(_engine(p), p.db_assertion, str(file_uid), reason=_reason(x_access_reason, "evidence file view"),
                                 break_glass=break_glass, request_id=rid(request))
        except S.Refused as exc:
            raise _refused(exc, "evidence.file.read") from None
        try:
            data = st.get(meta["storage_key"], meta["sha256"])
        except IntegrityError as exc:
            audit.emit("evidence.integrity", action="evidence.file.read", detail="file " + str(file_uid) + ": " + str(exc), outcome="integrity_failure", **audit_fields(request))
            raise ApiError(500, "evidence_integrity_failure", "The stored evidence file does not match the SHA-256 recorded at upload") from None
        audit.emit("evidence.read", action=f"evidence.file.read.{meta['capacity']}", detail="file " + str(file_uid), **audit_fields(request))
        return Response(content=data, media_type=meta["media_type"], headers={
            "Content-Disposition": f'attachment; filename="evidence-{meta["file_uid"]}"', "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store", "X-Evidence-SHA256": meta["sha256"], "X-Evidence-Category": meta["category"],
            "X-Development-Data": "true" if meta.get("development_data") else "false"})
