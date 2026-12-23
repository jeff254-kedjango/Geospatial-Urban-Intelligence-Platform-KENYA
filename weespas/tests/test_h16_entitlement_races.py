"""Hardening round 2026-12-22 (weespas-hunt): the paid-reveal entitlement and the shared rate limiter on a REAL
Redis, under real concurrency.

tests/test_entitlement_service.py proves the contract on an in-memory fake that runs one call at a time; what a
fake cannot show is two clients interleaving between two round-trips. These tests run the service against the
suite's disposable redis-server with 10–20 threads released by one barrier, for many rounds.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from redis import Redis

from PE.weespas.services import entitlement_service as ent
from PE.weespas.services.billing_tiers import HOOK_TIER, PAID_TIERS

ROUNDS = 150
HOOK_CALLERS = 12


@pytest.fixture
def real_redis(auth_redis_url, monkeypatch):
    url, owned = auth_redis_url
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
                            max_connections=64)
    if owned:
        client.flushdb()
    monkeypatch.setattr(ent, "redis_client", client)
    monkeypatch.setattr(ent, "_redis", lambda: client)
    yield client
    client.close()


def _together(fns):
    barrier = threading.Barrier(len(fns), timeout=60)

    def run(fn):
        barrier.wait()
        return fn()

    with ThreadPoolExecutor(len(fns)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in fns]]


# ---- F-02: the free hook never replaces a window that was paid for --------------------------------------------------

def test_a_free_hook_grant_never_replaces_a_paid_window(real_redis):
    """INVARIANT (billing_architecture.md §7: the hook is granted only `if not redis.exists(key_w)`): once
    grant_window() for a settled payment has returned, the user's window IS that paid window — whatever free-hook
    attempts (the reveal the web app retries while the checkout settles) run at the same instant.

    The hook used to be three round-trips (EXISTS window → SET cooldown NX → replace window): a payment settling
    between the first and the last was overwritten by the 1-reveal hook, its unlocked set deleted."""
    t3 = PAID_TIERS["T3"]
    lost = []
    hooks_granted = 0
    for n in range(ROUNDS):
        user = f"h16-{uuid.uuid4().hex}"
        results = _together([lambda: ent.grant_window(user, "T3", txn_id=f"rcpt-{n}")]
                            + [lambda: ent.try_grant_hook(user)] * HOOK_CALLERS)
        granted = [r for r in results[1:] if r is not None]
        assert len(granted) <= 1, "the free hook was granted more than once in one cooldown"
        hooks_granted += len(granted)
        status = ent.entitlement_status(user)
        if not (status.get("active") and status["tier"] == "T3" and status["quota"] == t3.quota):
            lost.append((n, status))
    print(f"\n[hook vs paid grant] {ROUNDS} rounds x {HOOK_CALLERS} hook attempts: "
          f"hook granted first in {hooks_granted} rounds, paid window lost in {len(lost)}")
    assert not lost, f"a paid T3 window was replaced by the free hook in {len(lost)}/{ROUNDS} rounds: {lost[:3]}"


def test_the_free_hook_is_granted_exactly_once_under_parallel_first_reveals(real_redis):
    """INVARIANT: 20 simultaneous first reveals of a new user obtain ONE hook window with ONE slot — one listing
    revealed, the other 19 refused (never 20 free reveals, never a hook burned without a window)."""
    for n in range(40):
        user = f"h16-{uuid.uuid4().hex}"

        def first_reveal(i):
            def run():
                r = ent.reveal(user, f"L{i}")
                if r.outcome is ent.RevealOutcome.NO_WINDOW and ent.try_grant_hook(user) is not None:
                    r = ent.reveal(user, f"L{i}")
                return r
            return run

        results = _together([first_reveal(i) for i in range(20)])
        revealed = [r for r in results if r.outcome is ent.RevealOutcome.REVEALED]
        assert len(revealed) == HOOK_TIER.quota, (n, [r.outcome for r in results])
        assert real_redis.scard(ent._unlocked_key(user)) == HOOK_TIER.quota
        assert real_redis.ttl(ent._hook_cooldown_key(user)) > 0


def test_a_hook_refused_by_an_outage_is_not_burned(real_redis, monkeypatch):
    """INVARIANT: the cooldown is claimed only together with the window it pays for. A Redis error leaves neither
    (the user's free look is still available when Redis is back) — never a cooldown without a window."""
    from redis.exceptions import ConnectionError as RedisConnectionError
    user = f"h16-{uuid.uuid4().hex}"

    class Down:
        def __getattr__(self, name):
            def fail(*a, **k):
                raise RedisConnectionError("simulated outage")
            return fail

    monkeypatch.setattr(ent, "_redis", lambda: Down())
    assert ent.try_grant_hook(user) is None
    monkeypatch.setattr(ent, "_redis", lambda: real_redis)
    assert not real_redis.exists(ent._hook_cooldown_key(user))
    assert ent.try_grant_hook(user) is not None


# ---- F-04: the shared fixed-window limiter never leaves a counter without an expiry --------------------------------

def test_rate_limit_counter_without_expiry_is_repaired(real_redis):
    """INVARIANT: a rate-limit window always ends. A counter that exists WITHOUT a TTL — what a process death or a
    Redis error between the old `INCR` and its `EXPIRE` left behind — must not refuse that identity for ever (for
    action "checkout": a user who can never pay again). The next hit gives it the window's expiry."""
    key = "rl:checkout:h16-stuck-user"
    real_redis.set(key, 7)                    # the state after INCR … (crash) … no EXPIRE
    assert real_redis.ttl(key) == -1
    assert ent.check_rate_limit("checkout", "h16-stuck-user", max_hits=5, window_seconds=300) is False
    assert 0 < real_redis.ttl(key) <= 300, "the stuck counter still has no expiry: the user is locked out for ever"


def test_rate_limit_admits_exactly_the_budget_under_parallel_hits(real_redis):
    """INVARIANT: of N simultaneous hits exactly `max_hits` are allowed, and the counter always carries a TTL."""
    for n in range(30):
        ident = f"h16-{uuid.uuid4().hex}"
        allowed = _together([lambda: ent.check_rate_limit("h16", ident, max_hits=5, window_seconds=300)] * 20)
        assert sum(allowed) == 5, (n, allowed)
        assert 0 < real_redis.ttl(f"rl:h16:{ident}") <= 300


# ---- the beat leader lease: one leader, even when two replicas share a host name ----------------------------------

def test_two_beat_replicas_with_one_host_name_are_never_both_leader(real_redis, monkeypatch):
    """INVARIANT: at most one beat process holds the leader lease. The lease's owner used to be the HOST NAME: a
    standby with the same name (two processes on one host, containers started alike) that took the lapsed lease made
    the old leader's renewal succeed too — both fired every schedule entry (reminders, sweeps) from then on.
    Two real interpreters, one host name, one Redis: after the first one's lease lapses and the second takes it,
    the first one's renewal must fail."""
    import subprocess
    import sys
    import textwrap
    from PE.weespas.services import celery_helpers

    monkeypatch.setattr(celery_helpers, "redis_client", real_redis)
    assert celery_helpers.acquire_beat_lease() is True                 # this process: the leader
    assert celery_helpers.renew_beat_lease() is True
    real_redis.delete(celery_helpers._BEAT_LEADER_KEY)                 # ... its lease lapses (a pause, a partition)
    url = real_redis.connection_pool.connection_kwargs.get("path")
    standby = textwrap.dedent(f"""
        import sys
        sys.path[:0] = {sys.path!r}
        from redis import Redis
        from PE.weespas.services import celery_helpers
        celery_helpers.redis_client = Redis(unix_socket_path={url!r}, decode_responses=True)
        print("standby-acquired", celery_helpers.acquire_beat_lease())
    """)
    out = subprocess.run([sys.executable, "-c", standby], capture_output=True, text=True, timeout=120)
    assert "standby-acquired True" in out.stdout, out.stdout + out.stderr      # same host name, another process
    assert celery_helpers.renew_beat_lease() is False, \
        "the old leader renewed a lease that now belongs to another process: two leaders"
    assert celery_helpers.acquire_beat_lease() is False


def test_a_renewal_never_extends_a_lease_it_does_not_own(real_redis, monkeypatch):
    from PE.weespas.services import celery_helpers
    monkeypatch.setattr(celery_helpers, "redis_client", real_redis)
    real_redis.set(celery_helpers._BEAT_LEADER_KEY, "somebody-else", ex=5)
    assert celery_helpers.renew_beat_lease() is False
    assert real_redis.ttl(celery_helpers._BEAT_LEADER_KEY) <= 5
