"""M15 (AC-15H-2): MEASURE the per-stage time and the peak memory of the BIM pipeline on the largest accepted synthetic
fixture at the structural limits, and print the limits derived from them (twin/bim/worker.py; recorded in
twin/bim/FIXTURES.md). A development measuring tool — never run by the API.

    flock "${PE_TEST_LOCK:-/tmp/pe-test.lock}" .ci-work/venvs/twin/bin/python -m PE.twin.bim.measure_limits [--runs 3]

(from the directory that CONTAINS the checkout, OPENBLAS_NUM_THREADS=1 as in the worker). Each run is a FRESH process
running exactly the worker's stage code (stages.run_stages + product convert / verify) in-process, so its peak RSS is
the worker's; the startup is the worker's real start (worker.selftest: process, imports, sandbox, until "ready").
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _one_run(path: str) -> dict:
    import resource
    from PE.twin import bim
    from PE.twin.bim import stages
    from PE.twin.bim.product import convert, verify_product
    content = Path(path).read_bytes()
    run = stages.Run(content, max_bytes=bim.MAX_BYTES)
    ledger = stages.run_stages(run)
    out = {r["stage"]: r["duration_ms"] / 1000.0 for r in ledger}
    assert run.status == "accepted", run.reasons
    with tempfile.TemporaryDirectory() as d:
        t0 = time.perf_counter()
        v = bim.Validation("accepted", [], run.sha256, run.size, run.facts, run.model)
        product = convert(v, Path(d) / "p", product_id="measure")
        ok = verify_product(Path(d) / "p")["ok"]
        out["product"] = time.perf_counter() - t0
        out["output_bytes"] = sum(f["bytes"] for f in product.files.values())
    assert ok
    out["peak_rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    out["vertices"], out["triangles"] = run.facts["vertex_count"], run.facts["triangle_count"]
    out["elements"] = sum(run.facts["element_counts"].values())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--one", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.one:
        print(json.dumps(_one_run(args.one)))
        return 0
    from PE.twin.bim import MAX_BYTES, worker
    from PE.twin.tests import m12_bim_fixtures as F
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
           "PYTHONPATH": str(ROOT)}
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "large.ifc"
        data = F.large_ifc()
        path.write_bytes(data)
        runs, startups = [], []
        for _ in range(args.runs):
            # the worker's real start: process, imports (numpy and the converter are loaded before the sandbox's
            # filesystem view is entered), namespaces, the view, the privilege drop — until it reports ready (H16)
            t0 = time.perf_counter()
            worker.selftest("preferred")
            startups.append(time.perf_counter() - t0)
            p = subprocess.run([sys.executable, "-m", "PE.twin.bim.measure_limits", "--one", str(path)], check=True,
                               env=env, capture_output=True, text=True, cwd=str(ROOT))
            runs.append(json.loads(p.stdout.strip().splitlines()[-1]))
    measured = {k: max(r[k] for r in runs) for k in worker.TIMED if k != "startup"}
    measured["startup"] = max(startups)
    peak = max(r["peak_rss_mib"] for r in runs)
    report = {"fixture": {"generator": "twin/tests/m12_bim_fixtures.py large_ifc()", "bytes": len(data),
                          "max_bytes": MAX_BYTES, "vertices": runs[0]["vertices"], "triangles": runs[0]["triangles"],
                          "elements": runs[0]["elements"], "output_bytes": runs[0]["output_bytes"],
                          "synthetic": True},
              "host": {"python": platform.python_version(), "machine": platform.machine(), "cpus": os.cpu_count()},
              "runs": runs, "startup_s": startups,
              "measured_max_s": {k: round(v, 3) for k, v in measured.items()},
              "measured_peak_rss_mib": round(peak, 1),
              "derived": {"stage_time_limit_s": worker.derive_stage_limits(measured),
                          "memory_limit_mib": worker.derive_memory_mb(peak),
                          "total_time_limit_s": worker.TOTAL_S, "output_max_bytes": 2 * MAX_BYTES}}
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
