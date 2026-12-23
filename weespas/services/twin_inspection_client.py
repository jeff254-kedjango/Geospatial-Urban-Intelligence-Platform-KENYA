"""Server-side client of the Twin's M13 routes that a building OWNER uses (twin/api/inspection.py): assigning a
professional to the building for a time box, withdrawing the assignment, reading the building's inspections with their
history and evidence list, opening one evidence file, contesting a verified inspection.

Nothing is implemented twice: the session token, the OWNERSHIP ATTESTATION, the bounded transport and the mapping of the
twin's refusals are those of services/twin_condition_client.py (M12) — this module only names the M13 paths. Weespas is
the ownership authority; the twin's database decides everything else (who is assigned, which credential is in force,
which file may be read) and records every read.

The evidence bytes are never stored here and never given a public URL: they pass through one authorised request.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional
from urllib.parse import quote

from PE.weespas.services import twin_condition_client as base
from PE.weespas.services.twin_condition_client import TwinConditionError

ASSIGN_TIMEOUT_S = 10.0
EVIDENCE_TIMEOUT_S = 20.0
EVIDENCE_MAX_BYTES = 5 * 1024 * 1024          # the twin's own per-file limit (PE.twin.inspection.contract.MAX_FILE_BYTES)
REASON_HEADER = "X-Access-Reason"
OWNER_READ_REASON = "owner view in the Weespas property owner area"
EVIDENCE_MEDIA_TYPES = ("image/jpeg", "image/png", "application/pdf", "text/csv")


def _owner_headers(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, extra: Optional[dict] = None) -> dict:
    return base._headers(sub, sid, epoch, wsp_id, property_id, extra)


def inspections(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str) -> dict:
    """The owner's AUDITED read: inspections (state, credential summary, evidence list, history) and assignments."""
    return base._answer(base._request("GET", base._asset(wsp_id) + "/inspections",
                                      headers=_owner_headers(sub, sid, epoch, wsp_id, property_id, {REASON_HEADER: OWNER_READ_REASON})))


def assignment(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, document: dict) -> dict:
    """`document`: {action: assign | withdraw, credential_uid, scope[, valid_until]} — the twin's own contract."""
    return base._answer(base._request("POST", base._asset(wsp_id) + "/inspection-assignments", timeout=ASSIGN_TIMEOUT_S,
                                      data=json.dumps(document).encode("utf-8"),
                                      headers=_owner_headers(sub, sid, epoch, wsp_id, property_id, {"Content-Type": "application/json"})))


def credential_summary(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, credential_uid: str) -> dict:
    """The public summary of ONE credential an owner was given the reference of (profession, body, registration number,
    verified / in force) — the twin's audited owner lookup. A twin without that read answers 404: the caller shows
    "no summary" and nothing is guessed."""
    return base._answer(base._request("GET", f"{base._asset(wsp_id)}/inspection-credentials/{quote(credential_uid, safe='')}",
                                      headers=_owner_headers(sub, sid, epoch, wsp_id, property_id, {REASON_HEADER: OWNER_READ_REASON})))


def contest(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, inspection_uid: str, reason: str) -> dict:
    return base._answer(base._request("POST", f"/v1/inspections/{quote(inspection_uid, safe='')}/transitions",
                                      data=json.dumps({"to": "contested", "reason": reason}).encode("utf-8"),
                                      headers=_owner_headers(sub, sid, epoch, wsp_id, property_id, {"Content-Type": "application/json"})))


def evidence_file(sub: str, sid: Optional[str], epoch: int, wsp_id: str, property_id: str, file_uid: str) -> dict:
    """One evidence file's bytes for the owner: {content, media_type, sha256, category, development_data}.

    The twin authorises the read against the owner's link to the FILE's building (and records it); it recomputes the
    SHA-256 before it answers. This side checks the bytes AGAIN against the hash the twin states and refuses a body that
    is too large, of an unexpected type, or that does not match — an owner is never handed bytes nobody vouches for."""
    resp = base._request("GET", f"/v1/evidence/{quote(file_uid, safe='')}", timeout=EVIDENCE_TIMEOUT_S, stream=True,
                         headers={**_owner_headers(sub, sid, epoch, wsp_id, property_id, {REASON_HEADER: OWNER_READ_REASON}),
                                  "Accept": "*/*"})
    try:
        if resp.status_code != 200:
            return base._answer(resp, ok=())                 # raises the twin's own refusal (403 / 404 / 5xx → mapped)
        declared = resp.headers.get("Content-Length")
        if declared is not None and declared.isdigit() and int(declared) > EVIDENCE_MAX_BYTES:
            raise TwinConditionError(502, "twin-malformed", "The building registry returned an evidence file that is too large")
        parts, size = [], 0
        for chunk in resp.iter_content(64 * 1024):
            size += len(chunk)
            if size > EVIDENCE_MAX_BYTES:
                raise TwinConditionError(502, "twin-malformed", "The building registry returned an evidence file that is too large")
            parts.append(chunk)
    finally:
        resp.close()
    content = b"".join(parts)
    media = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    sha = (resp.headers.get("X-Evidence-SHA256") or "").strip().lower()
    if media not in EVIDENCE_MEDIA_TYPES or len(sha) != 64 or hashlib.sha256(content).hexdigest() != sha:
        raise TwinConditionError(502, "evidence-integrity", "The evidence file did not match the SHA-256 recorded when it was uploaded; it is not shown")
    return {"content": content, "media_type": media, "sha256": sha, "category": resp.headers.get("X-Evidence-Category") or "",
            "development_data": (resp.headers.get("X-Development-Data") or "").lower() == "true"}
