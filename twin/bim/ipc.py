"""H16 (BIM-H03): the wire protocol between the twin API (parent) and the BIM worker (child). No pickle, nothing that
can execute on receipt: length-prefixed FRAMES over two pipes, JSON control messages checked against an explicit schema,
and RAW byte frames for file content (never base64 / text).

    frame   = type (1 byte: b"J" control | b"D" raw data) + length (4 bytes, big endian, unsigned) + payload
    control = UTF-8 JSON object {"t": kind, …}; at most MAX_CONTROL_BYTES; NaN / Infinity refused; duplicate keys refused
    data    = at most MAX_DATA_BYTES of raw bytes belonging to the transfer the last control message announced

The length is checked against the limit of its frame type BEFORE anything is allocated or read — on BOTH sides. The
parent treats the child as hostile (it has parsed an untrusted file): every message is validated for type, enumeration,
size, numeric range and for its place in the stage sequence (`Sequence`); a violation raises `ProtocolError`, on which
the parent kills the worker and quarantines the upload. The child validates its job the same way (`check_job`).

    parent -> child   job {size, max_bytes, declared_sha256, filename, output_max_bytes, hook}  + data frames (size bytes)
                      convert {product_id}   |   stop {}
    child  -> parent  ready {pid, sandbox}
                      start {stage}   done {record}                       (the six validation stages, in order)
                      validated {status, reasons, sha256, facts, peak_rss_mib}
                      start {stage: product}   done {record}
                      product {manifest_sha256, files, manifest_bytes, limitations, peak_rss_mib}
                          then per file, in the order of `files` and the manifest last:  file {name, bytes} + data frames
                          then  end {}
                      product_failed {status, reasons, peak_rss_mib}

Memory: the file content crosses the pipe in data frames of CHUNK bytes. The parent streams it from the spooled upload
(it never holds the body); the child reads it straight into ONE buffer of the announced size. Product files come back
the same way and the parent writes them to disk as they arrive, counting every byte against the output limit.
"""
from __future__ import annotations

import json
import math
import os
import re
import select
import struct
import time

from . import stages

MAX_CONTROL_BYTES = 1024 * 1024          # one control message (the largest measured is ~11 KiB: FIXTURES.md "IPC")
MAX_DATA_BYTES = 1024 * 1024             # one raw data frame
CHUNK = 256 * 1024                       # what either side sends per data frame
HEADER = struct.Struct(">cI")
CONTROL, DATA = b"J", b"D"

MAX_STRING = 8192
MAX_DEPTH = 12
MAX_NODES = 100_000                      # values in one `facts` / reason tree
MAX_REASONS = 256
PRODUCT_FILES = ("tileset.json", "shell.glb", "interior.glb")      # product.CONTENT + the tileset; the manifest is separate
MANIFEST_NAME = "bim-manifest.json"
_SHA = re.compile(r"^[0-9a-f]{64}$")
_CODE = re.compile(r"^bim\.[a-z0-9_]{1,60}$")
_PRODUCT_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
HOOK_ACTIONS = ("sleep", "allocate", "exit", "env", "conversion_failed", "write", "probe", "fork", "burn", "spill",
                "stderr")
SANDBOX_KEYS = ("mode", "user_namespace", "network_namespace", "pid_namespace", "mount_namespace", "filesystem_view",
                "no_new_privs", "capabilities_dropped", "seccomp", "seccomp_verified", "architecture", "rlimits",
                "complete", "missing")
_ARCH = re.compile(r"^[A-Za-z0-9_.-]{1,30}/(32|64)$")


class ProtocolError(Exception):
    """The peer broke the protocol. `what` is a short, safe description (never the peer's bytes)."""

    def __init__(self, what: str):
        super().__init__(what)
        self.what = what


class Closed(Exception):
    """The peer closed its end (the process ended)."""


class Deadline(Exception):
    """The deadline passed while reading or writing."""


# ---- JSON, strictly -----------------------------------------------------------------------------------------------
def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key")
        out[k] = v
    return out


def _json_default(o):
    """numpy scalars and tuples / sets the stages may leave in facts; nothing else (no object is ever serialised)."""
    item = getattr(o, "item", None)
    if callable(item) and type(o).__module__ == "numpy":
        return item()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    raise TypeError(f"{type(o).__name__} is not part of the BIM worker protocol")


def encode(message: dict) -> bytes:
    data = json.dumps(message, separators=(",", ":"), ensure_ascii=True, allow_nan=False, default=_json_default).encode("ascii")
    if len(data) > MAX_CONTROL_BYTES:
        raise ProtocolError("a control message would exceed the frame limit")
    return HEADER.pack(CONTROL, len(data)) + data


def decode(payload: bytes) -> dict:
    try:
        msg = json.loads(payload.decode("utf-8"), parse_constant=_no_constant, object_pairs_hook=_no_duplicates)
    except RecursionError:
        raise ProtocolError("a control message is nested too deeply") from None
    except (ValueError, UnicodeDecodeError):
        raise ProtocolError("a control frame is not a JSON object (a pickle or other payload is never interpreted)") from None
    if not isinstance(msg, dict) or not isinstance(msg.get("t"), str) or len(msg["t"]) > 32:
        raise ProtocolError("a control frame is not a message object")
    return msg


# ---- frames over a pipe: the deadline-aware side (the parent) ---------------------------------------------------
class Pipe:
    """One direction of the conversation on a non-blocking file descriptor. Every wait is bounded by `deadline()`
    (a callable returning a time.monotonic() value) and interrupted every `tick` seconds to call `watch()` — the
    parent's check of the worker's disk use."""

    def __init__(self, fd: int, *, deadline, watch=None, tick: float = 0.25):
        self.fd, self.deadline, self.watch, self.tick = fd, deadline, watch, tick
        os.set_blocking(fd, False)

    def _wait(self, write: bool) -> None:
        while True:
            left = self.deadline() - time.monotonic()
            if left <= 0:
                raise Deadline()
            r, w, _ = select.select([] if write else [self.fd], [self.fd] if write else [], [], min(left, self.tick))
            if self.watch is not None:
                self.watch()
            if r or w:
                return

    def read_into(self, view: memoryview) -> None:
        got = 0
        while got < len(view):
            try:
                n = os.readv(self.fd, [view[got:]])
            except BlockingIOError:
                self._wait(False)
                continue
            except OSError:
                raise Closed() from None
            if n == 0:
                raise Closed()
            got += n

    def read_exact(self, n: int) -> bytes:
        buf = bytearray(n)
        self.read_into(memoryview(buf))
        return bytes(buf)

    def header(self) -> tuple:
        """The next frame's (type, length) — validated before anything of the payload is read or allocated."""
        kind, length = HEADER.unpack(self.read_exact(HEADER.size))
        if kind == CONTROL:
            if length > MAX_CONTROL_BYTES:
                raise ProtocolError("an oversized control frame was announced")
        elif kind == DATA:
            if length > MAX_DATA_BYTES or length == 0:
                raise ProtocolError("an oversized or empty data frame was announced")
        else:
            raise ProtocolError("an unknown frame type was received (not this protocol — e.g. a pickle stream)")
        return kind, length

    def control(self) -> dict:
        kind, length = self.header()
        if kind != CONTROL:
            raise ProtocolError("a data frame arrived where a control message was expected")
        return decode(self.read_exact(length))

    def data(self, sink, total: int) -> None:
        """Exactly `total` raw bytes in data frames, handed to `sink(memoryview)` chunk by chunk (never accumulated)."""
        buf = bytearray(min(MAX_DATA_BYTES, max(total, 1)))
        left = total
        while left > 0:
            kind, length = self.header()
            if kind != DATA:
                raise ProtocolError("a control message arrived inside a file transfer")
            if length > left:
                raise ProtocolError("more file bytes were sent than announced")
            view = memoryview(buf)[:length]
            self.read_into(view)
            sink(view)
            left -= length

    def write(self, data) -> None:
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            try:
                sent += os.write(self.fd, view[sent:sent + 65536])
            except BlockingIOError:
                self._wait(True)
            except OSError:
                raise Closed() from None

    def send(self, message: dict) -> None:
        self.write(encode(message))

    def send_data(self, chunks) -> None:
        for chunk in chunks:
            if chunk:
                self.write(HEADER.pack(DATA, len(chunk)))
                self.write(chunk)


# ---- frames over a pipe: the simple blocking side (the worker) ---------------------------------------------------
class Blocking:
    def __init__(self, rfd: int, wfd: int):
        self.rfd, self.wfd = rfd, wfd

    def _read_into(self, view: memoryview) -> None:
        got = 0
        while got < len(view):
            n = os.readv(self.rfd, [view[got:]])
            if n == 0:
                raise Closed()
            got += n

    def _header(self) -> tuple:
        raw = bytearray(HEADER.size)
        self._read_into(memoryview(raw))
        kind, length = HEADER.unpack(raw)
        if (kind == CONTROL and length <= MAX_CONTROL_BYTES) or (kind == DATA and 0 < length <= MAX_DATA_BYTES):
            return kind, length
        raise ProtocolError("a frame of an unknown type or over the limit was announced")

    def control(self) -> dict:
        kind, length = self._header()
        if kind != CONTROL:
            raise ProtocolError("a data frame arrived where a control message was expected")
        buf = bytearray(length)
        self._read_into(memoryview(buf))
        return decode(bytes(buf))

    def data_into(self, view: memoryview) -> None:
        """Fill `view` (the ONE buffer of the announced size) from data frames."""
        got = 0
        while got < len(view):
            kind, length = self._header()
            if kind != DATA or length > len(view) - got:
                raise ProtocolError("the file transfer does not match the announced size")
            self._read_into(view[got:got + length])
            got += length

    def _write(self, data) -> None:
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            sent += os.write(self.wfd, view[sent:sent + 65536])

    def send(self, message: dict) -> None:
        self._write(encode(message))

    def send_file(self, path) -> None:
        with open(path, "rb", buffering=0) as fh:
            buf = bytearray(CHUNK)
            while True:
                n = fh.readinto(buf)
                if not n:
                    return
                self._write(HEADER.pack(DATA, n))
                self._write(memoryview(buf)[:n])


# ---- schema ------------------------------------------------------------------------------------------------------
def _fail(what: str):
    raise ProtocolError(what)


def _keys(obj, required: tuple, optional: tuple = (), what: str = "message") -> dict:
    if not isinstance(obj, dict):
        _fail(f"{what}: not an object")
    for k in obj:
        if k not in required and k not in optional:
            _fail(f"{what}: an unknown field")
    for k in required:
        if k not in obj:
            _fail(f"{what}: a required field is missing")
    return obj


def _int(v, lo: int, hi: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        _fail(f"{what}: not an integer in range")
    return v


def _number(v, lo: float, hi: float, what: str, none: bool = False):
    if v is None and none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        _fail(f"{what}: not a number in range")
    return v


def _text(v, limit: int, what: str, none: bool = False):
    if v is None and none:
        return None
    if not isinstance(v, str) or len(v) > limit:
        _fail(f"{what}: not a string within the limit")
    return v


def _sha(v, what: str, none: bool = False):
    if v is None and none:
        return None
    if not isinstance(v, str) or not _SHA.match(v):
        _fail(f"{what}: not a SHA-256")
    return v


def _tree(v, what: str, budget: list, depth: int = 0):
    """Bounded plain JSON (facts): depth, node count, string and key length."""
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_DEPTH:
        _fail(f"{what}: too large or too deep")
    if v is None or isinstance(v, bool):
        return
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            _fail(f"{what}: a number is not finite")
        return
    if isinstance(v, str):
        if len(v) > MAX_STRING:
            _fail(f"{what}: a string is too long")
        return
    if isinstance(v, list):
        for x in v:
            _tree(x, what, budget, depth + 1)
        return
    if isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str) or len(k) > 200:
                _fail(f"{what}: a key is not a short string")
            _tree(x, what, budget, depth + 1)
        return
    _fail(f"{what}: not plain JSON")


def _facts(v, what: str) -> dict:
    if not isinstance(v, dict):
        _fail(f"{what}: not an object")
    _tree(v, what, [MAX_NODES])
    return v


def _reasons(v, what: str) -> list:
    if not isinstance(v, list) or len(v) > MAX_REASONS:
        _fail(f"{what}: not a bounded list")
    for r in v:
        if not isinstance(r, dict) or not isinstance(r.get("code"), str) or not _CODE.match(r["code"]):
            _fail(f"{what}: a reason has no code of this pipeline")
        _text(r.get("message"), MAX_STRING, f"{what}: reason message")
        for k, x in r.items():
            if k == "stage":
                if x not in stages.STAGES:
                    _fail(f"{what}: a reason names an unknown stage")
            elif k not in ("code", "message", "entity", "detail"):
                _fail(f"{what}: a reason has an unknown field")
            else:
                _text(x, MAX_STRING, f"{what}: reason field")
    return v


_RECORD_KEYS = ("stage", "seq", "label", "outcome", "reasons", "facts", "started_at", "duration_ms", "input_sha256",
                "output_sha256")


def check_record(rec, expect_stage: str) -> dict:
    what = f"the record of stage {expect_stage}"
    _keys(rec, _RECORD_KEYS, what=what)
    if rec["stage"] != expect_stage:
        _fail(f"{what}: it names another stage (out of order or unknown)")
    if rec["seq"] != stages.STAGES.index(expect_stage) + 1 or rec["label"] != stages.STAGE_LABELS[expect_stage]:
        _fail(f"{what}: wrong sequence number or label")
    if rec["outcome"] not in ("passed", "failed", "quarantined", "not_run"):
        _fail(f"{what}: an outcome a worker stage cannot have")
    _reasons(rec["reasons"], what)
    _facts(rec["facts"], what)
    _text(rec["started_at"], 40, what, none=True)
    _number(rec["duration_ms"], 0, 1e9, what, none=True)
    _sha(rec["input_sha256"], what, none=True)
    _sha(rec["output_sha256"], what, none=True)
    if rec["outcome"] == "passed":
        if rec["reasons"] or rec["output_sha256"] is None:
            _fail(f"{what}: a passed stage has no reason and has its output digest")
    elif rec["outcome"] == "not_run":
        if rec["reasons"] or rec["facts"] or rec["output_sha256"] is not None or rec["started_at"] is not None:
            _fail(f"{what}: a stage that did not run carries results")
    else:
        if not rec["reasons"] or rec["output_sha256"] is not None:
            _fail(f"{what}: a stage that did not pass names its reasons and has no output digest")
    return rec


def check_sandbox(v) -> dict:
    _keys(v, SANDBOX_KEYS, what="the sandbox report")
    for k in SANDBOX_KEYS:
        if k == "mode":
            if v[k] not in ("required", "preferred"):
                _fail("the sandbox report: unknown mode")
        elif k == "missing":
            if not isinstance(v[k], list) or len(v[k]) > 16 or any(not isinstance(x, str) or len(x) > 200 for x in v[k]):
                _fail("the sandbox report: missing is a short list of strings")
        elif k == "seccomp":
            if v[k] not in (True, False, "unsupported_architecture"):
                _fail("the sandbox report: seccomp state")
        elif k == "architecture":
            if not isinstance(v[k], str) or not _ARCH.match(v[k]):
                _fail("the sandbox report: architecture")
        elif not isinstance(v[k], bool):
            _fail("the sandbox report: a state is not a boolean")
    return v


def check_ready(msg: dict) -> dict:
    _keys(msg, ("t", "pid", "sandbox"), what="ready")
    _int(msg["pid"], 1, 2 ** 22, "ready: pid")
    check_sandbox(msg["sandbox"])
    return msg


def check_hook(hook):
    """The test-only fault injection (worker.TEST_HOOK): never set by the API; still validated like everything else."""
    if hook is None:
        return None
    _keys(hook, ("action",), ("stage", "seconds", "bytes", "probe", "files"), what="hook")
    if hook["action"] not in HOOK_ACTIONS or hook.get("stage") not in (None,) + stages.WORKER_STAGES:
        _fail("hook: unknown action or stage")
    if "seconds" in hook:
        _number(hook["seconds"], 0, 3600, "hook: seconds")
    if "bytes" in hook:
        _int(hook["bytes"], 0, 1 << 44, "hook: bytes")
    if "files" in hook:
        _int(hook["files"], 1, 4096, "hook: files")
    if "probe" in hook:
        _facts(hook["probe"], "hook: probe")
    return hook


def check_job(msg: dict, *, hard_max_bytes: int) -> dict:
    """What the WORKER accepts as its job (the child validates the parent too)."""
    if msg.get("t") != "job":
        _fail("the first message is not a job")
    _keys(msg, ("t", "size", "max_bytes", "declared_sha256", "filename", "output_max_bytes", "hook"), what="job")
    _int(msg["max_bytes"], 1, hard_max_bytes, "job: max_bytes")
    _int(msg["size"], 0, msg["max_bytes"], "job: size")
    _text(msg["declared_sha256"], 128, "job: declared_sha256", none=True)
    _text(msg["filename"], 1024, "job: filename", none=True)
    _int(msg["output_max_bytes"], 64 * 1024, 1 << 40, "job: output_max_bytes")
    check_hook(msg["hook"])
    return msg


def check_command(msg: dict) -> dict:
    if msg.get("t") == "stop":
        return _keys(msg, ("t",), what="stop")
    if msg.get("t") != "convert":
        _fail("the command is neither convert nor stop")
    _keys(msg, ("t", "product_id"), what="convert")
    if not isinstance(msg["product_id"], str) or not _PRODUCT_ID.match(msg["product_id"]):
        _fail("convert: product_id")
    return msg


def check_product(msg: dict, output_max_bytes: int) -> dict:
    _keys(msg, ("t", "manifest_sha256", "files", "manifest_bytes", "limitations", "peak_rss_mib"), what="product")
    _sha(msg["manifest_sha256"], "product: manifest digest")
    files = msg["files"]
    if not isinstance(files, dict) or not 2 <= len(files) <= len(PRODUCT_FILES):
        _fail("product: files")
    for name, meta in files.items():
        if name not in PRODUCT_FILES:
            _fail("product: a file name outside the product directory's fixed names")
        _keys(meta, ("sha256", "bytes"), what="product: file")
        _sha(meta["sha256"], "product: file digest")
        _int(meta["bytes"], 1, 1 << 40, "product: file size")
    if "tileset.json" not in files or "shell.glb" not in files:
        _fail("product: the tileset or the shell is missing")
    _int(msg["manifest_bytes"], 1, MAX_CONTROL_BYTES * 4, "product: manifest size")
    lim = msg["limitations"]
    if not isinstance(lim, list) or len(lim) > 64 or any(not isinstance(x, str) or len(x) > 2000 for x in lim):
        _fail("product: limitations")
    _number(msg["peak_rss_mib"], 0, 1e7, "product: peak RSS", none=True)
    return msg


class Sequence:
    """The parent's view of where the worker is: which message may come next. Any other message is a violation."""

    def __init__(self, sha256: str | None = None):
        self.sha256 = sha256                 # the parent's own digest of the bytes it sent (None until known)
        self.index = 0                       # the next validation stage
        self.started = None
        self.stopped = False                 # a validation stage did not pass
        self.previous_out = None
        self.records: dict = {}
        self.phase = "ready"                 # ready -> stages -> validated -> product -> product_done -> files -> end

    def ready(self, msg: dict) -> dict:
        if self.phase != "ready" or msg.get("t") != "ready":
            _fail("the worker did not announce itself first")
        check_ready(msg)
        self.phase = "stages"
        return msg

    def start(self, msg: dict) -> str:
        _keys(msg, ("t", "stage"), what="start")
        stage = msg["stage"]
        if stage not in stages.WORKER_STAGES:
            _fail("start: an unknown stage")
        if self.started is not None:
            _fail("start: a stage was started while another is running")
        if self.phase == "stages":
            if self.stopped or self.index >= len(stages.VALIDATION_STAGES) or stage != stages.VALIDATION_STAGES[self.index]:
                _fail("start: a stage out of order")
        elif self.phase == "product":
            if stage != "product":
                _fail("start: only the product stage may start now")
        else:
            _fail("start: no stage may start now")
        self.started = stage
        return stage

    def done(self, msg: dict) -> dict:
        _keys(msg, ("t", "record"), what="done")
        if self.phase == "stages":
            if self.index >= len(stages.VALIDATION_STAGES):
                _fail("done: every validation stage is already recorded")
            name = stages.VALIDATION_STAGES[self.index]
        elif self.phase == "product":
            name = "product"
        else:
            _fail("done: no stage record is expected now")
        rec = check_record(msg["record"], name)
        if rec["outcome"] == "not_run":
            if self.started is not None or not self.stopped or name == "product":
                _fail("done: a stage is reported as not run although the pipeline had not stopped")
        else:
            if self.started != name:
                _fail("done: a result for a stage that was never started (a stage the worker was not asked to run)")
            if name == "intake":
                if self.sha256 is not None and rec["facts"].get("sha256") != self.sha256:
                    _fail("done: the intake digest is not the digest of the bytes that were sent")
                if rec["outcome"] == "passed" and self.sha256 is not None and rec["output_sha256"] != self.sha256:
                    _fail("done: the intake output digest is not the digest of the bytes that were sent")
            elif name != "product" and rec["input_sha256"] != self.previous_out:
                _fail("done: the stage's input digest is not the output digest of the stage before it")
            if rec["outcome"] != "passed":
                self.stopped = True
            self.previous_out = rec["output_sha256"]
        self.started = None
        self.records[name] = rec
        if self.phase == "stages":
            self.index += 1
        else:
            self.phase = "product_done"
        return rec

    def validated(self, msg: dict) -> dict:
        _keys(msg, ("t", "status", "reasons", "sha256", "facts", "peak_rss_mib"), what="validated")
        if self.phase != "stages" or self.index != len(stages.VALIDATION_STAGES) or self.started is not None:
            _fail("validated: before every validation stage was recorded")
        _reasons(msg["reasons"], "validated")
        _sha(msg["sha256"], "validated")
        _facts(msg["facts"], "validated: facts")
        _number(msg["peak_rss_mib"], 0, 1e7, "validated: peak RSS", none=True)
        failing = next((self.records[n] for n in stages.VALIDATION_STAGES if self.records[n]["outcome"] != "passed"), None)
        if failing is None:
            want = ("accepted", [])
        else:
            want = ("quarantined" if failing["outcome"] == "quarantined" else "rejected", failing["reasons"])
        if (msg["status"], msg["reasons"]) != want:
            _fail("validated: the status does not follow from the stage records")
        if self.sha256 is not None and msg["sha256"] != self.sha256:
            _fail("validated: the digest is not the digest of the bytes that were sent")
        self.phase = "validated"
        return msg

    def expect_product(self) -> None:
        if self.phase != "validated":
            _fail("convert: not after an accepted validation")
        self.phase = "product"

    def product(self, msg: dict, output_max_bytes: int) -> dict:
        rec = self.records.get("product")
        if self.phase != "product_done" or rec is None or rec["outcome"] != "passed":
            _fail("product: without a passed product stage")
        check_product(msg, output_max_bytes)
        if rec["output_sha256"] != msg["manifest_sha256"]:
            _fail("product: the manifest digest is not the product stage's output digest")
        self.phase = "files"
        return msg

    def product_failed(self, msg: dict) -> dict:
        _keys(msg, ("t", "status", "reasons", "peak_rss_mib"), what="product_failed")
        rec = self.records.get("product")
        if self.phase != "product_done" or rec is None or rec["outcome"] not in ("failed", "quarantined"):
            _fail("product_failed: without a product stage that did not pass")
        _reasons(msg["reasons"], "product_failed")
        _number(msg["peak_rss_mib"], 0, 1e7, "product_failed: peak RSS", none=True)
        if msg["status"] != ("quarantined" if rec["outcome"] == "quarantined" else "rejected") or msg["reasons"] != rec["reasons"]:
            _fail("product_failed: the status does not follow from the product stage record")
        self.phase = "end"
        return msg

    def file(self, msg: dict, expect_name: str, expect_bytes: int) -> dict:
        _keys(msg, ("t", "name", "bytes"), what="file")
        if self.phase != "files" or msg.get("t") != "file":
            _fail("file: no file transfer is expected now")
        if msg["name"] != expect_name:
            _fail("file: a name other than the next product file (a path outside the product directory is never written)")
        if isinstance(msg["bytes"], bool) or msg["bytes"] != expect_bytes:
            _fail("file: the size differs from the announced product")
        return msg

    def end(self, msg: dict) -> None:
        _keys(msg, ("t",), what="end")
        if self.phase != "files" or msg.get("t") != "end":
            _fail("end: the product transfer is not complete")
        self.phase = "end"
