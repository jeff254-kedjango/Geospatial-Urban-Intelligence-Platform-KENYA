"""M15 (H15-BIM, AC-15H-2): the BIM pipeline stages run in a WORKER SUBPROCESS under limits that hold PER STAGE.
H16 (BIM-H03 … H09): the worker is SANDBOXED (sandbox.py), talks to the API over a bounded, schema-checked protocol
that cannot execute anything on receipt (ipc.py — no pickle), and never writes to the product store: it works in a
kernel-capped scratch space and the PARENT writes the product files as they arrive, counting every byte.

    result = run(content, declared_sha256=..., filename=..., max_bytes=..., limits=Limits.from_env(env),
                 position=check, out_dir=root / product_uid, product_id=product_uid)

The parent (the twin API thread) starts one fresh Python process per upload (`python -B -E -s -c …`, its own process
group, a scrubbed environment — no database URL, no key, one BLAS thread), STREAMS it the bytes (from the spooled
upload: the API never holds the body), and enforces:

  time    every stage has a wall-clock deadline (Limits.stage_s), and the whole pipeline a total budget
          (Limits.total_s). The parent waits on the worker's pipe with the deadline; when it passes, the worker's
          process group is killed (SIGKILL) and reaped. -> quarantined, bim.time_limit, naming the stage.
  memory  the worker sets RLIMIT_AS (Limits.memory_mb) on itself BEFORE importing anything heavy; an allocation past it
          raises MemoryError inside the stage. -> quarantined, bim.memory_limit, naming the stage.
  cpu     RLIMIT_CPU = the pipeline's total budget in CPU seconds, nice +10, one thread (RLIMIT_NPROC 0: the worker
          can start neither a thread nor a process). -> quarantined, bim.time_limit.
  output  the AGGREGATE output limit (Limits.output_max_bytes) is enforced WHILE writing, three times: the converter
          counts every byte before it writes a file; the worker's only writable place is a tmpfs of that size
          (sandbox.py; RLIMIT_FSIZE per file, SIGXFSZ ignored, so an oversized write fails with EFBIG / ENOSPC); and
          the parent, which writes the product files it receives, stops at the limit before writing the byte that
          would pass it. -> quarantined, bim.output_too_large; nothing is published.
  disk    the parent watches the job's work directory (the worker's stderr file; the scratch directory when the kernel
          refused the tmpfs) on every wait and kills the worker when it passes its quota.

A worker that dies without reporting (killed from outside, crashed) is recorded as bim.internal_error on the stage it
was in. The worker never outlives `run`: it is reaped on every path (a `finally` kills the group if it is still alive).

Between the georeferencing stage and the product stage the worker WAITS: the parent checks the model against the
building's registered footprint and measures the residuals (`position(facts) -> (reasons, extra_facts)`, a database
query) and then tells the worker to build the product or to stop. That wait is not charged to any stage's time limit
(it is bounded by the total budget).

Settings (environment of the twin API; nonsense values are refused at start-up — `Limits.from_env` raises):

  TWIN_BIM_STAGE_TIMEOUTS     comma list stage=seconds overriding the derived per-stage limits, e.g.
                              "parsing=40,product=20" (stages: startup, intake, profiling, format_detection, parsing,
                              geometry, georeferencing, product). Each > 0; the sum must not exceed the total.
  TWIN_BIM_TOTAL_TIMEOUT_S    the whole pipeline's budget (0 < s <= 110; default 90: the Weespas client waits 120 s)
  TWIN_BIM_MEMORY_MB          the worker's address-space cap in MiB (256 … 65536)
  TWIN_BIM_OUTPUT_MAX_BYTES   the product stage's output limit in bytes (>= 64 KiB; default 2 x bim.MAX_BYTES)

The DEFAULT values are derived from measurements on the largest accepted synthetic fixture at the structural limits —
the derivation, the measured values and the command are recorded in twin/bim/FIXTURES.md ("Limits").
"""
from __future__ import annotations

import logging
import math
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import ipc, sandbox, stages

logger = logging.getLogger("twin.bim")
IMPORT_ROOT = Path(__file__).resolve().parents[3]          # the directory that CONTAINS the PE checkout

ENV_STAGE_TIMEOUTS = "TWIN_BIM_STAGE_TIMEOUTS"
ENV_TOTAL_TIMEOUT = "TWIN_BIM_TOTAL_TIMEOUT_S"
ENV_MEMORY = "TWIN_BIM_MEMORY_MB"
ENV_OUTPUT = "TWIN_BIM_OUTPUT_MAX_BYTES"
TIMED = ("startup",) + stages.WORKER_STAGES             # 'startup': the worker process start (Python + imports)

# ---- the derived defaults (twin/bim/FIXTURES.md "Limits": rule, measurements, command) ---------------------------
TOTAL_S = 90.0                     # the Weespas client waits 120 s (BIM_TIMEOUT_S); 30 s margin for upload + persistence
MIN_STAGE_S = 5.0
MAX_TOTAL_S = 110.0
MEMORY_FLOOR_MB = 512
STAGE_FACTOR = 4.0
MEMORY_FACTOR = 4.0
# measured on large_ifc() (31 MiB, the largest accepted synthetic fixture), seconds / MiB — see FIXTURES.md
# (2026-12-22, `measure_limits --runs 3`, maximum of 3 fresh-process runs; evidence:
#  ~/.local/share/pe-evidence/2026-12-22-m15-s29254865/bim/limits-measurement-1.log)
MEASURED_S = {"startup": 0.350, "intake": 0.135, "profiling": 0.628, "format_detection": 0.171, "parsing": 25.267,
              "geometry": 7.479, "georeferencing": 2.374, "product": 3.127}
MEASURED_PEAK_RSS_MB = 833.9


def derive_stage_limits(measured: dict, total: float = TOTAL_S) -> dict:
    """max(5 s, 4 x measured) per stage. When the sum exceeds the total, the limits above the 5 s floor are scaled down
    by one common factor so that the sum equals the total; a limit that the scaling would push below the floor is held
    at the floor and the others are scaled again (rounded down to 0.1 s, so the sum never exceeds the total)."""
    raw = {k: max(MIN_STAGE_S, STAGE_FACTOR * float(measured[k])) for k in TIMED}
    if sum(raw.values()) <= total:
        return {k: round(v, 1) for k, v in raw.items()}
    floor = {k for k in TIMED if raw[k] <= MIN_STAGE_S}
    while True:
        rest = [k for k in TIMED if k not in floor]
        scale = (total - MIN_STAGE_S * len(floor)) / sum(raw[k] for k in rest)
        low = {k for k in rest if raw[k] * scale < MIN_STAGE_S}
        if not low:
            break
        floor |= low
    return {k: (MIN_STAGE_S if k in floor else math.floor(raw[k] * scale * 10) / 10) for k in TIMED}


def derive_memory_mb(peak_rss_mb: float) -> int:
    return int(math.ceil(max(MEMORY_FLOOR_MB, MEMORY_FACTOR * peak_rss_mb) / 64.0) * 64)


class LimitsError(ValueError):
    """A BIM limit setting that makes no sense; the API refuses to start with it."""


@dataclass(frozen=True)
class Limits:
    stage_s: dict
    total_s: float = TOTAL_S
    memory_mb: int = 0
    output_max_bytes: int = 0
    source: str = "derived defaults (twin/bim/FIXTURES.md)"
    overrides: tuple = field(default=())

    def __post_init__(self):
        if set(self.stage_s) != set(TIMED):
            raise LimitsError(f"stage limits must name exactly {', '.join(TIMED)}")
        if not (isinstance(self.total_s, (int, float)) and math.isfinite(self.total_s)
                and 0 < self.total_s <= MAX_TOTAL_S):
            raise LimitsError(f"{ENV_TOTAL_TIMEOUT} must be a number of seconds in (0, {MAX_TOTAL_S:g}]")
        for k, v in self.stage_s.items():
            if not (isinstance(v, (int, float)) and math.isfinite(v) and 0 < v <= self.total_s):
                raise LimitsError(f"the time limit of stage {k} must be a number of seconds in (0, total]")
        if sum(self.stage_s.values()) > self.total_s + 1e-9:
            raise LimitsError(f"the stage time limits add up to {sum(self.stage_s.values()):g} s, more than the "
                              f"pipeline's total of {self.total_s:g} s")
        if not (isinstance(self.memory_mb, int) and 256 <= self.memory_mb <= 65536):
            raise LimitsError(f"{ENV_MEMORY} must be an integer number of MiB in 256 … 65536")
        if not (isinstance(self.output_max_bytes, int) and self.output_max_bytes >= 64 * 1024):
            raise LimitsError(f"{ENV_OUTPUT} must be an integer number of bytes, at least 64 KiB")

    @classmethod
    def default(cls) -> "Limits":
        from . import MAX_BYTES
        return cls(stage_s=derive_stage_limits(MEASURED_S), total_s=TOTAL_S,
                   memory_mb=derive_memory_mb(MEASURED_PEAK_RSS_MB), output_max_bytes=2 * MAX_BYTES)

    @classmethod
    def from_env(cls, env) -> "Limits":
        base = cls.default()
        stage_s, total, memory, output, overrides = dict(base.stage_s), base.total_s, base.memory_mb, \
            base.output_max_bytes, []
        raw = (env.get(ENV_TOTAL_TIMEOUT) or "").strip()
        if raw:
            try:
                total = float(raw)
            except ValueError:
                raise LimitsError(f"{ENV_TOTAL_TIMEOUT}={raw!r} is not a number of seconds") from None
            overrides.append(ENV_TOTAL_TIMEOUT)
        raw = (env.get(ENV_STAGE_TIMEOUTS) or "").strip()
        if raw:
            for part in raw.split(","):
                name, sep, value = part.partition("=")
                name = name.strip()
                if not sep or name not in TIMED:
                    raise LimitsError(f"{ENV_STAGE_TIMEOUTS}: {part.strip()!r} is not stage=seconds with a stage of "
                                      f"{', '.join(TIMED)}")
                try:
                    stage_s[name] = float(value)
                except ValueError:
                    raise LimitsError(f"{ENV_STAGE_TIMEOUTS}: {part.strip()!r} is not stage=seconds") from None
            overrides.append(ENV_STAGE_TIMEOUTS)
        for key, conv in ((ENV_MEMORY, "memory"), (ENV_OUTPUT, "output")):
            raw = (env.get(key) or "").strip()
            if raw:
                try:
                    value = int(raw)
                except ValueError:
                    raise LimitsError(f"{key}={raw!r} is not an integer") from None
                if conv == "memory":
                    memory = value
                else:
                    output = value
                overrides.append(key)
        return cls(stage_s=stage_s, total_s=total, memory_mb=memory, output_max_bytes=output,
                   source="environment overrides: " + ", ".join(overrides) if overrides else base.source,
                   overrides=tuple(overrides))

    def describe(self) -> dict:
        return {"stage_time_limit_s": dict(self.stage_s), "total_time_limit_s": self.total_s,
                "memory_limit_mib": self.memory_mb, "output_max_bytes": self.output_max_bytes, "source": self.source,
                "settings": [ENV_STAGE_TIMEOUTS, ENV_TOTAL_TIMEOUT, ENV_MEMORY, ENV_OUTPUT]}




# ---- test-only fault injection: NEVER set by the API; tests monkeypatch it (it is sent to the worker in the job) ---
# {"stage": name, "action": one of ipc.HOOK_ACTIONS, "seconds": s, "bytes": n, "files": n, "probe": {...}}
TEST_HOOK = None
# the sandbox mode of a `run` that is not given one (the API always passes its own: sandbox.mode_from_env)
SANDBOX_MODE = "preferred"
# test-only: sandbox features the worker is to behave as if the kernel refused ("namespaces", "filesystem", "seccomp")
SANDBOX_DENY: tuple = ()


class Result:
    __slots__ = ("status", "reasons", "sha256", "bytes", "facts", "stages", "product", "out_dir", "worker_pid",
                 "peak_rss_mib", "elapsed_s", "sandbox")

    def __init__(self):
        self.status, self.reasons, self.sha256, self.bytes, self.facts = None, [], None, 0, {}
        self.stages, self.product, self.out_dir, self.worker_pid, self.peak_rss_mib = [], None, None, None, None
        self.elapsed_s, self.sandbox = None, None


def _limit_reason(code: str, stage: str, detail: str) -> dict:
    return {"code": code, "stage": stage, "message": detail}


_TOTAL_MSG = ("the pipeline's total time limit of {total:g} s ran out during the {stage} stage; the file is kept "
              "isolated and nothing from it was converted — export a simpler model (one building, lower level of "
              "detail) and upload again")
_TIME_MSG = ("the {stage} stage did not finish within its time limit of {limit:g} s (pipeline total {total:g} s); the "
             "file is kept isolated and nothing from it was converted — export a simpler model (one building, lower "
             "level of detail) and upload again")
_CPU_MSG = ("the pipeline used its processor-time limit of {cpu:g} s during the {stage} stage; the file is kept isolated "
            "and nothing from it was converted — export a simpler model (one building, lower level of detail) and "
            "upload again")


class _Source:
    """The upload: bytes in memory (tests, small callers) or a spooled file (the API). Streamed in ipc.CHUNK pieces and
    hashed as it goes — the parent's own digest of exactly the bytes it sent."""

    def __init__(self, content):
        import hashlib
        self._hash = hashlib.sha256()
        self.sha256 = None
        if isinstance(content, (bytes, bytearray, memoryview)):
            self._view, self._path, self.size = memoryview(content), None, len(content)
        else:
            self._view, self._path = None, Path(content)
            self.size = self._path.stat().st_size

    def chunks(self):
        if self._view is not None:
            for i in range(0, self.size, ipc.CHUNK):
                chunk = self._view[i:i + ipc.CHUNK]
                self._hash.update(chunk)
                yield chunk
        else:
            sent, buf = 0, bytearray(ipc.CHUNK)
            with open(self._path, "rb", buffering=0) as fh:
                while sent < self.size:
                    n = fh.readinto(buf)
                    if not n:
                        raise ipc.ProtocolError("the spooled upload is shorter than it was")
                    n = min(n, self.size - sent)
                    self._hash.update(memoryview(buf)[:n])
                    yield memoryview(buf)[:n]
                    sent += n
        self.sha256 = self._hash.hexdigest()

    def digest(self) -> str:
        if self.sha256 is None:
            for _ in self.chunks():
                pass
        return self.sha256


def run(content, *, declared_sha256=None, filename=None, max_bytes: int, limits: Limits, position=None,
        out_dir: Path | None = None, product_id: str | None = None, hook=None, sandbox_mode: str | None = None,
        work_dir: Path | None = None, cpu_s: int | None = None) -> Result:
    """Run the worker stages (intake … product) of one upload in a fresh, sandboxed worker process. `content` is the
    bytes or the path of the spooled upload. Never raises for bad content, a limit or a misbehaving worker; raises
    sandbox.SandboxError when `sandbox_mode` is "required" and the worker could not establish the sandbox. See the
    module docstring."""
    hook = TEST_HOOK if hook is None else hook
    mode = sandbox_mode or SANDBOX_MODE
    res = Result()
    src = _Source(content)
    res.bytes = src.size
    t_start = time.monotonic()
    if src.size > max_bytes:                                   # never sent: the size limit is the protocol's own bound
        res.sha256 = src.digest()
        rec = _record_of(stages.intake_verdict(src.size, res.sha256, declared_sha256, max_bytes), "intake", res.sha256)
        rec["facts"].setdefault("time_limit_s", limits.stage_s.get("intake"))
        res.status, res.reasons = "quarantined", list(rec["reasons"])
        res.stages = [rec] + [stages.not_run(n) for n in stages.WORKER_STAGES[1:]]
        res.elapsed_s = round(time.monotonic() - t_start, 3)
        return res
    seq = ipc.Sequence()
    records = seq.records
    deadline_total = t_start + limits.total_s
    cpu_s = int(math.ceil(limits.total_s)) if cpu_s is None else int(cpu_s)
    p_r, c_w = os.pipe()                 # worker -> parent
    c_r, p_w = os.pipe()                 # parent -> worker
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1",
           "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
    work = proc = None
    current = "startup"
    started_at: dict = {}
    state = {"stage_deadline": deadline_total}
    refused = None
    try:
        work = _make_work_dir(work_dir, out_dir)
        scratch, staging = work / "scratch", work / "out"
        for d in (work / "newroot", scratch):
            d.mkdir()
        import json as _json
        cfg = {"mode": mode, "newroot": str(work / "newroot"), "cpu_s": cpu_s,
               "scratch_bytes": limits.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES,
               "fsize_bytes": limits.output_max_bytes, "deny": list(SANDBOX_DENY)}
        boot = _boot(limits.memory_mb, c_r, c_w, cfg)
        with open(work / "worker.stderr", "wb") as err:
            proc = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-c", boot], pass_fds=(c_r, c_w), env=env,
                                    cwd=str(scratch), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                    start_new_session=True, close_fds=True)
        res.worker_pid = proc.pid
        os.close(c_r)
        os.close(c_w)
        c_r = c_w = None
        state["stage_deadline"] = min(deadline_total, time.monotonic() + limits.stage_s["startup"])

        def deadline() -> float:
            return min(state["stage_deadline"], deadline_total)

        def watch() -> None:
            """The job's disk quota, checked every time the parent wakes while waiting for the worker (at least every
            0.25 s) and once more before a product is taken."""
            try:
                if (work / "worker.stderr").stat().st_size > sandbox.STDERR_MAX_BYTES:
                    raise _Disk("the worker wrote more than its diagnostic allowance")
            except FileNotFoundError:
                pass
            if _tree_bytes(scratch) > limits.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES:
                raise _Disk("output")

        pipe_in = ipc.Pipe(p_r, deadline=deadline, watch=watch)
        pipe_out = ipc.Pipe(p_w, deadline=deadline, watch=watch)

        def receive() -> dict:
            try:
                return pipe_in.control()
            except ipc.Deadline:
                raise _Timeout(current, "stage" if state["stage_deadline"] < deadline_total else "total") from None
            except ipc.Closed:
                raise _Died(current) from None

        def send(message: dict, chunks=None) -> None:
            try:
                pipe_out.send(message)
                if chunks is not None:
                    pipe_out.send_data(chunks)
            except ipc.Deadline:
                raise _Timeout(current, "stage" if state["stage_deadline"] < deadline_total else "total") from None
            except ipc.Closed:
                raise _Died(current) from None

        ready = seq.ready(receive())
        res.sandbox = ready["sandbox"]
        observe_worker(mode, res.sandbox)
        if mode == "required" and not sandbox.is_complete(res.sandbox):
            refused = sandbox.SandboxError("the BIM worker could not establish the required sandbox: "
                                           + "; ".join(res.sandbox.get("missing") or ["incomplete"]))
            logger.error("twin.bim.sandbox_refused %s", refused)
            raise _Died(current)
        send({"t": "job", "size": src.size, "max_bytes": max_bytes, "declared_sha256": declared_sha256,
              "filename": filename, "output_max_bytes": limits.output_max_bytes, "hook": hook}, src.chunks())
        seq.sha256 = res.sha256 = src.sha256
        while True:
            msg = receive()
            kind = msg["t"]
            if kind == "start":
                current = seq.start(msg)
                started_at[current] = time.monotonic()
                state["stage_deadline"] = min(deadline_total, started_at[current] + limits.stage_s[current])
            elif kind == "done":
                rec = seq.done(msg)
                if rec["stage"] == "product":
                    rec["input_sha256"] = (records.get("georeferencing") or {}).get("output_sha256")
                rec["facts"].setdefault("time_limit_s", limits.stage_s.get(rec["stage"]))
                current = "between stages"
                state["stage_deadline"] = deadline_total
            elif kind == "validated":
                validated = seq.validated(msg)
                res.status, res.reasons, res.facts = validated["status"], validated["reasons"], validated["facts"]
                res.peak_rss_mib = validated.get("peak_rss_mib")
                if res.status != "accepted":
                    break                                       # the worker ends by itself after a non-accepted file
                # the database part of georeferencing: registered footprint and residuals (parent, not timed per stage)
                geo = records["georeferencing"]
                t0 = time.perf_counter()
                extra_reasons, extra_facts = position(res.facts) if position is not None else ([], {})
                geo["facts"].update(extra_facts)
                geo["facts"]["registered_footprint_check_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
                if time.monotonic() > deadline_total:
                    raise _Timeout("georeferencing", "total")
                if extra_reasons:
                    geo["outcome"], geo["reasons"], geo["output_sha256"] = "failed", list(extra_reasons), None
                    res.status, res.reasons = "rejected", list(extra_reasons)
                    _send_quietly(pipe_out, {"t": "stop"})
                    break
                if out_dir is None:
                    _send_quietly(pipe_out, {"t": "stop"})
                    break
                seq.expect_product()
                current = "product"
                send({"t": "convert", "product_id": product_id})
            elif kind == "product":
                info = seq.product(msg, limits.output_max_bytes)
                res.peak_rss_mib = info.get("peak_rss_mib") if info.get("peak_rss_mib") is not None else res.peak_rss_mib
                total = sum(int(f["bytes"]) for f in info["files"].values()) + int(info["manifest_bytes"])
                if total > limits.output_max_bytes:              # refused before a byte of it is received
                    raise _Output(total)
                current = "product"
                watch()
                _receive_product(pipe_in, seq, info, staging, limits.output_max_bytes, receive)
                res.product = {k: info[k] for k in ("manifest_sha256", "files", "manifest_bytes", "limitations")}
                break
            elif kind == "product_failed":
                failed = seq.product_failed(msg)
                res.status, res.reasons = failed["status"], failed["reasons"]
                res.peak_rss_mib = failed.get("peak_rss_mib") if failed.get("peak_rss_mib") is not None else res.peak_rss_mib
                break
            else:
                raise ipc.ProtocolError("an unknown message kind")
        if res.product is not None:
            _publish(staging, Path(out_dir))
            res.out_dir = Path(out_dir)
    except _Timeout as t:
        stage = t.stage if t.stage in stages.STAGES else _next_stage(records)
        if t.stage == "startup":
            limit = limits.stage_s["startup"]
            msg = (f"the worker process did not start within {limit:g} s; the file is kept isolated and nothing from "
                   f"it was converted — upload it again later")
        elif t.which == "stage" and t.stage in limits.stage_s:
            msg = _TIME_MSG.format(stage=stage.replace("_", " "), limit=limits.stage_s[t.stage], total=limits.total_s)
            limit = limits.stage_s[t.stage]
        else:
            limit = limits.total_s
            msg = _TOTAL_MSG.format(stage=stage.replace("_", " "), total=limits.total_s)
        reason = _limit_reason("bim.time_limit", stage, msg)
        _kill(proc)
        _fail_stage(records, stage, "quarantined", [reason], started_at, limit)
        res.status, res.reasons, res.product = "quarantined", [reason], None
    except (_Output, _Disk) as o:
        _kill(proc)
        if isinstance(o, _Disk) and o.what != "output":
            stage = current if current in stages.STAGES else _next_stage(records)
            reason = _internal_reason(stage, f"protocol: {o.what}")
        else:
            stage = "product" if "georeferencing" in records and records["georeferencing"]["outcome"] == "passed" \
                else (current if current in stages.STAGES else _next_stage(records))
            reason = _output_reason(getattr(o, "total", limits.output_max_bytes + 1), limits.output_max_bytes)
            reason["stage"] = stage
        _fail_stage(records, stage, "quarantined", [reason], started_at, limits.stage_s.get(stage))
        res.status, res.reasons, res.product = "quarantined", [reason], None
    except (_Died, ipc.ProtocolError, OSError) as d:
        if isinstance(d, _Died) and proc is not None and refused is None:
            try:                                    # the pipe closed: the launcher is about to pass the exit status on
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        _kill(proc)
        stage = getattr(d, "stage", current)
        stage = stage if stage in stages.STAGES else _next_stage(records)
        if isinstance(d, ipc.ProtocolError):
            # the worker spoke outside the protocol: it is treated as hostile — stopped, nothing of it is kept
            logger.error("twin.bim.worker_protocol_violation pid=%s stage=%s what=%s", res.worker_pid, stage, d.what)
            reason = _internal_reason(stage, f"protocol: {d.what}")
            limit = None
        elif proc is not None and proc.returncode in (-signal.SIGXCPU, sandbox.EXIT_CPU):
            reason = _limit_reason("bim.time_limit", stage, _CPU_MSG.format(cpu=cpu_s, stage=stage.replace("_", " ")))
            limit = limits.stage_s.get(stage)
        else:
            if isinstance(d, OSError):
                logger.error("twin.bim.worker_io_error pid=%s stage=%s error=%s", res.worker_pid, stage, type(d).__name__)
            reason = _internal_reason(stage, None)
            limit = None
        _fail_stage(records, stage, "quarantined", [reason], started_at, limit)
        res.status, res.reasons, res.product = "quarantined", [reason], None
    finally:
        _kill(proc)
        for fd in (p_r, p_w, c_r, c_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if work is not None:
            if res.status == "quarantined" and res.reasons and res.reasons[0].get("code") in ("bim.internal_error", "bim.time_limit"):
                try:
                    with open(work / "worker.stderr", "rb") as fh:
                        fh.seek(max(0, os.fstat(fh.fileno()).st_size - 2000))
                        tail = fh.read(2000).decode("utf-8", "replace")
                    logger.warning("twin.bim.worker_died pid=%s exit=%s stderr_tail=%r", res.worker_pid,
                                   None if proc is None else proc.returncode, tail)
                except OSError:
                    pass
            shutil.rmtree(work, ignore_errors=True)
    if res.product is None and out_dir is not None:
        shutil.rmtree(Path(out_dir), ignore_errors=True)          # as before H16: a failed run leaves no product at out_dir
    if refused is not None:
        raise refused
    if res.sha256 is None:
        res.sha256 = src.digest()
    res.stages = [records.get(name) or stages.not_run(name) for name in stages.WORKER_STAGES]
    res.elapsed_s = round(time.monotonic() - t_start, 3)
    return res


SANDBOX_FILE = Path(__file__).with_name("sandbox.py")


def _boot(memory_mb: int, c_r: int, c_w: int, cfg: dict) -> str:
    """The worker's command line. In order: the address-space cap; sandbox.py loaded ON ITS OWN (standard library only)
    and its phase 1 — rlimits, namespaces, the fork — while the process is still single-threaded; only then the twin
    package (whose imports may start threads) and worker._child, which finishes the sandbox before it reads the job."""
    import json as _json
    return ("import resource,sys,json,importlib.util as u;"
            f"m={int(memory_mb)}*1048576;resource.setrlimit(resource.RLIMIT_AS,(m,m));"
            f"sp=u.spec_from_file_location('pe_bim_sandbox',{str(SANDBOX_FILE)!r});sb=u.module_from_spec(sp);"
            "sp.loader.exec_module(sb);"
            f"cfg=json.loads({_json.dumps(cfg)!r});cfg['report']=sb.begin(cfg,({c_r},{c_w}));"
            # the twin package imports duckdb (tiles3d inventory) — never used by the BIM stages, and its import starts
            # a thread pool: an empty stand-in keeps the worker single-threaded (anything that touched it would fail)
            "import types;sys.modules['duckdb']=types.ModuleType('duckdb');"
            f"sys.path.insert(0,{str(IMPORT_ROOT)!r});"
            "from PE.twin.bim import worker;"
            f"worker._child({c_r},{c_w},json.dumps(cfg))")


def _make_work_dir(work_dir, out_dir) -> Path:
    """The job's private directory: given by the API (under the BIM root's .work, same filesystem as the products), or
    made beside the product directory, or — without a product directory — in the system's temporary directory."""
    import secrets
    import tempfile
    if work_dir is not None:
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
        return work
    if out_dir is None:
        return Path(tempfile.mkdtemp(prefix="pe-bim-worker-"))
    parent = Path(out_dir).parent
    parent.mkdir(parents=True, exist_ok=True)
    work = parent / f".{Path(out_dir).name}.work-{secrets.token_hex(8)}"
    work.mkdir()
    return work


def _tree_bytes(path: Path) -> int:
    total = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        total += _tree_bytes(Path(e.path))
                    else:
                        total += e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def _receive_product(pipe_in, seq, info: dict, staging: Path, limit: int, receive) -> None:
    """Write the product files as the worker sends them — names from the fixed set only, sizes as announced, every byte
    counted against the output limit BEFORE it is written, digests computed here and compared with the announced ones."""
    import hashlib
    staging.mkdir()
    written = 0
    order = [(n, int(info["files"][n]["bytes"]), info["files"][n]["sha256"]) for n in sorted(info["files"])]
    order.append((ipc.MANIFEST_NAME, int(info["manifest_bytes"]), info["manifest_sha256"]))
    for name, size, want in order:
        seq.file(receive(), name, size)
        h = hashlib.sha256()
        fd = os.open(staging / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
        try:
            def sink(view, fd=fd, h=h):
                nonlocal written
                if written + len(view) > limit:
                    raise _Output(written + len(view))
                written += len(view)
                h.update(view)
                done = 0
                while done < len(view):
                    done += os.write(fd, view[done:])
            try:
                pipe_in.data(sink, size)
            except ipc.Deadline:
                raise _Timeout("product", "total") from None
            except ipc.Closed:
                raise _Died("product") from None
            os.fsync(fd)
        finally:
            os.close(fd)
        if h.hexdigest() != want:
            raise ipc.ProtocolError("a product file's bytes do not have the announced digest")
    seq.end(receive())


def _publish(staging: Path, out_dir: Path) -> None:
    """Atomic publication by the parent: the staged directory (fsynced) is renamed to its final name."""
    from .product import _swap
    from ..tiles3d import durable
    durable._fsync_dir(staging)
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    _swap(staging, out_dir)


def _send_quietly(pipe, msg: dict) -> None:
    try:
        pipe.send(msg)
    except (ipc.Closed, ipc.Deadline, OSError):
        pass


def _remove_partial(out_dir: Path) -> None:
    """Remove what a product stage left behind beside `out_dir` (the building / old / work siblings), nothing else."""
    parent = out_dir.parent
    if parent.is_dir():
        for p in parent.glob(f".{out_dir.name}.*"):
            shutil.rmtree(p, ignore_errors=True)


def _output_reason(total: int, limit: int) -> dict:
    return _limit_reason("bim.output_too_large", "product",
                         f"the 3D Tiles product would be {total} bytes, more than the limit of {limit} bytes; nothing "
                         f"was published — export a simpler model (lower level of detail) and upload again")


def _internal_reason(stage: str, detail) -> dict:
    reason = _limit_reason("bim.internal_error", stage,
                           f"the {stage.replace('_', ' ')} stage ended without a result (the worker process "
                           f"stopped); the file is kept isolated and nothing was converted — report it to the "
                           f"operator")
    if detail:
        reason["message"] = (f"the worker process broke the pipeline's rules during the {stage.replace('_', ' ')} stage "
                             f"and was stopped; the file is kept isolated and nothing was converted or stored — report "
                             f"it to the operator")
        reason["detail"] = str(detail)[:300]
    return reason


def _record_of(result, name: str, sha256: str) -> dict:
    return stages.record(name, result.outcome, reasons=result.reasons, facts=result.facts, started_at=stages.now_iso(),
                         duration_ms=0.0, input_sha256=sha256,
                         output_sha256=result.output_sha256 if result.outcome == "passed" else None)


class _Timeout(Exception):
    def __init__(self, stage, which):
        self.stage, self.which = stage, which


class _Died(Exception):
    def __init__(self, stage):
        self.stage = stage


class _Output(Exception):
    def __init__(self, total):
        self.total = total


class _Disk(Exception):
    def __init__(self, what):
        self.what = what


def _next_stage(records: dict) -> str:
    """The stage a failure outside any running stage is charged to: the first one without a passed record."""
    for name in stages.WORKER_STAGES:
        if name not in records or records[name].get("outcome") != "passed":
            return name
    return stages.WORKER_STAGES[-1]


def _fail_stage(records: dict, stage: str, outcome: str, reasons: list, started_at: dict, limit) -> None:
    t0 = started_at.get(stage)
    prev = None
    for name in stages.WORKER_STAGES:
        if name == stage:
            break
        prev = (records.get(name) or {}).get("output_sha256")
    records[stage] = stages.record(stage, outcome, reasons=reasons, facts={"time_limit_s": limit},
                                   started_at=stages.now_iso(),
                                   duration_ms=None if t0 is None else round((time.monotonic() - t0) * 1000.0, 3),
                                   input_sha256=prev)
    for name in stages.WORKER_STAGES[stages.WORKER_STAGES.index(stage) + 1:]:
        records.pop(name, None)                    # nothing a stopped worker said about a later stage is kept


def _kill(proc) -> None:
    """Kill the worker's whole process group and reap it (idempotent). The group holds the launcher and the worker
    proper; whatever the worker might have started lives in its PID namespace and dies with it (sandbox.py)."""
    if proc is None:
        return
    if proc.returncode is None:                # not reaped yet: the pid (= the group id) cannot have been reused
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:          # pragma: no cover - SIGKILL is not ignorable
            pass


# What the LAST worker of this process established (readiness reports it: a host that loses a layer after start-up —
# a sysctl changed, a policy reloaded — is no longer ready, instead of being judged by the start-up self-test alone).
LAST_WORKER: dict = {"at": None, "mode": None, "complete": None, "seccomp_verified": None, "missing": [], "refused": 0}
_LAST_LOCK = __import__("threading").Lock()


def observe_worker(mode: str, report: dict) -> None:
    complete = sandbox.is_complete(report)
    with _LAST_LOCK:
        LAST_WORKER.update(at=time.time(), mode=mode, complete=complete,
                           seccomp_verified=bool(report.get("seccomp_verified")),
                           missing=list(report.get("missing") or [])[:8])
        if mode == "required" and not complete:
            LAST_WORKER["refused"] += 1


def last_worker() -> dict:
    with _LAST_LOCK:
        return dict(LAST_WORKER, missing=list(LAST_WORKER["missing"]))


def selftest(mode: str, *, memory_mb: int = 512) -> dict:
    """Start one worker, let it establish the sandbox and report (it is given no file). -> the sandbox report.
    Raises sandbox.SandboxError when `mode` is "required" and the report is not complete (the API refuses to start)."""
    work = Path(__import__("tempfile").mkdtemp(prefix="pe-bim-selftest-"))
    p_r, c_w = os.pipe()
    c_r, p_w = os.pipe()
    proc = None
    try:
        (work / "newroot").mkdir()
        (work / "scratch").mkdir()
        import json as _json
        cfg = {"mode": mode, "newroot": str(work / "newroot"), "cpu_s": 10, "scratch_bytes": 1024 * 1024,
               "fsize_bytes": 1024 * 1024, "deny": list(SANDBOX_DENY)}
        boot = _boot(int(memory_mb), c_r, c_w, cfg)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1"}
        with open(work / "worker.stderr", "wb") as err:
            proc = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-c", boot], pass_fds=(c_r, c_w), env=env,
                                    cwd=str(work / "scratch"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=err, start_new_session=True, close_fds=True)
        os.close(c_r)
        os.close(c_w)
        c_r = c_w = None
        end = time.monotonic() + 30.0
        try:
            report = ipc.check_ready(ipc.Pipe(p_r, deadline=lambda: end).control())["sandbox"]
        except (ipc.Closed, ipc.Deadline, ipc.ProtocolError) as exc:
            tail = (work / "worker.stderr").read_bytes()[-600:].decode("utf-8", "replace")
            raise sandbox.SandboxError(f"the BIM worker did not start ({type(exc).__name__}): {tail}") from None
    finally:
        _kill(proc)
        for fd in (p_r, p_w, c_r, c_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        shutil.rmtree(work, ignore_errors=True)
    if mode == "required" and not sandbox.is_complete(report):
        raise sandbox.SandboxError("TWIN_BIM_SANDBOX=required, but this host does not let the BIM worker establish its "
                                   "sandbox: " + "; ".join(report.get("missing") or ["incomplete"])
                                   + " — see twin/bim/SECURITY.md (unprivileged user namespaces must be allowed), or "
                                     "run the API unit with the hardening of deploy/twin-api.service.example")
    return report


# ---- the worker process ------------------------------------------------------------------------------------------
def _peak_rss_mib() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _apply_hook(hook, stage: str, facts: dict | None = None) -> None:
    if not hook or hook.get("stage") != stage:
        return
    action = hook.get("action")
    if action == "sleep":
        time.sleep(float(hook.get("seconds", 60)))
    elif action == "exit":
        os._exit(3)
    elif action == "allocate":
        hold, chunk, total = [], 64 * 1024 * 1024, int(hook.get("bytes", 1 << 40))
        while sum(len(b) for b in hold) < total:
            b = bytearray(chunk)                     # zero-filled: the pages are touched
            hold.append(b)
        del hold
    elif action == "burn":
        end = time.process_time() + float(hook.get("seconds", 60))
        while time.process_time() < end:
            pass
    elif action == "stderr":
        left = int(hook.get("bytes", 8 * 1024 * 1024))
        while left > 0:
            left -= os.write(2, b"x" * min(left, 65536))
    elif action == "spill":
        # many files, none over the per-file limit: only an AGGREGATE limit stops this
        for i in range(int(hook.get("files", 8))):
            with open(f"spill-{i}.bin", "wb") as fh:
                fh.write(b"\0" * int(hook.get("bytes", 1024 * 1024)))
    elif action == "fork" and facts is not None:
        # a fork bomb, and a child that tries to outlive the worker in its own session
        made, errors = 0, []
        for _ in range(int(hook.get("files", 8))):
            try:
                pid = os.fork()
            except OSError as exc:
                errors.append(exc.errno)
                continue
            if pid == 0:
                try:
                    os.setsid()
                except OSError:
                    pass
                time.sleep(float(hook.get("seconds", 60)))
                os._exit(0)
            made += 1
        facts["_test_fork"] = {"children_started": made, "errors": errors}
    elif action == "probe" and facts is not None:
        facts["_test_probe"] = sandbox.probe(hook.get("probe") or {})


def _preload() -> None:
    """Everything the stages import lazily, loaded BEFORE the filesystem view is entered."""
    import errno, hashlib, json, secrets, socket, threading  # noqa: F401,E401
    import numpy  # noqa: F401
    from . import Validation, product  # noqa: F401
    from .product import BimError, convert, verify_product  # noqa: F401


def _child(rfd: int, wfd: int, cfg=None) -> None:
    import json
    from . import MAX_BYTES
    cfg = json.loads(cfg) if cfg else {"mode": "preferred", "newroot": None, "cpu_s": int(TOTAL_S),
                                       "scratch_bytes": 2 * MAX_BYTES, "fsize_bytes": 2 * MAX_BYTES, "deny": ["namespaces"]}
    cfg["readonly"] = sandbox.runtime_paths(str(IMPORT_ROOT))
    report = cfg.pop("report", None)
    if report is None:
        report = sandbox.begin(cfg, (rfd, wfd))
    report = sandbox.finish(cfg, report, preload=_preload)
    chan = ipc.Blocking(rfd, wfd)
    chan.send({"t": "ready", "pid": os.getpid(), "sandbox": report})
    try:
        job = ipc.check_job(chan.control(), hard_max_bytes=MAX_BYTES)
        content = bytearray(job["size"])                 # the ONE copy of the upload in this process
        chan.data_into(memoryview(content))
    except ipc.Closed:
        os._exit(0)                                      # the parent only wanted the sandbox report (selftest)
    except ipc.ProtocolError as exc:
        os.write(2, f"job refused: {exc.what}\n".encode())
        os._exit(4)
    hook = job.get("hook")
    run_ = stages.Run(content, declared_sha256=job["declared_sha256"], filename=job["filename"],
                      max_bytes=job["max_bytes"])
    del content

    def on_done(rec: dict) -> None:
        if rec["stage"] == "profiling":
            run_.content = None                          # the decoded text replaces the bytes
        chan.send({"t": "done", "record": rec})

    stages.run_stages(run_, stages.VALIDATION_STAGES, on_start=lambda n: chan.send({"t": "start", "stage": n}),
                      on_done=on_done, hook=(lambda n: _apply_hook(hook, n, run_.facts)) if hook else None)
    facts = {k: v for k, v in run_.facts.items()}
    if hook and hook.get("action") == "env":
        facts["_test_env"] = dict(os.environ)          # test-only: what the worker's environment holds
    chan.send({"t": "validated", "status": run_.status, "reasons": run_.reasons, "sha256": run_.sha256,
               "facts": facts, "peak_rss_mib": _peak_rss_mib()})
    if run_.status != "accepted":
        return
    try:
        cmd = ipc.check_command(chan.control())
    except (ipc.Closed, ipc.ProtocolError):
        return
    if cmd["t"] != "convert":
        return
    _product_stage(run_, cmd, job, chan, hook, report)


def _product_stage(run_, cmd: dict, job: dict, chan, hook, report: dict) -> None:
    import errno
    from . import Validation
    from .product import MANIFEST_NAME, BimError, OutputTooLarge, convert, verify_product
    out_dir, product_id, limit = Path("product"), cmd["product_id"], int(job["output_max_bytes"])
    chan.send({"t": "start", "stage": "product"})
    started, t0 = stages.now_iso(), time.perf_counter()
    reasons, facts, outcome, info = [], {"output_max_bytes": limit}, "passed", None
    try:
        if hook and hook.get("stage") == "product" and hook.get("action") == "conversion_failed":
            raise BimError("synthetic validator failure (test hook)")
        _apply_hook(hook, "product", facts)
        if hook and hook.get("stage") == "product" and hook.get("action") == "write":
            out_dir.mkdir(parents=True, exist_ok=True)
            with open(out_dir / "oversized.bin", "wb") as fh:
                fh.write(b"\0" * int(hook.get("bytes", limit + 1)))
        validation = Validation("accepted", [], run_.sha256, run_.size, run_.facts, run_.model)
        product = convert(validation, out_dir, product_id=product_id, output_max_bytes=limit)
        verdict = verify_product(out_dir)
        manifest_bytes = (out_dir / MANIFEST_NAME).stat().st_size
        total = sum(int(f["bytes"]) for f in product.files.values()) + manifest_bytes
        facts.update(files={k: dict(v) for k, v in product.files.items()}, manifest_sha256=product.manifest_sha256,
                     output_bytes=total, verified=bool(verdict["ok"]), profile=product.manifest.get("profile"),
                     converter=dict(product.manifest.get("converter") or {}))
        if total > limit:
            outcome, reasons = "quarantined", [_output_reason(total, limit)]
        elif not verdict["ok"]:
            outcome = "failed"
            reasons = [{"code": "bim.conversion_failed", "message": "the 3D Tiles output did not pass the project "
                                                                    "validator on re-reading; nothing was published"}]
        else:
            info = {"manifest_sha256": product.manifest_sha256, "files": dict(product.files),
                    "manifest_bytes": manifest_bytes,
                    "limitations": list(product.manifest.get("limitations") or [])}
    except MemoryError:
        outcome, reasons = "quarantined", [_limit_reason(
            "bim.memory_limit", "product", "the product stage needed more memory than the pipeline's limit; nothing "
                                           "was published — export a simpler model and upload again")]
    except OutputTooLarge as exc:
        outcome, reasons = "quarantined", [_output_reason(exc.total, limit)]
    except OSError as exc:
        if exc.errno == errno.EFBIG or (exc.errno in (errno.ENOSPC, errno.EDQUOT) and report.get("filesystem_view")):
            outcome, reasons = "quarantined", [_output_reason(limit + 1, limit)]      # the scratch space is the limit
        else:
            outcome, reasons = "failed", [_conversion_failed()]
    except Exception:                                   # the converter or the validator refused the output
        outcome, reasons = "failed", [_conversion_failed()]
    if outcome != "passed":
        shutil.rmtree(out_dir, ignore_errors=True)
        _remove_partial(out_dir)
    rec = stages.record("product", outcome, reasons=reasons, facts=facts, started_at=started,
                        duration_ms=round((time.perf_counter() - t0) * 1000.0, 3), input_sha256=None,
                        output_sha256=info["manifest_sha256"] if info else None)
    chan.send({"t": "done", "record": rec})
    if info is None:
        chan.send({"t": "product_failed", "status": "quarantined" if outcome == "quarantined" else "rejected",
                   "reasons": reasons, "peak_rss_mib": _peak_rss_mib()})
        return
    chan.send({"t": "product", **info, "peak_rss_mib": _peak_rss_mib()})
    for name in sorted(info["files"]) + [MANIFEST_NAME]:
        path = out_dir / name
        chan.send({"t": "file", "name": name, "bytes": path.stat().st_size})
        chan.send_file(path)
    chan.send({"t": "end"})


def _conversion_failed() -> dict:
    return {"code": "bim.conversion_failed",
            "message": "The file passed the profile checks but its 3D Tiles output did not validate, so nothing was "
                       "published. Simplify the geometry to the supported profile and submit again."}
