"""Billing Celery tasks — the reconciliation sweep for lost STK callbacks.

PE/billing_architecture.md §4.3 (debit-but-callback-fails). The M-Pesa callback is the fast path, but it can be lost
(no public URL in dev, a transient outage, Safaricom not retrying). This periodic sweep asks Daraja (STK Query) about
still-pending intents and settles the ones that actually succeeded — through the SAME idempotent
billing_service._settle, so it can never double-grant against a callback that arrives late, and NEVER without the
provider's confirmation.

WHAT ONE SWEEP DOES (hardened 2026-12-22, weespas-followup item 3)

  schedule    An intent is asked about on an ESCALATING schedule by its age (`SCHEDULE`): every sweep in its first
              hour, every 15 minutes up to 6 h, hourly up to a day, every 6 h up to the provider's query horizon
              (BILLING_RECONCILE_HORIZON_S). "Last asked" is the row's `updated_at`, which every check touches — no
              new column. Before: nothing older than one hour was ever looked at again.
  order       Least recently asked first. Before: oldest first, every time — the same intents at the head of every
              sweep, and whatever stood behind a slow one waited for it (head-of-line blocking).
  bounds      One intent's question to Daraja is bounded by BILLING_RECONCILE_INTENT_TIMEOUT_S per request (not the
              interactive 30 s); the sweep as a whole by BILLING_RECONCILE_BUDGET_S, under the task's soft time
              limit. A sweep that runs out of budget stops, SAYS how many intents it did not reach
              (`billing.reconcile.budget_exhausted`), and the next sweep starts with exactly those. A failing intent
              is logged and passed; an open Daraja breaker (services/outbound.py) ends the sweep at once — every
              further question would be refused.
  time limit  Celery's SoftTimeLimitExceeded is an Exception: the old per-intent `except Exception` swallowed it and
              the loop went on until the hard limit killed the worker. It is now logged and RE-RAISED.
  the end     Past the horizon — or with no Daraja id to ask with, an hour after the push (the callback that could
              adopt it never came) — the intent becomes `manual_review`: visible to staff
              (GET /staff/billing/manual-review), still open for a confirmed late callback, never credited by itself.

Runs on the `default` queue. No-op (returns 0) when billing isn't configured, so Beat firing it on an un-provisioned
deploy is harmless.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, or_

from PE.weespas.core.celery_app import celery_app
from PE.weespas.core.config import settings
from PE.weespas.core.database import SessionLocal
from PE.weespas.models.billing import PaymentIntent, INTENT_PENDING
from PE.weespas.services import billing_service, mpesa_client, outbound

logger = logging.getLogger(__name__)

RECONCILE_MIN_AGE_SECONDS = 90        # give the callback ~1.5 min to land first
RECONCILE_BATCH_LIMIT = 100           # bound the work per tick (O(batch), not O(all))
# (age up to, seconds) → ask again no sooner than (seconds). The last tier runs to the horizon.
SCHEDULE = (
    (3600, 0),            # first hour: every sweep (2 min) — a paid customer is waiting for the window
    (6 * 3600, 900),      # up to 6 h: every 15 min
    (24 * 3600, 3600),    # up to a day: hourly
    (None, 6 * 3600),     # up to the horizon: every 6 h
)
# An intent without a Daraja id cannot be asked about; its callback can still adopt it for this long
# (billing_service._ORPHAN_MAX_AGE_SECONDS). After that only a person can match it to the statement.
ORPHAN_REVIEW_AGE_SECONDS = 3600
# what the last sweep did (monitoring / tests); the task's return value stays the number granted
last_sweep: dict = {}


def _horizon_s() -> int:
    return max(3600, int(settings.billing_reconcile_horizon_s))


def _due(now: datetime):
    """SQL: pending intents that are due by the schedule, plus those to hand to staff."""
    horizon = now - timedelta(seconds=_horizon_s())
    tiers, younger_than = [], RECONCILE_MIN_AGE_SECONDS
    for upto, interval in SCHEDULE:
        newest = now - timedelta(seconds=younger_than)
        oldest = now - timedelta(seconds=upto) if upto is not None else horizon
        cond = and_(PaymentIntent.created_at <= newest, PaymentIntent.created_at > oldest)
        if interval:
            cond = and_(cond, or_(PaymentIntent.updated_at.is_(None),
                                  PaymentIntent.updated_at <= now - timedelta(seconds=interval)))
        tiers.append(cond)
        if upto is None or upto >= _horizon_s():
            break
        younger_than = upto
    past_horizon = PaymentIntent.created_at <= horizon
    orphan_review = and_(PaymentIntent.checkout_request_id.is_(None),
                         PaymentIntent.created_at <= now - timedelta(seconds=ORPHAN_REVIEW_AGE_SECONDS))
    with_id_due = and_(PaymentIntent.checkout_request_id.isnot(None), or_(*tiers))
    return or_(with_id_due, past_horizon, orphan_review)


def _touch(db, intent_id: str, now: datetime) -> None:
    """Record that this intent was asked about now (the schedule and the order read it)."""
    db.query(PaymentIntent).filter(PaymentIntent.id == intent_id, PaymentIntent.status == INTENT_PENDING).update(
        {PaymentIntent.updated_at: now}, synchronize_session=False)
    db.commit()


def sweep() -> dict:
    """One reconciliation sweep. Returns what it did: checked / granted / errors / manual_review / not_reached."""
    out = {"checked": 0, "granted": 0, "errors": 0, "manual_review": 0, "not_reached": 0, "stopped": None}
    now = datetime.now(timezone.utc)
    started = time.monotonic()
    budget = float(settings.billing_reconcile_budget_s)
    horizon = now - timedelta(seconds=_horizon_s())
    db = SessionLocal()
    try:
        rows = (
            db.query(PaymentIntent.id)
            .filter(PaymentIntent.status == INTENT_PENDING, _due(now))
            .order_by(PaymentIntent.updated_at.asc(), PaymentIntent.created_at.asc())
            .limit(RECONCILE_BATCH_LIMIT)
            .all()
        )
        ids = [r[0] for r in rows]
        db.rollback()                                   # nothing is held while Daraja is asked
        for position, intent_id in enumerate(ids):
            if time.monotonic() - started >= budget:
                out["stopped"] = "budget"
            elif outbound.snapshot().get(outbound.DARAJA, {}).get("state") == "open":
                out["stopped"] = "provider_unavailable"
            if out["stopped"]:
                out["not_reached"] = len(ids) - position
                break
            try:
                intent = db.query(PaymentIntent).filter(PaymentIntent.id == intent_id).first()
                if intent is None or intent.status != INTENT_PENDING:
                    continue
                created = intent.created_at if intent.created_at.tzinfo else intent.created_at.replace(tzinfo=timezone.utc)
                outcome = "still_pending"
                if intent.checkout_request_id:
                    out["checked"] += 1
                    with mpesa_client.bounded(settings.billing_reconcile_intent_timeout_s):
                        outcome = billing_service.reconcile_intent(db, intent)
                    if outcome == "granted":
                        out["granted"] += 1
                        continue
                    if outcome == "query_error":
                        out["errors"] += 1
                # not settled: past the horizon (or never askable) → staff; otherwise asked again per the schedule
                if outcome != "duplicate" and (created <= horizon or not intent.checkout_request_id):
                    if outcome == "query_error" and intent.checkout_request_id:
                        _touch(db, intent_id, now)      # the provider did not answer: not a reason to give up
                    elif billing_service.mark_manual_review(db, intent_id):
                        out["manual_review"] += 1
                else:
                    _touch(db, intent_id, now)
            except SoftTimeLimitExceeded:
                db.rollback()
                out["stopped"] = "soft_time_limit"
                out["not_reached"] = len(ids) - position
                logger.error("billing.reconcile.soft_time_limit after %d of %d intents — the task's time limit was "
                             "reached before the sweep's own budget; raise CELERY_TASK_SOFT_TIME_LIMIT or lower "
                             "BILLING_RECONCILE_BUDGET_S", position, len(ids))
                raise
            except Exception:
                out["errors"] += 1
                logger.exception("reconcile_intent failed intent=%s", intent_id)
                db.rollback()
                try:
                    _touch(db, intent_id, now)          # it goes to the back of the order, not the head again
                except Exception:
                    db.rollback()
        if out["stopped"]:
            logger.warning("billing.reconcile.%s not_reached=%d checked=%d granted=%d — the next sweep starts with "
                           "the intents not reached", "budget_exhausted" if out["stopped"] == "budget" else out["stopped"],
                           out["not_reached"], out["checked"], out["granted"])
        elif ids:
            logger.info("billing reconcile sweep: %d checked, %d granted, %d errors, %d to manual review",
                        out["checked"], out["granted"], out["errors"], out["manual_review"])
    finally:
        last_sweep.clear()
        last_sweep.update(out)
        db.close()
    return out


@celery_app.task(
    name="billing.reconcile_pending",
    ignore_result=True,
    acks_late=False,
)
def reconcile_pending_intents() -> int:
    """Reconcile pending payment intents whose callback may have been lost.
    Returns the number of intents that settled to 'granted' this sweep."""
    if not settings.is_billing_enabled:
        return 0
    return sweep()["granted"]
