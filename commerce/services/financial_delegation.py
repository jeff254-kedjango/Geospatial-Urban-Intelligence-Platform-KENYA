"""Temporary financial delegation (M10 / WP-C10, F-31 / F-32, PRIV-SHOP-05): a Manager lends a bounded part of its
own financial authority to ONE Staff member.

A grant names: the granting Manager (and the membership it acted under), the Staff recipient (and that membership),
the business and the shop, the EXACT actions, the start and the expiry, and the reason. It is never edited: it ends
by its expiry, or by one revocation row (who, when, why). Every use of it is the financial record the use produced
(``financial_records.delegation_id``) — ``uses`` lists them.

The rules, each checked HERE on every use and again by the database on every insert (core/rls_financial.py):

  * only a MANAGER grants — never the Owner (who holds no financial write to lend), never Staff: a Staff member,
    delegate or not, cannot grant, and a delegation key is not an action a grant can name (NO ONWARD DELEGATION);
  * NEVER WIDER THAN THE GRANTING MANAGER'S OWN AUTHORITY: every action lent must be one the Manager holds outright
    and may lend (core/financial_authority.py) — when it is granted, and again each time it is used (an authority the
    Manager has lost since lends nothing); the shop is one the Manager's membership covers; the window does not
    outlast the Manager's membership;
  * the recipient is a STAFF member whose membership in force covers the shop — when granted and at each use (a
    removed or deactivated Staff member's grant opens nothing);
  * REFUSED AFTER EXPIRY OR REVOCATION, INSIDE A LIVE SESSION: ``usable`` is evaluated on every request against
    ``financial_authority.now()``; nothing about a grant is cached in the token, the session or a setting;
  * a grant made by a Manager whose membership has since ended is not usable (the safe reading of the open detail
    "what happens to the grants of a removed Manager" — the register's recommendation (b) for financial grants).

OD-31 (OPEN — caps, transaction limits, shifts, extra approvals). The mechanism is built and OFF
(``settings.financial_delegation_limits_enabled`` is false): a grant that carries ``limits`` is refused
(``limits-not-enabled``), so no grant has any, and nothing here holds a value. Switched on — by a test only — a
Manager may bound its own grant (option (b) of the register): the most one use may move, the number of uses, the
total moved, the weekdays and hours it may be used in, and that each use needs the approval of the existing engine.
Platform-wide ceilings (option (c)) are not built: they need values only the Owner can give.
"""
from __future__ import annotations

import json
from datetime import datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from PE.commerce.core import financial_authority as fa
from PE.commerce.core import permissions as perms
from PE.commerce.core.config import settings
from PE.commerce.models.finance import (
    REASON_MAX, REVOCATION_BY_PERSON, FinancialDelegation, FinancialDelegationRevocation, FinancialRecord,
)
from PE.commerce.models.governance import Membership
from PE.commerce.services import memberships
from PE.commerce.services.memberships import Authority, _aware
from PE.commerce.services.operations import OperationError

STATE_SCHEDULED, STATE_ACTIVE, STATE_EXPIRED, STATE_REVOKED = "scheduled", "active", "expired", "revoked"
LIMIT_KEYS = ("max_amount_cents_per_use", "max_uses", "max_total_cents", "shift", "requires_approval")


def _reason(value: Optional[str]) -> str:
    value = " ".join((value or "").split())[:REASON_MAX]
    if len(value) < 3:
        raise OperationError(422, "reason-required")
    return value


def actions_of(grant: FinancialDelegation) -> list[str]:
    return list(json.loads(grant.actions))


def limits_of(grant: FinancialDelegation) -> Optional[dict]:
    return json.loads(grant.limits) if grant.limits else None


def revocations_of(db: Session, delegation_ids: list[str]) -> dict[str, FinancialDelegationRevocation]:
    """The revocation of each of these delegations that has one (at most one each: UNIQUE), in ONE read (H17-C2)."""
    ids = list(dict.fromkeys(str(i) for i in delegation_ids))
    if not ids:
        return {}
    return {str(r.delegation_id): r for r in db.query(FinancialDelegationRevocation).filter(
        FinancialDelegationRevocation.delegation_id.in_(ids)).all()}


def revocation_of(db: Session, delegation_id: str) -> Optional[FinancialDelegationRevocation]:
    return revocations_of(db, [delegation_id]).get(str(delegation_id))


def state(grant: FinancialDelegation, revocation: Optional[FinancialDelegationRevocation],
          now: Optional[datetime] = None) -> str:
    now = now or fa.now()
    if revocation is not None:
        return STATE_REVOKED
    if _aware(grant.expires_at) <= now:
        return STATE_EXPIRED
    return STATE_SCHEDULED if _aware(grant.starts_at) > now else STATE_ACTIVE


# ----------------------------- limits (OD-31: the mechanism, off, without values) -----------------------------

def _validate_limits(limits) -> Optional[str]:
    if limits is None:
        return None
    if not settings.financial_delegation_limits_enabled:
        raise OperationError(422, "limits-not-enabled")
    if not isinstance(limits, dict) or not limits or set(limits) - set(LIMIT_KEYS):
        raise OperationError(422, "limits-invalid")
    for key in ("max_amount_cents_per_use", "max_uses", "max_total_cents"):
        if key in limits and (not isinstance(limits[key], int) or isinstance(limits[key], bool) or limits[key] < 1):
            raise OperationError(422, "limits-invalid")
    if "requires_approval" in limits and not isinstance(limits["requires_approval"], bool):
        raise OperationError(422, "limits-invalid")
    if "shift" in limits:
        shift = limits["shift"]
        try:
            ok = (isinstance(shift, dict) and set(shift) == {"weekdays", "from", "to"}
                  and isinstance(shift["weekdays"], list) and shift["weekdays"]
                  and all(isinstance(d, int) and 0 <= d <= 6 for d in shift["weekdays"])
                  and time.fromisoformat(shift["from"]) < time.fromisoformat(shift["to"]))
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise OperationError(422, "limits-invalid")
    return json.dumps(limits, sort_keys=True)


def requires_approval(grant: FinancialDelegation) -> bool:
    limits = limits_of(grant) if settings.financial_delegation_limits_enabled else None
    return bool(limits and limits.get("requires_approval"))


def check_limits(db: Session, grant: FinancialDelegation, amount_cents: int, now: Optional[datetime] = None) -> None:
    """Refuse a use the grant's own limits do not admit. With the mechanism off (production) no grant has limits and
    this checks nothing."""
    limits = limits_of(grant) if settings.financial_delegation_limits_enabled else None
    if not limits:
        return
    now = now or fa.now()
    cap = limits.get("max_amount_cents_per_use")
    if cap is not None and amount_cents > cap:
        raise OperationError(403, "delegation-limit-exceeded", limit="max_amount_cents_per_use")
    if (limits.get("max_uses") is not None or limits.get("max_total_cents") is not None) \
            and db.get_bind().dialect.name == "postgresql":
        # H16-10 (2026-12-22): the uses are COUNTED and then compared — and the only lock a financial write holds is
        # its own order's row, so N simultaneous uses on N different orders each counted the uses before any other
        # committed and all passed. The uses of ONE delegation are now counted one writer at a time: a transaction
        # lock on the delegation (an advisory lock — the grant is append-only: no runtime role may lock its row),
        # taken AFTER the order's row lock by every writer (one order, so no cycle), released with the transaction.
        from sqlalchemy import text
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                   {"k": f"financial-delegation:{grant.id}"})
    used, moved = db.query(func.count(FinancialRecord.id), func.coalesce(func.sum(FinancialRecord.amount_cents), 0)
                           ).filter(FinancialRecord.delegation_id == grant.id,
                                    FinancialRecord.record_type != "settlement").one()
    if limits.get("max_uses") is not None and used + 1 > limits["max_uses"]:
        raise OperationError(403, "delegation-limit-exceeded", limit="max_uses")
    if limits.get("max_total_cents") is not None and int(moved) + amount_cents > limits["max_total_cents"]:
        raise OperationError(403, "delegation-limit-exceeded", limit="max_total_cents")
    shift = limits.get("shift")
    if shift:
        from PE.commerce.services import branches
        zone = ZoneInfo(branches.settings_of(db, str(grant.shop_id)).get("timezone") or "Africa/Nairobi")
        local = now.astimezone(zone)
        if local.weekday() not in shift["weekdays"] or not (
                time.fromisoformat(shift["from"]) <= local.time().replace(tzinfo=None) < time.fromisoformat(shift["to"])):
            raise OperationError(403, "delegation-limit-exceeded", limit="shift")


# ----------------------------- granting -----------------------------

def grant(db: Session, authority: Authority, *, staff_user_uuid: str, actions: list[str], expires_at: datetime,
          reason: Optional[str], starts_at: Optional[datetime] = None, limits=None) -> FinancialDelegation:
    """POST /shops/{shop_id}/financial-delegations — the route's engine already admitted ``staff.delegation.grant``
    for this caller; everything a grant must satisfy is checked again here."""
    now = fa.now()
    approved = fa.current(db)                             # the Owner-approved authority in force (the database's)
    if authority.role != perms.MANAGER or authority.membership_id is None or authority.shop_id is None \
            or fa.evaluate(fa.GRANT, authority.role, approved) != perms.ALLOWED:
        raise OperationError(403, "permission-denied", permission=fa.GRANT)      # the Owner and Staff never grant
    if not isinstance(actions, list) or not actions or len(set(actions)) != len(actions):
        raise OperationError(422, "actions-invalid")
    for action in actions:
        if action in (fa.GRANT, fa.REVOKE, fa.READ):
            raise OperationError(403, "onward-delegation-refused", action=action)
        if action not in fa.PAYMENT_ACTIONS:
            raise OperationError(422, "action-unknown", action=str(action)[:80])
        if not fa.delegable(action, approved):            # not held outright by the Manager, or not lendable
            raise OperationError(403, "delegation-wider-than-authority", action=action)
    reason = _reason(reason)
    starts_at = _aware(starts_at) if starts_at is not None else now
    expires_at = _aware(expires_at)
    if expires_at is None or expires_at <= starts_at or expires_at <= now:
        raise OperationError(422, "window-invalid")
    granter = db.query(Membership).filter(Membership.id == authority.membership_id).one_or_none()
    if granter is None or not memberships.in_force(granter, now) or granter.role != perms.MANAGER:
        raise OperationError(403, "permission-denied", permission=fa.GRANT)
    if granter.ends_at is not None and _aware(granter.ends_at) < expires_at:
        raise OperationError(422, "window-exceeds-membership")
    if staff_user_uuid == authority.user_uuid:
        raise OperationError(422, "recipient-not-staff")
    recipient = memberships.shop_authority(db, staff_user_uuid, authority.shop_id)
    if recipient is None or recipient.role != perms.STAFF or recipient.membership_id is None:
        raise OperationError(422, "recipient-not-staff")
    row = FinancialDelegation(
        business_id=authority.business_id, shop_id=authority.shop_id, granted_by=authority.user_uuid,
        granter_membership_id=authority.membership_id, staff_user_uuid=staff_user_uuid,
        staff_membership_id=recipient.membership_id, actions=json.dumps(sorted(actions)), starts_at=starts_at,
        expires_at=expires_at, reason=reason, limits=_validate_limits(limits), created_at=now)
    db.add(row)
    try:
        db.commit()
    except (IntegrityError, DBAPIError):
        db.rollback()
        raise OperationError(403, "delegation-refused")   # the database's own judgement (core/rls_financial.py)
    db.refresh(row)
    return row


def _of_shop(db: Session, authority: Authority, delegation_id: str) -> FinancialDelegation:
    row = db.query(FinancialDelegation).filter(FinancialDelegation.id == delegation_id,
                                               FinancialDelegation.shop_id == authority.shop_id).one_or_none()
    if row is None:
        raise OperationError(404, "not-found")
    return row


def revoke(db: Session, authority: Authority, delegation_id: str, reason: Optional[str]) -> FinancialDelegation:
    """The Owner, or a Manager covering the shop who may grant, ends a delegation early: who, when, why — once."""
    if authority.role not in (perms.OWNER, perms.MANAGER) \
            or fa.evaluate(fa.REVOKE, authority.role, fa.current(db)) != perms.ALLOWED:
        raise OperationError(403, "permission-denied", permission=fa.REVOKE)
    row = _of_shop(db, authority, delegation_id)
    reason = _reason(reason)
    if revocation_of(db, str(row.id)) is not None:
        raise OperationError(409, "delegation-already-revoked")
    if _aware(row.expires_at) <= fa.now():
        raise OperationError(409, "delegation-expired")
    db.add(FinancialDelegationRevocation(
        delegation_id=str(row.id), business_id=row.business_id, shop_id=row.shop_id, revoked_by=authority.user_uuid,
        revoked_role=authority.role, cause=REVOCATION_BY_PERSON, reason=reason, revoked_at=fa.now()))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OperationError(409, "delegation-already-revoked")
    except DBAPIError:
        db.rollback()
        raise OperationError(403, "delegation-refused")
    return row


# ----------------------------- every use -----------------------------

def usable(db: Session, authority: Authority, action: str,
           now: Optional[datetime] = None) -> tuple[Optional[FinancialDelegation], str]:
    """(the delegation ``authority`` — a Staff member — may use for ``action`` in its shop RIGHT NOW, "") or
    (None, why not). Called on every request; reads the grant, its revocation and the memberships afresh."""
    now = now or fa.now()
    if authority.role != perms.STAFF or authority.membership_id is None or authority.shop_id is None \
            or action not in fa.PAYMENT_ACTIONS:
        return None, "delegation-required"
    rows = db.query(FinancialDelegation).filter(
        FinancialDelegation.shop_id == authority.shop_id, FinancialDelegation.staff_user_uuid == authority.user_uuid,
        FinancialDelegation.business_id == authority.business_id).order_by(FinancialDelegation.expires_at).all()
    why = "delegation-required"
    approved = fa.current(db)
    rank = {"delegation-required": 0, "delegation-not-started": 1, "delegation-expired": 2,
            "delegation-revoked": 3, "delegation-granter-ended": 4, "delegation-wider-than-authority": 5}
    rows = [row for row in rows if action in actions_of(row)]
    revoked = revocations_of(db, [str(row.id) for row in rows])       # one read, not one per grant (H17-C2)
    for row in rows:
        current = state(row, revoked.get(str(row.id)), now)
        reason = {STATE_REVOKED: "delegation-revoked", STATE_EXPIRED: "delegation-expired",
                  STATE_SCHEDULED: "delegation-not-started"}.get(current)
        if reason is None and str(row.staff_membership_id) != str(authority.membership_id):
            reason = "delegation-required"                 # granted to a membership that is no longer this one
        if reason is None and not fa.delegable(action, approved):
            reason = "delegation-wider-than-authority"     # the Manager no longer holds what it lent
        if reason is None and not _granter_in_force(db, row, now):
            reason = "delegation-granter-ended"
        if reason is None:
            return row, ""
        if rank[reason] > rank[why]:
            why = reason
    return None, why


def _granter_in_force(db: Session, row: FinancialDelegation, now: datetime) -> bool:
    """Is the granting Manager's membership still in force? The Staff member's own view of the data does not
    include another person's membership — neither its database policies (PostgreSQL) nor the scoped ORM layer
    (core/tenancy.py). So: on PostgreSQL, under a verified principal, the database answers through its owner-owned
    view of THIS principal's usable delegations (core/rls_financial.py); otherwise ONE fixed statement reads the one
    fact needed — "membership <id> is a Manager membership in force" — and nothing else of that membership."""
    from PE.commerce.core import tenancy
    postgres = db.get_bind().dialect.name == "postgresql"
    scope = tenancy.scope_of(db)
    if postgres and scope is not None and scope.principal is not None:
        return db.execute(text("SELECT 1 FROM commerce_financial_delegations_in_force WHERE delegation_id = :d"),
                          {"d": str(row.id)}).first() is not None
    from datetime import timezone
    at = now if postgres else now.astimezone(timezone.utc).replace(tzinfo=None)     # SQLite stores naive UTC
    return db.execute(text(
        "SELECT 1 FROM memberships m WHERE m.id = :m AND m.role = 'manager' AND m.revoked_at IS NULL "
        "AND m.suspended_at IS NULL AND (m.ends_at IS NULL OR m.ends_at > :at)"),
        {"m": str(row.granter_membership_id), "at": at}).first() is not None


# ----------------------------- reads -----------------------------

PAGE_MAX = 200                  # the most delegations one list answer carries (the bound the lists always had)


def outs(db: Session, rows: list[FinancialDelegation], *, with_uses: bool = False) -> list[dict]:
    """The payloads of a PAGE of delegations, in the order given. H17-C2 (2026-12-23): the revocations — and, with
    ``with_uses``, the uses — of the whole page are read in ONE statement each; it was one (two) per delegation."""
    if not rows:
        return []
    ids = [str(row.id) for row in rows]
    revoked = revocations_of(db, ids)
    uses: dict[str, list[dict]] = {i: [] for i in ids}
    if with_uses:
        for r in db.query(FinancialRecord).filter(FinancialRecord.delegation_id.in_(ids)).order_by(
                FinancialRecord.delegation_id, FinancialRecord.created_at, FinancialRecord.seq).all():
            uses[str(r.delegation_id)].append({
                "record_id": str(r.id), "shop_order_id": str(r.shop_order_id), "record_type": r.record_type,
                "permission": r.permission, "amount_cents": int(r.amount_cents), "currency": r.currency,
                "correlation_id": r.correlation_id, "at": r.created_at})
    now, out_ = fa.now(), []
    for row in rows:
        revocation = revoked.get(str(row.id))
        out_.append({
            "id": str(row.id), "business_id": str(row.business_id), "shop_id": str(row.shop_id),
            "granted_by": row.granted_by, "staff_user_uuid": row.staff_user_uuid, "actions": actions_of(row),
            "starts_at": row.starts_at, "expires_at": row.expires_at, "reason": row.reason,
            "limits": limits_of(row), "state": state(row, revocation, now), "created_at": row.created_at,
            "classification": row.classification,
            "revocation": None if revocation is None else {
                "revoked_by": revocation.revoked_by, "revoked_role": revocation.revoked_role,
                "cause": revocation.cause, "reason": revocation.reason, "revoked_at": revocation.revoked_at},
            "uses": uses[str(row.id)] if with_uses else None})
    return out_


def out(db: Session, row: FinancialDelegation, *, with_uses: bool = False) -> dict:
    """One delegation's payload: the page of one (``outs`` is the only implementation)."""
    return outs(db, [row], with_uses=with_uses)[0]


def _in_state(q, state_filter: Optional[str], now: datetime):
    """``state`` (above) as a condition of the QUERY. H17-C2: the filter was applied in Python to the newest 200
    rows, so a shop with more delegations than that was answered an incomplete — possibly empty — list of the state
    it asked for, with nothing to say so."""
    if state_filter is None:
        return q
    from sqlalchemy import exists
    revoked = exists().where(FinancialDelegationRevocation.delegation_id == FinancialDelegation.id)
    if state_filter == STATE_REVOKED:
        return q.filter(revoked)
    q = q.filter(~revoked)
    if state_filter == STATE_EXPIRED:
        return q.filter(FinancialDelegation.expires_at <= now)
    q = q.filter(FinancialDelegation.expires_at > now)
    if state_filter == STATE_SCHEDULED:
        return q.filter(FinancialDelegation.starts_at > now)
    if state_filter == STATE_ACTIVE:
        return q.filter(FinancialDelegation.starts_at <= now)
    raise OperationError(422, "state-unknown")


def _page(db: Session, q, *, limit: Optional[int], cursor: Optional[str], with_uses: bool):
    """Newest first (created_at DESC, id) — the order the lists always had — one page of at most PAGE_MAX, and the
    cursor of the next when there is more: a list longer than a page is no longer cut without a word."""
    from sqlalchemy import and_, or_

    from PE.commerce.services import operations
    size = operations.page_size(limit, default=PAGE_MAX, maximum=PAGE_MAX)
    anchor = operations.decode_cursor(cursor, 2)
    if anchor is not None:
        try:
            at = datetime.fromisoformat(anchor[0])
        except ValueError:
            raise OperationError(422, "cursor-invalid")
        q = q.filter(or_(FinancialDelegation.created_at < at,
                         and_(FinancialDelegation.created_at == at, FinancialDelegation.id > anchor[1])))
    rows = q.order_by(FinancialDelegation.created_at.desc(), FinancialDelegation.id).limit(size + 1).all()
    page = rows[:size]
    next_cursor = operations.encode_cursor(page[-1].created_at.isoformat(), page[-1].id) \
        if len(rows) > size and page else None
    return outs(db, page, with_uses=with_uses), next_cursor


def shop_delegations(db: Session, authority: Authority, *, state_filter: Optional[str] = None,
                     limit: Optional[int] = None, cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    """The shop's delegations, newest first: (a page, the next page's cursor or None)."""
    q = _in_state(db.query(FinancialDelegation).filter(FinancialDelegation.shop_id == authority.shop_id),
                  state_filter, fa.now())
    return _page(db, q, limit=limit, cursor=cursor, with_uses=False)


def shop_delegation(db: Session, authority: Authority, delegation_id: str) -> dict:
    return out(db, _of_shop(db, authority, delegation_id), with_uses=True)


def mine(db: Session, user_uuid: str, *, shop_id: Optional[str] = None, limit: Optional[int] = None,
         cursor: Optional[str] = None) -> tuple[list[dict], Optional[str]]:
    """The delegations the signed-in person RECEIVED (its own records), newest first, with its own uses: (a page,
    the next page's cursor or None). ``shop_id``: those of one shop only — asked of the DATABASE (the caller used to
    filter the newest 200 of every shop, so one shop's could be missing)."""
    q = db.query(FinancialDelegation).filter(FinancialDelegation.staff_user_uuid == user_uuid)
    if shop_id is not None:
        q = q.filter(FinancialDelegation.shop_id == shop_id)
    return _page(db, q, limit=limit, cursor=cursor, with_uses=True)
