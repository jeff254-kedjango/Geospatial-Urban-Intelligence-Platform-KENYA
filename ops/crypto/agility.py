"""M17-D6 follow-up (2026-12-23) — cryptographic agility: algorithm identifiers, a per-purpose policy with migration
windows, key rings with rotation and revocation, provider independence, downgrade refusal.

This is ENGINEERING infrastructure, not a new protocol: signatures are standard JWS (RFC 7515) produced and verified by
the installed `cryptography` / PyJWT libraries; nothing here invents a construction. Post-quantum algorithms appear
only as PROTOTYPE entries (``experimental=True``) — the policy loader REFUSES them in production unless the policy
names the Owner decision (OD-45) and the independent review that approved them (neither exists; no prototype can
become a production signing / authentication / encryption implementation by configuration alone).

    ALGORITHMS                 id → family, category, quantum exposure, experimental flag, provider
    Policy(purpose, rules)     per purpose: algorithm → state (preferred | accepted | deprecated | disabled) with an
                               optional window end; exactly one preferred
    KeyRing                    keys by kid (alg-bound), validity window, revocation; sign with the preferred active
                               key, verify by kid — header alg must equal the key's alg and be acceptable NOW
    sign / verify              compact JWS with "kid" and "alg"; issuer / audience / expiry / purpose checks unchanged
                               (claims are validated by PyJWT with the caller's options)
    tagged digests             "sha256:<hex>" — hash chains carry their algorithm; an unknown / disabled one is refused
"""
from __future__ import annotations

import dataclasses
import hashlib
import time
from typing import Optional

PREFERRED, ACCEPTED, DEPRECATED, DISABLED = "preferred", "accepted", "deprecated", "disabled"
STATES = (PREFERRED, ACCEPTED, DEPRECATED, DISABLED)


@dataclasses.dataclass(frozen=True)
class Algorithm:
    id: str
    category: str              # digital_signature | symmetric_mac | hashing_integrity
    quantum: str               # vulnerable | reduced | resistant
    experimental: bool = False
    asymmetric: bool = True


ALGORITHMS: dict[str, Algorithm] = {a.id: a for a in (
    Algorithm("RS256", "digital_signature", "vulnerable"),
    Algorithm("ES256", "digital_signature", "vulnerable"),
    Algorithm("EdDSA", "digital_signature", "vulnerable"),
    Algorithm("HS256", "symmetric_mac", "reduced", asymmetric=False),
    # PROTOTYPE: FIPS 204 via cryptography 50 on OpenSSL 3.5 (dev/pq/prototype.py) — not a production algorithm here
    Algorithm("ML-DSA-65", "digital_signature", "resistant", experimental=True),
)}
DIGESTS = {"sha256": hashlib.sha256, "sha384": hashlib.sha384, "sha512": hashlib.sha512}
DISABLED_DIGESTS = ("md5", "sha1")


class PolicyError(ValueError):
    pass


class Refused(Exception):
    """A credential / digest outside the policy in force (downgrade, disabled, revoked, expired, unknown)."""


@dataclasses.dataclass(frozen=True)
class Rule:
    algorithm: str
    state: str
    until: Optional[float] = None          # end of the acceptance window (epoch seconds) for accepted / deprecated


@dataclasses.dataclass(frozen=True)
class Policy:
    purpose: str
    version: int
    rules: tuple[Rule, ...]
    approvals: tuple[str, ...] = ()        # e.g. ("OD-45:<decision id>", "review:<report id>") — required for prototypes

    def __post_init__(self):
        seen = set()
        for r in self.rules:
            if r.algorithm not in ALGORITHMS:
                raise PolicyError(f"{self.purpose}: unknown algorithm {r.algorithm}")
            if r.state not in STATES:
                raise PolicyError(f"{self.purpose}: unknown state {r.state}")
            if r.algorithm in seen:
                raise PolicyError(f"{self.purpose}: {r.algorithm} listed twice")
            seen.add(r.algorithm)
        if sum(r.state == PREFERRED for r in self.rules) != 1:
            raise PolicyError(f"{self.purpose}: exactly one preferred algorithm")
        if len({ALGORITHMS[r.algorithm].asymmetric for r in self.rules if r.state != DISABLED}) > 1:
            raise PolicyError(f"{self.purpose}: symmetric and asymmetric algorithms never share a purpose "
                              f"(algorithm confusion)")

    def preferred(self) -> str:
        return next(r.algorithm for r in self.rules if r.state == PREFERRED)

    def acceptable(self, alg: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        r = next((r for r in self.rules if r.algorithm == alg), None)
        if r is None or r.state == DISABLED:
            return False
        if r.state in (ACCEPTED, DEPRECATED) and r.until is not None and now >= r.until:
            return False
        return True


def check_production(policy: Policy) -> list[str]:
    """Why a policy must not be loaded in production (empty = loadable): an experimental algorithm in any non-disabled
    state without BOTH an OD-45 decision and an independent review named."""
    out = []
    for r in policy.rules:
        if r.state != DISABLED and ALGORITHMS[r.algorithm].experimental:
            if not any(a.startswith("OD-45:") for a in policy.approvals) or \
                    not any(a.startswith("review:") for a in policy.approvals):
                out.append(f"{policy.purpose}: {r.algorithm} is a PROTOTYPE — production needs the Owner's OD-45 "
                           f"decision and an independent cryptographic review")
    return out


@dataclasses.dataclass
class Key:
    kid: str
    alg: str
    private: object = None                 # a cryptography private key / HMAC secret bytes (signing side only)
    public: object = None                  # a cryptography public key / HMAC secret bytes
    not_before: float = 0.0
    not_after: Optional[float] = None
    revoked_at: Optional[float] = None

    def in_force(self, now: float) -> bool:
        return self.revoked_at is None and now >= self.not_before and (self.not_after is None or now < self.not_after)


class KeyRing:
    def __init__(self, policy: Policy, *, production: bool = False):
        problems = check_production(policy) if production else []
        if problems:
            raise PolicyError("; ".join(problems))
        self.policy, self.production = policy, production
        self._keys: dict[str, Key] = {}

    def add(self, key: Key) -> None:
        if key.kid in self._keys:
            raise PolicyError(f"kid {key.kid} exists — a key id is never reused")
        if key.alg not in ALGORITHMS:
            raise PolicyError(f"unknown algorithm {key.alg}")
        self._keys[key.kid] = key

    def revoke(self, kid: str, at: Optional[float] = None) -> None:
        k = self._keys[kid]
        if k.revoked_at is None:
            k.revoked_at = time.time() if at is None else at

    def set_policy(self, policy: Policy) -> None:
        """A migration step = a new policy version (never an older one) — rollback is a NEW version re-preferring the
        old algorithm, recorded like any change."""
        if policy.purpose != self.policy.purpose or policy.version <= self.policy.version:
            raise PolicyError("a policy change is a newer version of the same purpose")
        problems = check_production(policy) if self.production else []
        if problems:
            raise PolicyError("; ".join(problems))
        self.policy = policy

    def signing_key(self, now: Optional[float] = None) -> Key:
        now = time.time() if now is None else now
        alg = self.policy.preferred()
        keys = [k for k in self._keys.values() if k.alg == alg and k.private is not None and k.in_force(now)]
        if not keys:
            raise Refused(f"no key in force for the preferred algorithm {alg}")
        return max(keys, key=lambda k: k.not_before)

    def verification_key(self, kid: Optional[str], alg: Optional[str], now: Optional[float] = None) -> Key:
        now = time.time() if now is None else now
        if not kid or kid not in self._keys:
            raise Refused("unknown key id")
        k = self._keys[kid]
        if alg != k.alg:
            raise Refused(f"downgrade / confusion: header alg {alg!r} is not the key's {k.alg!r}")
        if not self.policy.acceptable(alg, now):
            raise Refused(f"algorithm {alg} is not acceptable for {self.policy.purpose} now")
        if not k.in_force(now):
            raise Refused("key revoked or outside its validity")
        return k


def sign(ring: KeyRing, claims: dict, *, now: Optional[float] = None, typ: Optional[str] = None) -> str:
    import jwt
    k = ring.signing_key(now)
    if ALGORITHMS[k.alg].experimental:
        return _prototype_sign(ring, k, claims, typ)
    headers = {"kid": k.kid, **({"typ": typ} if typ else {})}
    return jwt.encode(claims, k.private, algorithm=k.alg, headers=headers)


def verify(ring: KeyRing, token: str, *, now: Optional[float] = None, **decode_options) -> dict:
    """Verify `token` under the ring's policy: the header's kid picks the key, the header's alg must be the key's and
    acceptable now; then PyJWT verifies with ONLY that algorithm and the caller's claim checks (audience, issuer,
    required claims — unchanged semantics)."""
    import jwt
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise Refused(f"malformed ({type(exc).__name__})") from None
    alg = header.get("alg")
    if alg in (None, "none"):
        raise Refused("unsigned")
    k = ring.verification_key(header.get("kid"), alg, now)
    if ALGORITHMS[alg].experimental:
        return _prototype_verify(ring, k, token)
    try:
        return jwt.decode(token, k.public, algorithms=[k.alg], **decode_options)
    except jwt.PyJWTError as exc:
        raise Refused(f"invalid ({type(exc).__name__})") from None


# ---- PROTOTYPE path (ML-DSA): development only — a ring in production can never reach it (check_production) -------

def _b64(b: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    import base64
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _prototype_sign(ring: KeyRing, k: Key, claims: dict, typ: Optional[str]) -> str:
    import json
    if ring.production:
        raise Refused("prototype algorithms are never used in production")
    h = _b64(json.dumps({"alg": k.alg, "kid": k.kid, **({"typ": typ} if typ else {})}, separators=(",", ":")).encode())
    p = _b64(json.dumps(claims, separators=(",", ":")).encode())
    return f"{h}.{p}.{_b64(k.private.sign(f'{h}.{p}'.encode()))}"


def _prototype_verify(ring: KeyRing, k: Key, token: str) -> dict:
    import json
    if ring.production:
        raise Refused("prototype algorithms are never used in production")
    try:
        h, p, s = token.split(".")
        k.public.verify(_unb64(s), f"{h}.{p}".encode())
    except Exception as exc:                                     # noqa: BLE001
        raise Refused(f"invalid ({type(exc).__name__})") from None
    claims = json.loads(_unb64(p))
    if "exp" in claims and time.time() >= claims["exp"]:
        raise Refused("expired")
    return claims


# ---- tagged digests ------------------------------------------------------------------------------------------------

def tagged_digest(data: bytes, alg: str = "sha256") -> str:
    if alg not in DIGESTS:
        raise PolicyError(f"digest {alg} is not allowed")
    return f"{alg}:{DIGESTS[alg](data).hexdigest()}"


def verify_tagged(data: bytes, tagged: str) -> bool:
    alg, _, hexd = (tagged or "").partition(":")
    if alg in DISABLED_DIGESTS or alg not in DIGESTS:
        raise Refused(f"digest algorithm {alg!r} is disabled or unknown")
    return DIGESTS[alg](data).hexdigest() == hexd


def deprecated_report(policies: list[Policy], now: Optional[float] = None) -> list[dict]:
    """Every purpose that still accepts a quantum-vulnerable or deprecated algorithm, with its window — the list a
    migration works through (AC-17D-2 / D-3)."""
    now = time.time() if now is None else now
    out = []
    for p in policies:
        for r in p.rules:
            if r.state == DISABLED:
                continue
            a = ALGORITHMS[r.algorithm]
            if r.state == DEPRECATED or a.quantum == "vulnerable":
                out.append({"purpose": p.purpose, "algorithm": r.algorithm, "state": r.state, "quantum": a.quantum,
                            "window_ends": r.until, "acceptable_now": p.acceptable(r.algorithm, now)})
    return out
