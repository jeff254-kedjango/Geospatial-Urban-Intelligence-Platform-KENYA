"""Hardening round 2026-12-22 (weespas-followup, item 1): "engineer certified" is never self-declared.

INVARIANTS
  1. No write route of a listing lets its owning agent (or an admin editing it) set or keep `is_engineer_certified`:
     the listing has two write routes — POST /properties and PUT /properties/{id} — and there is no bulk or import
     route (asserted from the application's route table, so a new one cannot appear unnoticed).
  2. The column is the DERIVED value: an authoritative building link + the building's latest structural judgement is
     CLEARED (services/engineer_certification.py). A value declared before this rule is cleared by the reconcile and
     so is not carried into the ranking.
  3. A `professional` records a structural judgement only with a credential IN FORCE in the Twin (asked with the
     caller's own short-lived session token, GET /v1/professional/me); the Twin unreachable / unconfigured / unreadable
     ⇒ refused (fail closed). Authority, staff and admin are unchanged. The Twin is a stand-in transport here.

Synthetic listings, people and credentials only.
"""
from __future__ import annotations

import uuid

import pytest
import requests

from PE.weespas.core.config import settings
from PE.weespas.main import app
from PE.weespas.models.insar_link import FLAG_CLEARED, FLAG_UNSAFE, BuildingLink, StructuralFlag
from PE.weespas.models.property import Property
from PE.weespas.models.user import UserRole, UserRoleRow
from PE.weespas.services import ranking
from PE.weespas.services import twin_identity_client as tic

from tests.building_identity_helpers import make_listing, make_user
from tests.property_document_helpers import API, act_as, close_env, make_env
from tests.test_property_condition import PRIVATE_PEM
from tests.test_property_inspection import Answer

AOI, BUILDING = "NBO-TEST", 4242


class FakeTwin:
    def __init__(self):
        self.calls: list[dict] = []
        self.answer = None                      # None ⇒ no credential at all

    def request(self, method, url, headers=None, timeout=None, allow_redirects=None, **kw):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {})})
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is not None:
            return self.answer
        return Answer(200, {"credentials": [], "assignments": [], "inspections": []})


def credentials(*rows, **kw) -> Answer:
    return Answer(200, {"credentials": list(rows), "assignments": [], "inspections": [], **kw})


@pytest.fixture
def env(monkeypatch, tmp_path):
    ctx = make_env(monkeypatch, tmp_path)
    fake = FakeTwin()
    monkeypatch.setattr(tic._http, "request", fake.request)
    monkeypatch.setattr(settings, "twin_api_url", "http://twin.test/")
    key_file = tmp_path / "h16b-test-rs256-private.pem"
    key_file.write_text(PRIVATE_PEM)
    monkeypatch.setattr(settings, "insar_jwt_private_key_path", str(key_file))
    monkeypatch.setattr(settings, "insar_jwt_algorithm", "RS256")
    monkeypatch.setattr(settings, "app_env", "test")
    db = ctx["db"]
    ctx["twin"] = fake
    ctx["professional"] = make_user(db, UserRole.USER)
    db.add(UserRoleRow(user_id=ctx["professional"].id, role="professional"))
    ctx["authority"] = make_user(db, UserRole.USER)
    db.add(UserRoleRow(user_id=ctx["authority"].id, role="authority"))
    db.add(BuildingLink(listing_id=ctx["listing"].id, aoi_code=AOI, insar_building_id=BUILDING, match_method="pip",
                        match_confidence=1.0))
    db.commit()
    yield ctx
    close_env(ctx)


def create_body(**kw) -> dict:
    return {"title": "Synthetic flat (TEST FIXTURE)", "price": 1000, "listing_type": "sale", "category": "house",
            "location_name": "Kilimani", "latitude": -1.2921, "longitude": 36.7846, **kw}


def flag_body(**kw) -> dict:
    return {"aoi_code": AOI, "insar_building_id": BUILDING, "state": FLAG_CLEARED, "source": "engineer",
            "note": "SYNTHETIC TEST FIXTURE", **kw}


def stored(env, listing_id) -> bool:
    env["db"].expire_all()
    return bool(env["db"].query(Property).filter_by(id=listing_id).one().is_engineer_certified)


# ---- 1. mass assignment over every write route of a listing ----------------------------------------------------------

def test_the_listing_has_exactly_the_two_write_routes_this_file_covers():
    from tests.route_inventory import api_routes
    routes = api_routes(app)
    assert len(routes) > 50, "the route inventory is empty: this check would pass on nothing"
    listing = {f"{API}/properties", f"{API}/properties/{{property_id}}"}
    writes = sorted((m, path) for methods, path, _ in routes if path.rstrip("/") in listing
                    for m in methods if m in {"POST", "PUT", "PATCH"})
    assert writes == [("POST", f"{API}/properties"), ("PUT", f"{API}/properties/{{property_id}}")]
    # no bulk / import door for listings anywhere in the application
    assert not [path for _, path, _ in routes if "propert" in path
                and any(word in path for word in ("bulk", "import", "batch"))]


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_nobody_declares_a_listing_engineer_certified_when_creating_it(env, who):
    act_as(env[who])
    extra = {"agent_id": env["owner_agent"].id} if who == "admin" else {}       # an admin names the agent profile
    r = env["client"].post(f"{API}/properties", json=create_body(is_engineer_certified=True, **extra))
    assert r.status_code == 201, r.text
    assert r.json()["is_engineer_certified"] is False, "a self-declared engineer certification was stored"
    assert stored(env, r.json()["id"]) is False


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_nobody_declares_a_listing_engineer_certified_when_updating_it(env, who):
    act_as(env[who])
    listing_id = env["listing"].id
    r = env["client"].put(f"{API}/properties/{listing_id}", json={"is_engineer_certified": True, "title": "Renamed"})
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Renamed" and r.json()["is_engineer_certified"] is False
    assert stored(env, listing_id) is False


def test_an_owner_cannot_remove_a_verified_certification_either(env):
    """The column follows the building's judgement in both directions: an owner's `false` does not hide it."""
    act_as(env["staff"])
    assert env["client"].post(f"{API}/structural-flags", json=flag_body()).status_code == 201
    assert stored(env, env["listing"].id) is True
    act_as(env["owner"])
    r = env["client"].put(f"{API}/properties/{env['listing'].id}", json={"is_engineer_certified": False})
    assert r.status_code == 200 and r.json()["is_engineer_certified"] is True


# ---- 2. the derived value, and values declared before the rule --------------------------------------------------------

def test_a_value_declared_before_the_rule_is_not_carried_into_the_ranking(env):
    from PE.weespas.services import engineer_certification as ec
    db = env["db"]
    declared = make_listing(db, agent=env["owner_agent"], title="Self-declared")
    declared.is_engineer_certified = True               # what the old update route stored on the owner's word
    db.commit()
    before = db.query(Property).filter_by(id=declared.id).one().updated_at
    assert ranking.trust_signal(declared) >= 0.55       # the defect: the ranking believed it

    assert ec.reconcile(db) == {"granted": 0, "cleared": 1}
    db.expire_all()
    declared = db.query(Property).filter_by(id=declared.id).one()
    assert declared.is_engineer_certified is False and ranking.trust_signal(declared) == 0.0
    assert declared.updated_at == before, "a recomputed trust signal refreshed the listing's recency"
    assert ec.reconcile(db) == {"granted": 0, "cleared": 0}          # idempotent


def test_the_periodic_task_reconciles_and_is_scheduled(env, monkeypatch):
    from PE.weespas.core.celery_app import celery_app
    from PE.weespas.services import property_tasks
    db = env["db"]
    env["listing"].is_engineer_certified = True
    db.commit()
    monkeypatch.setattr(property_tasks, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    assert property_tasks.reconcile_engineer_certification() == {"granted": 0, "cleared": 1}
    entry = celery_app.conf.beat_schedule["engineer-certification-reconcile"]
    assert entry["task"] == "feeds.reconcile_engineer_certification" == property_tasks.reconcile_engineer_certification.name


def test_certification_follows_the_latest_judgement_of_the_linked_building(env):
    from PE.weespas.services import engineer_certification as ec
    db, listing_id = env["db"], env["listing"].id
    act_as(env["authority"])
    assert env["client"].post(f"{API}/structural-flags", json=flag_body(source="authority")).status_code == 201
    assert stored(env, listing_id) is True
    flag = db.query(StructuralFlag).one()
    assert flag.granted_by == env["authority"].id          # the audit record: who, when, on what note
    # a later UNSAFE judgement withdraws it at once
    assert env["client"].post(f"{API}/structural-flags", json=flag_body(state=FLAG_UNSAFE)).status_code == 201
    assert stored(env, listing_id) is False
    assert ec.certified_ids(db) == set()

    # a guessed link ('nearest') certifies nothing; neither does a listing with no link
    other = make_listing(db, agent=env["owner_agent"], title="Nearest guess")
    db.add(BuildingLink(listing_id=other.id, aoi_code=AOI, insar_building_id=777, match_method="nearest"))
    db.add(StructuralFlag(aoi_code=AOI, insar_building_id=777, state=FLAG_CLEARED, source="engineer",
                          granted_by=env["staff"].id))
    db.commit()
    assert ec.reconcile(db) == {"granted": 0, "cleared": 0} and stored(env, other.id) is False


# ---- 3. a professional's judgement needs a credential in force in the Twin ---------------------------------------------

def post_flag(env, who, **kw):
    act_as(env[who])
    return env["client"].post(f"{API}/structural-flags", json=flag_body(**kw))


def test_a_professional_without_a_credential_in_force_cannot_record_a_judgement(env):
    r = post_flag(env, "professional")
    assert r.status_code == 403, r.text
    assert env["db"].query(StructuralFlag).count() == 0 and stored(env, env["listing"].id) is False
    call = env["twin"].calls[-1]
    assert (call["method"], call["url"]) == ("GET", "http://twin.test/v1/professional/me")
    assert call["headers"]["Authorization"].startswith("Bearer ")
    assert "Bearer" not in r.text

    for row in ({"credential_uid": str(uuid.uuid4()), "in_force": False, "state": "rejected"},
                {"credential_uid": str(uuid.uuid4()), "state": "verified"},                 # in_force absent
                {"credential_uid": str(uuid.uuid4()), "in_force": "true"}):                 # not the boolean
        env["twin"].answer = credentials(row)
        assert post_flag(env, "professional").status_code == 403
    assert env["db"].query(StructuralFlag).count() == 0


def test_a_professional_with_a_credential_in_force_records_it_and_the_listing_is_certified(env):
    env["twin"].answer = credentials({"credential_uid": str(uuid.uuid4()), "in_force": False},
                                     {"credential_uid": str(uuid.uuid4()), "in_force": True, "profession": "engineer"})
    r = post_flag(env, "professional")
    assert r.status_code == 201, r.text
    assert env["db"].query(StructuralFlag).one().granted_by == env["professional"].id
    assert stored(env, env["listing"].id) is True


@pytest.mark.parametrize("outage", [
    requests.ConnectionError("refused"), requests.ReadTimeout("stalled"), Answer(503, {"error": {"code": "unavailable"}}),
    Answer(401, {"error": {"code": "unauthenticated"}}), Answer(200, None), Answer(200, ["not", "an", "object"]),
    Answer(200, {"credentials": "none"}),
], ids=["unreachable", "timeout", "503", "401", "not-json", "wrong-shape", "wrong-credentials-shape"])
def test_fail_closed_when_the_twin_cannot_answer(env, outage):
    env["twin"].answer = outage
    r = post_flag(env, "professional")
    assert r.status_code in (502, 503, 504), r.text
    assert env["db"].query(StructuralFlag).count() == 0


def test_fail_closed_when_no_twin_is_configured(env, monkeypatch):
    monkeypatch.setattr(settings, "twin_api_url", "")
    assert post_flag(env, "professional").status_code == 503
    assert env["twin"].calls == [] and env["db"].query(StructuralFlag).count() == 0


def test_a_production_weespas_refuses_a_development_credential(env, monkeypatch):
    """The two-tap rule: a development credential is never professional verification on the production tap."""
    row = {"credential_uid": str(uuid.uuid4()), "in_force": True, "development_data": True}
    env["twin"].answer = credentials(row, development_data=True)
    assert post_flag(env, "professional").status_code == 201           # development tap: works, development data
    monkeypatch.setattr(settings, "app_env", "production")
    assert post_flag(env, "professional").status_code == 403
    env["twin"].answer = credentials({"credential_uid": str(uuid.uuid4()), "in_force": True})
    assert post_flag(env, "professional").status_code == 201


@pytest.mark.parametrize("who", ["authority", "staff", "admin"])
def test_authority_staff_and_admin_are_unchanged_and_the_twin_is_not_asked(env, who):
    env["twin"].answer = requests.ConnectionError("down")
    assert post_flag(env, who, source="authority").status_code == 201
    assert env["twin"].calls == []


def test_a_professional_reads_without_a_credential_check(env):
    act_as(env["professional"])
    r = env["client"].get(f"{API}/structural-flags/{AOI}/{BUILDING}")
    assert r.status_code == 200 and env["twin"].calls == []
