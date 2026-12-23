"""Row-level security of closed-shop order acceptance (Owner instruction of 2026-12-20) — part of core/rls.py's set.

The rule (docs/commerce/shop-operations.md §9.7; services/order_acceptance.py): an order placed while the shop is
closed is ``placed`` with an ``acceptance_deadline``; when the shop has not accepted it by then, the SYSTEM cancels it,
returns its stock and tells the buyer. Plain literal SQL, as core/rls_operations.py.

THE ORDER-ACCEPTANCE WORKER is a background job on the background-job credential (purpose ``sweeper`` →
``commerce_sweeper``; no principal — the worker process and the lazy cancellation of a request both use it). It reaches
exactly what the system's cancellation needs, and the notices:

  shop_orders           read: the orders that required acceptance. update: ``placed`` with a deadline → ``cancelled``
                        with the system's attribution (``cancelled_role = cancelled_by = 'system'``), nothing else.
                        The guard (core/rls_operations.py ``shop_orders_guard``) refuses that move to every verified
                        person, and every other move to the system.
  shop_order_lines      read: the lines of those orders.
  shop_order_events     read: their history. append: the system's ``cancelled`` row of an order the system cancelled.
  listings, listing_variants   read / update the stock: only the items of the orders the system cancelled.
  inventory_ledger      read / append: only the system's ``order_cancelled`` rows of the orders the system cancelled.

THE ORDER NOTICES (append-only for every role; the worker delivers them to Weespas, like the receipt outbox):

  shop_order_notices    read: the recipient; the worker. append: the buyer — the "awaiting acceptance" notice of its
                        own order while it awaits, to the shop's seller account; an operator of the shop — the
                        "declined" / "cancelled" notice of an order the shop cancelled, to the order's buyer; the
                        worker — the "expired" notice of an order the system cancelled, to the buyer.
  shop_order_notice_attempts   read: whoever reads the notice; the worker. append: the worker ONLY.

What the database does NOT judge here: the TIME. The deadline is judged on the application's clock, in the same
conditional statement as the move (services/order_acceptance.py, services/shop_orders.py), so an acceptance and the
system's cancellation can never both happen; the database bounds WHO may make the system's move and WHAT it touches.
"""
from __future__ import annotations

from PE.commerce.core.rls_operations import OPERATED_SHOPS

_AWAITING = "fulfilment_status = 'placed' AND acceptance_deadline IS NOT NULL"
_SYSTEM_CANCELLED_ROW = ("fulfilment_status = 'cancelled' AND acceptance_deadline IS NOT NULL "
                         "AND cancelled_role = 'system' AND cancelled_by = 'system'")
_SYSTEM_CANCELLED_ORDERS = ("(SELECT o.id FROM shop_orders o WHERE o.cancelled_role = 'system' "
                            "AND o.acceptance_deadline IS NOT NULL)")
_SYSTEM_CANCELLED_LISTINGS = ("(SELECT l.listing_id FROM shop_order_lines l WHERE l.order_id IN "
                              + _SYSTEM_CANCELLED_ORDERS + ")")
_SYSTEM_CANCELLED_VARIANTS = ("(SELECT l.variant_id FROM shop_order_lines l WHERE l.order_id IN "
                              + _SYSTEM_CANCELLED_ORDERS + ")")
_SYSTEM_LEDGER_ROW = (
    "reason = 'order_cancelled' AND reference_type = 'shop_order' AND actor_kind = 'system' "
    "AND actor_user_uuid = 'system' AND reference_id IN " + _SYSTEM_CANCELLED_ORDERS)
_SYSTEM_EVENT_ROW = (
    "actor_user_uuid = 'system' AND actor_role = 'system' AND event = 'cancelled' AND EXISTS (SELECT 1 FROM "
    "shop_orders o WHERE o.id = shop_order_events.order_id AND o.shop_id = shop_order_events.shop_id "
    "AND o.cancelled_role = 'system')")
_NOTICE_PARTY = (
    "(kind = 'awaiting' AND EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_notices.shop_order_id "
    "AND o.shop_id = shop_order_notices.shop_id AND o.buyer_uuid = (SELECT commerce_principal()) "
    "AND o.fulfilment_status = 'placed' AND o.acceptance_deadline IS NOT NULL) "
    "AND recipient_user_uuid = (SELECT s.user_uuid FROM sellers s JOIN shops sh ON sh.seller_id = s.id "
    "WHERE sh.id = shop_order_notices.shop_id)) "
    "OR (kind IN ('declined', 'cancelled') AND shop_id IN " + OPERATED_SHOPS + " AND EXISTS (SELECT 1 FROM "
    "shop_orders o WHERE o.id = shop_order_notices.shop_order_id AND o.shop_id = shop_order_notices.shop_id "
    "AND o.buyer_uuid = shop_order_notices.recipient_user_uuid AND o.fulfilment_status = 'cancelled' "
    "AND o.cancelled_role <> 'customer' AND o.cancelled_role <> 'system'))")
_NOTICE_EXPIRED = (
    "kind = 'expired' AND EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_notices.shop_order_id "
    "AND o.shop_id = shop_order_notices.shop_id AND o.buyer_uuid = shop_order_notices.recipient_user_uuid "
    "AND o.cancelled_role = 'system')")
_NOTICE_VISIBLE = "EXISTS (SELECT 1 FROM shop_order_notices n WHERE n.id = shop_order_notice_attempts.notice_id)"

# (table, policy name, command, USING, WITH CHECK, to)
ACCEPTANCE_POLICIES: tuple[tuple, ...] = (
    # --- the order-acceptance worker (purpose sweeper): the system's cancellation and nothing else ---------------
    ("shop_orders", "pe_sweeper_select", "SELECT", "acceptance_deadline IS NOT NULL", None, "sweeper"),
    ("shop_orders", "pe_sweeper_expire", "UPDATE", _AWAITING, _SYSTEM_CANCELLED_ROW, "sweeper"),
    ("shop_order_lines", "pe_sweeper_select", "SELECT",
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_lines.order_id)", None, "sweeper"),
    ("shop_order_events", "pe_sweeper_select", "SELECT",
     "EXISTS (SELECT 1 FROM shop_orders o WHERE o.id = shop_order_events.order_id)", None, "sweeper"),
    ("shop_order_events", "pe_sweeper_insert", "INSERT", None, _SYSTEM_EVENT_ROW, "sweeper"),
    ("listings", "pe_sweeper_select", "SELECT", "id IN " + _SYSTEM_CANCELLED_LISTINGS, None, "sweeper"),
    ("listings", "pe_sweeper_stock_return", "UPDATE", "id IN " + _SYSTEM_CANCELLED_LISTINGS,
     "id IN " + _SYSTEM_CANCELLED_LISTINGS, "sweeper"),
    ("listing_variants", "pe_sweeper_select", "SELECT", "id IN " + _SYSTEM_CANCELLED_VARIANTS, None, "sweeper"),
    ("listing_variants", "pe_sweeper_stock_return", "UPDATE", "id IN " + _SYSTEM_CANCELLED_VARIANTS,
     "id IN " + _SYSTEM_CANCELLED_VARIANTS, "sweeper"),
    ("inventory_ledger", "pe_sweeper_select", "SELECT", _SYSTEM_LEDGER_ROW, None, "sweeper"),
    ("inventory_ledger", "pe_sweeper_insert", "INSERT", None, _SYSTEM_LEDGER_ROW, "sweeper"),

    # --- the order notices (append-only) ------------------------------------------------------------------------
    ("shop_order_notices", "pe_recipient_select", "SELECT", "recipient_user_uuid = (SELECT commerce_principal())",
     None, "app"),
    ("shop_order_notices", "pe_party_insert", "INSERT", None, _NOTICE_PARTY, "app"),
    ("shop_order_notices", "pe_worker_select", "SELECT", "true", None, "sweeper"),
    ("shop_order_notices", "pe_worker_insert", "INSERT", None, _NOTICE_EXPIRED, "sweeper"),
    ("shop_order_notice_attempts", "pe_notice_select", "SELECT", _NOTICE_VISIBLE, None, "app"),
    ("shop_order_notice_attempts", "pe_worker_select", "SELECT", "true", None, "sweeper"),
    ("shop_order_notice_attempts", "pe_worker_insert", "INSERT", None, _NOTICE_VISIBLE, "sweeper"),
)

# (table, trigger, function, pg_trigger.tgtype) — registered in ops/db/privileges.py COMMERCE.guards.
ACCEPTANCE_GUARDS: tuple[tuple[str, str, str, int], ...] = (
    ("shop_order_notices", "trg_shop_order_notices_append_only", "commerce_append_only", 2 | 8 | 16 | 32),
    ("shop_order_notice_attempts", "trg_shop_order_notice_attempts_append_only", "commerce_append_only",
     2 | 8 | 16 | 32),
)

ACCEPTANCE_GUARD_DDL: tuple[str, ...] = (
    r"""
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_order_notices_append_only'
                      AND tgrelid = 'shop_order_notices'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_order_notices_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON shop_order_notices FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_shop_order_notice_attempts_append_only'
                      AND tgrelid = 'shop_order_notice_attempts'::regclass AND NOT tgisinternal) THEN
        CREATE TRIGGER trg_shop_order_notice_attempts_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
            ON shop_order_notice_attempts FOR EACH STATEMENT EXECUTE FUNCTION commerce_append_only();
    END IF;
END $$
""",
)


# ----------------------------- the notices' delivery work table (H17-01, 2026-12-23) -----------------------------
# ``shop_order_notice_due`` (models/operations.py) — the mechanism, its guard and its bounds are the receipt outbox's:
# core/rls_financial.py "the delivery work tables" (the two functions are installed there, before these triggers).
# The notices are written by persons (the buyer, an operator of the shop) AND by the worker (the ``expired`` notice).
from PE.commerce.core.rls_financial import (  # noqa: E402
    delivery_due_ddl, delivery_due_guards, delivery_due_policies,
)

NOTICE_DUE_TABLE = "shop_order_notice_due"
NOTICE_DUE_GUARDS = delivery_due_guards("shop_order_notices", NOTICE_DUE_TABLE)
ACCEPTANCE_POLICIES = ACCEPTANCE_POLICIES + delivery_due_policies(NOTICE_DUE_TABLE, event_writers=("app", "sweeper"))
ACCEPTANCE_GUARD_DDL = ACCEPTANCE_GUARD_DDL + (
    delivery_due_ddl("shop_order_notices", NOTICE_DUE_TABLE, "shop_order_notice_attempts", "notice_id"),)
