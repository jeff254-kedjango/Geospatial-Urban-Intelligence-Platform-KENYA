"""M17-B — explicit, purpose-bound, revocable location consent, enforced by the server (24 §3;
docs/insar-city-digital-twin/m17/m17-location-data-flow.md).

  * A location is accepted only under a CURRENT `granted` decision for its purpose: the account's latest decision
    when the person is signed in, otherwise the session's (the device before sign-in). No decision, or an older
    notice version, or a later `declined` / `manual` / `revoked`: refused (`location_consent_required`).
  * Precision: 2 decimals (~1.1 km) — coarse by default (OD-42 safe default; 24 §3.1 "coarse location when precise
    coordinates are unnecessary"). The coordinates are coarsened HERE, whatever the client sent.
  * Revocation: the person's stored browser positions (this session, and every session of the account) are deleted
    in the same transaction; the choice itself stays recorded (append-only).
  * Never used to choose a language (AC-17A-2), never derived from a VPN-exit IP as "your location".
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from PE.weespas.models.analytics import UserSession
from PE.weespas.models.location_consent import DECISIONS, PURPOSES, LocationConsentEvent

# The notice text's version (the frontend shows the notice of this version; changing a word = a new version).
NOTICE_VERSION = "2026-12-23"
PRECISION = 2


class ConsentError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def coarsen(value: float) -> float:
    return round(float(value), PRECISION)


def _subjects(user_id: Optional[str], session_id: Optional[str]) -> list[tuple[str, str]]:
    out = []
    if user_id:
        out.append(("user", str(user_id)))
    if session_id:
        out.append(("session", str(session_id)))
    return out


def record(db: Session, *, purpose: str, decision: str, notice_version: str, user_id: Optional[str],
           session_id: Optional[str], area: Optional[str] = None) -> dict:
    """Record one decision for the account (when signed in) AND the session. `revoked` deletes the stored browser
    positions at once. Commits."""
    if purpose not in PURPOSES:
        raise ConsentError("unknown_purpose", f"purpose must be one of {', '.join(PURPOSES)}")
    if decision not in DECISIONS:
        raise ConsentError("unknown_decision", f"decision must be one of {', '.join(DECISIONS)}")
    if decision == "granted" and notice_version != NOTICE_VERSION:
        raise ConsentError("notice_outdated", "the location notice changed: show the current notice again")
    area = (area or "").strip()[:80] or None
    if decision == "manual" and not area:
        raise ConsentError("area_required", "a manual choice names its area")
    if decision != "manual":
        area = None
    subjects = _subjects(user_id, session_id)
    if not subjects:
        raise ConsentError("no_subject", "no session")
    for kind, sid in subjects:
        db.add(LocationConsentEvent(subject_kind=kind, subject_id=sid, purpose=purpose, decision=decision,
                                    notice_version=notice_version or NOTICE_VERSION, area=area))
    deleted = 0
    if decision in ("revoked", "declined", "manual"):
        deleted = _delete_positions(db, user_id, session_id)
    db.commit()
    return {"purpose": purpose, "decision": decision, "notice_version": notice_version, "positions_deleted": deleted}


def _delete_positions(db: Session, user_id: Optional[str], session_id: Optional[str]) -> int:
    conds = []
    if session_id:
        conds.append(UserSession.id == session_id)
    if user_id:
        conds.append(UserSession.user_id == user_id)
    if not conds:
        return 0
    return db.query(UserSession).filter(or_(*conds), UserSession.geo_source == "browser").update(
        {UserSession.geo_lat: None, UserSession.geo_lng: None, UserSession.geo_source: None},
        synchronize_session=False)


def current(db: Session, *, purpose: str, user_id: Optional[str], session_id: Optional[str]) -> dict:
    """The decision in force: the account's latest when signed in (it follows the person across devices), otherwise
    the session's. {"decision", "notice_version", "area", "current_notice", "granted"}."""
    for kind, sid in _subjects(user_id, session_id):
        row = (db.query(LocationConsentEvent)
               .filter(LocationConsentEvent.subject_kind == kind, LocationConsentEvent.subject_id == sid,
                       LocationConsentEvent.purpose == purpose)
               .order_by(LocationConsentEvent.created_at.desc(), LocationConsentEvent.id.desc()).first())
        if row is not None:
            granted = row.decision == "granted" and row.notice_version == NOTICE_VERSION
            return {"decision": row.decision, "notice_version": row.notice_version, "area": row.area,
                    "current_notice": NOTICE_VERSION, "granted": granted}
    return {"decision": None, "notice_version": None, "area": None, "current_notice": NOTICE_VERSION,
            "granted": False}


def require(db: Session, *, purpose: str, user_id: Optional[str], session_id: Optional[str]) -> None:
    if not current(db, purpose=purpose, user_id=user_id, session_id=session_id)["granted"]:
        raise ConsentError("location_consent_required",
                           "Weespas uses your device location only after you choose \"Allow location\"")
