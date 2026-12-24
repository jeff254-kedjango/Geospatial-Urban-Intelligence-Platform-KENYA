"""M17 closure (2026-12-24, §8) — the architectural AI gate (ops/ai_guardrails/architecture.py): the real tree is clean
(no AI feature exists — NOT APPLICABLE with evidence), and each bypass is caught by a NEGATIVE FIXTURE.

    AIA-0  the repository scans with 0 findings and features.toml registers nothing
    AIA-1 … AIA-7  one planted bypass each (a provider SDK / host, a tool outside the runtime, a direct handler call,
           an authority argument and the AUTHORITY class, an approval bypass, a tenant bypass, an unregistered tool) —
           each caught with its rule; the same code inside a REGISTERED module passes (the gate is not a blanket ban)
"""
from __future__ import annotations

import textwrap
from pathlib import Path

from PE.ops.ai_guardrails import architecture as G

EMPTY = G.Registry(adapters=set(), tool_modules=set(), context_modules=set(), tools=set())


def _plant(root: Path, rel: str, code: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(code), encoding="utf-8")


def _rules(root, reg=EMPTY):
    return {(f.rule, f.path) for f in G.scan(root, reg)}


def test_aia0_the_repository_is_clean_and_nothing_is_registered():
    assert G.scan() == []
    reg = G.Registry.load()
    assert reg.adapters == reg.tool_modules == reg.tools == set()


def test_aia1_a_provider_sdk_or_host_outside_an_adapter(tmp_path):
    _plant(tmp_path, "svc/chat.py", "import anthropic\nfrom openai import OpenAI\n")
    _plant(tmp_path, "svc/raw.py", "URL = 'https://api.openai.com/v1/chat/completions'\n")
    assert {("AIA-1", "svc/chat.py"), ("AIA-1", "svc/raw.py")} <= _rules(tmp_path)
    reg = G.Registry(adapters={"svc/chat.py", "svc/raw.py"}, tool_modules=set(), context_modules=set(), tools=set())
    assert not {r for r in _rules(tmp_path, reg) if r[0] == "AIA-1"}                    # registered adapter: allowed


TOOL = """
from PE.ops.ai_guardrails.runtime import ToolSpec, READ
SPEC = ToolSpec(name="shop.read_hours", risk=READ, fields=("shop_id",), authorize=lambda c, a: True,
                run=lambda c, a: {})
"""


def test_aia2_and_aia7_a_tool_outside_the_runtime_and_unregistered(tmp_path):
    _plant(tmp_path, "svc/tools.py", TOOL)
    assert {("AIA-2", "svc/tools.py"), ("AIA-7", "svc/tools.py")} <= _rules(tmp_path)
    reg = G.Registry(adapters=set(), tool_modules={"svc/tools.py"}, context_modules=set(), tools={"shop.read_hours"})
    assert _rules(tmp_path, reg) == set()


def test_aia3_a_handler_called_directly(tmp_path):
    _plant(tmp_path, "svc/shortcut.py", """
        def go(guard, spec, ctx, args):
            return spec.run(ctx, args)          # skips Guardrail.execute
        def go2(registry, ctx):
            return registry._tools["x"].run(ctx, {})
        """)
    assert ("AIA-3", "svc/shortcut.py") in _rules(tmp_path)


def test_aia4_authority_never_comes_from_the_model(tmp_path):
    _plant(tmp_path, "svc/tools.py", """
        from PE.ops.ai_guardrails.runtime import ToolSpec, AUTHORITY, WRITE
        A = ToolSpec(name="shop.grant", risk=AUTHORITY, fields=("member",), authorize=None, run=None)
        B = ToolSpec(name="shop.update", risk=WRITE, fields=("shop_id", "tenant_id", "role"), authorize=None, run=None)
        """)
    reg = G.Registry(adapters=set(), tool_modules={"svc/tools.py"}, context_modules=set(),
                     tools={"shop.grant", "shop.update"})
    hits = [f for f in G.scan(tmp_path, reg) if f.rule == "AIA-4"]
    assert len(hits) == 2 and any("AUTHORITY" in f.detail for f in hits) and any("tenant_id" in f.detail for f in hits)


def test_aia5_approval_bypass(tmp_path):
    _plant(tmp_path, "svc/approve.py", """
        from PE.weespas.models.security_events import AiToolApproval
        def self_approve(db, digest):
            db.add(AiToolApproval(request_digest=digest, tool="x", actor_subject="a", approver_subject="a"))
        SQL = "INSERT INTO ai_tool_approvals (id) VALUES ('x')"
        def peek(guard):
            return guard._approvals
        """)
    hits = [f for f in G.scan(tmp_path, EMPTY) if f.rule == "AIA-5"]
    assert len(hits) == 3


def test_aia6_tenant_bypass(tmp_path):
    _plant(tmp_path, "svc/agent.py", """
        from PE.ops.ai_guardrails.runtime import Context
        def ctx_from_model(output):
            return Context(actor=output["actor"], tenant=output["tenant"])
        HARD = Context(actor="admin", tenant="shop-1")
        """)
    hits = [f for f in G.scan(tmp_path, EMPTY) if f.rule == "AIA-6"]
    assert len(hits) >= 3 and any("literal actor" in f.detail for f in hits)
    reg = G.Registry(adapters=set(), tool_modules=set(), context_modules={"svc/agent.py"}, tools=set())
    left = [f for f in G.scan(tmp_path, reg) if f.rule == "AIA-6"]
    assert left and all("literal" in f.detail for f in left)              # a literal is wrong even where allowed


def test_the_gate_reads_code_not_comments_or_docs(tmp_path):
    _plant(tmp_path, "svc/notes.py", '# import openai\n"""We never call chat.completions.create here."""\nX = 1\n')
    assert _rules(tmp_path) == set()
