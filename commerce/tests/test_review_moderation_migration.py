"""Review moderation (M13 / WP-C13, AC-C13-2) arrives ADDITIVELY on a database of the previous release.

A database built and filled by the baseline release ``078105d`` (reviews, no moderation tables) — that release's own
code, extracted read-only with ``git archive`` and run in its own interpreter (tests/test_order_acceptance_migration.py)
— is upgraded by the current release's ``create_tables()``. On BOTH engines:

  * the three moderation tables (and, on PostgreSQL, their row policies and guards; on SQLite their triggers) and the
    ``review_moderation_flags`` view arrive; the tables are EMPTY — no review is reported, decided or hidden by an
    upgrade, and every existing review is still in its seller's public list and rating;
  * every value of every row of the baseline is kept; no column is added to an existing table except what other
    additive changes of this release add (closed-shop acceptance: ``shop_orders.acceptance_deadline``);
  * idempotent: a second boot changes nothing;
  * parity: the upgraded database and a fresh install hold the same schema shape (tables, columns, indexes, triggers;
    PostgreSQL: policies, functions, CHECK constraints, views).

SYNTHETIC rows in DISPOSABLE databases (a SQLite file under tmp_path; a database created and dropped on the test
server). No standing database is touched.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text

from .test_business_migration import ENGINES, _BOOT, _SQLITE_SHIM, _current_root, _extract, _run, database  # noqa: F401
from .test_governance_migration import _dump, _shape

BASELINE = "078105d"        # "feat(frontend): improve property discovery and add floor plan previews"
MODERATION = {"review_reports", "review_moderation_cases", "review_disputes"}
# Other additive changes of the same release (their own upgrade test: tests/test_order_acceptance_migration.py)
SAME_RELEASE = {"shop_order_notices", "shop_order_notice_attempts",
                # H17-01 (2026-12-23): the delivery work tables (their own upgrade test: tests/test_h17_outbox.py)
                "receipt_outbox_due", "shop_order_notice_due"}

_SEED = _SQLITE_SHIM + """
    from PE.commerce.models.business import Business
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.order import Order
    from PE.commerce.models.review import Review
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    seller = Seller(id="seller-1", user_uuid="mod-owner", display_name="Moderation Traders")
    db.add(seller); db.flush()
    db.add(Business(id="biz-1", owner_user_uuid="mod-owner", trading_name="Moderation Traders",
                    origin_seller_id=seller.id))
    db.flush()
    shop = Shop(id="shop-1", seller_id=seller.id, business_id="biz-1", name="Moderation shop")
    proximity.set_location(shop, -1.29, 36.82)
    db.add(shop); db.flush()
    listing = Listing(id="listing-1", shop_id="shop-1", seller_id=seller.id, title="Kettle", price_cents=1000,
                      stock_qty=3, pricing_mode="fixed")
    proximity.set_location(listing, -1.29, 36.82)
    db.add(listing); db.flush()
    for i, rating in enumerate((1, 5)):
        db.add(Order(id="order-%d" % i, listing_id="listing-1", seller_id=seller.id, buyer_uuid="buyer-%d" % i,
                     pricing_mode="fixed", status="SETTLED", reference_price_cents=1000, locked_price_cents=1000))
        db.flush()
        db.add(Review(id="review-%d" % i, order_id="order-%d" % i, seller_id=seller.id, listing_id="listing-1",
                      reviewer_uuid="buyer-%d" % i, rating=rating, body="baseline review %d" % i))
    db.commit()
    db.close()
"""

_RATING = _SQLITE_SHIM + """
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.services import reviews
    db = SessionLocal()
    avg, count = reviews.seller_rating(db, "seller-1")
    rows, _ = reviews.list_seller_reviews(db, "seller-1")
    print("RESULT", count, avg, sorted(r.id for r in rows))
    db.close()
"""


@pytest.fixture
def baseline(database, tmp_path):  # noqa: F811 - the fixture of tests/test_business_migration.py
    old_root = _extract(BASELINE, tmp_path / BASELINE)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    # the baseline boots once more on its own data, as a running deployment does: its own backfills (the M7 initial
    # business event, the M9 opening balance of a listing seeded directly) are the baseline's, not this upgrade's
    _run(old_root, database, _BOOT)
    eng = create_engine(database)
    names = set(inspect(eng).get_table_names())
    assert not names & MODERATION                                           # really the release before it
    with eng.connect() as c:
        assert c.execute(text("SELECT count(*) FROM reviews")).scalar() == 2
    eng.dispose()
    return database


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_review_moderation_arrives_additively_with_no_data_loss(baseline, tmp_path, request):
    before = _dump(baseline)

    _run(_current_root(), baseline, _BOOT)                             # the current release boots on it

    after = _dump(baseline)
    new_tables = set(after) - set(before)
    assert MODERATION <= new_tables and new_tables <= MODERATION | SAME_RELEASE, sorted(new_tables)
    for table in MODERATION:
        assert after[table][1] == [], f"{table}: an upgrade reported, decided or hid something"
    for table, (cols, rows) in before.items():
        after_cols, after_rows = after[table]
        added = {c for c in after_cols if c not in cols}
        # (2026-12-22, Owner direction on contact visibility: the same release adds the five NULLable notice columns
        # of shop_subscriptions — exactly those; their own upgrade tests are tests/test_contact_visibility*.py)
        allowed = {"shop_orders": {"acceptance_deadline"},
                   "shop_subscriptions": {"phone_notice_version", "phone_notice_accepted_at", "phone_notice_source",
                                          "phone_notified_at", "phone_change_notified_at"},
                   # 2026-12-23 (hardening pass 2, H17-B1 / -B3 / -F2; core/database.py H17_MONEY_ADDITIVE_DDL)
                   "orders": {"currency", "lock_expires_at"},
                   "idempotency_keys": {"expires_at"}}.get(table, set())
        assert added <= allowed, f"{table}: {sorted(added)}"
        keep = [after_cols.index(c) for c in cols]
        projected = sorted(tuple(r[i] for i in keep) for r in after_rows)
        assert ([after_cols[i] for i in keep], projected) == (cols, rows), \
            f"{table}: a row or a column of the baseline release changed"
    # every existing review is still shown and counted (nothing is hidden by the upgrade)
    out = _run(_current_root(), baseline, _RATING)
    assert "RESULT 2 3.0 ['review-0', 'review-1']" in out, out

    _run(_current_root(), baseline, _BOOT)                             # idempotent
    assert _dump(baseline) == after

    # parity with a fresh install of the current release
    if baseline.startswith("sqlite"):
        fresh_url = f"sqlite:///{tmp_path / 'fresh.db'}"
    else:
        import uuid

        from sqlalchemy.engine import make_url

        from .test_business_migration import _PG_URL
        name = "cmodfresh_" + uuid.uuid4().hex[:10]
        admin = create_engine(_PG_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        fresh_url = make_url(_PG_URL).set(database=name).render_as_string(hide_password=False)

        def cleanup():
            with admin.connect() as c:
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            admin.dispose()
        request.addfinalizer(cleanup)
    _run(_current_root(), fresh_url, _BOOT)
    upgraded, fresh = _shape(baseline), _shape(fresh_url)
    assert sorted(upgraded) == sorted(fresh)
    for key in sorted(fresh):
        assert upgraded[key] == fresh[key], f"{key}: the upgraded database differs from a fresh install"
    for table in MODERATION:
        assert table in fresh
    eng = create_engine(baseline)
    with eng.connect() as c:                                            # the view answers on the upgraded database
        assert c.execute(text("SELECT count(*) FROM review_moderation_flags")).scalar() == 0
    eng.dispose()
