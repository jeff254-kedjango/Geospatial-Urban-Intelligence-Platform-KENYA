"""GET /insar/shops/by-buildings — the shops of several buildings in ONE request, each building
named by its canonical permanent identity (the InSAR client's 3D city: cart markers over the
buildings in view). The commerce S2S read is monkeypatched (as in test_shops_by_building.py).

  1. one request, one commerce read for every asked building; each building gets only the shops
     commerce attributes to IT; a building without shops is absent;
  2. a row commerce attributes to a building that was NOT asked, or a malformed row, is dropped —
     nothing is placed by proximity;
  3. no identity, more than the cap, or a non-canonical identity → 422 and no commerce call;
  4. a commerce failure degrades to no buildings with `partial: true`;
  5. telemetry-gated and rate-limited.
"""
import pytest
from fastapi.testclient import TestClient

from PE.weespas.main import app
from PE.weespas.routers.insar import SHOPS_BY_BUILDINGS_MAX
from PE.weespas.services import commerce_read_client, entitlement_service
from PE.weespas.services.auth_service import TelemetryPrincipal, require_insar_telemetry_principal

from tests.building_identity_helpers import wsp

URL = "/api/v1/insar/shops/by-buildings"
B1, B2, B3 = wsp(1), wsp(2), wsp(3)


# M14 (H14.2 / H14.3, 2026-12-20): these older routes now place shops in a building only once the Twin registry confirms
# the identity NOW (services/twin_identity_client.verify_identities, fail closed). Every test here that is about the
# RESOLUTION has the registry confirm a GENUINE identity (monkeypatched, as the commerce read is); the M14 tests below
# change the verdict.
GENUINE = {"state": "eligible", "development_data": False, "building_claim": "verified_building_link", "reason": None}


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    from PE.weespas.services import twin_identity_client as tic
    verdicts: dict = {}
    asked: list = []

    def verify(ids, sub, *, sid=None, epoch=0, cached=False, deadline_s=None):
        ids = list(ids)
        asked.append(ids)
        return {w: verdicts.get(w) or tic.verdict(w, tic.ELIGIBLE, "", development_data=False) for w in ids}
    monkeypatch.setattr(tic, "verify_identities", verify)
    return {"verdicts": verdicts, "asked": asked, "tic": tic}


@pytest.fixture
def env(monkeypatch):
    calls: list = []
    rows = [
        {"wsp_id": B1, "shop_id": "shop-b", "name": "Salon Pendo", "category": None},
        {"wsp_id": B1, "shop_id": "shop-a", "name": "Duka la Juma", "category": "grocery", "floor": "G"},
        {"wsp_id": B2, "shop_id": "shop-c", "name": "Hardware", "category": "hardware"},
        {"wsp_id": wsp(40), "shop_id": "shop-x", "name": "Not asked"},
        {"wsp_id": B1, "shop_id": None, "name": "No id"},
        {"shop_id": "shop-y", "name": "No building"},
    ]
    state = {"fail": False}

    def shops_by_building(user_id, role, wsp_ids, *, sid=None, epoch=0):
        calls.append((user_id, role, list(wsp_ids), sid, epoch))
        if state["fail"]:
            raise commerce_read_client.CommerceReadError("shops_by_building request failed: Timeout")
        return rows

    monkeypatch.setattr(commerce_read_client, "shops_by_building", shops_by_building)
    monkeypatch.setattr(commerce_read_client, "shops_by_property",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no property stitch")))
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    app.dependency_overrides[require_insar_telemetry_principal] = \
        lambda: TelemetryPrincipal(sub="user-1", sid="sid-1", epoch=3)
    yield {"client": TestClient(app), "calls": calls, "state": state}
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)


def _get(env, ids):
    return env["client"].get(URL, params=[("wsp_id", w) for w in ids])


def test_one_request_one_commerce_read_each_building_its_own_shops(env):
    r = _get(env, [B1, B2, B3, B1])
    assert r.status_code == 200
    assert r.json() == {"partial": False, "buildings": {
        B1: [{"shop_id": "shop-a", "name": "Duka la Juma", "category": "grocery", "wsp_id": B1, "floor": "G"},
             {"shop_id": "shop-b", "name": "Salon Pendo", "category": None, "wsp_id": B1}],
        B2: [{"shop_id": "shop-c", "name": "Hardware", "category": "hardware", "wsp_id": B2}],
    }, "identities": {B1: GENUINE, B2: GENUINE}}
    # one bounded read for all asked buildings (a repeated identity counts once), bound to the session
    assert env["calls"] == [("user-1", "user", [B1, B2, B3], "sid-1", 3)]


@pytest.mark.parametrize("ids", [[], ["not-a-wsp-id"], [B1, "wsp:building:short"],
                                 [wsp(i) for i in range(SHOPS_BY_BUILDINGS_MAX + 1)]])
def test_bad_requests_are_422_and_ask_commerce_nothing(env, ids):
    assert _get(env, ids).status_code == 422
    assert env["calls"] == []


def test_the_cap_itself_is_accepted(env):
    assert _get(env, [wsp(i) for i in range(SHOPS_BY_BUILDINGS_MAX)]).status_code == 200


def test_a_commerce_failure_is_partial_not_no_shops(env):
    env["state"]["fail"] = True
    assert _get(env, [B1]).json() == {"buildings": {}, "partial": True}


def test_rate_limited(env, monkeypatch):
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: False)
    assert _get(env, [B1]).status_code == 429
    assert env["calls"] == []


def test_telemetry_gated(env):
    app.dependency_overrides.pop(require_insar_telemetry_principal, None)
    assert _get(env, [B1]).status_code == 401


# ---- M14 (H14.2 / H14.3) ---------------------------------------------------------------------------------------

def test_m14_only_buildings_the_registry_confirms_carry_shops(env, registry):
    tic = registry["tic"]
    registry["verdicts"][B1] = tic.verdict(B1, "unverified", "twin-timeout")
    registry["verdicts"][B2] = tic.verdict(B2, "eligible", "", development_data=True)
    body = _get(env, [B1, B2, B3]).json()
    assert list(body["buildings"]) == [B2]                              # B1 withheld; B3 had no shop
    assert body["identities"][B1] == {"state": "unverified", "development_data": None, "building_claim": "unverified",
                                      "reason": "twin-timeout"}
    assert body["identities"][B2]["building_claim"] == "development_building_link"
    assert registry["asked"] == [[B1, B2]]                              # only buildings that had shops were asked
