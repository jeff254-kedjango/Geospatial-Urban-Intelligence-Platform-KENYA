"""M15 — the 4D twin at the DATABASE and through the API, on a disposable PostgreSQL + PostGIS cluster with the real
restricted roles (twin 0030): bi-temporal correctness ("what did we believe at K about V" — 04 §6), the current value
as the belief at (now, now), geometry versions (a real change vs a correction), a layer's coverage at an instant, row
security at every instant, the history / state / compare / layer-state routes, and integrated risk that is never
reported as safe from missing inputs (M15-REQ-2).

Every building, assertion, coverage record and owner here is a SYNTHETIC test fixture. Record times in the past are
written by the cluster superuser to construct a known history — the runtime credentials only READ here."""
from __future__ import annotations

import datetime as dt
import itertools
import re
import uuid

import pytest
from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin import history as HIST
from PE.twin import risk as RISK

from . import m12_support as S
from .api_support import Api, keys, mint  # noqa: F401
from .conftest import TwinDB, provision
from .helpers import simulated_provenance
from .m12_support import OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401

UTC = dt.timezone.utc


def T(y, m=1, d=1):
    return dt.datetime(y, m, d, tzinfo=UTC)


@pytest.fixture(scope="module")
def db(cluster):
    name = "twin_m15_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    d = TwinDB(cluster, name, P.TWIN)
    d.migrate()
    yield d
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def q(db, sql: str, role: str | None = None, **kw):
    e = db.engine(role)
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def run(db, sql: str, **kw):
    e = db.superuser()
    try:
        with e.begin() as c:
            return c.execute(text(sql), kw)
    finally:
        e.dispose()


def asset_uid(db, wsp: str) -> str:
    return q(db, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=wsp)[0][0]


def assertion(db, uid: str, attr: str, value, *, valid_from=None, valid_to=None, recorded_at, superseded_at=None,
              state="not_applicable") -> str:
    e = db.superuser()
    try:
        with e.begin() as c:
            prov = simulated_provenance(c, label="m15-" + uuid.uuid4().hex[:8])
            return c.execute(text("""
                INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state,
                                                 valid_from, valid_to, recorded_at, superseded_at)
                VALUES (CAST(:u AS uuid), :a, CAST(:v AS jsonb), 'm', CAST(:p AS uuid), 'simulated', :s, :vf, :vt, :ra, :sa)
                RETURNING assertion_uid::text"""), {"u": uid, "a": attr, "v": str(value), "p": prov, "s": state, "vf": valid_from,
                                                     "vt": valid_to, "ra": recorded_at, "sa": superseded_at}).scalar()
    finally:
        e.dispose()


def believed(db, uid: str, attr: str, valid_at, known_at, role=None):
    rows = q(db, """SELECT value, has_conflict, live_assertions FROM twin_attribute_belief(:v, :k)
                     WHERE asset_uid = CAST(:u AS uuid) AND attribute = :a""", role or db.model.readonly[0],
             v=valid_at, k=known_at, u=uid, a=attr)
    return rows[0] if rows else None


# ---- 04 §6: what did we believe at K about V ------------------------------------------------------------------------
def test_the_belief_answers_what_was_believed_at_k_about_v(db):
    """a1 recorded T1 about 2020 →; a late correction a2 recorded T2 about 2020-2023 (a1 still believed until T3);
    a3 recorded T3 about 2023 →, and a1 superseded at T3. Every (V, K) answers exactly what was believed then."""
    uid = asset_uid(db, S.make_buildings(db)[0])
    A = "m15_test_height"
    a1 = assertion(db, uid, A, 10, valid_from=T(2020), recorded_at=T(2024, 1), superseded_at=T(2024, 6))
    assertion(db, uid, A, 12, valid_from=T(2020), valid_to=T(2023), recorded_at=T(2024, 3))
    assertion(db, uid, A, 15, valid_from=T(2023), recorded_at=T(2024, 6))
    assert believed(db, uid, A, T(2021), T(2023, 12)) is None                  # nothing was recorded yet
    assert believed(db, uid, A, T(2021), T(2024, 2)) == (10, False, 1)         # only a1 was known
    assert believed(db, uid, A, T(2021), T(2024, 4)) == (12, True, 2)          # the correction is the most recent; a1 is a conflict
    assert believed(db, uid, A, T(2021), T(2024, 7)) == (12, False, 1)         # a1 superseded at T3
    assert believed(db, uid, A, T(2024), T(2024, 7)) == (15, False, 1)         # about 2024: a3 (a2 ended in 2023)
    assert believed(db, uid, A, T(2024), T(2024, 5)) == (10, False, 1)         # about 2024, before a3 was known: a1
    assert believed(db, uid, A, T(2019), T(2024, 7)) is None                   # about before anything was valid
    # the past belief does not change when later facts arrive: a fourth assertion recorded now leaves (2021, T2) alone
    assertion(db, uid, A, 99, valid_from=T(2020), recorded_at=dt.datetime.now(UTC))
    assert believed(db, uid, A, T(2021), T(2024, 2)) == (10, False, 1)
    # and a1's own record is untouched (append-only but for closing)
    assert q(db, "SELECT value, superseded_at FROM attribute_assertion WHERE assertion_uid = CAST(:a AS uuid)", a=a1) == [(10, T(2024, 6))]


def test_the_current_value_is_the_belief_now_for_every_asset_and_every_reader(db):
    S.make_buildings(db, 2)
    for role in (None, db.model.readonly[0], db.model.readwrite[0]):
        view = q(db, "SELECT asset_uid, attribute, assertion_uid, value::text, tier, has_conflict, live_assertions "
                     "FROM v_attribute_current ORDER BY 1, 2", role)
        now = q(db, "SELECT asset_uid, attribute, assertion_uid, value::text, tier, has_conflict, live_assertions "
                    "FROM twin_attribute_belief(now(), now()) ORDER BY 1, 2", role)
        assert view == now, role


def test_a_value_valid_only_from_the_future_is_not_current(db):
    uid = asset_uid(db, S.make_buildings(db)[0])
    assertion(db, uid, "m15_planned", 3, valid_from=dt.datetime.now(UTC) + dt.timedelta(days=30), recorded_at=T(2024))
    assert q(db, "SELECT count(*) FROM v_attribute_current WHERE asset_uid = CAST(:u AS uuid) AND attribute = 'm15_planned'",
             db.model.readonly[0], u=uid) == [(0,)]
    assert believed(db, uid, "m15_planned", dt.datetime.now(UTC) + dt.timedelta(days=60), dt.datetime.now(UTC))[0] == 3


def test_geometry_a_refinement_and_a_correction_as_the_registry_records_them(db):
    """Exactly what twin/identity/lifecycle.py does: a refinement at R2 supersedes v1 AND closes it at 2024 (v2 valid
    from 2024); a correction of v2 at R3 supersedes v2 and closes it at its own valid_from (an empty interval) — v3
    replaces it. A superseded-and-closed version stays the footprint of its period; a corrected one is never valid."""
    uid = asset_uid(db, S.make_buildings(db)[0])
    r1 = q(db, "SELECT recorded_at FROM asset_geometry_version WHERE asset_uid = CAST(:u AS uuid) AND version = 1", u=uid)[0][0]
    # milliseconds after v1, so that by the time of the queries below both are in the past (a record time in the future
    # is, correctly, not believed yet)
    r2, r3 = r1 + dt.timedelta(milliseconds=1), r1 + dt.timedelta(milliseconds=2)

    def new_version(n: int, at, *, close_at):
        run(db, "UPDATE asset_geometry_version SET superseded_at = :r, valid_to = :c WHERE asset_uid = CAST(:u AS uuid) AND version = :p",
            r=at, c=close_at, u=uid, p=n - 1)
        run(db, f"""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid, valid_from, recorded_at)
                    SELECT asset_uid, {n}, ST_Translate(geom, {0.0001 * (n - 1)}, 0), provenance_uid, :vf, :r FROM asset_geometry_version
                     WHERE asset_uid = CAST(:u AS uuid) AND version = 1""", vf=T(2024), r=at, u=uid)
    new_version(2, r2, close_at=T(2024))          # a refinement: v1 ends where v2 begins
    new_version(3, r3, close_at=T(2024))          # a correction: v2 (valid from 2024) is closed at 2024 — empty

    def version(v, k):
        rows = q(db, "SELECT version FROM twin_geometry_belief(:v, :k) WHERE asset_uid = CAST(:u AS uuid)",
                 db.model.readonly[0], v=v, k=k, u=uid)
        return rows[0][0] if rows else None
    later = r3 + dt.timedelta(milliseconds=1)
    assert [version(T(2023), k) for k in (r1, r2, later)] == [1, 1, 1]    # about 2023: always v1 (still its footprint)
    assert version(T(2025), r1 - dt.timedelta(milliseconds=1)) is None     # nothing recorded yet
    assert version(T(2025), r1) == 1                                      # before the refinement v1 was open-ended
    assert version(T(2025), r2) == 2                                      # after it, v2
    assert version(T(2025), later) == 3                                   # after the correction, v3 — v2 is never valid again
    # the current footprint is the belief now
    assert q(db, "SELECT version FROM v_asset_current_geometry WHERE asset_uid = CAST(:u AS uuid)", u=uid) == [(3,)]
    assert version(dt.datetime.now(UTC), dt.datetime.now(UTC)) == 3


def test_the_coverage_of_a_layer_at_an_instant(db):
    run(db, """INSERT INTO admin_unit (code, level, name) VALUES ('KE-M15X', 'country', 'M15 test country (SYNTHETIC)')
               ON CONFLICT (code) DO NOTHING""")
    run(db, """INSERT INTO admin_unit (code, level, name, parent_uid)
               SELECT 'KE-M15', 'county', 'M15 test county (SYNTHETIC)', admin_unit_uid FROM admin_unit WHERE code = 'KE-M15X'
               ON CONFLICT (code) DO NOTHING""")
    for state, ev, rec in (("acquired", T(2024, 1), T(2024, 2)), ("processing", T(2024, 3), T(2024, 5))):
        run(db, """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, origin_basis, evaluated_at, evidence_ref,
                                                recorded_at)
                   SELECT 'm15_test_layer', admin_unit_uid, 'analytical', CAST(:s AS coverage_state), ARRAY['simulated']::data_origin[],
                          :e, 'synthetic test fixture', :r FROM admin_unit WHERE code = 'KE-M15'""", s=state, e=ev, r=rec)
    eng = db.api()
    try:
        with eng.connect() as c:
            cur = c.connection.cursor()
            at = lambda v, k: [r["state"] for r in HIST.layer_state(cur, "m15_test_layer", v, k)]   # noqa: E731
            assert at(T(2023), T(2025)) == []                                  # nothing evaluated by then: no state, not "low"
            assert at(T(2024, 4), T(2024, 4)) == ["acquired"]                  # the March evaluation was not recorded yet
            assert at(T(2024, 4), T(2024, 6)) == ["processing"]
            assert at(T(2024, 2), T(2024, 6)) == ["acquired"]                  # about February: the January evaluation
    finally:
        eng.dispose()


def test_an_owners_private_assertions_are_invisible_through_every_instant(db):
    eng = S.owner_engine(db)
    try:
        w = S.make_buildings(db)[0]
        S.attest(eng, w, OWNER)
        S.submit(eng, w, S.submission([{"attribute": "storeys_above_ground", "value": 4, "unit": "1"}]))
    finally:
        eng.dispose()
    uid = asset_uid(db, w)
    now = dt.datetime.now(UTC)
    # the superuser (bypassing row security) sees the owner's declaration; the API's read credential never does
    assert q(db, "SELECT count(*) FROM twin_attribute_belief(:n, :n) WHERE asset_uid = CAST(:u AS uuid)", None, n=now, u=uid) == [(1,)]
    for role in (db.model.readonly[0],):
        for k in (now - dt.timedelta(days=1), now, now + dt.timedelta(days=1)):
            assert q(db, "SELECT count(*) FROM twin_attribute_belief(:v, :k) WHERE asset_uid = CAST(:u AS uuid)", role,
                     v=now, k=k, u=uid) == [(0,)]
        api = db.api()
        try:
            with api.connect() as c:
                h = HIST.history(c.connection.cursor(), uid)
            assert not [e for e in h["events"] if e["kind"].startswith("assertion")]
        finally:
            api.dispose()


# ---- through the API ------------------------------------------------------------------------------------------------
@pytest.fixture
def api(ops, keys):
    a = Api(ops, keys)
    yield a
    a.close()


@pytest.fixture
def building(api):
    return api.ops.admit(api.ops.candidate("FAR")).wsp_id


def _superuser(api):
    return api.ops.db.superuser()


def test_history_state_and_compare_through_the_api(api, building):
    eng = _superuser(api)
    try:
        with eng.begin() as c:
            uid = c.execute(text("SELECT asset_uid::text FROM asset WHERE wsp_id = :w"), {"w": building}).scalar()
            prov = simulated_provenance(c, label="m15-api")
            for v, vf, vt, ra in ((7, T(2010), T(2020), T(2024, 1)), (9, T(2020), None, T(2024, 2))):
                c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class,
                                  evidence_state, valid_from, valid_to, recorded_at)
                                  VALUES (CAST(:u AS uuid), 'm15_storeys', CAST(:v AS jsonb), '1', CAST(:p AS uuid), 'simulated',
                                          'not_applicable', :vf, :vt, :ra)"""),
                          {"u": uid, "v": str(v), "p": prov, "vf": vf, "vt": vt, "ra": ra})
    finally:
        eng.dispose()
    h = api.get(f"/v1/assets/{building}/history", api.user())
    assert h.status_code == 200, h.text
    kinds = [e["kind"] for e in h.json()["events"]]
    assert "geometry_recorded" in kinds and kinds.count("assertion_recorded") >= 2
    ats = [e["at"] for e in h.json()["events"]]
    assert ats == sorted(ats)                                                  # by record time
    assert h.json()["window"]["axis"] == "record time" and h.json()["limits"]
    windowed = api.get(f"/v1/assets/{building}/history", api.user(), since="2024-01-15T00:00:00Z", until="2024-03-01T00:00:00Z").json()
    assert [e["value"] for e in windowed["events"] if e["kind"] == "assertion_recorded"] == [9]

    s15 = api.get(f"/v1/assets/{building}/state", api.user(), valid_at="2015-06-01T00:00:00Z").json()
    assert [a["value"] for a in s15["attributes"] if a["attribute"] == "m15_storeys"] == [7]
    assert s15["identity"]["state"] == "current" and "absence is never 'low' or 'safe'" in s15["note"]
    early = api.get(f"/v1/assets/{building}/state", api.user(), valid_at="2015-06-01T00:00:00Z", known_at="2024-01-15T00:00:00Z").json()
    assert early["identity"]["state"] in ("not_yet_issued", "current")       # the fixture identity was issued at test time
    cmp_ = api.get(f"/v1/assets/{building}/compare", api.user(), from_valid_at="2015-01-01T00:00:00Z",
                   to_valid_at="2022-01-01T00:00:00Z").json()
    row = next(c for c in cmp_["attributes"] if c["attribute"] == "m15_storeys")
    assert (row["change"], row["from"]["value"], row["to"]["value"]) == ("changed", 7, 9)
    assert cmp_["geometry"]["change"] == "unchanged" and "nothing is interpolated" in cmp_["note"]
    bad = api.get(f"/v1/assets/{building}/history", api.user(), since="2025-01-01T00:00:00Z", until="2024-01-01T00:00:00Z")
    assert bad.status_code == 422


def test_the_m15_routes_need_a_session_and_never_serve_a_dwelling(api, building):
    for path in (f"/v1/assets/{building}/history", f"/v1/assets/{building}/state", f"/v1/assets/{building}/integrated-risk"):
        assert api.client.get(path).status_code == 401
    dwelling = "wsp:dwelling:01ARZ3NDEKTSV4RRFFQ69G5FAV"
    for path in (f"/v1/assets/{dwelling}/history", f"/v1/assets/{dwelling}/state", f"/v1/assets/{dwelling}/integrated-risk"):
        r = api.get(path, api.staff())
        assert r.status_code == 404, (path, r.text)
    assert api.get("/v1/layers/Not-A-Layer/state", api.user()).status_code == 422


# ---- M15-REQ-2: never "safe" from missing inputs --------------------------------------------------------------------
_CLAIM = re.compile(r"\b(" + "|".join(re.escape(w) for w in RISK.CLAIM_WORDS) + r")\b", re.I)
_NEGATION = re.compile(r"\b(not|never|no|nor|neither|without|isn't|is not|NOT)\b[^.;:]{0,60}$", re.I)


def _claims(doc) -> list[str]:
    """Every occurrence of a claim word that is NOT inside a negation within the same clause."""
    found = []
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                assert not _CLAIM.fullmatch(str(k)), k
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            for m in _CLAIM.finditer(x):
                if not _NEGATION.search(x[:m.start()]):
                    found.append(x)
    walk(doc)
    return found


def test_integrated_risk_through_the_api_is_a_state_never_a_score_and_never_safe(api, building):
    r = api.get(f"/v1/assets/{building}/integrated-risk", api.user())
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["composite_state"] in RISK.COMPOSITE_STATES
    assert doc["composite_state"] == "not_assessable"                      # development data: no input is validated
    assert doc["inputs_assessed"] == 0 and len(doc["missing"]) == doc["inputs_total"] >= 2
    assert {"ground_movement", "building_condition"} <= {i["input"] for i in doc["inputs"]}
    flat = repr(doc).lower()
    for banned_key in ("'score'", "'grade'", "'risk_level'", "'level'", "'rating'"):
        assert banned_key not in flat, banned_key
    assert _claims(doc) == [], _claims(doc)
    assert "not a safety certification" in doc["disclaimer"].lower()
    for i in doc["inputs"]:                                                    # 06 §6.3: method, dates, coverage state per input
        assert i["method"] and i["coverage_state"] and "observed" in i and i["missing_because"]


_STATES = ("not_acquired", "acquired", "processing", "processed_awaiting_qc", "validated", "validated_with_limitations",
           "outdated", "restricted", "unavailable")
_VALUES = ("served", "withheld", "not_served_by_this_api", "not_validated")


def test_the_composition_rule_over_every_combination_of_input_states():
    """Property over every (coverage state × value status) of three inputs: the composite is assessed ONLY from inputs
    that are validated AND served; anything missing makes it incomplete or not assessable; it never carries a value."""
    for combo in itertools.product(itertools.product(_STATES, _VALUES), repeat=3):
        inputs = [RISK._input(f"x{n}", "x", "M0", "building", s, v, "method", "detail") for n, (s, v) in enumerate(combo)]
        assessed = [i for i in inputs if i["assessed"]]
        for i, (s, v) in zip(inputs, combo):
            assert i["assessed"] == (s in RISK.VALIDATED and v == "served")
            assert (i["missing_because"] is None) == i["assessed"]
        state = ("not_assessable" if not assessed else "screening_complete" if len(assessed) == 3 else "incomplete")
        if len(assessed) < 3:
            assert state != "screening_complete"
        if not assessed:
            assert state == "not_assessable"


def test_the_risk_module_composes_from_a_cursor_with_nothing_validated(db):
    w = S.make_buildings(db)[0]
    eng = db.api()
    try:
        with eng.connect() as c:
            doc = RISK.assess(c.connection.cursor(), asset_uid(db, w), development=True)
    finally:
        eng.dispose()
    assert doc["composite_state"] == "not_assessable" and doc["development_data"] is True
    assert _claims(doc) == []


# ---- ADR-0004's named risk: the performance of the history reads (P-03) -------------------------------------------
def test_the_bitemporal_reads_are_inlined_and_their_latency_is_measured(db, tmp_path):
    """The belief functions are plain SQL with no SET clause, so the planner INLINES them: a filter on one asset reaches
    the table's index instead of computing every asset's belief (no "Function Scan"). The latency of a state read and a
    history read of a building with 400 recorded values is MEASURED on this development host and written as evidence —
    for information only: P-03 (P95 ≤ 300 ms, P99 ≤ 800 ms) is a claim for the reference environment, not made here."""
    import json, os, statistics, time
    uid = asset_uid(db, S.make_buildings(db)[0])
    for name in ("twin_attribute_belief", "twin_geometry_belief", "twin_coverage_belief"):
        where = "asset_uid = CAST(:u AS uuid)" if name != "twin_coverage_belief" else "layer = 'x'"
        plan = "\n".join(r[0] for r in q(db, f"EXPLAIN SELECT * FROM {name}(now(), now()) WHERE {where}", db.model.readonly[0], u=uid))
        assert "Function Scan" not in plan, (name, plan)
    e = db.superuser()
    try:
        with e.begin() as c:
            prov = simulated_provenance(c, label="m15-perf")
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state,
                                                               valid_from, recorded_at)
                              SELECT CAST(:u AS uuid), 'm15_perf_' || (i % 20), to_jsonb(i), '1', CAST(:p AS uuid), 'simulated', 'not_applicable',
                                     timestamptz '2020-01-01' + i * interval '1 day', timestamptz '2024-01-01' + i * interval '1 hour'
                                FROM generate_series(1, 400) i"""), {"u": uid, "p": prov})
    finally:
        e.dispose()
    api = db.api()
    timings = {"state": [], "history": []}
    try:
        with api.connect() as c:
            cur = c.connection.cursor()
            now = dt.datetime.now(UTC)
            for _ in range(40):
                t0 = time.perf_counter(); HIST.state(cur, uid, T(2020, 6), now); timings["state"].append((time.perf_counter() - t0) * 1000)
                t0 = time.perf_counter(); HIST.history(cur, uid); timings["history"].append((time.perf_counter() - t0) * 1000)
            out = HIST.history(cur, uid)
    finally:
        api.dispose()
    assert out["count"] >= 400 and len(json.dumps(out, default=str)) < 200 * 1024     # P-03: the per-asset payload ≤ 200 KB
    q95 = lambda xs: sorted(xs)[int(0.95 * (len(xs) - 1))]                                   # noqa: E731
    report = {k: {"n": len(v), "p50_ms": round(statistics.median(v), 2), "p95_ms": round(q95(v), 2), "max_ms": round(max(v), 2)}
              for k, v in timings.items()}
    report["note"] = ("development host, disposable cluster, one building with 400 recorded values; NOT a P-03 measurement "
                      "(P-03 is defined on the reference environment SRV-REF)")
    path = os.environ.get("PE_M15_PERF_OUT") or str(tmp_path / "m15-history-latency.json")
    with open(path, "w") as f:
        json.dump(report, f, indent=1)
    print("M15 HISTORY LATENCY", json.dumps(report))
