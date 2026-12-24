"""A downgrade never destroys data by accident (hardening of 2026-12-23; weespas/migrations/data_guard.py).

Before: 15 revisions dropped their tables / columns in ``downgrade()`` whatever they held — the payment ledger and
intents, metering, property documents and their events, sessions, notifications, the phone-number consent ledger, …
A plain ``alembic downgrade`` made them disappear.

    DG-1  every revision whose downgrade drops a table or a column calls the guard FIRST, naming exactly what it
          drops (static: the drops of each downgrade are the guard's arguments)
    DG-2  on a fresh install (create_all + stamp head, the documented procedure) with a consent-ledger row and a
          notification: the downgrade below the head is REFUSED, names what it would destroy, and changes NOTHING
          (the revision, the tables and the rows are as before)
    DG-3  naming the revision deliberately (WEESPAS_DOWNGRADE_DISCARD_DATA) lets it proceed — and the upgrade back
          restores the schema
    DG-4  an EMPTY table is dropped as before (no friction where nothing is lost)
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from .test_fresh_install import _fresh_install, _head
from .test_migration_upgrade import REPO, _env, _import_root

VERSIONS = REPO / "weespas" / "migrations" / "versions"
PV = "c7d8e9f0a1b2"          # the phone-visibility consent ledger's revision (the data the tests seed)


def _alembic_rc(url: str, *args: str, **extra) -> subprocess.CompletedProcess:
    root = _import_root()
    return subprocess.run([sys.executable, "-m", "alembic", *args], env={**_env(url, root), **extra},
                          cwd=str(Path(root) / "PE" / "weespas"), capture_output=True, text=True, timeout=300)


def _parent(rev: str) -> str:
    for f in VERSIONS.glob("*.py"):
        src = f.read_text()
        if re.search(rf"^revision[^=]*=\s*['\"]{rev}['\"]", src, re.M):
            return re.search(r"^down_revision[^=]*=\s*['\"]([^'\"]+)['\"]", src, re.M).group(1)
    raise AssertionError(rev)


def test_dg1_every_destructive_downgrade_calls_the_guard_first_with_what_it_drops():
    checked = 0
    for f in sorted(VERSIONS.glob("*.py")):
        src = f.read_text()
        i = src.find("\ndef downgrade")
        if i < 0:
            continue
        body = src[i:]
        tables = set(re.findall(r"op\.drop_table\(\s*['\"]([a-z_0-9]+)['\"]", body)) | set(
            re.findall(r"DROP TABLE IF EXISTS ([a-z_0-9]+)", body))
        cols = set(re.findall(r"op\.drop_column\(\s*['\"]([a-z_0-9]+)['\"]\s*,\s*['\"]([a-z_0-9]+)['\"]", body))
        if not (tables or cols):
            continue
        fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "downgrade")
        call = next(n for n in ast.walk(fn.body[1]) if isinstance(n, ast.Call))      # first statement after import
        assert getattr(call.func, "id", None) == "refuse_data_loss", f.name
        rev = re.search(r"^revision[^=]*=\s*['\"]([^'\"]+)", src, re.M).group(1)
        kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
        assert ast.literal_eval(call.args[0]) == rev, f.name
        assert set(kw["tables"]) == tables and {tuple(c) for c in kw["columns"]} == cols, f.name
        checked += 1
    assert checked >= 16          # 15 on 2026-12-23 + d0e1f2a3b4c5 (M17); every new destructive downgrade joins


@pytest.fixture
def fresh(pg_cluster):
    name, url = _fresh_install(pg_cluster)
    yield url


def _seed(url: str) -> None:
    """One SYNTHETIC person (through the model, as the application writes one) and one consent-ledger row."""
    from sqlalchemy.orm import Session

    from PE.weespas.models.user import User
    eng = create_engine(url)
    with Session(eng) as db:
        db.add(User(id="dg-user", name="DG Synthetic", email="dg-user@synthetic.test", phone="+254100000001",
                    hashed_password="x"))
        db.commit()
    with eng.begin() as c:
        c.execute(text("INSERT INTO phone_visibility_grants (user_id, party_kind, party_id, state, updated_at) "
                       "VALUES ('dg-user', 'shop', 'dg-shop', 'withdrawn', now())"))
    eng.dispose()


def _state(url: str) -> tuple:
    eng = create_engine(url)
    with eng.connect() as c:
        rev = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
        grants = c.execute(text("SELECT count(*) FROM phone_visibility_grants")).scalar() \
            if c.execute(text("SELECT to_regclass('phone_visibility_grants')")).scalar() else None
    eng.dispose()
    return rev, grants


def test_dg2_a_downgrade_that_would_destroy_data_is_refused_and_changes_nothing(fresh):
    head = _head()
    _seed(fresh)
    before = _state(fresh)
    r = _alembic_rc(fresh, "downgrade", _parent(PV))      # through every revision above, then PV's
    assert r.returncode != 0
    assert "refused: it would destroy data in table phone_visibility_grants" in r.stderr
    assert f"WEESPAS_DOWNGRADE_DISCARD_DATA={PV}" in r.stderr
    assert _state(fresh) == before == (head, 1)           # one transaction: nothing above was dropped either


def test_dg3_naming_the_revision_discards_deliberately_and_the_upgrade_restores_the_schema(fresh):
    head = _head()
    _seed(fresh)
    r = _alembic_rc(fresh, "downgrade", _parent(PV), WEESPAS_DOWNGRADE_DISCARD_DATA="some-other-revision")
    assert r.returncode != 0                                             # another revision named: still refused
    r = _alembic_rc(fresh, "downgrade", _parent(PV), WEESPAS_DOWNGRADE_DISCARD_DATA=PV)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "DISCARDS data deliberately" in r.stderr
    assert _state(fresh) == (_parent(PV), None)
    assert _alembic_rc(fresh, "upgrade", "head").returncode == 0
    assert _state(fresh) == (head, 0)


def test_dg4_an_empty_table_is_dropped_as_before(fresh):
    """The head's downgrade drops ITS tables when they are empty. (2026-12-24: this test named a table of an older
    head — phone_visibility_grants, c7d8e9f0a1b2 — and failed once the head moved on; it now asks the head's own
    tables: the M17 closure's adaptive-security records.)"""
    head = _head()
    r = _alembic_rc(fresh, "downgrade", _parent(head))
    assert r.returncode == 0, r.stderr[-2000:]
    eng = create_engine(fresh)
    try:
        with eng.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == _parent(head)
            assert [c.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar()
                    for t in ("adaptive_security_decisions", "adaptive_security_reviews")] == [None, None]
    finally:
        eng.dispose()
