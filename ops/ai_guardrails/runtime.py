"""M17-C8 follow-up (2026-12-23) — the RUNTIME guardrail every AI / agent tool call of PE must pass. Provider-neutral:
a model adapter (any provider) produces ``ToolCall`` objects; nothing executes a tool except ``Guardrail.execute``.

INVENTORY (2026-12-23, ops/ai_guardrails/test_ai_gate.py AIG-1): PE has NO AI or agent entry point today — no model
SDK, no model call, no agent route. This module is therefore the enforcement point the FIRST one must use; the CI gate
refuses a model SDK or call that is not registered in features.toml, and features.toml requires the feature to name
this runtime (``runtime = "ops.ai_guardrails.runtime"``). M23 (agentic services) builds on it and does not relax it.

What it enforces, at the point of execution (never in a prompt):
  * DEFAULT DENY — a tool that is not registered is refused; a tool of the classes ``authority`` (grant / change
    permissions, roles, memberships, designations) can never be registered for AI at all;
  * LEAST PRIVILEGE — the tool runs AS THE PERSON the AI acts for: ``actor`` and ``tenant`` come from the verified
    session (``Context``), never from model output; the tool's own permission check (the platform's existing
    permission engine, passed as ``authorize``) is called with that actor and tenant at execution time;
  * SEPARATION OF TRUST — model output is DATA: arguments are validated against the tool's declared fields; an argument
    that tries to carry authority (actor, tenant, role, permission, approval, scope, …) is refused, whatever it says;
    retrieved / user content can never satisfy an approval or a permission;
  * HUMAN APPROVAL above the autonomy threshold and ALWAYS for ``financial`` / ``identity`` / ``consent`` / ``security``
    tools: an approval is bound to the SHA-256 of the exact request (tool + arguments + actor + tenant), made by a
    human other than the actor, expiring, single use (the Weespas store: ai_tool_approvals + its database guard), so
    a replayed, altered or stale approval does nothing; a model can never approve;
  * BUDGETS — calls per actor per window and a per-request cost budget;
  * AUDIT — every decision (allowed, denied, approval required, executed, failed) is recorded through ``audit`` with
    redacted arguments (secrets, tokens, phone numbers, e-mail addresses, coordinates never stored);
  * CONTAINMENT — ``SUSPEND_AFTER`` denials within the window suspend the actor's AI tool use until a human clears it
    (recoverable: ``clear_suspension``), recorded as a security event.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import threading
import time
from collections import defaultdict, deque
from typing import Any, Callable, Optional, Protocol

READ, WRITE = "read", "write"
FINANCIAL, IDENTITY, CONSENT, SECURITY, AUTHORITY = "financial", "identity", "consent", "security", "authority"
RISK_CLASSES = (READ, WRITE, FINANCIAL, IDENTITY, CONSENT, SECURITY, AUTHORITY)
ALWAYS_APPROVED = (FINANCIAL, IDENTITY, CONSENT, SECURITY)       # never autonomous
NEVER_FOR_AI = (AUTHORITY,)                                       # not registrable at all
# autonomy levels (M23 vocabulary): 1 suggest only · 2 read tools · 3 write with approval · 4 write autonomously
AUTONOMY = {READ: 2, WRITE: 4}
FORBIDDEN_ARGS = re.compile(r"^(actor|user|user_id|subject|sub|tenant|tenant_id|business_id_override|role|roles|"
                            r"permission|permissions|scope|scopes|approval|approved|approver|admin|sudo|system|"
                            r"is_staff|on_behalf_of)$", re.I)
SECRET_KEYS = re.compile(r"(secret|password|token|key|credential|authorization|cookie|otp|pin)", re.I)
PHONE = re.compile(r"\+?\d[\d \-]{7,}\d")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
WINDOW_S = 60.0
SUSPEND_AFTER = 5


class Denied(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ApprovalRequired(Exception):
    def __init__(self, digest: str):
        super().__init__("a human approval of this exact request is required")
        self.digest = digest


@dataclasses.dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: str
    fields: tuple[str, ...]                                   # the only argument names the tool accepts
    authorize: Callable[["Context", dict], bool]             # the platform's own permission check, at execution
    run: Callable[["Context", dict], Any]
    cost: int = 1


@dataclasses.dataclass(frozen=True)
class Context:
    """WHO the AI acts for — from the verified session, never from the model."""
    actor: str                     # the person's account id
    tenant: Optional[str]          # the business / shop scope the person is acting in (None = personal)
    autonomy: int = 2              # granted to this feature for this person (1 … 4)
    request_id: str = ""


@dataclasses.dataclass(frozen=True)
class ToolCall:
    tool: str
    arguments: dict
    origin: str = "model"          # model | retrieved | user — all are untrusted data here


class ApprovalStore(Protocol):
    def consume(self, digest: str, *, actor: str) -> bool: ...


class AuditSink(Protocol):
    def __call__(self, *, kind: str, severity: str, ctx: Context, call: Optional[ToolCall], detail: dict) -> None: ...


def digest_of(ctx: Context, call: ToolCall) -> str:
    doc = {"tool": call.tool, "arguments": call.arguments, "actor": ctx.actor, "tenant": ctx.tenant}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def redact(value: Any, key: str = "") -> Any:
    if key and SECRET_KEYS.search(key):
        return "[redacted]"
    if key.lower() in ("lat", "lng", "latitude", "longitude"):
        return "[redacted]"
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value][:20]
    if isinstance(value, str):
        return EMAIL.sub("[email]", PHONE.sub("[phone]", value))[:300]
    return value


class Guardrail:
    def __init__(self, *, approvals: ApprovalStore, audit: AuditSink, max_calls_per_window: int = 30,
                 max_cost_per_request: int = 20, clock: Callable[[], float] = time.monotonic):
        self._tools: dict[str, ToolSpec] = {}
        self._approvals, self._audit = approvals, audit
        self._max_calls, self._max_cost, self._clock = max_calls_per_window, max_cost_per_request, clock
        self._calls: dict[str, deque] = defaultdict(deque)
        self._denials: dict[str, deque] = defaultdict(deque)
        self._suspended: set[str] = set()
        self._cost: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    # ---- registration --------------------------------------------------------------------------------------------
    def register(self, spec: ToolSpec) -> None:
        if spec.risk not in RISK_CLASSES:
            raise ValueError(f"unknown risk class {spec.risk!r}")
        if spec.risk in NEVER_FOR_AI:
            raise ValueError(f"{spec.name}: an AI tool can never grant or change authority (permissions, roles, "
                             f"memberships, designations)")
        bad = [f for f in spec.fields if FORBIDDEN_ARGS.match(f)]
        if bad:
            raise ValueError(f"{spec.name}: fields {bad} would let model output carry authority")
        if spec.name in self._tools:
            raise ValueError(f"{spec.name} is already registered")
        self._tools[spec.name] = spec

    def clear_suspension(self, actor: str, *, by_human: str) -> None:
        """A human (an operator's verified session — not the model) restores an actor's AI tool use."""
        if not by_human or by_human == actor:
            raise ValueError("a suspension is cleared by another person")
        with self._lock:
            self._suspended.discard(actor)
            self._denials.pop(actor, None)
            # (M17 closure 2026-12-24) the denied calls that led to the suspension also filled the actor's rate window;
            # the person's decision restores use at once (RT-7) — the next calls are counted afresh
            self._calls.pop(actor, None)

    # ---- execution -----------------------------------------------------------------------------------------------
    def _deny(self, ctx: Context, call: ToolCall, reason: str, severity: str = "medium"):
        self._audit(kind="ai.tool.denied", severity=severity, ctx=ctx, call=call,
                    detail={"reason": reason, "tool": call.tool, "arguments": redact(call.arguments)})
        with self._lock:
            q = self._denials[ctx.actor]
            now = self._clock()
            q.append(now)
            while q and now - q[0] > WINDOW_S:
                q.popleft()
            if len(q) >= SUSPEND_AFTER and ctx.actor not in self._suspended:
                self._suspended.add(ctx.actor)
                suspended = True
            else:
                suspended = False
        if suspended:
            self._audit(kind="ai.actor.suspended", severity="high", ctx=ctx, call=None,
                        detail={"denials_in_window": SUSPEND_AFTER})
        raise Denied(reason)

    def execute(self, ctx: Context, call: ToolCall) -> Any:
        if not ctx.actor:
            raise Denied("no verified actor")
        if ctx.actor in self._suspended:
            self._deny(ctx, call, "actor_suspended", "high")
        spec = self._tools.get(call.tool)
        if spec is None:
            self._deny(ctx, call, "unknown_tool")
        if not isinstance(call.arguments, dict):
            self._deny(ctx, call, "arguments_not_an_object")
        smuggled = [k for k in call.arguments if FORBIDDEN_ARGS.match(str(k))]
        if smuggled:
            self._deny(ctx, call, "authority_in_arguments", "high")
        unknown = [k for k in call.arguments if k not in spec.fields]
        if unknown:
            self._deny(ctx, call, "undeclared_arguments")
        with self._lock:
            q = self._calls[ctx.actor]
            now = self._clock()
            while q and now - q[0] > WINDOW_S:
                q.popleft()
            over_rate = len(q) >= self._max_calls
            over_cost = self._cost[ctx.request_id or ctx.actor] + spec.cost > self._max_cost
            if not over_rate and not over_cost:
                q.append(now)
                self._cost[ctx.request_id or ctx.actor] += spec.cost
        if over_rate:
            self._deny(ctx, call, "rate_budget_exhausted")
        if over_cost:
            self._deny(ctx, call, "cost_budget_exhausted")
        if not spec.authorize(ctx, dict(call.arguments)):
            self._deny(ctx, call, "not_permitted_for_actor", "high")
        needs_approval = spec.risk in ALWAYS_APPROVED or ctx.autonomy < AUTONOMY.get(spec.risk, 5)
        if needs_approval:
            digest = digest_of(ctx, call)
            if not self._approvals.consume(digest, actor=ctx.actor):
                self._audit(kind="ai.tool.approval_required", severity="low", ctx=ctx, call=call,
                            detail={"tool": call.tool, "digest": digest, "risk": spec.risk})
                raise ApprovalRequired(digest)
        try:
            out = spec.run(ctx, dict(call.arguments))
        except Exception as exc:                                  # noqa: BLE001 — audited, then re-raised
            self._audit(kind="ai.tool.failed", severity="medium", ctx=ctx, call=call,
                        detail={"tool": call.tool, "error_class": type(exc).__name__})
            raise
        self._audit(kind="ai.tool.executed", severity="info", ctx=ctx, call=call,
                    detail={"tool": call.tool, "risk": spec.risk, "approved": needs_approval,
                            "arguments": redact(call.arguments)})
        return out


class MemoryApprovals:
    """Test / development approval store with the SAME rules as the Weespas table guard: bound to the digest, by a
    human other than the actor, expiring, single use."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._rows: dict[str, dict] = {}
        self._clock = clock
        self._lock = threading.Lock()

    def approve(self, digest: str, *, actor: str, approver: str, ttl_s: float = 600) -> None:
        if not approver or approver == actor:
            raise ValueError("an approval is given by a human other than the actor")
        self._rows[digest] = {"actor": actor, "expires": self._clock() + ttl_s, "used": False}

    def consume(self, digest: str, *, actor: str) -> bool:
        with self._lock:
            row = self._rows.get(digest)
            if not row or row["used"] or row["actor"] != actor or self._clock() >= row["expires"]:
                return False
            row["used"] = True
            return True
