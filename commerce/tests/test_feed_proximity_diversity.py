"""Proximity-first + business-diverse feed (Owner, 2026-12-20) — SQLite and PostgreSQL (COMMERCE_TEST_DB=postgres).

The Owner's defect: goods of one shop ran back to back, and a business with one branch near the buyer surfaced
its FAR branch's goods too ("visibility is judged by proximity, not by association"). The rule
(services/feed_order.py):

  * each item's distance is the distance of ITS OWN shop location (never the business's nearest branch);
  * items are ordered by distance band first, score only inside a band — a fresh / promoted far item cannot pass
    a nearer one of another business;
  * no business twice within ``feed_diversity_window`` consecutive positions where an item of another business is
    available in the current or the next band; never two in a row unless only one business is left there;
  * pages are exact (no duplicate, no gap) and the order is deterministic;
  * ``post_kind`` filters both lanes; posts never appear in Quick Buys.
"""
import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from PE.commerce.core.config import settings
from PE.commerce.models.listing import POST_KIND_POST, Listing
from PE.commerce.models.seller import Seller, Shop
from PE.commerce.services import feed as feed_service
from PE.commerce.services import feed_order, proximity, quick_buys

_LAT, _LNG = -1.2921, 36.8219


def _km_lat(km):
    return km / 111.32


def _seller(db, uuid):
    s = Seller(user_uuid=uuid, display_name=uuid)
    db.add(s)
    db.flush()
    return s


def _shop(db, seller, km, name):
    sh = Shop(seller_id=seller.id, name=name)
    proximity.set_location(sh, _LAT + _km_lat(km), _LNG)
    db.add(sh)
    db.flush()
    return sh


def _listing(db, shop, *, title, age_h=10.0, intent=1.0, media=True, post_kind="product", promo=False):
    now = datetime.now(timezone.utc)
    li = Listing(
        shop_id=shop.id, seller_id=shop.seller_id, title=title, price_cents=5000, currency="KES",
        media_urls=json.dumps(["/uploads/images/x.webp"] if media else []),
        intent_weight=intent, is_active=True, stock_qty=10, post_kind=post_kind,
        created_at=now - timedelta(hours=age_h),
    )
    if promo:
        li.promo_mode = "evergreen"
        li.promo_started_at = now - timedelta(minutes=5)
        li.promo_expires_at = now + timedelta(hours=2)
    proximity.set_location(li, shop.lat, shop.lng)
    db.add(li)
    db.flush()
    return li


@pytest.fixture
def world(db_session):
    """Four businesses. A: a NEAR branch (0.3 km, five items, older) and a FAR branch (8 km, five very fresh,
    promoted, high-intent items). B: near (0.4 km, three items). C: 0.7 km (three items). D: 1.5 km (two items)."""
    db = db_session
    a, b, c, d = (_seller(db, u) for u in ("biz-a", "biz-b", "biz-c", "biz-d"))
    a_near = _shop(db, a, 0.3, "A near branch")
    a_far = _shop(db, a, 8.0, "A far branch")
    b_shop = _shop(db, b, 0.4, "B")
    c_shop = _shop(db, c, 0.7, "C")
    d_shop = _shop(db, d, 1.5, "D")
    for i in range(5):
        _listing(db, a_near, title=f"A-near-{i}", age_h=30 + i)
        _listing(db, a_far, title=f"A-far-{i}", age_h=0.1, intent=3.0, promo=True)
    for i in range(3):
        _listing(db, b_shop, title=f"B-{i}", age_h=20 + i)
        _listing(db, c_shop, title=f"C-{i}", age_h=20 + i)
    for i in range(2):
        _listing(db, d_shop, title=f"D-{i}", age_h=5 + i)
    db.commit()
    biz = {s.id: s.business_id for s in db.query(Shop).all()}
    return {"a_far": a_far.id, "a_near": a_near.id, "business_of_shop": biz}


def _all_pages(client, limit, extra=""):
    seen, cursor = [], None
    for _ in range(50):
        url = f"/api/v1/feed?lat={_LAT}&lng={_LNG}&radius_m=2000&limit={limit}{extra}"
        if cursor:
            url += f"&cursor={cursor}"
        body = client.get(url).json()
        seen.extend(body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    return seen


# ---------------------------------------------------------------- pure functions

def test_band_of_edges():
    edges = (500.0, 1000.0, 2000.0)
    assert [feed_order.band_of(d, edges) for d in (0, 500, 501, 1000, 1999, 2000, 2001, 9e9)] == [0, 0, 1, 1, 2, 2, 3, 3]


def test_diversify_interleaves_and_keeps_band_order():
    # (business, band) pairs already sorted by band
    items = [("A", 0), ("A", 0), ("A", 0), ("B", 0), ("B", 0), ("C", 1), ("D", 3)]
    out = feed_order.diversify(items, business=lambda x: x[0], band=lambda x: x[1], window=3, lookahead=60)
    assert sorted(out) == sorted(items)                      # a permutation: nothing dropped, nothing added
    assert feed_order.max_run([x[0] for x in out]) == 1      # never two in a row here
    assert out[-1] == ("D", 3)                               # the band-3 item is not pulled into the neighbourhood
    assert out[0] == ("A", 0)                                # the nearest item still leads


def test_diversify_does_not_pull_an_item_two_bands_forward():
    items = [("A", 0), ("A", 0), ("A", 0), ("Z", 2)]
    out = feed_order.diversify(items, business=lambda x: x[0], band=lambda x: x[1], window=3, lookahead=60)
    assert out == items                                      # unavoidable run: Z is two bands away


def test_diversify_is_deterministic_and_window_one_is_identity():
    items = [("A", 0), ("A", 0), ("B", 0)]
    f = lambda w: feed_order.diversify(items, business=lambda x: x[0], band=lambda x: x[1], window=w, lookahead=60)
    assert f(3) == f(3) == [("A", 0), ("B", 0), ("A", 0)]
    assert f(1) == items


# ---------------------------------------------------------------- the feed

def test_each_item_carries_its_own_branch_distance(client, world):
    items = _all_pages(client, 50)
    by_title = {i["title"]: i for i in items}
    # the near branch is 300 m away; the far branch of the SAME business 8 km — never the nearest branch's distance
    assert all(abs(by_title[f"A-near-{i}"]["distance_m"] - 300) < 15 for i in range(5))
    assert all(abs(by_title[f"A-far-{i}"]["distance_m"] - 8000) < 80 for i in range(5))


def test_far_branch_never_rides_on_the_near_branch(client, world):
    items = _all_pages(client, 50)
    titles = [i["title"] for i in items]
    first_far = min(titles.index(f"A-far-{i}") for i in range(5))
    nearby_other = [t for t in titles if t[0] in "BCD"]
    # every nearby item of every other business is shown before any item of A's far branch — even though the far
    # items are fresher, promoted and higher-intent
    assert all(titles.index(t) < first_far for t in nearby_other)
    # and the distance never goes back from a farther band to a nearer one, except by the one-band diversity pull
    edges = tuple(settings.feed_proximity_bands_m)
    bands = [feed_order.band_of(i["distance_m"], edges) for i in items]
    assert all(bands[k + 1] >= bands[k] - 1 for k in range(len(bands) - 1))


def test_no_two_consecutive_items_of_one_business_where_avoidable(client, world):
    items = _all_pages(client, 50)
    biz = world["business_of_shop"]
    seq = [biz[i["shop_id"]] for i in items]
    edges = tuple(settings.feed_proximity_bands_m)
    for k in range(len(items) - 1):
        if seq[k] != seq[k + 1]:
            continue
        # a repeat is allowed only when no other business remains in the current or the next band
        band_k = feed_order.band_of(items[k + 1]["distance_m"], edges)
        rest = items[k + 1:]
        others = [r for r in rest if biz[r["shop_id"]] != seq[k]
                  and feed_order.band_of(r["distance_m"], edges) <= band_k + 1]
        assert not others, f"avoidable repeat at {k}: {[i['title'] for i in items]}"
    # while three businesses share the nearest bands, the window of 3 holds: every three consecutive items are three
    # different businesses (A near, B, C interleave), and A's last near items only run once B and C are exhausted
    # (D is two bands away, so it is not pulled into the neighbourhood).
    titles = [i["title"] for i in items]
    assert all(len(set(seq[k:k + 3])) == 3 for k in range(7)), titles
    assert titles.index("D-0") > titles.index("A-near-4")


def test_pagination_is_exact_and_matches_the_single_page_order(client, world):
    whole = [i["id"] for i in _all_pages(client, 50)]
    for limit in (1, 3, 7):
        paged = [i["id"] for i in _all_pages(client, limit)]
        assert paged == whole, limit               # same order, no duplicate, no gap
    assert len(whole) == len(set(whole)) == 18


def test_cursor_pins_the_ranking_instant(db_session, world):
    first = feed_service.build_feed(db_session, _LAT, _LNG, 2000.0, limit=4)
    assert first["next_cursor"]
    lid, t = feed_service._decode_cursor_full(first["next_cursor"], datetime.now(timezone.utc))
    assert lid == str(first["items"][-1].listing.id) and t is not None
    # an old bare-id cursor still works
    bare = feed_service._encode_cursor(lid)
    assert feed_service._decode_cursor_full(bare, datetime.now(timezone.utc)) == (lid, None)
    # garbage restarts from the top
    assert feed_service._decode_cursor_full("%%%", datetime.now(timezone.utc)) == (None, None)


def test_post_kind_filters_the_feed(client, db_session, world):
    shop = db_session.query(Shop).filter(Shop.name == "B").one()
    _listing(db_session, shop, title="a plain post", post_kind=POST_KIND_POST, media=False)
    db_session.commit()
    posts = _all_pages(client, 50, "&post_kind=post")
    assert [p["title"] for p in posts] == ["a plain post"] and posts[0]["post_kind"] == "post"
    products = _all_pages(client, 50, "&post_kind=product")
    assert "a plain post" not in {p["title"] for p in products} and len(products) == 18
    assert client.get(f"/api/v1/feed?lat={_LAT}&lng={_LNG}&post_kind=reel").status_code == 422


def test_quick_buys_never_shows_a_post_and_its_near_lane_is_diverse(db_session, world):
    shop = db_session.query(Shop).filter(Shop.name == "B").one()
    _listing(db_session, shop, title="a plain post", post_kind=POST_KIND_POST, media=False)
    db_session.commit()
    rows, _ = quick_buys.build_quick_buys(db_session, _LAT, _LNG, user_uuid="buyer")
    assert "a plain post" not in {r.listing.title for r in rows}
    biz = world["business_of_shop"]
    near = [biz[str(r.listing.shop_id)] for r in rows if r.bucket == "near"]
    assert near and feed_order.max_run(near[:8]) == 1


def test_sponsored_slot_avoids_the_neighbouring_business():
    class _L:
        def __init__(self, i, shop):
            self.id, self.shop_id = i, shop

    def sl(i, shop, sponsored=False):
        return feed_service.ScoredListing(listing=_L(i, shop), distance_m=1.0, score=0.0, is_sponsored=sponsored)

    organic = [sl("o1", "A"), sl("o2", "B"), sl("o3", "C"), sl("o4", "D"), sl("o5", "E"), sl("o6", "F")]
    sponsored = [sl("s1", "E", True), sl("s2", "F", True), sl("s3", "Z", True)]
    out = feed_service._interleave_sponsored(organic, sponsored, 5, max_on_empty=10, business=lambda s: s.listing.shop_id)
    ids = [s.listing.id for s in out]
    # the slot after o5 (business E, followed by F) takes Z, not E or F
    assert ids == ["o1", "o2", "o3", "o4", "o5", "s3", "o6"]
    assert math.isclose(len(out), len(organic) + 1)
