"""The BIM worker's system-call filter is VERIFIED BY ITS EFFECT, and a missing filter is never reported present
(hardening of 2026-12-23; twin/bim/sandbox.py `architecture`, `verify_filter`, `is_complete`).

The defects: (1) on an architecture other than x86-64 the worker reported seccomp "unsupported_architecture" and
`is_complete` ACCEPTED it, so `TWIN_BIM_SANDBOX=required` ran workers with no system-call filter at all; (2) the
documented "alternative" — the deployment unit's SystemCallFilter — was never checked, and it cannot be the worker's
filter anyway: the API it confines must fork, exec, unshare, mount and kill to run workers; (3) readiness judged the
host by the start-up self-test only.

    SV-1  completeness: "unsupported_architecture" is incomplete; a filter that is merely present (not verified) is
          incomplete; a verified filter completes it
    SV-2  the architecture is detected explicitly; an unsupported one has no filter and no verification
    SV-3  on an unsupported architecture `required` refuses — the API start-up (selftest) and every job — and
          `preferred` names exactly what is missing
    SV-4  a filter that merely EXISTS is not trusted: on this host the test process already runs under an inherited
          seccomp filter (mode 2); without the worker's own filter the verification fails
    SV-5  a unit-level filter that lets the API run workers CANNOT be the worker's filter: under such a parent
          filter, a worker without its own filter is refused (execve / clone3 / unshare stay open); with its own
          filter stacked on top it is complete
    SV-6  the verification is real: with the worker's own filter every probe answers EPERM, and the same probes in
          an unfiltered child do not
    SV-7  readiness reports the effective state: a later worker that came up incomplete makes a `required` host
          not ready, whatever the start-up said
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

from PE.twin import bim
from PE.twin.bim import sandbox, worker

from . import m12_bim_fixtures as F
from .test_m15_bim_limits import small

X86_64 = os.uname().machine == "x86_64"
LAYERS = dict(user_namespace=True, network_namespace=True, pid_namespace=True, mount_namespace=True,
              filesystem_view=True, no_new_privs=True, capabilities_dropped=True, rlimits=True)


def test_sv1_completeness_requires_a_verified_filter():
    assert not sandbox.is_complete({**LAYERS, "seccomp": "unsupported_architecture", "seccomp_verified": False})
    assert not sandbox.is_complete({**LAYERS, "seccomp": True, "seccomp_verified": False})       # present ≠ effective
    assert not sandbox.is_complete({**LAYERS, "seccomp": True})                                 # not verified at all
    assert sandbox.is_complete({**LAYERS, "seccomp": True, "seccomp_verified": True})
    assert not sandbox.is_complete({**LAYERS, "filesystem_view": False, "seccomp": True, "seccomp_verified": True})


def test_sv2_the_architecture_is_detected_explicitly():
    here = sandbox.architecture()
    assert here["machine"] == os.uname().machine and here["pointer_bits"] == 64
    assert here["supported"] is X86_64 and here["name"] == f"{os.uname().machine}/64"
    other = sandbox.architecture(("architecture",))
    assert other["supported"] is False and other["spec"] is None
    assert sandbox._seccomp(other) == sandbox.SECCOMP_UNSUPPORTED
    verified, problems = sandbox.verify_filter(other)
    assert verified is False and "no verified system-call filter" in problems[0]


def test_sv3_an_unsupported_architecture_is_refused_in_required_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "SANDBOX_DENY", ("architecture",))
    with pytest.raises(sandbox.SandboxError) as e:
        worker.selftest("required")                                     # what the API runs when it is created
    assert "TWIN_BIM_SANDBOX=required" in str(e.value) and "no filter for simulated-unsupported/64" in str(e.value)
    with pytest.raises(sandbox.SandboxError) as e:
        worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "p" / "p-1",
                   product_id="p-1", sandbox_mode="required")
    assert "could not establish the required sandbox" in str(e.value)
    assert not (tmp_path / "p" / "p-1").exists()
    report = worker.selftest("preferred")
    assert report["architecture"] == "simulated-unsupported/64" and report["seccomp"] == "unsupported_architecture"
    assert report["seccomp_verified"] is False and report["complete"] is False
    assert any("no filter for simulated-unsupported/64" in m for m in report["missing"])
    assert any(m.startswith("seccomp not effective") for m in report["missing"])


def test_sv4_a_filter_that_merely_exists_is_not_trusted(monkeypatch):
    with open("/proc/self/status") as fh:
        mode = next((ln.split()[1] for ln in fh if ln.startswith("Seccomp:")), "?")
    monkeypatch.setattr(worker, "SANDBOX_DENY", ("seccomp",))
    report = worker.selftest("preferred")
    print(f"SV-4: this test process runs with seccomp mode {mode}; the worker without its own filter: "
          f"verified={report['seccomp_verified']} missing={report['missing']}")
    assert report["seccomp"] is False and report["seccomp_verified"] is False and report["complete"] is False
    assert any(m.startswith("seccomp not effective") for m in report["missing"])


_PARENT_FILTER = textwrap.dedent('''
    import json, sys
    from PE.twin.bim import sandbox, worker
    # what a deployment unit's SystemCallFilter must leave open for the API to RUN workers at all
    api_needs = {"clone", "fork", "vfork", "execve", "execveat", "clone3", "unshare", "mount", "umount2",
                 "pivot_root", "setns", "capset", "kill", "tkill", "setpriority"}
    full = dict(sandbox.DENIED_X86_64)
    sandbox.DENIED_X86_64 = {k: v for k, v in full.items() if k not in api_needs}
    sandbox._prctl(sandbox.PR_SET_NO_NEW_PRIVS, 1)
    assert sandbox._seccomp() is True                     # the "unit's" filter, installed in this (API) process
    sandbox.DENIED_X86_64 = full
    worker.SANDBOX_DENY = tuple(sys.argv[1:])
    try:
        print(json.dumps({"ok": True, "report": worker.selftest("required")}))
    except sandbox.SandboxError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
''')


def _env() -> dict:
    return {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}


def _under_parent_filter(*deny) -> dict:
    r = subprocess.run([sys.executable, "-c", _PARENT_FILTER, *deny], capture_output=True, text=True, timeout=120,
                       env=_env())
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not X86_64, reason="the worker's filter exists for x86-64 only (SV-3 covers the rest)")
def test_sv5_a_unit_level_filter_that_lets_the_api_run_workers_cannot_be_the_workers_filter():
    without_own = _under_parent_filter("seccomp")
    assert without_own["ok"] is False, without_own
    for still_open in ("execve not denied", "clone3 not denied", "unshare not denied"):
        assert still_open in without_own["error"], without_own["error"]
    with_own = _under_parent_filter()
    assert with_own["ok"] is True and with_own["report"]["complete"] is True, with_own
    assert with_own["report"]["seccomp"] is True and with_own["report"]["seccomp_verified"] is True


@pytest.mark.skipif(not X86_64, reason="the worker's filter exists for x86-64 only (SV-3 covers the rest)")
def test_sv6_the_verification_distinguishes_a_filtered_process_from_an_unfiltered_one():
    code = textwrap.dedent('''
        import json, sys
        from PE.twin.bim import sandbox
        arch = sandbox.architecture()
        before = sandbox.verify_filter(arch)
        if sys.argv[1] == "filter":
            sandbox._prctl(sandbox.PR_SET_NO_NEW_PRIVS, 1)
            sandbox._seccomp(arch)
        after = sandbox.verify_filter(arch)
        print(json.dumps({"before": before, "after": after}))
    ''')
    out = {}
    for mode in ("filter", "none"):
        r = subprocess.run([sys.executable, "-c", code, mode], capture_output=True, text=True, timeout=60,
                           env=_env())
        assert r.returncode == 0, r.stderr[-2000:]
        out[mode] = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["filter"]["after"] == [True, []]
    assert out["filter"]["before"][0] is False and out["none"]["after"][0] is False
    # without the worker's filter the probes are answered by the kernel (what this host's own sandbox may still
    # deny is recorded, not assumed)
    print("SV-6 unfiltered child:", out["none"]["after"][1])
    assert out["none"]["after"][1]


def test_sv7_readiness_follows_the_last_worker_not_only_the_start_up(tmp_path, monkeypatch):
    from PE.twin.api import condition as api_condition
    root = tmp_path / "bim"
    root.mkdir()
    cfg = api_condition._settings({"TWIN_BIM_ROOT": str(root), "TWIN_BIM_SANDBOX": "required"})
    monkeypatch.setattr(worker, "SANDBOX_DENY", ())
    monkeypatch.setattr(api_condition, "_SANDBOX_REPORTS", {})
    monkeypatch.setattr(worker, "LAST_WORKER", dict(worker.LAST_WORKER, at=None, complete=None, refused=0))
    state = api_condition._bim_startup(cfg, production=True)
    body, status = api_condition._bim_readiness(cfg, state)
    expected_ok = X86_64
    assert status == (200 if expected_ok else 503) and body["checks"]["sandbox"]["ok"] is expected_ok
    # a later worker came up without its filter (a policy changed after start-up)
    worker.observe_worker("required", {**LAYERS, "seccomp": False, "seccomp_verified": False,
                                       "missing": ["seccomp not effective: socket not denied (EAFNOSUPPORT)"]})
    state["cache"]["at"] = None
    body, status = api_condition._bim_readiness(cfg, state)
    sb = body["checks"]["sandbox"]
    assert status == 503 and sb["ok"] is False and sb["last_worker"]["complete"] is False
    assert sb["last_worker"]["refused_since_start"] == 1


def test_sv8_the_units_ready_check_accepts_only_a_complete_verified_sandbox(tmp_path):
    """`python -m PE.twin.bim ready-check` (the unit's ExecStartPost) against a REAL HTTP server answering what
    /readyz/bim answers: only a ready host whose `required` sandbox is complete AND verified passes."""
    import http.server
    import threading

    from PE.twin.bim import __main__ as cli
    good = {"status": "ready", "checks": {"sandbox": {"ok": True, "mode": "required", "complete": True,
                                                      "seccomp_verified": True, "architecture": "x86_64/64"}}}
    cases = [
        (good, 200, 0),
        ({"status": "not_configured", "checks": {}}, 200, 0),
        ({"status": "ready", "checks": {"sandbox": {"ok": True, "mode": "required", "complete": True,
                                                    "seccomp_verified": False, "missing": ["seccomp not effective"]}}},
         200, 1),
        ({"status": "ready", "checks": {"sandbox": {"ok": True, "mode": "preferred", "complete": False}}}, 200, 1),
        ({"status": "not_ready", "checks": {"sandbox": {"ok": False, "mode": "required", "complete": False}}}, 503, 1),
    ]
    for body, code, expected in cases:
        payload = json.dumps(body).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):                                          # noqa: N802
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            rc = cli.main(["ready-check", "--url", f"http://127.0.0.1:{srv.server_port}/readyz/bim", "--timeout", "5"])
        finally:
            srv.shutdown()
        assert rc == expected, (body, rc)
    # nothing listening: exit 2 within the timeout
    assert cli.main(["ready-check", "--url", "http://127.0.0.1:9/readyz/bim", "--timeout", "2"]) == 2
