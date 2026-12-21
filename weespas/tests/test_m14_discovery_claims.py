"""M14 — H14.3 (AC-14H-1, AC-14H-2): the Weespas door decides, from the Twin registry's verdict, what each discovery
card CLAIMS about a building — and a shop marker is never a building link (2026-12-20).

``claims`` on every card leaving ``/insar/discovery/*`` is computed HERE (never taken from upstream):

  point      ``shop_published_point`` (the shop's own point: a placement) | ``none``
  building   ``verified_building_link``     — the registry confirmed a GENUINE (non-development) identity
             ``development_building_link``  — eligible on the development tap, a DEVELOPMENT identity ("Development
                                              data"): never presented as verified
             ``withheld`` / ``unverified``  — the association is removed (``building: null``)
             ``none``                       — the card names no building (a placement only)
  verified_building_link  true only for the first.

SYNTHETIC answers (stand-in twin + monkeypatched Commerce read through the REAL allow-list) — component / integration
evidence with stand-ins, never browser evidence and never genuine linked-shop evidence.
"""
import json

from PE.weespas.core.config import settings

from tests.building_identity_helpers import wsp
from tests.test_discovery_identity_verification import (  # noqa: F401  (fixtures)
    FORMAT, _buildings_answer, _card, _get_buildings, asset, dev_asset, door, twin,
)

B1, B2, B3 = wsp(1), wsp(2), wsp(3)


def _mapped(card, lat=-1.29, lng=36.78):
    return {**card, "location": {"status": "mapped", "lat": lat, "lng": lng, "basis": "shop_published_point"}}


def _forged(card):
    """An upstream card that tries to claim a verified link on its own — must never survive the door."""
    return {**card, "claims": {"point": "shop_published_point", "building": "verified_building_link",
                               "verified_building_link": True}}


def test_m14_every_card_claim_is_decided_by_the_door_from_the_registry_verdict(door):
    cards = [_forged(_mapped(_card("genuine", B1, False))), _forged(_mapped(_card("devlink", B2, True))),
             _forged(_mapped(_card("genuine-in-dev", B2, False))),
             _forged(_mapped(_card("retired", B3, False))), _forged(_mapped(_card("placement", None, False))),
             _forged(_card("nopoint", None, False))]
    door["state"]["answer"] = {"shops": {"format": FORMAT, "shops": cards, "next_cursor": None}}
    door["twin"].assets = {B1: asset(B1, twin_env="development"), B2: dev_asset(B2),
                           B3: dev_asset(B3, status="retired")}
    got = {c["shop_id"]: c for c in door["client"].get("/api/v1/insar/discovery/shops").json()["shops"]}
    assert got["genuine"]["claims"] == {"point": "shop_published_point", "building": "verified_building_link",
                                        "verified_building_link": True}
    # a development identity: eligible on the development tap, labelled, NEVER verified
    assert got["devlink"]["claims"] == {"point": "shop_published_point", "building": "development_building_link",
                                        "verified_building_link": False}
    assert got["devlink"]["building_identity"] == {"state": "eligible", "development_data": True, "origin": "synthetic"}
    # M13 AC-13H-17 with M14: a GENUINE shop is never linked to a development building — withheld, no building claim
    assert got["genuine-in-dev"]["building"] is None and got["genuine-in-dev"]["claims"]["building"] == "withheld"
    assert got["genuine-in-dev"]["building_identity"] == {"state": "ineligible", "reason": "origin-mismatch"}
    assert got["retired"]["claims"]["building"] == "withheld" and got["retired"]["building"] is None
    # a marker at the shop's own point: a placement, no building claim at all (the forged claim is gone)
    assert got["placement"]["claims"] == {"point": "shop_published_point", "building": "none",
                                          "verified_building_link": False}
    assert got["nopoint"]["claims"] == {"point": "none", "building": "none", "verified_building_link": False}


def test_m14_a_twin_outage_turns_every_link_into_unverified_never_verified(door):
    door["state"]["answer"] = {"shops": {"format": FORMAT, "next_cursor": None,
                                         "shops": [_forged(_mapped(_card("s1", B1, False)))]}}
    door["twin"].status = 503
    card = door["client"].get("/api/v1/insar/discovery/shops").json()["shops"][0]
    assert card["building"] is None and card["claims"]["building"] == "unverified"
    assert card["claims"]["verified_building_link"] is False


def test_m14_several_businesses_and_shops_in_one_building_each_carry_their_own_claim(door):
    shops = [_mapped(_card(f"s{i}", B1, True, biz=f"biz-{i % 2}")) for i in range(3)]       # 3 shops, 2 businesses (development, in a development building)
    door["state"]["answer"] = _buildings_answer((B1, shops))
    door["twin"].assets = {B1: dev_asset(B1)}
    body = _get_buildings(door, B1)
    b = body["buildings"][0]
    assert [c["shop_id"] for c in b["shops"]] == ["s0", "s1", "s2"] and len({c["business_id"] for c in b["shops"]}) == 2
    assert all(c["claims"]["building"] == "development_building_link" and not c["claims"]["verified_building_link"]
               for c in b["shops"])
    assert b["identity"]["development_data"] is True


def test_m14_production_tap_a_development_identity_is_withheld_and_nothing_development_is_verified(door, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    door["state"]["answer"] = {"shops": {"format": FORMAT, "next_cursor": None, "shops": [
        _mapped(_card("genuine-in-dev-building", B2, False)), _mapped(_card("generated", None, True))]}}
    door["twin"].assets = {B2: dev_asset(B2)}
    body = door["client"].get("/api/v1/insar/discovery/shops").json()
    assert body["environment"] == "production" and body["withheld_development"] == 1
    assert [c["shop_id"] for c in body["shops"]] == ["genuine-in-dev-building"]
    card = body["shops"][0]
    assert card["building"] is None and card["claims"]["building"] == "withheld"
    assert "development_building_link" not in json.dumps(body) and "verified_building_link\": true" not in json.dumps(body)
