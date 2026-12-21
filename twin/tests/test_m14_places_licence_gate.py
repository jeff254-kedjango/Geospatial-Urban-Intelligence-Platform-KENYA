"""M14-REQ-1 (DS-COM-001) — the per-feature licence gate of third-party places (twin/places_contract.py; 2026-12-20).

Two kinds of test, labelled:
  * UNIT (no database): ``licence_check`` / ``publish`` over SYNTHETIC features and SYNTHETIC test source records
    (``m14.test.*`` — no real dataset, no real place, no real licence review). They prove the GATE: every feature is
    checked (coverage 100 %), a feature passes only with a verified licence on every source entry of a registered,
    acquired, licence-verified, authorised source; synthetic places pass only on the development tap, labelled.
  * API on a DISPOSABLE test registry: ``GET /v1/places/status`` reports the state of THIS version — no source is
    registered (DS-COM-001 not acquired, licence not verified), so nothing is available and no place is served.

What this does NOT show: that a real licensed dataset passes the gate. None is acquired (BLOCKED: licence verification
of DS-COM-001, the Project Owner's authorisation to acquire, registration by a reviewed change).
"""
from __future__ import annotations

import pytest

from PE.twin import places_contract as P

from .api_support import SCOPE, api, keys  # noqa: F401
from .operations_support import ops, simulated_provenance, ws1_runs, ws1_template  # noqa: F401

# SYNTHETIC test source records — test only; never a registered source
VERIFIED = P.SourceRecord(source_id="m14.test.verified", datasets=frozenset({"m14-test-dataset"}),
                          verified_licences=frozenset({"CDLA-Permissive-2.0", "CC0-1.0"}), acquired=True,
                          licence_verified=True, authorisation="TEST-ONLY-NOT-AN-OWNER-DECISION", synthetic=True)
UNVERIFIED = P.SourceRecord(source_id="m14.test.unverified", datasets=frozenset({"m14-test-unverified"}),
                            verified_licences=frozenset(), acquired=True, licence_verified=False, authorisation=None,
                            synthetic=True)


def feature(fid, *entries, synthetic=True, **extra):
    return {"id": fid, "name": f"Synthetic place {fid}", "lon": 36.78, "lat": -1.29, "synthetic": synthetic,
            "sources": [dict(e) for e in entries], **extra}


OK = {"dataset": "m14-test-dataset", "license": "CDLA-Permissive-2.0"}


def reasons(report):
    return {v["feature_id"]: v["reasons"] for v in report["verdicts"]}


# ----------------------------- UNIT: the gate -----------------------------

def test_unit_the_registered_sources_of_this_version_are_empty_and_every_feature_is_refused():
    assert P.REGISTERED_SOURCES == ()
    assert P.SOURCE_CATALOGUE["DS-COM-001"]["acquisition"] == "NOT ACQUIRED"
    assert P.SOURCE_CATALOGUE["DS-COM-001"]["licence_verified"] is False
    feats = [feature("a", OK), feature("b", {"dataset": "overture", "license": "CDLA-Permissive-2.0"}, synthetic=False)]
    for production in (True, False):
        report = P.licence_check(feats, production=production)
        assert (report["total"], report["checked"], report["passed"], report["coverage"]) == (2, 2, 0, 1.0)
        assert all("source-not-registered" in r for r in reasons(report).values())
        assert P.publish(feats, production=production) == []
    s = P.status(production=True)
    assert s["available"] is False and "NOT ACQUIRED" in s["reason"] and s["registered_sources"] == []


def test_unit_every_feature_is_checked_and_only_verified_licences_pass():
    feats = [
        feature("ok", OK),
        feature("ok-cc0", {"dataset": "m14-test-dataset", "license": " cc0 1.0 "}),          # normalised exactly
        feature("no-licence", {"dataset": "m14-test-dataset"}),
        feature("empty-licence", {"dataset": "m14-test-dataset", "license": ""}),
        feature("other-licence", {"dataset": "m14-test-dataset", "license": "ODbL-1.0"}),
        feature("apache-unverified", {"dataset": "m14-test-dataset", "license": "Apache-2.0"}),   # recorded, not verified
        feature("one-bad-entry", OK, {"dataset": "m14-test-dataset", "license": "CC-BY-SA-4.0"}),
        feature("unknown-dataset", {"dataset": "somewhere-else", "license": "CC0-1.0"}),
        feature("unverified-source", {"dataset": "m14-test-unverified", "license": "CC0-1.0"}),
        feature("no-sources"), {"id": "sources-not-a-list", "sources": "CC0"}, "not-a-feature",
    ]
    report = P.licence_check(feats, production=False, sources=[VERIFIED, UNVERIFIED])
    assert report["total"] == report["checked"] == len(feats) and report["coverage"] == 1.0      # 100 % checked
    r = reasons(report)
    assert r["ok"] == [] and r["ok-cc0"] == []
    assert r["no-licence"] == ["licence-missing"] and r["empty-licence"] == ["licence-missing"]
    assert r["other-licence"] == ["licence-not-verified"] and r["apache-unverified"] == ["licence-not-verified"]
    assert r["one-bad-entry"] == ["licence-not-verified"]                       # every entry must pass
    assert r["unknown-dataset"] == ["source-not-registered"]
    assert set(r["unverified-source"]) == {"source-licence-not-verified", "no-verified-licence", "no-authorisation",
                                           "licence-not-verified"}
    assert r["no-sources"] == ["no-sources"] and r["sources-not-a-list"] == ["no-sources"]
    assert report["verdicts"][-1] == {"index": len(feats) - 1, "feature_id": None, "publishable": False,
                                      "reasons": ["feature-malformed"], "licences": [], "development_data": False}
    assert report["passed"] == 2 and report["refused"] == len(feats) - 2
    published = P.publish(feats, production=False, sources=[VERIFIED, UNVERIFIED])
    assert [p["id"] for p in published] == ["ok", "ok-cc0"]


def test_unit_synthetic_places_pass_only_on_the_development_tap_labelled_and_never_with_a_building_link():
    feats = [feature("dev", OK), feature("unlabelled", OK, synthetic=False)]
    dev = P.publish(feats, production=False, sources=[VERIFIED])
    assert [p["id"] for p in dev] == ["dev"]                                    # a synthetic source needs a synthetic place
    assert dev[0]["label"] == "Development data" and dev[0]["development_data"] is True
    assert dev[0]["building_link"] is None and dev[0]["licences"] == ["cdla-permissive-2.0"]
    assert set(dev[0]) == {"id", "name", "lon", "lat", "licences", "building_link", "label", "development_data"}
    assert "synthetic-source-unlabelled" in reasons(P.licence_check(feats, production=False, sources=[VERIFIED]))["unlabelled"]
    prod = P.licence_check(feats, production=True, sources=[VERIFIED])
    assert prod["passed"] == 0
    assert {"synthetic-feature-refused", "synthetic-source-refused"} <= set(reasons(prod)["dev"])
    assert P.publish(feats, production=True, sources=[VERIFIED]) == []


def test_unit_an_empty_input_publishes_nothing_and_still_reports_full_coverage():
    report = P.licence_check([], production=True, sources=[VERIFIED])
    assert (report["total"], report["checked"], report["passed"], report["coverage"]) == (0, 0, 0, 1.0)


# ----------------------------- API: what this version reports -----------------------------

def test_api_places_status_reports_nothing_publishable_and_serves_no_place(api):
    r = api.get("/v1/places/status", headers=api.user())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["contract"] == "pe-places-licence-gate/1" and body["available"] is False
    assert body["registered_sources"] == [] and "DS-COM-001" in [c["source_id"] for c in body["catalogue"]]
    assert body["catalogue"][0]["licence_verified"] is False and "unavailable is not 'no places'" in body["reason"]
    assert "never linked to a building" in body["building_rule"]
    assert "features" not in body and "places" not in body
    assert api.get("/v1/places/status", headers={}).status_code == 401
