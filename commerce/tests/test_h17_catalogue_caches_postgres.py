"""Hardening round 2026-12-22, pass 2 (H17) — the races of the catalogue, the offers and the sponsored cap, and the
inventory page's index, on PostgreSQL as the restricted runtime role (tests/operations_pg_support.py: production
provisioning, the real application, one pool, every request its own session and database-verified principal; threads
released by a barrier; every race repeated). Record: docs/commerce/concurrency-and-load.md §7.

    E1  two variants of one item renamed to "Red" and "red" at the same instant: exactly one is; the upgrade of a
        database that already holds both
    E2  the legacy PATCH (bargain pricing) racing the item's first variant; the legacy delete racing a publication
    E3  20 simultaneous offers at the limit − 1: exactly one is created
    G1  a seller's re-application racing the staff decision: never an approval of a request staff did not decide
    I   the inventory page reads the shop's items in title order from an index, at 5,000 and at 50,000 items
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from .governance_support import API, auth, business, member, shop
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving, together
from .operations_support import add_variant, create_item, detail_code, ok, variant_ids
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, MANAGER = "h17-owner", "h17-manager"
ROUNDS = int(os.environ.get("H16_ROUNDS", "20"))
UTC = timezone.utc


@pytest.fixture(scope="module")
def ops():
    from PE.commerce.core import tenancy
    from PE.commerce.core.config import settings
    it = build_database("h17c")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    tenancy.override_purpose_engines({"staff": it.engine("commerce_staff")})     # OD-28: staff decide on their role
    try:
        with serving(it) as clients:
            client = clients()
            it.business_id = business(client, OWNER, "H17 Traders")["business_id"]
            it.a = shop(client, OWNER, "H17 Branch", it.business_id, lat=-1.292, lng=36.8219)["id"]
            member(client, OWNER, it.business_id, MANAGER, "manager")
        yield it
    finally:
        tenancy.override_purpose_engines({})
        settings.admission_max_inflight = previous
        drop_database(it)


def _codes(results):
    return sorted(getattr(r, "status_code", repr(r)) for r in results)


def _no_server_error(results):
    bad = [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
           if not hasattr(r, "status_code") or r.status_code >= 500]
    assert not bad, bad[:5]


def _evidence(name: str, data: dict) -> None:
    root = os.environ.get("PE_REPORTS")
    if root:
        with open(os.path.join(root, f"commerce-h17-{name}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
    print(f"H17-EVIDENCE {name}: {json.dumps(data, sort_keys=True)}")


def _shirt(client, it, names=("S", "M")):
    item = create_item(client, MANAGER, it.a, f"Shirt {uuid.uuid4().hex[:6]}", price_cents=90000, publish=False)
    for name in names:
        item = add_variant(client, MANAGER, it.a, item["id"], name, price_cents=90000, stock_qty=1)
    return item


# ============================= E1 =============================

def test_h17_e1_two_variants_renamed_to_red_and_red_at_once_exactly_one_is(ops):
    """The name check ran without the item's lock and the unique constraint is case-sensitive: both renames
    committed, and the item then had two variants a customer cannot tell apart."""
    both = []
    with serving(ops, pool_size=8) as clients:
        setup, a, b = clients(), clients(), clients()
        for round_no in range(ROUNDS):
            item = _shirt(setup, ops)
            ids = variant_ids(item)
            names = ("Red", "red") if round_no % 2 == 0 else ("RED", "Red")

            def work(i):
                return (a, b)[i].patch(
                    f"{API}/shops/{ops.a}/catalogue/items/{item['id']}/variants/{ids[('S', 'M')[i]]}",
                    json={"name": names[i]}, headers=auth((MANAGER, OWNER)[i]))
            results = together(2, work)
            _no_server_error(results)
            held = [r[0] for r in rows(ops, "SELECT name FROM listing_variants WHERE listing_id = :i ORDER BY name",
                                       i=item["id"])]
            if _codes(results) != [200, 409] or len({n.lower() for n in held}) != 2:
                both.append((round_no, _codes(results), held))
            for r in results:
                assert r.status_code == 200 or detail_code(r) == "variant-name-taken", r.text
    assert not both, f"two variants of one item share a name but for its case (round, codes, names): {both[:5]}"
    assert scalar(ops, "SELECT count(*) FROM (SELECT 1 FROM listing_variants GROUP BY listing_id, lower(name) "
                       "HAVING count(*) > 1) d") == 0
    _evidence("variant-rename-race", {"rounds": ROUNDS, "exactly_one_renamed": ROUNDS})


def test_h17_e1_upgrade_a_database_that_already_holds_red_and_red(ops):
    """THE UPGRADE PATH on violating data. A database from before the index holds "Red" and "red" on one item (made
    here as it could be made then: the index dropped, the second row written). The schema upgrade — ``create_tables``
    again, as the migration runs it — goes through, rewrites nothing, leaves the index out and names the violation;
    the service still keeps the rule (exact, under the item's lock); once the seller renamed one, the next upgrade
    creates the index."""
    from PE.commerce.core import database
    from PE.ops.db import privileges as P
    index = "uq_listing_variants_name_lower"
    owner = ops.engine("owner")

    def has_index():
        return scalar(ops, "SELECT count(*) FROM pg_indexes WHERE indexname = :n", n=index) == 1
    assert has_index(), "a fresh install carries the index"
    with serving(ops) as clients:
        c = clients()
        item = _shirt(c, ops, ("Red", "Blue"))
        ids = variant_ids(item)
        with owner.begin() as conn:
            conn.execute(text(f"DROP INDEX {index}"))
            conn.execute(text(
                "INSERT INTO listing_variants (id, listing_id, shop_id, business_id, name, price_cents, stock_qty, "
                "position, is_active, created_at, updated_at) SELECT :id, listing_id, shop_id, business_id, 'red', "
                "price_cents, 0, 9, true, now(), now() FROM listing_variants WHERE id = :v"),
                {"id": "h17-red-lower", "v": ids["Red"]})
        try:
            database.create_tables(bind=owner, model=ops.model)          # the upgrade, on violating data
            with owner.begin() as conn:
                P.apply_grants(conn, ops.model)
            assert not has_index()
            assert sorted(r[0] for r in rows(ops, "SELECT name FROM listing_variants WHERE listing_id = :i",
                                             i=item["id"])) == ["Blue", "Red", "red"]
            assert database.variant_name_violations(owner) == [(item["id"], "red", 2)]
            # without the index the service is the line: exact, and under the item's row lock
            r = c.patch(f"{API}/shops/{ops.a}/catalogue/items/{item['id']}/variants/{ids['Blue']}",
                        json={"name": "RED"}, headers=auth(MANAGER))
            assert r.status_code == 409 and detail_code(r) == "variant-name-taken", r.text
            # the seller resolves it (its own data, its own decision)
            ok(c.patch(f"{API}/shops/{ops.a}/catalogue/items/{item['id']}/variants/h17-red-lower",
                       json={"name": "Crimson"}, headers=auth(MANAGER)))
        finally:
            with owner.begin() as conn:                                  # (whatever happened: the module's database
                conn.execute(text("UPDATE listing_variants SET name = 'Crimson' WHERE id = 'h17-red-lower' "
                                  "AND name = 'red'"))                   #  ends with the index, for the other tests)
            database.create_tables(bind=owner, model=ops.model)
            with owner.begin() as conn:
                P.apply_grants(conn, ops.model)
        assert has_index() and database.variant_name_violations(owner) == []
        r = c.patch(f"{API}/shops/{ops.a}/catalogue/items/{item['id']}/variants/{ids['Blue']}",
                    json={"name": "crimson"}, headers=auth(MANAGER))
        assert r.status_code == 409 and detail_code(r) == "variant-name-taken", r.text


# ============================= E2 =============================

def test_h17_e2_the_legacy_patch_racing_the_first_variant_never_leaves_a_bargain_item_with_variants(ops):
    bad = []
    with serving(ops, pool_size=8) as clients:
        setup, a, b = clients(), clients(), clients()
        for round_no in range(ROUNDS):
            item = create_item(setup, MANAGER, ops.a, f"Loose {uuid.uuid4().hex[:6]}", price_cents=5000)["id"]

            def work(i):
                if i == 0:
                    return a.patch(f"{API}/listings/{item}", json={"pricing_mode": "bargain"}, headers=auth(OWNER))
                return b.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/variants", headers=auth(MANAGER),
                              json={"name": "Large", "price_cents": 5000, "stock_qty": 1})
            results = together(2, work)
            _no_server_error(results)
            state = rows(ops, "SELECT pricing_mode, has_variants FROM listings WHERE id = :i", i=item)[0]
            if state == ("bargain", True):
                bad.append((round_no, _codes(results)))
            assert {r.status_code for r in results} <= {200, 201, 409}, _codes(results)
            assert [r.status_code for r in results].count(409) == 1, _codes(results)
    assert not bad, f"an item with variants is priced by negotiation (round, codes): {bad[:5]}"


def test_h17_e2_the_legacy_delete_racing_a_publication_never_leaves_a_removed_item_active(ops):
    """The legacy delete read the item without its lock and wrote only what it saw change: against a publication of
    a withdrawn item (``is_active`` false → true under the lock) it wrote ``removed`` alone — a REMOVED item with
    ``is_active`` true, which every query that tests ``is_active`` only (the legacy order path) treats as on sale."""
    bad, deleted_first = [], 0
    with serving(ops, pool_size=8) as clients:
        setup, a, b = clients(), clients(), clients()
        for round_no in range(ROUNDS):
            item = create_item(setup, MANAGER, ops.a, f"Gone {uuid.uuid4().hex[:6]}", price_cents=5000,
                               stock_qty=2)["id"]
            ok(setup.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/withdraw", headers=auth(MANAGER)))

            def work(i):
                if i == 0:
                    return a.delete(f"{API}/listings/{item}", headers=auth(OWNER))
                return b.post(f"{API}/shops/{ops.a}/catalogue/items/{item}/publish", headers=auth(MANAGER))
            results = together(2, work)
            _no_server_error(results)
            assert results[0].status_code == 204, results[0].text
            state = rows(ops, "SELECT catalogue_status, is_active FROM listings WHERE id = :i", i=item)[0]
            if state != ("removed", False):
                bad.append((round_no, state, _codes(results)))
            deleted_first += results[1].status_code == 409
    assert not bad, f"a removed item is still active (round, (status, is_active), codes): {bad[:5]}"
    _evidence("legacy-delete-race", {"rounds": ROUNDS, "publication_refused_item_removed": int(deleted_first)})


# ============================= E3 =============================

def test_h17_e3_twenty_simultaneous_offers_at_the_limit_minus_one_exactly_one_is_created(ops, monkeypatch):
    from PE.commerce.models.operations import OFFER_LIMIT
    from PE.commerce.services import offers
    limit = 6
    monkeypatch.setattr(offers, "OFFER_LIMIT", limit)       # the rule is the subject, not the 50 requests before it
    over = []
    ends = (datetime.now(UTC) + timedelta(days=3)).isoformat()

    def body(name):
        return {"name": name, "kind": "percent", "percent_off": 5, "ends_at": ends}
    with serving(ops, pool_size=20) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(20)]
        for round_no in range(max(10, ROUNDS // 2)):
            branch = shop(setup, OWNER, f"H17 offers {round_no} {uuid.uuid4().hex[:4]}", ops.business_id,
                          lat=-1.30, lng=36.82)["id"]
            for k in range(limit - 1):
                ok(setup.post(f"{API}/shops/{branch}/offers", json=body(f"standing {k}"), headers=auth(MANAGER)), 201)
            results = together(20, lambda i: thread_clients[i].post(
                f"{API}/shops/{branch}/offers", json=body(f"racing {i}"), headers=auth((MANAGER, OWNER)[i % 2])))
            _no_server_error(results)
            open_now = scalar(ops, "SELECT count(*) FROM offers WHERE shop_id = :s AND ended_at IS NULL "
                                   "AND ends_at > now()", s=branch)
            created = [r.status_code for r in results].count(201)
            if created != 1 or open_now != limit:
                over.append((round_no, created, open_now))
            for r in results:
                assert r.status_code == 201 or (r.status_code == 409 and detail_code(r) == "offer-limit"), r.text
    assert not over, f"more offers than the limit of {limit} (round, created at once, not over now): {over[:5]}"
    assert OFFER_LIMIT == 50
    _evidence("offer-limit-race", {"rounds": max(10, ROUNDS // 2), "actors": 20, "limit_under_test": limit})


# ============================= G1 =============================

def test_h17_g1_a_reapplication_racing_the_decision_never_approves_what_staff_did_not_decide(ops):
    """Staff approve the pending request (no explicit cap: the cap is the REQUESTED one) at the instant the seller
    re-applies for more. Neither statement locked the row and each wrote only the columns it changed: the row ended
    ``approved`` with the NEW requested cap and the approval of the OLD one — or the seller's re-application was
    refused by the row policy (a 403 for a legitimate request). Now: the two run one after the other."""
    bad = []
    with serving(ops, pool_size=8) as clients:
        setup, a, b = clients(), clients(), clients()
        for round_no in range(ROUNDS):
            owner = f"h17-cap-{uuid.uuid4().hex[:8]}"
            business_id = business(setup, owner, f"H17 cap {round_no}")["business_id"]
            branch = shop(setup, owner, f"H17 cap branch {round_no}", business_id, lat=-1.31, lng=36.82)["id"]
            row = ok(setup.post(f"{API}/shops/{branch}/sponsored-cap", json={"requested_cap": 3},
                                headers=auth(owner)))

            def work(i):
                if i == 0:
                    return a.post(f"{API}/admin/sponsored-caps/{row['id']}/decide", json={"approve": True},
                                  headers=auth("h17-staff", role="staff"))
                return b.post(f"{API}/shops/{branch}/sponsored-cap", json={"requested_cap": 7}, headers=auth(owner))
            results = together(2, work)
            _no_server_error(results)
            state = rows(ops, "SELECT status, requested_cap, approved_cap, decided_by FROM "
                              "shop_sponsored_cap_overrides WHERE id = :i", i=row["id"])[0]
            # the seller's re-application is always taken; the outcome is one of the two serial orders:
            #   decision first, then the re-application  → pending, 7, nothing decided
            #   re-application first, then the decision  → approved, 7, approved for 7 (what staff approved: the request)
            legal = state in (("pending", 7, None, None), ("approved", 7, 7, "h17-staff"))
            if not legal or results[1].status_code != 200 or results[0].status_code != 200:
                bad.append((round_no, state, _codes(results)))
    assert not bad, f"(round, (status, requested, approved, decided_by), codes): {bad[:5]}"
    _evidence("sponsored-cap-race", {"rounds": ROUNDS})


# ============================= I: the inventory page's index =============================

INDEX = "ix_listings_shop_title"
PAGE = ("SELECT l.id FROM listings l WHERE l.shop_id = '{shop}' AND l.post_kind = 'product' "
        "AND l.catalogue_status <> 'removed' ORDER BY lower(l.title), l.id LIMIT 201")


def _seed_items(it, shop_id: str, n: int, tag: str) -> None:
    """Items of one shop written BY SQL as the owner of this disposable database (not through the API)."""
    with it.engine("owner").begin() as conn:
        conn.execute(text(
            "INSERT INTO listings (id, shop_id, seller_id, title, price_cents, currency, lat, lng, geog, intent_weight, "
            "stock_qty, low_stock_threshold, pricing_mode, is_short_video, post_kind, is_active, catalogue_status, "
            "item_kind, has_variants, created_at) "
            "SELECT :tag || '-' || g, s.id, s.seller_id, 'Item ' || md5(g::text || :tag), 1000 + g, 'KES', s.lat, s.lng, "
            "s.geog, 1.0, g % 50, 0, 'fixed', false, CASE WHEN g % 40 = 0 THEN 'post' ELSE 'product' END, "
            "g % 9 <> 0, CASE WHEN g % 9 = 0 THEN 'removed' WHEN g % 7 = 0 THEN 'draft' ELSE 'published' END, "
            "'product', false, now() - (g || ' seconds')::interval "
            "FROM shops s, generate_series(1, :n) g WHERE s.id = :shop"), {"tag": tag, "n": n, "shop": shop_id})


def _read_path(plan: str) -> str:
    """The nodes that READ THE PAGE: the plan down to the first sub-plan (below it are the row policies' own
    sub-selects — the caller's shops and memberships — which are not the read of the listings)."""
    return plan.split("SubPlan")[0].split("InitPlan")[0]


def _from_index(plan: str) -> bool:
    path = _read_path(plan)
    return path.lstrip().startswith("Limit") and f"Index Scan using {INDEX}" in path and "Sort" not in path


def _explain(conn, sql: str) -> tuple[str, float]:
    plan = "\n".join(r[0] for r in conn.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + sql)))
    return plan, float(plan.rsplit("Execution Time: ", 1)[1].split(" ms")[0])


def test_h17_i_the_inventory_page_is_read_from_the_title_index_at_5000_and_50000_items(ops):
    """``WHERE shop_id = ? AND post_kind = 'product' AND catalogue_status <> 'removed' ORDER BY lower(title), id LIMIT n``
    was a scan of every item of the shop and a sort of them, per page. With the index (shop_id, lower(title), id) it
    is an ordered range read that stops after the page — as the owner and as the runtime role under its row policies,
    among the items of other shops."""
    from PE.commerce.core import database
    measured = {}
    with serving(ops) as clients:
        c = clients()
        big = shop(c, OWNER, f"H17 big {uuid.uuid4().hex[:4]}", ops.business_id, lat=-1.28, lng=36.82)["id"]
        others = [shop(c, OWNER, f"H17 other {k} {uuid.uuid4().hex[:4]}", ops.business_id, lat=-1.27, lng=36.82)["id"]
                  for k in range(3)]
        for k, other in enumerate(others):
            _seed_items(ops, other, 4000, f"o{k}-{uuid.uuid4().hex[:4]}")
        url = ops.url(ops.role("commerce_app"))
        from sqlalchemy import create_engine
        app_engine = create_engine(url, connect_args=database.connect_args(url.render_as_string(hide_password=False)))
        try:
            for size, add in ((5000, 5000), (50000, 45000)):
                _seed_items(ops, big, add, f"b{size}-{uuid.uuid4().hex[:4]}")
                with ops.engine("owner").begin() as conn:
                    conn.execute(text("ANALYZE listings"))
                sql = PAGE.format(shop=big)
                with ops.engine("owner").connect() as conn:
                    plan, ms = _explain(conn, sql)
                    # the same page WITHOUT the index (what it cost before), in a transaction that is rolled back
                    conn.rollback()
                    tx = conn.begin()
                    conn.execute(text(f"DROP INDEX IF EXISTS {INDEX}"))
                    before_plan, before_ms = _explain(conn, sql)
                    tx.rollback()
                assert _from_index(plan), plan
                assert "Sort" in _read_path(before_plan), before_plan
                with app_engine.connect() as conn:
                    establish(ops, conn, MANAGER)
                    app_plan, app_ms = _explain(conn, sql)
                    conn.rollback()
                assert _from_index(app_plan), app_plan
                measured[str(size)] = {"owner_ms_without_index": before_ms, "owner_ms_with_index": ms,
                                       "commerce_app_ms_with_index": app_ms}
            # a later page (the cursor in the middle of the 50,000). For the owner the cursor is a RANGE CONDITION of
            # the index. For the runtime role it is not: ``lower()`` is not leakproof, so PostgreSQL will not evaluate
            # a condition that contains it before the row policies — the cursor is then a FILTER on the same ordered
            # index read (no sort, stops after the page; it walks the index entries before the cursor). Pinned as it
            # is, and measured against the same page without the index.
            deep = PAGE.format(shop=big).replace(
                "ORDER BY", "AND (lower(l.title), l.id) > ('item 8', 'x') ORDER BY")
            with ops.engine("owner").connect() as conn:
                owner_deep, owner_deep_ms = _explain(conn, deep)
                conn.rollback()
            assert _from_index(owner_deep) and "ROW(" in owner_deep.split("Index Cond", 1)[1].split("\n")[0], \
                owner_deep
            with app_engine.connect() as conn:
                establish(ops, conn, MANAGER)
                deep_plan, deep_ms = _explain(conn, deep)
                conn.rollback()
            assert _from_index(deep_plan), deep_plan
            # the same page for the runtime role WITHOUT the index (what it cost before): the index is dropped in
            # this disposable database for the one statement and created again by the release's own statement
            with ops.engine("owner").begin() as conn:
                conn.execute(text(f"DROP INDEX IF EXISTS {INDEX}"))
            try:
                with app_engine.connect() as conn:
                    establish(ops, conn, MANAGER)
                    deep_before, deep_before_ms = _explain(conn, deep)
                    conn.rollback()
                assert "Sort" in _read_path(deep_before), deep_before
            finally:
                with ops.engine("owner").begin() as conn:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS {INDEX} ON listings (shop_id, lower(title), id)"))
                    conn.execute(text("ANALYZE listings"))
            measured["deep_page"] = {"owner_ms_with_index": owner_deep_ms, "commerce_app_ms_with_index": deep_ms,
                                     "commerce_app_ms_without_index": deep_before_ms,
                                     "commerce_app_cursor_is_index_condition":
                                         "ROW(" in deep_plan.split("Index Cond", 1)[1].split("\n")[0]}
            print(f"H17-EVIDENCE inventory-title-index (so far): {json.dumps(measured, sort_keys=True)}")
        finally:
            app_engine.dispose()
        # … and it is the statement the service sends: the real page through the API, first and a later one
        started = time.monotonic()
        first = ok(c.get(f"{API}/shops/{big}/inventory", params={"limit": 200}, headers=auth(MANAGER)))
        measured["api_first_page_ms"] = round((time.monotonic() - started) * 1000, 1)
        assert len(first["items"]) == 200 and first["next_cursor"]
        titles = [r["title"] for r in first["items"]]
        assert titles == sorted(titles, key=str.lower)
        second = ok(c.get(f"{API}/shops/{big}/inventory", params={"limit": 200, "cursor": first["next_cursor"]},
                          headers=auth(MANAGER)))
        assert not {r["listing_id"] for r in first["items"]} & {r["listing_id"] for r in second["items"]}
        assert second["items"][0]["title"].lower() >= titles[-1].lower()
    _evidence("inventory-title-index", measured)
