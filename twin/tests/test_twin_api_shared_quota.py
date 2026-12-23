"""The per-subject write quotas of the OLDER twin routes are host-wide too (hardening of 2026-12-23; M13-H18's class).

M13-H18 made the M13 routes share one quota across the API processes of a host (limits.SharedWindowLimit,
TWIN_API_LIMIT_DIR). Three quotas outside M13 stayed per PROCESS — N uvicorn workers allowed N times the quota:
match decisions (POST …/decision, TWIN_API_DECISIONS_PER_MINUTE), CSV contributions (TWIN_API_CONTRIBUTIONS_PER_MINUTE)
and the owner's condition / BIM writes (same quota). Now:

    SQ-1  with TWIN_API_LIMIT_DIR every one of the three is the shared limiter; without it, the per-process one
    SQ-2  two API instances (two processes' state) share ONE quota per subject and route bucket; buckets stay apart
    SQ-3  the directory gone: the limiter refuses (LimiterUnavailable → 503 at the routes), never runs unlimited
"""
from __future__ import annotations

import shutil

import pytest

from PE.twin.api import limits as L

from .api_support import keys  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_h16_m13_rate_limits import make

QUOTAS = ("decisions", "contributions", "condition_writes")


def _dir(tmp_path, name):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    return d


def test_sq1_the_three_quotas_are_shared_when_the_directory_is_set(ops, keys, tmp_path):
    a = make(ops, keys, _dir(tmp_path, "a"), TWIN_API_LIMIT_DIR=tmp_path / "limits")
    b = make(ops, keys, _dir(tmp_path, "b"))
    try:
        for q in QUOTAS:
            assert isinstance(getattr(a.client.app.state, q), L.SharedWindowLimit), q
            assert isinstance(getattr(b.client.app.state, q), L.WindowLimit), q
    finally:
        a.close()
        b.close()


def test_sq2_two_api_instances_share_one_quota_per_subject(ops, keys, tmp_path):
    shared = tmp_path / "limits"
    env = dict(TWIN_API_LIMIT_DIR=shared, TWIN_API_DECISIONS_PER_MINUTE=3, TWIN_API_CONTRIBUTIONS_PER_MINUTE=2)
    a = make(ops, keys, _dir(tmp_path, "a"), **env)
    b = make(ops, keys, _dir(tmp_path, "b"), **env)
    try:
        sa, sb = a.client.app.state, b.client.app.state
        assert [sa.decisions.allow("rev-1") for _ in range(2)] + [sb.decisions.allow("rev-1") for _ in range(2)] == [
            True, True, True, False]                                    # 3 per minute across BOTH instances
        assert sb.decisions.allow("rev-2") is True                      # another subject: its own quota
        assert [sa.contributions.allow("c-1"), sb.contributions.allow("c-1"), sa.contributions.allow("c-1")] == [
            True, True, False]
        # condition writes have their own bucket (same per-minute number, a separate count)
        assert [sb.condition_writes.allow("c-1"), sa.condition_writes.allow("c-1"),
                sb.condition_writes.allow("c-1")] == [True, True, False]
    finally:
        a.close()
        b.close()


def test_sq3_without_its_directory_the_shared_limiter_refuses_never_runs_unlimited(ops, keys, tmp_path):
    shared = tmp_path / "limits"
    a = make(ops, keys, _dir(tmp_path, "a"), TWIN_API_LIMIT_DIR=shared)
    try:
        assert a.client.app.state.decisions.allow("rev-1") is True
        shutil.rmtree(shared)
        for q in QUOTAS:
            with pytest.raises(L.LimiterUnavailable):
                getattr(a.client.app.state, q).allow("rev-1")
    finally:
        a.close()
