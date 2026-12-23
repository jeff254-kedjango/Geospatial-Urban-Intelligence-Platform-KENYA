"""M17-H17 (AC-17H-1) — the scheduled database-boundary drift control (ops/db/drift.py) against CONTROLLED drift in a
disposable PostgreSQL built with the production role model (tests/operations_pg_support.py).

    DR-1  the inventory covers every role-modelled database (commerce, twin, weespas): none is silently omitted
    DR-2  a reviewed baseline of a correct database scans CLEAN (0 alerts), as a read-only inspection role
    DR-3  each kind of drift is detected: RLS disabled, RLS no longer forced, a new permissive policy, a reviewed
          policy dropped, an unreviewed SECURITY DEFINER function, runtime-role privilege growth
    DR-4  alerts are attributable (service, database, kind, object) and idempotent (same drift → same fingerprint);
          they are recorded (JSON lines) and logged on pe.security.drift
    DR-5  the scanner refuses a credential that could write (the runtime role) or bypass (a superuser)
    DR-6  a legitimate schema change is accepted through a reviewed, attributable baseline update
"""
from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import text

from PE.ops.db import drift as D

from .operations_pg_support import build_database, drop_database
from .test_schema_postgis import _PG_URL, _admin

pytestmark = [pytest.mark.postgis, pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")]


@pytest.fixture(scope="module")
def it():
    db = build_database("drf")
    inspector = db.prefix + "drift_inspector"
    _admin(f"CREATE ROLE {inspector} LOGIN")
    _admin(f"GRANT CONNECT ON DATABASE {db.name} TO {inspector}")
    db.inspector = inspector
    try:
        yield db
    finally:
        drop_database(db)
        _admin(f"DROP ROLE IF EXISTS {inspector}")


def _baseline(it) -> dict:
    eng = it.engine("owner")
    with eng.connect() as c:
        snap = D.snapshot(c, D.MODELS["commerce"], it.prefix)
    snap.update(service="commerce", reviewed_by="TEST FIXTURE", reviewed_at="2026-12-23")
    return snap


def _scan(it, baseline, role=None):
    return D.scan(str(it.url(role or it.inspector)), "commerce", baseline, prefix=it.prefix)


def test_dr1_the_inventory_covers_every_role_modelled_database():
    inv = D.inventory()
    assert set(inv) == {"commerce", "twin", "weespas"} == set(D.MODELS)
    assert all(v["runtime_roles"] for v in inv.values())


def test_dr2_to_dr6(it, tmp_path, caplog):
    base = _baseline(it)
    assert base["policies"] and base["privileges"]["commerce_app"]
    assert _scan(it, base) == []                                                        # DR-2: clean

    owner = it.engine("owner")
    app = it.role("commerce_app")
    drift_sql = [
        "ALTER TABLE shops NO FORCE ROW LEVEL SECURITY",
        "ALTER TABLE listings DISABLE ROW LEVEL SECURITY",
        f"CREATE POLICY drift_open ON orders AS PERMISSIVE FOR SELECT TO {app} USING (true)",
        "DROP POLICY pe_user_delete ON shop_subscriptions",
        "CREATE FUNCTION drift_escape() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
        f"GRANT DELETE ON financial_records TO {app}",
    ]
    with owner.begin() as c:
        for stmt in drift_sql:
            c.execute(text(stmt))
    caplog.set_level(logging.WARNING, logger="pe.security.drift")
    alerts = _scan(it, base)
    kinds = {(a["kind"], a["object"]) for a in alerts}
    assert ("rls_unforced", "shops") in kinds                                            # DR-3
    assert ("rls_disabled", "listings") in kinds
    assert ("unexpected_permissive_policy", "orders.drift_open") in kinds
    assert ("policy_missing", "shop_subscriptions.pe_user_delete") in kinds
    assert ("unreviewed_security_definer", "drift_escape()") in kinds
    assert any(k == "privilege_growth" and o == "commerce_app" for k, o in kinds)
    growth = next(a for a in alerts if a["kind"] == "privilege_growth" and a["object"] == "commerce_app")
    assert "financial_records:DELETE" in growth["detail"]
    assert all(a["database"] == it.name and a["service"] == "commerce" for a in alerts)    # DR-4
    again = _scan(it, base)
    assert sorted(a["fingerprint"] for a in again) == sorted(a["fingerprint"] for a in alerts)
    out = tmp_path / "drift.jsonl"
    D.record(alerts, str(out))
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert len(lines) == len(alerts) and all(x["at"] and x["fingerprint"] for x in lines)
    assert sum("db.drift" in r.getMessage() for r in caplog.records) == len(alerts)

    with pytest.raises(D.CannotRun):                                                     # DR-5
        _scan(it, base, role=app)

    with owner.begin() as c:                                                             # put the boundary back …
        c.execute(text("ALTER TABLE shops FORCE ROW LEVEL SECURITY"))
        c.execute(text("ALTER TABLE listings ENABLE ROW LEVEL SECURITY"))
        c.execute(text("DROP POLICY drift_open ON orders"))
        c.execute(text(f"REVOKE DELETE ON financial_records FROM {app}"))
        c.execute(text("DROP FUNCTION drift_escape()"))
    left = {(a["kind"], a["object"]) for a in _scan(it, base)}
    assert left == {("policy_missing", "shop_subscriptions.pe_user_delete")}
    accepted = _baseline(it)                                                             # DR-6: a reviewed update
    assert accepted["reviewed_by"] == "TEST FIXTURE"
    assert _scan(it, accepted) == []


def test_dr5_a_superuser_is_refused(it):
    base = _baseline(it)
    with pytest.raises(D.CannotRun):
        D.scan(str(it.url()), "commerce", base, prefix=it.prefix)
