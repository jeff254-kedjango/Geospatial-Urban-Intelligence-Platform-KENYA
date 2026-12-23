"""Hardening round 2026-12-22 (weespas-followup, item 9): the shop floor when Redis is down, and the attachments that
could not be scanned.

  * A BLOCK is a safety control and the database is its truth. `presence_leave` (Redis) ran BEFORE the commit: with
    Redis down the block answered 503 and was rolled back — the person could not block a shop exactly while
    something was wrong. Now the block commits first; the volatile clean-up is best-effort afterwards, and what it
    could not remove is never shown (the floor a shop reads leaves out blocked customers from the database) and
    lapses by its TTL.
  * An attachment quarantined because the scanner was unavailable stayed quarantined for ever: `rescan` existed and
    nothing called it. `shopfloor.rescan_attachments` (beat, every 10 minutes) scans it again — bounded, idempotent,
    fail closed: clean → released and delivered, infected → quarantined for ever, still no scanner → next run.

The real router + service on SQLite and the suite's real Redis; Commerce and the bearer are the doubles of
tests/shopfloor_support.py (component tests of the Weespas side). Synthetic shops, people and files.
"""
from __future__ import annotations

import os
import time

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from PE.weespas.core.celery_app import celery_app
from PE.weespas.shopfloor import attachments, models as m, scanner, store

from tests.shopfloor_support import API, png, world  # noqa: F401  (world: fixture)


class RedisDown:
    """Every command fails the way a lost Redis does."""

    def __getattr__(self, name):
        def fail(*a, **kw):
            raise RedisConnectionError("redis is down (test)")
        return fail

    def pipeline(self, *a, **kw):
        return self


def _blocks(world, shop, customer):  # noqa: F811
    world.db.expire_all()
    return {(b.blocked_by, b.kind) for b in world.db.query(m.Block).filter_by(shop_id=shop,
                                                                              customer_user_id=str(customer.id))}


# ---- a block does not need Redis --------------------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["customer", "member"])
def test_a_block_in_a_conversation_commits_while_redis_is_down(world, who):  # noqa: F811
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    assert world.say(customer, cid, "hello").status_code == 201
    assert len(world.presence(member, shop)) == 1

    store.use_client(RedisDown())
    try:
        if who == "customer":
            r = world.client.post(f"{API}/me/conversations/{cid}/block", headers=world.h(customer))
        else:
            r = world.client.post(f"{API}/shops/{shop}/conversations/{cid}/block", headers=world.h(member))
        assert r.status_code == 200, f"the block was refused while Redis was down: {r.status_code} {r.text}"
    finally:
        store.use_client(world.redis)
    assert _blocks(world, shop, customer) == {("customer" if who == "customer" else "shop", "block")}
    world.db.expire_all()
    assert world.db.get(m.Conversation, cid).state == m.CONV_ENDED

    # Redis is back, its clean-up never ran: the stale entry is still in the store — and is NOT shown
    assert world.redis.zscore(f"sf:presence:{shop}", str(customer.id)) is not None
    assert world.presence(member, shop) == [], "a blocked customer is shown on the shop's floor"
    # the block holds: no message either way, and the customer's heartbeat does not put them back on the floor
    assert world.say(customer, cid, "still there?").status_code == 403
    assert world.say(member, cid, "hello again", shop).status_code == 403
    assert world.enter(customer, shop)["visible_to_shop"] is False
    assert world.redis.zscore(f"sf:presence:{shop}", str(customer.id)) is None      # repaired by the heartbeat


def test_blocking_a_shop_without_a_conversation_commits_while_redis_is_down(world):  # noqa: F811
    shop = world.commerce.shop("shop-b", "Duka B")
    member, customer = world.user("Member"), world.user("Customer")
    world.commerce.member(shop, member)
    world.enter(customer, shop)
    ref = world.ref_of(member, shop)
    assert world.prompt(member, shop, ref, "Karibu! Can I help?").status_code == 201

    store.use_client(RedisDown())
    try:
        r = world.client.put(f"{API}/me/blocks/{shop}", headers=world.h(customer))
        assert r.status_code in (200, 201), f"{r.status_code} {r.text}"
    finally:
        store.use_client(world.redis)
    assert ("customer", "block") in _blocks(world, shop, customer)
    world.db.expire_all()
    assert {p.state for p in world.db.query(m.Prompt).filter_by(shop_id=shop)} == {m.PROMPT_DISMISSED}
    assert world.presence(member, shop) == []


def test_with_redis_up_the_block_still_cleans_the_floor_at_once(world):  # noqa: F811
    shop = world.commerce.shop("shop-c", "Duka C")
    member, customer = world.user("Member"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    assert world.client.post(f"{API}/me/conversations/{cid}/block", headers=world.h(customer)).status_code == 200
    assert world.redis.zscore(f"sf:presence:{shop}", str(customer.id)) is None
    assert world.presence(member, shop) == []


# ---- the scheduled rescan ------------------------------------------------------------------------------------------------

class Engine:
    """A scanner double with a programmable verdict (what scanner.use() accepts)."""
    name = "h16b-double"

    def __init__(self):
        self.verdict, self.detail, self.seen = scanner.ERROR, "scanner-unreachable", []

    def scan(self, path):
        self.seen.append(os.path.basename(str(path)))
        return scanner.ScanResult(self.verdict, self.name, self.detail)


def _age(world, seconds=3600):  # noqa: F811
    """Make every quarantined file look last-examined `seconds` ago."""
    old = time.time() - seconds
    for p in (world.attachment_dir / "quarantine").iterdir():
        os.utime(p, (old, old))


def _states(world):  # noqa: F811
    world.db.expire_all()
    return sorted(a.state for a in world.db.query(m.Attachment).all())


def test_attachments_quarantined_while_the_scanner_was_down_are_scanned_and_released_by_the_periodic_task(world, monkeypatch):  # noqa: F811
    from PE.weespas.shopfloor import tasks as sf_tasks      # (new this round: imported here so that the block
    #                                                           tests above run on the code as it was, too)
    entry = celery_app.conf.beat_schedule["shopfloor-rescan-attachments"]
    assert entry["task"] == "shopfloor.rescan_attachments" == sf_tasks.rescan_attachments.name
    shop = world.commerce.shop("shop-a", "Duka A")
    member, customer = world.user("Member"), world.user("Customer")
    world.commerce.member(shop, member)
    cid = world.conversation(customer, shop)
    engine = Engine()
    scanner.use(engine)
    for n in range(3):
        r = world.upload(customer, cid, png(color=(10 * n, 20, 30)), kind="image", content_type="image/png")
        assert r.status_code == 201 and r.json()["status"] == "failed"
    assert _states(world) == [m.ATT_SCAN_FAILED] * 3 and world.read(member, cid, shop) == []

    monkeypatch.setattr(sf_tasks, "SessionLocal", lambda: world.db)
    monkeypatch.setattr(world.db, "close", lambda: None)
    # too recent: left for a later run (the upload's own scan has just failed)
    assert sf_tasks.rescan_attachments()["examined"] == 0
    _age(world)
    # the scanner is still down: nothing is released, nothing is guessed
    out = sf_tasks.rescan_attachments()
    assert out["examined"] == 3 and out["still_unscanned"] == 3 and out["released"] == 0
    assert _states(world) == [m.ATT_SCAN_FAILED] * 3 and world.read(member, cid, shop) == []
    # … and they are not hammered: examined a moment ago, they wait for their turn
    assert sf_tasks.rescan_attachments()["examined"] == 0

    # the scanner is back: one is infected, the others clean
    _age(world)
    infected_id = sorted(p.name for p in (world.attachment_dir / "quarantine").iterdir())[0]
    real_scan = engine.scan

    def scan(path):
        engine.verdict, engine.detail = ((scanner.INFECTED, "Eicar-Test-Signature")
                                         if os.path.basename(str(path)) == infected_id else (scanner.CLEAN, ""))
        return real_scan(path)
    monkeypatch.setattr(engine, "scan", scan)
    out = sf_tasks.rescan_attachments()
    assert (out["released"], out["infected"], out["errors"]) == (2, 1, 0), out
    assert _states(world) == [m.ATT_CLEAN, m.ATT_CLEAN, m.ATT_INFECTED]
    assert sorted(p.name for p in (world.attachment_dir / "quarantine").iterdir()) == [infected_id]
    assert len(list((world.attachment_dir / "released").iterdir())) == 2
    assert len(world.read(member, cid, shop)) == 2                 # delivered only now

    # idempotent: the infected file stays quarantined for ever and is never scanned again
    _age(world)
    seen = len(engine.seen)
    out = sf_tasks.rescan_attachments()
    assert out["final"] == 1 and out["released"] == 0 and len(engine.seen) == seen
    assert _states(world) == [m.ATT_CLEAN, m.ATT_CLEAN, m.ATT_INFECTED]


def test_the_rescan_is_bounded_and_takes_the_least_recently_examined_first(world):  # noqa: F811
    shop = world.commerce.shop("shop-a", "Duka A")
    customer = world.user("Customer")
    cid = world.conversation(customer, shop)
    engine = Engine()
    scanner.use(engine)
    for n in range(5):
        world.upload(customer, cid, png(color=(n, n, n)), kind="image", content_type="image/png")
    _age(world)
    engine.seen.clear()
    assert attachments.rescan_pending(world.db, limit=2)["examined"] == 2
    first = list(engine.seen)
    assert attachments.rescan_pending(world.db, limit=2)["examined"] == 2
    assert attachments.rescan_pending(world.db, limit=2)["examined"] == 1
    assert len(set(engine.seen)) == 5 and len(engine.seen) == 5, "an attachment was examined twice before another once"
    assert first == engine.seen[:2]
