"""M17-C8 follow-up — the Weespas-backed stores of the AI tool runtime (ops/ai_guardrails/runtime.py): approvals in
``ai_tool_approvals`` (digest-bound, human, expiring, single use — enforced again by its database guard) and the audit
of every tool decision in ``security_events`` (denials and suspensions also open alerts; allowed calls are audit-only).
No AI feature uses it yet (none exists); it is the store the first one must use."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from PE.ops.ai_guardrails.runtime import Context, ToolCall
from PE.weespas.models.security_events import AiToolApproval
from PE.weespas.services import security_events as SE

AUDIT_ONLY = ("ai.tool.executed", "ai.tool.approval_required")


class DbApprovals:
    def __init__(self, session_factory: Callable[[], Session]):
        self._sf = session_factory

    def approve(self, digest: str, *, tool: str, actor: str, approver: str, ttl_s: int = 600) -> str:
        """A HUMAN approver (their own verified session, never the actor, never a model) approves ONE request."""
        if not approver or approver == actor:
            raise ValueError("an approval is given by a human other than the actor")
        with self._sf() as db:
            row = AiToolApproval(request_digest=digest, tool=tool[:64], actor_subject=actor, approver_subject=approver,
                                 expires_at=datetime.now(timezone.utc) + timedelta(seconds=max(30, min(ttl_s, 3600))))
            db.add(row)
            db.commit()
            return row.id

    def consume(self, digest: str, *, actor: str) -> bool:
        with self._sf() as db:
            n = db.execute(text("UPDATE ai_tool_approvals SET used_at = CURRENT_TIMESTAMP WHERE request_digest = :d "
                                "AND actor_subject = :a AND used_at IS NULL AND expires_at > CURRENT_TIMESTAMP"),
                           {"d": digest, "a": actor}).rowcount
            db.commit()
            return n == 1


class DbAudit:
    def __init__(self, session_factory: Callable[[], Session]):
        self._sf = session_factory

    def __call__(self, *, kind: str, severity: str, ctx: Context, call: Optional[ToolCall], detail: dict) -> None:
        fp = hashlib.sha256(f"{kind}|{ctx.actor}|{call.tool if call else ''}".encode()).hexdigest()[:24]
        with self._sf() as db:
            SE.record(db, source="platform", kind=kind, severity=severity, fingerprint=fp, subject=f"actor:{ctx.actor}",
                      detail={**{k: (str(v) if not isinstance(v, (int, float, bool)) else v)
                                 for k, v in detail.items()}, "tenant": ctx.tenant, "request_id": ctx.request_id},
                      alert=kind not in AUDIT_ONLY)
            db.commit()
