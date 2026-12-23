"""Hardening round 2026-12-22 (H16-17) — ten to twenty customers writing to ONE item / ONE seller at the same instant,
on PostgreSQL as the restricted runtime role (tests/operations_pg_support.py). Record:
docs/commerce/concurrency-and-load.md.

    H16-17  every comment on one item and every inquiry to one seller written at the same instant is kept, each with
            its own place in the thread (a gap-free per-scope sequence) — none is answered 500 because "the retries
            were exhausted"
"""
from __future__ import annotations

import os
import uuid

import pytest

from .governance_support import API, auth, business, shop
from .operations_pg_support import build_database, drop_database, rows, serving, together
from .operations_support import ok
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER = "h16e-owner"
ROUNDS = max(3, int(os.environ.get("H16_ROUNDS", "20")) // 4)
N = 40


@pytest.fixture(scope="module")
def it():
    from PE.commerce.core.config import settings
    db = build_database("h16e")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the races are the subject here; admission has its own suite
    try:
        with serving(db) as clients:
            client = clients()
            db.business_id = business(client, OWNER, "H16 Engagement")["business_id"]
            db.shop = shop(client, OWNER, "H16 Engagement Branch", db.business_id, lat=-1.292, lng=36.8219)["id"]
        yield db
    finally:
        settings.admission_max_inflight = previous
        drop_database(db)


def _listing(client, it, title):
    return ok(client.post(f"{API}/shops/{it.shop}/listings", headers=auth(OWNER),
                          json={"title": title, "price_cents": 5000, "stock_qty": 5}), 201)


def test_h16_17_forty_comments_on_one_item_at_once_are_all_kept_in_one_gap_free_thread(it):
    with serving(it, pool_size=N + 2) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(N)]
        for round_no in range(ROUNDS):
            listing = _listing(setup, it, f"Talked about {uuid.uuid4().hex[:6]}")["id"]
            people = [f"h16e-c-{uuid.uuid4().hex[:8]}" for _ in range(N)]
            results = together(N, lambda i: thread_clients[i].post(
                f"{API}/listings/{listing}/comments", json={"body": f"comment {i}"}, headers=auth(people[i])))
            codes = sorted(getattr(r, "status_code", repr(r)) for r in results)
            assert codes == [201] * N, (codes, [r.text[:160] for r in results if getattr(r, "status_code", 0) >= 400][:2])
            seqs = [r[0] for r in rows(it, "SELECT seq FROM listing_comments WHERE listing_id = :i ORDER BY seq",
                                       i=listing)]
            assert seqs == list(range(N))


def test_h16_17_forty_inquiries_to_one_seller_at_once_are_all_kept(it):
    with serving(it, pool_size=N + 2) as clients:
        setup = clients()
        thread_clients = [clients() for _ in range(N)]
        for round_no in range(ROUNDS):
            made = [_listing(setup, it, f"Asked about {uuid.uuid4().hex[:6]}") for _ in range(4)]
            seller = made[0]["seller_id"]
            before = len(rows(it, "SELECT 1 FROM listing_inquiries WHERE seller_id = :s", s=seller))
            people = [f"h16e-q-{uuid.uuid4().hex[:8]}" for _ in range(N)]
            results = together(N, lambda i: thread_clients[i].post(
                f"{API}/listings/{made[i % 4]['id']}/inquiries", json={"message": f"is it available? {i}"},
                headers=auth(people[i])))
            codes = sorted(getattr(r, "status_code", repr(r)) for r in results)
            assert codes == [201] * N, (codes, [r.text[:160] for r in results if getattr(r, "status_code", 0) >= 400][:2])
            seqs = [r[0] for r in rows(it, "SELECT seq FROM listing_inquiries WHERE seller_id = :s ORDER BY seq",
                                       s=seller)]
            assert seqs == list(range(before + N))
