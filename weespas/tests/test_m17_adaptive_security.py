"""M17 closure (2026-12-24, §11; AC-17C-4 / AC-17C-5) — the adaptive-security policy engine
(services/adaptive_security.py) on an isolated SQLite store.

    AS-1  the shipped policy is SIMULATION with no threshold set: every rule monitors only, nothing is applied
    AS-2  graduated actions under a TEST policy (test thresholds, labelled): below → monitor; at → the rule's action;
          every decision names policy + version, mode, evidence category, scope, reason and recovery
    AS-3  simulation never applies; enforcement-test applies to SYNTHETIC subjects only; operational without an
          activation record is refused (recorded as simulation)
    AS-4  authority and financial operations: an automated response at most HOLDS them, never performs / approves;
          a hold or restriction always requires a person's review
    AS-5  lock-out resistance: failures driven against an ACCOUNT never revoke or restrict that account
    AS-6  review loop: a person's review lifts or upholds; a false positive ends the restriction and is counted;
          a test-only review is accepted for an enforcement-test decision only
    AS-7  the real sign-in path records a simulation decision on a failed password, stores no address, and the
          answer is unchanged (401)
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.database import Base
from PE.weespas.models.security_events import AdaptiveSecurityDecision
from PE.weespas.services import adaptive_security as AS


@pytest.fixture
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


REC = "sign in with a code sent to the account's own phone"
TEST_POLICY = AS.Policy("test-adaptive", 7, AS.ENFORCEMENT_TEST, (                    # TEST thresholds, not proposals
    AS.Rule("auth.failed_login", "credential_failures", AS.RESTRICT, "account", REC, threshold=3),
    AS.Rule("session.token_anomaly", "session_integrity", AS.REVOKE_SESSION, "session", "sign in again", threshold=1),
    AS.Rule("finance.unusual_operation", "financial_risk", AS.RESTRICT, "operation", "a person reviews", threshold=1),
    AS.Rule("authority.unusual_change", "authority_risk", AS.RESTRICT, "operation", "a person reviews", threshold=1),
    AS.Rule("api.abuse", "request_abuse", AS.RESTRICT, "source", "wait, then retry", threshold=2),
), test_only=True)


def test_as1_the_shipped_policy_simulates_and_only_monitors(db):
    p = AS.DEFAULT_POLICY
    assert p.mode == AS.SIMULATION and p.activation is None
    assert all(r.threshold is None for r in p.rules)                    # no invented threshold
    for r in p.rules:
        out = AS.decide(db, p, signal=r.signal, subject_kind="session", subject_ref="s1", count=10_000,
                        operation="finance.payout" if r.signal.startswith("finance") else None)
        assert out.action == AS.MONITOR and out.applied is False
        assert "NEEDS OWNER DECISION" in out.decision.reason
    assert AS.decide(db, p, signal="nothing.known", subject_kind="session", subject_ref="s1") is None


def test_as2_graduated_and_attributable(db):
    below = AS.decide(db, TEST_POLICY, signal="session.token_anomaly", subject_kind="session", subject_ref="s1",
                      count=0, synthetic=True)
    at = AS.decide(db, TEST_POLICY, signal="session.token_anomaly", subject_kind="session", subject_ref="s1",
                   count=1, synthetic=True)
    assert (below.action, at.action) == (AS.MONITOR, AS.REVOKE_SESSION)
    d = at.decision
    assert (d.policy_id, d.policy_version, d.mode, d.evidence_category) == ("test-adaptive", 7, AS.ENFORCEMENT_TEST,
                                                                            "session_integrity")
    assert d.scope.startswith("session:") and d.recovery == "sign in again" and "threshold 1" in d.reason


def test_as3_modes(db):
    assert AS.decide(db, TEST_POLICY, signal="api.abuse", subject_kind="source", subject_ref="src:a", count=5,
                     synthetic=False).applied is False                   # enforcement-test: a real subject untouched
    hit = AS.decide(db, TEST_POLICY, signal="api.abuse", subject_kind="source", subject_ref="src:b", count=5,
                    synthetic=True)
    assert hit.applied is True and hit.decision.review_required == 1
    sim = AS.Policy("p", 1, AS.SIMULATION, TEST_POLICY.rules, test_only=True)
    assert AS.decide(db, sim, signal="api.abuse", subject_kind="source", subject_ref="src:c", count=5).applied is False
    unactivated = AS.Policy("p", 2, AS.OPERATIONAL, TEST_POLICY.rules, test_only=True)
    out = AS.decide(db, unactivated, signal="api.abuse", subject_kind="source", subject_ref="src:d", count=5)
    assert out.decision.mode == AS.SIMULATION and out.applied is False and "activation" in out.decision.reason


@pytest.mark.parametrize("operation", ["finance.payout", "finance.refund", "staff.role_grant", "shop.member_role_change"])
def test_as4_authority_and_money_are_at_most_held_for_a_person(db, operation):
    signal = "finance.unusual_operation" if operation.startswith("finance") else "authority.unusual_change"
    out = AS.decide(db, TEST_POLICY, signal=signal, subject_kind="account", subject_ref="acct-1", count=9,
                    operation=operation, synthetic=True)
    assert out.action == AS.HOLD and out.decision.review_required == 1
    assert out.decision.operation_class in (AS.FINANCIAL, AS.AUTHORITY)
    assert "capped" in out.decision.reason
    assert not hasattr(AS, "approve") and not hasattr(AS, "perform")    # no automated approval path exists


def test_as5_failures_against_an_account_never_lock_the_account(db):
    out = AS.decide(db, TEST_POLICY, signal="auth.failed_login", subject_kind="account", subject_ref="victim",
                    count=1_000, synthetic=True)
    assert out.action == AS.STEP_UP and out.decision.scope.startswith("source:")
    assert AS.active_restrictions(db, subject_kind="account", subject_ref="victim") == []
    assert "never locks the account" in out.decision.reason and REC in out.decision.recovery


def test_as6_reviews_end_false_positives_and_are_counted(db):
    hit = AS.decide(db, TEST_POLICY, signal="api.abuse", subject_kind="source", subject_ref="src:x", count=3,
                    synthetic=True)
    assert [d.id for d in AS.active_restrictions(db, subject_kind="source", subject_ref="src:x")] == [hit.decision.id]
    AS.review(db, hit.decision.id, reviewer_ref="TEST-ONLY reviewer", outcome="false_positive", test_only=True)
    assert AS.active_restrictions(db, subject_kind="source", subject_ref="src:x") == []
    assert AS.false_positive_report(db) == {"test-adaptive@v7": {"reviewed": 1, "false_positive": 1}}
    sim = AS.decide(db, AS.DEFAULT_POLICY, signal="auth.failed_login", subject_kind="source", subject_ref="src:y")
    with pytest.raises(ValueError, match="enforcement-test"):
        AS.review(db, sim.decision.id, reviewer_ref="TEST-ONLY reviewer", outcome="upheld", test_only=True)
    with pytest.raises(ValueError):
        AS.review(db, hit.decision.id, reviewer_ref="x", outcome="guilty")
    with pytest.raises(ValueError):
        AS.Rule("x", "y", AS.MONITOR, "source", "  ")                    # a rule without a recovery path


def test_as7_the_sign_in_path_records_a_simulation_decision_and_no_address(db):
    AS.observe_failed_sign_in(db, identifier="email:a@b.test", client_ip="203.0.113.9", key=b"k" * 32)
    rows = db.query(AdaptiveSecurityDecision).all()
    assert len(rows) == 1 and rows[0].mode == AS.SIMULATION and rows[0].applied == 0
    assert rows[0].action == AS.MONITOR and rows[0].subject_ref.startswith("src:")
    assert "203.0.113.9" not in " ".join(str(v) for v in vars(rows[0]).values())
