"""M13 H13.15 — AC-13H-17 in Weespas: the data mode from APP_ENV, and record origin through the discovery door.

  * the mode: production / empty → real; development / test → synthetic; anything else refuses the START (request-time
    code keeps reading an unknown value as production — fail safe); a real-mode start refuses a database marked for
    development data;
  * every card leaves with ``provenance.origin`` (real / synthetic / unknown) next to ``development_data``; a stated
    origin that contradicts the flag makes the card UNKNOWN — never genuine;
  * a shop is placed in a building only when its record origin is the identity's own (``origin-mismatch`` otherwise,
    counted in ``withheld_origin_mismatch``): on the marker route the mismatching shops are withheld, on the list routes
    the association is; every eligible building / card names the identity's ``origin``;
  * the twin's stated eligibility ``origin`` must agree with its own flags.

Stand-in twin and Commerce (the real allow-list, the real routes, the real verdict code: tests/
test_discovery_identity_verification.py fixtures). Fixture shops and identities only.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from PE.ops import data_origin as O
from PE.weespas import main as weespas_main
from PE.weespas.core import data_origin as DO
from PE.weespas.core.config import settings
from PE.weespas.routers import insar_discovery as door_router
from PE.weespas.services import twin_identity_client as tic

from tests.test_discovery_identity_verification import (  # noqa: F401  (fixtures)
    B1, B2, B3, FORMAT, NOW, _buildings_answer, _card, _get_buildings, asset, dev_asset, door, twin,
)


# ----------------------------- the mode -----------------------------

def test_the_mode_is_derived_from_app_env(monkeypatch):
    for value, mode in (("production", "real"), ("", "real"), ("development", "synthetic"), ("test", "synthetic"),
                        ("Production", "real")):
        monkeypatch.setattr(settings, "app_env", value)
        assert DO.process_mode() == mode, value
    for bad in ("staging", "prod", "dev", "real", "testing"):
        monkeypatch.setattr(settings, "app_env", bad)
        with pytest.raises(DO.DataModeRefused, match="APP_ENV"):
            DO.process_mode()


def test_start_up_refuses_an_unknown_app_env_before_anything_else(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "staging")
    touched = []
    monkeypatch.setattr(weespas_main, "create_tables", lambda: touched.append("create"))
    monkeypatch.setattr(weespas_main, "verify_database", lambda *a, **k: touched.append("verify"))
    with pytest.raises(DO.DataModeRefused, match="APP_ENV='staging'"):
        asyncio.run(weespas_main.startup_event())
    assert touched == []


class _MarkedEngine:
    """UNIT stand-in for a PostgreSQL engine whose database carries ``marker`` (the Weespas profile has no PostgreSQL;
    the SQL is ops/data_origin.MARKER_SQL, exercised on real PostgreSQL by the Commerce and Twin suites)."""

    class dialect:  # noqa: N801
        name = "postgresql"

    def __init__(self, marker):
        self.marker = marker

    def connect(self):
        engine = self

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, stmt):
                assert "shobj_description" in str(stmt)

                class _R:
                    def scalar(self_inner):
                        return engine.marker
                return _R()
        return _Conn()


def test_a_real_mode_start_refuses_a_database_marked_for_development_data(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    assert DO.check_startup(_MarkedEngine(None)) == "real"
    assert DO.check_startup(_MarkedEngine("a production database")) == "real"
    for marker in ("pe-demo-seed:development", "pe-demo-seed:disposable", "pe-demo-seed:disposable:test-fixture"):
        with pytest.raises(DO.DataModeRefused, match="marked for development data"):
            DO.check_startup(_MarkedEngine(marker))
    monkeypatch.setattr(settings, "app_env", "development")
    assert DO.check_startup(_MarkedEngine("pe-demo-seed:development")) == "synthetic"


# ----------------------------- origin on cards -----------------------------

def test_every_card_carries_its_origin_and_a_contradiction_is_unknown(door, monkeypatch):
    contra = _card("c", None, False)
    contra["provenance"]["origin"] = "synthetic"                        # the flag says genuine, the origin does not
    door["state"]["answer"] = {"shops": {"format": FORMAT, "next_cursor": None,
                                         "shops": [_card("g", None, False), _card("d", None, True),
                                                   _card("n", None, None), contra]}}
    body = door["client"].get("/api/v1/insar/discovery/shops").json()
    assert [(s["shop_id"], s["provenance"]["development_data"], s["provenance"]["origin"]) for s in body["shops"]] == [
        ("g", False, "real"), ("d", True, "synthetic"), ("n", None, "unknown"), ("c", None, "unknown")]
    monkeypatch.setattr(settings, "app_env", "production")
    body = door["client"].get("/api/v1/insar/discovery/shops").json()
    assert [s["shop_id"] for s in body["shops"]] == ["g"] and body["withheld_development"] == 3


# ----------------------------- origin when deciding eligibility -----------------------------

def test_the_marker_route_places_only_shops_of_the_identitys_own_origin(door):
    door["state"]["answer"] = _buildings_answer(
        (B1, [_card("g1", B1, False), _card("d1", B1, True), _card("n1", B1, None)]),       # a REAL identity
        (B2, [_card("d2", B2, True), _card("g2", B2, False)]),                               # a DEVELOPMENT identity
        (B3, [_card("g3", B3, False)]))                                                       # development, real shop
    door["twin"].assets = {B1: asset(B1, twin_env="development"), B2: dev_asset(B2), B3: dev_asset(B3)}
    body = _get_buildings(door, B1, B2, B3)
    got = {b["wsp_id"]: ([c["shop_id"] for c in b["shops"]], b["identity"]) for b in body["buildings"]}
    assert got[B1][0] == ["g1"] and got[B1][1]["origin"] == "real"
    assert got[B2][0] == ["d2"] and got[B2][1]["origin"] == "synthetic"
    assert body["withheld"] == [{"wsp_id": B3, "state": "ineligible", "reason": "origin-mismatch", "shops": 1}]
    assert body["withheld_origin_mismatch"] == 4                        # d1, n1 · g2 · g3
    for c in body["buildings"][0]["shops"] + body["buildings"][1]["shops"]:
        assert c["building_identity"]["origin"] == c["provenance"]["origin"]
    for gone in ("d1", "n1", "g2", "g3"):
        assert gone not in json.dumps(body["buildings"])


def test_a_list_card_keeps_its_building_only_for_an_identity_of_its_own_origin(door):
    door["state"]["answer"] = {"shops": {"format": FORMAT, "next_cursor": None, "shops": [
        _card("real-in-real", B1, False), _card("syn-in-real", B1, True), _card("unknown-in-real", B1, None),
        _card("syn-in-dev", B2, True), _card("real-in-dev", B2, False)]}}
    door["twin"].assets = {B1: asset(B1, twin_env="development"), B2: dev_asset(B2)}
    body = door["client"].get("/api/v1/insar/discovery/shops").json()
    got = {s["shop_id"]: s for s in body["shops"]}
    assert got["real-in-real"]["building"] == {"wsp_id": B1}
    assert got["real-in-real"]["building_identity"] == {"state": "eligible", "development_data": False, "origin": "real"}
    assert got["syn-in-dev"]["building_identity"] == {"state": "eligible", "development_data": True, "origin": "synthetic"}
    for refused in ("syn-in-real", "unknown-in-real", "real-in-dev"):
        assert got[refused]["building"] is None                        # the shop stays discoverable …
        assert got[refused]["building_identity"] == {"state": "ineligible", "reason": "origin-mismatch"}   # … unplaced
    assert body["withheld_origin_mismatch"] == 3


def test_the_twins_stated_origin_must_agree_with_its_flags():
    ok = asset(B1)
    ok["discovery_eligibility"]["origin"] = "real"
    assert tic.verify_asset(ok, B1, production_tap=True, now=NOW)["state"] == "eligible"
    bad = asset(B1)
    bad["discovery_eligibility"]["origin"] = "synthetic"
    assert tic.verify_asset(bad, B1, production_tap=True, now=NOW)["reason"] == "eligibility-inconsistent"
    dev = dev_asset(B1)
    dev["discovery_eligibility"]["origin"] = "real"
    assert tic.verify_asset(dev, B1, production_tap=False, now=NOW)["reason"] == "eligibility-inconsistent"
    assert tic.identity_origin({"state": "eligible", "development_data": True}) == "synthetic"
    assert tic.identity_origin({"state": "eligible", "development_data": False}) == "real"
    assert tic.identity_origin({"state": "ineligible", "development_data": False}) == "unknown"
    assert door_router.record_origin({"provenance": {"development_data": True, "origin": "synthetic"}}) == "synthetic"
    assert door_router.record_origin({}) == O.UNKNOWN
