"""H16 (BIM-H05 … H09): ONE admission control for BIM uploads, shared by every twin API process of a host.

Nothing else bounds BIM work: the thread pool is not a ceiling for it, the per-subject rate limit is per process, and
several API processes multiply both. This module bounds, host-wide:

  running   at most TWIN_BIM_MAX_CONCURRENT pipelines (worker processes) at a time            -> "slots"
  waiting   at most TWIN_BIM_QUEUE_MAX further uploads admitted and waiting for a slot         -> slots + queue = "places"
  refusal   a request that finds no place is refused BEFORE its body is read (503 bim_busy, Retry-After); one that
            holds a place but gets no slot within TWIN_BIM_QUEUE_WAIT_S is refused the same way
  disk      a request is admitted only while the BIM root's filesystem has the reserve free (below)

HOW (no new service; survives every crash): a place and a slot are each an exclusive `flock` on a file under
`<TWIN_BIM_ROOT>/.pe-bim/admission/`. The kernel releases a flock when the process that holds it ends — including
SIGKILL of an API worker — so a place can never leak; a restart needs no clean-up. The file descriptors are
close-on-exec, so the BIM worker never inherits one. Every API process of the host sees the same files; the root
must be a local filesystem for this (flock over NFS is not relied on — deploy/twin.env.prod.example).

THE BUDGET (the derivation is recorded in twin/bim/FIXTURES.md "Admission and budgets"; `describe()` returns it):

  memory    slots x (TWIN_BIM_MEMORY_MB + output limit [the worker's scratch tmpfs])  <=  TWIN_BIM_MEMORY_BUDGET_MB
            (default 75 % of the host's RAM). Default slots = min(budget // per-slot, CPUs // 2), at least 1.
            The API process itself holds NO upload body: it is spooled to disk in 64 KiB pieces.
  cpu       one thread per worker, RLIMIT_CPU = the pipeline's total budget: aggregate <= slots x total seconds of
            CPU per total seconds of wall clock, i.e. at most `slots` CPUs busy with BIM, at nice +10.
  disk      per place: the spooled upload (<= MAX_BYTES); per slot: the staged product (<= output limit), the worker's
            diagnostics (<= 1 MiB) and — only where the kernel refused the scratch tmpfs — the scratch directory
            (<= output limit + 4 MiB).  host budget = places x MAX_BYTES + slots x (2 x output limit + 5 MiB).
            Admission requires  free >= TWIN_BIM_DISK_RESERVE_BYTES + host budget  (default reserve = the host budget:
            a full complement of jobs still fits after this one). Published products are NOT part of this budget:
            their retention is an operator matter (twin/bim/SECURITY.md).
"""
from __future__ import annotations

import errno
import fcntl
import math
import os
import random
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import sandbox
from .worker import Limits, LimitsError

ENV_MAX_CONCURRENT = "TWIN_BIM_MAX_CONCURRENT"
ENV_QUEUE_MAX = "TWIN_BIM_QUEUE_MAX"
ENV_QUEUE_WAIT = "TWIN_BIM_QUEUE_WAIT_S"
ENV_MEMORY_BUDGET = "TWIN_BIM_MEMORY_BUDGET_MB"
ENV_UPLOAD_TIMEOUT = "TWIN_BIM_UPLOAD_TIMEOUT_S"
ENV_DISK_RESERVE = "TWIN_BIM_DISK_RESERVE_BYTES"

MEMORY_BUDGET_FRACTION = 0.75        # of the host's RAM, when TWIN_BIM_MEMORY_BUDGET_MB is not set
MAX_SLOTS = 64
QUEUE_MAX_DEFAULT = 8                # 8 spooled uploads = 256 MiB of disk; at the measured ~1 – 2.5 s of an ordinary
                                     # model, 8 waiting uploads drain within the default wait on a single slot
QUEUE_MAX_LIMIT = 256
CLIENT_WAIT_S = 120.0                # the Weespas door's BIM_TIMEOUT_S: what the caller of the twin waits
TRANSFER_MARGIN_S = 10.0             # upload + persistence
QUEUE_WAIT_MAX_S = 60.0
UPLOAD_TIMEOUT_DEFAULT_S = 20.0
STATE_DIR = ".pe-bim"                # under the BIM root: admission/, work/, pending/ — never a product


def host_memory_mb() -> int:
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _number(env, key: str, conv, lo, hi, what: str):
    raw = (env.get(key) or "").strip()
    if not raw:
        return None
    try:
        v = conv(raw)
    except ValueError:
        raise LimitsError(f"{key}={raw!r} is not {what}") from None
    if isinstance(v, float) and not math.isfinite(v):
        raise LimitsError(f"{key}={raw!r} is not {what}")
    if not lo <= v <= hi:
        raise LimitsError(f"{key} must be {what} in {lo} … {hi}")
    return v


@dataclass(frozen=True)
class Settings:
    max_concurrent: int
    queue_max: int
    queue_wait_s: float
    upload_timeout_s: float
    memory_budget_mb: int
    per_slot_memory_mb: int
    disk_reserve_bytes: int
    host_disk_budget_bytes: int
    per_job_disk_bytes: int
    cpu_seconds_per_job: int
    source: str

    @property
    def places(self) -> int:
        return self.max_concurrent + self.queue_max

    @classmethod
    def from_env(cls, env, limits: Limits, *, production: bool, max_bytes: int, host_mb: int | None = None,
                 cpus: int | None = None) -> "Settings":
        host_mb = host_memory_mb() if host_mb is None else host_mb
        cpus = (os.cpu_count() or 1) if cpus is None else cpus
        notes = []
        per_slot = limits.memory_mb + int(math.ceil((limits.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES) / 1048576.0))
        budget = _number(env, ENV_MEMORY_BUDGET, int, 256, 16 * 1024 * 1024, "an integer number of MiB")
        if budget is None:
            budget = int(host_mb * MEMORY_BUDGET_FRACTION)
            notes.append(f"memory budget = {MEMORY_BUDGET_FRACTION:.0%} of the host's {host_mb} MiB")
        elif host_mb and budget > host_mb:
            raise LimitsError(f"{ENV_MEMORY_BUDGET}={budget} MiB is more than the host's memory ({host_mb} MiB)")
        fits = budget // per_slot
        slots = _number(env, ENV_MAX_CONCURRENT, int, 1, MAX_SLOTS, "an integer")
        if slots is None:
            slots = min(fits, max(1, cpus // 2), MAX_SLOTS)
            notes.append(f"slots = min(budget // per-slot = {fits}, CPUs // 2 = {max(1, cpus // 2)})")
            if slots < 1:
                if production:
                    raise LimitsError(
                        f"the BIM memory budget ({budget} MiB) is less than one worker needs ({per_slot} MiB = "
                        f"TWIN_BIM_MEMORY_MB + the output limit): lower TWIN_BIM_MEMORY_MB, raise {ENV_MEMORY_BUDGET}, "
                        f"or unset TWIN_BIM_ROOT on this host")
                slots = 1
                notes.append("DEVELOPMENT: one slot although the budget is below one worker's cap")
        elif slots * per_slot > budget:
            raise LimitsError(f"{ENV_MAX_CONCURRENT}={slots} x {per_slot} MiB per worker (TWIN_BIM_MEMORY_MB + the output "
                              f"limit) = {slots * per_slot} MiB is more than the BIM memory budget of {budget} MiB "
                              f"({ENV_MEMORY_BUDGET}; default {MEMORY_BUDGET_FRACTION:.0%} of the host's memory)")
        queue = _number(env, ENV_QUEUE_MAX, int, 0, QUEUE_MAX_LIMIT, "an integer")
        if queue is None:
            queue = QUEUE_MAX_DEFAULT
        wait = _number(env, ENV_QUEUE_WAIT, float, 0.0, QUEUE_WAIT_MAX_S, "a number of seconds")
        if wait is None:
            wait = max(0.0, min(20.0, CLIENT_WAIT_S - limits.total_s - TRANSFER_MARGIN_S))
            notes.append(f"queue wait = min(20, {CLIENT_WAIT_S:g} - total {limits.total_s:g} - {TRANSFER_MARGIN_S:g}) s")
        upload = _number(env, ENV_UPLOAD_TIMEOUT, float, 1.0, 300.0, "a number of seconds")
        if upload is None:
            upload = UPLOAD_TIMEOUT_DEFAULT_S
        per_slot_disk = 2 * limits.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES + sandbox.STDERR_MAX_BYTES
        host_disk = (slots + queue) * max_bytes + slots * per_slot_disk
        reserve = _number(env, ENV_DISK_RESERVE, int, 0, 1 << 50, "an integer number of bytes")
        if reserve is None:
            reserve = host_disk
        return cls(max_concurrent=slots, queue_max=queue, queue_wait_s=float(wait), upload_timeout_s=float(upload),
                   memory_budget_mb=budget, per_slot_memory_mb=per_slot, disk_reserve_bytes=reserve,
                   host_disk_budget_bytes=host_disk, per_job_disk_bytes=max_bytes + per_slot_disk,
                   cpu_seconds_per_job=int(math.ceil(limits.total_s)),
                   source="; ".join(notes) if notes else "environment settings")

    def describe(self) -> dict:
        return {"max_concurrent": self.max_concurrent, "queue_max": self.queue_max, "queue_wait_s": self.queue_wait_s,
                "upload_timeout_s": self.upload_timeout_s,
                "memory": {"budget_mib": self.memory_budget_mb, "per_worker_mib": self.per_slot_memory_mb,
                           "worst_case_mib": self.max_concurrent * self.per_slot_memory_mb,
                           "api_process": "holds no upload body (spooled to disk in 64 KiB pieces)"},
                "cpu": {"threads_per_worker": 1, "cpu_seconds_per_job": self.cpu_seconds_per_job,
                        "aggregate_cpu_seconds": self.max_concurrent * self.cpu_seconds_per_job,
                        "busy_cpus_at_most": self.max_concurrent, "nice": sandbox.NICE},
                "disk": {"host_budget_bytes": self.host_disk_budget_bytes, "per_job_bytes": self.per_job_disk_bytes,
                         "reserve_bytes": self.disk_reserve_bytes,
                         "admit_when_free_at_least_bytes": self.disk_reserve_bytes + self.host_disk_budget_bytes},
                "source": self.source,
                "settings": [ENV_MAX_CONCURRENT, ENV_QUEUE_MAX, ENV_QUEUE_WAIT, ENV_MEMORY_BUDGET, ENV_UPLOAD_TIMEOUT,
                             ENV_DISK_RESERVE]}


class Busy(Exception):
    """No place, no slot in time, or not enough free disk. `code` is the API error code, `retry_after` seconds."""

    def __init__(self, code: str, message: str, retry_after: int):
        super().__init__(message)
        self.code, self.message, self.retry_after = code, message, retry_after


def state_dir(root: Path) -> Path:
    return Path(root) / STATE_DIR


def _try_lock(path: Path):
    """An exclusive, non-blocking flock on `path` -> the open file descriptor, or None when another holder has it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        raise


class Ticket:
    """One admitted upload: it holds a place from `Controller.enter` until `release`, and a slot from `try_slot`."""

    def __init__(self, controller: "Controller", place_fd: int):
        self._c, self._place, self._slot = controller, place_fd, None
        self.waited_s = 0.0

    @property
    def running(self) -> bool:
        return self._slot is not None

    def try_slot(self) -> bool:
        if self._slot is not None:
            return True
        n = self._c.settings.max_concurrent
        start = random.randrange(n)
        for k in range(n):
            fd = _try_lock(self._c.dir / f"slot-{(start + k) % n}.lock")
            if fd is not None:
                self._slot = fd
                self._c._count("running", +1)
                return True
        return False

    def wait_for_slot(self, sleep=time.sleep) -> None:
        """Blocking form (threads, tests). The API waits with `try_slot` and asyncio.sleep instead."""
        end = time.monotonic() + self._c.settings.queue_wait_s
        t0 = time.monotonic()
        while not self.try_slot():
            if time.monotonic() >= end:
                raise self._c.no_slot()
            sleep(0.05)
        self.waited_s = time.monotonic() - t0

    def release(self) -> None:
        for name in ("_slot", "_place"):
            fd = getattr(self, name)
            if fd is not None:
                setattr(self, name, None)
                if name == "_slot":
                    self._c._count("running", -1)
                else:
                    self._c._count("admitted", -1)
                try:
                    os.close(fd)                       # closing the descriptor releases the flock
                except OSError:
                    pass


class Controller:
    def __init__(self, root: Path, settings: Settings):
        self.root, self.settings = Path(root), settings
        self.dir = state_dir(root) / "admission"
        self._lock = threading.Lock()
        self.counts = {"admitted": 0, "running": 0, "admitted_total": 0, "refused_no_place": 0, "refused_no_slot": 0,
                       "refused_disk": 0}

    def _count(self, key: str, delta: int) -> None:
        with self._lock:
            self.counts[key] += delta

    def prepare(self) -> None:
        """The lock files exist before the first upload (a request never creates one)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        for kind, n in (("place", self.settings.places), ("slot", self.settings.max_concurrent)):
            for i in range(n):
                path = self.dir / f"{kind}-{i}.lock"
                if not path.exists():
                    os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600))

    def no_slot(self) -> Busy:
        self._count("refused_no_slot", 1)
        return Busy("bim_busy", "BIM processing is at capacity and no slot came free in time; retry later",
                    max(1, int(math.ceil(self.settings.queue_wait_s)) or 1))

    def check_disk(self) -> None:
        need = self.settings.disk_reserve_bytes + self.settings.host_disk_budget_bytes
        try:
            free = shutil.disk_usage(self.root).free
        except OSError:
            self._count("refused_disk", 1)
            raise Busy("bim_storage_unavailable", "The BIM product store is not available", 60) from None
        if free < need:
            self._count("refused_disk", 1)
            raise Busy("bim_storage_low", "The BIM product store is short of free space; nothing was accepted — retry "
                                          "later", 300)

    def enter(self) -> Ticket:
        """Take a place (never blocks). Raises Busy when every place is taken or the disk is below the reserve."""
        self.check_disk()
        n = self.settings.places
        start = random.randrange(n)
        for k in range(n):
            fd = _try_lock(self.dir / f"place-{(start + k) % n}.lock")
            if fd is not None:
                self._count("admitted", 1)
                self._count("admitted_total", 1)
                return Ticket(self, fd)
        self._count("refused_no_place", 1)
        raise Busy("bim_busy", "BIM processing is at capacity (every slot and every queue place is taken); retry later",
                   max(1, int(math.ceil(self.settings.queue_wait_s)) or 5))

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.counts)
