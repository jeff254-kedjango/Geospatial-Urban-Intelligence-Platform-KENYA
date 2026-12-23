"""Hardening round 2026-12-22 (weespas-followup, item 5): a listing is verified EVENTUALLY, and its uploader is told ONCE.

  * `insar.verify_listing` fails closed when Redis cannot answer who holds the listing's lock (kept — pinned by
    tests/test_insar_verify.py::test_claim_fails_closed_when_redis_errors). Before this round nothing came back for
    that listing: it stayed `pending` for ever. Now the scheduled backfill (`insar.verify_unverified_listings`)
    verifies it — and the listings whose verification found the InSAR database offline (`unavailable`).
  * a task redelivered after its first run had committed (acks_late + a lost worker) carries the same task id and runs
    again by design; it used to write a SECOND notification. The notification is now keyed per listing and result
    (the key is the row's primary key): one row, whoever writes it, however often.

The resolver is monkeypatched (no InSAR database); the database is real (SQLite); synthetic listings.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from PE.weespas.core.celery_app import celery_app
from PE.weespas.models.notification import Notification
from PE.weespas.models.property import (
    Address, Agent, Property, PropertyCategory, PropertyListingType,
    VERIFICATION_MONITORED, VERIFICATION_NOT_MONITORED, VERIFICATION_UNAVAILABLE,
)
from PE.weespas.services import insar_verify_tasks as ivt
from PE.weespas.services import notification_service
from PE.weespas.services.insar_resolver import ResolveResult

from tests.test_insar_verify import _FakeRedis, _listing, _patch_resolve, _use_redis, _user, db  # noqa: F401


class _Shared:
    """SessionLocal stand-in: the test's session, not closed by the task."""

    def __init__(self, db):  # noqa: F811
        self.db = db

    def __call__(self):
        return self

    def __getattr__(self, name):
        return getattr(self.db, name)

    def close(self):
        pass


def _result(coverage):
    return ResolveResult(coverage=coverage)


def _notes(db, user_id):  # noqa: F811
    db.expire_all()
    return db.query(Notification).filter_by(user_id=user_id).all()


def _owned_listing(db, *, age_s=3600, status=None, verified_ago_s=None):  # noqa: F811
    """A listing with an agent profile and that agent's account (who the upload's notification goes to)."""
    agent = Agent(id=str(uuid.uuid4()), agent_name="Synthetic agent", agent_phone_number=f"+2547{uuid.uuid4().int % 10**8:08d}")
    db.add(agent)
    db.flush()
    owner = _user(db)
    owner.agent_id = agent.id
    category = db.query(PropertyCategory).first()          # one category for every listing of the test
    if category is None:
        category = PropertyCategory(id=str(uuid.uuid4()), name="House", slug="house")
        db.add(category)
        db.flush()
    listing = Property(id=str(uuid.uuid4()), title="Synthetic home (TEST FIXTURE)", price=1000, currency="KES",
                       listing_type=PropertyListingType.SALE, category_id=category.id, agent_id=agent.id)
    listing.address = Address(location_name="x", latitude=-1.28, longitude=36.82)
    db.add(listing)
    now = datetime.now(timezone.utc)
    listing.created_at = now - timedelta(seconds=age_s)
    if status is not None:
        listing.verification_status = status
        listing.verified_at = None if verified_ago_s is None else now - timedelta(seconds=verified_ago_s)
    db.commit()
    return listing, owner


# ---- one notification per listing and result ---------------------------------------------------------------------------

def test_a_redelivered_task_notifies_the_uploader_once(db, monkeypatch):  # noqa: F811
    fake = _FakeRedis()
    _use_redis(monkeypatch, fake)
    monkeypatch.setattr(ivt, "SessionLocal", _Shared(db))
    _patch_resolve(monkeypatch, _result(VERIFICATION_MONITORED))
    user, listing = _user(db), _listing(db)

    first = ivt.verify_listing.apply(args=[listing.id, user.id, True], task_id="task-1")
    # the worker was lost after the commit and before the acknowledgement: the broker delivers the task again
    again = ivt.verify_listing.apply(args=[listing.id, user.id, True], task_id="task-1")
    assert first.get() == again.get() == VERIFICATION_MONITORED
    notes = _notes(db, user.id)
    assert len(notes) == 1, f"the uploader was told {len(notes)} times"
    assert notes[0].link == f"/properties/{listing.id}"


def test_a_different_result_is_a_different_notification_and_another_user_another_row(db, monkeypatch):  # noqa: F811
    user, other, listing = _user(db), _user(db), _listing(db)
    _patch_resolve(monkeypatch, _result(VERIFICATION_NOT_MONITORED))
    ivt._verify(db, listing_id=listing.id, recipient_user_id=user.id, notify=True)
    ivt._verify(db, listing_id=listing.id, recipient_user_id=user.id, notify=True)
    _patch_resolve(monkeypatch, _result(VERIFICATION_MONITORED))
    ivt._verify(db, listing_id=listing.id, recipient_user_id=user.id, notify=True)      # the result changed
    ivt._verify(db, listing_id=listing.id, recipient_user_id=other.id, notify=True)
    assert len(_notes(db, user.id)) == 2 and len(_notes(db, other.id)) == 1


def test_the_key_is_the_primary_key_so_the_database_refuses_a_second_row(db):  # noqa: F811
    user = _user(db)
    row, created = notification_service.create_once(db, user_id=user.id, title="t", body="b", dedupe_key="k-1")
    again, created_again = notification_service.create_once(db, user_id=user.id, title="t", body="b", dedupe_key="k-1")
    db.commit()
    assert created is True and created_again is False and again.id == row.id
    assert row.id == notification_service.dedupe_id(user.id, row.kind, "k-1")
    # without a key every call is a new row, as before
    notification_service.create(db, user_id=user.id, title="t", body="b")
    notification_service.create(db, user_id=user.id, title="t", body="b")
    db.commit()
    assert len(_notes(db, user.id)) == 3


# ---- the scheduled backfill ------------------------------------------------------------------------------------------------

def test_a_listing_skipped_during_a_redis_outage_is_verified_by_the_backfill_and_its_owner_told_once(db, monkeypatch):  # noqa: F811
    class Down:
        def set(self, *a, **k):
            raise ConnectionError("redis down")
        get = set
    monkeypatch.setattr(ivt, "redis_client", Down())
    monkeypatch.setattr(ivt, "SessionLocal", _Shared(db))
    _patch_resolve(monkeypatch, _result(VERIFICATION_MONITORED))
    listing, owner = _owned_listing(db, age_s=900)

    # the upload's task: fail closed, exactly as pinned
    assert ivt.verify_listing.apply(args=[listing.id, owner.id, True], task_id="task-1").get() == "deduped"
    db.expire_all()
    assert db.query(Property).filter_by(id=listing.id).one().verification_status == "pending"

    # … and what comes back for it (Redis still down: the backfill needs none)
    assert ivt.verify_unverified_listings.apply().get() == {VERIFICATION_MONITORED: 1}
    db.expire_all()
    row = db.query(Property).filter_by(id=listing.id).one()
    assert row.verification_status == VERIFICATION_MONITORED and row.verified_at is not None
    assert len(_notes(db, owner.id)) == 1
    # idempotent: nothing left to do, nobody told twice — also when the upload's task is finally redelivered
    assert ivt.verify_unverified_listings.apply().get() == {}
    monkeypatch.setattr(ivt, "redis_client", _FakeRedis())
    _use_redis(monkeypatch, _FakeRedis())
    assert ivt.verify_listing.apply(args=[listing.id, owner.id, True], task_id="task-1").get() == VERIFICATION_MONITORED
    assert len(_notes(db, owner.id)) == 1


def test_the_backfill_is_scheduled_bounded_and_leaves_fresh_and_verified_listings_alone(db, monkeypatch):  # noqa: F811
    entry = celery_app.conf.beat_schedule["insar-verify-unverified"]
    assert entry["task"] == "insar.verify_unverified_listings" == ivt.verify_unverified_listings.name
    monkeypatch.setattr(ivt, "SessionLocal", _Shared(db))
    _patch_resolve(monkeypatch, _result(VERIFICATION_NOT_MONITORED))
    fresh, _ = _owned_listing(db, age_s=30)                                   # its own task is still on its way
    done, _ = _owned_listing(db, status=VERIFICATION_MONITORED, verified_ago_s=5)
    offline_recent, _ = _owned_listing(db, status=VERIFICATION_UNAVAILABLE, verified_ago_s=600)
    offline_old, _ = _owned_listing(db, status=VERIFICATION_UNAVAILABLE, verified_ago_s=2 * 3600)
    waiting = [_owned_listing(db, age_s=1000 + n)[0].id for n in range(5)]

    assert ivt.backfill_unverified(batch=4) == {VERIFICATION_NOT_MONITORED: 4}       # bounded per run
    assert ivt.backfill_unverified(batch=4) == {VERIFICATION_NOT_MONITORED: 2}
    assert ivt.backfill_unverified(batch=4) == {}
    db.expire_all()
    status = {p.id: p.verification_status for p in db.query(Property).all()}
    assert status[fresh.id] == "pending" and status[done.id] == VERIFICATION_MONITORED
    assert status[offline_recent.id] == VERIFICATION_UNAVAILABLE and status[offline_old.id] == VERIFICATION_NOT_MONITORED
    assert all(status[i] == VERIFICATION_NOT_MONITORED for i in waiting)


def test_a_listing_whose_verification_raises_does_not_stand_at_the_head_of_every_run(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ivt, "SessionLocal", _Shared(db))
    broken, _ = _owned_listing(db, age_s=5000)
    fine, owner = _owned_listing(db, age_s=4000)

    def resolve(db_, *, listing_id, lat, lon, **kw):
        if listing_id == broken.id:
            raise RuntimeError("resolver failure")
        return _result(VERIFICATION_MONITORED)
    monkeypatch.setattr(ivt.insar_resolver, "resolve_and_link", resolve)
    assert ivt.backfill_unverified(batch=1) == {"error": 1}
    assert ivt.backfill_unverified(batch=1) == {VERIFICATION_MONITORED: 1}           # the next one gets its turn
    db.expire_all()
    assert db.query(Property).filter_by(id=broken.id).one().verification_status == VERIFICATION_UNAVAILABLE
    assert len(_notes(db, owner.id)) == 1
