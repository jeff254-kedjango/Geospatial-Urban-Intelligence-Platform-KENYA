"""Request limits of the twin API, and who the client is.

WHAT IS SHARED AND WHAT IS NOT.
  * WindowLimit keeps its counters in the memory of ONE API process. Two workers each allow the full limit: it is a
    backstop against one runaway client, not the service's rate limit.
  * SharedWindowLimit keeps the same sliding window in a directory every API process of the HOST uses
    (TWIN_API_LIMIT_DIR; one small file per key, one flock + one read-modify-write per decision): N processes x the
    quota do not multiply. It is what the M13 write routes use when the directory is configured (subject_limit()).
    It fails CLOSED: when its directory cannot be used the request is refused (LimiterUnavailable -> 503), never
    waved through (06 section 4: fail-closed for C3+ endpoints). It costs no database connection: the limit is decided
    before the review pool (2 + 2 connections) is touched, so a flood of refused requests cannot exhaust it.
  * Across HOSTS, and per client ADDRESS, the shared limit is the gateway's (`limit_req` in
    deploy/insar-gateway.conf), where every request passes exactly once. No cross-host application limit is
    implemented or claimed here (owner-decision register OD-14: (a) the gateway at exposure).

The per-process limits:

  * failed authentications per client address (TWIN_API_AUTH_FAILURES_PER_MINUTE): once a client has caused that
    many 401s in a minute, its next requests are answered 429 before a signature is verified or the session
    authority is asked. It is applied ONLY when clients can be told apart. Behind a gateway every request arrives
    from the gateway's address: limiting on that would let one client lock everybody out, so without
    TWIN_API_TRUSTED_PROXIES a loopback / proxy peer is never limited (the gateway's own limit applies there).
    Whether an attempt is a failure is known only after the token was verified and the session authority asked, so
    each attempt RESERVES one unit of the client's allowance before any of that work and ends the reservation
    afterwards (twin/api/auth.py): a failure keeps it, a success or an outage gives it back. Attempts in flight
    therefore count against the allowance: N simultaneous bad attempts cannot all slip under a limit smaller
    than N — and a client that has used most of its allowance on failures can have only the remainder in flight
    at once (the rest is answered 429) until the window moves on;
  * decision requests per reviewer (TWIN_API_DECISIONS_PER_MINUTE), keyed on the subject the session authority
    reported — independent of addresses.

The client address: the TCP peer, unless the peer is a trusted proxy (TWIN_API_TRUSTED_PROXIES); then the right-most
X-Forwarded-For entry that is not itself a trusted proxy. A forwarded header from an untrusted peer is ignored: a
client cannot choose its own address.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import ipaddress
import os
import stat
import struct
import threading
import time
from collections import deque
from typing import Optional, Sequence


def client_address(peer: Optional[str], forwarded_for: Optional[str], trusted: Sequence) -> tuple[str, bool]:
    """(address, distinguishable). `distinguishable` is False when the address is only the gateway's / loopback —
    many clients share it and it must not be used as a limiting key."""
    def parse(text):
        try:
            return ipaddress.ip_address((text or "").strip().strip("[]"))
        except ValueError:
            return None

    def is_trusted(ip) -> bool:
        return ip is not None and any(ip in net for net in trusted)

    ip = parse(peer)
    if ip is None:
        return (peer or "unknown")[:64], False
    if is_trusted(ip):
        for hop in reversed([h for h in (forwarded_for or "").split(",") if h.strip()][-20:]):
            hop_ip = parse(hop)
            if hop_ip is None:
                break                                   # a malformed chain: stop, use the proxy's own address
            if not is_trusted(hop_ip):
                return str(hop_ip), True
        return str(ip), False
    return str(ip), not ip.is_loopback


def limit_key(address: str) -> str:
    """The key a client address is limited under. An IPv4 address is its own key. An IPv6 address is limited by its
    /64: one subscriber is routinely given a whole /64, and a key per address would hand that client 2**64
    allowances (and as many table entries). Anything that is not an address is its own key."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((int(ip) >> 64 << 64, 64)))
    return str(ip)


class Reservation:
    """One admitted, not yet decided attempt. Exactly one of settle() / release() takes effect — the first; both are
    idempotent. As a context manager it releases on exit unless it was settled, so an exception that is not a
    counted failure (an outage, a fault) never leaves a reservation behind and never counts as a failure."""
    __slots__ = ("_limit", "_bucket_key", "_token", "_done")

    def __init__(self, limit: Optional["WindowLimit"], bucket_key: Optional[str], token: int):
        self._limit, self._bucket_key, self._token, self._done = limit, bucket_key, token, False

    def settle(self) -> None:
        """The attempt counted: the reservation becomes one event of the window (stamped now)."""
        if not self._done:
            self._done = True
            if self._limit is not None:
                self._limit._finish(self._bucket_key, self._token, count=True)

    def release(self) -> None:
        """The attempt did not count: the capacity it held is given back."""
        if not self._done:
            self._done = True
            if self._limit is not None:
                self._limit._finish(self._bucket_key, self._token, count=False)

    def __enter__(self) -> "Reservation":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


class _Bucket:
    __slots__ = ("events", "pending")

    def __init__(self):
        self.events: deque = deque()            # times of counted events, oldest first
        self.pending: dict[int, float] = {}     # reservation token -> time it was made


class WindowLimit:
    """At most `limit` events per key in any `window_s` seconds — a sliding window, exact under concurrency.

    INVARIANT. For every key, at every instant:  counted events in the window + reservations in flight <= limit.
    Both ways of taking capacity decide and take it in ONE critical section, so no number of simultaneous callers
    can pass a check that another caller is about to invalidate:

      * allow(key)     the event is known when it is asked for (a decision request): check and count together;
      * reserve(key)   the event is known only later (was the authentication a failure?): check and RESERVE
                       together. The caller then does its work WITHOUT the lock and ends the reservation —
                       settle() turns it into a counted event, release() gives the capacity back. While it is in
                       flight it occupies capacity, so `limit` simultaneous attempts are the most that can be
                       under way for one key, and at most `limit` of them can ever be counted.

    The lock guards a few dictionary operations and is never held while a token is verified, the session authority
    is asked or the database is used.

    BOUNDED MEMORY, NEVER FAIL-OPEN. At most `max_keys` keys are tracked individually (a key exists only while it
    has an event in the window or a reservation in flight; finished keys are dropped at once). When the table is
    full of live keys, a key that is not in it is not waved through: it is accounted in ONE shared overflow bucket
    with the same limit. Existing keys keep their own buckets. So memory is at most max_keys + 1 buckets of at most
    `limit` entries each (plus late settlements, below), and the worst case for clients that arrive during an
    exhaustion is a limit that is stricter (shared), never absent.

    EXPIRY. Events leave the window after `window_s`. A reservation that is neither settled nor released within
    `reservation_ttl_s` (a caller that died) is reclaimed, so a leak cannot lock a key for ever; if such a caller
    settles afterwards the event is still counted — accounting is never lost, the key is merely over its limit
    until the window moves on.

    limit <= 0 switches the limit off (allow() is True, reserve() returns a reservation that does nothing).
    """

    OVERFLOW = "(overflow)"

    def __init__(self, limit: int, window_s: float = 60.0, max_keys: int = 10000, clock=time.monotonic,
                 reservation_ttl_s: float = 120.0):
        self.limit, self.window_s, self.max_keys, self._clock = limit, window_s, max_keys, clock
        self.reservation_ttl_s = reservation_ttl_s
        self._lock = threading.Lock()
        self._events: dict[str, _Bucket] = {}       # individually tracked keys (never more than max_keys)
        self._overflow = _Bucket()                  # the one shared bucket for keys that did not fit
        self._tokens = 0
        self._overflow_admissions = 0

    # -- everything below this line that starts with _ is called with the lock held ---------------------------------
    def _trim(self, b: _Bucket, now: float) -> None:
        while b.events and now - b.events[0] >= self.window_s:
            b.events.popleft()
        if b.pending:
            for token in [t for t, made in b.pending.items() if now - made >= self.reservation_ttl_s]:
                del b.pending[token]

    def _sweep(self, now: float) -> None:
        for k in list(self._events):
            b = self._events[k]
            self._trim(b, now)
            if not b.events and not b.pending:
                del self._events[k]

    def _bucket(self, key: str, now: float, create: bool) -> tuple[Optional[_Bucket], Optional[str]]:
        """(bucket, the key it is stored under). A key that cannot be given a bucket of its own shares the overflow."""
        b = self._events.get(key)
        if b is not None:
            self._trim(b, now)
            return b, key
        if not create:
            if len(self._events) >= self.max_keys:
                self._trim(self._overflow, now)
                return self._overflow, self.OVERFLOW      # where this key WOULD be accounted now
            return None, None
        if len(self._events) >= self.max_keys:
            self._sweep(now)
        if len(self._events) >= self.max_keys:
            self._trim(self._overflow, now)
            self._overflow_admissions += 1
            return self._overflow, self.OVERFLOW
        b = self._events[key] = _Bucket()
        return b, key

    def _drop_if_idle(self, stored: Optional[str]) -> None:
        if stored is not None and stored != self.OVERFLOW:
            b = self._events.get(stored)
            if b is not None and not b.events and not b.pending:
                del self._events[stored]

    def _finish(self, stored: Optional[str], token: int, count: bool) -> None:
        now = self._clock()
        with self._lock:
            b = self._overflow if stored == self.OVERFLOW else self._events.get(stored)
            if b is None:                                   # the reservation was reclaimed and the key dropped
                if not count:
                    return
                b, stored = self._bucket(stored, now, create=True)
            b.pending.pop(token, None)
            if count:
                b.events.append(now)
            self._trim(b, now)
            self._drop_if_idle(stored)

    # -- the public operations ---------------------------------------------------------------------------------------
    def allow(self, key: str) -> bool:
        """Count one event for `key` unless that would exceed the limit — one atomic step. True: counted."""
        if self.limit <= 0:
            return True
        now = self._clock()
        with self._lock:
            b, stored = self._bucket(key, now, create=True)
            if len(b.events) + len(b.pending) >= self.limit:
                self._drop_if_idle(stored)
                return False
            b.events.append(now)
            return True

    def reserve(self, key: str) -> Optional[Reservation]:
        """Admit one attempt whose outcome is not known yet — one atomic step. None: not admitted (the key's counted
        events and attempts in flight already use the whole limit). Otherwise a Reservation the caller MUST end
        (`with` does it): settle() if the attempt is to be counted, release() if not."""
        if self.limit <= 0:
            return Reservation(None, None, 0)
        now = self._clock()
        with self._lock:
            b, stored = self._bucket(key, now, create=True)
            if len(b.events) + len(b.pending) >= self.limit:
                self._drop_if_idle(stored)
                return None
            self._tokens += 1
            b.pending[self._tokens] = now
            return Reservation(self, stored, self._tokens)

    def exceeded(self, key: str) -> bool:
        """Whether an attempt for `key` would be refused now (nothing is recorded). For display and tests: admission
        itself goes through allow() / reserve(), never through this followed by record()."""
        if self.limit <= 0:
            return False
        now = self._clock()
        with self._lock:
            b, _ = self._bucket(key, now, create=False)
            return b is not None and len(b.events) + len(b.pending) >= self.limit

    def record(self, key: str) -> None:
        """Count one event for `key` unconditionally (an event that has already happened)."""
        if self.limit <= 0:
            return
        now = self._clock()
        with self._lock:
            b, _ = self._bucket(key, now, create=True)
            b.events.append(now)

    def stats(self) -> dict:
        now = self._clock()
        with self._lock:
            self._sweep(now)
            self._trim(self._overflow, now)
            return {"keys": len(self._events), "max_keys": self.max_keys,
                    "events": sum(len(b.events) for b in self._events.values()),
                    "pending": sum(len(b.pending) for b in self._events.values()),
                    "overflow_events": len(self._overflow.events), "overflow_pending": len(self._overflow.pending),
                    "overflow_admissions": self._overflow_admissions}


class LimiterUnavailable(Exception):
    """The shared limiter's directory cannot be used: the request it guards is refused (fail closed)."""


class SharedWindowLimit:
    """At most `limit` events per key in any `window_s` seconds, for EVERY process that uses `directory` on this host.

    One file per key (its name is a hash of the limit's name and the key: no key text reaches the file system), holding
    the wall-clock times of the counted events as packed doubles — `limit` slots, so 8 x limit bytes, always. Put the
    directory on a memory file system (/run/...): it holds nothing that must survive a restart, and a decision must
    never wait for a disk.
    allow(key) is ONE critical section under an exclusive flock on that file: read, drop what left the window, refuse if
    full, otherwise append — the same atomic "check and count together" as WindowLimit.allow, across processes.

    EXACT UNDER REMOVAL. Idle files are removed by an occasional sweep, which takes the same lock first and removes
    only a file whose newest event left the window; a process that had the file open and gets the lock afterwards sees
    that it was unlinked (st_nlink == 0) and starts again on the new file. No event is ever counted in a file nobody
    will read.

    BOUNDED, NEVER FAIL-OPEN. At most `max_keys` key files; when the directory is full of live keys a NEW key is
    accounted in one shared overflow file with the same limit (stricter, never absent). Any I/O failure raises
    LimiterUnavailable: the caller refuses the request.

    The clock is the wall clock (processes share nothing else); a time in the future (the clock was set back) is kept
    and counts until the window passes it — stricter, never looser. limit <= 0 switches the limit off."""

    OVERFLOW = "(overflow)"
    SWEEP_EVERY = 256

    def __init__(self, directory, name: str, limit: int, window_s: float = 60.0, max_keys: int = 10000, clock=time.time):
        self.directory, self.name = os.fspath(directory), name
        self.limit, self.window_s, self.max_keys, self._clock = limit, window_s, max_keys, clock
        self._calls, self._full, self._lock = 0, False, threading.Lock()
        if limit > 0:
            self._prepare()

    def _prepare(self) -> None:
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            st = os.lstat(self.directory)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o022:
                raise LimiterUnavailable("the limiter directory is not a directory of this account that only it can write")
        except OSError as exc:
            raise LimiterUnavailable(f"the limiter directory cannot be used ({type(exc).__name__})") from None

    def _file(self, key: str) -> str:
        return os.path.join(self.directory, "w-" + hashlib.sha256(f"{self.name}\x00{key}".encode("utf-8")).hexdigest()[:40])

    @contextlib.contextmanager
    def _locked(self, path: str, create: bool):
        """The open, exclusively locked, still-linked file — or None when it does not exist and create is False."""
        while True:
            try:
                fd = os.open(path, os.O_RDWR | (os.O_CREAT if create else 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileNotFoundError:
                if create:                                  # the directory is gone: not "no such key"
                    raise
                yield None
                return
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if os.fstat(fd).st_nlink == 0:              # swept between our open and our lock: take the new file
                    continue
                yield fd
                return
            finally:
                os.close(fd)

    def _events(self, fd: int, now: float) -> list:
        raw = os.pread(fd, 8 * max(self.limit, 1) + 8, 0)
        times = struct.unpack(f"<{len(raw) // 8}d", raw[:len(raw) // 8 * 8])
        return [t for t in times if t > 0.0 and now - t < self.window_s]

    def _write(self, fd: int, events: list) -> None:
        # ALWAYS the same length (unused slots are 0.0, a time long out of any window): the file never changes size, so
        # a decision is one write into the page cache — no truncate, no allocation, nothing for a journal to commit.
        slots = max(self.limit, len(events))
        os.pwrite(fd, struct.pack(f"<{slots}d", *events, *([0.0] * (slots - len(events)))), 0)

    def _sweep(self, now: float) -> None:
        """Remove idle key files; learn whether the table is full. Never removes a file with an event in the window."""
        live = 0
        with os.scandir(self.directory) as it:
            names = [e.name for e in it if e.name.startswith("w-")]
        for name in names:
            path = os.path.join(self.directory, name)
            try:
                fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    live += 1                               # in use right now
                    continue
                if os.fstat(fd).st_nlink == 0:
                    continue
                if self._events(fd, now):
                    live += 1
                else:
                    os.unlink(path)
            finally:
                os.close(fd)
        self._full = live >= self.max_keys

    def allow(self, key: str) -> bool:
        """Count one event for `key` unless that would exceed the limit — one atomic step for every process sharing the
        directory. True: counted. LimiterUnavailable: the decision could not be made (refuse the request)."""
        if self.limit <= 0:
            return True
        now = self._clock()
        try:
            with self._lock:
                self._calls += 1
                sweep = (self._calls - 1) % self.SWEEP_EVERY == 0
            if sweep:
                self._sweep(now)
            path = self._file(key)
            if self._full and not os.path.exists(path):
                path = self._file(self.OVERFLOW)
            with self._locked(path, create=True) as fd:
                events = self._events(fd, now)
                if len(events) >= self.limit:
                    self._write(fd, events)
                    return False
                events.append(now)
                self._write(fd, events)
                return True
        except OSError as exc:
            raise LimiterUnavailable(f"the shared limiter cannot be used ({type(exc).__name__})") from None

    def exceeded(self, key: str) -> bool:
        """Whether an attempt for `key` would be refused now (nothing is recorded). For display and tests."""
        if self.limit <= 0:
            return False
        now = self._clock()
        try:
            with self._locked(self._file(key), create=False) as fd:
                return fd is not None and len(self._events(fd, now)) >= self.limit
        except OSError as exc:
            raise LimiterUnavailable(f"the shared limiter cannot be used ({type(exc).__name__})") from None

    def stats(self) -> dict:
        try:
            with os.scandir(self.directory) as it:
                keys = sum(1 for e in it if e.name.startswith("w-"))
        except OSError:
            keys = None
        return {"shared": True, "keys": keys, "max_keys": self.max_keys, "full": self._full}


def subject_limit(env, name: str, limit: int, window_s: float = 60.0):
    """The per-subject limit of a group of write routes: shared by the API processes of the host when
    TWIN_API_LIMIT_DIR names a directory (SharedWindowLimit), otherwise this process's own (WindowLimit). Both answer
    allow(key); only the shared one can raise LimiterUnavailable."""
    directory = (env.get("TWIN_API_LIMIT_DIR") or "").strip()
    if directory:
        return SharedWindowLimit(directory, name, limit, window_s)
    return WindowLimit(limit, window_s)


def is_shared(limit) -> bool:
    return isinstance(limit, SharedWindowLimit)
