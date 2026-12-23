"""Hardening pass 2 (H17, 2026-12-23) — the legacy money path (services/settlement.py, receipts.py, credit_score.py).
Both database profiles. Record: docs/commerce/concurrency-and-load.md §7.

    H17-B1  the receipt is issued in the currency the order's price was LOCKED in (orders.currency, written when the
            order is opened) — not in what the listing says at settle time; existing orders get their listing's
            currency on upgrade (SQLite here; PostgreSQL: test_h17_money_concurrency_postgres.py)
    H17-B2  the credit profile and the market series never add amounts of different currencies
    H17-B3  a LOCKED price stands for a bounded time: a settlement after it is refused, the sweeper expires the order;
            a lock inside its time, and a settlement that began, are not touched
    H17-B4  the rail is called with no transaction open; a rail that fails → SETTLEMENT_FAILED and the unit back (the
            commission never collected on a failed obligation); a rail that raises → the order stays SETTLING and the
            same request completes it; a crash after the rail answered → the next request completes it, exactly once
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text

from PE.commerce.core.config import settings
from PE.commerce.models.listing import Listing
from PE.commerce.models.order import Order, OrderEvent
from PE.commerce.models.receipt import Receipt
from PE.commerce.services import credit_score as cs
from PE.commerce.services import expiry_sweeper, payment_rail, settlement, weesstock_market

from .conftest import owner_engine_for
from .governance_support import API, auth, idem
from .operations_support import LAT, LNG, ok, ops_client


@pytest.fixture
def client(db_session):
    return ops_client(db_session)


def _listing(client, seller, *, price=10000, stock=5, mode="fixed", currency=None):
    shop = ok(client.post(f"{API}/shops", json={"name": f"Shop {uuid.uuid4().hex[:6]}", "lat": LAT, "lng": LNG,
                                                "display_name": "S"}, headers=auth(seller)), 201)
    body = {"title": "Thing", "price_cents": price, "stock_qty": stock, "pricing_mode": mode}
    if currency:
        body["currency"] = currency
    return ok(client.post(f"{API}/shops/{shop['id']}/listings", json=body, headers=auth(seller)), 201)["id"]


def _open(client, buyer, listing, key=None, **body):
    return client.post(f"{API}/orders", json={"listing_id": listing, **body},
                       headers={**auth(buyer), **idem(key or uuid.uuid4().hex)})


def _settle(client, who, order, key=None):
    return client.post(f"{API}/orders/{order}/settle", headers={**auth(who), **idem(key or uuid.uuid4().hex)})


def _write(request, db, sql, **params):
    """A direct change of a row with the OWNER's rights (what no route does)."""
    db.rollback()
    engine = owner_engine_for(request, db)
    if engine.dialect.name == "sqlite":           # the text SQLAlchemy itself stores for a DateTime on SQLite
        params = {k: v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f") if isinstance(v, datetime) else v
                  for k, v in params.items()}
    with engine.begin() as c:
        c.execute(text(sql), params)
    db.expire_all()


def _one(db, model, **by):
    db.expire_all()
    return db.query(model).filter_by(**by).one()


def _stock(db, listing):
    return _one(db, Listing, id=listing).stock_qty


def _past():
    return datetime.now(timezone.utc) - timedelta(seconds=5)


# ----------------------------- H17-B1: the receipt's currency -----------------------------

def test_h17_b1_the_receipt_carries_the_currency_the_price_was_locked_in(client, db_session, request):
    listing = _listing(client, "h17-s1")
    order = ok(_open(client, "h17-b1", listing), 201)
    assert order["currency"] == "KES"
    assert _one(db_session, Order, id=order["id"]).currency == "KES"
    # the listing says another currency by the time the order is settled (no route does this today; a row can)
    _write(request, db_session, "UPDATE listings SET currency = 'USD' WHERE id = :i", i=listing)
    assert ok(_settle(client, "h17-b1", order["id"]))["status"] == "SETTLED"
    receipt = _one(db_session, Receipt, order_id=order["id"])
    assert receipt.currency == "KES", "the receipt was issued in the listing's CURRENT currency"
    assert receipt.gross_cents == 10000


def test_h17_b1_existing_orders_get_their_listings_currency_on_upgrade_sqlite(tmp_path):
    """A SQLite database of the release before: orders without ``currency`` / ``lock_expires_at``, idempotency keys
    without ``expires_at``. The current release boots on it: additive, backfilled, idempotent."""
    from sqlalchemy.orm import Session

    from PE.commerce.core.database import create_tables
    from PE.commerce.models.order import IdempotencyKey
    from PE.commerce.models.seller import Seller, Shop
    from sqlalchemy import event

    from .conftest import _register_sqlite_math
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    event.listen(eng, "connect", _register_sqlite_math)          # (the suite's SQLite shims: tests/conftest.py)
    create_tables(bind=eng)
    with Session(bind=eng) as db:
        seller = Seller(id="s", user_uuid="u", display_name="S")
        db.add(seller)
        db.flush()
        db.add(Shop(id="sh", seller_id="s", name="Shop", lat=LAT, lng=LNG))
        db.flush()
        for lid, cur in (("l-kes", "KES"), ("l-usd", "USD")):
            db.add(Listing(id=lid, shop_id="sh", seller_id="s", title="T", price_cents=100, currency=cur,
                           stock_qty=1, lat=LAT, lng=LNG))
        db.flush()
        for oid, lid, status in (("o1", "l-kes", "PRICE_LOCKED"), ("o2", "l-usd", "SETTLED"),
                                 ("o3", "l-usd", "OFFERED")):
            db.add(Order(id=oid, listing_id=lid, seller_id="s", buyer_uuid="b", pricing_mode="fixed", status=status,
                         reference_price_cents=100))
        db.add(IdempotencyKey(id="k1", scope="open:b", idem_key="old", order_id="o1", status_code=201,
                              created_at=datetime(2026, 1, 1)))
        db.add(IdempotencyKey(id="k2", scope="fin-payment:u:sh", idem_key="fin", order_id="r", status_code=201,
                              request_fingerprint="a" * 64))
        db.commit()
    with eng.begin() as c:                                    # … as the release before left it
        c.exec_driver_sql("DROP INDEX ix_orders_lock_expires_at")
        c.exec_driver_sql("DROP INDEX ix_idempotency_keys_expires_at")
        c.exec_driver_sql("ALTER TABLE orders DROP COLUMN currency")
        c.exec_driver_sql("ALTER TABLE orders DROP COLUMN lock_expires_at")
        # (SQLite cannot drop a column a CHECK names: idempotency_keys is rebuilt without it)
        c.exec_driver_sql("CREATE TABLE ik_old AS SELECT id, scope, idem_key, order_id, status_code, "
                          "request_fingerprint, created_at FROM idempotency_keys")
        c.exec_driver_sql("DROP TABLE idempotency_keys")
        c.exec_driver_sql("ALTER TABLE ik_old RENAME TO idempotency_keys")
        assert "currency" not in [r[1] for r in c.exec_driver_sql("PRAGMA table_info(orders)")]

    seen = []
    for _ in range(2):                                                     # the upgrade, twice: idempotent
        create_tables(bind=eng)
        with eng.connect() as c:
            assert dict(c.exec_driver_sql("SELECT id, currency FROM orders").all()) == {
                "o1": "KES", "o2": "USD", "o3": "USD"}
            deadlines = dict(c.exec_driver_sql("SELECT id, lock_expires_at FROM orders").all())
            assert deadlines["o2"] is None and deadlines["o3"] is None and deadlines["o1"] is not None
            left = datetime.fromisoformat(deadlines["o1"]).replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
            assert timedelta(seconds=settings.locked_ttl_seconds - 120) < left <= timedelta(
                seconds=settings.locked_ttl_seconds + 5), "an existing lock gets a FULL period from the upgrade"
            keys = dict(c.exec_driver_sql("SELECT id, expires_at FROM idempotency_keys").all())
            assert keys["k2"] is None, "a financial key never expires"
            assert keys["k1"].startswith("2026-01-02 00:00:00"), keys
        seen.append((deadlines, keys))
    assert seen[0] == seen[1]
    eng.dispose()


# ----------------------------- H17-B2: currencies are never added -----------------------------

from .test_credit_score import NOW  # noqa: E402  (the instant the credit suite's builders are dated from)


def _receipted_sale(db, seller, listing, *, currency, gross, days_ago, buyer):
    from PE.commerce.models.order import STATUS_SETTLED
    when = NOW - timedelta(days=days_ago)
    commission = gross * 3 // 100
    o = Order(listing_id=listing.id, seller_id=seller.id, buyer_uuid=buyer, pricing_mode="fixed",
              status=STATUS_SETTLED, reference_price_cents=gross, locked_price_cents=gross,
              commission_cents=commission, currency=currency, created_at=when)
    db.add(o)
    db.flush()
    db.add(Receipt(order_id=o.id, buyer_uuid=buyer, seller_id=seller.id, listing_id=listing.id,
                   listing_title=listing.title, currency=currency, gross_cents=gross, commission_cents=commission,
                   net_to_seller_cents=gross - commission, chain_tip_hash="0" * 64,
                   receipt_hash=uuid.uuid4().hex + uuid.uuid4().hex, issued_at=when))
    db.flush()


@pytest.fixture
def trader(db_session):
    from .test_credit_score import _listing as cs_listing, _seller as cs_seller, _shop as cs_shop
    seller = cs_seller(db_session)
    return db_session, seller, cs_listing(db_session, cs_shop(db_session, seller))


def test_h17_b2_the_credit_profile_never_adds_amounts_of_different_currencies(trader):
    db, seller, listing = trader
    for i in range(10):                                          # KES: 10 × 9,700 net; 4 of them in the last 30 days
        _receipted_sale(db, seller, listing, currency="KES", gross=10000, days_ago=5 + 8 * i, buyer=f"k{i}")
    for i in range(2):                                           # USD: 2 × 4,850,000 net — a different unit
        _receipted_sale(db, seller, listing, currency="USD", gross=5_000_000, days_ago=3 + i, buyer=f"u{i}")
    p = cs.compute_credit_profile(db, seller, now=NOW)
    s = p.signals
    assert s.currency == "KES"
    assert s.revenue_cents == 10 * 9700, "USD cents were added to KES cents"
    assert s.recent_revenue_cents == 4 * 9700
    assert s.avg_order_value_cents == 9700
    assert s.settled_orders == 12 and s.revenue_orders == 10          # a completed sale counts, whatever its currency
    assert s.other_currency_revenue == (("USD", 2 * 4_850_000, 2),)
    assert p.revenue_score == pytest.approx(cs.W_REVENUE * (10 * 9700) / cs.REVENUE_SATURATION_CENTS)
    assert p.score is not None and "revenue_currency" not in p.missing_for_score
    stored = db.query(Receipt.issued_at).first()[0]                    # (SQLite hands back naive timestamps)
    series = weesstock_market._revenue_series(db, str(seller.id), NOW if stored.tzinfo else NOW.replace(tzinfo=None))
    assert series.currency == "KES" and sum(series.series_cents) == 10 * 9700


def test_h17_b2_revenue_in_another_currency_is_not_scored_against_the_kes_bar(trader):
    db, seller, listing = trader
    for i in range(12):
        _receipted_sale(db, seller, listing, currency="UGX", gross=40_000_000, days_ago=2 + 5 * i, buyer=f"g{i}")
    _receipted_sale(db, seller, listing, currency="KES", gross=10000, days_ago=4, buyer="k")
    p = cs.compute_credit_profile(db, seller, now=NOW)
    assert p.signals.currency == "UGX" and p.signals.revenue_cents == 12 * 38_800_000
    assert p.signals.other_currency_revenue == (("KES", 9700, 1),)
    assert p.revenue_score == 0.0, "an amount of another currency was measured against the KES bar"
    assert p.score is None and p.missing_for_score == ("revenue_currency",)


# ----------------------------- H17-B3: a locked price stands for a bounded time -----------------------------

def test_h17_b3_a_fixed_price_order_is_locked_until_a_deadline_and_then_expired(client, db_session, request):
    listing = _listing(client, "h17-s3", stock=4)
    before = datetime.now(timezone.utc)
    stale = ok(_open(client, "h17-b3a", listing), 201)
    fresh = ok(_open(client, "h17-b3b", listing), 201)
    begun = ok(_open(client, "h17-b3c", listing), 201)
    deadline = datetime.fromisoformat(stale["lock_expires_at"].replace("Z", "+00:00"))
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    ttl = timedelta(seconds=settings.locked_ttl_seconds)
    assert before + ttl - timedelta(seconds=2) <= deadline <= datetime.now(timezone.utc) + ttl

    _write(request, db_session, "UPDATE orders SET lock_expires_at = :t WHERE id IN (:a, :c)",
           t=_past(), a=stale["id"], c=begun["id"])
    _write(request, db_session, "UPDATE orders SET status = 'SETTLING' WHERE id = :c", c=begun["id"])

    r = _settle(client, "h17-b3a", stale["id"])                       # after the deadline: no settlement begins
    assert r.status_code == 409 and r.json()["detail"].startswith("price-lock-expired"), r.text
    assert _stock(db_session, listing) == 4 and db_session.query(Receipt).count() == 0
    assert _one(db_session, Order, id=stale["id"]).status == "PRICE_LOCKED"

    db_session.rollback()
    assert expiry_sweeper.run_once(db_session) == 1                    # the sweeper: that order and no other
    assert _one(db_session, Order, id=stale["id"]).status == "EXPIRED"
    assert _one(db_session, Order, id=fresh["id"]).status == "PRICE_LOCKED"
    assert _one(db_session, Order, id=begun["id"]).status == "SETTLING"
    events = [e.event_type for e in db_session.query(OrderEvent).filter_by(order_id=stale["id"]).order_by(
        OrderEvent.seq)]
    assert events == ["open", "lock", "expire"]
    db_session.rollback()
    assert expiry_sweeper.run_once(db_session) == 0
    r = _settle(client, "h17-b3a", stale["id"])
    assert r.status_code == 409, r.text
    assert ok(_settle(client, "h17-b3b", fresh["id"]))["status"] == "SETTLED"   # inside its time: settles as before


def test_h17_b3_a_bargain_is_locked_from_its_acceptance_not_from_its_opening(client, db_session, request):
    listing = _listing(client, "h17-s3b", mode="bargain")
    order = ok(_open(client, "h17-b3d", listing, offer_cents=9000), 201)
    assert order["lock_expires_at"] is None
    _write(request, db_session, "UPDATE orders SET created_at = :t WHERE id = :i",
           t=datetime.now(timezone.utc) - timedelta(seconds=settings.pending_ttl_seconds - 60), i=order["id"])
    accepted = ok(client.post(f"{API}/orders/{order['id']}/accept",
                              headers={**auth("h17-s3b"), **idem(uuid.uuid4().hex)}))
    assert accepted["status"] == "PRICE_LOCKED" and accepted["lock_expires_at"] is not None
    db_session.rollback()
    assert expiry_sweeper.run_once(db_session) == 0                    # 59 minutes old, locked a moment ago
    assert ok(_settle(client, "h17-b3d", order["id"]))["status"] == "SETTLED"


# ----------------------------- H17-B4: the rail outside the transaction; recovery -----------------------------

class Rail:
    """A fake rail, idempotent on the order id as the contract demands (payment_rail.PaymentRail): it "moves money"
    once per reference and answers the first result again. ``during`` runs inside every obligation call."""

    def __init__(self, *, ok=True, raises=0, during=None):
        self.ok, self.raises, self.during = ok, raises, during
        self.calls, self.charged, self.commissions = [], {}, {}

    def record_obligation(self, *, order_id, locked_price_cents, seller_id):
        self.calls.append(order_id)
        if self.during:
            self.during(order_id)
        if self.raises:
            self.raises -= 1
            raise TimeoutError("the rail did not answer")
        self.charged.setdefault(order_id, locked_price_cents)
        return payment_rail.RailResult(ok=self.ok, ref=f"fake-obl-{order_id}")

    def collect_commission(self, *, order_id, commission_cents):
        self.commissions.setdefault(order_id, commission_cents)
        return payment_rail.RailResult(ok=True, ref=f"fake-com-{order_id}")


def _with_rail(monkeypatch, rail):
    monkeypatch.setattr(settlement.payment_rail, "get_rail", lambda: rail)
    return rail


def test_h17_b4_the_rail_is_called_with_no_transaction_open(client, db_session, monkeypatch):
    listing = _listing(client, "h17-s4a")
    order = ok(_open(client, "h17-b4a", listing), 201)["id"]
    seen = []
    rail = _with_rail(monkeypatch, Rail(during=lambda _o: seen.append(db_session.in_transaction())))
    assert ok(_settle(client, "h17-b4a", order))["status"] == "SETTLED"
    assert seen == [False], "the rail was called inside the request's open transaction"
    assert rail.charged == {order: 10000} and rail.commissions == {order: 300}
    assert _stock(db_session, listing) == 4 and db_session.query(Receipt).filter_by(order_id=order).count() == 1


def test_h17_b4_a_failed_obligation_returns_the_unit_and_collects_no_commission(client, db_session, monkeypatch):
    listing = _listing(client, "h17-s4b")
    order = ok(_open(client, "h17-b4b", listing), 201)["id"]
    rail = _with_rail(monkeypatch, Rail(ok=False))
    key = uuid.uuid4().hex
    assert ok(_settle(client, "h17-b4b", order, key))["status"] == "SETTLEMENT_FAILED"
    assert rail.commissions == {}, "the commission was collected on an obligation that failed"
    assert _stock(db_session, listing) == 5 and db_session.query(Receipt).count() == 0
    events = [e.event_type for e in db_session.query(OrderEvent).filter_by(order_id=order).order_by(OrderEvent.seq)]
    assert events == ["open", "lock", "settle_record", "settle_fail"]
    assert ok(_settle(client, "h17-b4b", order, key))["status"] == "SETTLEMENT_FAILED"      # the replay
    assert len(rail.calls) == 1 and _stock(db_session, listing) == 5


def test_h17_b4_a_rail_that_raises_leaves_the_order_settling_and_the_same_request_completes_it(
        client, db_session, monkeypatch):
    listing = _listing(client, "h17-s4c")
    order = ok(_open(client, "h17-b4c", listing), 201)["id"]
    rail = _with_rail(monkeypatch, Rail(raises=1))
    key = uuid.uuid4().hex
    r = _settle(client, "h17-b4c", order, key)
    assert r.status_code == 503 and r.json()["detail"].startswith("settlement-in-progress"), r.text
    row = _one(db_session, Order, id=order)
    assert row.status == "SETTLING" and row.commission_cents == 300
    assert _stock(db_session, listing) == 4 and db_session.query(Receipt).count() == 0     # the unit is held
    again = ok(_settle(client, "h17-b4c", order, key))                                    # the same request
    assert again["status"] == "SETTLED" and again["rail_ref"] == f"fake-obl-{order}"
    assert rail.calls == [order, order] and rail.charged == {order: 10000}                # asked twice, charged once
    assert _stock(db_session, listing) == 4
    assert db_session.query(Receipt).filter_by(order_id=order).count() == 1
    events = [e.event_type for e in db_session.query(OrderEvent).filter_by(order_id=order).order_by(OrderEvent.seq)]
    assert events == ["open", "lock", "settle_record", "settle_ok"]
    assert ok(_settle(client, "h17-b4c", order, key))["status"] == "SETTLED" and len(rail.calls) == 2


def test_h17_b4_a_crash_after_the_rail_answered_is_completed_exactly_once_by_the_next_request(
        client, db_session, monkeypatch):
    listing = _listing(client, "h17-s4d")
    order = ok(_open(client, "h17-b4d", listing), 201)["id"]
    rail = _with_rail(monkeypatch, Rail())
    record, crashes = settlement._record_settlement, [1]

    def crashing(*a, **kw):
        if crashes:
            crashes.pop()
            raise RuntimeError("the process died after the rail answered")
        return record(*a, **kw)
    monkeypatch.setattr(settlement, "_record_settlement", crashing)
    key = uuid.uuid4().hex
    assert _settle(client, "h17-b4d", order, key).status_code == 500
    db_session.rollback()
    assert _one(db_session, Order, id=order).status == "SETTLING"
    assert _stock(db_session, listing) == 4 and db_session.query(Receipt).count() == 0
    # … and it is the SELLER who comes back first, under a key of its own: the order is completed, once
    seller_key = uuid.uuid4().hex
    assert ok(_settle(client, "h17-s4d", order, seller_key))["status"] == "SETTLED"
    assert ok(_settle(client, "h17-s4d", order, seller_key))["status"] == "SETTLED"        # its replay
    late = _settle(client, "h17-b4d", order, key)          # the buyer's retry finds the order settled: nothing more
    assert late.status_code == 409 and "SETTLED" in late.json()["detail"], late.text
    assert rail.calls == [order, order]
    assert rail.charged == {order: 10000} and rail.commissions == {order: 300}
    assert _stock(db_session, listing) == 4
    assert db_session.query(Receipt).filter_by(order_id=order).count() == 1
    events = [e.event_type for e in db_session.query(OrderEvent).filter_by(order_id=order).order_by(OrderEvent.seq)]
    assert events == ["open", "lock", "settle_record", "settle_ok"]
    from PE.commerce.models.operations import InventoryLedger
    assert [r.delta for r in db_session.query(InventoryLedger).filter_by(reference_id=order)] == [-1]


def test_h17_b4_production_still_refuses_the_stub_before_anything_is_recorded(client, db_session, monkeypatch):
    listing = _listing(client, "h17-s4e")
    order = ok(_open(client, "h17-b4e", listing), 201)["id"]
    monkeypatch.setattr(payment_rail, "_production", lambda: True)
    r = _settle(client, "h17-b4e", order)
    assert r.status_code == 503 and r.json()["detail"].startswith("payment-rail-unavailable"), r.text
    assert _one(db_session, Order, id=order).status == "PRICE_LOCKED" and _stock(db_session, listing) == 4 + 1
    assert db_session.query(Receipt).count() == 0
