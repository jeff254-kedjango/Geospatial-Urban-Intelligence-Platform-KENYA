"""Hardening pass 2 (H17, 2026-12-23) — C1: an APPROVAL-REQUIRED financial write can be retried.

The defect. ``core/financial_context.py financially_authorised`` demanded the single-use approval (403
``approval-invalid`` once it is used) BEFORE the request's ``Idempotency-Key`` was looked at
(``services/financial_records.py``). So the retry of a request that had COMMITTED — its answer lost on the way, the
client repeating it unchanged: same key, same body, same approval — was refused instead of answered with the first
result; and the same retry without the approval header filed a NEW approval request for an operation already done.

What holds now (each pinned below, SQLite and PostgreSQL as the restricted runtime role):

  * the identical retry of a committed approval-required payment / refund / correction is answered 201 with the
    first record (``replayed: true``); nothing is written twice; the approval was used once; no approval request is
    filed by a retry;
  * the same key with ANOTHER body is 409 ``idempotency-key-reused`` (never the first answer, never a write);
  * the same key sent by ANOTHER person is not answered from the first person's key (the scope carries the actor and
    the shop): it takes the full authorisation;
  * a request whose key is NOT stored takes the full authorisation exactly as before: a used approval with a NEW key,
    or on another order, is still 403 ``approval-invalid``;
  * a replay still needs everything the replay of an ``allowed`` write needs: a person whose membership ended since
    gets the uniform 404, an authority withdrawn since gets 403;
  * a request admitted to be answered from its key can never WRITE (the guard of the service).

Everything is SYNTHETIC: a TEST-ONLY financial authority (tests/finance_support.py — not policy) under which a
Manager's cash payment, refund and correction need an in-app approval; cash only; nothing external is contacted.
The concurrent double submission is in tests/test_h17_finance_replay_postgres.py.
"""
import uuid

import pytest

from PE.commerce.core import financial_authority as fa
from PE.commerce.main import app
from PE.commerce.models.governance import PermissionDecision
from PE.commerce.services import financial_records

from .finance_support import CASH, REFUND, authority, build, financial, place
from .governance_support import API, auth
from .operations_support import detail_code, ok, ops_client

CORRECTION = "payments.correction.record"
NEEDS_APPROVAL = (CASH, REFUND, CORRECTION)
APPROVAL_AUTHORITY = {
    "note": "TEST-ONLY: a Manager's cash payment, refund and correction need an in-app approval — not policy",
    "manager": {**{k: "allowed" for k in sorted(fa.MANAGER_KEYS)}, **{k: "approval_required" for k in NEEDS_APPROVAL}},
    "delegable": sorted(k for k in fa.PAYMENT_ACTIONS if k not in NEEDS_APPROVAL),
}


@pytest.fixture
def client(db_session):
    yield ops_client(db_session)
    app.dependency_overrides.clear()


@pytest.fixture
def w(client):
    return build(client, "hr")


def _key(tag: str) -> str:
    return f"h17-{tag}-{uuid.uuid4().hex}"


def _send(client, who, shop, order_id, kind, body, *, key, approval=None):
    headers = {**auth(who), "Idempotency-Key": key}
    if approval:
        headers["X-PE-Approval-Id"] = approval
    return client.post(f"{API}/shops/{shop}/shop-orders/{order_id}/{kind}", json=body, headers=headers)


def _approve(client, w, refused) -> str:
    """The refused attempt filed the approval request; the Owner approves it in the app."""
    assert refused.status_code == 403 and detail_code(refused) == "approval-required", refused.text
    approval = refused.json()["detail"]["approval_id"]
    ok(client.post(f"{API}/shops/{w['a']}/approvals/{approval}/decide", json={"decision": "approve"},
                   headers=auth(w["owner"])))
    return approval


def _perform(client, w, order_id, kind, body, key, who=None) -> tuple[dict, str]:
    """The approval-required write, performed ONCE: refused → approved by the Owner → repeated with the approval."""
    who = who or w["manager_a"]
    approval = _approve(client, w, _send(client, who, w["a"], order_id, kind, body, key=key))
    first = _send(client, who, w["a"], order_id, kind, body, key=key, approval=approval)
    assert first.status_code == 201 and first.json()["replayed"] is False, first.text
    return first.json(), approval


def _paid(client, w, tag: str) -> tuple[dict, dict, str, str]:
    """(the order, the payment's answer, its key, its approval): a paid order."""
    order = place(client, w, customer=f"hr-{tag}-{uuid.uuid4().hex[:6]}")
    key = _key(f"pay-{tag}")
    first, approval = _perform(client, w, order["id"], "payments/cash", {"amount_cents": order["total_cents"]}, key)
    return order, first, key, approval


def _facts(client, db_session, w, order_id, approval) -> dict:
    """What is in the database about this order and this approval — read through the Owner's own routes."""
    chain = financial(client, w["owner"], w["a"], order_id)
    seen = ok(client.get(f"{API}/shops/{w['a']}/approvals/{approval}", headers=auth(w["owner"])))
    requests = ok(client.get(f"{API}/shops/{w['a']}/approvals", headers=auth(w["owner"])))["approvals"]
    performed = db_session.query(PermissionDecision).filter_by(approval_id=approval, effect="performed").count()
    db_session.rollback()
    receipts = ok(client.get(f"{API}/shops/{w['a']}/shop-receipts", params={"limit": 100},
                             headers=auth(w["owner"])))["items"]
    return {"records": [(r["seq"], r["record_type"], r["id"]) for r in chain["records"]],
            "state": chain["financial_state"], "net": chain["totals"]["net_cents"],
            "chain_verified": chain["chain_verified"], "approval": (seen["state"], seen["consumed_at"] is not None),
            "approval_requests": len(requests), "performed_decisions": performed,
            "receipts_of_order": sum(1 for r in receipts if r["shop_order_id"] == order_id)}


# ----------------------------- the retry of a committed request is answered, not refused -----------------------------

def test_h17_c1_the_retry_of_a_committed_approval_required_payment_answers_the_first_result(client, w, db_session):
    with authority(APPROVAL_AUTHORITY):
        order, first, key, approval = _paid(client, w, "retry")
        body = {"amount_cents": order["total_cents"]}
        before = _facts(client, db_session, w, order["id"], approval)
        assert [t for _s, t, _i in before["records"]] == ["payment", "settlement"] and before["receipts_of_order"] == 1
        assert before["approval"] == ("used", True) and before["performed_decisions"] == 1
        # the answer was lost; the client repeats the request UNCHANGED — same key, same body, same approval
        for _ in range(3):
            again = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key,
                          approval=approval)
            assert again.status_code == 201, (again.status_code, again.text)
            out = again.json()
            assert out["replayed"] is True and out["record"] == first["record"]
            assert out["settlement"]["id"] == first["settlement"]["id"]
            assert out["receipt"]["id"] == first["receipt"]["id"]
            assert out["receipt"]["receipt_hash"] == first["receipt"]["receipt_hash"]
        # nothing was written by the retries: one payment, one settlement, one receipt, the approval used ONCE, one
        # performed decision, and no new approval request
        assert _facts(client, db_session, w, order["id"], approval) == before


@pytest.mark.parametrize("kind,body", [
    ("refunds", {"amount_cents": 700, "reason": "synthetic: damaged item returned"}),
    ("corrections", {"amount_cents": 300, "direction": "decrease", "reason": "synthetic: recorded 3.00 too much"}),
])
def test_h17_c1_the_retry_of_a_committed_approval_required_refund_or_correction_answers_the_first_result(
        client, w, db_session, kind, body):
    with authority(APPROVAL_AUTHORITY):
        order, paid, _k, _a = _paid(client, w, kind)
        if kind == "corrections":
            body = {**body, "original_record_id": paid["record"]["id"]}
        key = _key(kind)
        first, approval = _perform(client, w, order["id"], kind, body, key)
        assert first["record"]["original_record_id"] == paid["record"]["id"]
        before = _facts(client, db_session, w, order["id"], approval)
        assert len(before["records"]) == 3 and before["net"] == order["total_cents"] - body["amount_cents"]
        for _ in range(3):
            again = _send(client, w["manager_a"], w["a"], order["id"], kind, body, key=key, approval=approval)
            assert again.status_code == 201, (again.status_code, again.text)
            assert again.json()["replayed"] is True and again.json()["record"] == first["record"]
        after = _facts(client, db_session, w, order["id"], approval)
        assert after == before and after["approval"] == ("used", True) and after["performed_decisions"] == 1
        assert after["chain_verified"] is True


def test_h17_c1_a_retry_that_does_not_name_the_approval_is_answered_too_and_files_no_request(client, w, db_session):
    """The approval admitted the action ONCE; a replay performs nothing, so it needs no second approval — and it no
    longer files a request to approve an operation that is already done (what the refused retry used to do)."""
    with authority(APPROVAL_AUTHORITY):
        order, first, key, approval = _paid(client, w, "bare")
        before = _facts(client, db_session, w, order["id"], approval)
        bare = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash",
                     {"amount_cents": order["total_cents"]}, key=key)
        assert bare.status_code == 201, (bare.status_code, bare.text)
        assert bare.json()["replayed"] is True and bare.json()["record"] == first["record"]
        assert _facts(client, db_session, w, order["id"], approval) == before


# ----------------------------- what a stored key does NOT answer -----------------------------

def test_h17_c1_the_same_key_with_another_body_is_a_conflict_never_the_first_answer(client, w, db_session):
    with authority(APPROVAL_AUTHORITY):
        order, paid, pay_key, pay_approval = _paid(client, w, "reuse")
        refund = {"amount_cents": 500, "reason": "synthetic: first refund"}
        key = _key("reuse-refund")
        _first, approval = _perform(client, w, order["id"], "refunds", refund, key)
        before = _facts(client, db_session, w, order["id"], approval)
        # another amount, another reason — with the used approval, and without one
        for other in ({**refund, "amount_cents": 501}, {**refund, "reason": "synthetic: another reason"}):
            for named in (approval, None):
                r = _send(client, w["manager_a"], w["a"], order["id"], "refunds", other, key=key, approval=named)
                assert r.status_code == 409 and detail_code(r) == "idempotency-key-reused", (r.status_code, r.text)
        # the payment's key, another amount
        r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash",
                  {"amount_cents": order["total_cents"] + 1}, key=pay_key, approval=pay_approval)
        assert r.status_code == 409 and detail_code(r) == "idempotency-key-reused", (r.status_code, r.text)
        # nothing written, no approval request filed for the conflicting requests
        assert _facts(client, db_session, w, order["id"], approval) == before
        # the key of one KIND of record is not the key of another (the scope names the kind): the refund's key on the
        # payment route is not stored there — it takes the full authorisation
        r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash",
                  {"amount_cents": order["total_cents"]}, key=key, approval=approval)
        assert r.status_code == 403 and detail_code(r) == "approval-invalid", (r.status_code, r.text)
        assert _facts(client, db_session, w, order["id"], approval)["records"] == before["records"]


def test_h17_c1_another_person_is_never_answered_from_the_first_persons_key(client, w, db_session):
    with authority(APPROVAL_AUTHORITY):
        order, first, key, approval = _paid(client, w, "other")
        body = {"amount_cents": order["total_cents"]}
        before = _facts(client, db_session, w, order["id"], approval)
        # another Manager of the same shop, the first Manager's key, body and approval: the full authorisation — the
        # approval is not theirs
        r = _send(client, w["manager"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert r.status_code == 403 and detail_code(r) == "approval-invalid", (r.status_code, r.text)
        # … and without it: its OWN approval request is filed (the action still needs one)
        r = _send(client, w["manager"], w["a"], order["id"], "payments/cash", body, key=key)
        assert r.status_code == 403 and detail_code(r) == "approval-required", (r.status_code, r.text)
        assert r.json()["detail"]["approval_id"] != approval
        # a Staff member without a delegation, a Manager of another branch, a stranger
        r = _send(client, w["cashier"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert r.status_code == 403 and detail_code(r) == "delegation-required", (r.status_code, r.text)
        for who in (w["manager_b"], w["outsider"]):
            r = _send(client, who, w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
            assert r.status_code == 404 and detail_code(r) == "not-found", (who, r.status_code, r.text)
        after = _facts(client, db_session, w, order["id"], approval)
        assert after["records"] == before["records"] and after["approval"] == before["approval"]
        assert after["performed_decisions"] == 1 and after["receipts_of_order"] == 1
        assert after["approval_requests"] == before["approval_requests"] + 1      # the other Manager's own request
        # the first person is still answered
        again = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert again.status_code == 201 and again.json()["record"] == first["record"]


def test_h17_c1_a_used_approval_with_a_new_key_or_on_another_order_is_still_refused(client, w, db_session):
    """A request whose key is NOT stored takes the full authorisation, exactly as before."""
    with authority(APPROVAL_AUTHORITY):
        order, _first, _key_used, approval = _paid(client, w, "newkey")
        second = place(client, w, customer=f"hr-second-{uuid.uuid4().hex[:6]}")
        before = _facts(client, db_session, w, order["id"], approval)
        # the same request under a NEW key: not a retry — the approval is used
        r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash",
                  {"amount_cents": order["total_cents"]}, key=_key("new"), approval=approval)
        assert r.status_code == 403 and detail_code(r) == "approval-invalid", (r.status_code, r.text)
        # the used approval on an order that was never paid, under a new key
        r = _send(client, w["manager_a"], w["a"], second["id"], "payments/cash",
                  {"amount_cents": second["total_cents"]}, key=_key("second"), approval=approval)
        assert r.status_code == 403 and detail_code(r) == "approval-invalid", (r.status_code, r.text)
        # an approval that was never approved, and one that does not exist
        pending = _send(client, w["manager_a"], w["a"], second["id"], "payments/cash",
                        {"amount_cents": second["total_cents"]}, key=_key("pending"))
        assert detail_code(pending) == "approval-required"
        for named in (pending.json()["detail"]["approval_id"], "no-such-approval"):
            r = _send(client, w["manager_a"], w["a"], second["id"], "payments/cash",
                      {"amount_cents": second["total_cents"]}, key=_key("unapproved"), approval=named)
            assert r.status_code == 403 and detail_code(r) == "approval-invalid", (named, r.status_code, r.text)
        assert financial(client, w["owner"], w["a"], second["id"])["records"] == []
        after = _facts(client, db_session, w, order["id"], approval)
        assert after["records"] == before["records"] and after["approval"] == ("used", True)
        assert after["performed_decisions"] == 1


def test_h17_c1_a_replay_still_needs_the_standing_the_first_request_needed(client, w, db_session):
    """Consistent with the replay of an ``allowed`` write: the person and the authority are judged NOW, before any
    key is read. A membership ended since: the uniform 404. The authority withdrawn since: 403."""
    with authority(APPROVAL_AUTHORITY):
        order, first, key, approval = _paid(client, w, "standing")
        body = {"amount_cents": order["total_cents"]}
        again = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert again.status_code == 201 and again.json()["record"] == first["record"]
    # the Owner's authority is withdrawn (default deny again): nobody holds a financial write — nor a replay
    r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
    assert r.status_code == 403 and detail_code(r) == "permission-denied", (r.status_code, r.text)
    with authority(APPROVAL_AUTHORITY):
        again = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert again.status_code == 201 and again.json()["replayed"] is True
        # the Manager is removed from the business: the uniform 404, with the key, the body and the approval it used
        members = ok(client.get(f"{API}/businesses/{w['business_id']}/members", headers=auth(w["owner"])))["members"]
        membership = next(m["membership_id"] for m in members if m["user_uuid"] == w["manager_a"])
        ok(client.post(f"{API}/businesses/{w['business_id']}/members/{membership}/revoke",
                       json={"reason": "synthetic: left the business"}, headers=auth(w["owner"])))
        r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert r.status_code == 404 and detail_code(r) == "not-found", (r.status_code, r.text)
        r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key)
        assert r.status_code == 404 and detail_code(r) == "not-found", (r.status_code, r.text)
        chain = financial(client, w["owner"], w["a"], order["id"])
        assert [r["record_type"] for r in chain["records"]] == ["payment", "settlement"]


def test_h17_c1_a_request_admitted_to_be_answered_from_its_key_can_never_write(client, w, db_session, monkeypatch):
    """The admission and the service read the same key; were they ever to disagree (the key seen by the engine and
    gone when the service looks), the request must not write under an approval nobody examined. Simulated: the
    engine's probe answers "stored" for a key that is not."""
    with authority(APPROVAL_AUTHORITY):
        order = place(client, w, customer=f"hr-guard-{uuid.uuid4().hex[:6]}")
        body = {"amount_cents": order["total_cents"]}
        key = _key("guard")
        approval = _approve(client, w, _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body,
                                             key=key))
        monkeypatch.setattr(financial_records, "stored_request", lambda *_a, **_k: True)
        for named in (None, approval, "no-such-approval"):
            r = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=named)
            assert r.status_code == 409 and detail_code(r) == "order-changed", (named, r.status_code, r.text)
        r = _send(client, w["manager_a"], w["a"], order["id"], "refunds",
                  {"amount_cents": 1, "reason": "synthetic: never admitted"}, key=_key("guard-refund"))
        assert r.status_code == 409 and detail_code(r) == "order-changed", (r.status_code, r.text)
        monkeypatch.undo()
        # nothing was written and the approval is still unused …
        assert financial(client, w["owner"], w["a"], order["id"])["records"] == []
        seen = ok(client.get(f"{API}/shops/{w['a']}/approvals/{approval}", headers=auth(w["owner"])))
        assert seen["state"] == "approved" and seen["consumed_at"] is None
        # … and the real request, with the real probe, performs once
        done = _send(client, w["manager_a"], w["a"], order["id"], "payments/cash", body, key=key, approval=approval)
        assert done.status_code == 201 and done.json()["replayed"] is False, done.text
        facts = _facts(client, db_session, w, order["id"], approval)
        assert facts["approval"] == ("used", True) and facts["performed_decisions"] == 1
        assert [t for _s, t, _i in facts["records"]] == ["payment", "settlement"]
