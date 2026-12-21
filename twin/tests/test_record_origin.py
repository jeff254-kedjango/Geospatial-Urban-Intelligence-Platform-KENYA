"""M13 H13.15 — AC-13H-17 at the twin: record origin on references and eligibility; the data mode from TWIN_ENV.

  * the mode: production / unset → real; development → synthetic; anything else refused;
  * references (twin/identity/references.py): a reference that states its record's origin is linked only to an
    identity of the same origin (refused otherwise, as `invalid` with `refusal: origin_mismatch`, nothing written,
    counted in `origin_refused`); the origin is echoed and the identity's origin named; an origin nobody defined
    refuses the bundle; in real mode a stated synthetic record and every reference to a simulated identity are refused,
    and the command line refuses an unknown TWIN_ENV and a database marked for development data;
  * eligibility (twin/api/discovery_eligibility.py): the block names the identity's `origin`; a stated
    `record_origin` of another origin makes the identity ineligible (`origin-mismatch`), in the unit rule and through
    GET /v1/assets/{wsp_id}?record_origin=…; a production API refuses to start on a marked database.

UNIT tests need no database; the others run on a DISPOSABLE test registry whose identities are all artificial fixtures
(origin `simulated`, i.e. development-class). No real identity exists in any test registry: the real-identity side of
the rule is unit-only. Nothing here is evidence about a real shop or building.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from PE.twin import data_origin as DO
from PE.twin import db as twin_db
from PE.twin.api import discovery_eligibility as D
from PE.twin.api.app import create_app
from PE.twin.identity import references as XR

from .api_support import SCOPE, api, keys, reviewer_engine  # noqa: F401
from .identity_support import importer_env, package_alias
from .operations_support import SCENARIO, ops, point, ws1_runs, ws1_template  # noqa: F401

NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
WSP = "wsp:building:01J0C11TEST0000000000000A1"
MARKER = "pe-demo-seed:disposable"


# ----------------------------- UNIT: the mode and the vocabulary -----------------------------

def test_unit_the_mode_is_derived_from_twin_env():
    assert DO.process_mode({}) == "real"                               # unset: the strict default
    assert DO.process_mode({"TWIN_ENV": ""}) == "real"
    assert DO.process_mode({"TWIN_ENV": "production"}) == "real"
    assert DO.process_mode({"TWIN_ENV": "development"}) == "synthetic"
    for bad in ("staging", "test", "prod", "dev", "synthetic"):
        with pytest.raises(DO.DataModeRefused, match="not a known tap value"):
            DO.process_mode({"TWIN_ENV": bad})


def test_unit_identity_origin_and_the_link_rule():
    assert DO.identity_origin("simulated") == "synthetic"
    assert [DO.identity_origin(c) for c in ("satellite_derived", "field_observation", "external_reference")] == ["real"] * 3
    assert DO.identity_origin("derived") == DO.identity_origin(None) == "unknown"
    refuse = XR._origin_refusal
    assert refuse("real", "external_reference", None) is None and refuse("synthetic", "simulated", None) is None
    assert refuse(None, "simulated", None) is None                    # an older producer: the record rule cannot apply
    assert refuse("synthetic", "external_reference", None)["refusal"] == "origin_mismatch"   # synthetic shop → real
    assert refuse("real", "simulated", None)["refusal"] == "origin_mismatch"                 # real shop → development
    assert refuse("real", "derived", None)["refusal"] == "origin_mismatch"                   # unknown is never real
    assert refuse(None, "simulated", "real")["refusal"] == "synthetic_refused"               # real mode: no simulated
    assert refuse("real", "external_reference", "real") is None


def record(**over) -> dict:
    base = {"wsp_id": WSP, "kind": "building", "status": "active", "origin_class": "external_reference",
            "created_at": NOW, "valid_from": None, "valid_to": None, "issued_at": NOW,
            "provenance": {"rests_on_simulation": False},
            "admission": {"evidence_class": "real_data", "admitted_at": NOW}}
    return {**base, **over}


def dev_record(**over) -> dict:
    return record(origin_class="simulated", admission={"evidence_class": "artificial_test_fixture", "admitted_at": NOW},
                  **over)


@pytest.mark.parametrize("production", [True, False])
def test_unit_eligibility_names_the_origin_and_refuses_a_mismatched_record(production):
    real = D.evaluate(record(), [], production=production, now=NOW)
    assert real["eligible"] is True and real["origin"] == "real" and "record_origin" not in real
    ok = D.evaluate(record(), [], production=production, now=NOW, record_origin="real")
    assert ok["eligible"] is True and ok["record_origin"] == "real"
    bad = D.evaluate(record(), [], production=production, now=NOW, record_origin="synthetic")
    assert bad["eligible"] is False and "origin-mismatch" in bad["reasons"]


def test_unit_a_development_identity_is_synthetic_and_refuses_a_real_shop():
    dev = D.evaluate(dev_record(), [], production=False, now=NOW)
    assert dev["eligible"] is True and dev["origin"] == "synthetic" and dev["development_data"] is True
    assert D.evaluate(dev_record(), [], production=False, now=NOW, record_origin="synthetic")["eligible"] is True
    bad = D.evaluate(dev_record(), [], production=False, now=NOW, record_origin="real")
    assert bad["eligible"] is False and bad["reasons"] == ["origin-mismatch"]
    # a real origin class whose geometry rests on simulation is development data: synthetic, whatever the class says
    sim = D.evaluate(record(provenance={"rests_on_simulation": True}), [], production=False, now=NOW)
    assert sim["origin"] == "synthetic"


# ----------------------------- references on a disposable registry -----------------------------

def _bundle(refs: list) -> dict:
    doc = {"format": XR.BUNDLE_FORMAT, "source_id": "commerce.shop", "producer": "commerce",
           "source_version": "UNKNOWN", "actor": "test export", "references": refs}
    doc["bundle_sha256"] = XR.body_sha256(doc)
    return doc


def _apply(ops, doc: dict, **kw) -> dict:
    eng = ops.worker()
    try:
        return XR.apply_bundle(eng, doc, **kw)
    finally:
        eng.dispose()


def _open(ops) -> list:
    return [tuple(r) for r in ops.rows("SELECT external_id FROM asset_xref WHERE valid_to IS NULL "
                                       "AND source_id = 'commerce.shop' ORDER BY 1")]


def test_a_reference_of_stated_origin_links_only_to_an_identity_of_that_origin(ops):
    b = ops.admit(ops.candidate("FAR"))                                 # an artificial fixture: origin simulated
    lon, lat = point(SCENARIO["FAR"])
    res = _apply(ops, _bundle([
        {"external_id": "shop-syn", "action": "link", "lon": lon, "lat": lat, "origin": "synthetic"},
        {"external_id": "shop-real", "action": "link", "lon": lon, "lat": lat, "origin": "real"},
        {"external_id": "shop-asserted", "action": "link", "wsp_id": b.wsp_id, "origin": "real"},
        {"external_id": "shop-legacy", "action": "link", "lon": lon, "lat": lat}]))
    by = {r["external_id"]: r for r in res["results"]}
    assert (by["shop-syn"]["status"], by["shop-syn"]["wsp_id"]) == ("linked", b.wsp_id)
    assert by["shop-syn"]["origin"] == "synthetic" and by["shop-syn"]["identity_origin"] == "synthetic"
    for refused in ("shop-real", "shop-asserted"):
        assert by[refused]["status"] == "invalid" and by[refused]["wsp_id"] is None
        assert by[refused]["refusal"] == "origin_mismatch" and by[refused]["identity_origin"] == "synthetic"
        assert by[refused]["origin"] == "real" and "origin mismatch" in by[refused]["reason"]
    # an older producer states no origin: the record rule cannot apply (the mode rule still would); nothing is echoed
    assert by["shop-legacy"]["status"] == "linked" and "origin" not in by["shop-legacy"]
    assert "identity_origin" not in by["shop-legacy"]
    assert res["origin_refused"] == {"origin_mismatch": 2, "synthetic_refused": 0}
    assert res["counts"] == {"linked": 2, "invalid": 2}
    assert _open(ops) == [("shop-legacy",), ("shop-syn",)]              # nothing was written for a refused reference
    assert res["result_sha256"] == XR.body_sha256(res, "result_sha256")
    # a rerun changes nothing and refuses the same references again
    again = _apply(ops, _bundle([{"external_id": "shop-syn", "action": "link", "lon": lon, "lat": lat, "origin": "synthetic"},
                                 {"external_id": "shop-real", "action": "link", "lon": lon, "lat": lat, "origin": "real"}]))
    assert [r["status"] for r in again["results"]] == ["already_linked", "invalid"] and again["changed"] == 0


def test_an_established_reference_that_no_longer_matches_is_refused_and_left_as_it_is(ops):
    b = ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    assert _apply(ops, _bundle([{"external_id": "shop-1", "action": "link", "lon": lon, "lat": lat}]))["counts"] == {"linked": 1}
    res = _apply(ops, _bundle([{"external_id": "shop-1", "action": "link", "lon": lon, "lat": lat, "origin": "real"}]))
    (entry,) = res["results"]
    assert (entry["status"], entry["refusal"], entry["open_reference"]) == ("invalid", "origin_mismatch", b.wsp_id)
    assert _open(ops) == [("shop-1",)]                                  # never silently linked, never silently closed


def test_real_mode_refuses_synthetic_records_and_simulated_identities(ops):
    ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    res = _apply(ops, _bundle([
        {"external_id": "shop-syn", "action": "link", "lon": lon, "lat": lat, "origin": "synthetic"},
        {"external_id": "shop-legacy", "action": "link", "lon": lon, "lat": lat}]), mode="real")
    assert [(r["status"], r.get("refusal")) for r in res["results"]] == [("invalid", "synthetic_refused")] * 2
    assert res["origin_refused"] == {"origin_mismatch": 0, "synthetic_refused": 2} and res["data_mode"] == "real"
    assert _open(ops) == []


@pytest.mark.parametrize("bad", ["genuine", "REAL", "", None, 1, "unknown"])
def test_an_origin_nobody_defined_refuses_the_bundle(ops, bad):
    with pytest.raises(XR.Refused, match="origin"):
        _apply(ops, _bundle([{"external_id": "shop-1", "action": "link", "lon": 36.8, "lat": -1.29, "origin": bad}]))


def test_the_command_line_derives_its_mode_from_twin_env(ops, tmp_path):
    ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    src, out = tmp_path / "bundle.json", tmp_path / "result.json"
    XR.write_private(src, _bundle([{"external_id": "shop-syn", "action": "link", "lon": lon, "lat": lat,
                                    "origin": "synthetic"}]))
    with package_alias() as alias:
        base = {k: v for k, v in importer_env(alias, ops.db.url(ops.db.model.readwrite[0])).items() if k != "TWIN_ENV"}

        def run(**env):
            return subprocess.run([sys.executable, "-m", "PE.twin.identity", "link-references", str(src), "--out", str(out)],
                                  env={**base, **env}, capture_output=True, text=True, timeout=120)
        r = run(TWIN_ENV="staging")                                     # an unknown tap value: refused, nothing run
        assert r.returncode != 0 and not out.exists()
        r = run()                                                       # unset: real mode
        assert r.returncode == 0, r.stderr
        res = json.loads(out.read_text())
        assert res["data_mode"] == "real" and res["results"][0]["refusal"] == "synthetic_refused"
        r = run(TWIN_ENV="development")                                 # the development tap: linked
        assert r.returncode == 0, r.stderr
        res = json.loads(out.read_text())
        assert res["data_mode"] == "synthetic" and res["results"][0]["status"] == "linked"
        assert res["results"][0]["identity_origin"] == "synthetic"
        # production on a database marked for development data: refused before anything is read
        ops.db.cluster.admin(f'COMMENT ON DATABASE "{ops.db.name}" IS \'{MARKER}\'')
        try:
            out.unlink()
            r = run(TWIN_ENV="production")
            assert r.returncode == 1 and "marked for development data" in r.stderr and not out.exists()
        finally:
            ops.db.cluster.admin(f'COMMENT ON DATABASE "{ops.db.name}" IS NULL')


# ----------------------------- the API -----------------------------

def test_api_eligibility_names_the_origin_and_refuses_a_stated_mismatch(api):
    b = api.ops.admit(api.ops.candidate("FAR"))
    e = api.get(f"/v1/assets/{b.wsp_id}", headers=api.user()).json()["discovery_eligibility"]
    assert e["eligible"] is True and e["origin"] == "synthetic" and "record_origin" not in e
    e = api.get(f"/v1/assets/{b.wsp_id}?record_origin=synthetic", headers=api.user()).json()["discovery_eligibility"]
    assert e["eligible"] is True and e["record_origin"] == "synthetic"
    e = api.get(f"/v1/assets/{b.wsp_id}?record_origin=real", headers=api.user()).json()["discovery_eligibility"]
    assert e["eligible"] is False and e["reasons"] == ["origin-mismatch"]
    assert api.get(f"/v1/assets/{b.wsp_id}?record_origin=genuine", headers=api.user()).status_code == 422


def test_a_production_api_refuses_to_start_on_a_database_marked_for_development_data(api):
    env = {"TWIN_ENV": "production", "TWIN_JWT_PUBLIC_KEY_PATH": str(api.keys["public_path"]), "TWIN_JWT_SCOPE": SCOPE,
           "TWIN_WEESPAS_URL": "https://weespas.invalid", "TWIN_WEESPAS_INTROSPECTION_SECRET": "x" * 40}
    read, review = api.ops.db.api(), reviewer_engine(api.ops.db)
    try:
        TestClient(create_app(env, read_engine=read, review_engine=review, authority=api.authority))   # unmarked: starts
        api.ops.db.cluster.admin(f'COMMENT ON DATABASE "{api.ops.db.name}" IS \'{MARKER}\'')
        with pytest.raises(twin_db.ConfigurationError, match="marked for development data"):
            create_app(env, read_engine=read, review_engine=review, authority=api.authority)
        # the development tap accepts the same database
        create_app({**env, "TWIN_ENV": "development"}, read_engine=read, review_engine=review, authority=api.authority)
    finally:
        api.ops.db.cluster.admin(f'COMMENT ON DATABASE "{api.ops.db.name}" IS NULL')
        read.dispose()
        review.dispose()
