"""Hardening round 2026-12-22 (weespas-followup, item 9): ONE live call per customer — across conversations.

OD-37's interim: voice calls are customer-initiated. A person is in one call at a time; `calls.start` therefore refuses
a start while ANY call of the customer is live ("call-in-progress"). The check read every live call of the customer —
but under the row lock of the ONE conversation the call is started in: two starts in two conversations (two shops)
each held their own lock, each read "no live call", and both shops rang. The customer's own account row is now
locked first — the one lock both starts must take.

PostgreSQL with row security, as the runtime role (the fixture of test_h16_shop_floor_races.py); real threads
released by one barrier, several rounds; and once with the interleaving forced. Component tests of the Weespas side:
Commerce and the bearer are doubles. Synthetic shops and people.
"""
from __future__ import annotations

import threading

from tests.shopfloor_support import API
from .test_h16_shop_floor_races import _facts, _together, w  # noqa: F401  (w: fixture)
from .test_privilege_separation import fresh_separated  # noqa: F401  (fixture)
from .test_shop_floor_row_security import app_on_pg  # noqa: F401  (fixture)

LIVE = "SELECT id, shop_id FROM sf_calls WHERE customer_user_id = :u AND state IN ('ringing', 'accepted', 'connected')"


def test_ten_simultaneous_call_starts_over_two_shops_ring_exactly_one(w):  # noqa: F811
    a, b = w.commerce.shop("shop-a", "Duka A"), w.commerce.shop("shop-b", "Duka B")
    for shop in (a, b):
        w.commerce.member(shop, w.user(f"Member of {shop}"))
    wrong = []
    for n in range(6):
        customer = w.user(f"Customer {n}")
        cids = [w.conversation(customer, a), w.conversation(customer, b)]
        starts = [(lambda c, cid=cids[i % 2]: c.post(f"{API}/me/conversations/{cid}/calls", headers=w.h(customer)))
                  for i in range(10)]
        answers = _together(starts)
        codes = sorted(r.status_code for r in answers)
        live = _facts(w, LIVE, u=str(customer.id))
        if len(live) != 1 or codes != [201] + [409] * 9:
            wrong.append((n, len(live), codes))
        refused = next((r for r in answers if r.status_code == 409), None)
        assert refused is None or refused.json()["detail"]["code"] == "call-in-progress"
    assert not wrong, f"(round, live calls of one customer, answers): {wrong}"


def test_two_starts_in_two_shops_that_both_passed_the_live_call_check_still_ring_once(w, monkeypatch):  # noqa: F811
    """The interleaving, forced: both starts are held at the step between "no call of this customer is live" and the
    insert (the rate-limit round trip) until both are there. Each holds only its own conversation's lock, so without
    the account-row lock both insert; with it the second cannot make its check before the first has committed."""
    from PE.weespas.shopfloor import store as sf_store
    a, b = w.commerce.shop("shop-a", "Duka A"), w.commerce.shop("shop-b", "Duka B")
    for shop in (a, b):
        w.commerce.member(shop, w.user(f"Member of {shop}"))
    real_hit = sf_store.hit
    gate = {}

    def hit(name, key):
        if name == "call_customer":
            try:
                gate["rendezvous"].wait(timeout=1.5)       # met by the other start — or alone, after 1.5 s
            except threading.BrokenBarrierError:
                pass
        return real_hit(name, key)

    monkeypatch.setattr(sf_store, "hit", hit)
    wrong = []
    for n in range(3):
        customer = w.user(f"Customer {n}")
        cid_a, cid_b = w.conversation(customer, a), w.conversation(customer, b)
        gate["rendezvous"] = threading.Barrier(2)
        answers = _together([lambda c: c.post(f"{API}/me/conversations/{cid_a}/calls", headers=w.h(customer)),
                             lambda c: c.post(f"{API}/me/conversations/{cid_b}/calls", headers=w.h(customer))])
        codes = sorted(r.status_code for r in answers)
        live = _facts(w, LIVE, u=str(customer.id))
        if len(live) != 1 or codes != [201, 409]:
            wrong.append((n, [row[1] for row in live], codes))
    assert not wrong, f"(round, shops ringing for one customer, answers): {wrong}"


def test_after_the_call_ends_the_customer_can_call_the_other_shop(w):  # noqa: F811
    a, b = w.commerce.shop("shop-a", "Duka A"), w.commerce.shop("shop-b", "Duka B")
    for shop in (a, b):
        w.commerce.member(shop, w.user(f"Member of {shop}"))
    customer = w.user("Customer")
    cid_a, cid_b = w.conversation(customer, a), w.conversation(customer, b)
    first = w.client.post(f"{API}/me/conversations/{cid_a}/calls", headers=w.h(customer))
    assert first.status_code == 201, first.text
    assert w.client.post(f"{API}/me/conversations/{cid_b}/calls", headers=w.h(customer)).status_code == 409
    ended = w.client.post(f"{API}/me/calls/{first.json()['id']}/end", headers=w.h(customer))
    assert ended.status_code == 200, ended.text
    assert w.client.post(f"{API}/me/conversations/{cid_b}/calls", headers=w.h(customer)).status_code == 201
