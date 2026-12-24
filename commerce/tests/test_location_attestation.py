"""M17 closure (2026-12-24, §7 / §10): Commerce stores a viewer position only on a VERIFIED location-consent
attestation of the Weespas API (commerce/services/weespas_client.verify_location_attestation, through
ops/crypto/agility.verify under the policy attestation.location_consent).

    LA-1  a valid attestation verifies; location_consent_basis returns "<purpose>:<notice>"
    LA-2  another key, HS256 key confusion, alg "none", a disabled algorithm (ES256), an unknown kid — refused
    LA-3  expired, another account, another purpose, another audience / issuer, not "granted", no jti — refused
    LA-4  no attestation, or no verification key configured — nothing is stored (fail closed)
    LA-5  a revoked key no longer verifies; the notice version must match the door's answer
"""
from __future__ import annotations

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from PE.commerce.core.config import settings
from PE.commerce.services import weespas_client as WC

KID = "la-weespas-api.loc"
WHO = "la-account-1"
NV = "2026-12-23"


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def keys():
    return _rsa(), _rsa()


@pytest.fixture
def configured(keys, tmp_path, monkeypatch):
    pub = tmp_path / "weespas-api.pub.pem"
    pub.write_bytes(keys[0].public_key().public_bytes(serialization.Encoding.PEM,
                                                      serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setattr(settings, "weespas_attestation_public_key_path", str(pub))
    monkeypatch.setattr(settings, "weespas_attestation_kid", KID)
    monkeypatch.setattr(WC, "_ATTESTATION_RING", None)
    WC._LOCATION_CONSENT.clear()
    yield pub
    monkeypatch.setattr(WC, "_ATTESTATION_RING", None)
    WC._LOCATION_CONSENT.clear()


def _claims(**over):
    now = int(time.time())
    c = {"iss": "weespas-api", "aud": "commerce", "pur": "shop_insights", "sub": WHO, "iat": now, "exp": now + 120,
         "jti": uuid.uuid4().hex, "nv": NV, "lca": "granted"}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


def _token(key, claims=None, alg="RS256", kid=KID):
    return jwt.encode(claims or _claims(), key, algorithm=alg, headers={"kid": kid, "typ": "pe-attestation+jwt"})


def _verify(token, who=WHO, purpose="shop_insights"):
    return WC.verify_location_attestation(token, user_uuid=who, purpose=purpose)


def test_la1_a_valid_attestation_verifies_and_gives_the_basis(configured, keys, monkeypatch):
    assert _verify(_token(keys[0]))["nv"] == NV
    monkeypatch.setattr(WC, "_internal_post", lambda path, body: {
        "granted": True, "notice_version": NV, "attestation": _token(keys[0])})
    assert WC.location_consent_basis(WHO) == f"shop_insights:{NV}"


def test_la2_wrong_key_confusion_none_disabled_alg_and_unknown_kid_are_refused(configured, keys):
    assert _verify(_token(keys[1])) is None                                       # another RSA key, same kid
    public_pem = configured.read_bytes()
    import base64
    import json
    import hmac
    import hashlib
    def b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    head = b64(json.dumps({"alg": "HS256", "kid": KID, "typ": "JWT"}).encode())
    body = b64(json.dumps(_claims()).encode())
    sig = b64(hmac.new(public_pem, f"{head}.{body}".encode(), hashlib.sha256).digest())
    assert _verify(f"{head}.{body}.{sig}") is None                                # classic alg confusion
    none_head = b64(json.dumps({"alg": "none", "kid": KID}).encode())
    assert _verify(f"{none_head}.{body}.") is None                                # unsigned
    ec_key = ec.generate_private_key(ec.SECP256R1())
    assert _verify(_token(ec_key, alg="ES256")) is None                           # disabled in policy v1
    assert _verify(_token(keys[0], kid="someone-else.loc")) is None               # unknown kid
    assert _verify("not-a-jwt") is None and _verify("x" * 9000) is None


@pytest.mark.parametrize("over,who,purpose", [
    ({"exp": int(time.time()) - 5, "iat": int(time.time()) - 125}, WHO, "shop_insights"),   # expired
    ({}, "la-someone-else", "shop_insights"),                                                 # another account
    ({}, WHO, "discovery"),                                                                   # another purpose
    ({"aud": "twin"}, WHO, "shop_insights"),                                                  # another audience
    ({"iss": "someone"}, WHO, "shop_insights"),                                               # another issuer
    ({"lca": "withdrawn"}, WHO, "shop_insights"),                                             # not a grant
    ({"jti": None}, WHO, "shop_insights"),                                                    # no jti
])
def test_la3_claims_bind_account_purpose_audience_time(configured, keys, over, who, purpose):
    assert _verify(_token(keys[0], _claims(**over)), who=who, purpose=purpose) is None


def test_la4_no_attestation_or_no_key_stores_nothing(configured, keys, monkeypatch):
    monkeypatch.setattr(WC, "_internal_post", lambda path, body: {"granted": True, "notice_version": NV})
    assert WC.location_consent_basis(WHO) is None                                 # the door's word alone
    WC._LOCATION_CONSENT.clear()
    monkeypatch.setattr(settings, "weespas_attestation_kid", "")
    monkeypatch.setattr(WC, "_ATTESTATION_RING", None)
    monkeypatch.setattr(WC, "_internal_post", lambda path, body: {
        "granted": True, "notice_version": NV, "attestation": _token(keys[0])})
    assert WC.location_consent_basis(WHO) is None                                 # unconfigured: fail closed


def test_la5_revoked_key_and_notice_mismatch_are_refused(configured, keys, monkeypatch):
    token = _token(keys[0])
    monkeypatch.setattr(WC, "_internal_post", lambda path, body: {
        "granted": True, "notice_version": "2099-01-01", "attestation": token})
    assert WC.location_consent_basis(WHO) is None                                 # notice differs from the proof
    WC._attestation_ring().revoke(KID)
    assert _verify(token) is None
