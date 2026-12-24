"""This process's database identity assertions (M7 security hardening; mechanism: ops/db/assertions.py).

Two signers, each from its own key file (core/config.py):

  * ``document_signer()``  — DB_ASSERTION_KEY_PATH, issuer DB_ASSERTION_ISSUER: the API (``weespas-api``: the
    signed-in user, the listing-state purpose) or the workers (``weespas-worker``: retention, listing state). The
    assertion tells PostgreSQL who a property-document transaction acts for (core/db_context.py);
  * ``authority_signer()`` — AUTHORITY_DB_ASSERTION_KEY_PATH, issuer ``weespas-authority``: the session authority's
    answer to Commerce and the twin API carries one (routers/internal_auth.py), which THEIR databases verify.

The private keys stay in this process. The database holds the public halves only, registered per purpose and per
presenting credential, so the API key is useless on the worker credential and the reverse, and neither can assert a
Commerce or twin principal. (The API key also signs STATEMENTS for the Commerce database — ``phone_visibility_statement``
— under a separate key id registered for that one purpose: a statement confirms a consent record and binds no
principal.)
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

from PE.ops.db import assertions as A
from PE.weespas.core.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: dict[str, Optional[A.Signer]] = {}
# Tests: signers of a disposable database (override(document=…, authority=…); override() clears). A ``document``
# override may also be a callable(connection) -> Signer: one test process stands in for the API AND the workers, each
# of which has its own key in production (chosen here by the credential that presents it).
_overrides: dict[str, object] = {}


def override(**signers: Optional[A.Signer]) -> None:
    _overrides.clear()
    _overrides.update(signers)


def _load(name: str, path: str, kid: str, issuer: str, ttl: int, connection=None) -> Optional[A.Signer]:
    if name in _overrides:
        chosen = _overrides[name]
        return chosen(connection) if callable(chosen) else chosen
    with _lock:
        if name not in _cache:
            _cache[name] = A.load_signer(key_path=path, kid=kid, issuer=issuer, lifetime_s=ttl)
            if _cache[name] is None:
                logger.warning("db_assertions.%s_not_configured (the database will open no private row for it)", name)
        return _cache[name]


def document_signer(connection=None) -> Optional[A.Signer]:
    return _load("document", settings.db_assertion_key_path, settings.db_assertion_kid,
                 settings.db_assertion_issuer, int(settings.db_assertion_ttl_s), connection)


def _agility_ring(purpose: str, signer: A.Signer, kid: str):
    """A one-key ring for `purpose` under its versioned policy (ops/crypto/purposes.py): the algorithm is the
    policy's, never the caller's; a key whose algorithm the policy does not prefer cannot sign."""
    from PE.ops.crypto import agility as AG, purposes as PU
    ring = AG.KeyRing(PU.policy(purpose), production=(settings.app_env or "").strip().lower() not in
                      {"development", "test"})
    ring.add(AG.Key(kid=kid, alg="RS256", private=A._private_key(signer.private_pem)))
    return ring


def _signed_claims(signer: A.Signer, purpose_kid: str, agility_purpose: str, *, audience: str, purpose: str,
                   subject: str, extra: dict, typ: str, lifetime_s: Optional[int] = None) -> str:
    """Sign through the common agility layer (ops/crypto/agility.sign): policy-bound algorithm, alg-bound kid."""
    import secrets
    import time
    from PE.ops.crypto import agility as AG
    iat = int(time.time())
    claims = {"iss": signer.issuer, "aud": audience, "pur": purpose, "iat": iat,
              "exp": iat + int(lifetime_s or signer.lifetime_s), "jti": secrets.token_urlsafe(18), "sub": subject,
              **extra}
    return AG.sign(_agility_ring(agility_purpose, signer, purpose_kid), claims, typ=typ)


def phone_visibility_statement(*, kind: str, user_id: str, shop_id: Optional[str] = None,
                               subscription_ref: Optional[str] = None, notice_version: Optional[str] = None,
                               grant_generation: Optional[int] = None,
                               business_id: Optional[str] = None) -> Optional[str]:
    """The API's SIGNED STATEMENT that it recorded a phone-number grant of one Commerce subscription and filed the
    person's notification (``granted``), or filed the notice of the rule change (``rule_change``). Commerce's database
    records its confirmation only with it (commerce/core/rls_contact_visibility.py), CONSUMES its unique ``jti`` once
    and requires its grant generation (``gen``) to be the row's current one. Bound to account (sub), business (biz),
    shop (shp), subscription (ref), purpose (pur), notice version (nv), generation (gen); short-lived (exp). Signed
    through the agility layer under the purpose ``statement.phone_visibility``. None — and Commerce keeps the
    subscription unconfirmed — when this process has no API key."""
    signer = document_signer()
    if signer is None or signer.issuer != A.ISSUER_WEESPAS_API:
        logger.warning("db_assertions.phone_visibility_statement_unavailable (no weespas-api key in this process)")
        return None
    from PE.ops.crypto import purposes as PU
    kid = (settings.db_assertion_phone_visibility_kid or "").strip() or signer.kid + A.PHONE_VISIBILITY_KID_SUFFIX
    extra = {"pvk": kind}
    if kind == "granted":
        if grant_generation is None or not business_id:
            logger.warning("db_assertions.phone_visibility_statement_refused (no generation / business)")
            return None
        extra.update(shp=str(shop_id), ref=str(subscription_ref), nv=str(notice_version), gen=int(grant_generation),
                     biz=str(business_id))
    return _signed_claims(signer, kid, PU.PHONE_VISIBILITY_STATEMENT, audience=A.AUD_COMMERCE,
                          purpose=A.PURPOSE_PHONE_VISIBILITY, subject=str(user_id), extra=extra, typ=A.STATEMENT_TYPE)


LOCATION_ATTESTATION_KID_SUFFIX = ".loc"
LOCATION_ATTESTATION_AUDIENCE = "commerce"
LOCATION_ATTESTATION_LIFETIME_S = 120


def location_consent_attestation(*, user_id: str, purpose: str, notice_version: str) -> Optional[str]:
    """M17 closure: the API's SIGNED attestation that ACCOUNT `user_id` currently allows `purpose` under notice
    `notice_version` — what Commerce verifies (ops/crypto/agility.verify, policy attestation.location_consent) before
    it stores a viewer position. Short-lived (120 s): a stale attestation cannot authorise new use. Key id
    ``<API kid>.loc``. None when this process has no API key (Commerce then stores nothing — fail closed)."""
    signer = document_signer()
    if signer is None or signer.issuer != A.ISSUER_WEESPAS_API:
        return None
    from PE.ops.crypto import purposes as PU
    kid = signer.kid + LOCATION_ATTESTATION_KID_SUFFIX
    return _signed_claims(signer, kid, PU.LOCATION_ATTESTATION, audience=LOCATION_ATTESTATION_AUDIENCE,
                          purpose=purpose, subject=str(user_id), extra={"nv": notice_version, "lca": "granted"},
                          typ="pe-attestation+jwt", lifetime_s=LOCATION_ATTESTATION_LIFETIME_S)


def authority_signer() -> Optional[A.Signer]:
    return _load("authority", settings.authority_db_assertion_key_path, settings.authority_db_assertion_kid,
                 A.ISSUER_AUTHORITY, int(settings.authority_db_assertion_ttl_s))
