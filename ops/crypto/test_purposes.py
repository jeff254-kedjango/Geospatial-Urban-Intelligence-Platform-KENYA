"""M17 closure (2026-12-24): the purpose registry (ops/crypto/purposes.py) is production-safe and a database-verified
purpose never prefers an algorithm PostgreSQL cannot check."""
from __future__ import annotations

from PE.ops.crypto import agility as AG
from PE.ops.crypto import purposes as PU


def test_every_purpose_policy_passes_the_production_check():
    for purpose, policy in PU.POLICIES.items():
        assert policy.purpose == purpose
        assert AG.check_production(policy) == [], purpose
        AG.KeyRing(policy, production=True)                # constructible in production


def test_a_database_verified_purpose_accepts_only_what_the_database_verifies():
    for purpose, algs in PU.DATABASE_VERIFIED.items():
        policy = PU.policy(purpose)
        assert policy.preferred() in algs
        accepted = {r.algorithm for r in policy.rules if policy.acceptable(r.algorithm)}
        assert accepted <= set(algs), (purpose, accepted)


def test_the_location_attestation_refuses_symmetric_and_not_yet_enabled_algorithms():
    policy = PU.policy(PU.LOCATION_ATTESTATION)
    assert policy.preferred() == "RS256"
    assert not policy.acceptable("HS256") and not policy.acceptable("ES256")
