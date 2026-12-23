"""H16 (BIM-H05 … H09) — ONE admission control for BIM uploads, shared by every API process of a host.

  * the settings: derived defaults, the budget they state, nonsense refused at start-up (no database);
  * the semaphore: real PROCESSES competing for places and slots (12 at once against 2 slots + 3 queue places, three
    rounds); a holder killed with SIGKILL frees its place and its slot at once (no database);
  * through the real API on a disposable PostgreSQL: a full house is refused BEFORE the body is read (the client sends
    the headers of a 31 MiB upload and not one byte of it), a body without a length is refused, an upload that does not
    arrive in time is cut off, a wait for a slot is bounded — and nothing is left behind on any of these paths.

Every file is a SYNTHETIC fixture; the building is a development identity.
"""
from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from PE.twin import bim
from PE.twin.api import condition as api_condition
from PE.twin.bim import admission as A
from PE.twin.bim import sandbox, worker
from PE.twin.bim.worker import Limits, LimitsError

from . import m12_bim_fixtures as F
from .api_support import keys, mint  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_h16_bim_load import Live, headers_for, leftovers
from .test_m12_api import Owners, err
from .test_m12_bim_api import products_on_disk, upload

FIXTURES_MD = Path(worker.__file__).with_name("FIXTURES.md")
MIB = 1024 * 1024


def settings(env=None, *, host_mb=7832, cpus=8, production=False, limits=None) -> A.Settings:
    return A.Settings.from_env(env or {}, limits or Limits.default(), production=production, max_bytes=bim.MAX_BYTES,
                               host_mb=host_mb, cpus=cpus)


# ---------------------------------------------------------------------------------------------------------------------
# the settings and the budget
# ---------------------------------------------------------------------------------------------------------------------
def test_the_defaults_follow_the_recorded_derivation():
    lim = Limits.default()
    per_slot = lim.memory_mb + (lim.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES) // MIB        # 3392 + 68 MiB
    s = settings()                                                    # the development host: 7 832 MiB, 8 CPUs
    assert s.per_slot_memory_mb == per_slot == 3460 and s.memory_budget_mb == int(7832 * 0.75) == 5874
    assert s.max_concurrent == 1 and s.queue_max == 8 and s.places == 9 and s.queue_wait_s == 20.0
    assert s.max_concurrent * s.per_slot_memory_mb <= s.memory_budget_mb
    assert s.cpu_seconds_per_job == 90 and s.upload_timeout_s == 20.0
    per_slot_disk = 2 * lim.output_max_bytes + sandbox.SCRATCH_SLACK_BYTES + sandbox.STDERR_MAX_BYTES
    assert s.host_disk_budget_bytes == 9 * bim.MAX_BYTES + 1 * per_slot_disk == 441_450_496
    assert s.disk_reserve_bytes == s.host_disk_budget_bytes and s.per_job_disk_bytes == bim.MAX_BYTES + per_slot_disk
    big = settings(host_mb=65536, cpus=16)                            # a 64 GiB, 16-CPU host
    assert big.memory_budget_mb == 49152 and big.max_concurrent == min(49152 // per_slot, 16 // 2) == 8
    assert settings(host_mb=65536, cpus=64).max_concurrent == 14     # memory binds: 14 x 3460 <= 49152 < 15 x 3460
    d = s.describe()
    assert d["memory"]["worst_case_mib"] == 3460 and d["cpu"] == {"threads_per_worker": 1, "cpu_seconds_per_job": 90,
                                                                  "aggregate_cpu_seconds": 90, "busy_cpus_at_most": 1,
                                                                  "nice": sandbox.NICE}
    assert d["disk"]["admit_when_free_at_least_bytes"] == 2 * s.host_disk_budget_bytes
    # recorded where the stage limits are recorded
    text = FIXTURES_MD.read_text()
    section = text[text.index("## Admission and budgets"):]
    for name in d["settings"] + ["TWIN_BIM_SANDBOX"]:
        assert name in section and name in (A.__doc__ + api_condition._settings.__doc__ + sandbox.__doc__), name
    for figure in ("3460", "5874", "441 450 496", "0.75"):
        assert figure in section, figure


def test_the_settings_override_the_defaults():
    s = settings({"TWIN_BIM_MAX_CONCURRENT": "3", "TWIN_BIM_QUEUE_MAX": "0", "TWIN_BIM_QUEUE_WAIT_S": "2.5",
                  "TWIN_BIM_MEMORY_BUDGET_MB": "12000", "TWIN_BIM_UPLOAD_TIMEOUT_S": "7", "TWIN_BIM_DISK_RESERVE_BYTES": "1000"},
                 host_mb=16000)
    assert (s.max_concurrent, s.queue_max, s.places, s.queue_wait_s, s.upload_timeout_s, s.disk_reserve_bytes) == (3, 0, 3, 2.5, 7.0, 1000)
    lighter = Limits.from_env({"TWIN_BIM_MEMORY_MB": "1024"})
    assert settings(limits=lighter).max_concurrent == 4               # CPUs // 2 binds: 5874 // 1092 = 5
    assert settings({"TWIN_BIM_TOTAL_TIMEOUT_S": "110"}, limits=Limits.from_env({"TWIN_BIM_TOTAL_TIMEOUT_S": "110"})).queue_wait_s == 0.0


@pytest.mark.parametrize("env", [
    {"TWIN_BIM_MAX_CONCURRENT": "0"}, {"TWIN_BIM_MAX_CONCURRENT": "-1"}, {"TWIN_BIM_MAX_CONCURRENT": "two"},
    {"TWIN_BIM_MAX_CONCURRENT": "65"}, {"TWIN_BIM_MAX_CONCURRENT": "1.5"},
    {"TWIN_BIM_MAX_CONCURRENT": "2"},                                  # 2 x 3460 MiB > the budget of this 7.8 GiB host
    {"TWIN_BIM_MAX_CONCURRENT": "4", "TWIN_BIM_MEMORY_MB": "2048"},
    {"TWIN_BIM_QUEUE_MAX": "-1"}, {"TWIN_BIM_QUEUE_MAX": "many"}, {"TWIN_BIM_QUEUE_MAX": "1000"},
    {"TWIN_BIM_QUEUE_WAIT_S": "-1"}, {"TWIN_BIM_QUEUE_WAIT_S": "nan"}, {"TWIN_BIM_QUEUE_WAIT_S": "61"},
    {"TWIN_BIM_QUEUE_WAIT_S": "soon"},
    {"TWIN_BIM_MEMORY_BUDGET_MB": "100"}, {"TWIN_BIM_MEMORY_BUDGET_MB": "999999"}, {"TWIN_BIM_MEMORY_BUDGET_MB": "all"},
    {"TWIN_BIM_MEMORY_BUDGET_MB": "2000"},                             # explicit, and below one worker with 1 slot asked
    {"TWIN_BIM_UPLOAD_TIMEOUT_S": "0"}, {"TWIN_BIM_UPLOAD_TIMEOUT_S": "inf"}, {"TWIN_BIM_DISK_RESERVE_BYTES": "-5"},
    {"TWIN_BIM_DISK_RESERVE_BYTES": "1GB"},
])
def test_nonsense_admission_settings_are_refused_at_start_up(env):
    if env == {"TWIN_BIM_MEMORY_BUDGET_MB": "2000"}:
        env = {**env, "TWIN_BIM_MAX_CONCURRENT": "1"}
    with pytest.raises(LimitsError):
        settings(env, limits=Limits.from_env(env))
    if "TWIN_BIM_MEMORY_BUDGET_MB" not in env and env.get("TWIN_BIM_MAX_CONCURRENT") not in ("2", "4"):   # host-independent
        with pytest.raises(LimitsError):
            api_condition._settings(env)                               # what the API reads when it is created


def test_a_host_too_small_for_one_worker_is_refused_in_production_and_runs_one_slot_in_development():
    with pytest.raises(LimitsError) as e:
        settings(host_mb=2048, production=True)
    assert "less than one worker needs" in str(e.value)
    s = settings(host_mb=2048, production=False)
    assert s.max_concurrent == 1 and "DEVELOPMENT" in s.source


# ---------------------------------------------------------------------------------------------------------------------
# the semaphore across processes
# ---------------------------------------------------------------------------------------------------------------------
HOLDER = r'''
import json, sys, time
sys.path.insert(0, sys.argv[1])
from PE.twin import bim
from PE.twin.bim import admission as A
from PE.twin.bim.worker import Limits
root, slots, queue, wait = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5])
env = {"TWIN_BIM_MAX_CONCURRENT": str(slots), "TWIN_BIM_QUEUE_MAX": str(queue), "TWIN_BIM_QUEUE_WAIT_S": str(wait),
       "TWIN_BIM_MEMORY_MB": "256", "TWIN_BIM_DISK_RESERVE_BYTES": "0"}
c = A.Controller(root, A.Settings.from_env(env, Limits.from_env(env), production=False, max_bytes=bim.MAX_BYTES))
c.prepare()
sys.stdin.readline()                                   # the starting gun
try:
    t = c.enter()
except A.Busy as b:
    print(json.dumps({"place": False, "code": b.code, "retry_after": b.retry_after}), flush=True)
    sys.exit(0)
print(json.dumps({"place": True}), flush=True)
try:
    t.wait_for_slot()
    print(json.dumps({"slot": True, "waited_s": round(t.waited_s, 2)}), flush=True)
except A.Busy as b:
    print(json.dumps({"slot": False, "code": b.code}), flush=True)
    t.release()
    sys.exit(0)
sys.stdin.readline()                                   # hold until told (or killed)
t.release()
print(json.dumps({"released": True}), flush=True)
'''


def holders(root, n, *, slots, queue, wait):
    procs = [subprocess.Popen([sys.executable, "-B", "-c", HOLDER, str(worker.IMPORT_ROOT), str(root), str(slots), str(queue), str(wait)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(n)]
    return procs


def line(p, timeout=30.0):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("line", p.stdout.readline()), daemon=True)
    t.start()
    t.join(timeout)
    assert "line" in box, "a holder did not answer"
    return json.loads(box["line"]) if box["line"].strip() else None


@pytest.mark.parametrize("round_", [1, 2, 3])
def test_twelve_processes_compete_for_two_slots_and_three_queue_places(tmp_path, round_):
    root = tmp_path / "bim"
    root.mkdir()
    procs = holders(root, 12, slots=2, queue=3, wait=3.0)
    try:
        time.sleep(1.0)                                              # every process is at the starting gun
        for p in procs:
            p.stdin.write("go\n")
            p.stdin.flush()
        first = [line(p) for p in procs]
        placed = [p for p, a in zip(procs, first) if a["place"]]
        refused = [a for a in first if not a["place"]]
        assert len(placed) == 5 and len(refused) == 7, first          # EXACTLY slots + queue places, host-wide
        assert all(a["code"] == "bim_busy" and a["retry_after"] >= 1 for a in refused)
        second = [line(p) for p in placed]                            # 2 get a slot at once; 3 wait 3 s and give up
        running = [p for p, a in zip(placed, second) if a["slot"]]
        assert len(running) == 2 and sum(1 for a in second if not a["slot"]) == 3, second
        assert all(a["code"] == "bim_busy" for a in second if not a["slot"])
        # the three that gave up released their places; two slots are still held: a newcomer is admitted and waits
        late = holders(root, 1, slots=2, queue=3, wait=10.0)[0]
        procs.append(late)
        time.sleep(0.8)
        late.stdin.write("go\n")
        late.stdin.flush()
        assert line(late) == {"place": True}
        # SIGKILL a slot holder: the kernel releases its locks — the newcomer gets the slot, nothing leaks
        os.kill(running[0].pid, signal.SIGKILL)
        got = line(late)
        assert got["slot"] is True and got["waited_s"] < 5.0, got
        # an ordinary release frees the other
        running[1].stdin.write("done\n")
        running[1].stdin.flush()
        assert line(running[1]) == {"released": True}
        c = A.Controller(root, settings({"TWIN_BIM_MAX_CONCURRENT": "2", "TWIN_BIM_QUEUE_MAX": "3", "TWIN_BIM_MEMORY_MB": "256",
                                         "TWIN_BIM_DISK_RESERVE_BYTES": "0"}, limits=Limits.from_env({"TWIN_BIM_MEMORY_MB": "256"})))
        tickets = [c.enter() for _ in range(4)]                       # late holds 1 of 5 places
        with pytest.raises(A.Busy):
            c.enter()
        assert sum(1 for t in tickets if t.try_slot()) == 1           # late holds 1 of 2 slots
        for t in tickets:
            t.release()
        assert c.snapshot()["admitted"] == 0 and c.snapshot()["running"] == 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()
    # every holder is gone: every place and slot is free again
    c = A.Controller(root, settings({"TWIN_BIM_MAX_CONCURRENT": "2", "TWIN_BIM_QUEUE_MAX": "3", "TWIN_BIM_MEMORY_MB": "256",
                                     "TWIN_BIM_DISK_RESERVE_BYTES": "0"}, limits=Limits.from_env({"TWIN_BIM_MEMORY_MB": "256"})))
    tickets = [c.enter() for _ in range(5)]
    assert sum(1 for t in tickets if t.try_slot()) == 2
    for t in tickets:
        t.release()


def test_twenty_threads_of_one_process_get_exactly_the_places(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    lim = Limits.from_env({"TWIN_BIM_MEMORY_MB": "256"})
    c = A.Controller(root, settings({"TWIN_BIM_MAX_CONCURRENT": "3", "TWIN_BIM_QUEUE_MAX": "4", "TWIN_BIM_DISK_RESERVE_BYTES": "0"}, limits=lim))
    c.prepare()
    for _ in range(5):                                               # five rounds
        gate, got, lock = threading.Barrier(20), [], threading.Lock()

        def one():
            gate.wait()
            try:
                t = c.enter()
            except A.Busy:
                return
            with lock:
                got.append(t)
        threads = [threading.Thread(target=one) for _ in range(20)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(got) == 7, len(got)
        assert sum(1 for t in got if t.try_slot()) == 3
        for t in got:
            t.release()
    snap = c.snapshot()
    assert snap["admitted"] == 0 and snap["running"] == 0 and snap["admitted_total"] == 35 and snap["refused_no_place"] == 65


def test_admission_needs_the_disk_reserve_and_a_reachable_root(tmp_path):
    root = tmp_path / "bim"
    root.mkdir()
    lim = Limits.from_env({"TWIN_BIM_MEMORY_MB": "256"})
    c = A.Controller(root, settings({"TWIN_BIM_DISK_RESERVE_BYTES": str(1 << 49)}, limits=lim))      # 512 TiB free: never
    c.prepare()
    with pytest.raises(A.Busy) as e:
        c.enter()
    assert e.value.code == "bim_storage_low" and e.value.retry_after == 300 and c.snapshot()["refused_disk"] == 1
    gone = A.Controller(tmp_path / "nowhere", settings({"TWIN_BIM_DISK_RESERVE_BYTES": "0"}, limits=lim))
    with pytest.raises(A.Busy) as e:
        gone.check_disk()
    assert e.value.code == "bim_storage_unavailable"
    ok = A.Controller(root, settings({"TWIN_BIM_DISK_RESERVE_BYTES": "0"}, limits=lim))
    ok.enter().release()


# ---------------------------------------------------------------------------------------------------------------------
# through the real API
# ---------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def house(ops, keys, tmp_path):
    root = tmp_path / "bim-products"
    root.mkdir()
    api = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(root), "TWIN_BIM_MEMORY_MB": "1024", "TWIN_BIM_MAX_CONCURRENT": "2",
                                 "TWIN_BIM_QUEUE_MAX": "1", "TWIN_BIM_QUEUE_WAIT_S": "1", "TWIN_BIM_UPLOAD_TIMEOUT_S": "2"})
    w = api.ops.admit(api.ops.candidate("FAR")).wsp_id
    lon, lat = api.ops.rows("""SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a
                                 JOIN asset_geometry_version v USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL""", w=w)[0]
    live = Live(api)
    yield {"api": api, "live": live, "root": root, "wsp": w, "ifc": F.ifc_at_lonlat(float(lon), float(lat)),
           "controller": api.app.state.bim_admission}
    live.close()
    api.close()


def headers_only(live, headers: dict, declared: int, *, body: bytes = b"", wait: float = 30.0):
    """Send the request line and headers of an upload of `declared` bytes and only `body` of it; return the answer."""
    conn = http.client.HTTPConnection("127.0.0.1", live.port, timeout=wait)
    conn.putrequest("POST", "/v1/condition/bim")
    for k, v in headers.items():
        conn.putheader(k, v)
    if declared is not None:
        conn.putheader("Content-Length", str(declared))
    conn.endheaders()
    if body:
        conn.send(body)
    t0 = time.monotonic()
    r = conn.getresponse()
    doc = json.loads(r.read() or b"{}")
    conn.close()
    return r.status, (doc.get("error") or {}).get("code"), r.getheader("Retry-After"), time.monotonic() - t0


def test_a_full_house_is_refused_before_the_body_is_read(house):
    """Every place is taken (by another process of the host, as far as this API can tell). The client announces a
    31 MiB body and sends NOT ONE BYTE of it: the 503 arrives all the same — the refusal did not read the body."""
    api, live, c, w = house["api"], house["live"], house["controller"], house["wsp"]
    outside = A.Controller(house["root"], c.settings)                # "another API process"
    held = [outside.enter() for _ in range(c.settings.places)]
    try:
        status, code, retry, took = headers_only(live, headers_for(api, w), bim.MAX_BYTES - MIB)
        assert (status, code) == (503, "bim_busy") and int(retry) >= 1 and took < 5.0
        assert c.snapshot()["refused_no_place"] == 1 and c.snapshot()["admitted_total"] == 0
        assert leftovers(house["root"]) == {"work": [], "pending": [], "products": [], "workers": []}
        assert api.ops.scalar("SELECT count(*) FROM bim_product") == 0
    finally:
        for t in held:
            t.release()
    # with the places free again the same upload is served
    r = upload(api, w, house["ifc"])
    assert r.status_code == 201, r.text
    assert c.snapshot()["admitted"] == 0 and c.snapshot()["running"] == 0 and c.snapshot()["admitted_total"] == 1


def test_who_may_not_upload_never_takes_a_place_and_the_body_is_not_read(house):
    api, live, c, w = house["api"], house["live"], house["controller"], house["wsp"]
    no_attestation = {k: v for k, v in headers_for(api, w).items() if k.lower() != "x-weespas-ownership-attestation"}
    status, code, _retry, took = headers_only(live, no_attestation, bim.MAX_BYTES - MIB)
    assert (status, code) == (403, "forbidden") and took < 5.0
    status, code, _retry, _ = headers_only(live, headers_for(api, w), bim.MAX_BYTES + 1)
    assert (status, code) == (413, "request_too_large")
    assert c.snapshot()["admitted_total"] == 0 and leftovers(house["root"])["work"] == []


def test_a_body_without_a_length_is_refused(house):
    api, w = house["api"], house["wsp"]

    def chunks():
        yield house["ifc"]
    r = api.client.post("/v1/condition/bim", content=chunks(), headers=headers_for(api, w))       # Transfer-Encoding: chunked
    assert err(r) == (411, "length_required")
    assert house["controller"].snapshot()["admitted_total"] == 0 and products_on_disk(house["root"]) == []


def test_an_upload_that_does_not_arrive_in_time_is_cut_off_and_its_place_is_freed(house):
    api, live, c, w = house["api"], house["live"], house["controller"], house["wsp"]
    status, code, _retry, took = headers_only(live, headers_for(api, w), len(house["ifc"]), body=house["ifc"][:100])
    assert (status, code) == (408, "upload_timeout") and 1.5 < took < 8.0          # TWIN_BIM_UPLOAD_TIMEOUT_S = 2
    snap = c.snapshot()
    assert snap["admitted_total"] == 1 and snap["admitted"] == 0 and snap["running"] == 0
    assert leftovers(house["root"]) == {"work": [], "pending": [], "products": [], "workers": []}
    assert api.ops.scalar("SELECT count(*) FROM bim_product") == 0


def test_the_wait_for_a_slot_is_bounded_and_the_spooled_upload_is_removed(house):
    api, c, w = house["api"], house["controller"], house["wsp"]
    outside = A.Controller(house["root"], c.settings)
    held = [outside.enter() for _ in range(c.settings.max_concurrent)]
    assert all(t.try_slot() for t in held)                           # both slots busy "in another process"
    try:
        t0 = time.monotonic()
        r = upload(api, w, house["ifc"])                             # gets the one queue place, waits 1 s, gives up
        took = time.monotonic() - t0
        assert err(r) == (503, "bim_busy") and int(r.headers["Retry-After"]) >= 1 and 0.9 < took < 6.0
        assert c.snapshot()["refused_no_slot"] == 1 and c.snapshot()["admitted"] == 0
        assert leftovers(house["root"]) == {"work": [], "pending": [], "products": [], "workers": []}
    finally:
        for t in held:
            t.release()
    assert upload(api, w, house["ifc"]).status_code == 201


def test_a_low_disk_refuses_before_the_body_is_read(house, monkeypatch):
    api, live, c, w = house["api"], house["live"], house["controller"], house["wsp"]
    import shutil as _shutil
    real = _shutil.disk_usage
    monkeypatch.setattr(A.shutil, "disk_usage", lambda p: type(real(p))(total=1 << 40, used=(1 << 40) - 1000, free=1000))
    status, code, retry, took = headers_only(live, headers_for(api, w), bim.MAX_BYTES - MIB)
    assert (status, code, retry) == (503, "bim_storage_low", "300") and took < 5.0
    assert c.snapshot()["refused_disk"] == 1 and leftovers(house["root"])["work"] == []
    monkeypatch.setattr(api_condition, "BIM_READY_CACHE_S", 0.0)
    ready = api.get("/readyz/bim")
    assert ready.status_code == 503 and ready.json()["checks"]["free_space"] == {"ok": False, "state": "bim_storage_low"}
