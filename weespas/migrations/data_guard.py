"""A downgrade never destroys data by accident (hardening of 2026-12-23).

Every revision whose ``downgrade()`` drops a table or a column calls ``refuse_data_loss`` FIRST with exactly what it
drops. When any of it holds data — a row in a table, a non-NULL value in a column — the downgrade is REFUSED and names
it, unless the operator names THAT revision deliberately:

    WEESPAS_DOWNGRADE_DISCARD_DATA=<revision> alembic downgrade <target>

(several: a comma-separated list). Payment and metering ledgers, property documents, notifications, sessions, the
phone-number consent ledger … are records; a schema rollback must not be how they disappear. Export first
(the backup procedure: ops/backup), then decide. An EMPTY table or column is dropped as before; upgrades are untouched.
"""
from __future__ import annotations

import os
from typing import Iterable

from alembic import op
from sqlalchemy import text

ENV = "WEESPAS_DOWNGRADE_DISCARD_DATA"


class DowngradeWouldDestroyData(RuntimeError):
    """The downgrade would drop data; nothing was changed."""


def _holding(bind, tables: Iterable[str], columns: Iterable[tuple[str, str]]) -> list[str]:
    out: list[str] = []
    sqlite = bind.dialect.name == "sqlite"
    for table in tables:
        if sqlite:
            exists = bind.execute(text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :t"),
                                  {"t": table}).first()
        else:
            exists = bind.execute(text("SELECT 1 FROM pg_class WHERE oid = to_regclass(:t) AND relkind IN ('r', 'p')"),
                                  {"t": table}).first()
        if exists and bind.execute(text(f'SELECT EXISTS (SELECT 1 FROM "{table}")')).scalar():  # nosec B608 — names from the revision's own literals
            out.append(f"table {table}")
    for table, column in columns:
        if sqlite:
            present = any(r[1] == column for r in bind.execute(text(f'PRAGMA table_info("{table}")')))  # nosec B608
        else:
            present = bind.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name = :t "
                                        "AND column_name = :c AND table_schema = current_schema()"),
                                   {"t": table, "c": column}).first() is not None
        if present and bind.execute(text(  # nosec B608 — names from the revision's own literals
                f'SELECT EXISTS (SELECT 1 FROM "{table}" WHERE "{column}" IS NOT NULL)')).scalar():
            out.append(f"column {table}.{column}")
    return out


def refuse_data_loss(revision: str, *, tables: Iterable[str] = (), columns: Iterable[tuple[str, str]] = ()) -> None:
    """Refuse this revision's downgrade when what it drops holds data, unless ``WEESPAS_DOWNGRADE_DISCARD_DATA`` names
    the revision. Call it first in ``downgrade()``."""
    bind = op.get_bind()
    holding = _holding(bind, tuple(tables), tuple(columns))
    if not holding:
        return
    allowed = {r.strip() for r in os.environ.get(ENV, "").split(",") if r.strip()}
    if revision in allowed:
        import logging
        logging.getLogger("alembic.runtime.migration").warning(
            "downgrade below %s DISCARDS data deliberately (%s=%s): %s", revision, ENV, revision, ", ".join(holding))
        return
    raise DowngradeWouldDestroyData(
        f"downgrade below {revision} refused: it would destroy data in {', '.join(holding)}. Nothing was changed. "
        f"Export / back up first; to discard it deliberately, run again with {ENV}={revision}.")
