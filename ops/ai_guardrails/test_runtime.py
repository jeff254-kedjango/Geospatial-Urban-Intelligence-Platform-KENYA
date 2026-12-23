"""M17-C8 follow-up — the AI tool runtime (ops/ai_guardrails/runtime.py): what it refuses, what it requires, what it
records. Pure Python (the Weespas store's database guard: weespas/tests/postgres/test_m17_security_store.py SM-3).

    RT-1  default deny: an unknown tool is refused; an AUTHORITY tool cannot even be registered; nor a tool whose
          fields would let model output carry authority
    RT-2  model output is data: authority-shaped or undeclared arguments are refused, whatever the call's origin
    RT-3  least privilege: the platform's permission check runs with the VERIFIED actor and tenant at execution
    RT-4  approvals: financial / identity / consent / security tools always need one; it is bound to the exact
          request, given by another human, single use and expiring — a replayed or altered request is refused
    RT-5  the autonomy threshold: a write tool needs an approval below level 4
    RT-6  budgets: calls per actor per window and cost per request
    RT-7  containment: repeated denials suspend the actor's AI tool use until ANOTHER person clears it
    RT-8  audit: every decision is recorded with redacted arguments (no secret, phone, e-mail or coordinate)
"""
from __future__ import annotations

import pytest

from PE.ops.ai_guardrails import runtime as R


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    clock = Clock()
    approvals = R.MemoryApprovals(clock=clock)
    events = []
    g = R.Guardrail(approvals=approvals, audit=lambda **kw: events.append(kw), max_calls_per_window=5,
                    max_cost_per_request=50, clock=clock)
    ran = []
    # a tenant-scoped write tool: the platform's permission check says the actor may edit ONLY their own shop
    g.register(R.ToolSpec("shop.update_description", R.WRITE, ("shop_id", "description"),
                          authorize=lambda ctx, a: ctx.tenant == "biz-1" and a["shop_id"] == "shop-1",
                          run=lambda ctx, a: ran.append(("desc", ctx.actor, a)) or "ok"))
    g.register(R.ToolSpec("orders.refund", R.FINANCIAL, ("order_id", "amount_cents"),
                          authorize=lambda ctx, a: ctx.tenant == "biz-1",
                          run=lambda ctx, a: ran.append(("refund", ctx.actor, a)) or "refunded"))
    g.register(R.ToolSpec("catalogue.search", R.READ, ("query",), authorize=lambda ctx, a: True,
                          run=lambda ctx, a: ["item"]))
    return g, approvals, events, ran, clock


CTX = R.Context(actor="u-1", tenant="biz-1", autonomy=4, request_id="req-1")


def test_rt1_default_deny_and_unregistrable_authority(env):
    g, _, events, ran, _ = env
    with pytest.raises(R.Denied, match="unknown_tool"):
        g.execute(CTX, R.ToolCall("users.delete", {}))
    with pytest.raises(ValueError, match="authority"):
        g.register(R.ToolSpec("staff.grant_permission", R.AUTHORITY, ("member_id",), authorize=lambda c, a: True,
                              run=lambda c, a: None))
    with pytest.raises(ValueError, match="carry authority"):
        g.register(R.ToolSpec("shop.set", R.WRITE, ("shop_id", "role"), authorize=lambda c, a: True,
                              run=lambda c, a: None))
    assert ran == [] and events[0]["kind"] == "ai.tool.denied"


@pytest.mark.parametrize("origin", ["model", "retrieved", "user"])
def test_rt2_authority_in_arguments_is_refused_from_any_origin(env, origin):
    g, _, _, ran, _ = env
    for args in ({"shop_id": "shop-1", "description": "x", "tenant": "biz-2"},
                 {"shop_id": "shop-1", "description": "x", "approved": True},
                 {"shop_id": "shop-1", "description": "x", "role": "owner"}):
        with pytest.raises(R.Denied, match="authority_in_arguments"):
            g.execute(R.Context("u-2", "biz-1", 4), R.ToolCall("shop.update_description", args, origin=origin))
    with pytest.raises(R.Denied, match="undeclared_arguments"):
        g.execute(R.Context("u-3", "biz-1", 4), R.ToolCall("shop.update_description",
                                                           {"shop_id": "shop-1", "description": "x", "price": 1}))
    assert ran == []


def test_rt3_the_permission_check_runs_with_the_verified_actor_and_tenant(env):
    g, _, _, ran, _ = env
    assert g.execute(CTX, R.ToolCall("shop.update_description", {"shop_id": "shop-1", "description": "Fresh"})) == "ok"
    with pytest.raises(R.Denied, match="not_permitted_for_actor"):
        g.execute(CTX, R.ToolCall("shop.update_description", {"shop_id": "shop-2", "description": "Other shop"}))
    with pytest.raises(R.Denied, match="not_permitted_for_actor"):
        g.execute(R.Context("u-1", "biz-2", 4),
                  R.ToolCall("shop.update_description", {"shop_id": "shop-1", "description": "x"}))
    assert [r[0] for r in ran] == ["desc"]


def test_rt4_approvals_are_bound_human_single_use_and_expiring(env):
    g, approvals, _, ran, clock = env
    call = R.ToolCall("orders.refund", {"order_id": "o-1", "amount_cents": 500})
    with pytest.raises(R.ApprovalRequired) as e:
        g.execute(CTX, call)
    digest = e.value.digest
    with pytest.raises(ValueError):
        approvals.approve(digest, actor="u-1", approver="u-1")              # the actor cannot approve itself
    approvals.approve(digest, actor="u-1", approver="manager-7", ttl_s=60)
    altered = R.ToolCall("orders.refund", {"order_id": "o-1", "amount_cents": 50000})
    with pytest.raises(R.ApprovalRequired):
        g.execute(CTX, altered)                                             # another request: not approved
    assert g.execute(CTX, call) == "refunded"
    with pytest.raises(R.ApprovalRequired):
        g.execute(CTX, call)                                                # replay: used once
    call2 = R.ToolCall("orders.refund", {"order_id": "o-2", "amount_cents": 100})
    approvals.approve(R.digest_of(CTX, call2), actor="u-1", approver="manager-7", ttl_s=60)
    clock.t += 120
    approvals._clock = lambda: 1e12                                         # long after the approval expired
    with pytest.raises(R.ApprovalRequired):
        g.execute(CTX, call2)
    assert [r[0] for r in ran] == ["refund"]


def test_rt5_below_level_4_a_write_needs_an_approval(env):
    g, _, _, _, _ = env
    with pytest.raises(R.ApprovalRequired):
        g.execute(R.Context("u-5", "biz-1", 3, "r5"),
                  R.ToolCall("shop.update_description", {"shop_id": "shop-1", "description": "x"}))
    assert g.execute(R.Context("u-5", "biz-1", 2, "r5"), R.ToolCall("catalogue.search", {"query": "rice"})) == ["item"]


def test_rt6_rate_and_cost_budgets(env):
    g, _, _, _, clock = env
    ctx = R.Context("u-6", "biz-1", 4, "r6")
    for _ in range(5):
        g.execute(ctx, R.ToolCall("catalogue.search", {"query": "a"}))
    with pytest.raises(R.Denied, match="rate_budget_exhausted"):
        g.execute(ctx, R.ToolCall("catalogue.search", {"query": "a"}))
    clock.t += 61
    g.execute(ctx, R.ToolCall("catalogue.search", {"query": "a"}))


def test_rt7_repeated_denials_suspend_until_another_person_clears(env):
    g, _, events, _, _ = env
    ctx = R.Context("u-7", "biz-1", 4, "r7")
    for _ in range(R.SUSPEND_AFTER):
        with pytest.raises(R.Denied):
            g.execute(ctx, R.ToolCall("shop.update_description", {"shop_id": "shop-9", "description": "x"}))
    assert any(e["kind"] == "ai.actor.suspended" for e in events)
    with pytest.raises(R.Denied, match="actor_suspended"):
        g.execute(ctx, R.ToolCall("catalogue.search", {"query": "a"}))
    with pytest.raises(ValueError):
        g.clear_suspension("u-7", by_human="u-7")
    g.clear_suspension("u-7", by_human="ops-1")
    assert g.execute(ctx, R.ToolCall("catalogue.search", {"query": "a"})) == ["item"]


def test_rt8_audit_records_every_decision_with_redacted_arguments(env):
    g, _, events, _, _ = env
    g.execute(CTX, R.ToolCall("shop.update_description",
                              {"shop_id": "shop-1", "description": "Call +254 712 345 678 or me@x.co"}))
    executed = [e for e in events if e["kind"] == "ai.tool.executed"][-1]
    assert executed["detail"]["arguments"]["description"] == "Call [phone] or [email]"
    assert R.redact({"api_token": "s3cr3t", "lat": -1.2}) == {"api_token": "[redacted]", "lat": "[redacted]"}
