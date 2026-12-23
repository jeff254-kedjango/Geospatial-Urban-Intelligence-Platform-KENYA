"""Hardening pass 2 (H17, 2026-12-23) — NON-financial Idempotency-Keys (services/operations.py; the checkout, the
inventory adjustment and transfer, the legacy order routes). Both database profiles. Record:
docs/commerce/concurrency-and-load.md §7.

    H17-F1  a key stands for ONE request: the same key with another request (another fulfilment method or note,
            another unit / change / reason, another quantity, another listing or offer) is refused — 409
            ``idempotency-key-reused`` — never answered with the first request's result; the same request replays,
            also when the state it meets has changed (a checkout's request is its body, not the basket); a key
            written before fingerprints existed replays (the lesser harm — financial keys stay strict)
    H17-F2  a non-financial key carries the time after which it may be deleted (24 h); a financial key carries none;
            the sweeper's pass deletes the expired non-financial keys and nothing else; a key replays for as long as
            its row exists
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from PE.commerce.core.config import settings
from PE.commerce.models.order import IdempotencyKey
from PE.commerce.services import expiry_sweeper, operations

from .conftest import owner_engine_for
from .governance_support import API, auth, idem
from .operations_support import (adjust, basket_put, build_world, checkout, create_item, detail_code, ok,
                                 ops_client, stock_of)


@pytest.fixture
def client(db_session):
    return ops_client(db_session)


@pytest.fixture
def world(client):
    w = build_world(client, "h17i")
    w["item"] = create_item(client, w["manager"], w["a"], "Idem rice", stock_qty=50)["id"]
    w["other"] = create_item(client, w["manager"], w["a"], "Idem beans", stock_qty=50)["id"]
    w["target"] = create_item(client, w["manager"], w["b"], "Idem rice B", stock_qty=0)["id"]
    return w


def _write(request, db, sql, **params):
    db.rollback()
    engine = owner_engine_for(request, db)
    if engine.dialect.name == "sqlite":           # the text SQLAlchemy itself stores for a DateTime on SQLite
        params = {k: v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f") if isinstance(v, datetime) else v
                  for k, v in params.items()}
    with engine.begin() as c:
        c.execute(text(sql), params)
    db.expire_all()


def _stock(client, w, shop, item):
    return stock_of(client, w["manager"], w[shop])[(item, None)]


def _reused(response):
    assert response.status_code == 409, f"{response.status_code}: {response.text}"
    assert detail_code(response) == "idempotency-key-reused", response.text


# ----------------------------- H17-F1: the checkout -----------------------------

def test_h17_f1_a_checkout_key_stands_for_its_request_not_for_the_basket(client, world):
    w, who, key = world, world["customer"], idem("co-" + uuid.uuid4().hex)
    basket_put(client, who, w["a"], w["item"], 2)
    first = checkout(client, who, w["a"], headers=key, note="leave at the gate").json()
    # the same request again (the answer was lost): the same order — although the basket is now checked out
    again = checkout(client, who, w["a"], headers=key, note="leave at the gate", expect=200).json()
    assert again["id"] == first["id"]
    # … and although a NEW basket with other lines exists by now: the request is the body, not the basket
    basket_put(client, who, w["a"], w["other"], 1)
    again = checkout(client, who, w["a"], headers=key, note="leave at the gate", expect=200).json()
    assert again["id"] == first["id"] and [line["listing_id"] for line in again["lines"]] == [w["item"]]
    # the same key for ANOTHER request: refused — never the first order, and the new basket is not checked out
    _reused(checkout(client, who, w["a"], headers=key, note="another note", expect=None))
    _reused(checkout(client, who, w["a"], headers=key, expect=None))                          # no note
    _reused(checkout(client, who, w["a"], headers=key, method="delivery", note="leave at the gate", expect=None))
    fresh = checkout(client, who, w["a"], note="another note").json()                         # under its own key
    assert fresh["id"] != first["id"]
    assert _stock(client, w, "a", w["item"]) == 48 and _stock(client, w, "a", w["other"]) == 49


# ----------------------------- H17-F1: inventory -----------------------------

def test_h17_f1_an_adjustment_key_stands_for_its_request(client, world):
    w, key = world, idem("adj-" + uuid.uuid4().hex)
    first = adjust(client, w["manager"], w["a"], w["item"], headers=key, delta=5, reason="received").json()
    again = adjust(client, w["manager"], w["a"], w["item"], headers=key, delta=5, reason="received",
                   expect=200).json()
    assert again["entry"]["id"] == first["entry"]["id"]
    for body in ({"delta": 7, "reason": "received"},                         # another change
                 {"delta": 5, "reason": "found"},                            # another reason
                 {"delta": 5, "reason": "received", "note": "second box"},   # another note
                 {"set_to": 55, "reason": "stock_take"}):                    # another kind of change
        _reused(adjust(client, w["manager"], w["a"], w["item"], headers=key, expect=None, **body))
    _reused(adjust(client, w["manager"], w["a"], w["other"], headers=key, delta=5, reason="received", expect=None))
    assert _stock(client, w, "a", w["item"]) == 55 and _stock(client, w, "a", w["other"]) == 50


def test_h17_f1_a_transfer_key_stands_for_its_request(client, world):
    w, key = world, idem("tr-" + uuid.uuid4().hex)

    def send(quantity, note=None):
        body = {"from": {"listing_id": w["item"]}, "to": {"shop_id": w["b"], "listing_id": w["target"]},
                "quantity": quantity}
        if note:
            body["note"] = note
        return client.post(f"{API}/shops/{w['a']}/inventory/transfers", json=body,
                           headers={**auth(w["manager"]), **key})
    first = ok(send(4), 201)
    assert ok(send(4), 200)["id"] == first["id"]
    _reused(send(6))
    _reused(send(4, "for the weekend"))
    assert _stock(client, w, "a", w["item"]) == 46 and _stock(client, w, "b", w["target"]) == 4


# ----------------------------- H17-F1: the legacy order routes -----------------------------

def _legacy(client, w, mode="fixed"):
    return ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                          json={"title": f"Legacy {uuid.uuid4().hex[:6]}", "price_cents": 10000, "stock_qty": 5,
                                "pricing_mode": mode}), 201)["id"]


def _legacy_reused(response):
    assert response.status_code == 409, f"{response.status_code}: {response.text}"
    assert str(response.json()["detail"]).startswith("idempotency-key-reused"), response.text


def test_h17_f1_a_legacy_key_stands_for_its_request(client, world, db_session):
    w, buyer = world, "h17i-legacy-buyer"
    one, two, bargain = _legacy(client, w), _legacy(client, w), _legacy(client, w, "bargain")
    key = idem("lo-" + uuid.uuid4().hex)
    first = ok(client.post(f"{API}/orders", json={"listing_id": one}, headers={**auth(buyer), **key}), 201)
    again = ok(client.post(f"{API}/orders", json={"listing_id": one}, headers={**auth(buyer), **key}), 201)
    assert again["id"] == first["id"]
    _legacy_reused(client.post(f"{API}/orders", json={"listing_id": two}, headers={**auth(buyer), **key}))
    assert db_session.execute(text("SELECT count(*) FROM orders WHERE buyer_uuid = :b"), {"b": buyer}).scalar() == 1
    db_session.rollback()
    # a bargain: the opening offer and the amount of a counter-offer are part of the request
    key = idem("lb-" + uuid.uuid4().hex)
    order = ok(client.post(f"{API}/orders", json={"listing_id": bargain, "offer_cents": 9000},
                           headers={**auth(buyer), **key}), 201)
    _legacy_reused(client.post(f"{API}/orders", json={"listing_id": bargain, "offer_cents": 9500},
                               headers={**auth(buyer), **key}))
    key = idem("lc-" + uuid.uuid4().hex)
    countered = ok(client.post(f"{API}/orders/{order['id']}/counter", json={"amount_cents": 9800},
                               headers={**auth(w["owner"]), **key}))
    assert countered["current_offer_cents"] == 9800
    assert ok(client.post(f"{API}/orders/{order['id']}/counter", json={"amount_cents": 9800},
                          headers={**auth(w["owner"]), **key}))["round_count"] == countered["round_count"]
    _legacy_reused(client.post(f"{API}/orders/{order['id']}/counter", json={"amount_cents": 9900},
                               headers={**auth(w["owner"]), **key}))
    db_session.rollback()
    assert db_session.execute(text("SELECT current_offer_cents FROM orders WHERE id = :i"),
                              {"i": order["id"]}).scalar() == 9800
    db_session.rollback()


# ----------------------------- H17-F1: rows written before fingerprints existed -----------------------------

def test_h17_f1_a_key_written_before_fingerprints_existed_still_replays(client, world, db_session, request):
    w, key = world, idem("old-" + uuid.uuid4().hex)
    first = adjust(client, w["manager"], w["a"], w["item"], headers=key, delta=3, reason="received").json()
    row = db_session.query(IdempotencyKey).filter_by(idem_key=key["Idempotency-Key"]).one()
    assert row.request_fingerprint is not None and len(row.request_fingerprint) == 64
    _write(request, db_session, "UPDATE idempotency_keys SET request_fingerprint = NULL WHERE idem_key = :k",
           k=key["Idempotency-Key"])
    again = adjust(client, w["manager"], w["a"], w["item"], headers=key, delta=3, reason="received", expect=200)
    assert again.json()["entry"]["id"] == first["entry"]["id"]
    assert _stock(client, w, "a", w["item"]) == 53                       # applied once
    # another request under that old key: it replays too (it cannot be told apart — what the key did before this
    # rule; services/operations.py ``replayed`` has the reasoning) and nothing is applied
    again = adjust(client, w["manager"], w["a"], w["item"], headers=key, delta=9, reason="received", expect=200)
    assert again.json()["entry"]["id"] == first["entry"]["id"] and _stock(client, w, "a", w["item"]) == 53
    # (the FINANCIAL rule is unchanged and is the scope's own: an unverifiable financial key is refused —
    # tests/test_c10_defects_postgres.py, tests/test_financial_records.py)
    assert operations.is_financial_scope("fin-payment:u:s") and not operations.is_financial_scope("shop-order:u:s")


# ----------------------------- H17-F2: the lifetime of a key -----------------------------

def test_h17_f2_a_non_financial_key_expires_a_financial_key_never(client, world, db_session, request):
    w, who = world, world["customer"]
    ttl = timedelta(seconds=settings.idempotency_key_ttl_seconds)
    assert ttl == timedelta(hours=24)
    key, kept = idem("exp-" + uuid.uuid4().hex), idem("kept-" + uuid.uuid4().hex)
    basket_put(client, who, w["a"], w["item"], 1)
    before = datetime.now(timezone.utc)
    order = checkout(client, who, w["a"], headers=key).json()
    adjust(client, w["manager"], w["a"], w["item"], headers=kept, delta=1, reason="received")
    db_session.rollback()
    row = db_session.query(IdempotencyKey).filter_by(idem_key=key["Idempotency-Key"]).one()
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    assert before + ttl - timedelta(seconds=2) <= expires <= datetime.now(timezone.utc) + ttl
    # a financial key: no expiry (and the database refuses one — where it can express the CHECK)
    assert operations.key_expiry("fin-payment:u:s") is None
    db_session.rollback()
    operations.remember(db_session, f"fin-payment:{who}:{w['a']}", "fin-" + uuid.uuid4().hex, "record", 201,
                        "a" * 64)
    db_session.commit()
    fin = db_session.query(IdempotencyKey).filter(IdempotencyKey.scope.like("fin-%")).one()
    assert fin.expires_at is None
    fin_id = fin.id

    # nothing has expired: the pass deletes nothing
    db_session.rollback()
    assert expiry_sweeper.purge_keys_once(db_session) == 0
    # the checkout's key is past its time (and the financial key is OLD): it still replays while its row exists …
    past = datetime.now(timezone.utc) - timedelta(seconds=30)
    _write(request, db_session, "UPDATE idempotency_keys SET expires_at = :t WHERE idem_key = :k", t=past,
           k=key["Idempotency-Key"])
    _write(request, db_session, "UPDATE idempotency_keys SET created_at = :t WHERE id = :i",
           t=datetime(2020, 1, 1, tzinfo=timezone.utc), i=fin_id)
    assert checkout(client, who, w["a"], headers=key, expect=200).json()["id"] == order["id"]
    # … and the sweeper's pass deletes it — it, and nothing else
    db_session.rollback()
    assert expiry_sweeper.purge_keys_once(db_session) == 1
    db_session.rollback()
    left = {r.idem_key for r in db_session.query(IdempotencyKey)}
    assert key["Idempotency-Key"] not in left and kept["Idempotency-Key"] in left
    assert db_session.query(IdempotencyKey).filter_by(id=fin_id).count() == 1
    db_session.rollback()
    assert expiry_sweeper.purge_keys_once(db_session) == 0
    # the key is forgotten: the same request is a new one (the basket is empty: nothing is ordered twice)
    r = checkout(client, who, w["a"], headers=key, expect=None)
    assert r.status_code == 409 and detail_code(r) == "basket-empty", r.text


def test_h17_f2_the_pass_is_bounded_and_can_be_switched_off(db_session, monkeypatch):
    past = datetime.now(timezone.utc) - timedelta(days=2)
    for i in range(7):
        db_session.add(IdempotencyKey(scope="inventory-adjust:u:s", idem_key=f"b{i}", order_id="1", status_code=201,
                                      expires_at=past))
    db_session.commit()
    monkeypatch.setattr(settings, "expiry_sweep_purge_keys", False)
    assert expiry_sweeper.purge_keys_once(db_session) == 0
    monkeypatch.setattr(settings, "expiry_sweep_purge_keys", True)
    assert operations.purge_expired_keys(db_session, batch=2, max_batches=2) == 4      # two batches of two, no more
    assert operations.purge_expired_keys(db_session, batch=2, max_batches=5) == 3
    assert db_session.query(IdempotencyKey).count() == 0
    db_session.rollback()
