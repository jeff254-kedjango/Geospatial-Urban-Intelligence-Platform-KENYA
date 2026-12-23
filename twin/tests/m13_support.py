"""M13 test support: SYNTHETIC professionals, credentials, reviewers, assignments and inspections in disposable twin
databases. Every account, registration number, file and position made here is a TEST FIXTURE — no real professional,
registration, building or photograph. The credential reviewer designation is written with the migration credential,
"TEST FIXTURE" in its row, as the Owner would designate a real reviewer; no real account is designated."""
from __future__ import annotations

import datetime as dt
import math
import uuid

from sqlalchemy import text

from . import m12_support as S12
from .m12_support import OTHER_OWNER, OWNER, STRANGER  # noqa: F401

INSPECTOR, OTHER_PRO, FORMER_PRO = "weespas-pro-0301", "weespas-pro-0302", "weespas-pro-0303"
REVIEWER, PLAIN_STAFF = "weespas-staff-0401", "weespas-staff-0402"
PRO_ROLE = "user"                 # the session role of a professional (Weespas `professional` is an extra role, not here)
TODAY = dt.date.today()

call = S12.call
owner_engine = S12.owner_engine
make_buildings = S12.make_buildings


def designate_reviewer(db, subject: str = REVIEWER, *, action: str = "designate") -> None:
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
                           "VALUES (:s, 'credential_review', :a, 'TEST FIXTURE: stands in for the Project Owner (synthetic account)', "
                           "'TEST-ONLY')"), {"s": subject, "a": action})
    finally:
        eng.dispose()


def file_rec(category: str = "inspection_report", media_type: str | None = None, *, gps: tuple | None = None,
             sha: str | None = None, nbytes: int = 2048) -> dict:
    media_type = media_type or {"site_photo": "image/jpeg", "inspection_report": "application/pdf",
                                "measurement_record": "text/csv", "credential_document": "application/pdf"}[category]
    rec = {"file_uid": str(uuid.uuid4()), "storage_key": str(uuid.uuid4()), "category": category, "media_type": media_type,
           "sha256": sha if sha is not None else uuid.uuid4().hex * 2, "bytes": nbytes}
    if gps is not None:
        rec["gps"] = {"lon": gps[0], "lat": gps[1]}
    return rec


def credential(eng, subject: str = INSPECTOR, *, expires_on: dt.date | None = None, number: str | None = None,
               body: str = "Engineers Board of Kenya (TEST FIXTURE)", allow_development: bool = True, file: dict | None = None):
    doc = {"credential_uid": str(uuid.uuid4()), "profession": "structural_engineer", "body": body,
           "registration_number": number or f"TEST/{uuid.uuid4().hex[:8]}",
           "expires_on": str(expires_on or TODAY + dt.timedelta(days=730)), "file": file or file_rec("credential_document")}
    out = call(eng, "SELECT twin_professional_credential_submit(CAST(:d AS jsonb), :a, 'req-cred')",
               {"d": _j(doc), "a": allow_development}, subject, PRO_ROLE)
    DOCUMENT_OF[out["credential_uid"]] = doc["file"]["file_uid"]
    return out


DOCUMENT_OF: dict = {}            # credential_uid → the file_uid of its document (credentials made by credential())


def open_document(eng, credential_uid: str, reviewer: str = REVIEWER, *, role: str = "staff") -> bool:
    """What a reviewer does before a verification by document review (twin 0031, M13-H14): read the credential's
    document through the audited function. False when the read is refused (a caller the test expects to be refused
    at the decision gets ITS refusal there, not this one)."""
    from sqlalchemy.exc import DBAPIError
    try:
        call(eng, "SELECT twin_evidence_file_access(CAST(:f AS uuid), 'TEST FIXTURE: document opened for review', false, 'req-review-read')",
             {"f": DOCUMENT_OF[credential_uid]}, reviewer, role)
        return True
    except (DBAPIError, KeyError):
        return False


def review(eng, credential_uid: str, decision: str = "verified", *, reviewer: str = REVIEWER, role: str = "staff",
           method: str = "document_review", reverify_by: dt.date | None = None, reason: str = "TEST FIXTURE review",
           open_first: bool = True):
    doc = {"decision": decision, "method": method, "reason": reason}
    if decision == "verified":
        doc["reverify_by"] = str(reverify_by or TODAY + dt.timedelta(days=365))
        if method == "document_review" and open_first:
            open_document(eng, credential_uid, reviewer, role=role)       # the legitimate flow: the document is read first
    return call(eng, "SELECT twin_professional_credential_review(CAST(:c AS uuid), CAST(:d AS jsonb), 'req-review')",
                {"c": credential_uid, "d": _j(doc)}, reviewer, role)


def assign(eng, wsp_id: str, credential_uid: str, *, owner: str = OWNER, action: str = "assign", days: float = 7,
           scope: str = "external walls and roof (TEST FIXTURE)", allow_development: bool = True):
    doc = {"action": action, "credential_uid": credential_uid, "scope": scope}
    if action == "assign":
        doc["valid_until"] = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=days)).isoformat()
    return call(eng, "SELECT twin_inspection_assign(:w, CAST(:d AS jsonb), :a, 'req-assign')",
                {"w": wsp_id, "d": _j(doc), "a": allow_development}, owner, "user")


def inspection_doc(credential_uid: str, files: list[dict] | None = None, **kw) -> dict:
    doc = {"inspection_uid": str(uuid.uuid4()), "idempotency_key": "insp-" + uuid.uuid4().hex, "credential_uid": credential_uid,
           "inspected_on": str(TODAY - dt.timedelta(days=1)), "method": "visual_external",
           "findings": "Hairline cracking at the north-east corner (TEST FIXTURE finding).", "scope": "external walls (TEST FIXTURE)",
           "files": files if files is not None else [file_rec("inspection_report")]}
    doc.update(kw)
    return doc


def submit(eng, wsp_id: str, doc: dict, subject: str = INSPECTOR, *, role: str = PRO_ROLE, allow_development: bool = True):
    return call(eng, "SELECT twin_inspection_submit(:w, CAST(:d AS jsonb), :a, 'req-inspect')",
                {"w": wsp_id, "d": _j(doc), "a": allow_development}, subject, role)


def transition(eng, inspection_uid: str, to: str, subject: str = INSPECTOR, *, role: str = PRO_ROLE, reason: str = "TEST FIXTURE"):
    return call(eng, "SELECT twin_inspection_transition(CAST(:i AS uuid), :t, :r, 'req-transition')",
                {"i": inspection_uid, "t": to, "r": reason}, subject, role)


def read(eng, wsp_id: str, subject: str, *, role: str = "user", reason: str = "TEST FIXTURE read"):
    return call(eng, "SELECT twin_inspection_read(:w, :r, 'req-read')", {"w": wsp_id, "r": reason}, subject, role)


def file_access(eng, file_uid: str, subject: str, *, role: str = "user", reason: str = "TEST FIXTURE file read",
                break_glass: bool = False):
    return call(eng, "SELECT twin_evidence_file_access(CAST(:f AS uuid), :r, :b, 'req-file')",
                {"f": file_uid, "r": reason, "b": break_glass}, subject, role)


def professional_read(eng, section: str, subject: str, *, role: str = PRO_ROLE):
    return call(eng, "SELECT twin_professional_read(:s, 'TEST FIXTURE read', 'req-pro')", {"s": section}, subject, role)


def centroid(db, wsp_id: str) -> tuple[float, float]:
    eng = db.migration_engine()
    try:
        with eng.connect() as c:
            r = c.execute(text("SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a "
                               "JOIN asset_geometry_version v USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL"),
                          {"w": wsp_id}).one()
        return float(r[0]), float(r[1])
    finally:
        eng.dispose()


def east_of(point: tuple[float, float], metres: float) -> tuple[float, float]:
    lon, lat = point
    return lon + metres / (111_320.0 * math.cos(math.radians(lat))), lat


def scene(db, eng, *, verified: bool = True) -> dict:
    """One owned building (link in force for OWNER), a credential for INSPECTOR (verified by REVIEWER unless
    verified=False) and an assignment of INSPECTOR to the building."""
    w = make_buildings(db, 1)[0]
    S12.attest(eng, w, OWNER)
    cred = credential(eng)["credential_uid"]
    rv = review(eng, cred) if verified else None
    asg = assign(eng, w, cred)
    return {"wsp": w, "credential": cred, "review": rv, "assignment": asg}


def _j(doc) -> str:
    import json
    return json.dumps(doc, sort_keys=True, separators=(",", ":"))
