"""Hardening pass 2 (H17, 2026-12-23) — C2: what a FINANCE list costs the database, and that a filtered list is
complete (SQLite and PostgreSQL as the restricted runtime role). Record: docs/commerce/concurrency-and-load.md.

    receipts      GET /shops/{id}/shop-receipts, GET /me/shop-receipts — a chain query, a statutory-reference query
                  and (the shop's side) two outbox queries were sent PER RECEIPT; GET /me/receipts — a statutory
                  query per receipt. Now: the same number of statements whatever the page holds.
    delegations   GET /shops/{id}/financial-delegations, GET /me/financial-delegations,
                  GET /shops/{id}/financial-authority — a revocation query (and a uses query) per delegation, and
                  for a Staff member a revocation query per delegation for each permission judged. Now constant.
    completeness  ``state`` of the delegation list (and of the approval list, the same defect next door) was applied
                  in Python AFTER ``LIMIT 200``: a shop with more rows than that was answered an incomplete —
                  possibly empty — list, with nothing to say so. Now the database filters; a list longer than a page
                  carries ``next_cursor``; one shop's delegations of a person are asked of the database.

Everything is SYNTHETIC: fixtures in a disposable database, a TEST-ONLY financial authority (tests/finance_support.py
— not policy), a fake consumer for the receipt deliveries; cash only; nothing external is contacted.
"""
import uuid
from datetime import timedelta

import pytest

from PE.commerce.core import financial_authority as fa
from PE.commerce.core.config import settings
from PE.commerce.core.database import utcnow
from PE.commerce.main import app
from PE.commerce.services import receipt_outbox

from .finance_support import (
    CASH, REFUND, FakeInbox, FaultyTransport, authority, build, clock, correct, delegate, pay, place, revoke,
)
from .governance_support import API, auth, idem
from .operations_support import detail_code, ok, ops_client
from .test_h16_query_budget import Statements
from .test_h17_finance_replay import APPROVAL_AUTHORITY


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client, "hf")


def _cost(db_session, client, url, who, **params):
    with Statements(db_session) as s:
        body = ok(client.get(f"{API}{url}", params=params, headers=auth(who)))
    return body, s.seen


def _reads(seen, table):
    return [st for st in seen if st.upper().startswith("SELECT") and f"FROM {table}" in st]


# ----------------------------- receipts of shop-order sales -----------------------------

def _sales(client, db_session, w, n, monkeypatch):
    """``n`` paid orders of ONE customer in branch A — one partly refunded, the deliveries of some failed first."""
    monkeypatch.setattr(settings, "receipt_outbox_max_attempts", 500)
    receipts = []
    with authority():
        for i in range(n):
            order = place(client, w, customer="hf-regular")
            receipts.append(pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"])
            if i == 1:
                correct(client, w["manager"], w["a"], order["id"], "refunds",
                        {"amount_cents": 700, "reason": "synthetic: one item returned"})
    # the outbox: the first pass fails for some events, the second reaches the (fake) consumer; the last sale's
    # event is written after both passes and has no attempt at all
    inbox, now = FakeInbox(), utcnow()
    faulty = FaultyTransport(inbox, ["down", "lost", "error", "garbage"])
    for step in range(2):
        receipt_outbox.dispatch_once(db_session, transport=faulty, now=now + timedelta(seconds=4000 * step))
    db_session.rollback()
    with authority():
        order = place(client, w, customer="hf-regular")
        receipts.append(pay(client, w["manager"], w["a"], order["id"], order["total_cents"]).json()["receipt"])
    return receipts


def test_h17_c2_a_shop_receipt_list_costs_the_same_whatever_the_page_holds(client, w, db_session, monkeypatch):
    receipts = _sales(client, db_session, w, 11, monkeypatch)
    assert len(receipts) == 12
    small, seen_small = _cost(db_session, client, f"/shops/{w['a']}/shop-receipts", w["owner"], limit=2)
    large, seen_large = _cost(db_session, client, f"/shops/{w['a']}/shop-receipts", w["owner"], limit=12)
    assert len(small["items"]) == 2 and len(large["items"]) == 12 and large["next_cursor"] is None
    assert len(seen_large) == len(seen_small), \
        f"2 receipts: {len(seen_small)} statements; 12 receipts: {len(seen_large)}\n" + "\n".join(seen_large)
    for table in ("financial_records", "receipt_statutory_references", "receipt_outbox", "receipt_delivery_attempts"):
        assert len(_reads(seen_large, table)) == 1, (table, _reads(seen_large, table))
    # the page says what each receipt's own route says — and the delivery record is the outbox's own reading
    assert [r["id"] for r in large["items"]] == [r["id"] for r in reversed(receipts)]
    states = set()
    for item in large["items"]:
        one = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts/{item['id']}", headers=auth(w["owner"])))
        assert item == one
        status = receipt_outbox.status_of_receipt(db_session, "shop_order", item["id"])
        db_session.rollback()
        assert item["delivery"]["event_id"] == status["event_id"] == f"shop_order:{item['id']}"
        assert (item["delivery"]["state"], item["delivery"]["attempts"]) == (status["state"], status["attempts"])
        assert [(c["channel"], c["status"], c["failure_code"], c["attempt"]) for c in item["delivery"]["channels"]] \
            == [(c["channel"], c["status"], c["failure_code"], c["attempt"]) for c in status["channels"]]
        states.add((item["delivery"]["state"], item["delivery"]["attempts"]))
        assert item["tax_notice"] == "NOT A TAX INVOICE" and item["statutory_invoice"] is None
        assert item["buyer_uuid"] == "hf-regular" and item["commission_status"] == "not_assessed"
    assert states == {("delivered", 1), ("delivered", 2), ("pending", 0)}, states
    refunded = [i for i in large["items"] if i["returned_cents"]]
    assert [(i["id"], i["returned_cents"], i["financial_state"]) for i in refunded] == [
        (receipts[1]["id"], 700, "partially_refunded")]
    assert {i["financial_state"] for i in large["items"] if not i["returned_cents"]} == {"settled"}
    # the keyset still walks every receipt once
    walked, cursor = [], None
    for _ in range(5):
        page = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts", headers=auth(w["owner"]),
                             params={"limit": 5, **({"cursor": cursor} if cursor else {})}))
        walked += [r["id"] for r in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert walked == [r["id"] for r in large["items"]]


def test_h17_c2_a_customers_receipt_list_costs_the_same_whatever_the_page_holds(client, w, db_session, monkeypatch):
    receipts = _sales(client, db_session, w, 11, monkeypatch)
    small, seen_small = _cost(db_session, client, "/me/shop-receipts", "hf-regular", limit=2)
    large, seen_large = _cost(db_session, client, "/me/shop-receipts", "hf-regular", limit=12)
    assert len(small["items"]) == 2 and len(large["items"]) == 12
    assert len(seen_large) == len(seen_small), \
        f"2 receipts: {len(seen_small)} statements; 12 receipts: {len(seen_large)}\n" + "\n".join(seen_large)
    assert len(_reads(seen_large, "financial_records")) == 1
    assert len(_reads(seen_large, "receipt_statutory_references")) == 1
    # the customer's copy never carries the delivery record, and nothing is read for it
    assert not _reads(seen_large, "receipt_outbox") and not _reads(seen_large, "receipt_delivery_attempts")
    for item in large["items"]:
        one = ok(client.get(f"{API}/me/shop-receipts/{item['id']}", headers=auth("hf-regular")))
        assert item == one
        assert not {"delivery", "commission_cents", "net_to_shop_cents", "issued_by", "buyer_uuid"} & set(item)
    assert [(i["id"], i["returned_cents"]) for i in large["items"] if i["returned_cents"]] == [(receipts[1]["id"], 700)]
    by_order = ok(client.get(f"{API}/me/shop-orders/{receipts[1]['shop_order_id']}/receipt",
                             headers=auth("hf-regular")))
    assert by_order == next(i for i in large["items"] if i["id"] == receipts[1]["id"])
    # another customer reads none of them
    assert ok(client.get(f"{API}/me/shop-receipts", headers=auth(w["customer2"])))["items"] == []


# ----------------------------- receipts of legacy single-listing orders -----------------------------

def test_h17_c2_a_legacy_receipt_list_costs_the_same_whatever_the_page_holds(client, w, db_session):
    listing = ok(client.post(f"{API}/shops/{w['a']}/listings", headers=auth(w["owner"]),
                             json={"title": "Synthetic legacy thing", "price_cents": 10000, "stock_qty": 30,
                                   "pricing_mode": "fixed"}), 201)["id"]
    orders = []
    for i in range(12):
        buyer = f"hf-legacy-buyer-{i}"
        order = ok(client.post(f"{API}/orders", json={"listing_id": listing},
                               headers={**auth(buyer), **idem(f"hf-open-{i}")}), 201)["id"]
        settled = ok(client.post(f"{API}/orders/{order}/settle", headers={**auth(buyer), **idem(f"hf-settle-{i}")}))
        assert settled["status"] == "SETTLED"
        orders.append(order)
    small, seen_small = _cost(db_session, client, "/me/receipts", w["owner"], role="seller", limit=2)
    large, seen_large = _cost(db_session, client, "/me/receipts", w["owner"], role="seller", limit=12)
    assert len(small["items"]) == 2 and len(large["items"]) == 12
    assert len(seen_large) == len(seen_small), \
        f"2 receipts: {len(seen_small)} statements; 12 receipts: {len(seen_large)}\n" + "\n".join(seen_large)
    assert len(_reads(seen_large, "receipt_statutory_references")) == 1
    assert sorted(i["order_id"] for i in large["items"]) == sorted(orders)
    for item in large["items"]:
        one = ok(client.get(f"{API}/orders/{item['order_id']}/receipt", headers=auth(w["owner"])))
        assert item == one
        assert item["tax_notice"] == "NOT A TAX INVOICE" and item["tax_invoice"] is False
        assert item["document_type"] == "customer_receipt" and item["statutory_invoice"] is None
    mine = ok(client.get(f"{API}/me/receipts", headers=auth("hf-legacy-buyer-3")))["items"]
    assert [i["order_id"] for i in mine] == [orders[3]]


# ----------------------------- delegations -----------------------------

def _without_uses(item: dict) -> dict:
    return {k: v for k, v in item.items() if k != "uses"}


def test_h17_c2_delegation_lists_and_the_financial_authority_cost_the_same_whatever_they_hold(client, w, db_session):
    shop, manager, cashier = w["a"], w["manager_a"], w["cashier"]
    orders = [place(client, w, customer=f"hf-buyer-{i}") for i in range(3)]
    with authority():
        first = delegate(client, manager, shop, cashier, [CASH, REFUND], seconds=3600).json()
        revoke(client, manager, shop, first["id"])
        kept = delegate(client, manager, shop, cashier, [CASH, REFUND], seconds=7200).json()
        pay(client, cashier, shop, orders[0]["id"], orders[0]["total_cents"])
        two, seen_two = _cost(db_session, client, f"/shops/{shop}/financial-authority", cashier)
        assert len(two["delegations"]) == 2 and two["permissions"][CASH] == "allowed"
        # ten more — five of them revoked, all of them expiring BEFORE the one in use (so each is judged before it)
        more = [delegate(client, manager, shop, cashier, [CASH, REFUND], seconds=3600).json() for _ in range(10)]
        for grant in more[:5]:
            revoke(client, manager, shop, grant["id"])
        used = pay(client, cashier, shop, orders[1]["id"], orders[1]["total_cents"]).json()
        correct(client, cashier, shop, orders[1]["id"], "refunds", {"amount_cents": 100, "reason": "synthetic refund"})
        twelve, seen_twelve = _cost(db_session, client, f"/shops/{shop}/financial-authority", cashier)
        assert len(twelve["delegations"]) == 12 and twelve["permissions"][CASH] == "allowed"
        assert len(seen_twelve) == len(seen_two), \
            f"2 delegations: {len(seen_two)} statements; 12: {len(seen_twelve)}\n" + "\n".join(seen_twelve)
        assert twelve["delegations_next_cursor"] is None
        ids = [first["id"], kept["id"]] + [g["id"] for g in more]

        # the shop's list (the Owner) and the recipient's own list, with every use
        small, seen_small = _cost(db_session, client, f"/shops/{shop}/financial-delegations", w["owner"], limit=2)
        large, seen_large = _cost(db_session, client, f"/shops/{shop}/financial-delegations", w["owner"], limit=12)
        assert len(small["items"]) == 2 and len(large["items"]) == 12 and large["next_cursor"] is None
        assert small["next_cursor"] is not None
        assert len(seen_large) == len(seen_small), \
            f"2 delegations: {len(seen_small)} statements; 12: {len(seen_large)}\n" + "\n".join(seen_large)
        assert len(_reads(seen_large, "financial_delegation_revocations")) == 1
        mine_small, seen_mine_small = _cost(db_session, client, "/me/financial-delegations", cashier, limit=2)
        mine_large, seen_mine_large = _cost(db_session, client, "/me/financial-delegations", cashier, limit=12)
        assert len(mine_small["items"]) == 2 and len(mine_large["items"]) == 12
        assert len(seen_mine_large) == len(seen_mine_small), \
            f"2 delegations: {len(seen_mine_small)} statements; 12: {len(seen_mine_large)}\n" \
            + "\n".join(seen_mine_large)
        assert len(_reads(seen_mine_large, "financial_delegation_revocations")) == 1
        assert len(_reads(seen_mine_large, "financial_records")) == 1

        # what the lists say is what each delegation's own route says
        assert [d["id"] for d in large["items"]] == list(reversed(ids)) == [d["id"] for d in mine_large["items"]]
        assert twelve["delegations"] == mine_large["items"]
        for listed, own in zip(large["items"], mine_large["items"]):
            one = ok(client.get(f"{API}/shops/{shop}/financial-delegations/{listed['id']}", headers=auth(w["owner"])))
            assert listed["uses"] is None and _without_uses(listed) == _without_uses(one)
            assert own == one
        states = {d["id"]: d["state"] for d in large["items"]}
        assert [states[i] for i in ids] == ["revoked", "active"] + ["revoked"] * 5 + ["active"] * 5
        uses = {d["id"]: [(u["shop_order_id"], u["record_type"]) for u in d["uses"]] for d in mine_large["items"]}
        # the first payment used the only grant in force then; the second, the earliest-expiring one in force
        assert uses[kept["id"]] == [(orders[0]["id"], "payment"), (orders[0]["id"], "settlement")]
        assert used["record"]["delegation_id"] == more[5]["id"]
        assert uses[more[5]["id"]] == [(orders[1]["id"], "payment"), (orders[1]["id"], "settlement"),
                                       (orders[1]["id"], "refund")]
        assert all(uses[i] == [] for i in ids if i not in (kept["id"], more[5]["id"]))
        # a revoked grant still opens nothing, and the one in force still does
        for grant in more[5:] + [kept]:
            revoke(client, manager, shop, grant["id"])
        refused = pay(client, cashier, shop, orders[2]["id"], orders[2]["total_cents"], expect=403)
        assert detail_code(refused) == "delegation-revoked"
        gone = ok(client.get(f"{API}/shops/{shop}/financial-authority", headers=auth(cashier)))
        assert gone["permissions"][CASH] == "denied" and gone["reasons"][CASH] == "delegation-revoked"


def test_h17_c2_the_state_of_a_delegation_is_asked_of_the_database(client, w, db_session):
    """Every state, as the list filters it, is the state each row carries — with a controllable clock."""
    shop, manager, cashier = w["a"], w["manager_a"], w["cashier"]
    with authority(), clock() as c:
        expiring = delegate(client, manager, shop, cashier, [CASH], seconds=600).json()
        active = delegate(client, manager, shop, cashier, [CASH], seconds=7200).json()
        scheduled = delegate(client, manager, shop, cashier, [CASH], seconds=7200,
                             starts_at=(fa.now() + timedelta(seconds=3600)).isoformat()).json()
        revoked = delegate(client, manager, shop, cashier, [CASH], seconds=7200).json()
        revoked_then_lapsed = delegate(client, manager, shop, cashier, [CASH], seconds=600).json()
        for grant in (revoked, revoked_then_lapsed):
            revoke(client, manager, shop, grant["id"])
        assert scheduled["state"] == "scheduled"
        c.advance(seconds=601)
        expected = {"expired": {expiring["id"]}, "active": {active["id"]}, "scheduled": {scheduled["id"]},
                    "revoked": {revoked["id"], revoked_then_lapsed["id"]}}
        everything = ok(client.get(f"{API}/shops/{shop}/financial-delegations", headers=auth(w["owner"])))["items"]
        assert {s: {d["id"] for d in everything if d["state"] == s} for s in expected} == expected
        for state, ids in expected.items():
            listed = ok(client.get(f"{API}/shops/{shop}/financial-delegations", params={"state": state},
                                   headers=auth(w["owner"])))
            assert {d["id"] for d in listed["items"]} == ids, state
            assert {d["state"] for d in listed["items"]} == {state} and listed["next_cursor"] is None
        r = client.get(f"{API}/shops/{shop}/financial-delegations", params={"state": "anything"},
                       headers=auth(w["owner"]))
        assert r.status_code == 422
        # five grants made at the SAME instant (the clock stands still): the cursor still walks each one once
        same = {delegate(client, manager, shop, cashier, [REFUND], seconds=900).json()["id"] for _ in range(5)}
        walked, cursor = [], None
        for _ in range(8):
            page = ok(client.get(f"{API}/shops/{shop}/financial-delegations", headers=auth(w["owner"]),
                                 params={"limit": 2, **({"cursor": cursor} if cursor else {})}))
            assert len(page["items"]) <= 2
            walked += [d["id"] for d in page["items"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert len(walked) == len(set(walked)) == 10 and same <= set(walked)
        assert set(walked[:5]) == same                     # newest first
        bad = client.get(f"{API}/shops/{shop}/financial-delegations", params={"cursor": "not-a-cursor"},
                         headers=auth(w["owner"]))
        assert bad.status_code == 422 and detail_code(bad) == "cursor-invalid"


def test_h17_c2_a_state_filter_is_complete_beyond_the_page_bound(client, w, db_session):
    """206 delegations in one shop: the five OLDEST are revoked, the 201 newer ones are in force. Asked for the
    revoked ones, the list answered none (it filtered the newest 200 in Python)."""
    shop, manager, cashier = w["a"], w["manager_a"], w["cashier"]
    with authority():
        old = [delegate(client, manager, shop, cashier, [CASH], seconds=3600).json()["id"] for _ in range(5)]
        for grant in old:
            revoke(client, manager, shop, grant)
        new = [delegate(client, manager, shop, cashier, [CASH], seconds=3600).json()["id"] for _ in range(201)]

        def listed(url, who, **params):
            return ok(client.get(f"{API}{url}", params=params, headers=auth(who)))

        revoked = listed(f"/shops/{shop}/financial-delegations", w["owner"], state="revoked")
        assert sorted(d["id"] for d in revoked["items"]) == sorted(old), len(revoked["items"])
        assert revoked["next_cursor"] is None and {d["state"] for d in revoked["items"]} == {"revoked"}
        assert all(d["revocation"]["revoked_by"] == manager for d in revoked["items"])
        # the ones in force: a full page and the word that there is more — then the rest
        page = listed(f"/shops/{shop}/financial-delegations", w["owner"], state="active")
        assert len(page["items"]) == 200 and page["next_cursor"]
        rest = listed(f"/shops/{shop}/financial-delegations", w["owner"], state="active", cursor=page["next_cursor"])
        assert rest["next_cursor"] is None
        assert [d["id"] for d in page["items"] + rest["items"]] == list(reversed(new))
        # no filter: 200, then the six behind them — nothing is cut without a word
        page = listed(f"/shops/{shop}/financial-delegations", w["manager_a"])
        assert len(page["items"]) == 200 and page["next_cursor"]
        rest = listed(f"/shops/{shop}/financial-delegations", w["manager_a"], cursor=page["next_cursor"])
        assert [d["id"] for d in page["items"] + rest["items"]] == list(reversed(old + new))
        assert rest["next_cursor"] is None
        # a page never carries more than 200, whatever is asked
        assert len(listed(f"/shops/{shop}/financial-delegations", w["owner"], limit=5000)["items"]) == 200
        # the recipient's own list, and what the financial-authority answer holds of this shop
        mine = listed("/me/financial-delegations", cashier)
        assert len(mine["items"]) == 200 and mine["next_cursor"]
        mine_rest = listed("/me/financial-delegations", cashier, cursor=mine["next_cursor"])
        assert [d["id"] for d in mine["items"] + mine_rest["items"]] == list(reversed(old + new))
        held = listed(f"/shops/{shop}/financial-authority", cashier)
        assert [d["id"] for d in held["delegations"]] == [d["id"] for d in mine["items"]]
        assert held["delegations_next_cursor"]
        held_rest = listed("/me/financial-delegations", cashier, shop_id=shop, cursor=held["delegations_next_cursor"])
        # (the six behind the newest 200: the oldest of the 201 in force, and the five revoked)
        assert [d["id"] for d in held_rest["items"]] == list(reversed(old + new[:1]))
        assert held_rest["next_cursor"] is None
        # one shop's delegations are asked of the database: none of another shop, none of another person
        assert listed("/me/financial-delegations", cashier, shop_id=w["b"])["items"] == []
        assert listed("/me/financial-delegations", w["staff_a"])["items"] == []
        assert listed(f"/shops/{w['b']}/financial-delegations", w["owner"])["items"] == []
        assert held["permissions"][CASH] == "allowed"


# ----------------------------- the same defect next door: the approval list -----------------------------

def test_h17_c2_the_state_filter_of_the_approval_list_is_complete_beyond_200_requests(client, w, db_session):
    """203 approval requests in one shop: the three OLDEST are approved, the 200 newer ones are pending. Asked for
    the approved ones, the list answered none."""
    shop, manager = w["a"], w["manager_a"]
    order = place(client, w, customer=f"hf-appr-{uuid.uuid4().hex[:6]}")

    def request(amount):
        r = client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/payments/cash", json={"amount_cents": amount},
                        headers={**auth(manager), **idem(f"hf-appr-{amount}")})
        assert r.status_code == 403 and detail_code(r) == "approval-required", r.text
        return r.json()["detail"]["approval_id"]

    def listed(who, **params):
        return ok(client.get(f"{API}/shops/{shop}/approvals", params=params, headers=auth(who)))["approvals"]

    with authority(APPROVAL_AUTHORITY):
        old = [request(1000 + i) for i in range(3)]
        for approval in old[:2]:
            ok(client.post(f"{API}/shops/{shop}/approvals/{approval}/decide", json={"decision": "approve"},
                           headers=auth(w["owner"])))
        ok(client.post(f"{API}/shops/{shop}/approvals/{old[2]}/decide", json={"decision": "reject"},
                       headers=auth(w["owner"])))
        new = [request(2000 + i) for i in range(200)]
        assert len(set(old + new)) == 203
        approved = listed(w["owner"], state="approved")
        assert sorted(a["approval_id"] for a in approved) == sorted(old[:2]), len(approved)
        assert {a["state"] for a in approved} == {"approved"}
        assert [a["approval_id"] for a in listed(w["owner"], state="rejected")] == [old[2]]
        pending = listed(w["owner"], state="pending")
        assert [a["approval_id"] for a in pending] == list(reversed(new))
        assert listed(w["owner"], state="used") == [] and listed(w["owner"], state="expired") == []
        assert listed(w["owner"], state="no-such-state") == []
        # the requester's own view, filtered the same way
        assert sorted(a["approval_id"] for a in listed(manager, state="approved", mine="true")) == sorted(old[:2])
        # every row the filter returns carries the state it was asked for — also the derived ones
        every = listed(w["owner"])
        assert len(every) == 200 and {a["state"] for a in every} == {"pending"}
