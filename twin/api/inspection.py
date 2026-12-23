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
client. A file that is not a well-formed JPEG / PNG / PDF / delimited table is refused with the reason (a polyglot is
refused or is stored and served strictly as the one type its bytes are). Every download recomputes the hash and
refuses an object that no longer matches; it is always an attachment of its STORED type, never rendered inline.

THE STORE AND THE DATABASE (they cannot commit together; twin/inspection/OPERATIONS.md). For one submission, under the
store's per-submission lock: (1) every object is stored — a failure discards the ones this request created and answers
503; (2) the database function runs and commits; (3) by what happened:
    refused / failed BEFORE COMMIT was sent   nothing was committed: the objects THIS request created are discarded;
    committed                                 the objects stay (a row refers to them);
    COMMIT sent, no answer (CommitUncertain)  ask the database on a fresh connection whether the record exists:
                                              yes → it IS committed: answer success; no / cannot tell → answer 503 and
                                              KEEP the objects (a retry with the same Idempotency-Key reuses them; the
                                              reconciler removes true orphans after its grace period).
An object that a committed row may refer to is never deleted here; an object this request did not create is never
deleted here. An inspection's identifiers and storage keys are derived from the session subject, the Idempotency-Key
and the content, so a retry — or ten identical simultaneous requests — name the SAME record and the SAME objects.

LIMITS (per subject, per minute; shared by the API processes of the host when TWIN_API_LIMIT_DIR is set, limits.py):
    TWIN_API_CONTRIBUTIONS_PER_MINUTE   POST credentials · POST inspection-assignments · POST inspections   (one bucket)
    TWIN_API_DECISIONS_PER_MINUTE       POST credentials/{uid}/reviews · POST inspections/{uid}/transitions (one bucket)

TWO TAPS (TWIN_ENV). Development: development building identities are accepted and every payload carries
development_data = true and "Development data". Production: the database refuses a development identity.
"""
from __future__ import annotations

import binascii
import base64
import hashlib
import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from PE.twin.condition import attestation as AT
from PE.twin.condition import service as CS
from PE.twin.inspection import contract as C
from PE.twin import db as twin_db
from PE.twin.inspection import files as F
from PE.twin.inspection import reconcile as R
from PE.twin.inspection import service as S
from PE.twin.inspection.store import EvidenceStore, IntegrityError, StoreUnavailable

from . import audit, limits, queries as Q
from . import discovery_eligibility as discovery_rule
from .auth import Principal, authenticate
from .errors import ApiError

logger = logging.getLogger("twin.api.inspection")

# every M13 route and the per-subject limit it is under (None: a read — the gateway's address limit only). The gateway
# test (twin/tests/test_h16_m13_gateway_limits.py) and the route inventory test read this table.
ROUTE_LIMITS = {
    ("POST", "/v1/professional/credentials"): "contributions",
    ("POST", "/v1/assets/{wsp_id}/inspection-assignments"): "contributions",
    ("POST", "/v1/inspections"): "contributions",
    ("POST", "/v1/professional/credentials/{credential_uid}/reviews"): "decisions",
    ("POST", "/v1/inspections/{inspection_uid}/transitions"): "decisions",
    ("GET", "/v1/professional/me"): None,
    ("GET", "/v1/professional/review-queue"): None,
    ("GET", "/v1/assets/{wsp_id}/inspections"): None,
    ("GET", "/v1/evidence/{file_uid}"): None,
    ("GET", "/readyz/evidence"): None,
}
_UID_NAMESPACE = uuid.UUID("6b0f0d1e-3a52-5c7e-9d41-4d3133a1c0de")     # M13 derived identifiers (fixed for ever)
READY_CACHE_S = 2.0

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
    grace_s = R.grace_seconds(env)
    if store is not None and store.root.exists():
        # C2 / C3 / C5 originals: the root is this account's and nobody else's. Development tightens it; production
        # refuses to start on a root other accounts can reach (the operator decides what happened to it).
        if not settings.production:
            store.secure()
        found = store.problems()
        if found and settings.production:
            raise twin_db.ConfigurationError("TWIN_EVIDENCE_ROOT: " + "; ".join(found))
        for line in found:
            logger.warning("twin.api.evidence_store %s", line)
        try:                                               # the store-only half of the reconciler, report only
            rep = R.store_report(store, grace_s=grace_s)
            if rep["temp"] or rep["foreign"] or rep["permissions"]:
                logger.warning("twin.api.evidence_store.startup %s (run: python -m PE.twin.inspection reconcile)", R.summary(rep))
            else:
                logger.info("twin.api.evidence_store.startup %s", R.summary(rep))
        except OSError as exc:
            logger.warning("twin.api.evidence_store.startup unreadable (%s)", type(exc).__name__)
    try:
        link_s = min(86400, max(60, int((env.get("TWIN_CONDITION_OWNER_LINK_S") or "3600").strip())))
    except ValueError:
        link_s = 3600
    try:
        writes = limits.subject_limit(env, "m13.contributions", settings.contributions_per_minute)
        decisions = limits.subject_limit(env, "m13.decisions", settings.decisions_per_minute)
    except limits.LimiterUnavailable as exc:
        raise twin_db.ConfigurationError(f"TWIN_API_LIMIT_DIR: {exc}") from None
    if settings.production and not limits.is_shared(writes):
        logger.warning("twin.api.inspection.limits per-process only: TWIN_API_LIMIT_DIR is not set, so each API process "
                       "allows the full per-subject quota (the gateway limit_req is the only shared limit)")
    app.state.inspection_limits = {"contributions": writes, "decisions": decisions}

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

    def _store_down(exc: StoreUnavailable, action: str) -> ApiError:
        logger.error("twin.api.evidence_store.unavailable action=%s reason=%s", action, exc.reason)
        return ApiError(503, "evidence_store_unavailable", "Evidence storage is temporarily unavailable; nothing was recorded",
                        headers={"Retry-After": "30"}, audit={"reason": "evidence_store_" + exc.reason, "action": action})

    def _misconfigured(action: str) -> ApiError:
        logger.error("twin.api.inspection.misconfigured action=%s: the review engine does not run READ COMMITTED transactions", action)
        return ApiError(500, "internal_error", "The request could not be processed",
                        audit={"reason": "database_isolation_level", "action": action})

    def _uncertain(action: str) -> ApiError:
        return ApiError(503, "database_unavailable", "The twin database is not available", headers={"Retry-After": "2"},
                        audit={"reason": "commit_outcome_unknown", "action": action})

    def _refused(exc: S.Refused, action: str) -> ApiError:
        if exc.kind == "forbidden":
            return ApiError(403, "forbidden", exc.message, audit={"reason": "professional_path_refused_by_database", "action": action})
        return ApiError(_STATUS[exc.kind], _CODES[exc.kind], exc.message)

    def _limit(p: Principal, bucket=None, reason: str = "professional_limit") -> None:
        """Count one write of this subject or refuse it. Called in the thread pool: the shared limiter reads and writes
        a file under a lock (limits.SharedWindowLimit), which must never happen on the event loop."""
        try:
            allowed = (writes if bucket is None else bucket).allow(p.subject)
        except limits.LimiterUnavailable:
            raise ApiError(503, "rate_limit_unavailable", "The request limit cannot be checked; nothing was done",
                           headers={"Retry-After": "5"}, audit={"reason": "limiter_unavailable"}) from None
        if not allowed:
            raise ApiError(429, "rate_limited", "Too many submissions; retry later", headers={"Retry-After": "60"},
                           audit={"reason": reason})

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
        media, bad = F.examine(data)
        allowed = C.CATEGORIES[cat][1]
        if media is None or media not in allowed:
            raise ApiError(422, "invalid_input", f"A {cat} file is one of: {', '.join(allowed)} (read from its content)")
        if item.get("media_type") not in (None, media):
            raise ApiError(422, "invalid_input", f"The declared media type does not match the content ({media})")
        if bad is not None:
            raise ApiError(422, "invalid_input", f"The {cat} file is not a well-formed {media} file: {bad}",
                           details={"reason": "malformed_file", "media_type": media})
        digest = F.sha256(data)
        if item.get("sha256") not in (None, digest):
            raise ApiError(422, "integrity_mismatch", "The declared SHA-256 does not match the bytes received")
        rec = {"file_uid": str(uuid.uuid4()), "category": cat, "media_type": media, "sha256": digest, "bytes": len(data)}
        if cat == "site_photo" and media == "image/jpeg":
            pos = F.jpeg_gps(data)
            if pos is not None:
                rec["gps"] = {"lon": pos[0], "lat": pos[1]}
        return data, rec

    def _persist(action: str, lock_name: str, items: list[tuple[bytes, dict, str]], call, exists):
        """Store the objects of ONE submission and record it (the protocol in the module text). `items`: (bytes, record,
        storage key); `call(records)` runs the database function; `exists()` asks, on a fresh connection, whether the
        record is there (True / False; an exception: cannot tell). Returns the function's answer."""
        st = _store()
        created: list[str] = []

        def undo() -> None:
            for key in created:                         # only what THIS request created, only when nothing committed
                try:
                    st.discard(key)
                except Exception:                       # left to the reconciler (an orphan past its grace period)
                    logger.error("twin.api.evidence_store.discard_failed action=%s", action)
        try:
            with st.hold(lock_name):
                try:
                    recs = []
                    for data, rec, key in items:
                        if st.store(data, key):
                            created.append(key)
                        recs.append({**rec, "storage_key": key})
                    out = call(recs)
                    if isinstance(out, dict) and out.get("replay") and created and out.get("inspection_uid") != lock_name:
                        # A replay recorded nothing. When it answers THIS submission's derived identifier the recorded
                        # keys are the derived ones: an object created just now replaced one the store had lost — it
                        # stays. A record made before identifiers were derived has other keys: what this request
                        # stored is referred to by no row (and no identical request is in flight: the lock is held).
                        undo()
                    return out
                except S.CommitUncertain as exc:
                    try:
                        found = bool(exists())
                    except Exception:
                        found = None
                    logger.error("twin.api.inspection.commit_uncertain action=%s recorded=%s objects_kept=%d", action,
                                 {True: "yes", False: "not_seen", None: "unknown"}[found], len(items))
                    if found:
                        return exc.result               # it IS committed: the answer the function gave stands
                    raise _uncertain(action) from None  # objects KEPT: a commit in flight may still refer to them
                except BaseException:
                    undo()                              # refused, or failed before COMMIT was sent: nothing committed
                    raise
        except StoreUnavailable as exc:
            raise _store_down(exc, action) from None
        except S.Refused as exc:
            raise _refused(exc, action) from None
        except S.Misconfigured:
            raise _misconfigured(action) from None

    def _db(action: str, fn):
        """A professional-path call that stores no object: a refusal is the database's answer; an unknown commit is 503."""
        try:
            return fn()
        except S.Refused as exc:
            raise _refused(exc, action) from None
        except S.CommitUncertain:
            raise _uncertain(action) from None
        except S.Misconfigured:
            raise _misconfigured(action) from None

    def _outcome(out) -> str:
        """The application audit event of a write: 'recorded' once; a replay (twin 0031: the same request again, answered
        with what was recorded the first time) is 'replay' — it recorded nothing and is never a second 'recorded'."""
        return "replay" if isinstance(out, dict) and out.get("replay") else "recorded"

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
            if exc.kind == "unsupported":               # SQLSTATE 0A000: called outside READ COMMITTED (twin 0031)
                raise _misconfigured("inspection.assign") from None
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
        await run_in_threadpool(_limit, p)
        doc = {k: body.get(k) for k in ("profession", "body", "registration_number", "expires_on")}

        def work():
            data, rec = _decode({**(body.get("document") or {}), "category": "credential_document"}
                                if isinstance(body.get("document"), dict) else None, ("credential_document",))
            if doc["profession"] not in C.PROFESSIONS:
                raise ApiError(422, "invalid_input", f"profession is one of: {', '.join(C.PROFESSIONS)}")
            credential_uid = str(uuid.uuid4())

            def exists() -> bool:
                mine = S.professional_read(_engine(p), p.db_assertion, "mine", reason="confirm a credential submission",
                                           request_id=rid(request))
                return any(c.get("credential_uid") == credential_uid for c in mine.get("credentials") or [])
            out = _persist("professional.credential.submit", credential_uid, [(data, rec, str(uuid.uuid4()))],
                           lambda recs: S.credential_submit(_engine(p), p.db_assertion,
                                                            {**doc, "credential_uid": credential_uid, "file": recs[0]},
                                                            allow_development=allow_dev, request_id=rid(request)), exists)
            return out, rec
        out, rec = await run_in_threadpool(work)
        audit.emit("professional.credential", action="professional.credential.submit", detail="credential " + out["credential_uid"],
                   outcome="recorded", **audit_fields(request))
        return json_response(_envelope(credential=out, document_sha256=rec["sha256"], **_dev(out["development_data"])), status_code=201)

    @app.get("/v1/professional/me", tags=["professional"], responses=responses,
             summary="My credentials with their review state, my assignments in force and my inspections")
    def professional_me(request: Request, p: Principal = Depends(authenticate)):
        out = _db("professional.read.mine", lambda: S.professional_read(
            _engine(p), p.db_assertion, "mine", reason="own professional records", request_id=rid(request)))
        for i in out.get("inspections") or []:
            i["state_label"] = C.EVIDENCE_STATE_LABELS.get(i.get("state"), i.get("state"))
        return _envelope(**out, professions=list(C.PROFESSIONS), methods=list(C.METHODS),
                         **_dev(any(c.get("development_data") for c in out.get("credentials") or [])))

    @app.get("/v1/professional/review-queue", tags=["professional"], responses=responses,
             summary="[designated credential reviewer] Credentials to verify or re-verify")
    def review_queue(request: Request, p: Principal = Depends(authenticate),
                     x_access_reason: Optional[str] = Header(None, max_length=300)):
        out = _db("professional.read.review_queue", lambda: S.professional_read(
            _engine(p), p.db_assertion, "review_queue", reason=_reason(x_access_reason, "credential review queue"),
            request_id=rid(request)))
        for c in out.get("credentials") or []:
            c.update(_dev(c.get("development_data")))
        return _envelope(**out, decisions=list(C.REVIEW_DECISIONS), methods=list(C.REVIEW_METHODS))

    @app.post("/v1/professional/credentials/{credential_uid}/reviews", tags=["professional"], responses=responses, status_code=201,
              summary="[designated credential reviewer] Record a decision on a credential (never one's own; never automatic)")
    async def credential_review(credential_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate)):
        body = await _json(request)
        doc = {k: body.get(k) for k in ("decision", "method", "reason", "reverify_by", "if_latest_review") if body.get(k) is not None}
        if doc.get("decision") not in C.REVIEW_DECISIONS or doc.get("method") not in C.REVIEW_METHODS:
            raise ApiError(422, "invalid_input", f"decision is one of {', '.join(C.REVIEW_DECISIONS)}; method one of {', '.join(C.REVIEW_METHODS)}")
        if "if_latest_review" in doc:
            # optional precondition (twin 0031): the review this decision was made on, or "none"; a stale one is 409
            seen = doc["if_latest_review"]
            try:
                doc["if_latest_review"] = "none" if seen == "none" else str(uuid.UUID(seen if isinstance(seen, str) else ""))
            except ValueError:
                raise ApiError(422, "invalid_input", 'if_latest_review is the review_uid the decision was made on, or "none"') from None
        await run_in_threadpool(_limit, p, decisions, "professional_decision_limit")

        def work():
            return _db("professional.credential.review", lambda: S.credential_review(
                _engine(p), p.db_assertion, str(credential_uid), doc, request_id=rid(request)))
        out = await run_in_threadpool(work)
        audit.emit("professional.credential", action=f"professional.credential.{doc['decision']}", detail="credential " + str(credential_uid),
                   outcome=_outcome(out), replay=out.get("replay") or None, **audit_fields(request))
        return json_response(_envelope(review=out), status_code=201)

    # ---- assignments ----------------------------------------------------------------------------------------------------
    @app.post("/v1/assets/{wsp_id}/inspection-assignments", tags=["professional"], responses=responses, status_code=201,
              summary="[ownership attestation] Assign a credentialed professional to the building for a time box, or withdraw")
    async def assignment(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                         x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096)):
        body = await _json(request)
        doc = {k: body.get(k) for k in ("action", "credential_uid", "valid_until", "scope") if body.get(k) is not None}
        await run_in_threadpool(_limit, p)

        def work():
            _building(wsp_id)
            _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=True)
            return _db("inspection.assign", lambda: S.assign(_engine(p), p.db_assertion, wsp_id, doc,
                                                             allow_development=allow_dev, request_id=rid(request)))
        out = await run_in_threadpool(work)
        audit.emit("inspection.assignment", action=f"inspection.assignment.{out['action']}", wsp_id=wsp_id, outcome=_outcome(out),
                   replay=out.get("replay") or None, **audit_fields(request))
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
        await run_in_threadpool(_limit, p)
        doc = {k: body.get(k) for k in ("credential_uid", "inspected_on", "method", "findings", "scope")}
        doc["idempotency_key"] = body.get("idempotency_key") or idempotency_key

        def work():
            pairs = [_decode(f, C.INSPECTION_CATEGORIES) for f in raw_files]      # one bad file refuses the submission
            if sum(len(d) for d, _ in pairs) > C.MAX_TOTAL_BYTES:
                raise ApiError(413, "body_too_large", f"The files of one inspection total at most {C.MAX_TOTAL_BYTES} bytes")
            _building(wsp_id if isinstance(wsp_id, str) else "")
            # The same subject, key and content ALWAYS name the same inspection, files and objects: a retry after an
            # uncertain answer, and N identical simultaneous requests, are one record — the rest are replays.
            canonical = json.dumps([p.subject, wsp_id, doc, [[r["category"], r["sha256"], r["bytes"], r["media_type"], r.get("gps")]
                                                              for _, r in pairs]], sort_keys=True, separators=(",", ":"), default=str)
            base = uuid.uuid5(_UID_NAMESPACE, hashlib.sha256(canonical.encode("utf-8")).hexdigest())
            inspection_uid = str(base)
            items = [(data, {**rec, "file_uid": str(uuid.uuid5(base, f"file:{n}"))}, str(uuid.uuid5(base, f"object:{n}")))
                     for n, (data, rec) in enumerate(pairs)]

            def exists() -> bool:
                mine = S.professional_read(_engine(p), p.db_assertion, "mine", reason="confirm an inspection submission",
                                           request_id=rid(request))
                return any(i.get("inspection_uid") == inspection_uid for i in mine.get("inspections") or [])
            return _persist("inspection.submit", inspection_uid, items,
                            lambda recs: S.submit(_engine(p), p.db_assertion, wsp_id, {**doc, "inspection_uid": inspection_uid, "files": recs},
                                                  allow_development=allow_dev, request_id=rid(request)), exists)
        out = await run_in_threadpool(work)
        # a replay created no object (the keys are the recorded ones) and discarded none
        audit.emit("inspection.submitted", action="inspection.submit", wsp_id=wsp_id, detail="inspection " + out["inspection_uid"],
                   replay=out.get("replay") or None, outcome=_outcome(out), **audit_fields(request))
        files = [{**f, "location_label": C.LOCATION_LABELS.get(f["location_check"]), "flagged": f["location_check"].startswith("flagged")}
                 for f in out.get("files") or []]
        return json_response(_envelope(wsp_id=wsp_id, inspection={**out, "files": files,
                                                                  "state_label": C.EVIDENCE_STATE_LABELS["submitted"]},
                                       verified=False, gps_tolerance_m=C.GPS_TOLERANCE_M, **_dev(out["development_data"])),
                             status_code=201)       # a replay answers as the original did (replay: true says which it is)

    @app.post("/v1/inspections/{inspection_uid}/transitions", tags=["professional"], responses=responses,
              summary="Change an inspection's evidence state (06 §6.2); professionally_verified needs a verified credential in force")
    async def inspection_transition(inspection_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate)):
        body = await _json(request)
        to, reason = body.get("to"), body.get("reason")
        if to not in C.TRANSITIONS or not isinstance(reason, str):
            raise ApiError(422, "invalid_input", f"to is one of {', '.join(C.TRANSITIONS)}, with a reason")
        await run_in_threadpool(_limit, p, decisions, "professional_decision_limit")

        def work():
            return _db(f"inspection.state.{to}", lambda: S.transition(_engine(p), p.db_assertion, str(inspection_uid), to, reason,
                                                                      request_id=rid(request)))
        out = await run_in_threadpool(work)
        audit.emit("inspection.state", action=f"inspection.state.{to}", detail="inspection " + str(inspection_uid), outcome=_outcome(out),
                   replay=out.get("replay") or None, **audit_fields(request))
        return _envelope(transition={**out, "state_label": C.EVIDENCE_STATE_LABELS.get(out["state"])})

    @app.get("/v1/assets/{wsp_id}/inspections", tags=["professional"], responses=responses,
             summary="The inspections of a building with their evidence files — owner, assigned professional or designated reviewer; audited")
    def inspections(wsp_id: str, request: Request, p: Principal = Depends(authenticate),
                    x_weespas_ownership_attestation: Optional[str] = Header(None, max_length=4096),
                    x_access_reason: Optional[str] = Header(None, max_length=300)):
        _building(wsp_id)
        _attest(p, request, wsp_id, x_weespas_ownership_attestation, required=False)
        out = _db("inspection.read", lambda: S.read(_engine(p), p.db_assertion, wsp_id,
                                                    reason=_reason(x_access_reason, "inspection records view"), request_id=rid(request)))
        audit.emit("inspection.read", action=f"inspection.read.{out['capacity']}", wsp_id=wsp_id, **audit_fields(request))
        return _envelope(wsp_id=wsp_id, capacity=out["capacity"], inspections=[_shape_inspection(i) for i in out["inspections"]],
                         assignments=out.get("assignments"), gps_tolerance_m=out["gps_tolerance_m"],
                         evidence_states=C.EVIDENCE_STATE_LABELS, access_matrix=C.ACCESS_MATRIX, audited=True,
                         **_dev(out["development_data"]))

    @app.get("/v1/evidence/{file_uid}", tags=["professional"], responses=responses,
             summary="One evidence file — per category (C2 holder / reviewer; C3 owner / assigned, reviewer break-glass; C5 owner / assigned / reviewer); audited; integrity-checked")
    def evidence_file(file_uid: uuid.UUID, request: Request, p: Principal = Depends(authenticate),
                      break_glass: bool = Query(False), x_access_reason: Optional[str] = Header(None, max_length=300)):
        if break_glass and len((x_access_reason or "").strip()) < 10:
            # a break-glass read states ITS OWN reason: the default reason of an ordinary read never stands in for it
            raise ApiError(422, "invalid_input", "A break-glass read states its reason in X-Access-Reason (at least 10 characters)",
                           audit={"reason": "break_glass_reason_missing", "action": "evidence.file.read"})
        st = _store()
        meta = _db("evidence.file.read", lambda: S.file_access(_engine(p), p.db_assertion, str(file_uid),
                                                               reason=_reason(x_access_reason, "evidence file view"),
                                                               break_glass=break_glass, request_id=rid(request)))
        try:
            data = st.get(meta["storage_key"], meta["sha256"])
        except IntegrityError as exc:
            audit.emit("evidence.integrity", action="evidence.file.read", detail="file " + str(file_uid) + ": " + str(exc), outcome="integrity_failure", **audit_fields(request))
            raise ApiError(500, "evidence_integrity_failure", "The stored evidence file does not match the SHA-256 recorded at upload") from None
        except StoreUnavailable as exc:
            raise _store_down(exc, "evidence.file.read") from None
        audit.emit("evidence.read", action=f"evidence.file.read.{meta['capacity']}", detail="file " + str(file_uid), **audit_fields(request))
        # Always a download of the STORED type: never rendered in the page's origin, never re-interpreted by the browser
        return Response(content=data, media_type=meta["media_type"], headers={
            "Content-Disposition": f'attachment; filename="evidence-{meta["file_uid"]}"', "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "no-store", "X-Evidence-SHA256": meta["sha256"], "X-Evidence-Category": meta["category"],
            "X-Development-Data": "true" if meta.get("development_data") else "false"})

    # ---- readiness of the M13 write path (no session; touches no record; cached) ----------------------------------------
    ready_cache, ready_lock = {"at": None, "body": None, "status": 503}, threading.Lock()

    def evidence_ready() -> tuple[bool, dict]:
        if store is None:
            ok, state = False, "not configured"
        else:
            ok, state = store.ready(2 * C.MAX_TOTAL_BYTES)
        if not ok and settings.production and state != "not configured":
            logger.warning("twin.api.evidence_store.not_ready state=%s", state)
            state = "unavailable"
        return ok, {"evidence_store": {"ok": ok, "state": state},
                    "professional_path": {"ok": review_engine is not None},
                    "rate_limit": {"ok": True, "shared_across_processes": limits.is_shared(writes)}}
    app.state.evidence_ready = evidence_ready             # for /readyz (twin/api/app.py)

    @app.get("/readyz/evidence", tags=["service"],
             summary="Readiness of the professional evidence path: the evidence store can take an upload now")
    def readyz_evidence():
        now = time.monotonic()
        with ready_lock:
            if ready_cache["at"] is not None and now - ready_cache["at"] < READY_CACHE_S:
                return json_response(ready_cache["body"], status_code=ready_cache["status"])
        ok, checks = evidence_ready()
        ok = ok and review_engine is not None
        body, status = {"status": "ready" if ok else "not_ready", "checks": checks}, 200 if ok else 503
        with ready_lock:
            ready_cache.update(at=now, body=body, status=status)
        return json_response(body, status_code=status)
