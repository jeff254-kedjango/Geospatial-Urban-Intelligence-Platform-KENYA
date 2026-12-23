"""H16 (BIM-H03) — the worker / API boundary: a bounded, schema-checked protocol that cannot execute on receipt.

The PARENT treats the worker as hostile. Each test starts a FAKE worker (a hostile program in the worker's place — it
is what a compromised parser would be) that breaks the protocol in one way, and asserts: the upload is quarantined with
a clear reason, the worker is killed and reaped, nothing is stored, and the calling process is unaffected (it goes on
to run a real upload). `test_a_pickle_from_the_worker_is_never_executed` is the reproduction of BIM-H03: on the code
before this round (multiprocessing.connection, i.e. pickle) the payload EXECUTED in the API process.

The child validates its job the same way. No database. Every IFC file is a SYNTHETIC fixture.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap

import pytest

from PE.twin import bim
from PE.twin.bim import ipc, stages, worker

from . import m12_bim_fixtures as F
from .test_m15_bim_limits import children, gone, small, stage_of

REAL_ROOT = worker.IMPORT_ROOT

# what every fake worker starts with: the frame writers, a reader of the job, and honest-looking stage records
PRELUDE = textwrap.dedent('''
    import hashlib, json, os, struct, sys, time
    LABELS = %(labels)r
    STAGES = %(stages)r
    SANDBOX = {"mode": "preferred", "user_namespace": False, "network_namespace": False, "pid_namespace": False,
               "mount_namespace": False, "filesystem_view": False, "no_new_privs": False, "capabilities_dropped": False,
               "seccomp": False, "seccomp_verified": False, "architecture": "x86_64/64",
               "rlimits": False, "complete": False, "missing": ["a fake worker"]}

    def raw(w, data):
        view = memoryview(data)
        while view:
            view = view[os.write(w, view):]

    def J(w, obj):
        d = json.dumps(obj).encode()
        raw(w, struct.pack(">cI", b"J", len(d)) + d)

    def D(w, data):
        raw(w, struct.pack(">cI", b"D", len(data)) + data)

    def exact(r, n):
        out = b""
        while len(out) < n:
            piece = os.read(r, n - len(out))
            if not piece:
                raise SystemExit(0)
            out += piece
        return out

    def control(r):
        kind, n = struct.unpack(">cI", exact(r, 5))
        return json.loads(exact(r, n))

    def job(r):
        msg = control(r)
        content = b""
        while len(content) < msg["size"]:
            kind, n = struct.unpack(">cI", exact(r, 5))
            content += exact(r, n)
        return msg, content

    def rec(stage, outcome="passed", inp=None, out=None, facts=None, reasons=None):
        return {"stage": stage, "seq": STAGES.index(stage) + 1, "label": LABELS[stage], "outcome": outcome,
                "reasons": reasons or [], "facts": facts or {}, "started_at": "2026-12-22T00:00:00.000Z",
                "duration_ms": 1.0, "input_sha256": inp, "output_sha256": out}

    def ready(w):
        J(w, {"t": "ready", "pid": os.getpid(), "sandbox": SANDBOX})

    def honest_validation(r, w):
        """ready, the job, six passed stages with chained digests, validated(accepted), then the parent's command."""
        ready(w)
        msg, content = job(r)
        sha = hashlib.sha256(content).hexdigest()
        prev = sha
        for i, name in enumerate(STAGES[:6]):
            J(w, {"t": "start", "stage": name})
            out = sha if name == "intake" else hashlib.sha256((name + sha).encode()).hexdigest()
            J(w, {"t": "done", "record": rec(name, inp=prev, out=out, facts={"sha256": sha} if name == "intake" else {})})
            prev = out
        J(w, {"t": "validated", "status": "accepted", "reasons": [], "sha256": sha, "facts": {}, "peak_rss_mib": 1.0})
        return control(r), sha
''') % {"labels": dict(stages.STAGE_LABELS), "stages": list(stages.STAGES)}


def fake_worker(tmp_path, monkeypatch, body: str) -> None:
    """Put a hostile program where the worker module is found: `_child(rfd, wfd, cfg)` is `body`."""
    root = tmp_path / "fake-root"
    pkg = root / "PE" / "twin" / "bim"
    pkg.mkdir(parents=True)
    (pkg / "worker.py").write_text(PRELUDE + "\n\ndef _child(r, w, cfg=None):\n" + textwrap.indent(textwrap.dedent(body), "    ") + "\n")
    monkeypatch.setattr(worker, "IMPORT_ROOT", root)


def hostile(tmp_path, *, limits=None, content=None):
    out = tmp_path / "products" / "p-1"
    before = set(children())
    res = worker.run(content if content is not None else F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES,
                     limits=limits or small(), out_dir=out, product_id="p-1")
    assert res.worker_pid and gone(res.worker_pid), "the hostile worker outlived the call"
    assert set(children()) <= before, "a process was left behind"
    assert res.product is None and res.out_dir is None and not out.exists(), "something of a hostile worker was stored"
    products = tmp_path / "products"
    assert not products.exists() or list(products.iterdir()) == [], "the work directory was left behind"
    assert res.status == "quarantined" and len(res.reasons) == 1
    assert [s["stage"] for s in res.stages] == list(stages.WORKER_STAGES)
    return res


def assert_protocol(res, fragment: str):
    r = res.reasons[0]
    assert r["code"] == "bim.internal_error" and "broke the pipeline's rules" in r["message"], r
    assert r["detail"].startswith("protocol: ") and fragment in r["detail"], r
    failing = next(s for s in res.stages if s["outcome"] == "quarantined")
    assert failing["reasons"] == res.reasons and failing["stage"] == r["stage"]
    assert all(s["outcome"] == "not_run" for s in res.stages[stages.WORKER_STAGES.index(r["stage"]) + 1:])


def assert_still_works(tmp_path, monkeypatch):
    """The calling (API) process is unaffected: with the real worker back, a real upload is accepted."""
    monkeypatch.setattr(worker, "IMPORT_ROOT", REAL_ROOT)
    res = worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "ok" / "p-2", product_id="p-2")
    assert res.status == "accepted" and bim.verify_product(tmp_path / "ok" / "p-2")["ok"] is True


# ---------------------------------------------------------------------------------------------------------------------
# BIM-H03: the reproduction
# ---------------------------------------------------------------------------------------------------------------------
def test_a_pickle_from_the_worker_is_never_executed(tmp_path, monkeypatch):
    """A compromised worker answers with a pickle whose __reduce__ runs a command. Before H16 the API process
    unpickled it (multiprocessing.connection.recv) and the command RAN in the API process. Now: not this protocol."""
    marker = tmp_path / "EXECUTED-IN-THE-API-PROCESS"
    fake_worker(tmp_path, monkeypatch, f'''
        import pickle
        class Exploit:
            def __reduce__(self):
                return (os.system, ("touch {marker}",))
        payload = pickle.dumps(("ready", Exploit()))
        raw(w, struct.pack("!i", len(payload)) + payload)          # the framing of multiprocessing.connection
        time.sleep(30)
    ''')
    res = hostile(tmp_path)
    assert not marker.exists(), "the worker's pickle was executed in the API process"
    assert_protocol(res, "unknown frame type")
    assert_still_works(tmp_path, monkeypatch)


def test_a_pickle_inside_a_control_frame_is_not_interpreted(tmp_path, monkeypatch):
    marker = tmp_path / "EXECUTED"
    fake_worker(tmp_path, monkeypatch, f'''
        import pickle
        class Exploit:
            def __reduce__(self):
                return (os.system, ("touch {marker}",))
        payload = pickle.dumps(Exploit())
        raw(w, struct.pack(">cI", b"J", len(payload)) + payload)
        time.sleep(30)
    ''')
    res = hostile(tmp_path)
    assert not marker.exists()
    assert_protocol(res, "not a JSON object")


# ---------------------------------------------------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------------------------------------------------
def test_an_oversized_frame_is_refused_before_anything_is_allocated(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        raw(w, struct.pack(">cI", b"J", 0xFFFFFFFF))                # "4 GiB of JSON follows"
        while True:
            raw(w, b"\\0" * 65536)
    ''')
    import resource
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    res = hostile(tmp_path)
    assert_protocol(res, "oversized control frame")
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 64 * 1024, "the parent allocated for the announced size"
    assert res.elapsed_s < 10
    assert_still_works(tmp_path, monkeypatch)


def test_an_oversized_data_frame_and_a_data_frame_out_of_place_are_refused(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        job(r)
        raw(w, struct.pack(">cI", b"D", 512 * 1024 * 1024))
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "oversized or empty data frame")
    monkeypatch.undo()
    fake_worker(tmp_path / "b", monkeypatch, '''
        ready(w)
        job(r)
        D(w, b"x" * 100)
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "data frame arrived where a control message was expected")


def test_a_truncated_frame_ends_as_a_dead_worker(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        job(r)
        raw(w, struct.pack(">cI", b"J", 500) + b'{"t": "start"')    # 13 of 500 bytes, then the process ends
    ''')
    res = hostile(tmp_path)
    assert res.reasons[0]["code"] == "bim.internal_error" and res.reasons[0]["stage"] == "intake"
    assert "ended without a result" in res.reasons[0]["message"]
    assert_still_works(tmp_path, monkeypatch)


def test_a_frame_that_never_completes_is_cut_off_at_the_deadline(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        job(r)
        raw(w, struct.pack(">cI", b"J", 1000))
        while True:                                                  # one byte a second, for ever
            raw(w, b" ")
            time.sleep(1)
    ''')
    res = hostile(tmp_path, limits=small(stage_s={"startup": 3.0}))
    assert res.reasons[0]["code"] == "bim.time_limit" and res.elapsed_s < 3.0 + 12.0


@pytest.mark.parametrize("stream, fragment", [
    ('while True:\n    J(w, {"t": "start", "stage": "intake"})', "while another is running"),
    ('while True:\n    J(w, {"t": "noise", "n": 1})', "unknown message kind"),
    ('while True:\n    raw(w, b"\\x00" * 65536)', "unknown frame type"),
])
def test_an_endless_stream_is_stopped_at_the_first_violation(tmp_path, monkeypatch, stream, fragment):
    fake_worker(tmp_path, monkeypatch, "ready(w)\njob(r)\n" + stream)
    res = hostile(tmp_path)
    assert_protocol(res, fragment)
    assert res.elapsed_s < 10


# ---------------------------------------------------------------------------------------------------------------------
# schema and state
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("message, fragment", [
    ({"t": "start", "stage": 5}, "unknown stage"),
    ({"t": "start", "stage": "unpacking"}, "unknown stage"),
    ({"t": "start", "stage": "persistence"}, "unknown stage"),                  # the API's stage, never the worker's
    ({"t": "start", "stage": "parsing"}, "out of order"),
    ({"t": "start", "stage": "product"}, "out of order"),
    ({"t": "start"}, "required field"),
    ({"t": "start", "stage": "intake", "extra": 1}, "unknown field"),
    ({"t": "done", "record": "passed"}, "not an object"),
    ({"t": "done", "record": {"stage": "intake"}}, "required field"),
    ({"t": "validated", "status": "accepted", "reasons": [], "sha256": "0" * 64, "facts": {}, "peak_rss_mib": 1}, "before every validation stage"),
    ({"t": "product", "manifest_sha256": "0" * 64, "files": {}, "manifest_bytes": 1, "limitations": [], "peak_rss_mib": 1}, "without a passed product stage"),
    ({"t": "end"}, "unknown message kind"),
    ({"t": 7}, "not a message object"),
    (["start"], "not a message object"),
])
def test_a_message_of_the_wrong_type_stage_or_moment_is_a_violation(tmp_path, monkeypatch, message, fragment):
    fake_worker(tmp_path, monkeypatch, f"ready(w)\njob(r)\nJ(w, {message!r})\ntime.sleep(30)")
    assert_protocol(hostile(tmp_path), fragment)


def test_a_ready_message_of_the_wrong_shape_is_a_violation(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, 'J(w, {"t": "ready", "pid": "1", "sandbox": SANDBOX})\ntime.sleep(30)')
    assert_protocol(hostile(tmp_path), "pid")
    monkeypatch.undo()
    fake_worker(tmp_path / "b", monkeypatch, 'J(w, {"t": "ready", "pid": 1, "sandbox": {"complete": True}})\ntime.sleep(30)')
    assert_protocol(hostile(tmp_path), "sandbox report")
    monkeypatch.undo()
    fake_worker(tmp_path / "c", monkeypatch, 'J(w, {"t": "start", "stage": "intake"})\ntime.sleep(30)')
    assert_protocol(hostile(tmp_path), "did not announce itself")


def test_a_passed_for_a_stage_that_was_never_started_is_a_violation(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        msg, content = job(r)
        sha = hashlib.sha256(content).hexdigest()
        J(w, {"t": "done", "record": rec("intake", inp=sha, out=sha, facts={"sha256": sha})})      # no start
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "never started")


def test_a_product_stage_the_worker_was_not_asked_to_run_is_a_violation(tmp_path, monkeypatch):
    """The worker reports the product stage passed (and a product) before the parent asked for a conversion."""
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        msg, content = job(r)
        sha = hashlib.sha256(content).hexdigest()
        J(w, {"t": "start", "stage": "intake"})
        J(w, {"t": "done", "record": rec("intake", inp=sha, out=sha, facts={"sha256": sha})})
        J(w, {"t": "done", "record": rec("product", out="0" * 64)})
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "names another stage")


def test_a_digest_that_is_not_the_digest_of_the_bytes_sent_is_a_violation(tmp_path, monkeypatch):
    """The integrity boundary: the parent hashes what it sends; the worker cannot claim another file was processed."""
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        job(r)
        other = "ab" * 32
        J(w, {"t": "start", "stage": "intake"})
        J(w, {"t": "done", "record": rec("intake", inp=other, out=other, facts={"sha256": other})})
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "not the digest of the bytes that were sent")


def test_a_broken_hash_chain_and_an_inconsistent_verdict_are_violations(tmp_path, monkeypatch):
    fake_worker(tmp_path, monkeypatch, '''
        ready(w)
        msg, content = job(r)
        sha = hashlib.sha256(content).hexdigest()
        J(w, {"t": "start", "stage": "intake"})
        J(w, {"t": "done", "record": rec("intake", inp=sha, out=sha, facts={"sha256": sha})})
        J(w, {"t": "start", "stage": "profiling"})
        J(w, {"t": "done", "record": rec("profiling", inp="cd" * 32, out="ef" * 32)})
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "not the output digest of the stage before")
    monkeypatch.undo()
    fake_worker(tmp_path / "b", monkeypatch, '''
        ready(w)
        msg, content = job(r)
        sha = hashlib.sha256(content).hexdigest()
        J(w, {"t": "start", "stage": "intake"})
        J(w, {"t": "done", "record": rec("intake", "quarantined", inp=sha, facts={"sha256": sha},
                                         reasons=[{"code": "bim.empty", "message": "empty"}])})
        for name in STAGES[1:6]:
            J(w, {"t": "done", "record": {**rec(name, "not_run"), "started_at": None, "duration_ms": None}})
        J(w, {"t": "validated", "status": "accepted", "reasons": [], "sha256": sha, "facts": {}, "peak_rss_mib": 1})
        time.sleep(30)
    ''')
    assert_protocol(hostile(tmp_path), "does not follow from the stage records")


# ---------------------------------------------------------------------------------------------------------------------
# the product: names, sizes, digests, the aggregate limit — enforced by the parent while it writes
# ---------------------------------------------------------------------------------------------------------------------
PRODUCT = '''
    cmd, sha = honest_validation(r, w)
    assert cmd["t"] == "convert"
    files = %(files)s
    manifest = b"{}"
    J(w, {"t": "start", "stage": "product"})
    msha = hashlib.sha256(manifest).hexdigest()
    J(w, {"t": "done", "record": rec("product", out=msha, facts={"output_max_bytes": 1})})
    announce = %(announce)s
    J(w, {"t": "product", "manifest_sha256": msha, "files": announce, "manifest_bytes": len(manifest), "limitations": [],
          "peak_rss_mib": 1.0})
    %(transfer)s
    time.sleep(30)
'''
HONEST_FILES = '{"tileset.json": b"{}", "shell.glb": b"glTF" + b"\\0" * 1000}'
HONEST_ANNOUNCE = '{n: {"sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)} for n, d in files.items()}'


def product_worker(tmp_path, monkeypatch, *, files=HONEST_FILES, announce=HONEST_ANNOUNCE, transfer="pass"):
    fake_worker(tmp_path, monkeypatch, PRODUCT % {"files": files, "announce": announce, "transfer": transfer})


def test_a_file_name_outside_the_product_directory_is_never_written(tmp_path, monkeypatch):
    target = tmp_path / "ESCAPED"
    product_worker(tmp_path, monkeypatch, files=f'{{"tileset.json": b"{{}}", "shell.glb": b"x", "../../ESCAPED": b"owned", "{target}": b"owned"}}')
    res = hostile(tmp_path)
    assert_protocol(res, "files")
    assert not target.exists() and not (tmp_path / "ESCAPED").exists()
    monkeypatch.undo()
    # … and a transfer that names another file than the announced one (a path) is refused before a byte is written
    product_worker(tmp_path / "b", monkeypatch, transfer=f'J(w, {{"t": "file", "name": "{target}", "bytes": 5}}); D(w, b"owned")')
    res = hostile(tmp_path)
    assert_protocol(res, "a path outside the product directory is never written")
    assert not target.exists()
    monkeypatch.undo()
    product_worker(tmp_path / "c", monkeypatch, announce='{"tileset.json": {"sha256": "0" * 64, "bytes": 2}, "shell.glb": {"sha256": "0" * 64, "bytes": 1}, "bim-manifest.json": {"sha256": "0" * 64, "bytes": 1}}')
    assert_protocol(hostile(tmp_path), "fixed names")
    assert_still_works(tmp_path, monkeypatch)


def test_product_bytes_that_do_not_match_the_announced_size_or_digest_are_refused(tmp_path, monkeypatch):
    product_worker(tmp_path, monkeypatch, transfer='J(w, {"t": "file", "name": "shell.glb", "bytes": len(files["shell.glb"])}); D(w, b"X" * len(files["shell.glb"]))')
    assert_protocol(hostile(tmp_path), "announced digest")
    monkeypatch.undo()
    product_worker(tmp_path / "b", monkeypatch, transfer='J(w, {"t": "file", "name": "shell.glb", "bytes": 10 ** 9})')
    assert_protocol(hostile(tmp_path), "size differs")
    monkeypatch.undo()
    product_worker(tmp_path / "c", monkeypatch, transfer='J(w, {"t": "file", "name": "shell.glb", "bytes": len(files["shell.glb"])})\n    while True:\n        D(w, b"\\0" * 65536)')
    assert_protocol(hostile(tmp_path), "more file bytes were sent than announced")


def test_the_aggregate_output_limit_is_enforced_by_the_parent_before_a_byte_is_received(tmp_path, monkeypatch):
    """BIM-H08, hostile side: three files, none over the limit, together over it — announced honestly. The parent
    refuses the product from its announcement; nothing is written."""
    cap = 256 * 1024
    product_worker(tmp_path, monkeypatch, files='{"tileset.json": b"t" * 120000, "shell.glb": b"s" * 120000, "interior.glb": b"i" * 120000}',
                   transfer='for n in sorted(files):\n        J(w, {"t": "file", "name": n, "bytes": len(files[n])}); D(w, files[n])')
    res = hostile(tmp_path, limits=small(output_max_bytes=cap))
    assert res.reasons[0]["code"] == "bim.output_too_large" and res.reasons[0]["stage"] == "product"
    assert "360002 bytes" in res.reasons[0]["message"] and str(cap) in res.reasons[0]["message"]
    assert stage_of(res, "product")["outcome"] == "quarantined"
    assert_still_works(tmp_path, monkeypatch)


def test_a_hostile_worker_cannot_leave_a_process_in_its_group(tmp_path, monkeypatch):
    """Without the PID namespace (as on a kernel that refuses it): the kill of the process GROUP is what removes a
    descendant. (With the namespace the kernel kills everything in it when its process 1 ends.)"""
    monkeypatch.setattr(worker, "SANDBOX_DENY", ("namespaces",))
    pidfile = tmp_path / "grandchild.pid"
    fake_worker(tmp_path, monkeypatch, f'''
        if os.fork() == 0:
            with open("{pidfile}", "w") as fh:
                fh.write(str(os.getpid()))
            time.sleep(120)
            os._exit(0)
        while not (os.path.exists("{pidfile}") and open("{pidfile}").read().strip()):
            time.sleep(0.02)
        ready(w)
        job(r)
        J(w, {{"t": "start", "stage": "nonsense"}})
        time.sleep(120)
    ''')
    res = hostile(tmp_path)
    assert_protocol(res, "unknown stage")
    grandchild = int(pidfile.read_text())
    import time
    for _ in range(50):
        if gone(grandchild):
            break
        time.sleep(0.1)
    else:
        os.kill(grandchild, 9)
        raise AssertionError("a descendant of the worker survived the kill of its process group")


# ---------------------------------------------------------------------------------------------------------------------
# the codec and the child's own validation
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("payload", [
    b'{"t": "start", "stage": NaN}', b'{"t": "x", "v": Infinity}', b'{"t": "a", "t": "b"}', b"[1, 2]", b'"start"',
    b"\x80\x04\x95", b'{"t": "start"', b"[" * 100000 + b"]" * 100000, b'{"t": "' + b"x" * 64 + b'"}',
])
def test_the_codec_refuses_everything_that_is_not_a_plain_message(payload):
    with pytest.raises(ipc.ProtocolError):
        ipc.decode(payload)


def test_the_codec_bounds_facts_and_never_serialises_an_object():
    with pytest.raises(ipc.ProtocolError):
        ipc._facts({"a": "x" * (ipc.MAX_STRING + 1)}, "facts")
    with pytest.raises(ipc.ProtocolError):
        ipc._facts({"a": list(range(ipc.MAX_NODES + 1))}, "facts")
    deep = {}
    cur = deep
    for _ in range(ipc.MAX_DEPTH + 2):
        cur["x"] = {}
        cur = cur["x"]
    with pytest.raises(ipc.ProtocolError):
        ipc._facts(deep, "facts")
    with pytest.raises(TypeError):
        ipc.encode({"t": "done", "record": object()})
    with pytest.raises(ValueError):
        ipc.encode({"t": "done", "x": float("nan")})
    with pytest.raises(ipc.ProtocolError):
        ipc.encode({"t": "done", "x": "y" * (ipc.MAX_CONTROL_BYTES + 1)})
    import numpy as np
    assert json.loads(ipc.encode({"t": "x", "v": np.float64(1.5), "n": np.int64(3), "p": (1, 2)})[ipc.HEADER.size:]) == \
        {"t": "x", "v": 1.5, "n": 3, "p": [1, 2]}


JOB = {"t": "job", "size": 10, "max_bytes": 100, "declared_sha256": None, "filename": "model.ifc", "output_max_bytes": 65536, "hook": None}


@pytest.mark.parametrize("change", [
    {"t": "convert"}, {"size": -1}, {"size": 101}, {"size": "10"}, {"size": True}, {"max_bytes": 0},
    {"max_bytes": bim.MAX_BYTES + 1}, {"declared_sha256": 5}, {"declared_sha256": "x" * 129}, {"filename": ["a"]},
    {"filename": "x" * 2000}, {"output_max_bytes": 10}, {"hook": {"action": "run", "stage": "intake"}},
    {"hook": {"action": "sleep", "stage": "nowhere"}}, {"hook": {"action": "sleep", "seconds": -1}},
    {"hook": {"action": "sleep", "command": "rm -rf /"}}, {"extra": 1},
])
def test_the_worker_validates_its_job(change):
    assert ipc.check_job(dict(JOB), hard_max_bytes=bim.MAX_BYTES)["size"] == 10
    with pytest.raises(ipc.ProtocolError):
        ipc.check_job({**JOB, **change}, hard_max_bytes=bim.MAX_BYTES)


def test_the_real_worker_refuses_a_job_outside_its_bounds_and_the_upload_is_quarantined(tmp_path):
    """Through the real worker: a job whose size limit is above the protocol's hard bound is refused by the CHILD."""
    out = tmp_path / "products" / "p-1"
    res = worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES + 1, limits=small(), out_dir=out, product_id="p-1")
    assert res.status == "quarantined" and res.reasons[0]["code"] == "bim.internal_error" and not out.exists()
    assert gone(res.worker_pid)


def test_a_file_over_the_size_limit_is_never_sent_to_a_worker(tmp_path):
    content = F.synthetic_ifc4()
    res = worker.run(content, max_bytes=1000, limits=small(), out_dir=tmp_path / "products" / "p-1", product_id="p-1")
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.too_large"] and res.worker_pid is None
    assert res.sha256 == hashlib.sha256(content).hexdigest() and stage_of(res, "intake")["outcome"] == "quarantined"
    assert stage_of(res, "intake")["facts"]["bytes"] == len(content)
    assert all(s["outcome"] == "not_run" for s in res.stages[1:]) and not (tmp_path / "products").exists()
    # the same verdict as the in-process validator
    v = bim.validate(content, max_bytes=1000)
    assert (v.status, v.reasons) == (res.status, res.reasons)


def test_the_real_worker_speaks_the_protocol_from_a_spooled_file_and_from_bytes(tmp_path):
    """The API hands the worker the PATH of the spooled upload (no body in memory); bytes still work (tests)."""
    content = F.synthetic_ifc4()
    path = tmp_path / "upload.bin"
    path.write_bytes(content)
    a = worker.run(path, max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "a" / "p-1", product_id="p-1")
    b = worker.run(content, max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "b" / "p-1", product_id="p-1")
    assert a.status == b.status == "accepted" and a.sha256 == b.sha256 == hashlib.sha256(content).hexdigest()
    assert a.product["files"] == b.product["files"] and a.bytes == len(content)
    for d in (tmp_path / "a" / "p-1", tmp_path / "b" / "p-1"):
        assert bim.verify_product(d)["ok"] is True
        assert sorted(p.name for p in d.iterdir()) == sorted(list(a.product["files"]) + ["bim-manifest.json"])
        for name, meta in a.product["files"].items():
            assert hashlib.sha256((d / name).read_bytes()).hexdigest() == meta["sha256"]
    assert sorted(p.name for p in (tmp_path / "a").iterdir()) == ["p-1"]


# ---------------------------------------------------------------------------------------------------------------------
# memory: the upload crosses the boundary as raw frames — measured
# ---------------------------------------------------------------------------------------------------------------------
RSS_SCRIPT = '''
import json, resource, sys
from pathlib import Path
root, path, how = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, root)
from PE.twin import bim
from PE.twin.bim import worker
from PE.twin.bim.worker import Limits
stage_s = {k: 12.0 for k in worker.TIMED}
limits = Limits(stage_s=stage_s, total_s=110.0, memory_mb=2048, output_max_bytes=2 * bim.MAX_BYTES)
def hwm():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
base = hwm()
content = Path(path).read_bytes() if how == "bytes" else path          # bytes: the body held in memory (request.body())
held = hwm()
res = worker.run(content, max_bytes=bim.MAX_BYTES, limits=limits)
print(json.dumps({"how": how, "status": res.status, "code": (res.reasons or [{}])[0].get("code"), "bytes": res.bytes,
                  "parent_base_mib": round(base, 1), "parent_after_body_mib": round(held, 1),
                  "parent_peak_mib": round(hwm(), 1), "parent_cost_mib": round(hwm() - base, 1),
                  "child_peak_mib": res.peak_rss_mib}))
'''


def measure_rss(root, path, how: str) -> dict:
    out = subprocess.run([sys.executable, "-B", "-c", RSS_SCRIPT, str(root), str(path), how], check=True, capture_output=True,
                         text=True, env={**os.environ, "OPENBLAS_NUM_THREADS": "1"})
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_a_maximum_size_upload_costs_the_api_process_no_copy_of_the_file(tmp_path, record_testsuite_property):
    """A 31 MiB file that is refused at profiling (so the worker's own peak is the transfer, not the parsing): the API
    process — which hands over a spooled file — grows by far less than the file; the worker holds one copy."""
    size = bim.MAX_BYTES - 1024 * 1024
    path = tmp_path / "max.bin"
    path.write_bytes(b"ISO-10303-21;\n" + b"\0" * (size - 14))
    got = measure_rss(REAL_ROOT, path, "path")
    for k, v in got.items():
        record_testsuite_property(f"h16_ipc_rss_{k}", str(v))
    print(f"H16 IPC memory (31 MiB upload, spooled file): {got}")
    assert got["status"] == "quarantined" and got["code"] == "bim.binary_content" and got["bytes"] == size
    assert got["parent_cost_mib"] < 8.0, got                       # no copy of the 31 MiB body in the API process
    assert got["child_peak_mib"] < 31 + 85, got                    # ONE copy in the worker (+ the interpreter and numpy;
                                                                   # before H16, measured the same way: 129 MiB)
