"""Commerce → weespas S2S client (§8 Chunk C+).

One purpose: call weespas `POST /commerce/users/lookup` to hydrate viewer identity for the
seller-console Viewing Card. Everything else in this module exists to serve that ONE call
gracefully.

Design contract:
  * Sync (not async). The only caller (the /shops/{id}/live-viewers endpoint) is sync;
    plumbing async into a sync router just to avoid a blocking HTTP call is more risk
    (event-loop leaks) than value.
  * Fail-open on identity. A weespas outage, timeout, or misconfigured secret NEVER makes
    the seller's card 500. The client returns an empty map ({}); the caller falls back to
    labelling every viewer 'Guest'. The seller sees a diminished card, not a broken one.
  * Fail-closed on the SECRET. If the secret isn't set in commerce config, we don't make
    the call at all — no half-authenticated attempt.
  * Bounded per-call. 100 uuids per lookup (matches the weespas cap). Callers with more
    should chunk; the /live-viewers endpoint tops out at ~30 live viewers in practice, so
    a single call always suffices.
  * Bounded time. Hard timeout from settings (default 2s). A slow weespas is treated the
    same as an unavailable one — the seller waits at most ~2 seconds for the card body.

The alternative — a shared secret in a header we didn't own — would require rotating both
services in lockstep. This module is the ONLY place commerce ever calls back to weespas;
if that changes we'll want to refactor into a `services/weespas_client/` package with the
shared http concerns extracted.
"""
from __future__ import annotations

import logging

from dataclasses import dataclass
from typing import Iterable, Optional

import httpx

from PE.commerce.core.config import settings

logger = logging.getLogger(__name__)


# Cap on how many uuids we send in one call — matches the weespas /commerce/users/lookup
# cap. A caller with more viewers should chunk, but the endpoint's live-viewer set is
# small (< 30 typical), so this is a defensive backstop.
_MAX_BATCH = 100


@dataclass(frozen=True)
class UserSummary:
    """One viewer's hydrated identity: name and avatar. NO phone number — presence never carries one (Owner direction
    of 2026-12-22); the bridge no longer returns one for anybody. What a shop may learn of a number is ``contacts``
    below."""
    uuid: str
    display_name: str
    avatar_url: Optional[str] = None


def lookup_user_summaries(uuids: Iterable[str]) -> dict[str, UserSummary]:
    """Look up display_name + avatar for the given uuids on weespas (never a phone number).

    Return shape: dict keyed by uuid. Callers deref by id — missing uuids are simply
    absent (they'll be labelled 'Guest' by the caller). ORDER not preserved — dict.

    Graceful-degradation matrix (all return an empty dict rather than raising):
      * secret unset in config           → no call, empty dict.
      * empty input                      → no call, empty dict.
      * http timeout / network error     → empty dict.
      * non-2xx response                 → empty dict.
      * malformed JSON body              → empty dict.

    None of these paths ever surface to the seller. The caller decides what an empty dict
    means (typically: label every viewer 'Guest' — the card still renders, just without
    faces/names). This is deliberate: a bridge outage must NEVER make the card unresponsive.

    Uuid batch is capped at _MAX_BATCH; anything larger is silently truncated. In practice
    the live-viewers set is < 30, so this is a defensive backstop.
    """
    # Fail-closed on the secret — no half-authenticated attempts.
    secret = settings.weespas_users_lookup_secret
    if not secret:
        return {}

    # Dedup + cap. Input order is not preserved — the response is a dict keyed by uuid.
    unique = list(dict.fromkeys(uuids))
    if not unique:
        return {}
    if len(unique) > _MAX_BATCH:
        unique = unique[:_MAX_BATCH]

    url = f"{settings.weespas_url.rstrip('/')}/api/v1/commerce/users/lookup"
    try:
        r = httpx.post(
            url,
            json={"uuids": unique},
            headers={"X-Service-Secret": secret, "Content-Type": "application/json"},
            timeout=settings.weespas_lookup_timeout_s,
        )
    except httpx.HTTPError:
        # Timeout, connection refused, DNS failure, TLS error — all collapse to "no summary
        # available". Never propagate up.
        return {}

    if r.status_code != 200:
        # 401 (wrong secret), 503 (weespas bridge disabled), 5xx (weespas outage), 422
        # (validation surprise) — all treated the same. Log-worthy in prod but never raised.
        return {}

    try:
        body = r.json()
        items = body.get("items", [])
    except (ValueError, AttributeError):
        return {}

    out: dict[str, UserSummary] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        uuid = item.get("uuid")
        if not uuid:
            continue
        out[uuid] = UserSummary(
            uuid=uuid,
            display_name=item.get("display_name") or "",
            avatar_url=item.get("avatar_url"),
        )
    return out


# ----------------------------- contact visibility (Owner direction of 2026-12-22) -----------------------------
# The INTERNAL door (weespas routers/internal_commerce.py; not routed from the internet), authenticated with
# Commerce's own service secret — the credential the session authority and the receipt outbox already use. Weespas,
# where the number lives, decides what is answered (weespas/services/contact_visibility.py): the PARTIAL number of a
# buyer, the FULL number of a subscriber whose grant it holds. Commerce never stores, caches or logs either.

_INTERNAL = "/internal/commerce"


@dataclass(frozen=True)
class Contact:
    """What ONE shop may know of one person. ``phone_masked``: the partial number (a buyer). ``phone``: the full
    number — only for a subscription whose notice was accepted and whose grant Weespas holds."""
    uuid: str
    display_name: str
    phone_masked: Optional[str] = None
    phone: Optional[str] = None


def _internal_post(path: str, payload: dict) -> Optional[dict]:
    """POST to the internal door. ``None`` for every failure (no secret, unreachable, non-200, not JSON): the caller
    treats it as "Weespas did not answer" and discloses nothing."""
    secret = settings.weespas_introspection_secret
    if not secret:
        return None
    base = settings.weespas_internal_base
    try:
        r = httpx.post(base + _INTERNAL + path, json=payload, headers={"X-Service-Secret": secret},
                       timeout=settings.weespas_lookup_timeout_s)
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        body = r.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def contacts(shop_id: str, *, masked: Iterable[str] = (), full: Iterable[tuple[str, str]] = ()
             ) -> Optional[dict[str, Contact]]:
    """Ask Weespas what ``shop_id`` may know of these people. ``masked``: buyers of the shop. ``full``: (person,
    subscription id) pairs with an accepted, confirmed notice. ``None`` when Weespas did not answer (the caller shows
    no number); otherwise a dict by uuid — a person Weespas does not know is absent. Chunked by 100."""
    masked_ids = list(dict.fromkeys(u for u in masked if u))
    full_pairs = list(dict.fromkeys((u, ref) for u, ref in full if u and ref))
    out: dict[str, Contact] = {}
    if not masked_ids and not full_pairs:
        return out
    for start in range(0, max(len(masked_ids), len(full_pairs)), _MAX_BATCH):
        body = _internal_post("/contacts", {
            "shop_id": str(shop_id), "masked": masked_ids[start:start + _MAX_BATCH],
            "full": [{"uuid": u, "subscription_ref": ref} for u, ref in full_pairs[start:start + _MAX_BATCH]]})
        if body is None:
            return None
        for item in body.get("items") or []:
            if not isinstance(item, dict) or not item.get("uuid"):
                continue
            previous = out.get(item["uuid"])
            out[item["uuid"]] = Contact(
                uuid=item["uuid"], display_name=item.get("display_name") or "",
                phone_masked=item.get("phone_masked") or (previous.phone_masked if previous else None),
                phone=item.get("phone") or (previous.phone if previous else None))
    return out


def phone_visibility_report(payload: dict) -> tuple[Optional[str], Optional[str]]:
    """Report a subscription's notice (``granted``), its end (``withdrawn``) or the rule change to Weespas. Returns
    (Weespas's status word — ``granted`` / ``blocked`` / ``withdrawn`` / ``noted`` / ``superseded`` /
    ``recipient-unknown`` — or None when it did not answer; Weespas's SIGNED STATEMENT of what it recorded, for
    ``granted`` / ``noted``, or None). The statement is what this database requires to record the confirmation
    (core/rls_contact_visibility.py); this process cannot make one."""
    body = _internal_post("/phone-visibility/events", payload)
    status = body.get("status") if body else None
    statement = body.get("statement") if body else None
    return (status if isinstance(status, str) else None,
            statement if isinstance(statement, str) and 0 < len(statement) <= 8192 else None)


def phone_visibility_event(payload: dict) -> Optional[str]:
    """``phone_visibility_report`` without the statement (an event whose answer records nothing: a withdrawal)."""
    return phone_visibility_report(payload)[0]


# M17-B follow-up: the ACCOUNT's location choice for shop_insights, asked before a position is stored. Cached per
# person for LOCATION_CONSENT_CACHE_S (a revocation reaches Commerce within that bound even if Weespas's own clear
# call is lost); bounded; a failed lookup is NOT cached and is answered "not granted" (fail closed).
LOCATION_CONSENT_CACHE_S = 60.0
_LOCATION_CONSENT: dict[str, tuple[float, Optional[str]]] = {}
_LOCATION_CONSENT_MAX = 10_000


def location_consent_basis(user_uuid: str, purpose: str = "shop_insights") -> Optional[str]:
    """'shop_insights:<notice version>' when Weespas says this account chose "Allow location" for `purpose`; None
    otherwise (also when Weespas did not answer)."""
    import time as _t
    now = _t.monotonic()
    hit = _LOCATION_CONSENT.get(user_uuid)
    if hit and now - hit[0] < LOCATION_CONSENT_CACHE_S:
        return hit[1]
    body = _internal_post("/location-consent/state", {"user_uuid": user_uuid, "purpose": purpose})
    if body is None:
        return None
    basis = None
    if body.get("granted") is True and body.get("notice_version"):
        # M17 closure (2026-12-24): Weespas's word alone is not enough — its SIGNED attestation must verify under
        # the purpose policy (ops/crypto/purposes.py) and name exactly this account, purpose and notice version
        claims = verify_location_attestation(body.get("attestation"), user_uuid=user_uuid, purpose=purpose)
        if claims is not None and claims.get("nv") == body.get("notice_version"):
            basis = f"{purpose}:{claims['nv']}"
    if len(_LOCATION_CONSENT) >= _LOCATION_CONSENT_MAX:
        _LOCATION_CONSENT.clear()
    _LOCATION_CONSENT[user_uuid] = (now, basis)
    return basis


_ATTESTATION_RING = None


def _attestation_ring():
    """The verification ring of attestation.location_consent: Weespas API's PUBLIC key under its ``<kid>.loc`` id
    (WEESPAS_ATTESTATION_PUBLIC_KEY_PATH / WEESPAS_ATTESTATION_KID). None when not configured (fail closed)."""
    global _ATTESTATION_RING
    if _ATTESTATION_RING is None:
        path, kid = settings.weespas_attestation_public_key_path, settings.weespas_attestation_kid
        if not path or not kid:
            return None
        from cryptography.hazmat.primitives import serialization
        from PE.ops.crypto import agility as AG, purposes as PU
        with open(path, "rb") as fh:
            public = serialization.load_pem_public_key(fh.read())
        ring = AG.KeyRing(PU.policy(PU.LOCATION_ATTESTATION), production=settings.is_production())
        ring.add(AG.Key(kid=kid, alg="RS256", public=public))
        _ATTESTATION_RING = ring
    return _ATTESTATION_RING


def verify_location_attestation(token, *, user_uuid: str, purpose: str):
    """The verified claims of a location-consent attestation, or None (absent, unconfigured, wrong key, wrong or
    downgraded algorithm, expired, another account / purpose / audience). Through ops/crypto/agility.verify."""
    if not isinstance(token, str) or not token or len(token) > 8192:
        return None
    ring = _attestation_ring()
    if ring is None:
        logger.warning("weespas_client.location_attestation_unverifiable (no attestation key configured)")
        return None
    from PE.ops.crypto import agility as AG
    try:
        claims = AG.verify(ring, token, audience="commerce", issuer="weespas-api",
                           options={"require": ["exp", "iat", "sub", "jti"]})
    except AG.Refused:
        return None
    if claims.get("sub") != user_uuid or claims.get("pur") != purpose or claims.get("lca") != "granted":
        return None
    return claims


def phone_visibility_states(user_uuid: str, shop_ids: Iterable[str]) -> Optional[dict[str, dict]]:
    """The state of ONE person's grants towards ``shop_ids`` as Weespas holds them ({shop id: {"state",
    "subscription_ref"}}; a shop without a row is absent). ``None`` when Weespas did not answer."""
    wanted = list(dict.fromkeys(str(s) for s in shop_ids if s))
    out: dict[str, dict] = {}
    for start in range(0, len(wanted), 200):
        body = _internal_post("/phone-visibility/state", {"user_uuid": user_uuid,
                                                         "shop_ids": wanted[start:start + 200]})
        if body is None or not isinstance(body.get("states"), dict):
            return None
        out.update({k: v for k, v in body["states"].items() if isinstance(v, dict)})
    return out
