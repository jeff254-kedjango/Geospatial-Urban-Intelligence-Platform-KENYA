"""M13 — the building owner's door to professional verification (routers/property_inspection.py; findings M13-H01,
H02 / H03 owner side, H15 Weespas side).

The twin is a FAKE transport here (its own behaviour is proven against PostgreSQL in twin/tests/test_m13_*.py and in the
browser journeys): these tests prove what WEESPAS must guarantee — the owning agent only, a linked building only, the
ownership attestation on every call, the time box, the binding of an evidence file to THIS listing's building, the
integrity check of the bytes, the two-tap rule, the rate limit, and that no token reaches the browser.
Listings, owners, credentials and files are synthetic."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from PE.weespas.core.config import settings
from PE.weespas.routers import property_inspection as pi
from PE.weespas.services import entitlement_service
from PE.weespas.services import twin_condition_client as twin
from PE.weespas.services import twin_identity_client as tic

from tests.building_identity_helpers import make_listing, set_identity
from tests.property_document_helpers import API, act_as, close_env, make_env
from tests.test_property_condition import PRIVATE_PEM, WSP, claims

CRED = str(uuid.uuid4())
FILE = str(uuid.uuid4())
INSPECTION = str(uuid.uuid4())
PHOTO = b"\xff\xd8\xff\xe0SYNTHETIC TEST FIXTURE - not a photograph\xff\xd9"
SHA = hashlib.sha256(PHOTO).hexdigest()


class Answer:
    """A `requests.Response` stand-in: JSON or raw bytes, with headers."""

    def __init__(self, status: int, body=None, *, content: bytes = b"", headers: dict | None = None):
        self.status_code, self._body, self.content, self.headers, self.closed = status, body, content, headers or {}, False

    def json(self):
        if self._body is None or isinstance(self._body, Exception):
            raise self._body if isinstance(self._body, Exception) else ValueError("not json")
        return self._body

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def close(self):
        self.closed = True


def view(**kw) -> dict:
    return {"contract": "pe-m13-inspection/1", "wsp_id": WSP, "capacity": "owner", "development_data": True,
            "development_label": "Development data", "disclaimer": "not a structural-safety certification", "audited": True,
            "assignments": [], "inspections": [{"inspection_uid": INSPECTION, "state": "professionally_verified",
                                                "files": [{"file_uid": FILE, "sha256": SHA, "category": "site_photo"}]}], **kw}


class FakeTwin:
    def __init__(self):
        self.calls: list[dict] = []
        self.queue: list = []

    def request(self, method, url, headers=None, timeout=None, allow_redirects=None, **kw):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {}), **kw})
        if self.queue:
            nxt = self.queue.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return Answer(200, view())


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    fake = FakeTwin()
    monkeypatch.setattr(tic._http, "request", fake.request)
    monkeypatch.setattr(settings, "twin_api_url", "http://twin.test/")
    key_file = tmp_path / "m13-test-rs256-private.pem"
    key_file.write_text(PRIVATE_PEM)
    monkeypatch.setattr(settings, "insar_jwt_private_key_path", str(key_file))
    monkeypatch.setattr(settings, "insar_jwt_algorithm", "RS256")
    monkeypatch.setattr(settings, "app_env", "test")
    set_identity(ctx["db"], ctx["listing"].id, "linked", WSP)
    ctx["twin"] = fake
    yield ctx
    close_env(ctx)


def url(env, *parts, listing_id=None) -> str:
    return "/".join([f"{API}/properties/{listing_id or env['listing'].id}/inspections", *parts])


def soon(days: float = 3) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def assign_body(**kw) -> dict:
    return {"action": "assign", "credential_uid": CRED, "scope": "external walls and roof (TEST FIXTURE)", "valid_until": soon(), **kw}


ASSET = f"http://twin.test/v1/assets/{WSP.replace(':', '%3A')}"


# ---- who, and which building ---------------------------------------------------------------------------------------------
def test_m13_h01_only_the_owning_agent_reaches_any_inspection_route_and_the_twin_is_not_asked(env):
    routes = [("get", url(env), None), ("get", url(env, "credentials", CRED), None), ("get", url(env, "evidence", FILE), None),
              ("post", url(env, "assignments"), assign_body()), ("post", url(env, "assignments"), {"action": "withdraw", "credential_uid": CRED, "reason": "no longer needed"}),
              ("post", url(env, INSPECTION, "contest"), {"reason": "the scope was different"})]
    for who, want in (("other_agent", 403), ("user", 403), ("staff", 403), ("admin", 403), ("anonymous", 401)):
        act_as(env[who])
        for method, path, body in routes:
            r = env["client"].get(path) if method == "get" else env["client"].post(path, json=body)
            assert r.status_code == want, (who, path, r.status_code)
            assert "wsp:" not in r.text and SHA not in r.text, (who, path)       # no hint of a building or of a record
    act_as(env["owner"])
    assert env["client"].get(url(env, listing_id="no-such-listing")).status_code == 404
    assert env["twin"].calls == []


def test_a_listing_that_is_not_linked_to_a_building_has_no_inspection_records_and_nothing_is_guessed(env):
    other = make_listing(env["db"], agent=env["owner_agent"], title="Unlinked")
    act_as(env["owner"])
    r = env["client"].get(url(env, listing_id=other.id))
    assert r.status_code == 200 and r.json()["linked"] is False and r.json()["not_linked"]["code"] == "building_not_linked"
    for resp in (env["client"].post(url(env, "assignments", listing_id=other.id), json=assign_body()),
                 env["client"].get(url(env, "credentials", CRED, listing_id=other.id)),
                 env["client"].get(url(env, "evidence", FILE, listing_id=other.id)),
                 env["client"].post(url(env, INSPECTION, "contest", listing_id=other.id), json={"reason": "x y z"})):
        assert resp.status_code == 409 and resp.json()["detail"]["code"] == "building_not_linked"
    assert env["twin"].calls == []


# ---- the owner's read ------------------------------------------------------------------------------------------------------
def test_the_owner_reads_assignments_and_inspections_through_the_audited_twin_read_with_an_attestation(env):
    act_as(env["owner"])
    r = env["client"].get(url(env))
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    body = r.json()
    assert body["linked"] is True and body["capacity"] == "owner" and body["development_label"] == "Development data"
    assert body["max_assignment_days"] == pi.MAX_ASSIGNMENT_DAYS and body["inspections"][0]["files"][0]["sha256"] == SHA
    (call,) = env["twin"].calls
    assert (call["method"], call["url"]) == ("GET", f"{ASSET}/inspections")
    assert len(call["headers"]["X-Access-Reason"]) >= 10
    session = claims(call["headers"]["Authorization"].removeprefix("Bearer "))
    att = claims(call["headers"]["X-Weespas-Ownership-Attestation"])
    assert session["sub"] == env["owner"].id and session["role"] == "user"
    assert (att["scope"], att["sub"], att["wsp"], att["prop"]) == ("twin:property_owner", env["owner"].id, WSP, env["listing"].id)
    assert 0 < att["exp"] - att["iat"] <= 120
    assert "eyJ" not in r.text and "Attestation" not in "".join(r.headers.keys())
    # the twin's refusals and outages are answered as they are for the condition door: fail closed, one fixed code
    for answer, want in ((Answer(503, {"error": {"code": "professional_path_unavailable", "message": "x"}}), (503, "twin-unavailable")),
                         (Answer(403, {"error": {"code": "forbidden", "message": "no link"}}), (403, "forbidden")),
                         (Answer(409, {"error": {"code": "building_not_eligible", "message": "ended"}}), (409, "building_not_eligible")),
                         (twin.requests.Timeout(), (504, "twin-timeout")), (twin.requests.ConnectionError(), (503, "twin-unreachable"))):
        env["twin"].queue.append(answer)
        got = env["client"].get(url(env))
        assert (got.status_code, got.json()["detail"]["code"]) == want


def test_the_two_tap_rule_a_production_weespas_refuses_development_inspection_answers(env, monkeypatch):
    act_as(env["owner"])
    monkeypatch.setattr(settings, "app_env", "production")
    assert env["client"].get(url(env)).json()["detail"]["code"] == "development_data_refused"
    env["twin"].queue.append(Answer(201, {"assignment": {"action": "assign"}, "development_data": True}))
    r = env["client"].post(url(env, "assignments"), json=assign_body())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "development_data_refused"
    env["twin"].queue += [Answer(200, view(development_data=False, development_label=None)),
                          Answer(200, content=PHOTO, headers={"Content-Type": "image/jpeg", "X-Evidence-SHA256": SHA, "X-Development-Data": "true"})]
    r = env["client"].get(url(env, "evidence", FILE))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "development_data_refused" and PHOTO not in r.content
    env["twin"].queue.append(Answer(200, view(development_data=False, development_label=None)))
    assert env["client"].get(url(env)).status_code == 200                       # a production twin, a genuine identity


# ---- assign / renew / withdraw ---------------------------------------------------------------------------------------------
def test_m13_h01_assign_renew_and_withdraw_are_carried_to_the_twin_as_its_own_contract(env):
    act_as(env["owner"])
    for body, want in ((assign_body(), {"action": "assign", "credential_uid": CRED, "scope": "external walls and roof (TEST FIXTURE)"}),
                       (assign_body(action="renew", credential_uid=CRED.upper(), scope="  roof   only (TEST FIXTURE) "),
                        {"action": "assign", "credential_uid": CRED, "scope": "roof only (TEST FIXTURE)"}),
                       ({"action": "withdraw", "credential_uid": CRED, "reason": "the works are finished (TEST FIXTURE)"},
                        {"action": "withdraw", "credential_uid": CRED, "scope": "the works are finished (TEST FIXTURE)"})):
        env["twin"].calls.clear()
        env["twin"].queue.append(Answer(201, {"wsp_id": WSP, "assignment": {"action": want["action"], "credential_in_force": True},
                                              "development_data": True, "development_label": "Development data"}))
        r = env["client"].post(url(env, "assignments"), json=body)
        assert r.status_code == 201 and r.headers["Cache-Control"] == "no-store", r.text
        assert r.json()["requested_action"] == body["action"] and r.json()["assignment"]["credential_in_force"] is True
        (call,) = env["twin"].calls
        assert (call["method"], call["url"]) == ("POST", f"{ASSET}/inspection-assignments")
        sent = json.loads(call["data"])
        until = sent.pop("valid_until", None)
        assert sent == want
        assert (until is None) == (body["action"] == "withdraw")
        if until:
            assert datetime.fromisoformat(until).tzinfo is not None
        assert claims(call["headers"]["X-Weespas-Ownership-Attestation"])["wsp"] == WSP
        assert "eyJ" not in r.text
    # the twin's refusal is the owner's answer (an unknown reference; nothing in force to withdraw)
    env["twin"].queue.append(Answer(404, {"error": {"code": "not_found", "message": "no professional holds this credential reference"}}))
    r = env["client"].post(url(env, "assignments"), json=assign_body())
    assert r.status_code == 404 and r.json()["detail"]["message"] == "no professional holds this credential reference"


@pytest.mark.parametrize("change, fragment", [
    ({"action": "grant"}, "action is one of"), ({"credential_uid": "not-a-reference"}, "credential reference"),
    ({"credential_uid": None}, "credential reference"), ({"scope": "x"}, "scope"), ({"scope": "y" * 501}, "scope"),
    ({"valid_until": None}, "time-boxed"), ({"valid_until": "soon"}, "time-boxed"),
    ({"valid_until": "2031-01-01T00:00:00"}, "time zone"),
    ({"valid_until": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}, "in the future"),
    ({"valid_until": (datetime.now(timezone.utc) + timedelta(days=400)).isoformat()}, "at most one year"),
    ({"action": "withdraw", "reason": ""}, "reason"), ({"action": "withdraw", "reason": "no"}, "reason"),
])
def test_an_assignment_is_always_time_boxed_and_an_invalid_one_never_reaches_the_twin(env, change, fragment):
    act_as(env["owner"])
    r = env["client"].post(url(env, "assignments"), json=assign_body(**change))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_input" and fragment in r.json()["detail"]["message"], r.text
    assert env["twin"].calls == []


def test_writes_and_file_reads_are_rate_limited_per_owner_before_the_twin_is_asked(env, monkeypatch):
    act_as(env["owner"])
    seen = []
    monkeypatch.setattr(entitlement_service, "check_rate_limit",
                        lambda action, identity, *, max_hits, window_seconds: seen.append((action, identity, max_hits, window_seconds)) or False)
    for r in (env["client"].post(url(env, "assignments"), json=assign_body()), env["client"].get(url(env, "evidence", FILE)),
              env["client"].get(url(env, "credentials", CRED)), env["client"].post(url(env, INSPECTION, "contest"), json={"reason": "wrong scope"})):
        assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited" and r.headers["Retry-After"] == "60"
    assert env["twin"].calls == []
    owner = env["owner"].id
    assert seen == [("inspection_owner_write", owner, pi.WRITES_PER_MINUTE, 60), ("inspection_owner_file", owner, pi.FILES_PER_MINUTE, 60),
                    ("inspection_owner_write", owner, pi.WRITES_PER_MINUTE, 60), ("inspection_owner_write", owner, pi.WRITES_PER_MINUTE, 60)]


# ---- the credential summary -------------------------------------------------------------------------------------------------
def test_the_credential_summary_shows_only_what_an_owner_needs_and_says_so_when_there_is_none(env):
    act_as(env["owner"])
    env["twin"].queue.append(Answer(200, {"development_data": True, "development_label": "Development data", "credential": {
        "profession": "structural_engineer", "body": "Engineers Board of Kenya (TEST FIXTURE)", "registration_number": "TEST/1",
        "expires_on": "2027-12-01", "in_force": True, "subject": "another-person", "documents": [{"file_uid": "x"}]}}))
    r = env["client"].get(url(env, "credentials", CRED))
    assert r.status_code == 200 and r.json()["available"] is True and r.json()["development_label"] == "Development data"
    assert r.json()["credential"] == {"profession": "structural_engineer", "body": "Engineers Board of Kenya (TEST FIXTURE)",
                                      "registration_number": "TEST/1", "expires_on": "2027-12-01", "in_force": True}
    assert "another-person" not in r.text and "documents" not in r.text          # never the holder's account or a document
    (call,) = env["twin"].calls
    assert call["url"] == f"{ASSET}/inspection-credentials/{CRED}" and "X-Weespas-Ownership-Attestation" in call["headers"]
    # an unknown reference, or a registry without the owner lookup: no summary — nothing is guessed
    for answer in (Answer(404, {"error": {"code": "not_found", "message": "Not Found"}}), Answer(200, {"credential": None})):
        env["twin"].queue.append(answer)
        got = env["client"].get(url(env, "credentials", CRED))
        assert got.status_code == 200 and got.json() == {"property_id": env["listing"].id, "credential_uid": CRED, "available": False}
    env["twin"].queue.append(Answer(403, {"error": {"code": "forbidden", "message": "no link"}}))
    assert env["client"].get(url(env, "credentials", CRED)).status_code == 403
    assert env["client"].get(url(env, "credentials", "abc")).status_code == 422


# ---- evidence files ---------------------------------------------------------------------------------------------------------
def photo(**headers) -> Answer:
    return Answer(200, content=PHOTO, headers={"Content-Type": "image/jpeg", "X-Evidence-SHA256": SHA, "X-Evidence-Category": "site_photo",
                                               "X-Development-Data": "true", **headers})


def test_m13_h02_the_owner_opens_an_evidence_file_of_this_building_checked_against_its_recorded_hash(env):
    act_as(env["owner"])
    env["twin"].queue += [Answer(200, view()), photo()]
    r = env["client"].get(url(env, "evidence", FILE))
    assert r.status_code == 200 and r.content == PHOTO
    assert r.headers["Content-Type"] == "image/jpeg" and r.headers["Cache-Control"] == "no-store"
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Content-Disposition"] == f'attachment; filename="inspection-evidence-{FILE}.jpg"'
    listing, file = env["twin"].calls
    assert listing["url"] == f"{ASSET}/inspections" and "X-Weespas-Ownership-Attestation" in listing["headers"]   # the link is renewed first
    assert (file["method"], file["url"]) == ("GET", f"http://twin.test/v1/evidence/{FILE}")
    assert len(file["headers"]["X-Access-Reason"]) >= 10 and "break_glass" not in json.dumps(file.get("params") or {})


def test_an_evidence_file_that_is_not_of_this_listings_building_or_does_not_match_is_never_served(env):
    act_as(env["owner"])
    other = str(uuid.uuid4())
    env["twin"].queue.append(Answer(200, view()))
    r = env["client"].get(url(env, "evidence", other))                          # a file of some other building
    assert r.status_code == 404 and len(env["twin"].calls) == 1                 # the bytes were never asked for
    for bad, code in ((photo(**{"X-Evidence-SHA256": "0" * 64}), "evidence-integrity"),                 # the twin states another hash
                      (Answer(200, content=PHOTO + b"tampered", headers={"Content-Type": "image/jpeg", "X-Evidence-SHA256": SHA}), "evidence-integrity"),
                      (Answer(200, content=PHOTO, headers={"Content-Type": "text/html", "X-Evidence-SHA256": SHA}), "evidence-integrity"),
                      (Answer(200, content=b"x", headers={"Content-Type": "image/jpeg", "X-Evidence-SHA256": SHA, "Content-Length": str(64 * 1024 * 1024)}), "twin-malformed"),
                      (Answer(403, {"error": {"code": "forbidden", "message": "this file is not available to this account"}}), "forbidden"),
                      (Answer(500, {"error": {"code": "evidence_integrity_failure", "message": "x"}}), "twin-error")):
        env["twin"].queue += [Answer(200, view()), bad]
        got = env["client"].get(url(env, "evidence", FILE))
        assert got.status_code in (403, 502) and got.json()["detail"]["code"] == code, got.text
        assert PHOTO not in got.content and bad.closed
    # the hash the twin serves must be the one the owner's listing recorded for that file
    drift = hashlib.sha256(b"other bytes").hexdigest()
    env["twin"].queue += [Answer(200, view()), Answer(200, content=b"other bytes", headers={"Content-Type": "image/jpeg", "X-Evidence-SHA256": drift})]
    got = env["client"].get(url(env, "evidence", FILE))
    assert got.status_code == 502 and got.json()["detail"]["code"] == "evidence-integrity"


# ---- contest ----------------------------------------------------------------------------------------------------------------
def test_the_owner_contests_an_inspection_of_this_building_with_a_reason(env):
    act_as(env["owner"])
    env["twin"].queue += [Answer(200, view()), Answer(200, {"transition": {"state": "contested", "state_label": "Contested"}})]
    r = env["client"].post(url(env, INSPECTION, "contest"), json={"reason": "the scope stated is not what was agreed (TEST FIXTURE)"})
    assert r.status_code == 200 and r.json()["transition"]["state"] == "contested"
    _, call = env["twin"].calls
    assert (call["method"], call["url"]) == ("POST", f"http://twin.test/v1/inspections/{INSPECTION}/transitions")
    assert json.loads(call["data"]) == {"to": "contested", "reason": "the scope stated is not what was agreed (TEST FIXTURE)"}
    env["twin"].calls.clear()
    env["twin"].queue.append(Answer(200, view()))
    assert env["client"].post(url(env, str(uuid.uuid4()), "contest"), json={"reason": "another building's inspection"}).status_code == 404
    assert len(env["twin"].calls) == 1                                           # no transition was attempted
    assert env["client"].post(url(env, INSPECTION, "contest"), json={"reason": "no"}).status_code == 422
