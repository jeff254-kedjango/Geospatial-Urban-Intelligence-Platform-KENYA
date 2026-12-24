"""M17 closure (2026-12-24, assignment §11; 24 §4.4, AC-17C-4 / AC-17C-5) — the adaptive-security policy engine.

GRADUATED responses, never a verdict: an observed signal (a failed sign-in, a refused assertion, a drift finding …) is
weighed by a VERSIONED, configurable policy and yields exactly one of

    allow · monitor · step_up (re-authentication) · revoke_session (+ re-authentication + notice) ·
    hold_operation (a high-risk operation waits for a person) · restrict (a proportionate, documented restriction)

recorded as an ``adaptive_security_decisions`` row (append-only; models/security_events.py) with the policy id and
version, mode, signal, evidence CATEGORY, subject, operation class, action, scope, reason, RECOVERY path and whether a
person must review it. A score or a model output is never treated as guilt: a decision names its evidence category and
its policy rule, and every hold or restriction requires a person's review (``review`` — upheld / false_positive /
modified / lifted), which is how false positives are found and counted (``false_positive_report``).

MODES (one per policy):
  simulation        decisions are recorded, NOTHING is applied (the default; the shipped policy) — integrated at the
                    real sign-in path (services/auth_service.py) so its behaviour can be measured before activation;
  enforcement_test  decisions are APPLIED only to synthetic subjects (development data) in an isolated test run;
  operational       needs an activation record naming the Owner decision that approved the thresholds
                    (``Policy.activation``) — engineering never creates one; without it the engine refuses and records
                    a simulation decision instead.

Hard rules (code and database CHECKs, tests/test_m17_adaptive_security.py):
  * authority changes and financial operations are never performed or approved by an automated response — the most an
    automated response does to them is HOLD them for a person (AC-17C-5);
  * lock-out resistance: a signal an attacker can drive against someone else (failures against an account) never
    restricts or revokes that ACCOUNT — it acts on the source / session, and the owner's recovery path (a code to the
    owner's own phone) stays open;
  * no invented thresholds: the shipped policy's rules carry ``threshold=None`` (NEEDS OWNER DECISION) — such a rule
    can only MONITOR. Test thresholds exist only in test policies, labelled so.
"""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import logging
from typing import Optional

from sqlalchemy.orm import Session

from PE.weespas.models.security_events import (AdaptiveSecurityDecision, AdaptiveSecurityReview, REVIEW_OUTCOMES,
                                               SECURITY_ACTIONS, SECURITY_MODES)

logger = logging.getLogger("pe.security.adaptive")

SIMULATION, ENFORCEMENT_TEST, OPERATIONAL = SECURITY_MODES
ALLOW, MONITOR, STEP_UP, REVOKE_SESSION, HOLD, RESTRICT = SECURITY_ACTIONS
LADDER = {a: i for i, a in enumerate(SECURITY_ACTIONS)}

# ---- the ACTION CLASSIFICATION (proposal — assignment §11; the Owner confirms it with the thresholds) ---------------
ROUTINE, SENSITIVE, AUTHORITY, FINANCIAL = "routine", "sensitive", "authority", "financial"
OPERATION_CLASSES: dict[str, str] = {
    "auth.sign_in": ROUTINE, "auth.code_request": ROUTINE, "session.use": ROUTINE,
    "account.phone_change": SENSITIVE, "account.email_change": SENSITIVE, "account.password_change": SENSITIVE,
    "account.recovery": SENSITIVE, "documents.download": SENSITIVE,
    "shop.member_role_change": AUTHORITY, "staff.role_grant": AUTHORITY, "owner.decision": AUTHORITY,
    "building.reviewer_designation": AUTHORITY,
    "finance.payout": FINANCIAL, "finance.refund": FINANCIAL, "finance.delegation": FINANCIAL,
    "payment.capture": FINANCIAL,
}
# what an automated response may do at most, per class (authority / financial: HOLD for a person, never perform)
CEILING = {ROUTINE: RESTRICT, SENSITIVE: HOLD, AUTHORITY: HOLD, FINANCIAL: HOLD}
# signals an attacker can drive against SOMEONE ELSE: never restrict / revoke the targeted account on them alone
ATTACKER_DRIVABLE = frozenset({"auth.failed_login", "auth.failed_code", "auth.code_flood"})


class PolicyNotActive(RuntimeError):
    """An operational policy without an activation record: refused (recorded as simulation instead)."""


@dataclasses.dataclass(frozen=True)
class Rule:
    signal: str
    evidence_category: str
    action: str
    scope: str                         # source | session | account | operation
    recovery: str
    threshold: Optional[int] = None    # None: NEEDS OWNER DECISION — the rule can only monitor
    window_s: Optional[int] = None

    def __post_init__(self):
        if self.action not in SECURITY_ACTIONS:
            raise ValueError(f"unknown action {self.action}")
        if self.scope not in ("source", "session", "account", "operation"):
            raise ValueError(f"unknown scope {self.scope}")
        if not self.recovery.strip():
            raise ValueError("every rule documents its recovery path")


@dataclasses.dataclass(frozen=True)
class Policy:
    id: str
    version: int
    mode: str
    rules: tuple[Rule, ...]
    activation: Optional[str] = None   # operational only: the Owner decision approving the thresholds (never invented)
    test_only: bool = False            # a test policy (its thresholds are test values, never proposals)

    def __post_init__(self):
        if self.mode not in SECURITY_MODES:
            raise ValueError(f"unknown mode {self.mode}")

    def rule(self, signal: str) -> Optional[Rule]:
        return next((r for r in self.rules if r.signal == signal), None)


_RECOVER_CODE = "sign in with a code sent to the account's own phone (the documented recovery path)"
# The SHIPPED policy: simulation; no threshold is set (NEEDS OWNER DECISION, owner-decision register OD-43) — every
# rule monitors only. The ACTIONS named are the proposal the Owner confirms with the thresholds.
DEFAULT_POLICY = Policy("pe-adaptive", 1, SIMULATION, (
    Rule("auth.failed_login", "credential_failures", STEP_UP, "source", _RECOVER_CODE),
    Rule("auth.failed_code", "code_failures", STEP_UP, "source", _RECOVER_CODE),
    Rule("session.token_anomaly", "session_integrity", REVOKE_SESSION, "session",
         "sign in again; the person is notified of the revoked session"),
    Rule("finance.unusual_operation", "financial_risk", HOLD, "operation",
         "a person reviews the held operation and releases or refuses it"),
    Rule("authority.unusual_change", "authority_risk", HOLD, "operation",
         "a person reviews the held change and applies or refuses it"),
))


@dataclasses.dataclass
class Outcome:
    decision: AdaptiveSecurityDecision
    action: str
    applied: bool


def subject_digest(value: str, key: bytes) -> str:
    """A keyed digest for a SOURCE (an address is never stored)."""
    return "src:" + hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:32]


def classify(operation: Optional[str]) -> str:
    if not operation:
        return ROUTINE
    if operation in OPERATION_CLASSES:
        return OPERATION_CLASSES[operation]
    head = operation.split(".", 1)[0]
    return {"finance": FINANCIAL, "payment": FINANCIAL, "authority": AUTHORITY}.get(head, SENSITIVE)


def decide(db: Session, policy: Policy, *, signal: str, subject_kind: str, subject_ref: str, count: int = 1,
           operation: Optional[str] = None, synthetic: bool = False) -> Optional[Outcome]:
    """Weigh one signal; record and return the decision (None: no rule — allow, nothing recorded). Does not commit."""
    rule = policy.rule(signal)
    if rule is None:
        return None
    mode = policy.mode
    notes = []
    if mode == OPERATIONAL and not policy.activation:
        notes.append("operational policy without an activation record — recorded as simulation")
        mode = SIMULATION
    op_class = classify(operation)
    if rule.threshold is None:
        action = MONITOR
        notes.append("threshold not set (NEEDS OWNER DECISION) — monitor only")
    elif count >= rule.threshold:
        action = rule.action
    else:
        action = MONITOR
    scope_kind = rule.scope
    # lock-out resistance: an attacker-drivable signal never revokes / restricts the targeted ACCOUNT
    if signal in ATTACKER_DRIVABLE and subject_kind == "account" and LADDER[action] >= LADDER[REVOKE_SESSION]:
        action, scope_kind = STEP_UP, "source"
        notes.append("attacker-drivable signal: acts on the source, never locks the account")
    # the ceiling of the operation's class (authority / financial: at most HOLD for a person)
    ceiling = CEILING[op_class]
    if LADDER[action] > LADDER[ceiling]:
        notes.append(f"{op_class} operation: capped at {ceiling}")
        action = ceiling
    review_required = action in (HOLD, RESTRICT)
    applied = mode == OPERATIONAL or (mode == ENFORCEMENT_TEST and synthetic)
    if action in (ALLOW, MONITOR):
        applied = False                    # nothing to apply
    reason = (f"policy {policy.id} v{policy.version} rule {signal}: count {count}"
              + (f" ≥ threshold {rule.threshold}" if rule.threshold is not None and count >= rule.threshold else "")
              + ("; " + "; ".join(notes) if notes else ""))
    row = AdaptiveSecurityDecision(
        policy_id=policy.id, policy_version=policy.version, mode=mode, signal=signal,
        evidence_category=rule.evidence_category, subject_kind=subject_kind, subject_ref=subject_ref[:128],
        operation_class=op_class, action=action, applied=int(applied),
        scope=f"{scope_kind}:{operation or subject_ref}"[:160], reason=reason[:2000], recovery=rule.recovery,
        review_required=int(review_required), synthetic=int(bool(synthetic)))
    db.add(row)
    db.flush()
    logger.info("security.adaptive policy=%s v%s mode=%s signal=%s action=%s applied=%s review=%s", policy.id,
                policy.version, mode, signal, action, applied, review_required)
    return Outcome(decision=row, action=action, applied=applied)


def review(db: Session, decision_id: str, *, reviewer_ref: str, outcome: str, note: str = "",
           test_only: bool = False) -> AdaptiveSecurityReview:
    """A person's review (append-only). A test-only review is accepted only for an enforcement-test decision."""
    if outcome not in REVIEW_OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(REVIEW_OUTCOMES)}")
    d = db.get(AdaptiveSecurityDecision, decision_id)
    if d is None:
        raise LookupError("no such decision")
    if test_only and d.mode != ENFORCEMENT_TEST:
        raise ValueError("a test-only review applies to an enforcement-test decision only")
    if not (reviewer_ref or "").strip():
        raise ValueError("a review names its reviewer")
    r = AdaptiveSecurityReview(decision_id=decision_id, reviewer_ref=reviewer_ref.strip()[:128], outcome=outcome,
                               note=(note or "")[:2000] or None, test_only=int(bool(test_only)))
    db.add(r)
    db.flush()
    return r


def active_restrictions(db: Session, *, subject_kind: str, subject_ref: str) -> list[AdaptiveSecurityDecision]:
    """Applied holds / restrictions of a subject not lifted or found false by a review."""
    rows = (db.query(AdaptiveSecurityDecision)
            .filter(AdaptiveSecurityDecision.subject_kind == subject_kind,
                    AdaptiveSecurityDecision.subject_ref == subject_ref,
                    AdaptiveSecurityDecision.applied == 1,
                    AdaptiveSecurityDecision.action.in_((HOLD, RESTRICT))).all())
    ended = {r.decision_id for r in db.query(AdaptiveSecurityReview.decision_id)
             .filter(AdaptiveSecurityReview.outcome.in_(("lifted", "false_positive")))}
    return [d for d in rows if d.id not in ended]


def false_positive_report(db: Session) -> dict:
    """Per policy version: decisions reviewed and found false positives (the review loop's measure)."""
    out: dict = {}
    for d, r in (db.query(AdaptiveSecurityDecision, AdaptiveSecurityReview)
                 .join(AdaptiveSecurityReview, AdaptiveSecurityReview.decision_id == AdaptiveSecurityDecision.id)):
        k = f"{d.policy_id}@v{d.policy_version}"
        e = out.setdefault(k, {"reviewed": 0, "false_positive": 0})
        e["reviewed"] += 1
        e["false_positive"] += int(r.outcome == "false_positive")
    return out


def observe_failed_sign_in(db: Session, *, identifier: str, client_ip: Optional[str], key: bytes) -> None:
    """The integration at the real sign-in path (services/auth_service.py), SIMULATION only: records what the
    shipped policy would decide for a failed password sign-in — never applies anything and never fails the request."""
    try:
        source = subject_digest(client_ip or "unknown", key)
        decide(db, DEFAULT_POLICY, signal="auth.failed_login", subject_kind="source", subject_ref=source,
               operation="auth.sign_in")
        db.commit()
    except Exception as exc:                                    # noqa: BLE001 — observation never breaks sign-in
        db.rollback()
        logger.warning("security.adaptive observe failed: %s", type(exc).__name__)
