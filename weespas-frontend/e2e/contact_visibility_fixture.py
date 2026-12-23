"""TEST-ONLY helper of contact-visibility.e2e.cjs, for the THROWAWAY Commerce database of run-auth-e2e.sh:

    python contact_visibility_fixture.py legacy-follow <pg-port> <user_uuid> <shop_id> [<database>]
        Insert a subscription AS IT EXISTED BEFORE THE RULE of 2026-12-22 (no notice accepted, no confirmation): the
        row a person who followed the shop earlier has. Nothing else can make one any more — the follow route
        refuses a subscription without the confirmed notice — so the "existing subscription" journey needs it.
    python contact_visibility_fixture.py audit <pg-port> <shop_id> [<database>]
        Print, as JSON, the attribution rows of ``customers.phone.read`` for the shop (who was served which
        subscribers' numbers, when) and whether ANY column of ANY permission_decisions / shop_subscriptions row
        contains a run of 7 or more digits preceded by '+' (a phone number written where none may be).

It refuses anything but a loopback database whose name ends in ``_e2e`` (the run-auth-e2e.sh convention: a cluster
made by initdb in a temp directory, trust on loopback) and a production setting. It connects as that cluster's
provisioning superuser; no file, seed, migration or configuration is written.
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid

HOST = "127.0.0.1"


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[1] not in ("legacy-follow", "audit") or not argv[2].isdigit():
        print(__doc__, file=sys.stderr)
        return 2
    action, port = argv[1], int(argv[2])
    rest = argv[3:]
    need = 2 if action == "legacy-follow" else 1
    database = rest[need] if len(rest) > need else "commerce_e2e"
    if not database.endswith("_e2e"):
        print(f"refused: {database!r} is not a throwaway e2e database", file=sys.stderr)
        return 2
    if os.environ.get("COMMERCE_ENV", "").strip().lower() == "production":
        print("refused: COMMERCE_ENV=production", file=sys.stderr)
        return 2

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    admin = create_engine(make_url(f"postgresql+psycopg2://weespas_e2e@{HOST}:{port}/{database}"))
    try:
        if action == "legacy-follow":
            user_uuid, shop_id = rest[0], rest[1]
            with admin.begin() as conn:
                sub_id = str(uuid.uuid4())
                conn.execute(text("INSERT INTO shop_subscriptions (id, user_uuid, shop_id, created_at) "
                                  "VALUES (:i, :u, :s, now() - interval '30 days') "
                                  "ON CONFLICT (user_uuid, shop_id) DO NOTHING"),
                             {"i": sub_id, "u": user_uuid, "s": shop_id})
                row = conn.execute(text("SELECT id, phone_notice_version, phone_notice_accepted_at, phone_notified_at "
                                        "FROM shop_subscriptions WHERE user_uuid = :u AND shop_id = :s"),
                                   {"u": user_uuid, "s": shop_id}).one()
            print(json.dumps({"subscription_id": row[0], "notice_version": row[1],
                              "accepted": row[2] is not None, "confirmed": row[3] is not None}))
            return 0
        shop_id = rest[0]
        with admin.connect() as conn:
            rows = conn.execute(text(
                "SELECT actor_user_uuid, actor_role, effect, outcome, operation_ref, detail, created_at "
                "FROM permission_decisions WHERE permission = 'customers.phone.read' AND shop_id = :s "
                "ORDER BY created_at"), {"s": shop_id}).all()
            everything = " ".join(str(v) for r in conn.execute(text("SELECT * FROM permission_decisions")).all()
                                  for v in r)
            everything += " " + " ".join(str(v) for r in conn.execute(text("SELECT * FROM shop_subscriptions")).all()
                                         for v in r)
        print(json.dumps({
            "decisions": [{"actor": r[0], "role": r[1], "effect": r[2], "outcome": r[3], "operation": r[4],
                           "detail": json.loads(r[5]) if r[5] else None, "at": r[6].isoformat()} for r in rows],
            "phone_like_values": sorted(set(re.findall(r"\+\d{7,}", everything))),
        }))
        return 0
    finally:
        admin.dispose()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
