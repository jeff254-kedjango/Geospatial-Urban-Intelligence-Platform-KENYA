"""(2026-12-24, M17 closure) — make a database rewound to an OLDER Alembic revision look like that release left it.

Several upgrade tests imitate "the previous release" by dropping that release's own table and re-stamping an older
revision. Since M17 (d0e1f2a3b4c5 creates location_consent_events unconditionally — a published revision, not edited)
the objects of the LATER revisions must go as well, or the replayed chain collides with them. ``remove_m17_objects``
removes exactly what d0e1f2a3b4c5, e1f2a3b4c5d6 and f2a3b4c5d6e7 add: nothing older is touched.
"""
from __future__ import annotations

from sqlalchemy import text

M17_TABLES = ("adaptive_security_reviews", "adaptive_security_decisions",              # f2a3b4c5d6e7
              "ai_tool_approvals", "privacy_cleanup_events", "security_scan_runs",     # e1f2a3b4c5d6
              "security_alerts", "security_events",
              "location_consent_events")                                                 # d0e1f2a3b4c5


def remove_m17_objects(conn) -> None:
    for t in M17_TABLES:
        conn.execute(text(f"DROP TABLE IF EXISTS {t} CASCADE"))
    conn.execute(text("ALTER TABLE users DROP COLUMN IF EXISTS preferred_locale"))
