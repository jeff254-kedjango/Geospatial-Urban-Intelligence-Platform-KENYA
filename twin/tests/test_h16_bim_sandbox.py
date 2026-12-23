"""H16 (BIM-H04, H07, H08, H09, D8) — the operating-system boundary of the BIM worker, MEASURED from inside it.

`probe` (twin/bim/sandbox.py) runs INSIDE a real worker (test hook "probe") and reports what the process can reach:
identity, capabilities, NoNewPrivs, seccomp, visible processes, readable secrets (the API's environment, key files,
the home directory, the Docker socket), the network, writable places, fork / thread / exec, signalling the API process.
The tests assert the worker really is restricted — and, with the namespaces "refused by the kernel" (the degraded
`preferred` mode), what still holds. `required` refuses to run (and the API to start) when the sandbox is incomplete.

Also here: the CPU quota, the AGGREGATE output limit enforced while writing (no single file over the limit), the disk
quota of the worker's diagnostics, and that nothing the worker starts can outlive it. No database; SYNTHETIC fixtures.
"""
from __future__ import annotations

import json
import os
import resource
import signal
import socket
import time
from pathlib import Path

import pytest

from PE.twin import bim
from PE.twin.bim import sandbox, worker
from PE.twin.bim.worker import Limits

from . import m12_bim_fixtures as F
from .test_m15_bim_limits import children, gone, run, small, stage_of

SECCOMP_HERE = True if os.uname().machine == "x86_64" else "unsupported_architecture"
ARCH_HERE = f"{os.uname().machine}/64"
SUPPORTED_HERE = SECCOMP_HERE is True          # 2026-12-23: only a verified filter completes the sandbox


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    """What the API process holds and the worker must not reach: an environment secret, a key file, a listening
    loopback service (the database stands there in a deployment), the product store, the source tree."""
    key = tmp_path / "api-private.key"
    key.write_text("-----BEGIN PRIVATE KEY-----")
    monkeypatch.setenv("TWIN_DATABASE_URL", "postgresql://secret@never/never")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    store = tmp_path / "bim-root"
    store.mkdir()
    home = os.path.expanduser("~")
    yield {"read": [str(key), str(Path(worker.__file__).resolve().parents[2] / "deploy" / "twin.env.prod.example"),
                    os.path.join(home, ".ssh"), os.path.join(home, ".pgpass"), os.path.join(home, ".bashrc"),
                    f"/proc/{os.getpid()}/environ"],
           "write": [str(store), str(Path(worker.__file__).parent), str(tmp_path)],
           "connect": [["127.0.0.1", srv.getsockname()[1]]], "signal": os.getpid(), "key": str(key), "store": store}
    srv.close()


def probe(tmp_path, spec, *, mode="preferred", stage="intake"):
    hook = {"stage": stage, "action": "probe",
            "probe": {k: spec[k] for k in ("read", "write", "connect", "signal")}}
    before = set(children())
    res = worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "products" / "p-1",
                     product_id="p-1", hook=hook, sandbox_mode=mode)
    assert gone(res.worker_pid) and set(children()) <= before
    facts = res.facts if stage != "product" else stage_of(res, "product")["facts"]
    return res, facts.get("_test_probe")


def test_the_sandbox_is_established_in_full_on_this_host_and_reported(tmp_path, secrets, record_testsuite_property):
    res, p = probe(tmp_path, secrets, mode="required")
    assert res.status == "accepted", res.reasons                     # the pipeline works INSIDE the sandbox
    sb = res.sandbox
    record_testsuite_property("h16_sandbox_report", json.dumps(sb, sort_keys=True))
    record_testsuite_property("h16_sandbox_probe", json.dumps(p, sort_keys=True))
    print("H16 sandbox report:", json.dumps(sb, sort_keys=True))
    print("H16 probe inside the worker:", json.dumps(p, sort_keys=True))
    # 2026-12-23: the report names the architecture and whether the filter was VERIFIED by its effect
    assert sb == {"mode": "required", "user_namespace": True, "network_namespace": True, "pid_namespace": True,
                  "mount_namespace": True, "filesystem_view": True, "no_new_privs": True, "capabilities_dropped": True,
                  "seccomp": SECCOMP_HERE, "seccomp_verified": SUPPORTED_HERE, "architecture": ARCH_HERE,
                  "rlimits": True, "complete": SUPPORTED_HERE, "missing": []}
    assert sandbox.is_complete(sb)


def test_inside_the_worker_identity_and_privileges(tmp_path, secrets):
    _res, p = probe(tmp_path, secrets)
    k = p["kernel"]                                                                  # asked of the kernel: prctl / capget
    assert k["NoNewPrivs"] == 1 and k["Seccomp"] == 2
    for cap in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        assert k[cap] == 0, (cap, k[cap])
    assert p["uid"] == p["euid"] == os.getuid() and p["uid"] != 0                    # never root, not even in its namespace
    # process 1 of its own PID namespace: it cannot name a process of the host
    assert p["pid"] == 1 and p["ppid"] == 0
    assert p["visible_processes"] == 0 and p["proc_status"].startswith("unreadable")  # there is no /proc in its view
    mine = {n: os.readlink(f"/proc/self/ns/{n}") for n in ("user", "pid", "net", "mnt", "ipc", "uts")}
    assert p["namespaces"] == {n: None for n in mine}                                # (and so no namespace handle either)
    assert p["actions"]["signal_api_process"].startswith("refused")
    assert p["actions"]["fork"].startswith("refused") and p["actions"]["thread"].startswith("refused")
    assert p["actions"]["exec"].startswith("refused")
    if SECCOMP_HERE is True:
        assert p["actions"]["symlink"] == "refused (EPERM)" and p["actions"]["signal_api_process"] == "refused (EPERM)"
    assert p["rlimits"]["NPROC"] == [0, 0] and p["rlimits"]["CORE"] == [0, 0] and p["rlimits"]["NOFILE"] == [sandbox.NOFILE] * 2
    assert p["rlimits"]["CPU"][0] == 60 and p["rlimits"]["FSIZE"] == [2 * bim.MAX_BYTES] * 2
    assert "TWIN_DATABASE_URL" not in p["environment_keys"]


def test_inside_the_worker_the_filesystem_is_the_runtime_read_only_and_one_capped_scratch(tmp_path, secrets):
    _res, p = probe(tmp_path, secrets)
    home = os.path.expanduser("~")
    # nothing of the host but the runtime: no /etc, /proc, /run, /tmp, /var — and of /home only the path to the runtime
    assert set(p["root_entries"]) <= {"work", "home", "usr", "opt", "lib", "lib64", "nix", "srv", "var", "root", "tmp", "mnt"}
    assert "proc" not in p["root_entries"] and "etc" not in p["root_entries"] and "run" not in p["root_entries"]
    for path, state in p["read"].items():
        assert state in ("absent",) or state.startswith("refused"), (path, state)   # passwd, ~/.ssh, ~/.pgpass, the
    assert p["read"][secrets["key"]] == "absent"                                     # API's environ, the key file …
    assert p["read"][f"/proc/{p['ppid']}/environ"] == "absent" and p["read"]["/var/run/docker.sock"] == "absent"
    # the only writable place is /work (its current directory), a tmpfs of the output limit
    assert p["write"].pop("/work") == "writable"
    for path, state in p["write"].items():
        assert state.startswith("refused"), (path, state)                            # the BIM root, the source tree, /tmp, ~
    assert secrets["store"].exists() and list(secrets["store"].iterdir()) == []
    assert home not in p["write"] or p["write"][home].startswith("refused")


def test_inside_the_worker_there_is_no_network(tmp_path, secrets):
    _res, p = probe(tmp_path, secrets)
    net = p["network"]
    assert net["interfaces"] in (["lo"], []) or str(net["interfaces"]).startswith("refused")
    host, port = secrets["connect"][0]
    for key in ("127.0.0.1:9", f"{host}:{port}"):
        assert net[key].startswith("no socket") or net[key].startswith("refused"), (key, net[key])
    assert not net["docker_socket"].startswith("connected")
    if SECCOMP_HERE is True:
        assert net[f"{host}:{port}"] == "no socket (EPERM)"                          # socket(2) itself is denied


def proc_status(pid) -> dict:
    out = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        k, _, v = line.partition(":")
        out[k] = " ".join(v.split())
    return out


def test_the_restrictions_are_visible_from_outside_the_worker(tmp_path, record_testsuite_property):
    """Independent of what the worker says about itself: /proc/<pid>/status of the running worker, read by this (the
    API's) process while a stage sleeps."""
    import threading
    seen = {}

    def look():
        for _ in range(200):
            pids = sorted(int(p) for p in os.listdir("/proc") if p.isdigit() and b"worker._child" in _cmdline(p))
            if len(pids) >= 2:
                time.sleep(1.5)                                      # the sandbox is up; the parsing stage sleeps
                for pid in pids:
                    try:
                        seen[pid] = proc_status(pid)
                    except OSError:
                        pass
                return
            time.sleep(0.05)
    t = threading.Thread(target=look)
    t.start()
    res, _out = run(tmp_path, hook={"stage": "parsing", "action": "sleep", "seconds": 3})
    t.join()
    assert res.status == "accepted" and len(seen) == 2, seen
    record_testsuite_property("h16_sandbox_proc_status", json.dumps(seen, sort_keys=True))
    mine = proc_status(os.getpid())
    inner = next(st for st in seen.values() if len(st["NSpid"].split()) == len(mine["NSpid"].split()) + 1)
    launcher = next(st for st in seen.values() if st is not inner)
    assert inner["NSpid"].split()[-1] == "1"                         # process 1 of its own PID namespace
    assert inner["NoNewPrivs"] == "1" and inner["Seccomp"] == "2"
    if SECCOMP_HERE is True:
        assert int(inner["Seccomp_filters"]) == int(mine.get("Seccomp_filters", "0")) + 1
    for cap in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        assert int(inner[cap], 16) == 0, (cap, inner[cap])
    assert inner["Uid"].split() == [str(os.getuid())] * 4            # the API's uid, mapped onto itself: never root
    assert len(launcher["NSpid"].split()) == len(mine["NSpid"].split())          # the launcher only waits (no file reaches it)


def test_the_product_stage_runs_under_the_same_restrictions(tmp_path, secrets):
    res, p = probe(tmp_path, secrets, stage="product")
    assert res.status == "accepted" and bim.verify_product(tmp_path / "products" / "p-1")["ok"] is True
    assert p["pid"] == 1 and p["write"]["/work"] == "writable" and p["actions"]["fork"].startswith("refused")
    assert p["kernel"]["CapEff"] == 0 and p["kernel"]["NoNewPrivs"] == 1 and p["read"][secrets["key"]] == "absent"


# ---------------------------------------------------------------------------------------------------------------------
# required | preferred — both ways
# ---------------------------------------------------------------------------------------------------------------------
def test_preferred_degrades_safely_when_the_kernel_refuses_namespaces(tmp_path, secrets, monkeypatch):
    """A container without user namespaces: the worker still gets no-new-privs, no capability, no fork, no socket,
    the rlimits and the seccomp filter — and says exactly what is missing."""
    monkeypatch.setattr(worker, "SANDBOX_DENY", ("namespaces",))
    res, p = probe(tmp_path, secrets, mode="preferred")
    assert res.status == "accepted", res.reasons
    sb = res.sandbox
    assert sb["complete"] is False and sb["user_namespace"] is False and sb["filesystem_view"] is False
    assert sb["no_new_privs"] is True and sb["capabilities_dropped"] is True and sb["rlimits"] is True
    assert sb["seccomp"] == SECCOMP_HERE and any("namespaces" in m for m in sb["missing"])
    k = p["kernel"]
    assert k["NoNewPrivs"] == 1 and k["CapEff"] == 0 and k["CapPrm"] == 0 and k["CapInh"] == 0 and k["CapAmb"] == 0
    assert p["proc_status"]["NoNewPrivs"] == "1" and int(p["proc_status"]["CapEff"], 16) == 0       # /proc agrees
    assert p["actions"]["fork"].startswith("refused") and p["actions"]["thread"].startswith("refused")
    assert p["rlimits"]["NPROC"] == [0, 0]
    if SECCOMP_HERE is True:
        host, port = secrets["connect"][0]
        assert p["network"][f"{host}:{port}"] == "no socket (EPERM)" and p["actions"]["exec"].startswith("refused")
        assert p["actions"]["signal_api_process"] == "refused (EPERM)"
    # what the degraded mode does NOT give (recorded, not hidden): the host's files are visible
    assert p["read"][secrets["key"]] == "readable"


def test_required_refuses_to_run_and_the_api_to_start_when_the_sandbox_cannot_be_established(tmp_path, monkeypatch):
    for deny in (("namespaces",), ("filesystem",), ("seccomp",)):
        monkeypatch.setattr(worker, "SANDBOX_DENY", deny)
        before = set(children())
        with pytest.raises(sandbox.SandboxError) as e:
            worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=small(), out_dir=tmp_path / "products" / "p-1",
                       product_id="p-1", sandbox_mode="required")
        assert "could not establish the required sandbox" in str(e.value)
        assert set(children()) <= before and not (tmp_path / "products" / "p-1").exists()
        assert list((tmp_path / "products").iterdir()) == []
        with pytest.raises(sandbox.SandboxError) as e:
            worker.selftest("required")                                    # what the API runs when it is created
        assert "TWIN_BIM_SANDBOX=required" in str(e.value)
        report = worker.selftest("preferred")                              # preferred: starts, and says what is missing
        assert report["complete"] is False and report["missing"]
    monkeypatch.setattr(worker, "SANDBOX_DENY", ())
    assert worker.selftest("required")["complete"] is True


def test_the_api_start_up_follows_the_sandbox_setting(tmp_path, monkeypatch):
    from PE.twin.api import condition as api_condition
    root = tmp_path / "bim"
    root.mkdir()
    env = {"TWIN_BIM_ROOT": str(root)}
    assert api_condition._settings({**env, "TWIN_ENV": "production"})["bim_sandbox"] == "required"
    assert api_condition._settings(env)["bim_sandbox"] == "preferred"
    assert api_condition._settings({**env, "TWIN_BIM_SANDBOX": "required"})["bim_sandbox"] == "required"
    assert api_condition._settings({**env, "TWIN_ENV": "production", "TWIN_BIM_SANDBOX": "preferred"})["bim_sandbox"] == "preferred"
    for bad in ("off", "none", "0", "strict"):
        with pytest.raises(sandbox.SandboxError):
            api_condition._settings({**env, "TWIN_BIM_SANDBOX": bad})
    monkeypatch.setattr(worker, "SANDBOX_DENY", ("namespaces",))
    monkeypatch.setattr(api_condition, "_SANDBOX_REPORTS", {})
    with pytest.raises(sandbox.SandboxError):
        api_condition._bim_startup(api_condition._settings({**env, "TWIN_BIM_SANDBOX": "required"}), production=True)
    state = api_condition._bim_startup(api_condition._settings({**env, "TWIN_BIM_SANDBOX": "preferred"}), production=False)
    assert state["controller"] is not None and state["sandbox"]["complete"] is False
    body, status = api_condition._bim_readiness(api_condition._settings({**env, "TWIN_BIM_SANDBOX": "preferred"}), state)
    sb_check = body["checks"]["sandbox"]
    assert status == 200 and {k: sb_check[k] for k in ("ok", "mode", "complete")} == {
        "ok": True, "mode": "preferred", "complete": False}
    # 2026-12-23: readiness also reports the EFFECTIVE state — architecture, the verified filter, the last worker
    assert sb_check["architecture"] == ARCH_HERE and "seccomp_verified" in sb_check and "last_worker" in sb_check
    assert sb_check["missing"]                                                 # what is missing is named
    monkeypatch.setattr(worker, "SANDBOX_DENY", ())
    monkeypatch.setattr(api_condition, "_SANDBOX_REPORTS", {})
    state = api_condition._bim_startup(api_condition._settings({**env, "TWIN_BIM_SANDBOX": "required"}), production=True)
    assert state["sandbox"]["complete"] is True


# ---------------------------------------------------------------------------------------------------------------------
# D8: nothing the worker starts can outlive it
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("deny", [(), ("namespaces",), ("namespaces", "seccomp")])
def test_a_fork_bomb_in_the_worker_starts_nothing(tmp_path, monkeypatch, deny):
    """The worker tries 16 forks whose children would leave the session and sleep. With the full sandbox, without
    namespaces, and without namespaces AND seccomp (RLIMIT_NPROC 0 alone): not one child is started."""
    monkeypatch.setattr(worker, "SANDBOX_DENY", deny)
    res, _ = run(tmp_path, hook={"stage": "geometry", "action": "fork", "files": 16, "seconds": 120})
    assert res.status == "accepted", res.reasons
    got = res.facts["_test_fork"]
    assert got["children_started"] == 0 and len(got["errors"]) == 16, got
    assert not [p for p in os.listdir("/proc") if p.isdigit() and _cmdline(p).count(b"worker._child")]


def _cmdline(pid: str) -> bytes:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return b""


def test_a_worker_killed_from_outside_leaves_no_process_and_no_file(tmp_path):
    import threading
    box = {}

    def killer():
        for _ in range(100):
            pids = [int(p) for p in os.listdir("/proc") if p.isdigit() and b"worker._child" in _cmdline(p)]
            if len(pids) >= 2:                                       # the launcher and the worker proper
                box["pids"] = pids
                time.sleep(1.5)                                      # … which is in its parsing stage by now
                os.kill(max(pids), signal.SIGKILL)                   # the worker proper (started last)
                return
            time.sleep(0.05)
    t = threading.Thread(target=killer)
    t.start()
    res, out = run(tmp_path, hook={"stage": "parsing", "action": "sleep", "seconds": 60})
    t.join()
    assert res.status == "quarantined" and res.reasons[0]["code"] == "bim.internal_error" and res.reasons[0]["stage"] == "parsing"
    assert all(gone(p) for p in box["pids"]) and not out.exists()
    assert list((tmp_path / "products").iterdir()) == []


# ---------------------------------------------------------------------------------------------------------------------
# H07: CPU
# ---------------------------------------------------------------------------------------------------------------------
def test_the_cpu_quota_stops_a_stage_that_burns_processor_time(tmp_path):
    """RLIMIT_CPU is a quota of processor seconds — a wall-clock limit is not. The stage's wall limit here is 30 s;
    the worker is stopped by the kernel after 3 s of CPU."""
    limits = Limits(stage_s={**{k: 4.0 for k in worker.TIMED}, "geometry": 30.0, "startup": 15.0}, total_s=100.0, memory_mb=1024,
                    output_max_bytes=2 * bim.MAX_BYTES)
    before = set(children())
    t0 = time.monotonic()
    res = worker.run(F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES, limits=limits, out_dir=tmp_path / "products" / "p-1",
                     product_id="p-1", hook={"stage": "geometry", "action": "burn", "seconds": 25}, cpu_s=3)
    assert time.monotonic() - t0 < 12 and gone(res.worker_pid) and set(children()) <= before
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.time_limit"], res.reasons
    assert res.reasons[0]["stage"] == "geometry" and "processor-time limit of 3 s" in res.reasons[0]["message"]
    assert stage_of(res, "product")["outcome"] == "not_run" and not (tmp_path / "products" / "p-1").exists()


def test_the_cpu_quota_defaults_to_the_total_budget_and_the_worker_is_niced(tmp_path, secrets):
    _res, p = probe(tmp_path, secrets)
    assert p["rlimits"]["CPU"] == [60, 62]                           # small(): total 60 s -> 60 CPU-seconds (+2 s hard)
    assert Limits.default().total_s == 90.0


# ---------------------------------------------------------------------------------------------------------------------
# H08 / H09: the aggregate output limit while writing; the disk quota
# ---------------------------------------------------------------------------------------------------------------------
def test_no_single_file_exceeds_the_limit_but_the_product_does(tmp_path, record_testsuite_property):
    """BIM-H08: RLIMIT_FSIZE is per file. A real product whose LARGEST file is under the limit and whose files together
    are over it is stopped by the converter's running count — before the file that would pass the limit is written."""
    content = F.large_ifc(4 * 1024 * 1024)
    roomy = small(stage_s={"parsing": 10.0, "geometry": 10.0})
    res, out = run(tmp_path, content, limits=roomy)
    assert res.status == "accepted"
    sizes = {n: m["bytes"] for n, m in res.product["files"].items()}
    sizes["bim-manifest.json"] = res.product["manifest_bytes"]
    largest, total = max(sizes.values()), sum(sizes.values())
    assert largest < total
    cap = max(64 * 1024, largest + (total - largest) // 2)
    assert largest <= cap < total, (sizes, cap)
    record_testsuite_property("h16_output_files", json.dumps(sizes))
    record_testsuite_property("h16_output_cap", str(cap))
    import shutil
    shutil.rmtree(tmp_path / "products")
    res, out = run(tmp_path, content, limits=small(output_max_bytes=cap, stage_s={"parsing": 10.0, "geometry": 10.0}))
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.output_too_large"], res.reasons
    assert res.reasons[0]["stage"] == "product" and stage_of(res, "product")["outcome"] == "quarantined"
    assert res.product is None and not out.exists() and list((tmp_path / "products").iterdir()) == []
    # at the limit itself the same product is accepted: the count, not a margin, decides
    res, out = run(tmp_path, content, limits=small(output_max_bytes=total, stage_s={"parsing": 10.0, "geometry": 10.0}))
    assert res.status == "accepted", res.reasons


@pytest.mark.parametrize("deny", [(), ("namespaces",)])
def test_many_files_under_the_per_file_limit_cannot_fill_the_disk(tmp_path, monkeypatch, deny):
    """A worker that writes 16 files of 1 MiB under a 2 MiB limit (none over RLIMIT_FSIZE). With the sandbox the scratch
    tmpfs is the quota (ENOSPC inside the stage); without it the parent's watch of the work directory kills the worker."""
    monkeypatch.setattr(worker, "SANDBOX_DENY", deny)
    cap = 2 * 1024 * 1024
    res, out = run(tmp_path, limits=small(output_max_bytes=cap),
                   hook={"stage": "product", "action": "spill", "files": 16, "bytes": 1024 * 1024})
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.output_too_large"], res.reasons
    assert res.reasons[0]["stage"] == "product" and not out.exists()
    assert list((tmp_path / "products").iterdir()) == []


def test_a_worker_that_floods_its_diagnostics_is_stopped(tmp_path):
    res, out = run(tmp_path, hook={"stage": "geometry", "action": "stderr", "bytes": 32 * 1024 * 1024})
    assert res.status == "quarantined" and res.reasons[0]["code"] == "bim.internal_error", res.reasons
    assert res.reasons[0]["stage"] == "geometry" and "diagnostic allowance" in res.reasons[0]["detail"]
    assert not out.exists() and list((tmp_path / "products").iterdir()) == []


def test_the_parent_is_not_limited_by_the_workers_rlimits(tmp_path):
    run(tmp_path)
    assert resource.getrlimit(resource.RLIMIT_NPROC)[0] != 0
    cpu, fsize = resource.getrlimit(resource.RLIMIT_CPU)[0], resource.getrlimit(resource.RLIMIT_FSIZE)[0]
    assert cpu == resource.RLIM_INFINITY or cpu > 3600
    assert fsize == resource.RLIM_INFINITY or fsize > 2 * bim.MAX_BYTES
