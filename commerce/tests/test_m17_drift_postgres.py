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
    (closure 2026-12-24, §5.5 — the scenarios of the assignment, each on this disposable database)
    DR-12 the inspector is provisioned by inspector_sql (CONNECT, schema USAGE, bookkeeping SELECT) and is fit; the
          PostGIS members PUBLIC may read / execute are not business data (extension trust instead)
    DR-13 PUBLIC grant · database-level grant (role and PUBLIC) · policy expression change · SECURITY DEFINER losing
          its search_path · membership · ownership · extension change / an extension outside the model — each found
    DR-14 baseline review: a proposal is pending_review; the generator cannot review; one person cannot hold both
          roles; test-only approvals count only in test mode; a rejection is final; history is appended, never lost
    DR-15 a schema change (migration) makes the reviewed baseline baseline_stale; a baseline for another database too
"""
from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import create_engine, text

from PE.ops.db import drift as D

from .operations_pg_support import build_database, drop_database
from .test_schema_postgis import _PG_URL, _admin

pytestmark = [pytest.mark.postgis, pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set")]


@pytest.fixture(scope="module")
def it():
    db = build_database("drf")
    inspector = D.inspector_role("commerce", db.prefix)
    eng = create_engine(db.url())                       # the provisioning (superuser) credential, as the runbook
    with eng.begin() as c:
        for stmt in D.inspector_sql("commerce", db.name, db.prefix):
            c.execute(text(stmt))
    eng.dispose()
    db.inspector = inspector
    try:
        yield db
    finally:
        drop_database(db)
        _admin(f"DROP ROLE IF EXISTS {inspector}")


GENERATOR = "TEST-ONLY generator (tests/test_m17_drift_postgres.py)"
CUSTODIAN = "TEST-ONLY custodian of commerce"
SECURITY = "TEST-ONLY independent security reviewer"


def _baseline(it, reviewed=True) -> dict:
    """A proposal from this disposable REFERENCE instance; ``reviewed``: approved by the isolated TEST-ONLY reviewers
    (accepted in test mode only — no real person is named or implied)."""
    eng = it.engine("owner")
    with eng.connect() as c:
        snap = D.snapshot(c, D.MODELS["commerce"], it.prefix)
    doc = D.make_baseline(snap, service="commerce", model=D.MODELS["commerce"], generated_by=GENERATOR,
                          source="disposable database built by tests/operations_pg_support.py", target_database=it.name)
    if reviewed:
        D.add_review(doc, reviewer=CUSTODIAN, role="custodian", decision="approve", test_only=True)
        D.add_review(doc, reviewer=SECURITY, role="security_reviewer", decision="approve", test_only=True)
    return doc


def _inspect(it, path, role=None, **kw):
    kw.setdefault("accept_test_only", True)
    return D.inspect(str(it.url(role or it.inspector)), "commerce", baseline_path=path, prefix=it.prefix, **kw)


def _scan(it, baseline, role=None):
    return D.scan(str(it.url(role or it.inspector)), "commerce", baseline, prefix=it.prefix)


def test_dr1_the_inventory_covers_every_role_modelled_database():
    inv = D.inventory()
    assert set(inv) == {"commerce", "twin", "weespas"} == set(D.MODELS)
    assert all(v["runtime_roles"] for v in inv.values())


def test_dr2_to_dr6(it, tmp_path, caplog):
    base = _baseline(it)
    assert base["snapshot"]["policies"] and base["snapshot"]["privileges"]["commerce_app"]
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
    # (closure) the injected definer is PUBLIC-executable by PostgreSQL's default: the inspector stays fit and the
    # layer-1 rule names it (the scan does not degrade into a failure)
    assert ("public_security_definer", "drift_escape()") in {(f.boundary, f.obj) for f in _inspect(it, None).findings}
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
    assert {r["role"] for r in accepted["reviews"]} == {"custodian", "security_reviewer"}
    assert _scan(it, accepted) == []
    # (closure) put the dropped policy back — the module's later tests start from the correct boundary again
    from PE.commerce.core import database as cdb
    cdb.apply_row_security(it.engine("owner"), it.model)
    assert _scan(it, base) == []


def test_dr5_a_superuser_is_refused(it):
    base = _baseline(it)
    with pytest.raises(D.CannotRun):
        D.scan(str(it.url()), "commerce", base, prefix=it.prefix)



# ---- follow-up 2026-12-23: the scan's statuses, the two layers, the baseline's integrity --------------------------

def _write(tmp_path, doc) -> str:
    import uuid
    p = tmp_path / f"commerce-{uuid.uuid4().hex[:8]}.json"          # one file per document: none overwrites another
    p.write_text(json.dumps(doc, sort_keys=True))
    return str(p)


def test_dr7_statuses_are_explicit_and_only_clean_is_clean(it, tmp_path):
    url = str(it.url(it.inspector))
    assert D.inspect(None, "commerce").status == D.NOT_SCANNED                       # no inspector configured
    missing = _inspect(it, tmp_path / "absent.json")
    assert missing.status == D.MISSING_BASELINE and missing.findings == [], (
        missing.error_class, missing.notes, [f.as_dict() for f in missing.findings][:6])
    base = _baseline(it)
    tampered = dict(base, snapshot=dict(base["snapshot"], tables={}))                # edited without review
    assert _inspect(it, _write(tmp_path, tampered)).status == D.MISSING_BASELINE
    stale = dict(base, model_digest="0" * 64)                                        # reviewed for another model
    assert _inspect(it, _write(tmp_path, stale)).status == D.STALE_BASELINE
    clean = _inspect(it, _write(tmp_path, base))
    assert clean.status == D.CLEAN, (clean.findings[:3], clean.notes)
    unfit = _inspect(it, _write(tmp_path, base), role=it.role("commerce_app"))
    assert unfit.status == D.FAILED and unfit.error_class == "CannotRun"
    assert D.inspect("postgresql+psycopg2://nobody@127.0.0.1:1/none", "commerce").status == D.FAILED


def test_dr8_model_layer_drift_is_drift_even_without_a_baseline(it, tmp_path):
    url = str(it.url(it.inspector))
    owner = it.engine("owner")
    with owner.begin() as c:
        c.execute(text("ALTER TABLE shops NO FORCE ROW LEVEL SECURITY"))
    try:
        r = _inspect(it, tmp_path / "absent.json")
        assert r.status == D.DRIFT
        assert any(f.boundary == "service_row_security" and "shops" in f.observed for f in r.findings)
        assert all(f.database == it.name and f.fingerprint for f in r.findings)
    finally:
        with owner.begin() as c:
            c.execute(text("ALTER TABLE shops FORCE ROW LEVEL SECURITY"))


def test_dr9_column_grants_schema_create_and_memberships_are_part_of_the_boundary(it, tmp_path):
    base = _baseline(it)
    owner = it.engine("owner")
    app = it.role("commerce_app")
    with owner.begin() as c:
        c.execute(text(f"GRANT UPDATE (generation) ON phone_grant_proofs TO {app}"))   # append-only: no UPDATE
        c.execute(text(f"GRANT CREATE ON SCHEMA public TO {app}"))
    try:
        kinds = {(a["kind"], a["object"]) for a in D.scan(str(it.url(it.inspector)), "commerce", base, prefix=it.prefix)}
        assert ("schema_privilege_growth", "commerce_app") in kinds
        assert ("column_privilege_growth", "commerce_app") in kinds
    finally:
        with owner.begin() as c:
            c.execute(text(f"REVOKE UPDATE (generation) ON phone_grant_proofs FROM {app}"))
            c.execute(text(f"REVOKE CREATE ON SCHEMA public FROM {app}"))


def test_dr10_the_inspector_role_is_refused_when_it_can_read_business_data_or_belongs_to_a_role(it):
    base = _baseline(it)
    with it.engine("owner").begin() as c:
        c.execute(text(f"GRANT SELECT ON shops TO {it.inspector}"))
    try:
        with pytest.raises(D.CannotRun, match="read business data"):
            D.scan(str(it.url(it.inspector)), "commerce", base, prefix=it.prefix)
    finally:
        with it.engine("owner").begin() as c:
            c.execute(text(f"REVOKE SELECT ON shops FROM {it.inspector}"))
    _admin(f"GRANT {it.role('commerce_app')} TO {it.inspector}")
    try:
        with pytest.raises(D.CannotRun, match="member of"):
            D.scan(str(it.url(it.inspector)), "commerce", base, prefix=it.prefix)
    finally:
        _admin(f"REVOKE {it.role('commerce_app')} FROM {it.inspector}")


def test_dr11_the_baseline_names_its_generator_source_identity_and_versions():
    with pytest.raises(ValueError):
        D.make_baseline({}, service="commerce", model=D.MODELS["commerce"], generated_by="", source="x")
    doc = D.make_baseline({"tables": {}, "schema_fingerprint": "f"}, service="commerce", model=D.MODELS["commerce"],
                          generated_by=GENERATOR, source="disposable", tree="abc123")
    assert doc["format"] == D.FORMAT and len(doc["snapshot_sha256"]) == 64 and doc["supersedes"] is None
    assert doc["database"] == "commerce" and doc["catalogue_version"] == D.CATALOGUE_VERSION
    assert doc["schema_fingerprint"] == "f" and doc["model_digest"] == D.model_digest(D.MODELS["commerce"])
    assert doc["provenance"]["generated_by"] == GENERATOR and doc["provenance"]["tree"] == "abc123"
    assert doc["reviews"] == [] and D.review_status(doc, accept_test_only=True)[0] == D.PENDING_REVIEW
    sql = D.inspector_sql("commerce", "commerce")
    assert sql[0].startswith("CREATE ROLE commerce_drift_inspector LOGIN NOINHERIT")
    assert not any("SELECT ON" in x for x in sql)                          # Commerce: no bookkeeping read at all
    assert "GRANT SELECT ON public.twin_schema_migrations TO twin_drift_inspector" in D.inspector_sql("twin", "twin")


# ---- closure 2026-12-24 (§5.5): the remaining scenarios -------------------------------------------------------------

def _su(it):
    return create_engine(it.url())                       # superuser on THIS disposable database (drift injection)


def _kinds(it, base) -> set:
    return {(a["kind"], a["object"]) for a in _scan(it, base)}


def test_dr12_the_provisioned_inspector_is_fit_and_reads_no_business_data(it):
    with it.engine("owner").connect() as c:
        public_ext = c.execute(text(
            "SELECT count(*) FROM pg_class WHERE relname = 'spatial_ref_sys' AND has_table_privilege('public', oid, "
            "'SELECT')")).scalar()
    assert public_ext == 1                               # PostGIS: PUBLIC may read it, by the extension's design
    eng = create_engine(it.url(it.inspector))
    try:
        with eng.connect() as c:
            assert D.self_check(c, "public", allowed_ext=D.allowed_extensions(D.MODELS["commerce"])) == []
            # what PUBLIC may reach of an allowed extension is not a finding either (extension trust judges it)
            from PE.ops.db import privileges as P
            assert [x for x in D.boundary_rules(c, D.MODELS["commerce"]) if x[1] == "spatial_ref_sys"] == []
            assert not c.execute(text("SELECT has_table_privilege('shops', 'SELECT')")).scalar()
    finally:
        eng.dispose()


def test_dr13_each_kind_of_boundary_change_is_found(it):
    base = _baseline(it)
    assert _scan(it, base) == []
    app, ranking = it.role("commerce_app"), it.role("commerce_ranking")
    su = _su(it)
    with su.begin() as c:
        available = {r[0] for r in c.execute(text(
            "SELECT name FROM pg_available_extensions WHERE installed_version IS NULL AND name IN "
            "('pgcrypto', 'hstore', 'citext', 'uuid-ossp', 'pg_trgm')"))}
    assert available, "the disposable server offers no contrib extension to inject"
    outside = sorted(available - {"pg_trgm"} or available)[0]
    definer = next(sig for sig, f in sorted(base["snapshot"]["functions"].items())
                   if f["security_definer"] and f["search_path"])
    inject = [f"GRANT SELECT ON shops TO PUBLIC",                                         # PUBLIC grant
              f"GRANT CREATE ON DATABASE {it.name} TO {app}",                             # database-level grant
              f"GRANT TEMPORARY ON DATABASE {it.name} TO PUBLIC",                         # … to PUBLIC
              "ALTER POLICY pe_read ON phone_grant_proofs USING (true)",                  # policy expression
              f"ALTER FUNCTION {definer} RESET search_path",                              # definer unpinned
              f"GRANT {app} TO {ranking}",                                                # membership
              f'CREATE EXTENSION IF NOT EXISTS "{outside}"']                              # extension
    undo = [f'DROP EXTENSION IF EXISTS "{outside}"', f"REVOKE {app} FROM {ranking}",
            f"ALTER FUNCTION {definer} SET search_path = {base['snapshot']['functions'][definer]['search_path']}",
            f"ALTER POLICY pe_read ON phone_grant_proofs USING (user_uuid = (SELECT commerce_principal()))",
            f"REVOKE TEMPORARY ON DATABASE {it.name} FROM PUBLIC", f"REVOKE CREATE ON DATABASE {it.name} FROM {app}",
            "REVOKE SELECT ON shops FROM PUBLIC"]
    try:
        with su.begin() as c:
            for stmt in inject:
                c.execute(text(stmt))
        kinds = _kinds(it, base)
        assert ("privilege_growth", "PUBLIC") in kinds
        assert ("database_privilege_growth", "commerce_app") in kinds
        assert ("database_privilege_growth", "PUBLIC") in kinds
        assert ("policy_changed", "phone_grant_proofs.pe_read") in kinds
        assert ("definer_unpinned", definer) in kinds
        assert ("role_membership_changed", "commerce_ranking") in kinds
        assert ("extension_changed", "pg_extension") in kinds
        r = _inspect(it, None)                         # layer 1 alone (no baseline file): database-wide rules
        layer1 = {(f.boundary, f.obj) for f in r.findings}
        assert r.status == D.DRIFT
        assert ("public_database_privilege", "PUBLIC") in layer1
        assert ("public_relation_privilege", "shops") in layer1          # a PUBLIC grant is named drift, not a failure
        if outside != "pg_trgm":
            assert ("extension_not_allowed", outside) in layer1
    finally:
        with su.begin() as c:
            for stmt in undo:
                c.execute(text(stmt))
        su.dispose()
    with _su(it).begin() as c:                                                            # ownership
        c.execute(text(f"ALTER TABLE phone_grant_proofs OWNER TO {it.role('commerce_sweeper')}"))
    try:
        assert ("owner_changed", "table:phone_grant_proofs") in _kinds(it, base)
    finally:
        with _su(it).begin() as c:
            c.execute(text(f"ALTER TABLE phone_grant_proofs OWNER TO {it.model.owner}"))
        # an ownership round trip moves the ACL entries with the owner (the sweeper's grant went with it): the role
        # model's grants are re-applied, as the runbook's recovery step does — and layer 1 confirms it
        from PE.ops.db import privileges as P
        with it.engine("owner").begin() as c:
            P.apply_grants(c, it.model)
    assert _scan(it, base) == []                         # everything put back: clean again
    assert _inspect(it, None).findings == []


def test_dr14_a_baseline_is_clean_only_once_a_custodian_and_an_independent_reviewer_approved_it(it, tmp_path):
    proposal = _baseline(it, reviewed=False)
    r = _inspect(it, _write(tmp_path, proposal))
    assert r.status == D.PENDING_REVIEW, [f.as_dict() for f in r.findings][:4]
    with pytest.raises(ValueError, match="generator"):
        D.add_review(dict(proposal, reviews=[]), reviewer=GENERATOR, role="custodian", decision="approve")
    one = D.add_review(json.loads(json.dumps(proposal)), reviewer=CUSTODIAN, role="custodian", decision="approve",
                       test_only=True)
    with pytest.raises(ValueError, match="different people"):
        D.add_review(one, reviewer=CUSTODIAN, role="security_reviewer", decision="approve", test_only=True)
    assert _inspect(it, _write(tmp_path, one)).status == D.PENDING_REVIEW               # custodian alone: not enough
    both = D.add_review(one, reviewer=SECURITY, role="security_reviewer", decision="approve", test_only=True)
    path = _write(tmp_path, both)
    assert _inspect(it, path).status == D.CLEAN
    # the same test-only approvals in an operational run: never accepted
    assert _inspect(it, path, accept_test_only=False).status == D.PENDING_REVIEW
    assert not D.test_mode({"PE_DRIFT_TEST_MODE": "1", "APP_ENV": "production"})
    # designated reviewers (an Owner designation — here a TEST registry passed in, never the shipped file)
    registry = {"custodians": {"commerce": ["Designated Custodian (test registry)"]},
                "security_reviewers": ["Designated Reviewer (test registry)"]}
    real = D.add_review(json.loads(json.dumps(proposal)), reviewer="Designated Custodian (test registry)",
                        role="custodian", decision="approve")
    real = D.add_review(real, reviewer="Designated Reviewer (test registry)", role="security_reviewer",
                        decision="approve")
    assert D.review_status(real, reviewers=registry)[0] == "approved"
    assert D.review_status(real, reviewers={"custodians": {}, "security_reviewers": []})[0] == D.PENDING_REVIEW
    assert D.load_reviewers()["security_reviewers"] == []                    # the shipped registry names nobody
    rejected = D.add_review(json.loads(json.dumps(both)), reviewer="TEST-ONLY second reviewer",
                            role="security_reviewer", decision="reject", test_only=True)
    assert _inspect(it, _write(tmp_path, rejected)).status == D.PENDING_REVIEW
    assert [r["reviewer"] for r in rejected["reviews"]] == [CUSTODIAN, SECURITY, "TEST-ONLY second reviewer"]


def test_dr15_a_migration_or_another_database_makes_the_baseline_stale(it, tmp_path):
    base = _baseline(it)
    path = _write(tmp_path, base)
    assert _inspect(it, path).status == D.CLEAN
    other = _baseline(it)
    other["database"] = "commerce"                       # reviewed for the standing database, not this one
    assert _inspect(it, _write(tmp_path, other)).status == D.STALE_BASELINE
    with it.engine("owner").begin() as c:
        c.execute(text("ALTER TABLE phone_grant_proofs ADD COLUMN drift_probe integer"))
    try:
        r = _inspect(it, path)
        assert r.status == D.STALE_BASELINE and any("schema changed" in n for n in r.notes)
    finally:
        with it.engine("owner").begin() as c:
            c.execute(text("ALTER TABLE phone_grant_proofs DROP COLUMN drift_probe"))
    assert _inspect(it, path).status == D.CLEAN
