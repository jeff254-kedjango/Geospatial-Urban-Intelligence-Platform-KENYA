"""M17-D6 / D8 follow-up — crypto-agility lifecycle, migration, rotation, revocation and downgrade tests
(ops/crypto/agility.py). Real keys from `cryptography`; no network; no database.

    CA-1  sign / verify with the preferred algorithm; claim checks (audience, expiry) unchanged
    CA-2  migration RS256 → ES256 with a dual-acceptance window: old tokens verify inside the window, are refused after;
          a new policy version is required (no going back silently); rollback is a newer version
    CA-3  rotation and revocation: a new kid signs, the old verifies until revoked, a revoked kid is refused at once;
          a kid is never reused
    CA-4  downgrade / confusion refused: alg "none", HS256 forged with the public key, a header alg that is not the
          key's, an algorithm the policy disables
    CA-5  production refuses a PROTOTYPE algorithm (ML-DSA-65) without OD-45 + independent review; development can
          exercise it, and its tokens are refused by a production ring
    CA-6  tagged digests: the algorithm travels with the hash; md5 / sha1 / unknown are refused
    CA-7  the deprecated / quantum-vulnerable report lists what a migration must work through
"""
from __future__ import annotations

import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from PE.ops.crypto import agility as C

NOW = 1_800_000_000.0


def _rsa(kid, **kw):
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return C.Key(kid=kid, alg="RS256", private=k, public=k.public_key(), **kw)


def _ec(kid, **kw):
    k = ec.generate_private_key(ec.SECP256R1())
    return C.Key(kid=kid, alg="ES256", private=k, public=k.public_key(), **kw)


def _policy(version, *rules):
    return C.Policy("assertion.phone_visibility", version, tuple(rules))


def _claims(exp_in=120):
    return {"iss": "weespas-api", "aud": "pe-db:commerce", "sub": "u-1", "exp": int(time.time()) + exp_in}


def test_ca1_sign_and_verify_with_the_claim_checks_unchanged():
    ring = C.KeyRing(_policy(1, C.Rule("RS256", C.PREFERRED)))
    ring.add(_rsa("k1"))
    tok = C.sign(ring, _claims())
    assert C.verify(ring, tok, audience="pe-db:commerce", issuer="weespas-api")["sub"] == "u-1"
    with pytest.raises(C.Refused):
        C.verify(ring, tok, audience="pe-db:twin")                         # audience still checked
    with pytest.raises(C.Refused):
        C.verify(ring, C.sign(ring, _claims(exp_in=-10)), audience="pe-db:commerce")   # expiry still checked


def test_ca2_migration_with_a_dual_acceptance_window_and_versioned_rollback():
    ring = C.KeyRing(_policy(1, C.Rule("RS256", C.PREFERRED)))
    ring.add(_rsa("rsa-1"))
    old = C.sign(ring, _claims())
    window_end = time.time() + 3600
    ring.add(_ec("ec-1"))
    ring.set_policy(_policy(2, C.Rule("ES256", C.PREFERRED), C.Rule("RS256", C.ACCEPTED, until=window_end)))
    new = C.sign(ring, _claims())
    assert C.verify(ring, new, audience="pe-db:commerce")["sub"] == "u-1"
    assert C.verify(ring, old, audience="pe-db:commerce")["sub"] == "u-1"           # inside the window
    with pytest.raises(C.Refused, match="not acceptable"):
        C.verify(ring, old, audience="pe-db:commerce", now=window_end + 1)          # after it
    with pytest.raises(C.PolicyError):
        ring.set_policy(_policy(1, C.Rule("RS256", C.PREFERRED)))                   # no silent going back
    ring.set_policy(_policy(3, C.Rule("RS256", C.PREFERRED), C.Rule("ES256", C.ACCEPTED)))   # rollback = v3
    assert C.verify(ring, C.sign(ring, _claims()), audience="pe-db:commerce")["sub"] == "u-1"


def test_ca3_rotation_and_revocation():
    ring = C.KeyRing(_policy(1, C.Rule("RS256", C.PREFERRED)))
    ring.add(_rsa("k1", not_before=0))
    before = C.sign(ring, _claims())
    ring.add(_rsa("k2", not_before=time.time() - 1))
    after = C.sign(ring, _claims())
    import jwt
    assert jwt.get_unverified_header(after)["kid"] == "k2"
    assert C.verify(ring, before, audience="pe-db:commerce")
    ring.revoke("k1")
    with pytest.raises(C.Refused, match="revoked"):
        C.verify(ring, before, audience="pe-db:commerce")
    assert C.verify(ring, after, audience="pe-db:commerce")
    with pytest.raises(C.PolicyError):
        ring.add(_rsa("k1"))                                                        # a kid is never reused


def test_ca4_downgrade_and_confusion_are_refused():
    import jwt
    ring = C.KeyRing(_policy(1, C.Rule("RS256", C.PREFERRED), C.Rule("ES256", C.DISABLED)))
    k = _rsa("k1")
    ring.add(k)
    ring.add(_ec("e1"))
    unsigned = jwt.encode(_claims(), None, algorithm="none", headers={"kid": "k1"})
    with pytest.raises(C.Refused, match="unsigned"):
        C.verify(ring, unsigned, audience="pe-db:commerce")
    pem = k.public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    # the classic confusion forgery: HS256 keyed with the (public) RSA key, built by hand (PyJWT itself refuses to)
    import base64, hashlib, hmac, json
    b = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()  # noqa: E731
    signing_input = f"{b(json.dumps({'alg': 'HS256', 'kid': 'k1'}).encode())}.{b(json.dumps(_claims()).encode())}"
    forged_hs = f"{signing_input}.{b(hmac.new(pem, signing_input.encode(), hashlib.sha256).digest())}"
    with pytest.raises(C.Refused, match="confusion"):
        C.verify(ring, forged_hs, audience="pe-db:commerce")
    with pytest.raises(C.Refused, match="not acceptable"):
        C.verify(ring, jwt.encode(_claims(), ring._keys["e1"].private, algorithm="ES256", headers={"kid": "e1"}),
                 audience="pe-db:commerce")
    with pytest.raises(C.PolicyError, match="confusion"):
        C.Policy("x", 1, (C.Rule("RS256", C.PREFERRED), C.Rule("HS256", C.ACCEPTED)))


def test_ca5_production_refuses_a_prototype_and_development_can_exercise_it():
    from cryptography.hazmat.primitives.asymmetric import mldsa
    pq = _policy(1, C.Rule("ML-DSA-65", C.PREFERRED))
    with pytest.raises(C.PolicyError, match="PROTOTYPE"):
        C.KeyRing(pq, production=True)
    with pytest.raises(C.PolicyError, match="PROTOTYPE"):
        C.KeyRing(C.Policy(pq.purpose, 1, pq.rules, approvals=("OD-45:not-a-review",)), production=True)
    dev = C.KeyRing(pq)
    k = mldsa.MLDSA65PrivateKey.generate()
    dev.add(C.Key(kid="pq-1", alg="ML-DSA-65", private=k, public=k.public_key()))
    tok = C.sign(dev, _claims())
    assert C.verify(dev, tok)["sub"] == "u-1"
    prod = C.KeyRing(_policy(1, C.Rule("RS256", C.PREFERRED)), production=True)
    prod.add(C.Key(kid="pq-1", alg="ML-DSA-65", public=k.public_key()))
    with pytest.raises(C.Refused):
        C.verify(prod, tok)                                                         # not acceptable in production


def test_ca6_tagged_digests_carry_their_algorithm():
    t = C.tagged_digest(b"receipt-body")
    assert t.startswith("sha256:") and C.verify_tagged(b"receipt-body", t) and not C.verify_tagged(b"x", t)
    for bad in ("md5:abcd", "sha1:abcd", "crc32:00", "abcd"):
        with pytest.raises(C.Refused):
            C.verify_tagged(b"x", bad)


def test_ca7_the_deprecated_report_lists_what_to_migrate():
    rep = C.deprecated_report([_policy(2, C.Rule("ES256", C.PREFERRED), C.Rule("RS256", C.DEPRECATED, until=NOW))],
                              now=NOW + 1)
    assert {(r["algorithm"], r["state"], r["acceptable_now"]) for r in rep} == {("ES256", "preferred", True),
                                                                                ("RS256", "deprecated", False)}
