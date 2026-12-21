"""M13 H13.15 — AC-13H-17: record origin in Commerce, and the data mode derived from COMMERCE_ENV.

  * the mode: production / unset → real; development / test → synthetic; anything else refused (start-up too);
  * start-up in real mode refuses a database marked for development data or holding synthetic records;
  * the reference workflow carries each shop's origin (real / synthetic, from synthetic_provenance — the shop AND its
    business): export states it, refuses a shop whose origin differs from its business's, refuses synthetic shops in
    real mode and refuses to run when the origin cannot be read; apply links a shop only to an identity of its own
    origin (the twin's ``identity_origin``) — every refusal is stored as no building, counted, never silently linked;
  * per operation in real mode: the by-building read never presents a synthetic shop;
  * the discovery contract's provenance carries ``origin`` derived from ``development_data`` (never contradicting it).

Runs on SQLite and on disposable PostgreSQL (COMMERCE_TEST_DB=postgres, as the restricted runtime role; the owner
writes the provenance rows, as the seeder does). Fixture shops only — nothing here is evidence about a real shop.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


from PE.commerce.core import data_origin as DO
from PE.commerce.core.config import Settings, settings
from PE.commerce.main import app
from PE.commerce.models.business import ShopBuildingReview
from PE.commerce.schemas.discovery import ProvenanceOut
from PE.commerce.services import building_identity as bi
from PE.ops import data_origin as O

from .discovery_support import drop_provenance, ensure_dev_tables, record_synthetic
from .test_building_identity import WSP_A, WSP_B, _result, _shop, _state


def _synthetic_shop(request, db, *, name, shop_id, business=True, **kw):
    shop = _shop(db, name=name, shop_id=shop_id, **kw)
    db.commit()
    business_id = shop.business_id
    ensure_dev_tables(request, db)
    record_synthetic(request, db, "shop", shop_id)
    if business:
        record_synthetic(request, db, "business", business_id)
    return shop_id, business_id


@pytest.fixture
def real_mode(monkeypatch):
    monkeypatch.setattr(settings, "commerce_env", "production")


# ----------------------------- the mode -----------------------------

def test_the_mode_is_derived_from_commerce_env(monkeypatch):
    for value, mode in (("production", "real"), ("PRODUCTION", "real"), ("development", "synthetic"),
                        ("test", "synthetic"), (" development ", "synthetic")):
        monkeypatch.setattr(settings, "commerce_env", value)
        assert DO.process_mode() == mode, value
    for bad in ("staging", "prod", "dev", "real", "synthetic", "production-eu", "developmentX"):
        monkeypatch.setattr(settings, "commerce_env", bad)
        with pytest.raises(DO.DataModeRefused, match="not a known tap value"):
            DO.process_mode()


def test_an_unset_tap_is_real_mode_the_field_default_is_not_a_statement(monkeypatch):
    monkeypatch.delenv("COMMERCE_ENV", raising=False)
    unset = Settings(database_url="sqlite://", _env_file=None)
    assert unset.commerce_env == "development" and "commerce_env" not in unset.model_fields_set
    monkeypatch.setattr(DO, "settings", unset)
    assert DO.tap_value() is None and DO.process_mode() == "real"
    monkeypatch.setenv("COMMERCE_ENV", "development")
    stated = Settings(database_url="sqlite://", _env_file=None)
    monkeypatch.setattr(DO, "settings", stated)
    assert DO.process_mode() == "synthetic"


def test_start_up_refuses_an_unknown_tap_value(monkeypatch):
    monkeypatch.setattr(settings, "commerce_env", "staging")
    with pytest.raises(DO.DataModeRefused, match="COMMERCE_ENV='staging'"):
        with TestClient(app):
            pass


def test_start_up_in_real_mode_refuses_synthetic_data(request, db_session, monkeypatch):
    engine = db_session.get_bind()
    monkeypatch.setattr(settings, "commerce_env", "development")
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    assert DO.check_startup(engine) == "synthetic"                 # the development tap accepts development data
    monkeypatch.setattr(settings, "commerce_env", "production")
    with pytest.raises(DO.DataModeRefused, match="refusing to start"):
        DO.check_startup(engine)


def test_start_up_in_real_mode_accepts_a_clean_database(db_session, real_mode):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    assert DO.check_startup(db_session.get_bind()) == "real"


# ----------------------------- export -----------------------------

def test_export_states_every_shops_origin(request, db_session):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    doc, stats = bi.export_bundle(db_session)
    assert {r["external_id"]: r["origin"] for r in doc["references"]} == {"shop-r": "real", "shop-s": "synthetic"}
    assert stats["origins"] == {"real": 1, "synthetic": 1} and stats["data_mode"] == "synthetic"
    assert doc["bundle_sha256"] == bi.body_sha256(doc, "bundle_sha256")


def test_export_refuses_a_shop_whose_origin_differs_from_its_business(request, db_session):
    _synthetic_shop(request, db_session, name="M", shop_id="shop-m", business=False)    # synthetic shop, real business
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    doc, stats = bi.export_bundle(db_session)
    assert [r["external_id"] for r in doc["references"]] == ["shop-r"]
    assert stats["refused_origin_mismatch"] == 1 and stats["refused_origin_mismatch_shop_ids"] == ["shop-m"]


def test_export_in_real_mode_refuses_synthetic_shops(request, db_session, monkeypatch):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    monkeypatch.setattr(settings, "commerce_env", "production")
    doc, stats = bi.export_bundle(db_session)
    assert [(r["external_id"], r["origin"]) for r in doc["references"]] == [("shop-r", "real")]
    assert stats["refused_synthetic"] == 1 and stats["refused_synthetic_shop_ids"] == ["shop-s"]


def test_export_refuses_when_the_origin_cannot_be_read(request, db_session):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    drop_provenance(request, db_session)
    with pytest.raises(bi.Refused, match="never exported as real"):
        bi.export_bundle(db_session)


# ----------------------------- apply -----------------------------

def _linked(shop_id, wsp, **extra):
    return {"external_id": shop_id, "status": "linked", "wsp_id": wsp, **extra}


def test_apply_links_a_synthetic_shop_to_a_development_identity(request, db_session):
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    summary = bi.apply_result(db_session, _result([_linked("shop-s", WSP_A, origin="synthetic",
                                                           identity_origin="synthetic")]))
    assert _state(db_session, "shop-s") == (WSP_A, "linked")
    assert summary["status"] == "complete" and summary["refused_origin"] == 0


@pytest.mark.parametrize("shop_origin,identity_origin", [("real", "synthetic"), ("synthetic", "real"),
                                                         ("synthetic", "unknown")])
def test_apply_refuses_a_link_across_origins(request, db_session, shop_origin, identity_origin):
    if shop_origin == "synthetic":
        _synthetic_shop(request, db_session, name="X", shop_id="shop-x")
    else:
        _shop(db_session, name="X", shop_id="shop-x")
        db_session.commit()
    summary = bi.apply_result(db_session, _result([_linked("shop-x", WSP_A, origin=shop_origin,
                                                           identity_origin=identity_origin)]))
    assert _state(db_session, "shop-x") == (None, "invalid")          # never silently linked
    assert summary["refused_origin"] == 1 and summary["refused_origin_reasons"] == {"origin-mismatch": 1}
    assert summary["refused_origin_shop_ids"] == ["shop-x"] and summary["status"] == "partial"


def test_apply_refuses_when_the_shops_origin_changed_since_the_export(request, db_session):
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    summary = bi.apply_result(db_session, _result([_linked("shop-s", WSP_A, origin="real", identity_origin="real")]))
    assert _state(db_session, "shop-s") == (None, "invalid")
    assert summary["refused_origin_reasons"] == {"shop-origin-changed": 1}


def test_apply_refuses_a_shop_whose_origin_differs_from_its_business(request, db_session):
    _synthetic_shop(request, db_session, name="M", shop_id="shop-m", business=False)
    summary = bi.apply_result(db_session, _result([_linked("shop-m", WSP_A, identity_origin="synthetic")]))
    assert _state(db_session, "shop-m") == (None, "invalid")
    assert summary["refused_origin_reasons"] == {"shop-origin-mismatch": 1}


def test_apply_of_an_established_link_that_no_longer_matches_is_reported_not_kept(request, db_session):
    _shop(db_session, name="R", shop_id="shop-r", wsp_id=WSP_A, status="linked")
    db_session.commit()
    summary = bi.apply_result(db_session, _result([_linked("shop-r", WSP_A, origin="real",
                                                           identity_origin="synthetic")]))
    assert _state(db_session, "shop-r") == (None, "invalid")
    reviews = db_session.query(ShopBuildingReview).filter(ShopBuildingReview.shop_id == "shop-r").all()
    assert [(r.kind, r.previous_wsp_id) for r in reviews] == [("building_ended", WSP_A)]
    assert summary["review_required"] == 1 and summary["refused_origin"] == 1


def test_apply_in_real_mode(request, db_session, monkeypatch):
    _shop(db_session, name="R", shop_id="shop-r")
    _shop(db_session, name="Q", shop_id="shop-q")
    db_session.commit()
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    monkeypatch.setattr(settings, "commerce_env", "production")
    summary = bi.apply_result(db_session, _result([
        _linked("shop-r", WSP_A, origin="real", identity_origin="real"),      # real ↔ real: linked
        _linked("shop-q", WSP_B, origin="real"),                              # identity origin unknown: refused
        _linked("shop-s", WSP_B, origin="synthetic", identity_origin="synthetic")]))     # synthetic: refused
    assert _state(db_session, "shop-r") == (WSP_A, "linked")
    assert _state(db_session, "shop-q") == (None, "invalid") and _state(db_session, "shop-s") == (None, "invalid")
    assert summary["data_mode"] == "real"
    assert summary["refused_origin_reasons"] == {"identity-origin-unknown": 1, "synthetic-refused-in-real-mode": 1}


def test_an_older_result_without_identity_origin_is_tolerated_and_counted_on_the_development_tap(db_session):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    summary = bi.apply_result(db_session, _result([_linked("shop-r", WSP_A)]))
    assert _state(db_session, "shop-r") == (WSP_A, "linked")
    assert summary["identity_origin_unknown"] == 1 and summary["refused_origin"] == 0


@pytest.mark.parametrize("field,value", [("origin", "genuine"), ("origin", None), ("identity_origin", "simulated"),
                                         ("origin", "REAL")])
def test_an_origin_nobody_defined_refuses_the_whole_result(db_session, field, value):
    _shop(db_session, name="R", shop_id="shop-r")
    db_session.commit()
    with pytest.raises(bi.Refused, match="origin"):
        bi.apply_result(db_session, _result([_linked("shop-r", WSP_A, **{field: value})]))
    assert _state(db_session, "shop-r") == (None, None)


# ----------------------------- per operation: by-building -----------------------------

def test_by_building_in_real_mode_never_presents_a_synthetic_shop(request, db_session, monkeypatch):
    _shop(db_session, name="R", shop_id="shop-r", wsp_id=WSP_A, status="linked")
    db_session.commit()
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s", wsp_id=WSP_A, status="linked")
    rows, _ = bi.shops_by_building(db_session, [WSP_A], limit=10)
    assert sorted(s.id for s in rows) == ["shop-r", "shop-s"]             # the development tap: both (labelled)
    monkeypatch.setattr(settings, "commerce_env", "production")
    rows, _ = bi.shops_by_building(db_session, [WSP_A], limit=10)
    assert [s.id for s in rows] == ["shop-r"]


# ----------------------------- the discovery contract -----------------------------

def test_discovery_provenance_carries_the_origin_without_contradiction():
    for flag, origin in ((True, "synthetic"), (False, "real"), (None, "unknown")):
        out = ProvenanceOut(development_data=flag, basis="synthetic_provenance").model_dump()
        assert out == {"development_data": flag, "basis": "synthetic_provenance", "origin": origin}


def test_the_shared_vocabulary():
    assert O.origin_of("real") == "real" and O.origin_of("REAL") == "unknown" and O.origin_of(None) == "unknown"
    assert O.combine("real", "synthetic") == "synthetic" and O.combine("real", "unknown") == "unknown"
    assert O.combine("real", "real") == "real" and O.combine() == "unknown"
    assert O.matches("real", "real") and not O.matches("unknown", "unknown") and not O.matches("real", "synthetic")
    assert O.permitted("real", "real") and not O.permitted("real", "synthetic") and not O.permitted("real", "unknown")
    assert O.permitted("synthetic", "synthetic") and not O.permitted("synthetic", "unknown")
    assert O.is_development_marker("pe-demo-seed:development") and O.is_development_marker("pe-demo-seed:disposable:x")
    assert not O.is_development_marker("pe-demo-seed:developmentX") and not O.is_development_marker(None)
