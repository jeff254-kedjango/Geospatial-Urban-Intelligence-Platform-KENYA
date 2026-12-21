"""M14 — H14 discovery and urban-analysis integrity, Commerce side (AC-14H-1, AC-14H-2, AC-14H-3; 2026-12-20).

The Owner's rule: displaying a shop marker on a map and establishing a verified relationship between that shop and a
physical building are TWO DIFFERENT CLAIMS and stay distinct in PE. Commerce's part:

  AC-14H-2  every card carries ``claims`` — ``point`` (a placement at the shop's OWN published point, never a building)
            and, separately, ``building`` (``twin_link_unconfirmed`` only for a twin LINK; ``none`` otherwise) with
            ``verified_building_link`` ALWAYS false: Commerce never confirms an identity (the Twin registry does).
            wsp_id ≠ business_id ≠ shop_id; several businesses and shops in one building each keep their own card.
  AC-14H-1  development-generated shops are flagged on the development tap and EXCLUDED on the production tap —
            now also from the older shop-location reads beside the contract (``POST /shops/by-property``,
            ``POST /shops/by-building``, ``GET /shops/{id}/building``: the InSAR map's pins and building lookups),
            which fail closed (503) when the provenance cannot be read. A simulated placement is never a building.
  AC-14H-3  no private customer or shop field / value in any of these answers; shops of an inactive business are in
            none of them (eligibility); no shop context, the read scope only (tenant scope).

SYNTHETIC TEST FIXTURE (tests/discovery_support.py): made-up businesses, shops and canonical-FORM building identities
in a disposable test database (SQLite, and PostgreSQL as ``commerce_app`` in the commerce-postgres pass).
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from PE.commerce.main import app
from PE.commerce.models.business import Business
from PE.commerce.models.listing import Listing
from PE.commerce.routers import discovery as discovery_router
from PE.commerce.services import discovery

from .discovery_support import (
    KILIMANI, LEGAL, REGISTRATION, STOCK, STREET_LINE, WSP_EIGHT, WSP_ONE, WSP_REVIEW, WSP_THREE, build_market, by_id,
    _owner, drop_provenance, get, place_simulated, record_synthetic,
)
from .governance_support import API, auth
from .operations_support import ok, ops_client
from .test_discovery_public_fields import NEVER_PUBLIC, OD25


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def market(request, client, db_session):
    w = build_market(client, db_session, request)
    # the property stitch of the older InSAR shop pins (POST /shops/by-property): two shops on one footprint (written
    # with the owner credential of this disposable test database, as the other test-world rows)
    db_session.rollback()
    with _owner(request, db_session).begin() as c:
        c.execute(text("UPDATE shops SET property_uuid = 'm14-footprint-1' WHERE id IN (:a, :b)"),
                  {"a": w["shops"]["m3a"], "b": w["shops"]["b3"]})
    return w


@pytest.fixture
def production(monkeypatch):
    def on():
        fake = SimpleNamespace(is_production=lambda: True)
        monkeypatch.setattr(discovery, "settings", fake)
        monkeypatch.setattr(discovery_router, "settings", fake)
    return on


def _by_building(client, *wsp_ids, who="m14-visitor"):
    return client.post(f"{API}/shops/by-building", json={"wsp_ids": list(wsp_ids)}, headers=auth(who))


def _by_property(client, *uuids, who="m14-visitor"):
    return client.post(f"{API}/shops/by-property", json={"property_uuids": list(uuids)}, headers=auth(who))


def _all_cards(client, market) -> dict:
    s = market["shops"]
    cards = {}
    for c in ok(get(client, "/discovery/shops", limit=50))["shops"]:
        cards.setdefault(c["shop_id"], []).append(("shops", c))
    for b in ok(get(client, "/discovery/buildings", wsp_id=[WSP_ONE, WSP_THREE, WSP_EIGHT]))["buildings"]:
        for c in b["shops"]:
            cards.setdefault(c["shop_id"], []).append(("buildings", c))
    for c in ok(get(client, "/discovery/street", line=STREET_LINE, width_m=100))["shops"]:
        cards.setdefault(c["shop_id"], []).append(("street", c))
    for p in ok(get(client, "/discovery/products", limit=50))["products"]:
        cards.setdefault(p["shop"]["shop_id"], []).append(("products", p["shop"]))
    c = ok(get(client, f"/discovery/shops/{s['mw']}"))["shop"]
    cards.setdefault(c["shop_id"], []).append(("shop", c))
    for c in ok(get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["mw"], s["mnone"]]}))["shops"]:
        cards.setdefault(c["shop_id"], []).append(("compare", c))
    return cards


# ----------------------------- AC-14H-2: the claims stay distinct -----------------------------

def test_ac_14h_2_every_card_separates_the_placement_from_an_unconfirmed_building_link(client, market):
    s = market["shops"]
    linked = set(market["one"]) | set(market["three"]) | set(market["eight"])
    cards = _all_cards(client, market)
    assert set(s.values()) <= set(cards)
    for sid, seen in cards.items():
        for route, c in seen:
            claims = c["claims"]
            assert claims["verified_building_link"] is False, (route, sid)          # never from Commerce
            assert claims["point"] == ("shop_published_point" if c["location"]["status"] == "mapped" else "none")
            if sid in linked:
                assert claims["building"] == "twin_link_unconfirmed" and c["building"]["wsp_id"].startswith(
                    "wsp:building:"), (route, sid)
            else:
                assert claims["building"] == "none" and c["building"] is None, (route, sid)
    # an unlinked shop with a point: a placement only — its marker says nothing about a building
    west = cards[s["mw"]][0][1]
    assert west["claims"] == {"point": "shop_published_point", "building": "none", "verified_building_link": False}
    assert west["location"]["basis"] == "shop_published_point"
    # no point at all: neither a placement nor a building
    assert cards[s["mnone"]][0][1]["claims"] == {"point": "none", "building": "none", "verified_building_link": False}
    # a disputed reference (conflict) is no building claim, wherever it appears
    assert all(c["claims"]["building"] == "none" for _r, c in cards[s["pconf"]])
    contract = ok(get(client, "/discovery/contract"))
    assert "never" in contract["claims"]["point"] and "always false" in contract["claims"]["verified_building_link"]
    assert "DS-COM-001" in contract["claims"]["third_party_places"]


def test_ac_14h_2_several_businesses_and_shops_in_one_building_each_keep_their_own_identity(client, market):
    s = market["shops"]
    got = {b["wsp_id"]: b["shops"] for b in
           ok(get(client, "/discovery/buildings", wsp_id=[WSP_THREE, WSP_EIGHT]))["buildings"]}
    three = by_id(got[WSP_THREE])
    assert set(three) == {s["m3a"], s["m3b"], s["b3"]}                    # three shops …
    assert {c["business_id"] for c in three.values()} == {market["meats"], market["bakes"]}     # … of two businesses
    assert {(c["building"]["floor"], c["building"]["unit"]) for c in three.values() if c["business_id"] == market["meats"]} \
        == {("G", "1"), ("1", "7")}
    eight = by_id(got[WSP_EIGHT])
    assert len(eight) == 8 and len({c["business_id"] for c in eight.values()}) == 3
    for c in list(three.values()) + list(eight.values()):
        ids = {c["shop_id"], c["business_id"], c["building"]["wsp_id"]}
        assert len(ids) == 3                                               # wsp_id ≠ business_id ≠ shop_id
    # the older lookup keeps every shop its own item too (each with its business and its provenance)
    rows = ok(_by_building(client, WSP_THREE))["shops"]
    assert {r["shop_id"] for r in rows} == {s["m3a"], s["m3b"], s["b3"]}
    assert {r["business_id"] for r in rows} == {market["meats"], market["bakes"]}
    assert all(r["development_data"] is False for r in rows)
    # two shops of two businesses on one property-stitch footprint: two entries, never collapsed
    pins = ok(_by_property(client, "m14-footprint-1"))["shops"]
    assert {p["shop_id"] for p in pins} == {s["m3a"], s["b3"]} and all(p["development_data"] is False for p in pins)


# ----------------------------- AC-14H-1: synthetic origin never passes as real -----------------------------

def test_ac_14h_1_development_tap_flags_development_shops_on_the_older_location_reads(request, client, market,
                                                                                     db_session):
    s = market["shops"]
    record_synthetic(request, db_session, "shop", s["b3"])
    rows = {r["shop_id"]: r for r in ok(_by_building(client, WSP_THREE))["shops"]}
    assert rows[s["b3"]]["development_data"] is True and rows[s["m3a"]]["development_data"] is False
    pins = {p["shop_id"]: p for p in ok(_by_property(client, "m14-footprint-1"))["shops"]}
    assert pins[s["b3"]]["development_data"] is True and pins[s["m3a"]]["development_data"] is False
    assert ok(client.get(f"{API}/shops/{s['b3']}/building", headers=auth("m14-visitor")))["development_data"] is True
    # the card: flagged AND still only an unconfirmed link (development never becomes "verified" here)
    card = ok(get(client, f"/discovery/shops/{s['b3']}"))["shop"]
    assert card["provenance"]["development_data"] is True
    assert card["claims"]["building"] == "twin_link_unconfirmed" and card["claims"]["verified_building_link"] is False


def test_ac_14h_1_development_tap_unreadable_provenance_is_unknown_on_the_older_reads(request, client, market,
                                                                                     db_session):
    drop_provenance(request, db_session)
    assert all(r["development_data"] is None for r in ok(_by_building(client, WSP_THREE))["shops"])
    assert all(p["development_data"] is None for p in ok(_by_property(client, "m14-footprint-1"))["shops"])
    app.dependency_overrides.clear()


def test_ac_14h_1_production_tap_excludes_development_shops_from_the_older_location_reads(request, client, market,
                                                                                        db_session, production):
    s = market["shops"]
    record_synthetic(request, db_session, "shop", s["b3"])
    record_synthetic(request, db_session, "business", market["pharma"])
    production()
    rows = ok(_by_building(client, WSP_THREE, WSP_EIGHT))["shops"]
    ids = {r["shop_id"] for r in rows}
    assert s["b3"] not in ids and {s["m3a"], s["m3b"]} <= ids
    assert not {s["p8"], s["p8b"], s["p8c"]} & ids                         # a development BUSINESS: all its shops
    assert all(r["development_data"] is False for r in rows)
    pins = ok(_by_property(client, "m14-footprint-1"))["shops"]
    assert [p["shop_id"] for p in pins] == [s["m3a"]]
    assert client.get(f"{API}/shops/{s['b3']}/building", headers=auth("m14-visitor")).status_code == 404
    genuine = ok(client.get(f"{API}/shops/{s['m3a']}/building", headers=auth("m14-visitor")))
    assert genuine["status"] == "linked" and genuine["development_data"] is False
    # and the contract's own routes, as before
    assert s["b3"] not in by_id(ok(get(client, "/discovery/buildings", wsp_id=[WSP_THREE]))["buildings"][0]["shops"])


def test_ac_14h_1_production_tap_fails_closed_on_the_older_reads_when_provenance_is_unreadable(request, client, market,
                                                                                             db_session, production):
    s = market["shops"]
    drop_provenance(request, db_session)
    production()
    for r in (_by_building(client, WSP_THREE), _by_property(client, "m14-footprint-1"),
              client.get(f"{API}/shops/{s['m3a']}/building", headers=auth("m14-visitor"))):
        assert r.status_code == 503 and r.json()["detail"]["code"] == "provenance-unavailable", r.text
    app.dependency_overrides.clear()


def test_ac_14h_1_a_simulated_placement_is_never_a_building_claim(request, client, market, db_session, monkeypatch):
    s = market["shops"]
    monkeypatch.setenv("COMMERCE_DISCOVERY_DEV_PLACEMENTS", "1")
    place_simulated(request, db_session, s["mw"], KILIMANI[0] + 0.001, KILIMANI[1] + 0.001)
    body = ok(get(client, "/discovery/dev/placements", bbox="36.70,-1.35,36.90,-1.20"))
    assert body["simulated"] is True and body["label"] == "simulated_development_placement"
    for p in body["placements"]:
        assert set(p) == {"shop_id", "name", "lat", "lng", "county_code", "label"}       # no wsp_id, no candidate id
    # the placed shop's own card is unchanged: a point of its own, no building claim
    card = ok(get(client, f"/discovery/shops/{s['mw']}"))["shop"]
    assert card["building"] is None and card["claims"]["building"] == "none"
    assert ok(get(client, "/discovery/buildings", wsp_id=[WSP_REVIEW]))["buildings"] == []


# ----------------------------- AC-14H-3: privacy, eligibility, scope -----------------------------

def _keys(value) -> set:
    if isinstance(value, dict):
        return set(value) | set().union(*(_keys(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_keys(v) for v in value)) if value else set()
    return set()


def test_ac_14h_3_no_private_field_or_value_in_any_discovery_or_location_answer(client, market, db_session):
    s = market["shops"]
    owner_view = ok(client.get(f"{API}/sellers/me/credit-profile", headers=auth(market["own1"])))
    draft = db_session.get(Listing, market["draft"]).title
    db_session.rollback()
    secrets = [LEGAL, REGISTRATION, str(STOCK), draft, market["buyer"], market["buyer2"], market["own1"], market["own2"],
               str(owner_view.get("revenue_cents"))]
    answers = {
        "shops": get(client, "/discovery/shops", limit=50), "shop": get(client, f"/discovery/shops/{s['m1']}"),
        "products": get(client, "/discovery/products", limit=50),
        "buildings": get(client, "/discovery/buildings", wsp_id=[WSP_ONE, WSP_THREE, WSP_EIGHT]),
        "street": get(client, "/discovery/street", line=STREET_LINE, width_m=100),
        "compare": get(client, f"/discovery/compare/{s['m1']}", **{"with": [s["m3a"]]}),
        "neighbourhoods": get(client, "/discovery/neighbourhoods"),
        "by-building": _by_building(client, WSP_THREE, WSP_EIGHT),
        "shop-building": client.get(f"{API}/shops/{s['m3a']}/building", headers=auth("m14-visitor")),
    }
    for name, r in answers.items():
        body = ok(r)
        keys = _keys(body)
        assert not keys & NEVER_PUBLIC, (name, sorted(keys & NEVER_PUBLIC))
        assert not keys & OD25, (name, sorted(keys & OD25))
        text = r.text
        for value in secrets:
            assert value not in text, (name, value)
    # the property stitch answer names the caller's own footprints (asked) and nothing private besides
    pins = ok(_by_property(client, "m14-footprint-1"))
    assert _keys(pins) <= {"shops", "property_uuid", "shop_id", "name", "category", "wsp_id", "development_data"}


def test_ac_14h_3_shops_of_an_inactive_business_are_in_no_discovery_or_location_answer(client, market, db_session):
    s = market["shops"]
    biz = db_session.get(Business, market["bakes"])
    biz.status = "suspended"
    db_session.commit()
    gone = {s["b3"], s["b80"], s["b81"]}
    assert not gone & set(by_id(ok(get(client, "/discovery/shops", limit=50))["shops"]))
    assert not gone & {r["shop_id"] for r in ok(_by_building(client, WSP_THREE, WSP_EIGHT))["shops"]}
    assert [p["shop_id"] for p in ok(_by_property(client, "m14-footprint-1"))["shops"]] == [s["m3a"]]
    assert client.get(f"{API}/shops/{s['b3']}/building", headers=auth("m14-visitor")).status_code == 404
    assert get(client, f"/discovery/shops/{s['b3']}").status_code == 404


def test_ac_14h_3_an_owner_or_staff_token_sees_exactly_what_a_visitor_sees(client, market):
    """Discovery has no shop context: being the Owner of a shop adds nothing private to its public answers."""
    s = market["shops"]
    for path, params in (("/discovery/buildings", {"wsp_id": [WSP_THREE]}), (f"/discovery/shops/{s['m3a']}", {})):
        visitor = ok(get(client, path, **params))
        owner = ok(get(client, path, who=market["own1"], **params))
        assert visitor == owner, path
    assert ok(_by_building(client, WSP_THREE)) == ok(_by_building(client, WSP_THREE, who=market["own1"]))
