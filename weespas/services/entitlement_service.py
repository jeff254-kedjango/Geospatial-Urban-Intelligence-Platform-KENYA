"""Reveal/window entitlement primitive (the O(1) Redis core of the access model).

Implements PE/billing_architecture.md §2. A purchased *window* buys N reveals for T
seconds. A "reveal" sharpens one specific listing's exact, navigable location; the
window's quota caps how many distinct listings can be revealed, and re-revealing a
listing already unlocked in the window is FREE and idempotent.

State is two Redis keys per user, both expiring with the window (no cleanup job):

    ent:{user}:window   → HASH { tier, quota, granted_at, txn_id }   TTL = T
    ent:{user}:unlocked → SET  of listing_id                         TTL = T

Why a SET (not a bare counter): it makes re-reveal free/idempotent AND makes the
quota the set's cardinality — one structure does both.

This module is money-agnostic: `grant_window` is called by the billing service
AFTER a settled M-Pesa payment (or by the free-hook path), but it neither knows nor
cares where the grant came from. That keeps the hot path (reveal) pure and testable.

Fail-safe: any Redis error on a reveal DENIES (returns NO_WINDOW) — we never grant
on error. Browsing/discovery is unaffected because it does not depend on this read.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import timezone
from enum import Enum

from redis import Redis
from redis.exceptions import RedisError

from PE.weespas.services.cache import redis_client
from PE.weespas.services.billing_tiers import (
    Tier,
    get_tier,
    HOOK_TIER,
    HOOK_COOLDOWN_SECONDS,
)

logger = logging.getLogger(__name__)


# ---- Result types ---------------------------------------------------------

class RevealOutcome(str, Enum):
    REVEALED = "revealed"            # exact coords may be returned (slot consumed or already held)
    NO_WINDOW = "no_window"          # user has no active window → FE opens the chooser
    QUOTA_EXHAUSTED = "quota"        # window active but all N reveals used → FE offers upgrade


@dataclass(frozen=True)
class RevealResult:
    outcome: RevealOutcome
    # True only when this call newly consumed a slot (vs an idempotent re-reveal).
    consumed: bool = False
    # Reveals still available in the window (None when there is no window).
    remaining: int | None = None


def _window_key(user_id: str) -> str:
    return f"ent:{user_id}:window"


def _unlocked_key(user_id: str) -> str:
    return f"ent:{user_id}:unlocked"


def _hook_cooldown_key(user_id: str) -> str:
    return f"hook:{user_id}"


# ---- Atomic reveal (Lua) --------------------------------------------------
# The reveal decision must be atomic: two pins tapped at the same instant near the
# quota edge could otherwise both pass a separate SISMEMBER/SCARD check and let
# quota+1 reveals through. One Lua script does exists→sismember→scard→sadd in a
# single round-trip, so the quota can never be exceeded. Still O(1).
#
# KEYS[1] = window hash key, KEYS[2] = unlocked set key
# ARGV[1] = listing_id
# Returns a 2-element array { code, remaining }:
#   code:  0 = no window, 1 = already revealed (idempotent), 2 = quota exhausted,
#          3 = newly revealed (slot consumed)
#   remaining: reveals left after this call (or -1 when there is no window)
_REVEAL_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then
  return {0, -1}
end
local quota = tonumber(redis.call('HGET', KEYS[1], 'quota')) or 0
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
  return {1, quota - redis.call('SCARD', KEYS[2])}
end
local used = redis.call('SCARD', KEYS[2])
if used >= quota then
  return {2, 0}
end
redis.call('SADD', KEYS[2], ARGV[1])
-- Align the unlocked set's TTL to the window's: grant_window's EXPIRE on an
-- empty/deleted set is a no-op in Redis, so the set would otherwise persist past
-- the window and leak. Pin it to expire exactly when the window does.
local pttl = redis.call('PTTL', KEYS[1])
if pttl > 0 then
  redis.call('PEXPIRE', KEYS[2], pttl)
end
return {3, quota - (used + 1)}
"""


def _redis() -> Redis:
    return redis_client


def reveal(user_id: str, listing_id: str) -> RevealResult:
    """Attempt to reveal one listing's exact location for `user_id`.

    O(1). Atomic across concurrent taps. Re-revealing an already-unlocked listing
    is free (consumed=False). Fail-safe: any Redis error → NO_WINDOW (deny).
    """
    try:
        code, remaining = _redis().eval(
            _REVEAL_LUA, 2, _window_key(user_id), _unlocked_key(user_id), str(listing_id)
        )
    except RedisError:
        logger.warning("entitlement reveal: Redis error → denying (user=%s)", user_id,
                       exc_info=True)
        return RevealResult(RevealOutcome.NO_WINDOW)

    code = int(code)
    remaining = int(remaining)
    if code == 0:
        return RevealResult(RevealOutcome.NO_WINDOW)
    if code == 1:
        return RevealResult(RevealOutcome.REVEALED, consumed=False, remaining=remaining)
    if code == 2:
        return RevealResult(RevealOutcome.QUOTA_EXHAUSTED, consumed=False, remaining=0)
    return RevealResult(RevealOutcome.REVEALED, consumed=True, remaining=remaining)


def is_revealed(user_id: str, listing_id: str) -> bool:
    """True iff this user has already revealed this listing in the active window.

    Used by the property serializer to decide exact-vs-fuzzed coords (O(1)).
    Fail-safe: Redis error → False (serve fuzzed; never leak exact on error).
    """
    if not user_id:
        return False
    try:
        return bool(_redis().sismember(_unlocked_key(user_id), str(listing_id)))
    except RedisError:
        logger.warning("entitlement is_revealed: Redis error → fuzzed (user=%s)", user_id,
                       exc_info=True)
        return False


def revealed_set(user_id: str) -> set[str]:
    """All listing_ids revealed in the active window — lets a list endpoint decide
    exact-vs-fuzzed for a whole page with one round-trip instead of one per row.
    Fail-safe: Redis error → empty set (everything fuzzed)."""
    if not user_id:
        return set()
    try:
        return set(_redis().smembers(_unlocked_key(user_id)))
    except RedisError:
        logger.warning("entitlement revealed_set: Redis error → empty (user=%s)", user_id,
                       exc_info=True)
        return set()


# ---- Atomic grant (Lua) ----------------------------------------------------
# billing_architecture.md §2.2: "A NEW purchase replaces any existing window (… the user just bought the bigger
# thing)". The window is the window of the purchase the user made LAST. Settlement order is not purchase order: a
# payment initiated EARLIER can settle LATER (its callback was lost and the reconciliation sweep found it; a slow
# confirmation). As an unconditional DEL + HSET that late settlement replaced the window of the newer purchase — a
# customer who bought the 24-hour tier after a 2-hour one was left with the 2-hour window because its payment
# happened to be confirmed second.
#
# THE RULE: a settled purchase replaces the existing window only when it was INITIATED LATER than the purchase that
# window came from (ties: the greater transaction id — deterministic). An earlier-initiated purchase that settles
# late changes nothing while that newer window lives; when no window exists (or only the free hook's) it is granted
# as before. The same transaction granted twice (a retried settle) never resets the window it already made. So the
# final window is the same whichever order the two payments settle in. One script: decided and written together.
#
# KEYS[1] = window hash, KEYS[2] = unlocked set
# ARGV[1] = tier, ARGV[2] = quota, ARGV[3] = window seconds, ARGV[4] = now (s), ARGV[5] = txn id,
# ARGV[6] = when the purchase was initiated (ms since the epoch)
# Returns 1 = granted (window replaced / created), 0 = superseded by a later purchase's window, 2 = already granted.
_GRANT_LUA = """
local cur_txn = redis.call('HGET', KEYS[1], 'txn_id')
if cur_txn then
  if cur_txn == ARGV[5] then
    return 2
  end
  if cur_txn ~= 'free-hook' then
    local cur = redis.call('HGET', KEYS[1], 'initiated_at')
    if not cur then
      local granted = redis.call('HGET', KEYS[1], 'granted_at')
      if granted then cur = tostring(tonumber(granted) * 1000) end
    end
    if cur then
      local c, n = tonumber(cur), tonumber(ARGV[6])
      if c > n or (c == n and cur_txn > ARGV[5]) then
        return 0
      end
    end
  end
end
redis.call('DEL', KEYS[1], KEYS[2])
redis.call('HSET', KEYS[1], 'tier', ARGV[1], 'quota', ARGV[2], 'granted_at', ARGV[4], 'txn_id', ARGV[5],
           'initiated_at', ARGV[6])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""
GRANTED, SUPERSEDED, ALREADY_GRANTED = 1, 0, 2


def grant_window_outcome(user_id: str, tier_code: str, *, txn_id: str, initiated_at=None) -> int:
    """`grant_window`, answering what happened: GRANTED, SUPERSEDED (a later purchase's window stands) or
    ALREADY_GRANTED (this transaction made the current window). `initiated_at`: when the purchase was started
    (a datetime, or seconds since the epoch); None = now — a purchase that begins at this instant."""
    tier = get_tier(tier_code)
    if tier is None:
        raise ValueError(f"unknown tier: {tier_code!r}")
    if initiated_at is None:
        initiated_ms = int(time.time() * 1000)
    elif hasattr(initiated_at, "timestamp"):
        when = initiated_at if initiated_at.tzinfo is not None else initiated_at.replace(tzinfo=timezone.utc)
        initiated_ms = int(when.timestamp() * 1000)
    else:
        initiated_ms = int(float(initiated_at) * 1000)
    outcome = int(_redis().eval(
        _GRANT_LUA, 2, _window_key(user_id), _unlocked_key(user_id),
        tier.code, int(tier.quota), int(tier.window_seconds), int(time.time()), str(txn_id), initiated_ms,
    ) or 0)
    if outcome == SUPERSEDED:
        logger.warning("entitlement grant superseded: user=%s txn=%s tier=%s was initiated before the purchase "
                       "whose window is active — that window stands", user_id, txn_id, tier.code)
    return outcome


def grant_window(user_id: str, tier_code: str, *, txn_id: str, initiated_at=None) -> Tier:
    """Grant a user's window for `tier_code` — atomically, by THE RULE above (_GRANT_LUA).

    OPTION A — REPLACE (commercial_model.md §12 decision): a NEW purchase wipes and replaces any existing window
    (fresh quota + fresh clock); leftover reveals from a prior window are discarded. A purchase initiated BEFORE
    the one whose window is active does not replace it (it is the older purchase, whenever it settled). To switch
    to additive top-ups later, this is the only place to change — callers are unaffected.

    Raises ValueError for an unknown tier, RedisError when the grant could not be made. Returns the purchase's Tier.
    """
    grant_window_outcome(user_id, tier_code, txn_id=txn_id, initiated_at=initiated_at)
    return get_tier(tier_code)


# ---- Atomic free hook (Lua) ------------------------------------------------
# billing_architecture.md §7: the hook is granted `if not redis.exists(key_w) and redis.set(hook, NX)`. As three
# round-trips (EXISTS → SET NX → replace the window) that condition was only true when it was READ: a payment
# settling between the first and the last had its paid window — and everything already revealed in it —
# overwritten by the 1-reveal hook; and a Redis error after the cooldown was claimed burned the free look for the
# whole cooldown without granting anything. One script: the window is absent, the cooldown is claimed and the hook
# window exists — all three, or none.
#
# KEYS[1] = window hash, KEYS[2] = unlocked set, KEYS[3] = hook cooldown
# ARGV[1] = tier code, ARGV[2] = quota, ARGV[3] = window seconds, ARGV[4] = cooldown seconds, ARGV[5] = now (s)
# Returns 1 when the hook window was granted, 0 otherwise (a window exists, or the cooldown is running).
_HOOK_LUA = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return 0
end
if not redis.call('SET', KEYS[3], '1', 'NX', 'EX', ARGV[4]) then
  return 0
end
redis.call('DEL', KEYS[2])
redis.call('HSET', KEYS[1], 'tier', ARGV[1], 'quota', ARGV[2], 'granted_at', ARGV[5], 'txn_id', 'free-hook')
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""


def try_grant_hook(user_id: str) -> Tier | None:
    """Grant the free HOOK window once per cooldown, only if the user has no active
    window. Returns the Tier if granted, else None.

    The hook:{user} cooldown key (set NX with a long TTL) prevents farming the free
    reveal in a loop. The first paid window supersedes the hook via grant_window.

    Atomic (_HOOK_LUA): a window that a payment grants at the same instant is never replaced by the hook, and
    the cooldown is never claimed without the window it pays for. Redis error → None, nothing claimed.
    """
    try:
        granted = _redis().eval(
            _HOOK_LUA, 3, _window_key(user_id), _unlocked_key(user_id), _hook_cooldown_key(user_id),
            HOOK_TIER.code, int(HOOK_TIER.quota), int(HOOK_TIER.window_seconds),
            int(HOOK_COOLDOWN_SECONDS), int(time.time()),
        )
    except RedisError:
        logger.warning("entitlement try_grant_hook: Redis error (user=%s)", user_id,
                       exc_info=True)
        return None
    return HOOK_TIER if int(granted or 0) == 1 else None


# Fixed-window counter: INCR and the window's EXPIRE in ONE step, and a counter found without a TTL is given one.
# As two commands (INCR, then EXPIRE only when the count was 1) a Redis error or a process death between them left
# a counter that never expired: once past the maximum, that identity was refused for ever (for "checkout": a user
# who can never pay again) — and the error path answered "allowed", so nothing ever noticed.
# KEYS[1] = counter, ARGV[1] = window seconds. Returns the count after this hit.
_RATE_LIMIT_LUA = """
local n = redis.call('INCR', KEYS[1])
if n == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return n
"""


def check_rate_limit(action: str, identity: str, *, max_hits: int, window_seconds: int) -> bool:
    """Fixed-window rate-limit, O(1) in Redis. Returns True if the call is ALLOWED,
    False if the window's budget is exhausted.

    One counter per (action, identity) window, counted and given its expiry in one atomic
    script (_RATE_LIMIT_LUA) so the whole window expires together (no cleanup job) and a
    counter can never be left without an expiry.

    FAIL-OPEN: any Redis error returns True (allow). Auth is the real control; a
    Redis outage must never block a legitimate (e.g. paying) user. Contrast the
    reveal path, which fails closed because it gates a paid secret.
    """
    if max_hits <= 0:
        return True
    key = f"rl:{action}:{identity}"
    try:
        hits = int(_redis().eval(_RATE_LIMIT_LUA, 1, key, int(window_seconds)))
        return hits <= max_hits
    except RedisError:
        logger.warning("check_rate_limit: Redis error → allow (action=%s id=%s)",
                       action, identity, exc_info=True)
        return True


# A daily allowance: reserve `amount` units when — and only when — they still fit, in ONE step. As GET-then-INCRBY,
# twenty simultaneous uploads each read "19 of 20 used" and all went through.
# KEYS[1] = counter, ARGV[1] = amount, ARGV[2] = limit, ARGV[3] = expiry seconds. Returns the new total, or -1.
_QUOTA_LUA = """
local cur = tonumber(redis.call('GET', KEYS[1]) or '0')
local n = tonumber(ARGV[1])
if cur + n > tonumber(ARGV[2]) then
  return -1
end
local v = redis.call('INCRBY', KEYS[1], n)
if v == n or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[3])
end
return v
"""


def _quota_key(action: str, identity: str) -> str:
    return f"quota:{action}:{identity}:{time.strftime('%Y%m%d', time.gmtime())}"


def reserve_daily_quota(action: str, identity: str, amount: int, *, limit: int) -> bool:
    """Reserve `amount` units of today's (UTC) allowance of `limit` for (action, identity) — all of them or none,
    atomically. True when reserved (or `limit` ≤ 0: no limit). FAIL-OPEN on a Redis error, like check_rate_limit:
    the allowance bounds abuse, authentication is the control, and an outage must not stop every upload."""
    if limit <= 0 or amount <= 0:
        return True
    try:
        return int(_redis().eval(_QUOTA_LUA, 1, _quota_key(action, identity), int(amount), int(limit),
                                 2 * 86400)) >= 0
    except RedisError:
        logger.warning("reserve_daily_quota: Redis error → allow (action=%s id=%s)", action, identity, exc_info=True)
        return True


def release_daily_quota(action: str, identity: str, amount: int) -> None:
    """Give back units reserved for something that was then refused or failed. Best-effort."""
    if amount <= 0:
        return
    try:
        key = _quota_key(action, identity)
        if int(_redis().decrby(key, int(amount))) < 0:
            _redis().set(key, 0, keepttl=True)
    except RedisError:
        logger.warning("release_daily_quota: Redis error (action=%s id=%s)", action, identity)


def entitlement_status(user_id: str) -> dict:
    """Current window snapshot for the UI (a small status chip): tier, quota, used,
    remaining, seconds-to-expiry. Returns {active: False} when there is no window.
    Fail-safe: Redis error → {active: False}."""
    wkey, ukey = _window_key(user_id), _unlocked_key(user_id)
    try:
        data = _redis().hgetall(wkey)
        if not data:
            return {"active": False}
        quota = int(data.get("quota", 0))
        used = int(_redis().scard(ukey))
        ttl = int(_redis().ttl(wkey))
        return {
            "active": True,
            "tier": data.get("tier"),
            "quota": quota,
            "used": used,
            "remaining": max(quota - used, 0),
            "expires_in_seconds": max(ttl, 0),
        }
    except RedisError:
        logger.warning("entitlement_status: Redis error (user=%s)", user_id, exc_info=True)
        return {"active": False}
