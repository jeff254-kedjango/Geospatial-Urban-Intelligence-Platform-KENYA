"""Outage isolation for the services Weespas calls: ONE bulkhead and ONE circuit breaker per dependency.

WHY (hardening 2026-12-22, weespas-followup item 2). Every outbound call has a timeout, and nothing else. A worker
serves at most ADMISSION_MAX_INFLIGHT (12) requests at a time (middleware/admission.py). When Commerce — or the Twin,
Daraja, the InSAR control API — STALLS (accepts the connection and never answers), each request that calls it sits in
its timeout (3 s for Commerce, 30 s for Daraja) holding a request slot, a threadpool thread and often a pooled
database connection. A dozen such requests and EVERY route of the worker — sign-in, listings — is answered 503 by
admission control for as long as callers keep arriving. One stalled dependency took the whole service with it.

WHAT. Per dependency, per worker process (like admission control: no shared state, nothing to keep consistent):

  bulkhead   at most `max_inflight` calls in flight. A caller that finds none free waits at most
             OUTBOUND_MAX_WAIT_MS (250 ms, the admission wait) — a healthy dependency turns a slot over in tens of
             milliseconds — and is then REFUSED; it never joins an unbounded queue. Waiting is only for a dependency
             that LOOKS healthy: no failure since its last success, no call in flight older than twice the wait,
             and at most `max_inflight` callers already waiting. Otherwise the refusal is immediate, so the callers
             of a stalling dependency do not themselves fill the worker while the breaker is still counting.
             Derivation: OUTBOUND_MAX_INFLIGHT = 0 (default) ⇒ max(2, ADMISSION_MAX_INFLIGHT // 3) = 4 with the
             shipped 12: one stalled dependency holds at most a third of the worker's request slots (and 4 of its
             30 pooled connections: pool_size 10 + max_overflow 20) until its breaker opens, two stalled at once
             at most two thirds — the rest of the worker keeps serving the routes that need neither.
  breaker    OUTBOUND_BREAKER_FAILURES (5) consecutive failures — a timeout, a connection error, a 5xx — OPEN the
             dependency for OUTBOUND_BREAKER_OPEN_S (10 s): every call is refused at once, costing nothing. Then
             HALF-OPEN: exactly one probe is let through; its success closes the breaker, its failure re-opens it.
             A 4xx is an ANSWER (the dependency is up) and counts as a success.

A refusal is `DependencyUnavailable`. It IS a `requests.ConnectTimeout` (hence a `RequestException` and an `OSError`):
nothing was sent, and every existing call site already turns exactly that into its own fail-closed / degraded answer
(Commerce reads → "partial", the shop-floor authority → 503 "unavailable", Daraja → "nothing was sent, the purchase
failed", the Twin → "unverified"). So only the routes that need the stalled dependency are affected; where such a
route answers 503, `RetryAfter` (the ASGI wrapper below) adds `Retry-After` with the time the breaker stays open.

USE
    with outbound.call("commerce") as c:
        resp = requests.get(...)
        c.status(resp.status_code)        # a 5xx counts as a failure; an exception raised inside does too
"""
from __future__ import annotations

import contextvars
import logging
import math
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional

import requests

from PE.weespas.core.config import settings

logger = logging.getLogger("pe.outbound")

COMMERCE, TWIN, DARAJA, INSAR = "commerce", "twin", "daraja", "insar"
DEPENDENCIES = (COMMERCE, TWIN, DARAJA, INSAR)
_POLL_S = 0.005


class DependencyUnavailable(requests.ConnectTimeout):
    """The call was NOT made: the dependency's breaker is open, or its bulkhead is full. `retry_after_s` is when a
    retry can succeed at the earliest."""

    def __init__(self, name: str, reason: str, retry_after_s: float):
        super().__init__(f"{name} unavailable ({reason})")
        self.name, self.reason, self.retry_after_s = name, reason, float(retry_after_s)


def max_inflight() -> int:
    configured = int(getattr(settings, "outbound_max_inflight", 0) or 0)
    if configured > 0:
        return configured
    return max(2, int(settings.admission_max_inflight or 0) // 3)


def _max_wait_s() -> float:
    return max(0.0, float(getattr(settings, "outbound_max_wait_ms", 250)) / 1000.0)


def _threshold() -> int:
    return max(1, int(getattr(settings, "outbound_breaker_failures", 5)))


def _open_s() -> float:
    return max(0.1, float(getattr(settings, "outbound_breaker_open_s", 10.0)))


class _State:
    __slots__ = ("lock", "inflight", "started", "waiting", "failures", "open_until", "probing", "refused", "opened")

    def __init__(self):
        self.lock = threading.Lock()
        self.inflight = 0
        self.started: dict[int, float] = {}      # the calls in flight → when each began
        self.waiting = 0
        self.failures = 0
        self.open_until = 0.0        # 0 = closed; a time in the past = half-open
        self.probing = False
        self.refused = 0
        self.opened = 0


_states: dict[str, _State] = {}
_states_lock = threading.Lock()
# the request's note (set by RetryAfter): a dict shared by reference with the threadpool thread the handler runs in
_note: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("pe_outbound_note", default=None)


def _state(name: str) -> _State:
    st = _states.get(name)
    if st is None:
        with _states_lock:
            st = _states.setdefault(name, _State())
    return st


def reset() -> None:
    """Forget every dependency's state (tests; a worker never needs it)."""
    with _states_lock:
        _states.clear()


def snapshot() -> dict:
    """Per dependency: in flight, consecutive failures, breaker state, refusals — for /metrics and the logs."""
    now = time.monotonic()
    out = {}
    for name, st in list(_states.items()):
        with st.lock:
            state = "closed" if st.open_until == 0.0 else ("open" if st.open_until > now else "half-open")
            out[name] = {"inflight": st.inflight, "failures": st.failures, "state": state,
                         "refused": st.refused, "opened": st.opened}
    return out


def _refuse(name: str, st: _State, reason: str, retry_after_s: float) -> DependencyUnavailable:
    st.refused += 1
    note = _note.get()
    if note is not None:
        note["retry_after"] = max(float(note.get("retry_after", 0.0)), retry_after_s)
    return DependencyUnavailable(name, reason, retry_after_s)


class _Call:
    __slots__ = ("failed",)

    def __init__(self):
        self.failed = False

    def status(self, code: int) -> None:
        """The dependency's HTTP status: a 5xx is a failure of the dependency, anything else an answer."""
        if int(code) >= 500:
            self.failed = True

    def fail(self) -> None:
        self.failed = True


@contextmanager
def call(name: str) -> Iterator[_Call]:
    """Guard ONE call to `name`. Raises DependencyUnavailable — without calling — when the breaker is open or no
    slot frees up within the wait. An exception raised inside (a timeout, a connection error) or a 5xx reported with
    `.status()` counts towards opening the breaker."""
    st = _state(name)
    cap, wait_s, deadline, probe, waiting = max_inflight(), _max_wait_s(), None, False, False
    handle = _Call()
    try:
        while True:
            with st.lock:
                now = time.monotonic()
                if st.open_until > now:
                    raise _refuse(name, st, "open", st.open_until - now)
                half_open = st.open_until != 0.0
                if half_open and st.probing:
                    raise _refuse(name, st, "open", 1.0)        # the probe is out: its answer decides
                if st.inflight < cap:
                    st.inflight += 1
                    st.started[id(handle)] = now
                    if half_open:
                        st.probing = probe = True
                    break
                if not waiting:
                    # wait only for a dependency that looks healthy (see the module docstring)
                    oldest = min(st.started.values(), default=now)
                    if st.failures or half_open or now - oldest > 2 * wait_s or st.waiting >= cap or wait_s <= 0:
                        raise _refuse(name, st, "busy", 1.0)
                    st.waiting += 1
                    waiting, deadline = True, now + wait_s
                elif now >= deadline or st.failures:
                    raise _refuse(name, st, "busy", 1.0)
            time.sleep(_POLL_S)
    finally:
        if waiting:
            with st.lock:
                st.waiting -= 1
    failed = True
    try:
        yield handle
        failed = handle.failed
    except DependencyUnavailable:
        failed = False                    # an inner guard refused: this call reached nobody
        raise
    finally:
        with st.lock:
            st.inflight -= 1
            st.started.pop(id(handle), None)
            now = time.monotonic()
            if probe:
                st.probing = False
            if not failed:
                if probe or st.open_until == 0.0:
                    if st.open_until != 0.0:
                        logger.warning("outbound.breaker_closed dependency=%s", name)
                    st.open_until, st.failures = 0.0, 0
            else:
                st.failures += 1
                if probe or (st.open_until == 0.0 and st.failures >= _threshold()):
                    st.open_until = now + _open_s()
                    st.opened += 1
                    logger.warning("outbound.breaker_open dependency=%s failures=%d open_s=%.1f",
                                   name, st.failures, _open_s())


class RetryAfter:
    """ASGI wrapper: a 503 of a request that was refused by a guard above carries `Retry-After` (whole seconds, the
    time the breaker stays open) unless the route already set one. Touches nothing else."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        note: dict = {}
        token = _note.set(note)

        async def send_with_retry_after(message):
            if message["type"] == "http.response.start" and message.get("status") == 503 and "retry_after" in note:
                headers = list(message.get("headers") or [])
                if not any(k.lower() == b"retry-after" for k, _ in headers):
                    headers.append((b"retry-after", str(max(1, math.ceil(note["retry_after"]))).encode()))
                    message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_retry_after)
        finally:
            _note.reset(token)


def send(name: str, fn, *args, **kwargs):
    """`fn(*args, **kwargs)` (a `requests` call) under the guard of `name`; the response's status is reported."""
    with call(name) as c:
        resp = fn(*args, **kwargs)
        c.status(getattr(resp, "status_code", 200) or 200)
        return resp


def release_connection(db) -> bool:
    """Give the session's pooled connection back BEFORE a slow outbound call, when the session holds nothing
    unwritten: a read-only transaction is ended (nothing is lost; loaded objects reload on next use). Returns False
    — and changes nothing — when there are pending changes: the caller's unit of work is not ours to end.

    Read what the call needs into locals FIRST: touching a loaded object after this begins a new transaction and
    checks a connection out again."""
    try:
        if db is None or db.new or db.dirty or db.deleted:
            return False
        db.rollback()
        return True
    except Exception:  # noqa: BLE001 — never the reason a call fails
        return False
