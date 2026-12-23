"""M13-H15 / H16 / D4 (API half) — adversarial authorisation through the twin API, against a disposable PostgreSQL +
PostGIS database with the real restricted credentials (twin/api/inspection.py; the eight functions of twin 0029).

  * H15  the ownership attestation on the assignment route: missing, expired, another subject's, another building's, a
         tampered signature, another key, algorithm confusion (HS256 with the public key; alg none), another scope, an
         over-long lifetime, a replay after its expiry (even while the ownership link is still in force) — each is ONE
         answer (403 forbidden), an audit event with the machine reason, and NO assignment and NO ownership link;
  * H16  C2 / C3 / C5 reads actor by actor, including a withdrawn assignment and a reviewer whose designation was
         removed (effective at once); the C3 break-glass read: only a designated reviewer, only with a STATED reason
         (the default reason of an ordinary read never stands in), recorded in restricted_access_audit; refused
         attempts are audit events;
  * unknown and unauthorised files / inspections / credentials are indistinguishable (status, body, timing class);
  * no answer carries the identifier of an account the caller has no business knowing;
  * every consequential write has its restricted_access_audit row (same request id), and a write whose audit row
    cannot be written does not happen — no record, no object.

Every account, credential, building and file is a SYNTHETIC fixture."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import statistics
import time
import uuid

import pytest
from sqlalchemy import text

from PE.twin.condition import attestation as AT
from PE.twin.inspection import files as F
from PE.twin.inspection import store as ST

from . import m12_support as S12
from . import m13_support as S
from .api_support import keys  # noqa: F401
from .m13_support import INSPECTOR, OTHER_OWNER, OTHER_PRO, OWNER, PLAIN_STAFF, REVIEWER, STRANGER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import CSV, PDF, api, assign, b64, building, credential, err, submit  # noqa: F401

AUDIT = "twin.api.audit"
ADMIN = "weespas-admin-0001"
PHOTO = F.jpeg_with_gps(None, None)


def events(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == AUDIT]


def body_without_request_id(r) -> dict:
    out = r.json()
    out.get("error", {}).pop("request_id", None)
    out.pop("request_id", None)
    return out


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forged(claims: dict, *, alg: str, secret: bytes | None) -> str:
    head = b64u(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    body = b64u(json.dumps(claims).encode())
    sig = b"" if secret is None else hmac.new(secret, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64u(sig)}"


def claims_for(sub: str, wsp: str, ttl_s: int = 120) -> dict:
    now = int(time.time())
    return {"scope": AT.SCOPE, "sub": sub, "wsp": wsp, "prop": "prop-0001", "iat": now, "exp": now + ttl_s, "jti": uuid.uuid4().hex}


def assign_with(api, wsp: str, cred: str, token: str | None, sub: str = OWNER):
    headers = api.h(sub)
    if token is not None:
        headers[AT.HEADER] = token
    return api.client.post(f"/v1/assets/{wsp}/inspection-assignments", headers=headers, json={
        "action": "assign", "credential_uid": cred, "scope": "external walls (TEST)",
        "valid_until": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=5)).isoformat()})


@pytest.fixture
def two(api):
    a, b = api.ops.admit(api.ops.candidate("FAR")).wsp_id, api.ops.admit(api.ops.candidate("SAME")).wsp_id
    api.authority.account(OTHER_OWNER, "user")
    api.authority.account(STRANGER, "user")
    return a, b


# ---- H15: the ownership attestation ---------------------------------------------------------------------------------------
def test_h15_every_unacceptable_attestation_is_one_answer_an_audit_event_and_no_record(api, keys, two, caplog):
    w, other = two
    cred = credential(api)
    good = lambda **kw: S12.ownership_attestation(api.keys, OWNER, w, **kw)  # noqa: E731
    tampered = good()
    head, payload, sig = tampered.split(".")
    flipped_payload = b64u(json.dumps({**json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))), "wsp": w, "prop": "prop-9999"}).encode())
    cases = {
        "missing": (None, "inspection_attestation_missing"),
        "empty": ("", "inspection_attestation_missing"),
        "garbage": ("not.a.token", "attestation_invalid"),
        "expired": (good(ttl_s=-5, iat_offset=-60), "attestation_expired"),
        "another subject's": (S12.ownership_attestation(api.keys, OTHER_OWNER, w), "attestation_other_subject"),
        "another building's": (S12.ownership_attestation(api.keys, OWNER, other), "attestation_other_building"),
        "tampered signature": (f"{head}.{payload}.{sig[:-4]}{'AAAA' if not sig.endswith('AAAA') else 'BBBB'}", "attestation_invalid"),
        "tampered payload": (f"{head}.{flipped_payload}.{sig}", "attestation_invalid"),
        "signed by another key": (good(key=keys["foreign_private"]), "attestation_invalid"),
        "HS256 with the public key as the secret": (forged(claims_for(OWNER, w), alg="HS256", secret=keys["public"].encode()), "attestation_invalid"),
        "alg none": (forged(claims_for(OWNER, w), alg="none", secret=None), "attestation_invalid"),
        "another scope": (good(scope="insar_telemetry"), "attestation_wrong_scope"),
        "a ten-minute lifetime": (good(ttl_s=600), "attestation_lifetime"),
        "no jti": (good(jti=None), "attestation_invalid"),
        "no property reference": (good(prop=None), "attestation_property"),
        "a hostile property reference": (good(prop="x' OR 1=1 --"), "attestation_property"),
    }
    caplog.set_level(logging.INFO, logger=AUDIT)
    answers = []
    for name, (token, reason) in cases.items():
        caplog.clear()
        r = assign_with(api, w, cred, token)
        assert err(r) == (403, "forbidden"), (name, r.text)
        denied = [e for e in events(caplog) if e["event"] == "authz.denied"]
        assert [e["reason"] for e in denied] == [reason], (name, denied)
        assert denied[0]["subject"] == OWNER and denied[0]["route"] == "/v1/assets/{wsp_id}/inspection-assignments"
        assert token is None or token == "" or token[:40] not in caplog.text       # the token never reaches the log
        answers.append(json.dumps(body_without_request_id(r), sort_keys=True))
    # one answer for every reason an attestation is unacceptable (the missing one says where to get one)
    assert len(set(answers[2:])) == 1 and len(set(answers[:2])) == 1
    assert api.ops.scalar("SELECT count(*) FROM inspection_assignment") == 0
    assert api.ops.scalar("SELECT count(*) FROM property_owner_link") == 0
    # the genuine one, for the genuine owner and building, works — and only for that building
    assert assign_with(api, w, cred, good()).status_code == 201
    assert api.ops.scalar("SELECT count(*) FROM inspection_assignment") == 1
    assert err(assign_with(api, other, cred, good())) == (403, "forbidden")           # w's attestation on another building
    assert err(assign_with(api, w, cred, good(), sub=STRANGER)) == (403, "forbidden")  # the owner's attestation in another session
    assert api.ops.scalar("SELECT count(*) FROM inspection_assignment") == 1
    assert api.ops.scalar("SELECT count(DISTINCT subject) FROM property_owner_link") == 1


def test_h15_an_attestation_replayed_after_its_expiry_is_refused_even_while_the_link_is_in_force(api, two):
    w, _ = two
    cred = credential(api)
    token = S12.ownership_attestation(api.keys, OWNER, w, ttl_s=2)
    assert assign_with(api, w, cred, token).status_code == 201
    link_until = api.ops.scalar("SELECT max(valid_until) FROM property_owner_link")
    assert assign_with(api, w, cred, token).status_code == 201          # inside its two seconds: the owner's own proof, again
    time.sleep(3.2)
    assert link_until > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)      # the link itself is still in force
    assert err(assign_with(api, w, cred, token)) == (403, "forbidden")  # the proof is not
    assert err(assign_with(api, w, cred, None)) == (403, "forbidden")   # and the link alone never assigns: a fresh proof each time
    assert api.ops.scalar("SELECT count(*) FROM inspection_assignment") == 2
    assert api.ops.scalar("SELECT max(valid_until) FROM property_owner_link") == link_until   # the replay extended nothing
    # a withdrawal needs the same proof
    r = api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER), json={"action": "withdraw", "credential_uid": cred, "scope": "x" * 5})
    assert err(r) == (403, "forbidden")


def test_h15_a_professional_cannot_assign_themselves_and_an_attested_owner_cannot_assign_on_another_building(api, two):
    w, other = two
    cred = credential(api)
    api.authority.account(INSPECTOR, "user")
    # the professional holds a genuine attestation for THEIR OWN building `other`, and tries the owner's building `w` with it
    assert err(assign_with(api, w, cred, S12.ownership_attestation(api.keys, INSPECTOR, other), sub=INSPECTOR)) == (403, "forbidden")
    # on their own building they cannot name themselves (the database: assigned_by <> professional)
    r = assign_with(api, other, cred, S12.ownership_attestation(api.keys, INSPECTOR, other), sub=INSPECTOR)
    assert r.status_code in (403, 409, 422), r.text
    assert api.ops.scalar("SELECT count(*) FROM inspection_assignment") == 0


# ---- H16: per-category reads, break-glass -----------------------------------------------------------------------------------
@pytest.fixture
def evidence(api, two):
    w, other = two
    for sub, role in ((ADMIN, "admin"),):
        api.authority.account(sub, role)
    cred = credential(api)
    assert assign(api, w, cred).status_code == 201
    r = submit(api, w, cred, [{"category": "site_photo", "content_base64": b64(PHOTO)}, {"category": "inspection_report", "content_base64": b64(PDF)},
                              {"category": "measurement_record", "content_base64": b64(CSV)}])
    assert r.status_code == 201, r.text
    files = {f["category"]: f["file_uid"] for f in r.json()["inspection"]["files"]}
    files["credential_document"] = api.ops.scalar("SELECT file_uid::text FROM evidence_file WHERE credential_uid = CAST(:c AS uuid)", c=cred)
    S12.attest(S12.owner_engine(api.ops.db), w, OWNER)
    S12.attest(S12.owner_engine(api.ops.db), other, OTHER_OWNER)
    other_cred = credential(api, sub=OTHER_PRO)
    assert assign(api, other, other_cred, sub=OTHER_OWNER).status_code == 201
    return {"w": w, "other": other, "cred": cred, "files": files, "inspection": r.json()["inspection"]["inspection_uid"]}


def get(api, file_uid: str, sub: str, *, reason: str | None = None, **params):
    headers = api.h(sub)
    if reason is not None:
        headers["X-Access-Reason"] = reason
    return api.client.get(f"/v1/evidence/{file_uid}", headers=headers, params=params or None)


def test_h16_every_category_by_every_actor(api, evidence):
    f = evidence["files"]
    actors = (INSPECTOR, OWNER, REVIEWER, OTHER_OWNER, OTHER_PRO, PLAIN_STAFF, ADMIN, STRANGER)
    allowed = {"credential_document": {INSPECTOR, REVIEWER}, "site_photo": {INSPECTOR, OWNER},
               "inspection_report": {INSPECTOR, OWNER, REVIEWER}, "measurement_record": {INSPECTOR, OWNER, REVIEWER}}
    for category, who in allowed.items():
        got = {sub: get(api, f[category], sub).status_code for sub in actors}
        assert got == {sub: (200 if sub in who else 403) for sub in actors}, (category, got)
    for category in allowed:                                           # no session, a revoked session, an unknown account
        assert api.client.get(f"/v1/evidence/{f[category]}").status_code == 401
    api.authority.accounts[OWNER]["active"] = False
    assert get(api, f["site_photo"], OWNER).status_code == 401
    api.authority.accounts[OWNER]["active"] = True
    # the building's records: owner, assigned professional, reviewer — nobody else
    got = {sub: api.client.get(f"/v1/assets/{evidence['w']}/inspections", headers=api.h(sub)).status_code for sub in actors}
    assert got == {INSPECTOR: 200, OWNER: 200, REVIEWER: 200, OTHER_OWNER: 403, OTHER_PRO: 403, PLAIN_STAFF: 403, ADMIN: 403, STRANGER: 403}
    assert {sub: api.client.get("/v1/professional/review-queue", headers=api.h(sub)).status_code for sub in actors} == {
        sub: (200 if sub == REVIEWER else 403) for sub in actors}


def test_h16_a_withdrawn_assignment_and_a_removed_designation_take_effect_at_once(api, evidence):
    f, w, cred = evidence["files"], evidence["w"], evidence["cred"]
    assert get(api, f["site_photo"], INSPECTOR).status_code == 200
    r = api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER, wsp=w),
                        json={"action": "withdraw", "credential_uid": cred, "scope": "work finished (TEST)"})
    assert r.status_code == 201, r.text
    for category in ("site_photo", "inspection_report", "measurement_record"):
        assert get(api, f[category], INSPECTOR).status_code == 403, category
    assert get(api, f["credential_document"], INSPECTOR).status_code == 200            # still the holder of their own document
    assert api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(INSPECTOR)).status_code == 403
    assert submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}]).status_code == 403
    assert api.client.post(f"/v1/inspections/{evidence['inspection']}/transitions", headers=api.h(INSPECTOR),
                           json={"to": "under_review", "reason": "after the withdrawal"}).status_code == 403
    # the reviewer's designation is removed: the very next request is refused, on every reviewer capability
    assert get(api, f["inspection_report"], REVIEWER).status_code == 200
    S.designate_reviewer(api.ops.db, action="withdraw")
    assert get(api, f["inspection_report"], REVIEWER).status_code == 403
    assert get(api, f["credential_document"], REVIEWER).status_code == 403
    assert get(api, f["site_photo"], REVIEWER, reason="dispute review (TEST FIXTURE)", break_glass="true").status_code == 403
    assert api.client.get("/v1/professional/review-queue", headers=api.h(REVIEWER)).status_code == 403
    assert api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(REVIEWER),
                           json={"decision": "suspended", "method": "document_review", "reason": "after removal (TEST)"}).status_code == 403
    assert api.client.post(f"/v1/inspections/{evidence['inspection']}/transitions", headers=api.h(REVIEWER),
                           json={"to": "under_review", "reason": "after removal"}).status_code == 403


def test_h16_break_glass_needs_a_designated_reviewer_and_a_stated_reason_and_is_recorded(api, evidence, caplog):
    photo = evidence["files"]["site_photo"]
    audit_rows = lambda: api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE action = 'evidence.file.read.break_glass'")  # noqa: E731
    caplog.set_level(logging.INFO, logger=AUDIT)
    # without a stated reason: refused BEFORE the database is asked — the default reason of an ordinary read never stands in
    for reason in (None, "", "   ", "short", "x" * 9, " " * 30):
        caplog.clear()
        r = get(api, photo, REVIEWER, reason=reason, break_glass="true")
        assert err(r) == (422, "invalid_input"), (reason, r.status_code, r.text)
        assert [e["reason"] for e in events(caplog) if e["event"] == "request.denied"] == ["break_glass_reason_missing"]
    assert audit_rows() == 0
    # a reviewer without the flag; everyone else with the flag and a reason
    assert get(api, photo, REVIEWER, reason="dispute review (TEST FIXTURE)").status_code == 403
    for sub in (PLAIN_STAFF, ADMIN, STRANGER, OTHER_PRO, OTHER_OWNER):
        caplog.clear()
        r = get(api, photo, sub, reason="dispute review (TEST FIXTURE)", break_glass="true")
        assert err(r) == (403, "forbidden"), sub
        denied = [e for e in events(caplog) if e["event"] == "authz.denied"]
        assert len(denied) == 1 and denied[0]["subject"] == sub and denied[0]["action"] == "evidence.file.read"   # the refused attempt is an audit event
    assert audit_rows() == 0
    # the designated reviewer, with the flag and a reason: the bytes, and the durable record of who, what and why
    r = get(api, photo, REVIEWER, reason="dispute review, case 17 (TEST FIXTURE)", break_glass="true")
    assert r.status_code == 200 and F.sha256(r.content) == F.sha256(PHOTO)
    row = api.ops.rows("SELECT subject, role, reason, request_id, asset_uid IS NOT NULL FROM restricted_access_audit WHERE action = 'evidence.file.read.break_glass'")
    assert len(row) == 1 and row[0][0] == REVIEWER and row[0][1] == "staff" and "dispute review, case 17" in row[0][2] and photo in row[0][2]
    assert row[0][3] == r.headers["x-request-id"] and row[0][4] is True
    # the flag gives a reviewer nothing on C2 / C5 that they did not have, and gives an owner no other capacity
    assert get(api, photo, OWNER, reason="my own building (TEST FIXTURE)", break_glass="true").status_code == 200
    assert audit_rows() == 1
    assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE action = 'evidence.file.read.owner'") == 1


# ---- unknown vs unauthorised --------------------------------------------------------------------------------------------------
def test_unknown_and_unauthorised_are_indistinguishable_in_status_body_and_timing_class(api, evidence):
    f, inspection, cred = evidence["files"], evidence["inspection"], evidence["cred"]
    unknown = lambda: str(uuid.uuid4())  # noqa: E731
    probes = {
        "file": (lambda u: get(api, u, STRANGER), f["site_photo"]),
        "file (credential document)": (lambda u: get(api, u, OTHER_PRO), f["credential_document"]),
        "file (break-glass by a non-reviewer)": (lambda u: get(api, u, PLAIN_STAFF, reason="dispute review (TEST FIXTURE)", break_glass="true"), f["site_photo"]),
        "inspection transition": (lambda u: api.client.post(f"/v1/inspections/{u}/transitions", headers=api.h(STRANGER),
                                                           json={"to": "under_review", "reason": "probing (TEST)"}), inspection),
        "inspection transition (another professional)": (lambda u: api.client.post(f"/v1/inspections/{u}/transitions", headers=api.h(OTHER_PRO),
                                                                                  json={"to": "contested", "reason": "probing (TEST)"}), inspection),
        "credential review": (lambda u: api.client.post(f"/v1/professional/credentials/{u}/reviews", headers=api.h(PLAIN_STAFF),
                                                       json={"decision": "verified", "method": "document_review", "reason": "probing (TEST)",
                                                             "reverify_by": str(S.TODAY + dt.timedelta(days=30))}), cred),
        "credential review (the holder)": (lambda u: api.client.post(f"/v1/professional/credentials/{u}/reviews", headers=api.h(INSPECTOR),
                                                                    json={"decision": "verified", "method": "document_review", "reason": "probing (TEST)",
                                                                          "reverify_by": str(S.TODAY + dt.timedelta(days=30))}), cred),
    }
    for name, (probe, real) in probes.items():
        existing, absent = probe(real), probe(unknown())
        assert existing.status_code == absent.status_code == 403, (name, existing.status_code, absent.status_code)
        assert body_without_request_id(existing) == body_without_request_id(absent), name
        assert {k: v for k, v in existing.headers.items() if k.lower() not in ("x-request-id", "content-length", "date", "server-timing")} == \
               {k: v for k, v in absent.headers.items() if k.lower() not in ("x-request-id", "content-length", "date", "server-timing")}, name
        # timing class: the medians of 15 interleaved probes are within a factor (both are one refused function call)
        a, b = [], []
        for _ in range(15):
            t = time.perf_counter(); probe(real); a.append(time.perf_counter() - t)        # noqa: E702
            t = time.perf_counter(); probe(unknown()); b.append(time.perf_counter() - t)   # noqa: E702
        ma, mb = statistics.median(a), statistics.median(b)
        assert max(ma, mb) / min(ma, mb) < 3.0, (name, ma, mb)
    # a malformed identifier is a client error for everyone, before anything is looked up
    assert api.client.get("/v1/evidence/not-a-uuid", headers=api.h(STRANGER)).status_code == 422
    assert api.client.get("/v1/evidence/not-a-uuid", headers=api.h(OWNER)).status_code == 422


def test_no_answer_carries_an_identifier_the_caller_has_no_business_knowing(api, evidence):
    w, f, inspection = evidence["w"], evidence["files"], evidence["inspection"]
    assert api.client.post(f"/v1/inspections/{inspection}/transitions", headers=api.h(REVIEWER),
                           json={"to": "under_review", "reason": "completeness checked (TEST)"}).status_code == 200

    def seen(sub, method, path, **kw):
        r = getattr(api.client, method)(path, headers=api.h(sub), **kw)
        return r.status_code, r.text + json.dumps(dict(r.headers))
    everyone = {INSPECTOR, OWNER, REVIEWER, OTHER_OWNER, OTHER_PRO, PLAIN_STAFF, ADMIN, STRANGER}
    # (caller, request) → the subjects that may appear in the answer; every other subject must not
    checks = [
        (INSPECTOR, ("get", "/v1/professional/me"), {INSPECTOR}),
        (OTHER_PRO, ("get", "/v1/professional/me"), {OTHER_PRO}),
        (STRANGER, ("get", "/v1/professional/me"), {STRANGER}),
        (INSPECTOR, ("get", f"/v1/assets/{w}/inspections"), {INSPECTOR}),
        (OWNER, ("get", f"/v1/assets/{w}/inspections"), {INSPECTOR, OWNER}),          # the professional the owner assigned
        (REVIEWER, ("get", f"/v1/assets/{w}/inspections"), {INSPECTOR}),
        (REVIEWER, ("get", "/v1/professional/review-queue"), {INSPECTOR, OTHER_PRO}),  # whose credentials are to be reviewed
        (STRANGER, ("get", f"/v1/assets/{w}/inspections"), set()),
        (OTHER_PRO, ("get", f"/v1/evidence/{f['site_photo']}"), set()),
        (OWNER, ("get", f"/v1/evidence/{f['inspection_report']}"), set()),
        (STRANGER, ("post", f"/v1/inspections/{inspection}/transitions", {"json": {"to": "contested", "reason": "probing (TEST)"}}), set()),
    ]
    for sub, request, may in checks:
        status, text_ = seen(sub, request[0], request[1], **(request[2] if len(request) > 2 else {}))
        leaked = sorted(s for s in everyone - may - {sub} if s in text_)
        assert not leaked, (sub, request[1], status, leaked)
    # the reviewer who verified the credential and took the inspection under review is named to nobody
    for sub in (INSPECTOR, OWNER):
        assert REVIEWER not in seen(sub, "get", f"/v1/assets/{w}/inspections")[1]
        assert REVIEWER not in seen(sub, "get", "/v1/professional/me")[1]


# ---- every consequential write is audited, or does not happen ----------------------------------------------------------------
def test_every_consequential_write_has_its_audit_row_with_the_request_id(api, two):
    w, _ = two
    audit = lambda action, rid: api.ops.scalar(  # noqa: E731
        "SELECT count(*) FROM restricted_access_audit WHERE action = :a AND request_id = :r", a=action, r=rid)
    r = api.client.post("/v1/professional/credentials", headers=api.h(INSPECTOR), json={
        "profession": "structural_engineer", "body": "Engineers Board of Kenya (TEST FIXTURE)", "registration_number": "TEST/AUDIT",
        "expires_on": str(S.TODAY + dt.timedelta(days=700)), "document": {"content_base64": b64(PDF)}})
    assert r.status_code == 201 and audit("professional.credential.submitted", r.headers["x-request-id"]) == 1
    cred = r.json()["credential"]["credential_uid"]
    for decision in ("verified", "suspended", "verified"):
        doc = {"decision": decision, "method": "document_review", "reason": f"{decision} (TEST FIXTURE)"}
        if decision == "verified":
            doc["reverify_by"] = str(S.TODAY + dt.timedelta(days=365))
            doc["method"] = "manual_register_lookup"   # (twin 0031, M13-H14: document_review needs the document opened first)
        r = api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(REVIEWER), json=doc)
        assert r.status_code == 201 and audit(f"professional.credential.{decision}", r.headers["x-request-id"]) == 1, r.text
    r = assign(api, w, cred)
    assert r.status_code == 201 and audit("inspection.assignment.assign", r.headers["x-request-id"]) == 1
    assert audit("condition.owner_link.attested", r.headers["x-request-id"]) == 1          # the ownership link it rests on
    r = submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}])
    assert r.status_code == 201 and audit("inspection.submitted", r.headers["x-request-id"]) == 1
    uid = r.json()["inspection"]["inspection_uid"]
    for sub, to in ((REVIEWER, "under_review"), (INSPECTOR, "professionally_verified"), (OWNER, "contested")):
        if sub == OWNER:
            S12.attest(S12.owner_engine(api.ops.db), w, OWNER)
        r = api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(sub), json={"to": to, "reason": f"{to} (TEST FIXTURE)"})
        assert r.status_code == 200 and audit(f"inspection.state.{to}", r.headers["x-request-id"]) == 1, r.text
    r = api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER, wsp=w),
                        json={"action": "withdraw", "credential_uid": cred, "scope": "work finished (TEST)"})
    assert r.status_code == 201 and audit("inspection.assignment.withdraw", r.headers["x-request-id"]) == 1
    # the reads of restricted records, too
    for sub, path, action in ((OWNER, f"/v1/assets/{w}/inspections", "inspection.read.owner"), (INSPECTOR, "/v1/professional/me", "professional.read.mine"),
                              (REVIEWER, "/v1/professional/review-queue", "professional.read.review_queue")):
        r = api.client.get(path, headers=api.h(sub))
        assert r.status_code == 200 and audit(action, r.headers["x-request-id"]) == 1, path
    # a refused write leaves NO audit row of a success
    refused = api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(PLAIN_STAFF),
                              json={"decision": "revoked", "method": "document_review", "reason": "not a reviewer (TEST)"})
    assert refused.status_code == 403
    assert api.ops.scalar("SELECT count(*) FROM restricted_access_audit WHERE request_id = :r", r=refused.headers["x-request-id"]) == 0


def test_a_write_whose_audit_row_cannot_be_written_does_not_happen(api, two):
    """The audit table refuses M13 rows (a trigger installed by the test, as the owner, in this disposable database):
    every write answers an error and records NOTHING — no credential, review, assignment, inspection, event or object."""
    w, _ = two
    cred = credential(api)
    assert assign(api, w, cred).status_code == 201
    first = submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}])
    assert first.status_code == 201
    uid = first.json()["inspection"]["inspection_uid"]
    eng = api.ops.db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("CREATE FUNCTION test_audit_down() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                           "RAISE EXCEPTION 'TEST FIXTURE: the audit trail cannot be written'; END $$"))
            c.execute(text("CREATE TRIGGER test_audit_down BEFORE INSERT ON restricted_access_audit FOR EACH ROW "
                           "WHEN (NEW.action LIKE 'professional.%' OR NEW.action LIKE 'inspection.%' OR NEW.action LIKE 'evidence.%') "
                           "EXECUTE FUNCTION test_audit_down()"))
    finally:
        eng.dispose()
    tables = ("professional_credential", "professional_credential_review", "inspection_assignment", "inspection_record", "inspection_event", "evidence_file")
    counts = lambda: {t: api.ops.scalar(f"SELECT count(*) FROM {t}") for t in tables}  # noqa: E731
    objects = lambda: sorted(p.name for p in api.root.iterdir() if p.name != ST.LOCK_DIR)  # noqa: E731
    before, stored = counts(), objects()
    attempts = [
        api.client.post("/v1/professional/credentials", headers=api.h(OTHER_PRO), json={
            "profession": "architect", "body": "Board of Registration (TEST FIXTURE)", "registration_number": "TEST/NOAUDIT",
            "expires_on": str(S.TODAY + dt.timedelta(days=700)), "document": {"content_base64": b64(PDF)}}),
        api.client.post(f"/v1/professional/credentials/{cred}/reviews", headers=api.h(REVIEWER),
                        json={"decision": "suspended", "method": "document_review", "reason": "no audit (TEST)"}),
        api.client.post(f"/v1/assets/{w}/inspection-assignments", headers=api.h(OWNER, wsp=w),
                        json={"action": "withdraw", "credential_uid": cred, "scope": "no audit (TEST)"}),
        submit(api, w, cred, [{"category": "inspection_report", "content_base64": b64(PDF)}, {"category": "site_photo", "content_base64": b64(PHOTO)}]),
        api.client.post(f"/v1/inspections/{uid}/transitions", headers=api.h(REVIEWER), json={"to": "under_review", "reason": "no audit (TEST)"}),
        api.client.get(f"/v1/assets/{w}/inspections", headers=api.h(REVIEWER)),
        api.client.get(f"/v1/evidence/{first.json()['inspection']['files'][0]['file_uid']}", headers=api.h(INSPECTOR)),
        api.client.get("/v1/professional/me", headers=api.h(INSPECTOR)),
    ]
    assert [r.status_code for r in attempts] == [503] * len(attempts), [(r.status_code, r.text[:120]) for r in attempts]
    for r in attempts:
        assert "TEST FIXTURE" not in r.text and "audit trail" not in r.text         # the database's words do not reach the client
    assert counts() == before and objects() == stored
