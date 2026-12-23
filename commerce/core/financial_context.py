"""The financial engine of a request (M10 / WP-C10): who may write a financial record, or touch a delegation, in
THIS shop, RIGHT NOW.

A route that declares a financial permission is FINANCIAL-bound (``@declare(<key>, binding=FINANCIAL, scope=shop)``)
and takes ``Depends(financially_authorised)``. The general engine (core/shop_context.py ``authorised``) never opens
one: its outcome for a financial write is ``denied`` for every role. For every request this dependency:

  1. reads the route's DECLARED permission — from the route, never from the request;
  2. resolves the caller's authority in the shop of the PATH exactly as the general engine does
     (services/memberships.py ``shop_authority``: the business Owner, or a membership IN FORCE covering the shop).
     Nobody else — an unknown shop, another business's shop, a membership ended, revoked or deactivated a moment ago
     — gets the uniform 404 ``not-found``;
  3. decides (core/financial_authority.py; services/financial_delegation.py):
       the OWNER      denied every financial write (read-only on finances); may revoke and read delegations;
       a MANAGER      the outcome the Owner-approved financial authority gives it — none approved: denied;
       a STAFF member denied by role. For a payment action it must hold a delegation that is usable AT THIS MOMENT —
                      looked up on every request: inside its window, not revoked, both memberships in force, the
                      action among those lent and still the granting Manager's to lend. Otherwise 403 with the
                      reason (``delegation-required`` | ``delegation-not-started`` | ``delegation-expired`` |
                      ``delegation-revoked`` | ``delegation-granter-ended`` | ``delegation-wider-than-authority``).
                      A live Weespas session changes nothing: the session says who the person is, not what a
                      delegation lends;
  4. hands the outcome to the EXISTING engine (services/authorisation.py ``authorise``) — so the attribution row of
     the action commits with it, a refusal is recorded, and ``approval_required`` (a Manager outcome of an approved
     authority, or a grant's own "needs approval" limit when the OD-31 mechanism is on) uses the existing in-app
     approval, bound to the operation digest. No second engine, no second approval flow.
     Before an approval is demanded, the request's ``Idempotency-Key`` is looked up (``_answers_a_stored_request``):
     the retry of a write this person already COMMITTED is answered from the key, and can write nothing.

The database repeats 2 and 3 for whoever holds the runtime credential (core/rls_financial.py).
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.core.auth import CommercePrincipal, get_current_principal
from PE.commerce.core.shop_context import APPROVAL_HEADER, _raw_body, error, governance_error
from PE.commerce.core.tenancy import scoped_db
from PE.commerce.services.memberships import Authority


@dataclass(frozen=True)
class _Decided(Authority):
    """The caller's authority with the FINANCIAL engine's outcome for the one permission of this request."""
    decided: str = perms.DENIED
    decided_for: str = ""

    def outcome(self, permission: str) -> str:
        return self.decided if permission == self.decided_for else super().outcome(permission)


@dataclass
class FinancialContext:
    """The caller's authority for THIS request, after the financial engine allowed the declared permission."""
    authority: Authority
    permission: str
    operation_ref: str
    delegation: Optional[object] = None      # models.finance.FinancialDelegation — a Staff member's use
    decision: Optional[object] = None        # the pending attribution row
    # H17-C1: admitted ONLY to be answered from the request's stored Idempotency-Key — the single-use approval of an
    # ``approval_required`` outcome was NOT examined, and nothing may be written (services/financial_records.py
    # ``_nothing_stored`` refuses a write under such a context)
    replay_only: bool = False

    @property
    def actor_role(self) -> str:
        return self.authority.role

    @property
    def delegation_id(self) -> Optional[str]:
        return str(self.delegation.id) if self.delegation is not None else None

    def attribute(self, **identifiers) -> None:
        if self.decision is not None:
            if self.delegation is not None:
                identifiers = {**identifiers, "delegation_id": str(self.delegation.id)}
            identifiers = {k: v for k, v in identifiers.items() if v is not None}
            if identifiers:
                self.decision.detail = json.dumps(identifiers, sort_keys=True)


def decide(db: Session, authority: Authority, permission: str) -> tuple[str, Optional[object], str]:
    """(outcome, the delegation used, the refusal word) of ``permission`` for ``authority`` at this moment."""
    from PE.commerce.services import financial_delegation
    outcome = fa.evaluate(permission, authority.role, fa.current(db))
    if authority.role != perms.STAFF or permission not in fa.PAYMENT_ACTIONS:
        return outcome, None, "permission-denied"
    grant, why = financial_delegation.usable(db, authority, permission)
    if grant is None:
        return perms.DENIED, None, why
    if financial_delegation.requires_approval(grant):
        return perms.APPROVAL_REQUIRED, grant, ""
    return perms.ALLOWED, grant, ""


def _answers_a_stored_request(db: Session, authority: Authority, permission: str, idempotency_key: Optional[str],
                              presented_approval: Optional[str]) -> bool:
    """H17-C1 (2026-12-23). An ``approval_required`` financial write could not be retried: the single-use approval
    was demanded (step 4) BEFORE the request's ``Idempotency-Key`` was looked at, so the retry of a request that had
    COMMITTED — the answer was lost on the way, the client repeats it unchanged — was refused ``approval-invalid``
    (its approval is used), and a double submission answered one 201 and N−1 refusals. The key is now looked at
    FIRST: when this person already committed a write of this kind in this shop under this key, the request is
    admitted to be ANSWERED only (``replay_only``) — the service compares the request's fingerprint with the stored
    one and returns the first result, or 409 ``idempotency-key-reused`` / ``idempotency-key-unverifiable``; it
    cannot write.

    What a replay still needs — everything the replay of an ``allowed`` write needs today, nothing less: a verified
    principal; steps 1 – 3 above, evaluated NOW (a person whose membership ended since gets the uniform 404, a Staff
    member whose delegation was revoked or expired since gets its 403, an authority withdrawn since gets 403); the
    same actor and shop (they are in the key's scope) and the identical request (the fingerprint). What it does not
    need is a second, unused approval: an approval admits an action ONCE, and a replay performs nothing — no record,
    no attribution row, no approval request (the refused retry used to file a new request to approve an operation
    that was already done).

    The approval named by the request is locked first: a request racing the one that is using that approval waits
    here until it commits, and then finds the key (the order of locks is the writer's own: approval, then order).
    No stored key: False — the full authorisation, exactly as before."""
    from PE.commerce.models.governance import PermissionApproval
    from PE.commerce.services import financial_records
    if presented_approval:
        db.query(PermissionApproval.id).filter(
            PermissionApproval.id == presented_approval,
            PermissionApproval.requested_by == authority.user_uuid).with_for_update().first()
    return financial_records.stored_request(db, authority, permission, idempotency_key)


def financially_authorised(
    request: Request,
    principal: CommercePrincipal = Depends(get_current_principal),
    db: Session = Depends(scoped_db),
    body: bytes = Depends(_raw_body),
    presented_approval: Optional[str] = Header(default=None, alias=APPROVAL_HEADER),
) -> FinancialContext:
    from PE.commerce.models.governance import EFFECT_REFUSED
    from PE.commerce.services import authorisation, memberships

    route = request.scope.get("route")
    declared = perms.declared_of(getattr(route, "endpoint", None))
    if declared is None or declared.binding != perms.FINANCIAL:
        raise HTTPException(status_code=500, detail={"code": "permission-undeclared"})
    authority = memberships.shop_authority(db, principal.sub, str(request.path_params.get("shop_id", "")))
    if authority is None:
        raise error(404, "not-found")
    permission = declared.permission
    path = request.url.path
    operation_ref = f"{request.method} {path}"
    outcome, grant, why = decide(db, authority, permission)
    if outcome == perms.DENIED:
        # recorded (and committed at once: the request ends here), with the reason a delegation did not serve
        try:
            memberships.record_decision(db, authority, permission, outcome=perms.DENIED, effect=EFFECT_REFUSED,
                                        operation_ref=operation_ref, reason=why)
            db.commit()
        except DBAPIError:
            db.rollback()
        raise error(403, why, permission=permission)
    if outcome == perms.APPROVAL_REQUIRED and _answers_a_stored_request(
            db, authority, permission, request.headers.get("Idempotency-Key"), presented_approval):
        return FinancialContext(authority=authority, permission=permission, operation_ref=operation_ref,
                                delegation=grant, replay_only=True)
    decided = _Decided(**{f.name: getattr(authority, f.name) for f in dataclasses.fields(Authority)},
                       decided=outcome, decided_for=permission)
    try:
        decision = authorisation.authorise(
            db, decided, permission, operation_ref=operation_ref,
            digest=authorisation.operation_digest(request.method, path, request.url.query, body),
            operation_detail=body.decode("utf-8", errors="replace") if body else None,
            approval_id=presented_approval or None)
    except authorisation.Refused as exc:
        raise governance_error(exc)
    ctx = FinancialContext(authority=authority, permission=permission, operation_ref=operation_ref,
                           delegation=grant, decision=decision)
    ctx.attribute()
    return ctx
