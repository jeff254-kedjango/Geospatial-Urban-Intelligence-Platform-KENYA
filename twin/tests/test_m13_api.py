"""M13 through the twin API, against a disposable PostgreSQL + PostGIS database with the real restricted credentials and a
real evidence store on disk (twin/api/inspection.py; twin 0029):

  * the journey: a professional records a credential with its document → a designated reviewer verifies it → the owner
    assigns the professional (ownership attestation) → the professional submits an inspection with a photo (EXIF GPS), a
    report and a measurement record → a reviewer takes it under review → the professional attests it → the owner reads
    it and downloads its files;
  * 05 §6.9 at the API: the SHA-256 is computed from the bytes received (a declared hash that disagrees is refused);
    the media type is read from the content; the photo's position comes from its EXIF block and the database flags
    one taken more than 100 m away; a stored object that no longer matches its hash is refused on download;
  * M13-CORE-2 at the API: per category, who receives the bytes and who gets 403.

The session authority is the test stand-in of api_support.py; building identities are DEVELOPMENT identities (admitted
from an artificial fixture run); every account, credential, photo and document is SYNTHETIC."""
from __future__ import annotations

import base64
import datetime as dt
import uuid

import pytest

from PE.twin.condition import attestation as AT
from PE.twin.inspection import contract as C
from PE.twin.inspection import files as F

from . import m12_support as S12
from . import m13_support as S
from .api_support import Api, keys, mint  # noqa: F401
from .m13_support import INSPECTOR, OTHER_PRO, OWNER, PLAIN_STAFF, REVIEWER, STRANGER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

PDF = b"%PDF-1.4\n% SYNTHETIC TEST FIXTURE - not a real report\n%%EOF\n"
CSV = b"point,crack_width_mm\nNE-1,0.3\n"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Pros(Api):
    def __init__(self, ops, keys, root, **kw):
        kw["env"] = {"TWIN_API_CONTRIBUTIONS_PER_MINUTE": "1000", "TWIN_EVIDENCE_ROOT": str(root), **(kw.get("env") or {})}
        super().__init__(ops, keys, **kw)
        for sub, role in ((OWNER, "agent"), (INSPECTOR, "user"), (OTHER_PRO, "user"), (REVIEWER, "staff"), (PLAIN_STAFF, "staff")):
            self.authority.account(sub, role)
        self.root = root

    def h(self, sub: str, wsp: str | None = None, **extra) -> dict:
        role = self.authority.accounts[sub]["role"]
        out = {"Authorization": "Bearer " + mint(self.keys, sub, role=role), **extra}
        if wsp is not None:
            out[AT.HEADER] = S12.ownership_attestation(self.keys, sub, wsp)
        return out


@pytest.fixture
def api(ops, keys, tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    a = Pros(ops, keys, root)
    S.designate_reviewer(ops.db)
    yield a
    a.close()


@pytest.fixture
def building(api):
    return api.ops.admit(api.ops.candidate("FAR")).wsp_id


def err(r) -> tuple:
    return r.status_code, r.json()["error"]["code"]


def credential(api, sub=INSPECTOR, verify=True) -> str:
    r = api.client.post("/v1/professional/credentials", headers=api.h(sub), json={
        "profession": "structural_engineer", "body": "Engineers Board of Kenya (TEST FIXTURE)",
        "registration_number": "TEST/" + uuid.uuid4().hex[:6], "expires_on": str(S.TODAY + dt.timedelta(days=700)),
        "document": {"content_base64": b64(PDF)}})
    assert r.status_code == 201, r.text
    uid = r.json()["credential"]["credential_uid"]
    if verify:
        # the reviewer opens the credential's document first (twin 0031, M13-H14: a verification by document review
        # rests on the reviewer's audited read of the document)
        queue = api.client.get("/v1/professional/review-queue", headers=api.h(REVIEWER)).json()["credentials"]
        for d in next(c for c in queue if c["credential_uid"] == uid)["documents"]:
            assert api.client.get(f"/v1/evidence/{d['file_uid']}", headers=api.h(REVIEWER)).status_code == 200
        r = api.client.post(f"/v1/professional/credentials/{uid}/reviews", headers=api.h(REVIEWER),
                            json={"decision": "verified", "method": "document_review", "reason": "document checked (TEST)",
                                  "reverify_by": str(S.TODAY + dt.timedelta(days=365))})
        assert r.status_code == 201 and r.json()["review"]["in_force"] is True, r.text
    return uid


def assign(api, wsp, cred, sub=OWNER):
    return api.client.post(f"/v1/assets/{wsp}/inspection-assignments", headers=api.h(sub, wsp=wsp), json={
        "action": "assign", "credential_uid": cred, "scope": "external walls (TEST)",
        "valid_until": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=5)).isoformat()})


def centre(api, wsp) -> tuple[float, float]:
    r = api.ops.rows("SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a JOIN asset_geometry_version v "
                     "USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL", w=wsp)[0]
    return float(r[0]), float(r[1])


def submit(api, wsp, cred, files, sub=INSPECTOR, **kw):
    body = {"wsp_id": wsp, "credential_uid": cred, "idempotency_key": "insp-" + uuid.uuid4().hex,
            "inspected_on": str(S.TODAY), "method": "visual_external",
            "findings": "Hairline cracking at the north-east corner (TEST FIXTURE).", "scope": "external walls (TEST)", "files": files, **kw}
    return api.client.post("/v1/inspections", headers=api.h(sub), json=body)


def test_the_inspection_journey_and_the_four_quality_rules_at_the_api(api, building):
    w = building
    cred = credential(api)
    assert assign(api, w, cred).status_code == 201
    c = centre(api, w)
    near, far = F.jpeg_with_gps(*S.east_of(c, 40)), F.jpeg_with_gps(*S.east_of(c, 800))
    files = [{"category": "site_photo", "content_base64": b64(near), "sha256": F.sha256(near)},
             {"category": "site_photo", "content_base64": b64(far)},
             {"category": "inspection_report", "content_base64": b64(PDF)},
             {"category": "measurement_record", "content_base64": b64(CSV)}]
    r = submit(api, w, cred, files)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["development_data"] is True and out["development_label"] == "Development data" and out["verified"] is False
    got = sorted((f["category"], f["location_check"], f["sha256"]) for f in out["inspection"]["files"])
    assert got == sorted([("site_photo", "within_tolerance", F.sha256(near)), ("site_photo", "flagged_beyond_tolerance", F.sha256(far)),
                          ("inspection_report", "no_gps", F.sha256(PDF)), ("measurement_record", "no_gps", F.sha256(CSV))])
    uid = out["inspection"]["inspection_uid"]
    # the evidence state path: under review (reviewer) → professionally verified (the inspector, credential in force)
    assert api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(INSPECTOR),
                           json={"to": "professionally_verified", "reason": "attest"}).status_code == 422
    assert api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(REVIEWER),
                           json={"to": "under_review", "reason": "completeness checked"}).status_code == 200
    r = api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(INSPECTOR),
                        json={"to": "professionally_verified", "reason": "I attest these observations within the stated scope"})
    assert r.status_code == 200 and r.json()["transition"]["location_flags"] == 1, r.text
    # the owner reads it (audited), with the credential it rests on and every file's hash and location label
    r = api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(OWNER, wsp=w))
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["capacity"] == "owner" and view["audited"] is True and view["development_label"] == "Development data"
    ins = view["inspections"][0]
    assert ins["state"] == "professionally_verified" and ins["verified"] is True and ins["credential"]["verification_method"] == "document_review"
    assert ins["location_flags"] == 1 and [h["state"] for h in ins["history"]] == ["submitted", "under_review", "professionally_verified"]
    for f in ins["files"]:
        d = api.client.get(f["href"], headers=api.h(OWNER))
        assert d.status_code == 200 and F.sha256(d.content) == f["sha256"] == d.headers["x-evidence-sha256"]
        assert d.headers["x-content-type-options"] == "nosniff" and d.headers["cache-control"] == "no-store"
    assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE action LIKE 'evidence.file.read.%' AND subject = :s", s=OWNER) == 4


def test_integrity_declared_hash_media_type_and_tampering(api, building):
    w = building
    cred = credential(api)
    assign(api, w, cred)
    photo = F.jpeg_with_gps(None, None)
    stored_before = sorted(p.name for p in api.root.iterdir())             # the credential document
    assert err(submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(photo), "sha256": "0" * 64}])) == (422, "integrity_mismatch")
    assert err(submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(PDF)}]))[0] == 422          # content, not label
    assert err(submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF), "media_type": "image/png"}]))[0] == 422
    assert err(submit(api, w, cred, []))[0] == 422
    assert sorted(p.name for p in api.root.iterdir()) == stored_before     # nothing refused reached the store
    r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(photo)}])
    assert r.status_code == 201 and r.json()["inspection"]["files"][0]["location_check"] == "no_gps"
    f = r.json()["inspection"]["files"][0]
    key = api.ops.scalar("SELECT storage_key FROM evidence_file WHERE file_uid = CAST(:f AS uuid)", f=f["file_uid"])
    (api.root / key).write_bytes(photo + b"tampered")
    assert err(api.client.get(f"/v1/evidence/{f['file_uid']}", headers=api.h(OWNER))) == (500, "evidence_integrity_failure")


def test_professional_verification_needs_a_verified_credential_at_the_api(api, building):
    w = building
    cred = credential(api, verify=False)
    assert assign(api, w, cred).status_code == 201
    r = submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}])
    assert err(r) == (403, "forbidden") and "not verified" in r.json()["error"]["message"]
    # a reviewer cannot verify their own credential; an undesignated staff member cannot verify at all
    own = credential(api, REVIEWER, verify=False)
    assert api.client.post(f"/v1/professional/credentials/{own}/reviews", headers=api.h(REVIEWER),
                           json={"decision": "verified", "method": "document_review", "reason": "self",
                                 "reverify_by": str(S.TODAY + dt.timedelta(days=30))}).status_code == 403
    assert api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(PLAIN_STAFF),
                           json={"decision": "verified", "method": "document_review", "reason": "no designation",
                                 "reverify_by": str(S.TODAY + dt.timedelta(days=30))}).status_code == 403
    assert api.client.get("/v1/professional/review-queue", headers=api.h(PLAIN_STAFF)).status_code == 403
    queue = api.client.get("/v1/professional/review-queue", headers=api.h(REVIEWER)).json()["credentials"]
    assert cred in {c["credential_uid"] for c in queue} and own not in {c["credential_uid"] for c in queue}
    me = api.client.get("/v1/professional/me", headers=api.h(INSPECTOR)).json()
    assert any(c["credential_uid"] == cred and c["in_force"] is False and c["latest_review"] is None for c in me["credentials"])


def test_per_category_access_at_the_api(api, building):
    w = building
    cred = credential(api)
    assign(api, w, cred)
    photo = F.jpeg_with_gps(None, None)
    r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(photo)},
                              {"category": "inspection_report", "content_base64": b64(PDF)}])
    files = {f["category"]: f["file_uid"] for f in r.json()["inspection"]["files"]}
    doc = api.ops.scalar("SELECT file_uid::text FROM evidence_file WHERE credential_uid = CAST(:c AS uuid)", c=cred)
    get = lambda f, sub, **kw: api.client.get(f"/v1/evidence/{f}", headers=api.h(sub, **kw.pop("headers", {})), params=kw).status_code  # noqa: E731
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)              # the owner's link in force (the M12 owner path)
    assert {s: get(doc, s) for s in (INSPECTOR, REVIEWER, OWNER, STRANGER, PLAIN_STAFF, OTHER_PRO)} == {
        INSPECTOR: 200, REVIEWER: 200, OWNER: 403, STRANGER: 403, PLAIN_STAFF: 403, OTHER_PRO: 403}
    assert {s: get(files["site_photo"], s) for s in (INSPECTOR, OWNER, REVIEWER, STRANGER, PLAIN_STAFF, OTHER_PRO)} == {
        INSPECTOR: 200, OWNER: 200, REVIEWER: 403, STRANGER: 403, PLAIN_STAFF: 403, OTHER_PRO: 403}
    assert get(files["site_photo"], REVIEWER, break_glass="true", headers={"X-Access-Reason": "dispute review (TEST FIXTURE)"}) == 200
    assert {s: get(files["inspection_report"], s) for s in (INSPECTOR, OWNER, REVIEWER, STRANGER, PLAIN_STAFF, OTHER_PRO)} == {
        INSPECTOR: 200, OWNER: 200, REVIEWER: 200, STRANGER: 403, PLAIN_STAFF: 403, OTHER_PRO: 403}
    assert api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(STRANGER)).status_code == 403
    assert api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(OTHER_PRO)).status_code == 403
    # creation: only the assigned professional with a verified credential
    for sub in (OWNER, REVIEWER, STRANGER, OTHER_PRO):
        assert submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}], sub=sub).status_code == 403, sub
    # assignment: only the owner, with an attestation
    assert api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(STRANGER), json={
        "action": "assign", "credential_uid": cred, "scope": "x" * 5, "valid_until": "2099-01-01T00:00:00Z"}).status_code == 403
    assert api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER), json={
        "action": "assign", "credential_uid": cred, "scope": "x" * 5, "valid_until": "2099-01-01T00:00:00Z"}).status_code == 403
    # every route needs a session
    for method, path in (("get", f"/v1/assets/{w}/inspections"), ("get", f"/v1/evidence/{doc}"), ("post", "/v1/inspections"),
                         ("get", "/v1/professional/me"), ("post", "/v1/professional/credentials")):
        assert getattr(api.client, method)(path).status_code == 401, path


def test_the_contract_states_the_matrix_and_the_tolerance(api):
    assert C.GPS_TOLERANCE_M == 100.0
    assert api.ops.scalar("SELECT twin_inspection_gps_tolerance_m()") == 100.0
    assert set(C.ACCESS_MATRIX) == set(C.CATEGORIES)
