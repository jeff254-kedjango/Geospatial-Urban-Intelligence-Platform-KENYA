"""M13 H13.15 — AC-13H-17 on PostgreSQL (COMMERCE_TEST_DB=postgres — profile commerce-postgres only).

  * the development-data MARKER alone (no synthetic row) refuses a real-mode start;
  * the references credential (commerce_references: building_references export / apply) SEES the provenance (its
    read policy, core/rls_development.py) and exports each shop's origin; a credential with no policy on
    synthetic_provenance — which reads zero rows silently — gets UNKNOWN, never "real".

Disposable PostgreSQL, the production privilege model (tests run as the restricted runtime role; the owner writes the
provenance rows, as the seeder does). Fixture shops only.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from PE.commerce.core import data_origin as DO
from PE.commerce.core.config import settings
from PE.commerce.services import building_identity as bi

from .discovery_support import ensure_dev_tables
from .test_record_origin import _synthetic_shop


@pytest.fixture(autouse=True)
def _postgres_only(db_session):
    assert db_session.get_bind().dialect.name == "postgresql", "run with COMMERCE_TEST_DB=postgres (commerce-postgres)"


@pytest.fixture
def real_mode(monkeypatch):
    monkeypatch.setattr(settings, "commerce_env", "production")


def test_the_marker_alone_refuses_a_real_mode_start(request, db_session, real_mode):
    ensure_dev_tables(request, db_session)                         # marks the disposable database, writes no row
    with pytest.raises(DO.DataModeRefused, match="marked for development data"):
        DO.check_startup(db_session.get_bind())


# ----------------------------- PostgreSQL: who can see the origin -----------------------------

def _role_engine(request, db_session, suffix):
    _admin, _url, _tmpl, model = request.getfixturevalue("_pg_template")
    role = next(r for r in (*model.readwrite, *getattr(model, "readonly", ())) if r.endswith(suffix))
    eng = create_engine(db_session.get_bind().url.set(username=role, password=None))
    request.addfinalizer(eng.dispose)
    return eng


def test_the_references_credential_sees_the_origin_and_a_blind_one_never_reads_real(request, db_session):
    _synthetic_shop(request, db_session, name="S", shop_id="shop-s")
    with Session(bind=_role_engine(request, db_session, "commerce_references")) as ref:
        assert DO.provenance_visible(ref)
        assert DO.shop_origins(ref, [("shop-s", ref.execute(text(
            "SELECT business_id FROM shops WHERE id = 'shop-s'")).scalar())])["shop-s"]["origin"] == "synthetic"
        doc, _ = bi.export_bundle(ref)
        assert {r["external_id"]: r["origin"] for r in doc["references"]}["shop-s"] == "synthetic"
    # a credential with no policy on synthetic_provenance reads ZERO rows silently: its origin is UNKNOWN, never real
    with Session(bind=_role_engine(request, db_session, "commerce_sweeper")) as blind:
        assert not DO.provenance_visible(blind)
        assert DO.recorded(blind, {"shop": ["shop-s"]}) is None
