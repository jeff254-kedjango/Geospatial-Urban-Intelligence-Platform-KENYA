"""Hardening round 2026-12-22, pass 2 (H17) — the catalogue, the offers and the caches beside them. SQLite and
PostgreSQL (the runtime role under row security). The races of the same items: test_h17_catalogue_caches_postgres.py.
Record: docs/commerce/concurrency-and-load.md §7.

    E1  one variant name per item, case-insensitively — compared EXACTLY (a name is not a LIKE pattern), and kept by
        the database (a unique index on (listing_id, lower(name))); the upgrade of a database that already holds
        "Red" and "red" rewrites nothing and reports them
    E2  the legacy ``PATCH /listings/{id}`` keeps the rules of the catalogue routes: no bargain pricing on an item
        with variants, no price below 1 on a published product
    E3  an expired offer is not revived past the limit of 50 not-yet-over offers of a shop
    G1  a sponsored-cap approval is made of a PENDING request only; a re-application always ends pending
    G2  a trending slate built before a withdrawal is never stored under the generation the withdrawal started;
        whatever a cached card still shows, a withdrawn / sold-out item cannot be bought; a cache hit costs no statement
    G3  the live-viewer list costs the same for 3 and for 60 viewers, and is bounded
    G4  cursors: a malformed one is 422 ``cursor-invalid`` (never a silent restart); the view-history cursor survives
        a client that does not percent-encode; the decision log pages on (created_at, id); the inventory page's
        cursor is the DATABASE's lower(title)
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, insert, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.main import app

from .governance_support import API, auth, idem
from .operations_support import (  # noqa: I001
    ops_client,
    add_variant, basket_put, build_world, checkout, create_item, detail_code, ok, variant_ids,
)
from .test_h16_query_budget import Statements

UTC = timezone.utc


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def world(client):
    return build_world(client, "h17")


def _variants(client, w, names, **item):
    shirt = create_item(client, w["manager"], w["a"], f"Shirt {uuid.uuid4().hex[:6]}", price_cents=90000,
                        publish=False, **item)
    for name in names:
        shirt = add_variant(client, w["manager"], w["a"], shirt["id"], name, price_cents=90000, stock_qty=2)
    return shirt


def _rename(client, w, item, variant_id, name):
    return client.patch(f"{API}/shops/{w['a']}/catalogue/items/{item}/variants/{variant_id}", json={"name": name},
                        headers=auth(w["manager"]))


# ============================= E1: variant names =============================

def test_h17_e1_a_variant_name_is_compared_exactly_never_as_a_pattern(client, world):
    w = world
    item = _variants(client, w, ["500 g", "1 kg", "axb", "Red"])
    ids = variant_ids(item)
    # "50%" is a NAME — it was read as the pattern "50 followed by anything", which "500 g" matches (a false 409)
    r = _rename(client, w, item["id"], ids["1 kg"], "50%")
    assert r.status_code == 200, r.text
    # "a_b" is a name — "_" matched any one character ("axb")
    r = _rename(client, w, item["id"], ids["500 g"], "a_b")
    assert r.status_code == 200, r.text
    assert sorted(v["name"] for v in r.json()["variants"]) == ["50%", "Red", "a_b", "axb"]
    # the rule itself stays: one name per item, whatever its case — and a variant keeps its own name in another case
    r = _rename(client, w, item["id"], ids["axb"], "RED")
    assert r.status_code == 409 and detail_code(r) == "variant-name-taken", r.text
    assert _rename(client, w, item["id"], ids["Red"], "RED").status_code == 200
    assert _rename(client, w, item["id"], ids["axb"], "A_B").status_code == 409


def test_h17_e1_the_database_keeps_one_variant_name_per_item_case_insensitively(client, world, db_session):
    """The last line: whoever writes ``listing_variants``, "Red" and "red" of one item do not both exist."""
    w = world
    item = _variants(client, w, ["Red"])
    db_session.rollback()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.execute(text(
                "INSERT INTO listing_variants (id, listing_id, shop_id, business_id, name, price_cents, stock_qty, "
                "position, is_active, created_at, updated_at) SELECT :id, listing_id, shop_id, business_id, 'red', "
                "price_cents, 0, 9, is_active, created_at, updated_at FROM listing_variants WHERE listing_id = :i"),
                {"id": str(uuid.uuid4()), "i": item["id"]})
    db_session.rollback()


def test_h17_e1_upgrade_of_a_sqlite_database_that_already_holds_red_and_red(tmp_path):
    """THE UPGRADE PATH (SQLite spelling; PostgreSQL: the _postgres file). A database from before the index holds two
    variants of one item whose names differ only in case. ``create_tables`` goes through, changes no row, does NOT
    create the index and names the violation; once the seller renamed one, the next run creates it."""
    from PE.commerce.core import database
    from PE.commerce.models.business import Business
    from PE.commerce.models.listing import Listing
    from PE.commerce.models.operations import ListingVariant
    from PE.commerce.models.seller import Seller, Shop
    from PE.commerce.services import proximity

    eng = create_engine(f"sqlite:///{tmp_path / 'before-h17.db'}")

    @event.listens_for(eng, "connect")
    def _geography_functions(dbapi_conn, _rec):                # (as tests/conftest.py: the geography column is TEXT)
        dbapi_conn.create_function("ST_GeogFromText", 1, lambda wkt: wkt)
        dbapi_conn.create_function("ST_GeogFromText", 2, lambda wkt, srid: wkt)
        dbapi_conn.create_function("AsBinary", 1, lambda v: v)
        dbapi_conn.create_function("ST_AsBinary", 1, lambda v: v)
    database.create_tables(bind=eng)
    index = "uq_listing_variants_name_lower"

    def has_index():
        with eng.connect() as c:
            return c.execute(text("SELECT count(*) FROM sqlite_master WHERE type = 'index' AND name = :n"),
                             {"n": index}).scalar() == 1
    assert has_index(), "a fresh install carries the index"
    with eng.begin() as c:
        c.execute(text(f"DROP INDEX {index}"))                 # "a database from before the index"
    with Session(bind=eng) as db:
        seller = Seller(user_uuid="h17-up-owner", display_name="Upgrade Traders")
        db.add(seller)
        db.flush()
        biz = Business(owner_user_uuid="h17-up-owner", trading_name="Upgrade Traders", origin_seller_id=seller.id)
        db.add(biz)
        db.flush()
        shop = Shop(seller_id=seller.id, business_id=biz.id, name="Upgrade shop")
        proximity.set_location(shop, -1.29, 36.82)
        db.add(shop)
        db.flush()
        item = Listing(shop_id=shop.id, seller_id=seller.id, title="Shirt", price_cents=1000, currency="KES",
                       stock_qty=0, has_variants=True)
        proximity.set_location(item, -1.29, 36.82)
        db.add(item)
        db.flush()
        for name in ("Red", "red", "Blue"):
            db.add(ListingVariant(listing_id=item.id, shop_id=shop.id, business_id=biz.id, name=name,
                                  price_cents=1000))
        db.commit()
        item_id = item.id
    database.create_tables(bind=eng)                           # the upgrade, on violating data
    assert not has_index()
    with eng.connect() as c:
        assert sorted(r[0] for r in c.execute(text("SELECT name FROM listing_variants"))) == ["Blue", "Red", "red"]
    assert database.variant_name_violations(eng) == [(item_id, "red", 2)]
    with eng.begin() as c:                                     # the seller renames one (PATCH …/variants/{id})
        c.execute(text("UPDATE listing_variants SET name = 'Crimson' WHERE name = 'red'"))
    database.create_tables(bind=eng)
    assert has_index() and database.variant_name_violations(eng) == []
    with pytest.raises(IntegrityError):
        with eng.begin() as c:
            c.execute(text("UPDATE listing_variants SET name = 'RED' WHERE name = 'Blue'"))
    eng.dispose()


# ============================= E2: the legacy PATCH =============================

def _legacy_patch(client, w, listing_id, **body):
    return client.patch(f"{API}/listings/{listing_id}", json=body, headers=auth(w["owner"]))


def test_h17_e2_the_legacy_patch_refuses_bargain_pricing_on_an_item_with_variants(client, world, db_session):
    w = world
    item = _variants(client, w, ["S", "M"])
    # the catalogue route refuses it …
    r = client.patch(f"{API}/shops/{w['a']}/catalogue/items/{item['id']}", json={"pricing_mode": "bargain"},
                     headers=auth(w["manager"]))
    assert r.status_code == 409 and detail_code(r) == "pricing-mode-with-variants", r.text
    # … and so does the legacy one (it wrote it: an item with variants priced by negotiation — which no variant has)
    r = _legacy_patch(client, w, item["id"], pricing_mode="bargain")
    assert r.status_code == 409 and detail_code(r) == "pricing-mode-with-variants", r.text
    db_session.rollback()
    assert db_session.execute(text("SELECT pricing_mode FROM listings WHERE id = :i"),
                              {"i": item["id"]}).scalar() == "fixed"
    # everything else of the legacy edit still works on it
    r = _legacy_patch(client, w, item["id"], title="Shirt, renamed", pricing_mode="fixed")
    assert r.status_code == 200 and r.json()["title"] == "Shirt, renamed", r.text


def test_h17_e2_the_legacy_patch_refuses_a_price_below_one_on_a_published_product(client, world, db_session):
    w = world
    item = create_item(client, w["manager"], w["a"], "Soap", price_cents=5000, stock_qty=5)["id"]
    r = _legacy_patch(client, w, item, price_cents=0)
    assert r.status_code == 409 and detail_code(r) == "price-required", r.text
    db_session.rollback()
    assert db_session.execute(text("SELECT price_cents FROM listings WHERE id = :i"), {"i": item}).scalar() == 5000
    # the item is still what a customer can put in a basket
    basket_put(client, w["customer"], w["a"], item, 1)
    assert _legacy_patch(client, w, item, price_cents=4500).status_code == 200
    # a legacy listing created at price 0 (allowed, published at once, never orderable) is not made worse by an
    # edit that leaves its price alone — and a post has no price to refuse
    free = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                          json={"title": "Legacy free", "price_cents": 0, "stock_qty": 1}), 201)["id"]
    assert _legacy_patch(client, w, free, title="Legacy free, renamed", price_cents=0).status_code == 200
    post = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                          json={"title": "News", "price_cents": 0, "post_kind": "post"}), 201)["id"]
    assert _legacy_patch(client, w, post, price_cents=0, title="News!").status_code == 200


# ============================= E3: the offer limit =============================

def _offer(client, w, ends_at, expect=201, **extra):
    r = client.post(f"{API}/shops/{w['a']}/offers", headers=auth(w["manager"]),
                    json={"name": f"Offer {uuid.uuid4().hex[:6]}", "kind": "percent", "percent_off": 5,
                          "ends_at": ends_at.isoformat(), **extra})
    assert r.status_code == expect, r.text
    return r.json()


def test_h17_e3_an_expired_offer_is_not_revived_past_the_limit(client, world, monkeypatch):
    from PE.commerce.services import offers
    w = world
    monkeypatch.setattr(offers, "OFFER_LIMIT", 3)
    t0 = datetime.now(UTC)
    old = _offer(client, w, t0 + timedelta(hours=1))["id"]
    later = t0 + timedelta(hours=2)
    monkeypatch.setattr(offers, "utcnow", lambda: later)       # two hours on: ``old`` is over (and not counted)
    live = [_offer(client, w, later + timedelta(days=1))["id"] for _ in range(3)]
    assert detail_code(client.post(
        f"{API}/shops/{w['a']}/offers", headers=auth(w["manager"]),
        json={"name": "one too many", "kind": "percent", "percent_off": 5,
              "ends_at": (later + timedelta(days=1)).isoformat()})) == "offer-limit"
    # pushing the end of the EXPIRED offer into the future would be a fourth not-yet-over offer
    r = client.patch(f"{API}/shops/{w['a']}/offers/{old}", headers=auth(w["manager"]),
                     json={"ends_at": (later + timedelta(days=2)).isoformat()})
    assert r.status_code == 409 and detail_code(r) == "offer-limit", r.text
    # an offer that is not over is edited as before, at the limit too
    r = client.patch(f"{API}/shops/{w['a']}/offers/{live[0]}", headers=auth(w["manager"]),
                     json={"ends_at": (later + timedelta(days=3)).isoformat()})
    assert r.status_code == 200, r.text
    # with room again, the expired one is revived
    ok(client.post(f"{API}/shops/{w['a']}/offers/{live[1]}/end", headers=auth(w["manager"])))
    r = client.patch(f"{API}/shops/{w['a']}/offers/{old}", headers=auth(w["manager"]),
                     json={"ends_at": (later + timedelta(days=2)).isoformat()})
    assert r.status_code == 200, r.text
    listed = ok(client.get(f"{API}/shops/{w['a']}/offers", headers=auth(w["manager"])))["offers"]
    assert sum(1 for o in listed if o["ended_at"] is None) == 3


# ============================= G1: the sponsored-cap decision =============================

def _apply(client, w, cap):
    return ok(client.post(f"{API}/shops/{w['a']}/sponsored-cap", json={"requested_cap": cap},
                          headers=auth(w["owner"])))


def _decide(client, override_id, **body):
    return client.post(f"{API}/admin/sponsored-caps/{override_id}/decide", json=body,
                       headers=auth("h17-staff", role="staff"))


def test_h17_g1_an_approval_is_made_of_a_pending_request_only(client, world):
    w = world
    row = _apply(client, w, 5)
    r = _decide(client, row["id"], approve=True)
    assert r.status_code == 200 and (r.json()["status"], r.json()["approved_cap"]) == ("approved", 5), r.text
    # a second approval (a double click, a stale queue) decides nothing: the request is no longer pending
    r = _decide(client, row["id"], approve=True, approved_cap=9)
    assert r.status_code == 409 and detail_code(r) == "override-not-pending", r.text
    assert ok(client.get(f"{API}/shops/{w['a']}/sponsored-cap", headers=auth(w["owner"])))["override"][
        "approved_cap"] == 5
    # a re-application always ends pending, the decision cleared — and can then be decided
    again = _apply(client, w, 8)
    assert (again["id"], again["status"], again["requested_cap"], again["approved_cap"]) == (row["id"], "pending", 8,
                                                                                            None)
    # staff may still WITHDRAW an approval (a rejection grants nothing); a rejected request is not approved afterwards
    assert _decide(client, row["id"], approve=True).json()["approved_cap"] == 8
    r = _decide(client, row["id"], approve=False)
    assert r.status_code == 200 and (r.json()["status"], r.json()["approved_cap"]) == ("rejected", None), r.text
    r = _decide(client, row["id"], approve=True)
    assert r.status_code == 409 and detail_code(r) == "override-not-pending", r.text
    assert _decide(client, row["id"], approve=False).status_code == 409


# ============================= G2: the trending cache =============================

def _boosted_item(client, w, title, stock=5):
    item = create_item(client, w["manager"], w["a"], title, price_cents=5000, stock_qty=stock)["id"]
    r = client.post(f"{API}/boosts", json={"target_type": "listing", "target_id": item, "tier": "mtaa"},
                    headers=auth(w["owner"]))
    assert r.status_code in (200, 201), r.text
    return item


def _trending(client, w):
    from .operations_support import LAT, LNG
    body = ok(client.get(f"{API}/trending", params={"lat": LAT, "lng": LNG}, headers=auth(w["customer2"])))
    return [c["listing_id"] for c in body["cards"]]


def test_h17_g2_a_slate_built_before_a_withdrawal_is_not_stored_under_the_new_generation(client, world, db_session,
                                                                                         monkeypatch):
    """Request R1 misses the cache and builds its slate; the shop withdraws item X (commit → the generation moves);
    R1 stores its slate. It stored it under the NEW generation (``set`` read the generation again), so the next
    viewers were served X from the cache for a whole poll window (20 s) although the withdrawal had invalidated."""
    from PE.commerce.routers import trending as route
    from PE.commerce.services import trending, trending_cache
    from .operations_support import LAT, LNG
    assert trending_cache._get_client().ping(), "the suite's disposable Redis is required (fail-open would hide this)"
    w = world
    x = _boosted_item(client, w, "Withdrawn soon")
    stale = trending.build_slate(db_session, LAT, LNG)          # what R1 read from the database …
    db_session.rollback()
    assert x in [c.listing_id for c in stale.cards]
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{x}/withdraw", headers=auth(w["manager"])))

    def r1_build(db, lat, lng, **kw):
        trending_cache.invalidate()                             # … before the withdrawal committed (its hook)
        return stale
    with monkeypatch.context() as m:
        m.setattr(route.trending, "build_slate", r1_build)
        assert x in _trending(client, w)                        # R1 itself answers what it read
    assert x not in _trending(client, w), "a slate built before the withdrawal was served from the cache after it"
    # and the cache still works: the slate R2 built is served to R3 without a statement
    with Statements(db_session) as s:
        assert x not in _trending(client, w)
    assert s.seen == [], s.seen


def test_h17_g2_what_a_cached_card_shows_cannot_be_bought_once_withdrawn_or_sold_out(client, world, db_session):
    """A card may be up to ``trending_poll_seconds`` old by design (a sold-out item does not invalidate). What holds:
    every buy path decides on the DATABASE at the moment of the request."""
    w = world
    x, y = _boosted_item(client, w, "Withdrawn"), _boosted_item(client, w, "Last one", stock=1)
    basket_put(client, w["customer2"], w["a"], x, 1)            # a basket that already holds X
    cards = _trending(client, w)
    assert x in cards and y in cards
    # Y sells out: by design the cached slate still shows it
    basket_put(client, w["customer"], w["a"], y, 1)
    checkout(client, w["customer"], w["a"])
    with Statements(db_session) as s:
        assert y in _trending(client, w)
    assert s.seen == [], "a cache hit costs no statement"
    buyer = "h17-late-buyer"
    r = client.post(f"{API}/orders", json={"listing_id": y}, headers={**auth(buyer), **idem("late-" + y)})
    assert r.status_code == 409, r.text
    basket_put(client, buyer, w["a"], y, 1)                     # (a basket may hold it: the line says "no stock")
    r = checkout(client, buyer, w["a"], expect=None)
    assert r.status_code == 409 and detail_code(r) == "insufficient-stock", r.text
    # X is withdrawn (the withdrawal invalidates; a card of it may still be on a screen)
    ok(client.post(f"{API}/shops/{w['a']}/catalogue/items/{x}/withdraw", headers=auth(w["manager"])))
    assert x not in _trending(client, w)
    r = client.put(f"{API}/shops/{w['a']}/basket/items", headers=auth(buyer),
                   json={"listing_id": x, "variant_id": None, "quantity": 1})
    assert r.status_code == 404 and detail_code(r) == "item-not-found", r.text
    r = checkout(client, w["customer2"], w["a"], expect=None)
    assert r.status_code == 409 and detail_code(r) == "basket-unavailable", r.text
    r = client.post(f"{API}/orders", json={"listing_id": x}, headers={**auth(buyer), **idem("late-" + x)})
    assert r.status_code == 404, r.text
    db_session.rollback()
    assert db_session.execute(text("SELECT count(*) FROM shop_orders WHERE buyer_uuid IN (:a, :b)"),
                              {"a": buyer, "b": w["customer2"]}).scalar() == 0
    assert db_session.execute(text("SELECT count(*) FROM orders WHERE buyer_uuid = :a"), {"a": buyer}).scalar() == 0


# ============================= G3: live viewers =============================

def _viewers(db_session, shop_id, n, now, tag):
    from PE.commerce.models.shop_view import ShopViewEvent
    from PE.commerce.services import reverse_geocode
    reverse_geocode.ensure_seeded(db_session)                   # the neighbourhood rectangles (as at start-up)
    rows = [{"id": f"{tag}-{i:05d}", "shop_id": shop_id, "viewer_uuid": None, "session_id": f"{tag}-s-{i:05d}",
             "viewed_at": now - timedelta(seconds=30), "last_heartbeat_at": now - timedelta(microseconds=i),
             "source": "storefront_page", "last_lat": -1.2921 + (i % 7) * 0.004, "last_lng": 36.8219 - (i % 5) * 0.004,
             "location_consent_basis": "shop_insights:2026-12-23"}       # (M17-B: a stored position carries its basis)
            for i in range(n)]
    db_session.execute(insert(ShopViewEvent), rows)
    db_session.commit()


def test_h17_g3_the_live_viewer_list_costs_the_same_for_3_and_for_60_viewers(client, world, db_session):
    from PE.commerce.services import live_viewers
    w = world
    now = datetime.now(UTC)

    def cost(expected):
        db_session.rollback()
        with Statements(db_session) as s:
            rows = live_viewers.get_hydrated_live_viewers(db_session, shop_id=w["a"], now=now)
        assert len(rows) == expected and all(r.area_label for r in rows), [r.area_label for r in rows][:5]
        return len(s.seen)
    _viewers(db_session, w["a"], 3, now, "few")
    few = cost(3)
    _viewers(db_session, w["a"], 57, now, "many")
    many = cost(60)
    assert many == few, f"3 viewers: {few} statements; 60 viewers: {many}"


def test_h17_g3_the_live_viewer_list_is_bounded_newest_first(client, world, db_session):
    """Rows are made by anonymous heartbeats, one per fresh session id: 5,000 of them in the live window."""
    from PE.commerce.services import live_viewers
    w = world
    now = datetime.now(UTC)
    _viewers(db_session, w["a"], 5000, now, "flood")
    r = client.get(f"{API}/shops/{w['a']}/live-viewers", headers=auth(w["owner"]))
    assert r.status_code == 200, r.text[:300]
    items = r.json()["items"]
    assert len(items) == live_viewers.LIVE_VIEWERS_LIMIT == 100
    assert [i["session_id"] for i in items] == [f"flood-s-{i:05d}" for i in range(100)]      # the freshest
    # the number of people on the shop is the live COUNT's (it counts, it does not list)
    assert ok(client.get(f"{API}/shops/{w['a']}/live-count", headers=auth(w["owner"])))["live_count"] == 5000


# ============================= G4: cursors =============================

def test_h17_g4_a_malformed_cursor_is_422_never_a_silent_restart(client, world, db_session):
    from PE.commerce.services import shop_views
    w = world
    now = datetime.now(UTC)
    for i in range(3):
        shop_views.record_heartbeat(db_session, shop_id=w["a"], session_id=f"hist-{i}", viewer_uuid=None,
                                    now=now - timedelta(minutes=i))
    item = create_item(client, w["manager"], w["a"], "Commented", stock_qty=3)["id"]
    for i in range(3):
        ok(client.post(f"{API}/listings/{item}/comments", json={"body": f"comment {i}"},
                       headers=auth(w["customer"])), 201)
        ok(client.post(f"{API}/listings/{item}/inquiries", json={"message": f"question {i}"},
                       headers=auth(w["customer"])), 201)
    ok(client.post(f"{API}/listings/{item}/save", headers=auth(w["customer"])))
    for url, who in ((f"{API}/shops/{w['a']}/view-history", w["owner"]),
                     (f"{API}/me/saves", w["customer"]),
                     (f"{API}/me/inquiries", w["owner"]),
                     (f"{API}/listings/{item}/comments", w["customer"])):
        assert client.get(url, params={"limit": 2}, headers=auth(who)).status_code == 200, url
        for bad in ("not-a-valid-cursor", "!!!", "2026-12-22T10:00:00|", "bm90LWEtbnVtYmVy"):
            r = client.get(url, params={"limit": 2, "cursor": bad}, headers=auth(who))
            assert r.status_code == 422 and detail_code(r) == "cursor-invalid", (url, bad, r.status_code, r.text[:200])


def test_h17_g4_the_view_history_cursor_survives_a_client_that_does_not_percent_encode(client, world, db_session):
    """The cursor was ``ISO|id``: the ``+00:00`` of a PostgreSQL timestamp is a SPACE once it went through a query
    string unencoded — the cursor was then silently dropped and page 1 came back for ever."""
    from PE.commerce.services import shop_views
    w = world
    now = datetime.now(UTC)
    for i in range(5):
        shop_views.record_heartbeat(db_session, shop_id=w["a"], session_id=f"hist-{i}", viewer_uuid=None,
                                    now=now - timedelta(minutes=i))
    base = f"{API}/shops/{w['a']}/view-history"

    def page(cursor=None):
        # the cursor exactly as a client that does not percent-encode sends it ("+" arrives as a space)
        url = f"{base}?limit=2" + (f"&cursor={cursor}" if cursor else "")
        return ok(client.get(url, headers=auth(w["owner"])))
    seen, cursor = [], None
    for _ in range(6):
        body = page(cursor)
        seen += [i["session_id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [f"hist-{i}" for i in range(5)], seen
    # the previous form of the cursor (a client that kept one) still pages — also with the "+" turned into a space
    first = page()
    last = first["items"][-1]
    row = db_session.execute(text("SELECT viewed_at FROM shop_view_events WHERE id = :i"), {"i": last["id"]}).scalar()
    db_session.rollback()
    row = row if isinstance(row, datetime) else datetime.fromisoformat(str(row))
    for legacy in (f"{row.isoformat()}|{last['id']}", f"{row.isoformat()}|{last['id']}".replace("+", " ")):
        body = ok(client.get(base, params={"limit": 2, "cursor": legacy}, headers=auth(w["owner"])))
        assert [i["session_id"] for i in body["items"]] == ["hist-2", "hist-3"], (legacy, body)


def test_h17_g4_the_decision_log_pages_on_created_at_and_id(client, world, db_session):
    """Rows sharing the boundary timestamp were skipped (``created_at < before`` and nothing else)."""
    from PE.commerce.models.governance import PermissionDecision
    w = world
    at = datetime(2026, 1, 5, 9, 0, 0, 123456, tzinfo=UTC)
    ids = sorted(str(uuid.uuid4()) for _ in range(5))
    for decision_id in ids:
        db_session.add(PermissionDecision(
            id=decision_id, created_at=at, actor_user_uuid=w["owner"], actor_role="owner",
            business_id=w["business_id"], shop_id=w["a"], permission="catalogue.item.update", outcome="allowed",
            effect="performed", operation_ref="PATCH /h17"))
    db_session.commit()
    base = f"{API}/businesses/{w['business_id']}/permission-decisions"
    seen, params = [], {"before": (at + timedelta(seconds=1)).isoformat()}
    for _ in range(4):
        rows = ok(client.get(base, params={"limit": 2, **params}, headers=auth(w["owner"])))["decisions"]
        if not rows:
            break
        seen += [d["decision_id"] for d in rows]
        params = {"before": rows[-1]["created_at"], "before_id": rows[-1]["decision_id"]}
    assert seen == ids, (seen, ids)


def test_h17_g4_the_inventory_page_walks_every_item_once_whatever_its_title(client, world):
    """The cursor carried Python's ``title.lower()`` and was compared with the database's ``lower(title)``: they
    differ for titles outside ASCII (always on SQLite and under the C locale; for some letters everywhere), so a
    page boundary on such a title skipped or repeated items."""
    w = world
    titles = ["Éclair", "Étagère", "Ézard", "İstanbul", "ẞeta", "Ωmega", "apple", "Zebra", "éclair", "zebra"]
    made = {create_item(client, w["manager"], w["a"], t, stock_qty=1)["id"]: t for t in titles}
    seen, cursor = [], None
    for _ in range(len(titles) + 3):
        params = {"limit": 1, **({"cursor": cursor} if cursor else {})}
        body = ok(client.get(f"{API}/shops/{w['a']}/inventory", params=params, headers=auth(w["manager"])))
        seen += [r["listing_id"] for r in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert sorted(made[i] for i in seen) == sorted(titles), [made.get(i) for i in seen]
    assert len(seen) == len(set(seen)) == len(titles)
