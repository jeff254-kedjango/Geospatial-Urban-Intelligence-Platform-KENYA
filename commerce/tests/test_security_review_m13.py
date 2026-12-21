"""Regression tests of the Commerce security review of M13 (docs/commerce/security-review-m13.md), AC-C13-5.

SR-C13-01 (High): the only payment rail is the inert stub, which answers ``ok`` without moving money. Before the fix,
in production a buyer alone could open a fixed-price order and ``POST /orders/{id}/settle`` it: the stub "settled" it,
a receipt was issued, the sale counted as verified revenue (WeeStock credit profile, ranking) and its buyer could write
a "verified purchase" review — a simulated sale presented as a payment (two-tap rule). The same stub carried the M10
``payments/rail`` write. Now, on the production tap, the stub is refused before anything is taken or recorded; the
development tap keeps it (synthetic data).

The production tap is simulated by patching ``payment_rail._production`` (the one decision point) — patching
``COMMERCE_ENV`` itself for a whole request would also switch on the production authentication (a database assertion
on every request) that this in-process client cannot provide. ``test_the_decision_follows_commerce_env`` shows that
the decision point reads ``COMMERCE_ENV``. Runs on SQLite and on PostgreSQL (the restricted runtime role).
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from PE.commerce.core.config import settings
from PE.commerce.core.database import get_db
from PE.commerce.main import app
from PE.commerce.models.finance import FinancialRecord, ReceiptOutbox, ShopReceipt
from PE.commerce.models.listing import Listing
from PE.commerce.models.order import Order
from PE.commerce.models.receipt import Receipt
from PE.commerce.services import payment_rail

from .finance_support import authority, build, pay, place
from .operations_support import detail_code, ops_client

_KEYS = Path(__file__).resolve().parents[2] / "dev" / "keys"
_SELLER = ("read:feed", "create:trades")
_BUYER = ("read:feed",)


def _auth(sub, scopes=_BUYER):
    tok = jwt.encode(
        {"sub": sub, "role": "user", "scope": "commerce_trade", "scopes": list(scopes),
         "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        (_KEYS / "insar_jwt_private.pem").read_text(), algorithm="RS256",
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def legacy(db_session):
    app.dependency_overrides.clear()

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(payment_rail, "_production", lambda: True)


def _listing(client, seller, *, price=10000, stock=5):
    shop = client.post("/api/v1/shops", json={"name": "Shop", "lat": -1.292, "lng": 36.8219, "display_name": "S"},
                       headers=_auth(seller, _SELLER))
    assert shop.status_code == 201, shop.text
    r = client.post(f"/api/v1/shops/{shop.json()['id']}/listings",
                    json={"title": "Thing", "price_cents": price, "stock_qty": stock, "pricing_mode": "fixed"},
                    headers=_auth(seller, _SELLER))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_the_decision_follows_commerce_env(monkeypatch):
    assert settings.payment_rail == "stub" and not settings.is_production()
    assert isinstance(payment_rail.get_rail(), payment_rail.StubRail)          # development tap: the stub
    monkeypatch.setattr(settings, "commerce_env", "production")
    assert payment_rail._production() is True
    with pytest.raises(payment_rail.RailUnavailable):
        payment_rail.get_rail()


def test_sr_c13_01_production_a_buyer_cannot_settle_through_the_stub(legacy, db_session, production):
    lid = _listing(legacy, "sr-seller")
    opened = legacy.post("/api/v1/orders", json={"listing_id": lid}, headers={**_auth("sr-buyer"), "Idempotency-Key": "o1"})
    assert opened.status_code == 201, opened.text
    oid = opened.json()["id"]
    assert opened.json()["status"] == "PRICE_LOCKED"
    for who in ("sr-buyer", "sr-seller"):                                     # neither party: no rail moves money
        r = legacy.post(f"/api/v1/orders/{oid}/settle", headers={**_auth(who, _SELLER), "Idempotency-Key": f"s-{who}"})
        assert r.status_code == 503, r.text
        assert "payment-rail-unavailable" in r.text
    db_session.expire_all()
    # nothing happened: the order is still locked, no receipt, the stock untouched, no verified review possible
    assert db_session.get(Order, oid).status == "PRICE_LOCKED"
    assert db_session.query(Receipt).count() == 0
    assert db_session.get(Listing, lid).stock_qty == 5
    review = legacy.post(f"/api/v1/orders/{oid}/review", json={"rating": 1}, headers=_auth("sr-buyer"))
    assert review.status_code in (404, 409, 422), review.text
    assert review.status_code != 201


def test_sr_c13_01_development_tap_keeps_the_stub(legacy, db_session):
    lid = _listing(legacy, "sr-dev-seller")
    oid = legacy.post("/api/v1/orders", json={"listing_id": lid},
                      headers={**_auth("sr-dev-buyer"), "Idempotency-Key": "o1"}).json()["id"]
    r = legacy.post(f"/api/v1/orders/{oid}/settle", headers={**_auth("sr-dev-buyer"), "Idempotency-Key": "s1"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "SETTLED"


@pytest.fixture
def ops(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


def test_sr_c13_01_production_a_rail_payment_is_refused_and_writes_nothing(ops, db_session, production):
    w = build(ops, "sr13")
    order = place(ops, w)
    with authority():
        r = pay(ops, w["manager"], w["a"], order["id"], order["total_cents"], method="rail", expect=503)
        assert detail_code(r) == "payment-rail-unavailable"
        db_session.expire_all()
        assert db_session.query(FinancialRecord).count() == 0
        assert db_session.query(ShopReceipt).count() == 0
        assert db_session.query(ReceiptOutbox).count() == 0
        # a cash payment is a record of money the shop received, not a rail: unaffected
        out = pay(ops, w["manager"], w["a"], order["id"], order["total_cents"]).json()
        assert out["record"]["method"] == "cash"
