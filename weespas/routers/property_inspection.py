"""M13 — the building OWNER's side of professional verification (the Weespas door to twin/api/inspection.py).

    GET  /properties/{property_id}/inspections                               the owner's view of the linked building:
                                                                             assignments (scope, validity, state) and
                                                                             inspections (state, credential summary,
                                                                             evidence list, history) — an audited read
    GET  /properties/{property_id}/inspections/credentials/{credential_uid}  the public summary of a credential whose
                                                                             reference the professional gave the owner
    POST /properties/{property_id}/inspections/assignments                   assign | renew | withdraw a professional
    GET  /properties/{property_id}/inspections/evidence/{file_uid}           one evidence file's bytes (owner; audited;
                                                                             integrity-checked; never a public URL)
    POST /properties/{property_id}/inspections/{inspection_uid}/contest      contest a professionally verified inspection

WHO. Exactly the rule of the building-condition door (routers/property_condition.py): the listing's OWNING AGENT only
(services/auth_service.verify_property_owner_only — no admin / staff bypass; 404 unknown listing, 403 anyone else, the
refusal recorded in the document access log), for the building the listing is LINKED to; Weespas then signs the
short-lived ownership attestation (services/twin_condition_client.py) and the twin's database decides the rest.

HOW AN OWNER NAMES A PROFESSIONAL. There is no directory of professionals: a credential is C2 personal data that only
its holder and a designated reviewer read (06 §2, §3; twin/inspection/contract.py ACCESS_MATRIX). The professional gives
the owner their CREDENTIAL REFERENCE (shown in "My professional record" of the Twin workbench); the owner enters it here.
Nothing can be searched, listed or guessed: the reference is a random 122-bit identifier.

TIME BOX. An assignment always ends (06 §3 "time-boxed"): `valid_until` is required, in the future, and at most
MAX_ASSIGNMENT_DAYS ahead — one year, the longest re-verification interval of a credential (an assignment that outlived
every verification would grant nothing, and an end date of "never" is not a time box). Renewing records a NEW time box
(the twin keeps every row; the latest decides); withdrawing ends access at once and records the owner's reason.

RATE LIMITS. Per owner, fixed window, in Redis (services/entitlement_service.check_rate_limit — the limiter of the other
Weespas doors that fan out to a service): writes WRITES_PER_MINUTE, evidence files FILES_PER_MINUTE. The twin applies its
own per-subject limit behind this one.

An inspection is not a structural-safety certification: every answer carries the twin's disclaimer and, on the
development tap, the "Development data" label; a production Weespas refuses a development answer (the two-tap rule).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Path as PathParam, Response, status
from sqlalchemy.orm import Session

from PE.weespas.core.database import get_db
from PE.weespas.models.property_document_security import ACTION_OWNER_VIEW, ACTION_UPLOAD, OUTCOME_ALLOWED
from PE.weespas.models.user import User
from PE.weespas.routers.property_condition import NOT_LINKED, _http, _owned_building, _require_linked, _session, _tap
from PE.weespas.services import entitlement_service
from PE.weespas.services import property_document_service as documents
from PE.weespas.services import twin_condition_client as twin
from PE.weespas.services import twin_identity_client as tic
from PE.weespas.services import twin_inspection_client as inspection
from PE.weespas.services.auth_service import require_agent

router = APIRouter()

MAX_ASSIGNMENT_DAYS = 366
WRITES_PER_MINUTE = 20
FILES_PER_MINUTE = 120
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_ACTIONS = ("assign", "renew", "withdraw")
_EXT = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf", "text/csv": "csv"}
NO_STORE = {"Cache-Control": "no-store"}


def _invalid(message: str) -> HTTPException:
    return HTTPException(status_code=422, headers=NO_STORE,
                         detail={"code": "invalid_input", "message": message})


def _uuid(value, what: str) -> str:
    text = str(value or "").strip().lower()
    if not _UUID.match(text):
        raise _invalid(f"{what} is not a valid reference (36 characters, as the professional or the record shows it).")
    return text


def _text(value, what: str) -> str:
    text = " ".join(str(value or "").split())
    if not 3 <= len(text) <= 500:
        raise _invalid(f"{what} is required (3 to 500 characters).")
    return text


def _valid_until(value) -> str:
    """An ISO-8601 instant with a zone, in the future and at most MAX_ASSIGNMENT_DAYS ahead."""
    try:
        when = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        raise _invalid("An assignment is time-boxed: state the date and time it ends.") from None
    if when.tzinfo is None:
        raise _invalid("The end of the assignment must state its time zone.")
    now = datetime.now(timezone.utc)
    if when <= now:
        raise _invalid("The end of the assignment must be in the future.")
    if when > now + timedelta(days=MAX_ASSIGNMENT_DAYS):
        raise _invalid("An assignment lasts at most one year; it can be renewed.")
    return when.astimezone(timezone.utc).isoformat()


def _throttle(action: str, user: User, max_hits: int) -> None:
    if not entitlement_service.check_rate_limit(action, str(user.id), max_hits=max_hits, window_seconds=60):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, headers={**NO_STORE, "Retry-After": "60"},
                            detail={"code": "rate_limited", "message": "Too many requests. Wait a minute and try again."})


def _call(fn, *args):
    try:
        return fn(*args)
    except twin.TwinConditionError as exc:
        raise _http(exc) from None


@router.get("/properties/{property_id}/inspections", tags=["Property inspections"],
            summary="Assignments and inspections of the building of a property (owner only; audited at the building registry)")
def get_inspections(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                    current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    if not wsp_id:
        return {"property_id": prop.id, "linked": False, "link_status": state, "not_linked": NOT_LINKED,
                "configured": twin.configured()}
    payload = _tap(_call(inspection.inspections, *_session(current_user), wsp_id, prop.id))
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, detail="inspection_read")
    db.commit()
    return {"property_id": prop.id, "linked": True, "link_status": state, "configured": True,
            "max_assignment_days": MAX_ASSIGNMENT_DAYS, **payload}


@router.get("/properties/{property_id}/inspections/credentials/{credential_uid}", tags=["Property inspections"],
            summary="The public summary of a credential the owner was given the reference of (owner only)")
def get_credential_summary(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                           credential_uid: str = PathParam(..., max_length=64, description="The credential reference"),
                           current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    """`available: false` when the building registry has no summary for this reference (an unknown reference, or a
    registry without the owner lookup): nothing is guessed, and assigning still states whether the credential is in force."""
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    uid = _uuid(credential_uid, "The credential reference")
    _throttle("inspection_owner_write", current_user, WRITES_PER_MINUTE)       # a lookup is an attempt: the same budget
    try:
        payload = _tap(inspection.credential_summary(*_session(current_user), wsp_id, prop.id, uid))
    except twin.TwinConditionError as exc:
        if exc.status in (404, 422):
            return {"property_id": prop.id, "credential_uid": uid, "available": False}
        raise _http(exc) from None
    summary = payload.get("credential") if isinstance(payload, dict) else None
    if not isinstance(summary, dict):
        return {"property_id": prop.id, "credential_uid": uid, "available": False}
    # only the fields an owner needs to recognise the registration: never the holder's account, never a document
    keep = ("profession", "body", "registration_number", "expires_on", "in_force", "verified_at", "verification_method",
            "reverify_by", "state", "development_data")
    return {"property_id": prop.id, "credential_uid": uid, "available": True,
            "credential": {k: summary.get(k) for k in keep if k in summary},
            **{k: payload.get(k) for k in ("development_data", "development_label", "development_note", "disclaimer", "verification_note")}}


@router.post("/properties/{property_id}/inspections/assignments", status_code=status.HTTP_201_CREATED,
             tags=["Property inspections"], summary="Assign, renew or withdraw a professional for the building (owner only)")
def post_assignment(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                    body: dict = Body(..., description="{action: assign | renew | withdraw, credential_uid, scope + valid_until (assign, renew) | reason (withdraw)}"),
                    current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    """An assignment lets ONE professional, named by the credential reference they gave the owner, submit inspections of
    this building until `valid_until`. It grants nothing while the credential is not verified and in force (the answer
    says so). `withdraw` ends it at once."""
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_UPLOAD)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    action = body.get("action") if isinstance(body, dict) else None
    if action not in _ACTIONS:
        raise _invalid("action is one of: assign, renew, withdraw.")
    document = {"action": "withdraw" if action == "withdraw" else "assign",
                "credential_uid": _uuid(body.get("credential_uid"), "The credential reference")}
    if action == "withdraw":
        # the twin's assignment record has ONE free text (scope): on a withdrawal row it holds the owner's reason
        document["scope"] = _text(body.get("reason"), "The reason for withdrawing")
    else:
        document["scope"] = _text(body.get("scope"), "The scope of the inspection")
        document["valid_until"] = _valid_until(body.get("valid_until"))
    _throttle("inspection_owner_write", current_user, WRITES_PER_MINUTE)
    out = _tap(_call(inspection.assignment, *_session(current_user), wsp_id, prop.id, document))
    documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, detail=f"inspection_assignment_{action}")
    db.commit()
    return {"property_id": prop.id, "requested_action": action, **out}


@router.post("/properties/{property_id}/inspections/{inspection_uid}/contest", tags=["Property inspections"],
             summary="Contest a professionally verified inspection of the building (owner only)")
def post_contest(response: Response, property_id: str = PathParam(..., description="Property UUID"),
                 inspection_uid: str = PathParam(..., max_length=64), body: dict = Body(..., description="{reason}"),
                 current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_UPLOAD)
    response.headers["Cache-Control"] = "no-store"
    wsp_id = _require_linked(wsp_id, state)
    uid = _uuid(inspection_uid, "The inspection reference")
    reason = _text(body.get("reason") if isinstance(body, dict) else None, "The reason for contesting")
    _throttle("inspection_owner_write", current_user, WRITES_PER_MINUTE)
    # the twin decides in the capacity "owner" from the ownership link of THIS building: renew it for this request first
    view = _tap(_call(inspection.inspections, *_session(current_user), wsp_id, prop.id))
    if uid not in {i.get("inspection_uid") for i in view.get("inspections") or [] if isinstance(i, dict)}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, headers=NO_STORE,
                            detail={"code": "not_found", "message": "No inspection of this building has this reference."})
    out = _call(inspection.contest, *_session(current_user), wsp_id, prop.id, uid, reason)
    documents.record_access(db, ACTION_UPLOAD, OUTCOME_ALLOWED, property_id=prop.id, detail="inspection_contested")
    db.commit()
    return {"property_id": prop.id, **out}


@router.get("/properties/{property_id}/inspections/evidence/{file_uid}", tags=["Property inspections"],
            summary="One evidence file of an inspection of the building (owner only; audited; integrity-checked)",
            response_class=Response)
def get_evidence_file(property_id: str = PathParam(..., description="Property UUID"),
                      file_uid: str = PathParam(..., max_length=64),
                      current_user: User = Depends(require_agent), db: Session = Depends(get_db)):
    """The bytes are served as an attachment with `no-store` and `nosniff`; the page shows an image from a blob URL after
    re-checking its SHA-256 against the recorded one. The file must belong to an inspection of THIS listing's building."""
    prop, wsp_id, state = _owned_building(db, property_id, current_user, ACTION_OWNER_VIEW)
    wsp_id = _require_linked(wsp_id, state)
    uid = _uuid(file_uid, "The file reference")
    _throttle("inspection_owner_file", current_user, FILES_PER_MINUTE)
    # the owner's audited read of THIS building (it also renews the ownership link the twin authorises the file by):
    # a file of another building — even one the caller owns — is not served through this listing
    view = _tap(_call(inspection.inspections, *_session(current_user), wsp_id, prop.id))
    known = {f.get("file_uid"): f for i in view.get("inspections") or [] if isinstance(i, dict)
             for f in i.get("files") or [] if isinstance(f, dict)}
    recorded = known.get(uid)
    if recorded is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, headers=NO_STORE,
                            detail={"code": "not_found", "message": "No evidence file of this building has this reference."})
    got = _call(inspection.evidence_file, *_session(current_user), wsp_id, prop.id, uid)
    if got["sha256"] != recorded.get("sha256"):
        raise _http(twin.TwinConditionError(502, "evidence-integrity",
                                            "The evidence file did not match the SHA-256 recorded when it was uploaded; it is not shown"))
    if tic.production() and got["development_data"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, headers=NO_STORE, detail={
            "code": "development_data_refused", "message": "The building registry answered with development data; it is not shown in production."})
    documents.record_access(db, ACTION_OWNER_VIEW, OUTCOME_ALLOWED, property_id=prop.id, detail="inspection_evidence_read")
    db.commit()
    return Response(content=got["content"], media_type=got["media_type"], headers={
        **NO_STORE, "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": f'attachment; filename="inspection-evidence-{uid}.{_EXT[got["media_type"]]}"'})
