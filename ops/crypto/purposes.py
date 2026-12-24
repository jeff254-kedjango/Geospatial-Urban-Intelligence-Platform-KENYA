"""M17-D closure (2026-12-24) — the cryptographic PURPOSES of PE and their versioned policies (ops/crypto/agility.py).

One policy per purpose; the consuming code names the purpose and never an algorithm. Changing what a purpose accepts
is a new policy VERSION here (plus keys) — no change in the code that signs or verifies. Integrated call paths
(real application code, not wrappers):

    attestation.location_consent   Weespas signs / Commerce verifies the account's shop_insights choice
                                   (weespas/routers/internal_commerce.py → commerce/services/weespas_client.py)
    statement.phone_visibility     Weespas signs the phone-grant proof (weespas/core/db_assertions.py); verified IN
                                   PostgreSQL by pe_auth.statement, which accepts RS256 only — the policy may list
                                   nothing else until the database verifier gains another algorithm
Not yet integrated (inventory rows say so): user session tokens (HS256), cross-service RS256 tokens, database identity
assertions (signed by ops/db/assertions.Signer with the same RS256 discipline), financial hash chains (SHA-256).
"""
from __future__ import annotations

from PE.ops.crypto.agility import ACCEPTED, DISABLED, PREFERRED, Policy, Rule

LOCATION_ATTESTATION = "attestation.location_consent"
PHONE_VISIBILITY_STATEMENT = "statement.phone_visibility"

POLICIES: dict[str, Policy] = {
    LOCATION_ATTESTATION: Policy(LOCATION_ATTESTATION, 1, (
        Rule("RS256", PREFERRED),
        Rule("ES256", DISABLED),           # the migration target once both sides hold ES256 keys (a new version)
        Rule("HS256", DISABLED),
    )),
    PHONE_VISIBILITY_STATEMENT: Policy(PHONE_VISIBILITY_STATEMENT, 1, (
        Rule("RS256", PREFERRED),          # pe_auth.statement verifies RS256 only
    )),
}

# The algorithms the PostgreSQL verifier (pe_auth.statement / establish) can check. A policy of a database-verified
# purpose may prefer nothing else (tested: ops/crypto/test_purposes.py).
DATABASE_VERIFIED = {PHONE_VISIBILITY_STATEMENT: ("RS256",)}


def policy(purpose: str) -> Policy:
    return POLICIES[purpose]


__all__ = ["POLICIES", "DATABASE_VERIFIED", "LOCATION_ATTESTATION", "PHONE_VISIBILITY_STATEMENT", "policy",
           "ACCEPTED"]
