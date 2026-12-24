"""Closed-shop acceptance (Owner instruction of 2026-12-20) arrives ADDITIVELY on a database of the previous release.

A database built and filled by the baseline release ``078105d`` (shop orders without ``acceptance_deadline``, no
notice tables) — that release's own code, extracted read-only with ``git archive`` and run in its own interpreter (the
method of tests/test_shop_hero_media_migration.py) — is upgraded by the current release's ``create_tables()``. On BOTH
engines:

  * ``shop_orders.acceptance_deadline`` arrives NULL on every existing order (none of them awaited an acceptance:
    they keep behaving exactly as before); every other value of every row is kept;
  * the two notice tables arrive empty; idempotent: a second boot changes nothing;
  * parity: the upgraded database and a fresh install hold the same tables, columns, indexes and triggers (and, on
    PostgreSQL, the same policies, functions, CHECK constraints and views).

SYNTHETIC rows in DISPOSABLE databases (a SQLite file under tmp_path; a database created and dropped on the test
server). No standing database is touched.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect

from .test_business_migration import ENGINES, _BOOT, _SQLITE_SHIM, _current_root, _extract, _run, database  # noqa: F401
from .test_governance_migration import _dump, _shape

BASELINE = "078105d"        # "feat(frontend): improve property discovery and add floor plan previews"
# 2026-12-22: the notice columns of shop_subscriptions (core/database.py CONTACT_VISIBILITY_COLUMNS)
CONTACT_VISIBILITY = {"phone_notice_version", "phone_notice_accepted_at", "phone_notice_source", "phone_notified_at",
                      "phone_change_notified_at",
                      # follow-up 2026-12-23: the database-stamped clearing time (replay protection)
                      "phone_confirmation_cleared_at",
                      # M17 closure 2026-12-24: the grant generation a single-use proof must name
                      "phone_grant_generation"}

_SEED = _SQLITE_SHIM + """
    from PE.commerce.models.business import Business, BusinessIdentityEvent
    from PE.commerce.core.database import SessionLocal
    from PE.commerce.models.operations import Basket, ShopOrder, ShopOrderEvent
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    db = SessionLocal()
    seller = Seller(id="seller-1", user_uuid="acc-owner", display_name="Acceptance Traders")
    db.add(seller); db.flush()
    db.add(Business(id="biz-1", owner_user_uuid="acc-owner", trading_name="Acceptance Traders",
                    origin_seller_id=seller.id))
    db.flush()
    db.add(BusinessIdentityEvent(id="event-biz-1", business_id="biz-1", actor="acc-owner", actor_kind="owner",
                                 event="business_created"))
    shop = Shop(id="shop-1", seller_id=seller.id, business_id="biz-1", name="Acceptance shop")
    proximity.set_location(shop, -1.29, 36.82)
    db.add(shop); db.flush()
    for i, status in enumerate(("placed", "accepted")):
        db.add(Basket(id="basket-%d" % i, shop_id="shop-1", business_id="biz-1", customer_uuid="acc-buyer-%d" % i,
                      status="checked_out", shop_order_id="order-%d" % i))
        db.flush()
        db.add(ShopOrder(id="order-%d" % i, shop_id="shop-1", business_id="biz-1", buyer_uuid="acc-buyer-%d" % i,
                         basket_id="basket-%d" % i, fulfilment_method="collection", fulfilment_status=status,
                         currency="KES", subtotal_cents=1000, discount_cents=0, total_cents=1000, line_count=1))
        db.flush()
        db.add(ShopOrderEvent(order_id="order-%d" % i, shop_id="shop-1", seq=0, event="placed", to_status="placed",
                              actor_user_uuid="acc-buyer-%d" % i, actor_role="customer"))
    db.commit()
    db.close()
"""


H17_MONEY = {"orders": {"currency", "lock_expires_at"}, "idempotency_keys": {"expires_at"}}


@pytest.fixture
def baseline(database, tmp_path):  # noqa: F811 - the fixture of tests/test_business_migration.py
    old_root = _extract(BASELINE, tmp_path / BASELINE)
    _run(old_root, database, _BOOT)
    _run(old_root, database, _SEED)
    eng = create_engine(database)
    names = inspect(eng).get_table_names()
    assert "acceptance_deadline" not in {c["name"] for c in inspect(eng).get_columns("shop_orders")}   # really it
    assert "shop_order_notices" not in names
    eng.dispose()
    return database


@pytest.mark.parametrize("database", ENGINES, indirect=True)
def test_order_acceptance_arrives_additively_with_no_data_loss(baseline, tmp_path, request):
    before = _dump(baseline)
    assert len(before["shop_orders"][1]) == 2

    _run(_current_root(), baseline, _BOOT)                             # the current release boots on it

    after = _dump(baseline)
    # (M13 / WP-C13, AC-C13-2: the same release also adds the three review-moderation tables — their own upgrade
    # test: tests/test_review_moderation_migration.py)
    # (H17-01, 2026-12-23: + the two delivery work tables — their own upgrade test: tests/test_h17_outbox.py)
    # (M17 closure, 2026-12-24: + phone_grant_proofs, empty on upgrade — exercised by tests/test_consent_guard_postgres.py)
    assert set(after) - set(before) == {"shop_order_notices", "shop_order_notice_attempts", "review_reports",
                                        "review_moderation_cases", "review_disputes",
                                        "receipt_outbox_due", "shop_order_notice_due",
                                        # M17 closure 2026-12-24: the single-use phone-grant proof register
                                        "phone_grant_proofs",
                                        # … and the seller's listing translations (OD-41)
                                        "listing_translations"}
    assert after["shop_order_notices"][1] == [] and after["shop_order_notice_attempts"][1] == []
    assert after["phone_grant_proofs"][1] == [] and after["listing_translations"][1] == []
    for table, (cols, rows) in before.items():
        after_cols, after_rows = after[table]
        added = {c for c in after_cols if c not in cols}
        if table == "shop_orders":
            assert added == {"acceptance_deadline"}, f"shop_orders: new column(s) {sorted(added)}"
            i = after_cols.index("acceptance_deadline")
            assert {r[i] for r in after_rows} == {None}                # no existing order awaited an acceptance
        elif table == "shop_subscriptions":
            # 2026-12-22 (Owner direction on contact visibility): the same release also adds the five NULLable
            # notice columns of a subscription — exactly these, and NULL on every existing follow (no notice was
            # accepted before the rule: nothing is exposed). Their own upgrade tests:
            # tests/test_contact_visibility.py CV-14 (SQLite), test_contact_visibility_concurrency_postgres.py CV-D3.
            assert added == CONTACT_VISIBILITY, f"shop_subscriptions: new column(s) {sorted(added)}"
            new = [after_cols.index(c) for c in sorted(CONTACT_VISIBILITY - {"phone_grant_generation"})]
            assert {tuple(r[i] for i in new) for r in after_rows} <= {(None,) * len(new)}
            # (closure 2026-12-24) every existing follow starts at grant generation 0 (NOT NULL DEFAULT 0)
            g = after_cols.index("phone_grant_generation")
            assert {r[g] for r in after_rows} <= {0}
        elif table == "shop_view_events":
            # M17-B follow-up (2026-12-23): the consent basis a stored viewer position needs — NULL on every existing
            # view row (ck_shop_view_location_needs_basis: a row with a position and no basis is refused; existing
            # positions are cleared by the same release — tests/test_shop_views.py, test_consent_guard_postgres.py)
            assert added == {"location_consent_basis"}, f"shop_view_events: new column(s) {sorted(added)}"
            i = after_cols.index("location_consent_basis")
            assert {r[i] for r in after_rows} <= {None}
        elif table in H17_MONEY:
            # 2026-12-23 (hardening pass 2, H17-B1 / -B3 / -F2; core/database.py H17_MONEY_ADDITIVE_DDL): the same
            # release also adds the order's currency and the deadline of its price lock, and the time after which a
            # non-financial idempotency key may be deleted — exactly these. Their own upgrade tests (existing rows,
            # backfill, idempotence): tests/test_h17_legacy_money.py (SQLite),
            # tests/test_h17_money_concurrency_postgres.py (PostgreSQL).
            assert added == H17_MONEY[table], f"{table}: new column(s) {sorted(added)}"
        else:
            assert added == set(), f"{table}: new column(s) {sorted(added)}"
        keep = [after_cols.index(c) for c in cols]
        projected = sorted(tuple(r[i] for i in keep) for r in after_rows)
        assert ([after_cols[i] for i in keep], projected) == (cols, rows), \
            f"{table}: a row or a column of the baseline release changed"

    _run(_current_root(), baseline, _BOOT)                             # idempotent
    assert _dump(baseline) == after

    # parity with a fresh install of the current release
    if baseline.startswith("sqlite"):
        fresh_url = f"sqlite:///{tmp_path / 'fresh.db'}"
    else:
        import uuid

        from sqlalchemy import text
        from sqlalchemy.engine import make_url

        from .test_business_migration import _PG_URL
        name = "caccfresh_" + uuid.uuid4().hex[:10]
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
    assert "acceptance_deadline" in {c[0] for c in fresh["shop_orders"]["columns"]}
