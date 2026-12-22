"""M15 (H15-BIM, AC-15H-2) — size, time and memory limits hold PER STAGE: the BIM stages run in a worker subprocess
(twin/bim/worker.py) with a wall-clock deadline per stage, a total budget, an address-space cap and an output limit.
Each test PROVES a limit fires (an injected slow / hungry stage — the test-only hook — or a real over-limit output),
that the file is quarantined with the stage named, that nothing is left on disk, and that the worker never outlives
the call. The derived defaults (twin/bim/FIXTURES.md) are checked against the code, and the largest accepted synthetic
fixture is shown to pass under them. No database. Every file is a SYNTHETIC fixture.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

import pytest

from PE.twin import bim
from PE.twin.bim import worker
from PE.twin.bim.worker import Limits, LimitsError

from . import m12_bim_fixtures as F

FIXTURES_MD = Path(worker.__file__).with_name("FIXTURES.md")


def small(**over) -> Limits:
    """Short limits for the tests (the derived defaults are checked separately)."""
    stage_s = {k: 4.0 for k in worker.TIMED}
    stage_s["startup"] = 15.0
    stage_s.update(over.pop("stage_s", {}))
    return Limits(stage_s=stage_s, total_s=over.pop("total_s", 60.0), memory_mb=over.pop("memory_mb", 1024),
                  output_max_bytes=over.pop("output_max_bytes", 2 * bim.MAX_BYTES))


def children() -> list[int]:
    """Live (non-zombie, not yet reaped) child processes of this test process."""
    me, out = os.getpid(), []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = Path(f"/proc/{d}/stat").read_text()
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2:].split()
        if int(fields[1]) == me:
            out.append(int(d))
    return out


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return Path(f"/proc/{pid}/stat").exists() is False


def run(tmp_path, content=None, *, limits=None, hook=None, position=None, convert=True):
    out = tmp_path / "products" / "p-1"
    before = set(children())
    res = worker.run(content if content is not None else F.synthetic_ifc4(), max_bytes=bim.MAX_BYTES,
                     limits=limits or small(), out_dir=out if convert else None, product_id="p-1", hook=hook,
                     position=position)
    assert res.worker_pid and gone(res.worker_pid), "the worker outlived the call"
    assert set(children()) <= before, "a process was left behind"
    return res, out


def stage_of(res, name):
    return next(s for s in res.stages if s["stage"] == name)


# ---------------------------------------------------------------------------------------------------------------------
def test_an_accepted_file_runs_every_stage_in_the_worker_and_builds_the_product(tmp_path):
    res, out = run(tmp_path)
    assert res.status == "accepted" and res.reasons == [] and res.product is not None
    assert [s["stage"] for s in res.stages] == list(worker.stages.WORKER_STAGES)
    assert all(s["outcome"] == "passed" for s in res.stages)
    assert stage_of(res, "product")["input_sha256"] == stage_of(res, "georeferencing")["output_sha256"]
    assert stage_of(res, "product")["output_sha256"] == res.product["manifest_sha256"]
    assert all(s["facts"]["time_limit_s"] == 4.0 for s in res.stages)
    assert bim.verify_product(out)["ok"] is True and res.out_dir == out
    assert 0 < res.peak_rss_mib < 1024


@pytest.mark.parametrize("stage", ["intake", "parsing", "geometry", "georeferencing", "product"])
def test_a_stage_over_its_time_limit_is_quarantined_naming_the_stage_and_nothing_is_kept(tmp_path, stage):
    res, out = run(tmp_path, limits=small(stage_s={stage: 2.0}), hook={"stage": stage, "action": "sleep", "seconds": 30})
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.time_limit"]
    assert res.reasons[0]["stage"] == stage and f"{stage.replace('_', ' ')} stage" in res.reasons[0]["message"]
    assert "2 s" in res.reasons[0]["message"]
    rec = stage_of(res, stage)
    assert rec["outcome"] == "quarantined" and rec["reasons"] == res.reasons and rec["facts"]["time_limit_s"] == 2.0
    k = worker.stages.WORKER_STAGES.index(stage)
    assert all(s["outcome"] == "passed" for s in res.stages[:k])
    assert all(s["outcome"] == "not_run" for s in res.stages[k + 1:])
    assert res.elapsed_s < 2.0 + 15.0                                        # killed at the deadline, not after 30 s
    assert res.product is None and not out.exists()
    assert not (tmp_path / "products").exists() or list((tmp_path / "products").iterdir()) == []


def test_the_total_budget_holds_across_stages_and_the_database_check(tmp_path):
    """The parent's registered-footprint check (a database query between georeferencing and product) is not charged
    to a stage, but it is charged to the total budget."""
    def slow_position(facts):
        time.sleep(4.0)
        return [], {}
    roomy = Limits(stage_s={**{k: 2.5 for k in worker.TIMED}, "startup": 10.0}, total_s=30.0, memory_mb=1024,
                   output_max_bytes=2 * bim.MAX_BYTES)
    res, out = run(tmp_path, limits=roomy, position=slow_position)
    assert res.status == "accepted" and stage_of(res, "georeferencing")["facts"]["registered_footprint_check_ms"] >= 4000

    def stuck_position(facts):
        time.sleep(21.0)
        return [], {}
    tight = Limits(stage_s={**{k: 1.0 for k in worker.TIMED}, "startup": 8.0, "parsing": 3.0, "geometry": 3.0},
                   total_s=20.0, memory_mb=1024, output_max_bytes=2 * bim.MAX_BYTES)
    res, out = run(tmp_path, limits=tight, position=stuck_position)
    assert res.status == "quarantined" and res.reasons[0]["code"] == "bim.time_limit"
    assert res.reasons[0]["stage"] == "georeferencing" and "total time limit of 20 s" in res.reasons[0]["message"]
    assert stage_of(res, "product")["outcome"] == "not_run" and not out.exists()


@pytest.mark.parametrize("stage", ["parsing", "geometry", "product"])
def test_a_stage_over_the_memory_cap_is_quarantined_naming_the_stage(tmp_path, stage):
    res, out = run(tmp_path, limits=small(memory_mb=512), hook={"stage": stage, "action": "allocate"})
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.memory_limit"]
    assert res.reasons[0]["stage"] == stage
    rec = stage_of(res, stage)
    assert rec["outcome"] == "quarantined" and rec["reasons"][0]["code"] == "bim.memory_limit"
    assert all(s["outcome"] == "not_run" for s in res.stages[worker.stages.WORKER_STAGES.index(stage) + 1:])
    assert res.product is None and not out.exists()


def test_the_memory_cap_is_an_address_space_limit_on_the_worker_only(tmp_path):
    """The same hungry stage under a cap well above what it asks for passes: the cap, not the hook, fired above."""
    res, _out = run(tmp_path, limits=small(memory_mb=2048), hook={"stage": "geometry", "action": "allocate",
                                                                   "bytes": 256 * 1024 * 1024})
    assert res.status == "accepted", res.reasons
    import resource
    assert resource.getrlimit(resource.RLIMIT_AS)[0] == resource.RLIM_INFINITY or \
        resource.getrlimit(resource.RLIMIT_AS)[0] > 2048 * 1024 * 1024          # the parent is not capped


def test_an_oversized_product_output_is_quarantined_and_removed(tmp_path):
    # a real product larger than the output limit (a 4 MiB fixture: its shell.glb alone exceeds 1 MiB)
    content = F.large_ifc(4 * 1024 * 1024)
    res, out = run(tmp_path, content, limits=small(output_max_bytes=1024 * 1024, stage_s={"parsing": 10.0,
                                                                                            "geometry": 10.0}))
    assert res.status == "quarantined" and [r["code"] for r in res.reasons] == ["bim.output_too_large"], res.reasons
    assert res.reasons[0]["stage"] == "product" and stage_of(res, "product")["outcome"] == "quarantined"
    assert res.product is None and not out.exists() and list((tmp_path / "products").iterdir()) == []
    # and an injected write past the limit (the file-size rlimit of the worker refuses it)
    res, out = run(tmp_path, limits=small(output_max_bytes=1024 * 1024),
                   hook={"stage": "product", "action": "write", "bytes": 3 * 1024 * 1024})
    assert [r["code"] for r in res.reasons] == ["bim.output_too_large"] and not out.exists()


def test_a_conversion_failure_in_the_worker_is_a_rejection_and_nothing_is_kept(tmp_path):
    res, out = run(tmp_path, hook={"stage": "product", "action": "conversion_failed"})
    assert res.status == "rejected" and [r["code"] for r in res.reasons] == ["bim.conversion_failed"]
    assert stage_of(res, "product")["outcome"] == "failed" and not out.exists()


def test_a_worker_that_dies_is_recorded_on_its_stage(tmp_path):
    res, out = run(tmp_path, hook={"stage": "geometry", "action": "exit"})
    assert res.status == "quarantined" and res.reasons[0]["code"] == "bim.internal_error"
    assert res.reasons[0]["stage"] == "geometry" and stage_of(res, "geometry")["outcome"] == "quarantined"


def test_a_rejected_file_ends_the_worker_without_a_product(tmp_path):
    res, out = run(tmp_path, F.invalid_variants()["bim.crs_unsupported"]["content"])
    assert res.status == "rejected" and stage_of(res, "georeferencing")["outcome"] == "failed"
    assert stage_of(res, "product")["outcome"] == "not_run" and not out.exists()


def test_the_worker_gets_no_secret_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TWIN_DATABASE_URL", "postgresql://secret@never/never")
    res, _ = run(tmp_path, hook={"stage": "intake", "action": "env"})
    env = res.facts.get("_test_env") if res.facts else None
    assert res.status == "accepted" and env is not None
    assert "TWIN_DATABASE_URL" not in env and env.get("OPENBLAS_NUM_THREADS") == "1"


# ---------------------------------------------------------------------------------------------------------------------
# settings: overridable by environment, nonsense refused at start-up
# ---------------------------------------------------------------------------------------------------------------------
def test_limits_are_overridable_by_documented_settings():
    lim = Limits.from_env({"TWIN_BIM_STAGE_TIMEOUTS": "parsing=40, product=10", "TWIN_BIM_TOTAL_TIMEOUT_S": "100",
                           "TWIN_BIM_MEMORY_MB": "4096", "TWIN_BIM_OUTPUT_MAX_BYTES": str(16 * 1024 * 1024)})
    assert lim.stage_s["parsing"] == 40.0 and lim.stage_s["product"] == 10.0 and lim.total_s == 100.0
    assert lim.memory_mb == 4096 and lim.output_max_bytes == 16 * 1024 * 1024
    assert set(lim.overrides) == {"TWIN_BIM_STAGE_TIMEOUTS", "TWIN_BIM_TOTAL_TIMEOUT_S", "TWIN_BIM_MEMORY_MB",
                                  "TWIN_BIM_OUTPUT_MAX_BYTES"}
    assert Limits.from_env({}) == Limits.default()
    doc = worker.__doc__
    for name in ("TWIN_BIM_STAGE_TIMEOUTS", "TWIN_BIM_TOTAL_TIMEOUT_S", "TWIN_BIM_MEMORY_MB", "TWIN_BIM_OUTPUT_MAX_BYTES"):
        assert name in doc and name in FIXTURES_MD.read_text()


@pytest.mark.parametrize("env", [
    {"TWIN_BIM_STAGE_TIMEOUTS": "parsing=abc"}, {"TWIN_BIM_STAGE_TIMEOUTS": "unpacking=5"},
    {"TWIN_BIM_STAGE_TIMEOUTS": "parsing"}, {"TWIN_BIM_STAGE_TIMEOUTS": "parsing=-1"},
    {"TWIN_BIM_STAGE_TIMEOUTS": "parsing=0"}, {"TWIN_BIM_STAGE_TIMEOUTS": "parsing=nan"},
    {"TWIN_BIM_STAGE_TIMEOUTS": "parsing=89"},                          # the sum would exceed the total
    {"TWIN_BIM_TOTAL_TIMEOUT_S": "500"}, {"TWIN_BIM_TOTAL_TIMEOUT_S": "0"}, {"TWIN_BIM_TOTAL_TIMEOUT_S": "ninety"},
    {"TWIN_BIM_TOTAL_TIMEOUT_S": "30"},                                 # the derived stage limits exceed it
    {"TWIN_BIM_MEMORY_MB": "12"}, {"TWIN_BIM_MEMORY_MB": "1e9"}, {"TWIN_BIM_MEMORY_MB": "lots"},
    {"TWIN_BIM_OUTPUT_MAX_BYTES": "10"}, {"TWIN_BIM_OUTPUT_MAX_BYTES": "-5"},
])
def test_nonsense_limit_settings_are_refused_at_start_up(env):
    with pytest.raises(LimitsError):
        Limits.from_env(env)
    from PE.twin.api import condition as api_condition
    with pytest.raises(LimitsError):
        api_condition._settings(env)                                    # what the API reads when it is created


# ---------------------------------------------------------------------------------------------------------------------
# the derivation (twin/bim/FIXTURES.md "Limits")
# ---------------------------------------------------------------------------------------------------------------------
def test_the_defaults_follow_the_recorded_derivation_and_are_recorded():
    lim = Limits.default()
    assert lim.stage_s == worker.derive_stage_limits(worker.MEASURED_S)
    assert lim.memory_mb == worker.derive_memory_mb(worker.MEASURED_PEAK_RSS_MB) and lim.memory_mb % 64 == 0
    assert lim.memory_mb >= max(512, 4 * worker.MEASURED_PEAK_RSS_MB)
    assert lim.total_s == 90.0 and sum(lim.stage_s.values()) <= 90.0 and min(lim.stage_s.values()) >= 5.0
    assert lim.output_max_bytes == 2 * bim.MAX_BYTES
    for k, v in lim.stage_s.items():                                    # never below the measured time
        assert v > worker.MEASURED_S[k], k
    text = FIXTURES_MD.read_text()
    section = text[text.index("## Limits"):]
    for k, v in lim.stage_s.items():
        assert re.search(rf"\|\s*{k}\s*\|[^\n]*\|\s*{v:g}\s*\|", section), (k, v)
    assert f"{lim.memory_mb} MiB" in section and str(worker.MEASURED_PEAK_RSS_MB) in section
    # the rule itself, on made-up numbers
    assert worker.derive_stage_limits({k: 0.1 for k in worker.TIMED}) == {k: 5.0 for k in worker.TIMED}
    d = worker.derive_stage_limits({**{k: 0.1 for k in worker.TIMED}, "parsing": 100.0})
    assert abs(d["parsing"] - (90.0 - 5.0 * 7)) <= 0.1 and sum(d.values()) <= 90.0
    assert worker.derive_memory_mb(10) == 512 and worker.derive_memory_mb(200) == 832


def test_the_largest_accepted_fixture_passes_under_the_derived_limits(tmp_path, record_testsuite_property):
    """The limits do not refuse what the profile accepts: the largest accepted synthetic fixture (31 MiB, at the size
    limit) runs through the worker under Limits.default(). Its per-stage times are recorded (junit properties)."""
    content = F.large_ifc()
    assert len(content) <= bim.MAX_BYTES
    res, out = run(tmp_path, content, limits=Limits.default())
    for s in res.stages:
        record_testsuite_property(f"m15_largest_fixture_{s['stage']}_s", f"{(s['duration_ms'] or 0) / 1000.0:.3f}")
    record_testsuite_property("m15_largest_fixture_peak_rss_mib", str(res.peak_rss_mib))
    print(f"M15 largest fixture under the derived limits: {[(s['stage'], s['duration_ms']) for s in res.stages]}, "
          f"peak RSS {res.peak_rss_mib} MiB, {res.elapsed_s} s")
    assert res.status == "accepted", res.reasons
    assert all(s["outcome"] == "passed" for s in res.stages) and bim.verify_product(out)["ok"] is True
    assert res.peak_rss_mib < Limits.default().memory_mb
