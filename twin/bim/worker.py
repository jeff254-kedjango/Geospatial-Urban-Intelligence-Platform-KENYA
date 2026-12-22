"""M15 (H15-BIM, AC-15H-2): the BIM pipeline stages run in a WORKER SUBPROCESS under limits that hold PER STAGE.

    result = run(content, declared_sha256=..., filename=..., max_bytes=..., limits=Limits.from_env(env),
                 position=check, out_dir=root / product_uid, product_id=product_uid)

The parent (the twin API thread) starts one fresh Python process per upload (`python -B -E -s -c …`, its own process
group, a scrubbed environment — no database URL, no key, one BLAS thread), sends it the bytes, and enforces:

  time    every stage has a wall-clock deadline (Limits.stage_s), and the whole pipeline a total budget
          (Limits.total_s). The parent waits on the worker's pipe with the deadline; when it passes, the worker's
          process group is killed (SIGKILL) and reaped. -> quarantined, bim.time_limit, naming the stage.
  memory  the worker sets RLIMIT_AS (Limits.memory_mb) on itself BEFORE importing anything heavy; an allocation past it
          raises MemoryError inside the stage. -> quarantined, bim.memory_limit, naming the stage.
  output  the product stage writes under RLIMIT_FSIZE = Limits.output_max_bytes (SIGXFSZ ignored, so an oversized write
          fails with EFBIG) and the total of the product's files is checked against the same limit, in the worker and
          again in the parent. -> quarantined, bim.output_too_large; the partial directory is removed.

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
from multiprocessing.connection import Connection
from pathlib import Path

from . import stages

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
# {"stage": name, "action": "sleep" | "allocate" | "exit" | "env" | "conversion_failed" | "write", "seconds": s,
#  "bytes": n}
TEST_HOOK = None


class Result:
    __slots__ = ("status", "reasons", "sha256", "bytes", "facts", "stages", "product", "out_dir", "worker_pid",
                 "peak_rss_mib", "elapsed_s")

    def __init__(self):
        self.status, self.reasons, self.sha256, self.bytes, self.facts = None, [], None, 0, {}
        self.stages, self.product, self.out_dir, self.worker_pid, self.peak_rss_mib = [], None, None, None, None
        self.elapsed_s = None


def _limit_reason(code: str, stage: str, detail: str) -> dict:
    return {"code": code, "stage": stage, "message": detail}


_TOTAL_MSG = ("the pipeline's total time limit of {total:g} s ran out during the {stage} stage; the file is kept "
              "isolated and nothing from it was converted — export a simpler model (one building, lower level of "
              "detail) and upload again")
_TIME_MSG = ("the {stage} stage did not finish within its time limit of {limit:g} s (pipeline total {total:g} s); the "
             "file is kept isolated and nothing from it was converted — export a simpler model (one building, lower "
             "level of detail) and upload again")


def run(content: bytes, *, declared_sha256=None, filename=None, max_bytes: int, limits: Limits, position=None,
        out_dir: Path | None = None, product_id: str | None = None, hook=None) -> Result:
    """Run the worker stages (intake … product) of one upload in a fresh worker process. Never raises for bad content
    or a limit; see the module docstring."""
    hook = TEST_HOOK if hook is None else hook
    res = Result()
    res.bytes = len(content)
    records: dict = {}
    t_start = time.monotonic()
    deadline_total = t_start + limits.total_s
    p_r, c_w = os.pipe()                 # worker -> parent
    c_r, p_w = os.pipe()                 # parent -> worker
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1",
           "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
    boot = ("import resource,sys;"
            f"m={limits.memory_mb}*1048576;resource.setrlimit(resource.RLIMIT_AS,(m,m));"
            f"sys.path.insert(0,{str(IMPORT_ROOT)!r});"
            "from PE.twin.bim import worker;"
            f"worker._child({c_r},{c_w})")
    workdir = None
    proc = None
    current = "startup"
    started_at = {}
    conn_in = Connection(p_r, writable=False)
    conn_out = Connection(p_w, readable=False)
    try:
        import tempfile
        workdir = tempfile.mkdtemp(prefix="pe-bim-worker-")
        with open(os.path.join(workdir, "worker.stderr"), "wb") as err:
            proc = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-c", boot], pass_fds=(c_r, c_w), env=env,
                                    cwd=workdir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                    start_new_session=True, close_fds=True)
        res.worker_pid = proc.pid
        os.close(c_r)
        os.close(c_w)
        c_r = c_w = None
        stage_deadline = min(deadline_total, time.monotonic() + limits.stage_s["startup"])

        def receive():
            wait = min(stage_deadline, deadline_total) - time.monotonic()
            if wait <= 0 or not conn_in.poll(wait):
                raise _Timeout(current, "stage" if stage_deadline < deadline_total else "total")
            try:
                return conn_in.recv()
            except (EOFError, OSError):
                raise _Died(current) from None

        msg = receive()
        if msg[0] != "ready":
            raise _Died(current)
        try:
            conn_out.send(("job", {"content": content, "declared_sha256": declared_sha256, "filename": filename,
                                   "max_bytes": max_bytes, "output_max_bytes": limits.output_max_bytes,
                                   "hook": hook}))
        except OSError:
            raise _Died(current) from None
        validated = None
        product_sent = False
        while True:
            msg = receive()
            kind = msg[0]
            if kind == "start":
                current = msg[1]
                started_at[current] = time.monotonic()
                stage_deadline = min(deadline_total, started_at[current] + limits.stage_s[current])
            elif kind == "done":
                rec = msg[1]
                if rec["stage"] == "product" and rec["outcome"] != "not_run":
                    rec["input_sha256"] = (records.get("georeferencing") or {}).get("output_sha256")
                rec["facts"].setdefault("time_limit_s", limits.stage_s.get(rec["stage"]))
                records[rec["stage"]] = rec
                current = "between stages"
                stage_deadline = deadline_total
            elif kind == "validated":
                validated = msg[1]
                res.status, res.reasons, res.sha256, res.facts = (validated["status"], validated["reasons"],
                                                                   validated["sha256"], validated["facts"])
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
                    _send_quietly(conn_out, ("stop",))
                    break
                if out_dir is None:
                    _send_quietly(conn_out, ("stop",))
                    break
                try:
                    conn_out.send(("convert", {"out_dir": str(out_dir), "product_id": product_id}))
                except OSError:
                    raise _Died("product") from None
                product_sent = True
            elif kind == "product":
                res.product = msg[1]
                res.peak_rss_mib = msg[1].get("peak_rss_mib", res.peak_rss_mib)
                break
            elif kind == "product_failed":
                res.status, res.reasons = msg[1]["status"], msg[1]["reasons"]
                res.peak_rss_mib = msg[1].get("peak_rss_mib", res.peak_rss_mib)
                break
            else:
                raise _Died(current)
        if product_sent and res.product is not None:
            total = sum(int(f["bytes"]) for f in res.product["files"].values()) + int(res.product["manifest_bytes"])
            if total > limits.output_max_bytes:                  # the parent checks the worker's own check
                records["product"].update(outcome="quarantined", output_sha256=None,
                                          reasons=[_output_reason(total, limits.output_max_bytes)])
                res.status, res.reasons, res.product = "quarantined", records["product"]["reasons"], None
        if res.product is not None:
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
    except _Died as d:
        _kill(proc)
        stage = d.stage if d.stage in stages.STAGES else _next_stage(records)
        reason = _limit_reason("bim.internal_error", stage,
                               f"the {stage.replace('_', ' ')} stage ended without a result (the worker process "
                               f"stopped); the file is kept isolated and nothing was converted — report it to the "
                               f"operator")
        _fail_stage(records, stage, "quarantined", [reason], started_at, None)
        res.status, res.reasons, res.product = "quarantined", [reason], None
    finally:
        _kill(proc)
        for c in (conn_in, conn_out):
            try:
                c.close()
            except OSError:
                pass
        for fd in (c_r, c_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if workdir:
            if res.status == "quarantined" and res.reasons and res.reasons[0].get("code") == "bim.internal_error":
                try:
                    tail = Path(workdir, "worker.stderr").read_bytes()[-2000:].decode("utf-8", "replace")
                    logger.warning("twin.bim.worker_died pid=%s stderr_tail=%r", res.worker_pid, tail)
                except OSError:
                    pass
            shutil.rmtree(workdir, ignore_errors=True)
    if res.product is None and out_dir is not None:
        _remove_partial(Path(out_dir))
    if res.sha256 is None:
        import hashlib
        res.sha256 = hashlib.sha256(content).hexdigest()
    res.stages = [records.get(name) or stages.not_run(name) for name in stages.WORKER_STAGES]
    res.elapsed_s = round(time.monotonic() - t_start, 3)
    return res


def _send_quietly(conn, msg) -> None:
    try:
        conn.send(msg)
    except (BrokenPipeError, OSError):
        pass


def _remove_partial(out_dir: Path) -> None:
    """Remove what a product stage left behind (the directory and its building / old siblings), nothing else."""
    shutil.rmtree(out_dir, ignore_errors=True)
    parent = out_dir.parent
    if parent.is_dir():
        for p in parent.glob(f".{out_dir.name}.*"):
            shutil.rmtree(p, ignore_errors=True)


def _output_reason(total: int, limit: int) -> dict:
    return _limit_reason("bim.output_too_large", "product",
                         f"the 3D Tiles product would be {total} bytes, more than the limit of {limit} bytes; nothing "
                         f"was published — export a simpler model (lower level of detail) and upload again")


class _Timeout(Exception):
    def __init__(self, stage, which):
        self.stage, self.which = stage, which


class _Died(Exception):
    def __init__(self, stage):
        self.stage = stage


def _next_stage(records: dict) -> str:
    for name in stages.WORKER_STAGES:
        if name not in records:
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


def _kill(proc) -> None:
    """Kill the worker's whole process group and reap it (idempotent)."""
    if proc is None:
        return
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:          # pragma: no cover - SIGKILL is not ignorable
        pass


# ---- the worker process ------------------------------------------------------------------------------------------
def _peak_rss_mib() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _apply_hook(hook, stage: str) -> None:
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


def _child(rfd: int, wfd: int) -> None:
    conn_in, conn_out = Connection(rfd, writable=False), Connection(wfd, readable=False)
    conn_out.send(("ready", {"pid": os.getpid()}))
    _kind, job = conn_in.recv()
    hook = job.get("hook")
    run_ = stages.Run(job["content"], declared_sha256=job["declared_sha256"], filename=job["filename"],
                      max_bytes=job["max_bytes"])
    del job["content"]
    ledger = stages.run_stages(run_, stages.VALIDATION_STAGES, on_start=lambda n: conn_out.send(("start", n)),
                               on_done=lambda r: conn_out.send(("done", r)),
                               hook=(lambda n: _apply_hook(hook, n)) if hook else None)
    del ledger
    facts = {k: v for k, v in run_.facts.items()}
    if hook and hook.get("action") == "env":
        facts["_test_env"] = dict(os.environ)          # test-only: what the worker's environment holds
    conn_out.send(("validated", {"status": run_.status, "reasons": run_.reasons, "sha256": run_.sha256,
                                 "facts": facts, "peak_rss_mib": _peak_rss_mib()}))
    if run_.status != "accepted":
        return
    cmd = conn_in.recv()
    if cmd[0] != "convert":
        return
    _product_stage(run_, cmd[1], job, conn_out, hook)


def _product_stage(run_, cmd: dict, job: dict, conn_out, hook) -> None:
    from . import Validation
    from .product import BimError, convert, verify_product
    out_dir, product_id, limit = Path(cmd["out_dir"]), cmd["product_id"], int(job["output_max_bytes"])
    conn_out.send(("start", "product"))
    started, t0 = stages.now_iso(), time.perf_counter()
    in_sha = None
    reasons, facts, outcome, info = [], {"output_max_bytes": limit}, "passed", None
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    try:
        if hook and hook.get("stage") == "product" and hook.get("action") == "conversion_failed":
            raise BimError("synthetic validator failure (test hook)")
        _apply_hook(hook, "product")
        if hook and hook.get("stage") == "product" and hook.get("action") == "write":
            out_dir.mkdir(parents=True, exist_ok=True)
            with open(out_dir / "oversized.bin", "wb") as fh:
                fh.write(b"\0" * int(hook.get("bytes", limit + 1)))
        validation = Validation("accepted", [], run_.sha256, run_.size, run_.facts, run_.model)
        product = convert(validation, out_dir, product_id=product_id)
        verdict = verify_product(out_dir)
        total = sum(int(f["bytes"]) for f in product.files.values()) + (out_dir / "bim-manifest.json").stat().st_size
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
                    "manifest_bytes": (out_dir / "bim-manifest.json").stat().st_size,
                    "limitations": list(product.manifest.get("limitations") or [])}
    except MemoryError:
        outcome, reasons = "quarantined", [_limit_reason(
            "bim.memory_limit", "product", "the product stage needed more memory than the pipeline's limit; nothing "
                                           "was published — export a simpler model and upload again")]
    except OSError as exc:
        import errno
        if exc.errno == errno.EFBIG:
            outcome, reasons = "quarantined", [_output_reason(limit + 1, limit)]
        else:
            outcome, reasons = "failed", [_conversion_failed()]
    except Exception:                                   # the converter or the validator refused the output
        outcome, reasons = "failed", [_conversion_failed()]
    if outcome != "passed":
        _remove_partial(out_dir)
    rec = stages.record("product", outcome, reasons=reasons, facts=facts, started_at=started,
                        duration_ms=round((time.perf_counter() - t0) * 1000.0, 3), input_sha256=in_sha,
                        output_sha256=info["manifest_sha256"] if info else None)
    conn_out.send(("done", rec))
    if info is not None:
        info["peak_rss_mib"] = _peak_rss_mib()
        conn_out.send(("product", info))
    else:
        conn_out.send(("product_failed", {"status": "quarantined" if outcome == "quarantined" else "rejected",
                                          "reasons": reasons, "peak_rss_mib": _peak_rss_mib()}))


def _conversion_failed() -> dict:
    return {"code": "bim.conversion_failed",
            "message": "The file passed the profile checks but its 3D Tiles output did not validate, so nothing was "
                       "published. Simplify the geometry to the supported profile and submit again."}
