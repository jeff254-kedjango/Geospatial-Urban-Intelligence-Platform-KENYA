"""Hardening pass 2 (H17, 2026-12-23) — C1 under simultaneous actors, on PostgreSQL as the restricted runtime role
(tests/operations_pg_support.py). The sequential cases: tests/test_h17_finance_replay.py.

    One APPROVED approval-required payment / refund submitted N times at the same instant (a double tap, a client
    that retries while the first attempt is still running): it is performed ONCE and EVERY submission is answered
    with that one result. It used to answer one 201 and N−1 refusals (403 ``approval-invalid``): the single-use
    approval was demanded before the request's Idempotency-Key was looked at, and the submissions that lost the
    race for the approval never reached the key.

    How: the approval named by a request is locked before the key is looked up (core/financial_context.py), so a
    submission racing the one that is using the approval waits until it commits — and then finds the key.

Synthetic fixtures, a TEST-ONLY financial authority (not policy), cash only, nothing external.
"""
from __future__ import annotations

import os
import uuid

import pytest

from .finance_support import authority, build, place
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, rows, scalar, serving, together
from .operations_support import detail_code, ok
from .test_h17_finance_replay import APPROVAL_AUTHORITY
from .test_schema_postgis import _PG_URL

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

ROUNDS = max(3, int(os.environ.get("H16_ROUNDS", "20")) // 4)
N = 10


@pytest.fixture(scope="module")
def it():
    from PE.commerce.core.config import settings
    db = build_database("h17r")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0          # the race is the subject here; admission has its own suite
    try:
        with serving(db) as clients:
            db.w = build(clients(), "hp")
        yield db
    finally:
        settings.admission_max_inflight = previous
        drop_database(db)


def _send(client, who, shop, order_id, kind, body, *, key, approval=None):
    headers = {**auth(who), "Idempotency-Key": key}
    if approval:
        headers["X-PE-Approval-Id"] = approval
    return client.post(f"{API}/shops/{shop}/shop-orders/{order_id}/{kind}", json=body, headers=headers)


def _approved(client, w, order_id, kind, body, key) -> str:
    refused = _send(client, w["manager_a"], w["a"], order_id, kind, body, key=key)
    assert refused.status_code == 403 and detail_code(refused) == "approval-required", refused.text
    approval = refused.json()["detail"]["approval_id"]
    ok(client.post(f"{API}/shops/{w['a']}/approvals/{approval}/decide", json={"decision": "approve"},
                   headers=auth(w["owner"])))
    return approval


def _truth(it, order_id, key, approval) -> dict:
    """Read with the OWNER's rights: what is really in the database."""
    return {
        "records": [t for (t,) in rows(it, "SELECT record_type FROM financial_records WHERE shop_order_id = :o "
                                           "ORDER BY seq", o=order_id)],
        "receipts": scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order_id),
        "events": scalar(it, "SELECT count(*) FROM receipt_outbox o JOIN shop_receipts r ON r.id = o.receipt_id "
                             "WHERE r.shop_order_id = :o", o=order_id),
        "keys": scalar(it, "SELECT count(*) FROM idempotency_keys WHERE idem_key = :k", k=key),
        "approval": rows(it, "SELECT state, consumed_at IS NOT NULL FROM permission_approvals WHERE id = :i",
                         i=approval)[0],
        "performed": scalar(it, "SELECT count(*) FROM permission_decisions WHERE approval_id = :a "
                                "AND effect = 'performed'", a=approval),
    }


def _all_answer_the_one_result(results, label):
    bad = [(getattr(r, "status_code", None), getattr(r, "text", repr(r))[:200]) for r in results
           if getattr(r, "status_code", None) != 201]
    assert not bad, (label, sorted(str(getattr(r, "status_code", r)) for r in results), bad[:3])
    performed = [r for r in results if r.json()["replayed"] is False]
    assert len(performed) == 1, (label, [r.json()["replayed"] for r in results])
    assert {r.json()["record"]["id"] for r in results} == {performed[0].json()["record"]["id"]}, label
    return performed[0].json()


def test_h17_c1_one_approved_payment_submitted_many_times_at_once_is_performed_once_and_answered_every_time(it):
    w = it.w
    manager, shop = w["manager_a"], w["a"]
    with serving(it, pool_size=N + 4) as clients, authority(APPROVAL_AUTHORITY):
        setup = clients()
        thread_clients = [clients() for _ in range(N)]
        for round_no in range(ROUNDS):
            order = place(setup, w, customer=f"hp-pay-{round_no}-{uuid.uuid4().hex[:6]}")
            body, key = {"amount_cents": order["total_cents"]}, f"h17-conc-pay-{uuid.uuid4().hex}"
            approval = _approved(setup, w, order["id"], "payments/cash", body, key)
            results = together(N, lambda i: _send(thread_clients[i], manager, shop, order["id"], "payments/cash",
                                                  body, key=key, approval=approval))
            first = _all_answer_the_one_result(results, f"payment round {round_no}")
            assert {r.json()["receipt"]["id"] for r in results} == {first["receipt"]["id"]}
            assert _truth(it, order["id"], key, approval) == {
                "records": ["payment", "settlement"], "receipts": 1, "events": 1, "keys": 1,
                "approval": ("approved", True), "performed": 1}, round_no
            # … and the retry after all of them is answered too
            late = _send(setup, manager, shop, order["id"], "payments/cash", body, key=key, approval=approval)
            assert late.status_code == 201 and late.json()["replayed"] is True
            assert late.json()["record"]["id"] == first["record"]["id"]


def test_h17_c1_one_approved_refund_submitted_many_times_at_once_is_performed_once_and_answered_every_time(it):
    w = it.w
    manager, shop = w["manager_a"], w["a"]
    with serving(it, pool_size=N + 4) as clients, authority(APPROVAL_AUTHORITY):
        setup = clients()
        thread_clients = [clients() for _ in range(N)]
        for round_no in range(ROUNDS):
            order = place(setup, w, customer=f"hp-ref-{round_no}-{uuid.uuid4().hex[:6]}")
            pay_body, pay_key = {"amount_cents": order["total_cents"]}, f"h17-conc-rp-{uuid.uuid4().hex}"
            pay_approval = _approved(setup, w, order["id"], "payments/cash", pay_body, pay_key)
            paid = _send(setup, manager, shop, order["id"], "payments/cash", pay_body, key=pay_key,
                         approval=pay_approval)
            assert paid.status_code == 201, paid.text
            body = {"amount_cents": 400, "reason": "synthetic: one item returned"}
            key = f"h17-conc-ref-{uuid.uuid4().hex}"
            approval = _approved(setup, w, order["id"], "refunds", body, key)
            results = together(N, lambda i: _send(thread_clients[i], manager, shop, order["id"], "refunds", body,
                                                  key=key, approval=approval))
            _all_answer_the_one_result(results, f"refund round {round_no}")
            truth = _truth(it, order["id"], key, approval)
            assert truth["records"] == ["payment", "settlement", "refund"], (round_no, truth)
            assert (truth["keys"], truth["approval"], truth["performed"]) == (1, ("approved", True), 1), truth
            assert scalar(it, "SELECT sum(effect_cents) FROM financial_records WHERE shop_order_id = :o",
                          o=order["id"]) == order["total_cents"] - 400
