"""Hardening round 2026-12-22 (weespas-followup, item 10a): the application starts only on a database that is at
THIS release's single Alembic head.

What `core/schema_check.py` does, pinned on PostgreSQL (verify mode needs it):
  * the database at the release's head                         → no revision finding;
  * at an OLDER revision this release knows                     → refused: "run the migration before starting";
  * `alembic_version` missing, or holding several revisions     → refused;
  * at a revision this release does NOT know                    → accepted with a WARNING. That is the documented
    rolling-deployment rule of the module (the database was migrated ahead: expand / contract) — and every table and
    column of this release is still compared, so a database that lacks what this release reads is refused anyway;
  * THIS RELEASE has several heads (two revisions written side by side, not merged) → refused, for the API and for
    the workers. Before this round Alembic's own error escaped as an exception the worker's start-up handler does
    not treat as a refusal (Celery swallows it): the worker started UNVERIFIED on such a tree.

And the tree as it is now has exactly one head.
"""
from __future__ import annotations

import logging

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from PE.weespas.core import schema_check
from PE.weespas.core.schema_check import DatabaseNotReady

from .test_migration_upgrade import REPO


def _tree() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini")))


def _revision_findings(conn) -> list[str]:
    """The findings about the REVISION (the table / column comparison of the same call is another test's subject)."""
    return [f for f in schema_check.schema_findings(conn) if "revision" in f or "alembic" in f.lower() or "heads" in f]


def _stamp(conn, *revisions):
    conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    conn.execute(text("CREATE TABLE alembic_version (version_num varchar(32) NOT NULL)"))
    for r in revisions:
        conn.execute(text("INSERT INTO alembic_version VALUES (:r)"), {"r": r})


def test_the_migration_tree_has_exactly_one_head():
    heads = _tree().get_heads()
    assert len(heads) == 1, f"the Weespas migration tree has {len(heads)} heads: {heads}"
    assert schema_check.release_heads() == list(heads) and schema_check.expected_head() == heads[0]


def test_only_a_database_at_the_single_head_passes(pg, caplog):
    _, engine, _ = pg
    tree = _tree()
    head = tree.get_current_head()
    older = tree.get_revision(head).down_revision
    older = older if isinstance(older, str) else sorted(older)[0]
    with engine.connect() as conn:
        _stamp(conn, head)
        assert _revision_findings(conn) == []

        _stamp(conn, older)
        found = _revision_findings(conn)
        assert len(found) == 1 and older in found[0] and head in found[0] and "run the migration" in found[0]

        _stamp(conn, older, head)
        assert _revision_findings(conn) == [f"alembic_version holds 2 revisions, expected exactly {head}"]
        _stamp(conn)
        assert _revision_findings(conn) == [f"alembic_version holds 0 revisions, expected exactly {head}"]

        conn.execute(text("DROP TABLE alembic_version"))
        assert _revision_findings(conn) == ["the schema is not stamped by Alembic (no alembic_version table)"]

        # a revision this release does not know: migrated AHEAD (rolling deployment) — accepted, loudly
        _stamp(conn, "ffffffffffff")
        with caplog.at_level(logging.WARNING):
            assert _revision_findings(conn) == []
        assert any("schema_check.newer_revision" in r.getMessage() and "ffffffffffff" in r.getMessage()
                   for r in caplog.records)
        conn.rollback()


class _TwoHeads:
    """A migration tree with two unmerged heads (what two revisions written side by side look like)."""

    def __init__(self, real):
        self.real = real

    def get_heads(self):
        return [self.real.get_current_head(), "0123456789ab"]

    def get_current_head(self):
        from alembic.util import CommandError
        raise CommandError("The script directory has multiple heads (due to branching).")

    def get_revision(self, rev):
        return self.real.get_revision(rev)


def test_a_release_with_two_heads_is_refused_by_the_api_and_by_the_workers(pg, monkeypatch):
    _, engine, _ = pg
    real = _tree()
    with engine.connect() as conn:
        _stamp(conn, real.get_current_head())
        conn.commit()
    monkeypatch.setattr(schema_check, "_script", lambda: _TwoHeads(real))
    with engine.connect() as conn:
        found = _revision_findings(conn)
    assert len(found) == 1 and "2 heads" in found[0] and "0123456789ab" in found[0]
    with pytest.raises(DatabaseNotReady) as refused:
        schema_check.verify_database(engine)
    assert any("2 heads" in f for f in refused.value.findings)

    # the worker's start-up handler (core/celery_app.py): a refusal stops the worker — it is not swallowed
    from PE.weespas.core import celery_app as worker
    from PE.weespas.core import database
    monkeypatch.setattr(worker.settings, "database_schema_startup", "verify")
    monkeypatch.setattr(database, "engine", engine)
    with pytest.raises(SystemExit) as stopped:
        worker._verify_database_on_worker_start()
    assert "refusing to start" in str(stopped.value) and "2 heads" in str(stopped.value)


def test_verify_database_refuses_an_older_revision(pg):
    _, engine, _ = pg
    tree = _tree()
    head = tree.get_current_head()
    older = tree.get_revision(head).down_revision
    older = older if isinstance(older, str) else sorted(older)[0]
    with engine.connect() as conn:
        _stamp(conn, older)
        conn.commit()
    with pytest.raises(DatabaseNotReady) as refused:
        schema_check.verify_database(engine)
    assert any(older in f and "run the migration" in f for f in refused.value.findings), refused.value.findings
