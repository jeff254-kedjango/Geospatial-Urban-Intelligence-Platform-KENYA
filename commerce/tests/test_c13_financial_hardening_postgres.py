"""M13 hardening H13.13 / AC-13H-15 (2026-12-20) — the elements of "financial authority holds on disposable PostgreSQL"
that no executed test established yet. (Every other element is mapped to its existing test in
docs/commerce/receipts-and-notifications.md §9.)

  concurrent approval     an Owner approving and a Manager rejecting ONE approval request at the same instant: one
                          decision is recorded, attributed to whoever won; the other is told it is no longer pending
  concurrent submission   payments of one order by two writers (a Manager and a delegated Staff member) under
                          DIFFERENT idempotency keys at the same instant: one sale, one receipt, one event
  duplicate protection    concurrent refunds never take the net below zero; a concurrent reversal and refund make
                          exactly one valid transition; a concurrent double revocation revokes once
  valid state transitions the DATABASE holds the financial state a record moves its order to (direct SQL as
                          ``commerce_app``, a Manager under a TEST-ONLY authority): a payment only to ``paid``, after it
                          only the one settlement, refunds / corrections to the state their net says, a reversed order
                          never moved again
  tenant isolation        another business's Owner and Manager reach no financial row of this business by direct SQL
                          and cannot revoke its delegation or rewrite its rows
  attributable audit      every financial write and refusal through the API leaves an attribution row naming the person,
                          role, permission, effect and the correlation id its records carry; a Staff member's names the
                          delegation it used

DISPOSABLE PostgreSQL only (COMMERCE_TEST_PG_URL), provisioned with the PRODUCTION role model
(tests/operations_pg_support.py), the real application served as ``commerce_app`` with database-verified principals.
The financial authority is the TEST-ONLY synthetic Owner decision of tests/finance_support.py, recorded under a
synthetic Owner key registered in this disposable database only — not policy. Synthetic fixtures; cash only; nothing
external is contacted. No guard, policy or expected outcome of an existing test is changed.
"""
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.models.finance import FinancialRecord
from PE.commerce.services import financial_records

from .finance_support import CASH, REFUND, REVERSAL, authority, build, delegate, place
from .governance_support import API, auth
from .operations_pg_support import build_database, drop_database, establish, rows, scalar, serving, together
from .test_financial_authority_postgres import INSERT, RLS, _accepted, _record, _refused, _settlement
from .test_schema_postgis import _PG_URL

pytestmark = pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")

APPROVAL_AUTHORITY = {"note": "TEST-ONLY: a Manager's cash payment needs an in-app approval — not policy",
                      "manager": {**{k: "allowed" for k in sorted(fa.MANAGER_KEYS)}, CASH: "approval_required"},
                      "delegable": sorted(k for k in fa.PAYMENT_ACTIONS if k != CASH)}
TRANSITION = "the state a record moves its order to"


def _say(line: str) -> None:
    print(f"[C13-FIN] {line}")


@pytest.fixture(scope="module")
def it():
    db = build_database("c13fin")
    try:
        with serving(db) as make_client:
            client = make_client()
            db.w = build(client, "fh")
            db.w2 = build(client, "fi")                    # a SECOND business
        yield db
    finally:
        drop_database(db)


def _order(client, w, tag):
    return place(client, w, customer=f"fh-{tag}-{uuid.uuid4().hex[:6]}")


def _pay(client, who, shop, order, *, key=None, approval=None, correlation=None):
    headers = {**auth(who), "Idempotency-Key": key or ("c13-" + uuid.uuid4().hex)}
    if approval:
        headers["X-PE-Approval-Id"] = approval
    if correlation:
        headers["X-Correlation-Id"] = correlation
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/payments/cash",
                       json={"amount_cents": order["total_cents"]}, headers=headers)


def _post(client, who, shop, order, kind, body, *, key=None, correlation=None):
    headers = {**auth(who), "Idempotency-Key": key or ("c13-" + uuid.uuid4().hex)}
    if correlation:
        headers["X-Correlation-Id"] = correlation
    return client.post(f"{API}/shops/{shop}/shop-orders/{order['id']}/{kind}", json=body, headers=headers)


def _code(r) -> str:
    detail = r.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else str(detail)


def _sale(it, order_id) -> tuple:
    """(financial records, receipts, outbox events) of an order — the owner's reading."""
    return (scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM shop_receipts WHERE shop_order_id = :o", o=order_id),
            scalar(it, "SELECT count(*) FROM receipt_outbox x JOIN shop_receipts r ON r.id = x.receipt_id "
                       "WHERE r.shop_order_id = :o", o=order_id))


def _chain_state(it, order_id) -> tuple:
    """(verified, reconciles, state, net) of the order's chain — read with the owner's rights."""
    with Session(bind=it.engine("owner")) as db:
        chain = financial_records.chain(db, order_id)
        return (financial_records.verify_chain(chain), financial_records.totals(chain)["reconciles"],
                financial_records.state_of(chain), sum(int(r.effect_cents) for r in chain))


def _as(it, principal):
    conn = it.engine("commerce_app").connect()
    conn.begin()
    establish(it, conn, principal)
    return conn


# ===================================== concurrent approval =====================================

def test_a_concurrent_approve_and_reject_of_one_request_is_decided_once(it):
    w = it.w
    deciders = ((w["owner"], "approve"), (w["manager"], "reject"))
    with serving(it, pool_size=6) as make_client, authority(APPROVAL_AUTHORITY):
        for round_ in range(3):
            client = make_client()
            order = _order(client, w, f"appr-{round_}")
            r = _pay(client, w["manager_a"], w["a"], order)
            assert r.status_code == 403 and _code(r) == "approval-required", r.text
            approval = r.json()["detail"]["approval_id"]
            out = together(2, lambda i: make_client().post(
                f"{API}/shops/{w['a']}/approvals/{approval}/decide", json={"decision": deciders[i][1]},
                headers=auth(deciders[i][0])))
            assert not any(isinstance(x, Exception) for x in out), out
            assert sorted(x.status_code for x in out) == [200, 409], [x.text for x in out]
            winner = next(i for i, x in enumerate(out) if x.status_code == 200)
            assert _code(out[1 - winner]) == "approval-not-pending", out[1 - winner].text
            state, decided_by = rows(it, "SELECT state, decided_by FROM permission_approvals WHERE id = :i",
                                     i=approval)[0]
            assert (state, decided_by) == ({"approve": "approved", "reject": "rejected"}[deciders[winner][1]],
                                           deciders[winner][0])
            assert _sale(it, order["id"]) == (0, 0, 0)                     # nothing paid by the decision itself
            _say(f"approval round {round_}: {deciders[winner][1]} by {deciders[winner][0]} won; the other 409 "
                 f"approval-not-pending; state={state}")


# ===================================== concurrent submission =====================================

def test_concurrent_payments_by_two_writers_under_different_keys_make_one_sale(it):
    w = it.w
    n = 6
    with serving(it, pool_size=n + 2) as make_client, authority():
        client = make_client()
        delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH])
        for round_ in range(2):
            order = _order(client, w, f"two-writers-{round_}")
            writers = [w["manager_a"] if i % 2 == 0 else w["cashier"] for i in range(n)]
            out = together(n, lambda i: _pay(make_client(), writers[i], w["a"], order))
            assert not any(isinstance(x, Exception) for x in out), out
            won = [r for r in out if r.status_code == 201]
            assert len(won) == 1, [(r.status_code, r.text) for r in out]
            assert won[0].json()["replayed"] is False
            for r in out:
                if r is not won[0]:
                    assert r.status_code == 409 and _code(r) in ("already-paid", "order-changed"), r.text
            assert _sale(it, order["id"]) == (2, 1, 1)
            assert _chain_state(it, order["id"])[:3] == (True, True, "settled")
            _say(f"round {round_}: {n} concurrent payments (Manager + delegated Staff, {n} keys): 1 sale, "
                 f"{n - 1} × 409 {sorted({_code(r) for r in out if r.status_code == 409})}")


# ===================================== duplicate protection under concurrency =====================================

def test_concurrent_refunds_never_take_the_net_below_zero(it):
    w = it.w
    n = 5
    with serving(it, pool_size=n + 2) as make_client, authority():
        client = make_client()
        order = _order(client, w, "refunds")
        assert _pay(client, w["manager_a"], w["a"], order).status_code == 201
        total = order["total_cents"]
        part = total // 2 - 1                                 # two fit, a third does not
        out = together(n, lambda i: _post(make_client(), w["manager_a"], w["a"], order, "refunds",
                                          {"amount_cents": part, "reason": f"synthetic refund {i}"}))
    assert not any(isinstance(x, Exception) for x in out), out
    codes = sorted(r.status_code for r in out)
    assert codes == [201, 201] + [409] * (n - 2), [(r.status_code, r.text) for r in out]
    assert {_code(r) for r in out if r.status_code == 409} <= {"exceeds-net", "order-changed"}
    verified, reconciles, state, net = _chain_state(it, order["id"])
    assert (verified, reconciles, state, net) == (True, True, "partially_refunded", total - 2 * part)
    _say(f"{n} concurrent refunds of {part} on {total}: 2 performed, {n - 2} refused; net {net}, state {state}")


def test_a_concurrent_reversal_and_refund_make_exactly_one_valid_transition(it):
    w = it.w
    seen = set()
    with serving(it, pool_size=4) as make_client, authority():
        for round_ in range(4):
            client = make_client()
            order = _order(client, w, f"rev-ref-{round_}")
            assert _pay(client, w["manager_a"], w["a"], order).status_code == 201
            calls = (("reversals", {"reason": "synthetic reversal"}),
                     ("refunds", {"amount_cents": 100, "reason": "synthetic refund"}))
            out = together(2, lambda i: _post(make_client(), w["manager_a"], w["a"], order, *calls[i]))
            assert not any(isinstance(x, Exception) for x in out), out
            assert sorted(r.status_code for r in out) == [201, 409], [r.text for r in out]
            winner = calls[next(i for i, r in enumerate(out) if r.status_code == 201)][0]
            loser = next(r for r in out if r.status_code == 409)
            verified, reconciles, state, net = _chain_state(it, order["id"])
            assert verified and reconciles
            if winner == "reversals":
                assert (state, net) == ("reversed", 0) and _code(loser) in ("exceeds-net", "order-changed")
            else:
                assert (state, net) == ("partially_refunded", order["total_cents"] - 100)
                assert _code(loser) in ("reversal-needs-untouched-payment", "order-changed")
            assert _sale(it, order["id"])[0] == 3
            seen.add(winner)
    _say(f"reversal vs refund at once, 4 rounds: one transition each time (winners {sorted(seen)})")


def test_a_concurrent_double_revocation_revokes_once(it):
    w = it.w
    with serving(it, pool_size=4) as make_client, authority():
        for round_ in range(3):
            grant = delegate(make_client(), w["manager_a"], w["a"], w["cashier"], [CASH]).json()
            revokers = (w["owner"], w["manager_a"])
            out = together(2, lambda i: make_client().post(
                f"{API}/shops/{w['a']}/financial-delegations/{grant['id']}/revoke",
                json={"reason": f"synthetic end of duty {i}"}, headers=auth(revokers[i])))
            assert not any(isinstance(x, Exception) for x in out), out
            assert sorted(r.status_code for r in out) == [200, 409], [r.text for r in out]
            assert _code(next(r for r in out if r.status_code == 409)) == "delegation-already-revoked"
            winner = revokers[next(i for i, r in enumerate(out) if r.status_code == 200)]
            assert rows(it, "SELECT revoked_by FROM financial_delegation_revocations WHERE delegation_id = :d",
                        d=grant["id"]) == [(winner,)]
    _say("owner and manager revoke one delegation at once, 3 rounds: one revocation, one 409 each time")


# ===================================== valid state transitions, held by the database =====================================

def _with(values: dict, **over) -> dict:
    """``values`` with ``over`` applied and its row_hash recomputed — so only the change itself can be refused."""
    out = {k: v for k, v in {**values, **over}.items() if k != "row_hash"}
    out["row_hash"] = financial_records.row_hash(FinancialRecord(**out))
    return out


def _take_back(record_type, amount, state_after, payment, **over):
    return dict(record_type=record_type, method=None, original_record_id=payment["id"],
                payment_record_id=payment["id"], permission={"refund": REFUND, "reversal": REVERSAL,
                                                             "correction": "payments.correction.record",
                                                             "adjustment": "payments.adjustment.record"}[record_type],
                reason="synthetic direct", amount_cents=amount, effect_cents=-amount, state_after=state_after, **over)


def test_the_database_holds_every_record_to_its_valid_state_transition(it):
    w = it.w
    with serving(it) as make_client:
        client = make_client()
        first, second = _order(client, w, "state-1"), _order(client, w, "state-2")
    total = first["total_cents"]
    m = w["manager_a"]
    with serving(it), authority():
        c = _as(it, m)
        try:
            # 1. a payment moves the order from none to paid — nothing else
            for forged in ("settled", "refunded", "reversed", "partially_refunded", "none"):
                _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, first, actor=m, state_after=forged))
            payment = _record(c, it, first, actor=m)
            _accepted(c, INSERT, **payment)
            # 2. after the payment, only its settlement, and only to settled
            _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, first, actor=m,
                                                             **_take_back("refund", 100, "partially_refunded", payment)))
            _refused(c, INSERT, (RLS, TRANSITION), **_with(_settlement(c, it, first, payment), state_after="refunded"))
            _refused(c, INSERT, (RLS, TRANSITION), **_with(_settlement(c, it, first, payment), state_after="paid"))
            _accepted(c, INSERT, **_settlement(c, it, first, payment))
            # 3. a second settlement of a settled order
            _refused(c, INSERT, (RLS, TRANSITION), **_settlement(c, it, first, payment))
            # 4. a refund moves to the state its net says (partially_refunded), not to a state it names
            for forged in ("settled", "refunded", "reversed", "paid"):
                _refused(c, INSERT, (RLS, TRANSITION),
                         **_record(c, it, first, actor=m, **_take_back("refund", 100, forged, payment)))
            _accepted(c, INSERT, **_record(c, it, first, actor=m,
                                           **_take_back("refund", 100, "partially_refunded", payment)))
            # 5. a correction that does not move the net keeps the state; one that restores it fully says settled
            _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, first, actor=m, **(
                _take_back("correction", 0, "refunded", payment) | {"effect_cents": 0})))
            _accepted(c, INSERT, **_record(c, it, first, actor=m, **(
                _take_back("correction", 0, "partially_refunded", payment) | {"effect_cents": 0})))
            _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, first, actor=m, **(
                _take_back("correction", 100, "partially_refunded", payment) | {"effect_cents": 100})))
            _accepted(c, INSERT, **_record(c, it, first, actor=m, **(
                _take_back("correction", 100, "settled", payment) | {"effect_cents": 100})))
            # 6. the full refund says refunded
            _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, first, actor=m,
                                                             **_take_back("refund", total, "partially_refunded",
                                                                          payment)))
            _accepted(c, INSERT, **_record(c, it, first, actor=m, **_take_back("refund", total, "refunded", payment)))
            with Session(bind=c) as db:
                chain = financial_records.chain(db, first["id"])
                assert financial_records.verify_chain(chain) and financial_records.state_of(chain) == "refunded"
            # 7. a reversal moves an untouched settled order to reversed; a reversed order is never moved again
            p2 = _record(c, it, second, actor=m)
            _accepted(c, INSERT, **p2)
            _accepted(c, INSERT, **_settlement(c, it, second, p2))
            _refused(c, INSERT, (RLS, TRANSITION),
                     **_record(c, it, second, actor=m, **_take_back("reversal", total, "refunded", p2)))
            _accepted(c, INSERT, **_record(c, it, second, actor=m, **_take_back("reversal", total, "reversed", p2)))
            for over in ({"effect_cents": total, "amount_cents": total, "state_after": "settled"},     # un-reverse
                         {"effect_cents": 100, "amount_cents": 100, "state_after": "partially_refunded"},
                         {"effect_cents": 0, "amount_cents": 0, "state_after": "settled"}):
                _refused(c, INSERT, (RLS, TRANSITION), **_record(c, it, second, actor=m, **(
                    _take_back("correction", 0, "reversed", p2) | over)))
            # a correction of a recorded fact (no money moves) on a reversed order stays reversed
            _accepted(c, INSERT, **_record(c, it, second, actor=m, **(
                _take_back("correction", 0, "reversed", p2) | {"effect_cents": 0})))
            with Session(bind=c) as db:
                chain = financial_records.chain(db, second["id"])
                assert financial_records.verify_chain(chain) and financial_records.state_of(chain) == "reversed"
        finally:
            c.rollback(); c.close()
    assert scalar(it, "SELECT count(*) FROM financial_records WHERE shop_order_id IN (:a, :b)",
                  a=first["id"], b=second["id"]) == 0
    _say("state transitions: forged payment / settlement / refund / correction / reversal states, a second settlement, "
         "a refund before settlement and moving a reversed order: refused by the database; valid ones accepted")


def test_the_application_writes_only_transitions_the_database_admits(it):
    """The application's own writes (payment → settlement, refund, correction, full refund; reversal; a correction of
    a reversed order) all pass the stricter database guard — the guard refuses only what the application never
    writes."""
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        order, other = _order(client, w, "app-1"), _order(client, w, "app-2")
        total = order["total_cents"]
        r = _pay(client, w["manager_a"], w["a"], order)
        assert r.status_code == 201, r.text
        payment_id = r.json()["record"]["id"]
        for kind, body, state in (
                ("refunds", {"amount_cents": 300, "reason": "synthetic refund"}, "partially_refunded"),
                ("corrections", {"original_record_id": payment_id, "amount_cents": 0, "reason": "synthetic fact"},
                 "partially_refunded"),
                ("corrections", {"original_record_id": payment_id, "amount_cents": 300, "direction": "increase",
                                 "reason": "synthetic undo"}, "settled"),
                ("adjustments", {"amount_cents": 200, "direction": "decrease", "reason": "synthetic adjust"},
                 "partially_refunded"),
                ("refunds", {"amount_cents": total - 200, "reason": "synthetic rest"}, "refunded")):
            r = _post(client, w["manager_a"], w["a"], order, kind, body)
            assert r.status_code == 201, (kind, r.text)
            assert _chain_state(it, order["id"])[2] == state, kind
        r = _pay(client, w["manager_a"], w["a"], other)
        assert r.status_code == 201, r.text
        other_payment = r.json()["record"]["id"]
        assert _post(client, w["manager_a"], w["a"], other, "reversals", {"reason": "synthetic"}).status_code == 201
        r = _post(client, w["manager_a"], w["a"], other, "corrections",
                  {"original_record_id": other_payment, "amount_cents": 0, "reason": "synthetic fact"})
        assert r.status_code == 201, r.text
        r = _post(client, w["manager_a"], w["a"], other, "corrections",
                  {"original_record_id": other_payment, "amount_cents": 100, "direction": "increase",
                   "reason": "synthetic un-reverse"})
        assert r.status_code == 409 and _code(r) == "reversed", r.text
    assert _chain_state(it, order["id"]) == (True, True, "refunded", 0)
    assert _chain_state(it, other["id"]) == (True, True, "reversed", 0)
    _say("application writes (payment, refund, corrections, adjustment, full refund; reversal + fact correction): "
         "all admitted by the database guard")


# ===================================== tenant isolation by direct SQL =====================================

def test_another_business_reaches_and_changes_nothing_of_this_business_by_direct_sql(it):
    w, w2 = it.w, it.w2
    with serving(it) as make_client, authority():
        client = make_client()
        order = _order(client, w, "iso")
        assert _pay(client, w["manager_a"], w["a"], order).status_code == 201
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH]).json()
    tables = ("financial_records", "financial_delegations", "financial_delegation_revocations", "shop_receipts",
              "receipt_outbox")
    truth = {t: scalar(it, f"SELECT count(*) FROM {t} WHERE business_id = :b" if t not in ("receipt_outbox",) else
                       f"SELECT count(*) FROM {t} x JOIN shop_receipts r ON r.id = x.receipt_id "
                       f"WHERE r.business_id = :b", b=w["business_id"]) for t in tables}
    assert truth["financial_records"] >= 2 and truth["financial_delegations"] >= 1 and truth["shop_receipts"] >= 1
    for who in (w2["owner"], w2["manager"], w2["manager_a"], w2["cashier"]):
        c = _as(it, who)
        try:
            seen = {t: c.execute(text(f"SELECT count(*) FROM {t} WHERE business_id = :b" if t != "receipt_outbox" else
                                      f"SELECT count(*) FROM {t} WHERE receipt_id IN (SELECT id FROM shop_receipts "
                                      f"WHERE business_id = :b)"), {"b": w["business_id"]}).scalar() for t in tables}
            assert seen == {t: 0 for t in tables}, (who, seen)
            assert c.execute(text("SELECT count(*) FROM commerce_shop_order_financial_states WHERE shop_order_id = :o"),
                             {"o": order["id"]}).scalar() == 0
            for sql in ("UPDATE financial_records SET reason = 'x' WHERE business_id = :b",
                        "DELETE FROM financial_records WHERE business_id = :b",
                        "UPDATE financial_delegations SET reason = 'x' WHERE business_id = :b",
                        "DELETE FROM shop_receipts WHERE business_id = :b"):
                try:
                    with c.begin_nested():
                        n = c.execute(text(sql), {"b": w["business_id"]}).rowcount
                except Exception:                     # noqa: BLE001 - refused by grant or trigger: the outcome wanted
                    n = 0
                assert n == 0, (who, sql)
            _refused(c, "INSERT INTO financial_delegation_revocations (id, delegation_id, business_id, shop_id, "
                        "revoked_by, revoked_role, reason) VALUES (:id, :d, :b, :s, :by, 'owner', 'synthetic x')",
                     (RLS, "not the Owner", "names a delegation of the shop", "attributed to the verified person"),
                     id=str(uuid.uuid4()), d=grant["id"], b=w["business_id"], s=w["a"], by=who)
        finally:
            c.rollback(); c.close()
    assert rows(it, "SELECT count(*) FROM financial_delegation_revocations WHERE delegation_id = :d",
                d=grant["id"]) == [(0,)]
    after = {t: scalar(it, f"SELECT count(*) FROM {t} WHERE business_id = :b" if t not in ("receipt_outbox",) else
                       f"SELECT count(*) FROM {t} x JOIN shop_receipts r ON r.id = x.receipt_id "
                       f"WHERE r.business_id = :b", b=w["business_id"]) for t in tables}
    assert after == truth
    _say("another business's Owner / Managers / Staff: 0 rows of 5 financial tables and the state view; "
         "UPDATE / DELETE reach nothing; a revocation of this business's delegation refused")


# ===================================== attributable audit =====================================

def test_every_financial_write_and_refusal_is_attributed_with_its_correlation(it):
    w = it.w
    with serving(it) as make_client, authority():
        client = make_client()
        grant = delegate(client, w["manager_a"], w["a"], w["cashier"], [CASH, REFUND]).json()
        by_manager, by_staff = _order(client, w, "att-m"), _order(client, w, "att-s")
        cm, cs, cr = ("c13-att-m-" + uuid.uuid4().hex[:8], "c13-att-s-" + uuid.uuid4().hex[:8],
                      "c13-att-r-" + uuid.uuid4().hex[:8])
        assert _pay(client, w["manager_a"], w["a"], by_manager, correlation=cm).status_code == 201
        assert _pay(client, w["cashier"], w["a"], by_staff, correlation=cs).status_code == 201
        assert _post(client, w["cashier"], w["a"], by_staff, "refunds",
                     {"amount_cents": 100, "reason": "synthetic refund"}, correlation=cr).status_code == 201
        refused = _pay(client, w["staff_a"], w["a"], _order(client, w, "att-x"))       # no delegation
        assert refused.status_code == 403, refused.text
        revoked = client.post(f"{API}/shops/{w['a']}/financial-delegations/{grant['id']}/revoke",
                              json={"reason": "synthetic end of duty"}, headers=auth(w["owner"]))
        assert revoked.status_code == 200, revoked.text
    # the records carry the person, role, permission, delegation and the correlation id
    recs = rows(it, "SELECT shop_order_id, record_type, actor_user_uuid, actor_role, permission, delegation_id, "
                    "correlation_id FROM financial_records WHERE shop_order_id IN (:a, :b) ORDER BY shop_order_id, seq",
                a=by_manager["id"], b=by_staff["id"])
    mine = {(r[0], r[1]): r[2:] for r in recs}
    assert mine[(by_manager["id"], "payment")] == (w["manager_a"], "manager", CASH, None, cm)
    assert mine[(by_manager["id"], "settlement")] == (w["manager_a"], "manager", CASH, None, cm)
    # (the cashier may hold delegations of earlier tests as well: the service names the one it used)
    used = mine[(by_staff["id"], "payment")][3]
    assert rows(it, "SELECT staff_user_uuid FROM financial_delegations WHERE id = :d", d=used) == [(w["cashier"],)]
    used_refund = mine[(by_staff["id"], "refund")][3]
    assert rows(it, "SELECT actions::text LIKE :p FROM financial_delegations WHERE id = :d AND staff_user_uuid = :s",
                p=f"%{REFUND}%", d=used_refund, s=w["cashier"]) == [(True,)]
    assert mine[(by_staff["id"], "payment")] == (w["cashier"], "staff", CASH, used, cs)
    assert mine[(by_staff["id"], "refund")] == (w["cashier"], "staff", REFUND, used_refund, cr)

    # each performed write has ONE attribution row naming the same person, role, permission and correlation id
    def attributed(actor, permission, correlation):
        found = rows(it, "SELECT actor_role, outcome, effect, detail FROM permission_decisions WHERE actor_user_uuid = "
                         ":a AND permission = :p AND detail LIKE :c", a=actor, p=permission, c=f"%{correlation}%")
        assert len(found) == 1, (actor, permission, correlation, found)
        return found[0][:3], json.loads(found[0][3])
    head, detail = attributed(w["manager_a"], CASH, cm)
    assert head == ("manager", "allowed", "performed") and detail["shop_order_id"] == by_manager["id"]
    head, detail = attributed(w["cashier"], CASH, cs)
    assert head == ("staff", "allowed", "performed") and detail["delegation_id"] == used
    head, detail = attributed(w["cashier"], REFUND, cr)
    assert head == ("staff", "allowed", "performed") and detail["delegation_id"] == used_refund
    # the refusal is attributed too, with its reason; the grant and the revocation name who did them
    assert rows(it, "SELECT actor_role, outcome, effect FROM permission_decisions WHERE actor_user_uuid = :a "
                    "AND permission = :p ORDER BY created_at DESC LIMIT 1", a=w["staff_a"], p=CASH) == [
        ("staff", "denied", "refused")]
    assert rows(it, "SELECT granted_by FROM financial_delegations WHERE id = :d", d=grant["id"]) == [(w["manager_a"],)]
    assert rows(it, "SELECT revoked_by, revoked_role FROM financial_delegation_revocations WHERE delegation_id = :d",
                d=grant["id"]) == [(w["owner"], "owner")]
    _say("attribution: records and decision rows name person, role, permission, delegation and correlation; the "
         "refusal, the grant and the revocation are attributed")


def test_readiness_refuses_a_guard_that_does_not_hold_the_state_transitions(it):
    """A database whose financial_records_guard is an earlier release's (no state-transition rule) is refused at
    start-up by name; the migration path repairs it."""
    from PE.commerce.core import rls_financial
    from PE.commerce.core.database import create_tables
    from PE.commerce.core.schema_check import DatabaseNotReady, verify_database
    from PE.ops.db import privileges as P
    owner = it.engine("owner")
    with owner.connect() as c:
        body = c.execute(text("SELECT prosrc FROM pg_proc WHERE proname = 'financial_records_guard'")).scalar()
    assert rls_financial.STATE_TRANSITION_RULE in body
    older = body.replace(rls_financial.STATE_TRANSITION_RULE, "words of an older release")
    try:
        with owner.begin() as c:
            c.execute(text("CREATE OR REPLACE FUNCTION financial_records_guard() RETURNS trigger LANGUAGE plpgsql "
                           "SET search_path = pg_catalog, public AS $fn$" + older + "$fn$"))
        with pytest.raises(DatabaseNotReady) as exc:
            verify_database(it.engine("commerce_app"))
        assert any("financial_records_guard() is not this release's definition" in f for f in exc.value.findings), \
            exc.value.findings
    finally:
        create_tables(bind=owner, model=it.model)
        with owner.begin() as c:
            P.apply_grants(c, it.model)
    verify_database(it.engine("commerce_app"))
    _say("readiness: a guard without the state-transition rule refused by name; repaired by the migration path")
