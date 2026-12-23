"""Hardening round 2026-12-22 (weespas-hunt): the shop floor under REAL concurrency, on PostgreSQL with row
security, as the runtime role.

The fixture is ``app_on_pg`` of test_shop_floor_row_security.py: the real router + service + Redis store on a
role-separated PostgreSQL (Commerce and the bearer are the doubles of tests/shopfloor_support.py — these are
component tests of the Weespas side, never browser or cross-service evidence). Every test releases its actors from
one barrier and repeats for several rounds; the facts are then read from the database as its owner.

INVARIANTS
  * a block is final at its commit: no message of the other side is delivered — and no notice created — after it;
  * a prompt the customer opened is ``opened`` for ever, whatever polls overlapped the open;
  * read / delivered markers only move forward;
  * a customer has ONE live call in a conversation, however many times "call" was tapped;
  * one upload (one client_id) is one message and one file, however many times it was sent at once.
"""
from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from PE.weespas.main import app
from PE.weespas.shopfloor import authority, config as cfg

from tests.shopfloor_support import API, png
from .test_privilege_separation import fresh_separated  # noqa: F401  (fixture)
from .test_shop_floor_row_security import _owner_session, app_on_pg  # noqa: F401  (fixture)


@pytest.fixture
def w(app_on_pg, monkeypatch):
    # limits are not what these tests are about: wide enough that no actor is refused for speed
    for name in ("message_conversation", "message_user", "prompt_member", "prompt_member_hour", "attachment_user"):
        monkeypatch.setenv(f"SHOPFLOOR_LIMIT_{name.upper()}", "100000/60")
    world = app_on_pg
    world.owner, world.owner_engine = _owner_session(world.sep)
    world.owner.commit()                                   # SET ROLE <owner> stays in force for the session
    yield world
    world.owner.close()
    world.owner_engine.dispose()


def _facts(w, sql: str, **params):
    rows = w.owner.execute(text(sql), params).all()
    w.owner.commit()                                       # ends the read's transaction (a commit keeps the role)
    return rows


def _together(fns):
    """Run the callables on one thread each, released at the same instant; results in order. Each callable gets
    its own TestClient (each request: its own database session)."""
    barrier = threading.Barrier(len(fns), timeout=120)

    def run(fn):
        client = TestClient(app)
        barrier.wait()
        return fn(client)

    with ThreadPoolExecutor(len(fns)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in fns]]


# ---- a block is final at its commit ---------------------------------------------------------------------------------

def test_no_message_and_no_notice_is_delivered_after_a_block_committed(w, monkeypatch):
    """Ten members of the shop each send a message. Each send passes its own "is the customer blocking us?" check
    and goes to Commerce for the reply authority (a network round trip: tens of milliseconds in production). While
    all ten are there, the customer blocks the shop and gets the answer 200 — the block is committed. Only then do
    the ten come back from Commerce. Every one of them must be refused: nothing may be in the conversation, and the
    customer who just blocked must not receive "New message from …".

    The interleaving is forced (the Commerce double holds each send until the block has answered), the threads,
    the database, its locks and the row security are real."""
    a = w.commerce.shop("shop-a", "Duka A")
    members = [w.user(f"Member {i}") for i in range(10)]
    for member in members:
        w.commerce.member(a, member)
    real_call = authority._call
    gate = {}

    def reply_authority(user, method, path):
        if path.endswith("/shop-floor/authority/reply"):
            gate["at_commerce"].release()                  # this send passed its own block check; it is "at Commerce"
            assert gate["block_answered"].wait(60)         # ... and returns only after the block has answered
        return real_call(user, method, path)

    monkeypatch.setattr(authority, "_call", reply_authority)
    delivered_after_block = []
    for n in range(4):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)
        gate["at_commerce"], gate["block_answered"] = threading.Semaphore(0), threading.Event()

        def send(i):
            return lambda c: c.post(f"{API}/shops/{a}/conversations/{cid}/messages", headers=w.h(members[i]),
                                    json={"kind": "text", "body": f"after-block {n}-{i}"})

        def block(c):
            try:
                for _ in range(10):
                    assert gate["at_commerce"].acquire(timeout=60)      # all ten sends are at Commerce
                return c.post(f"{API}/me/conversations/{cid}/block", headers=w.h(customer))
            finally:
                gate["block_answered"].set()

        results = _together([send(i) for i in range(10)] + [block])
        blocked, sends = results[-1], results[:-1]
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()["blocked"] is True
        texts = _facts(w, "SELECT body FROM sf_messages WHERE conversation_id = :c AND kind = 'text'", c=cid)
        notices = _facts(w, "SELECT id FROM notifications WHERE user_id = :u AND kind = 'shop_floor_message'",
                         u=str(customer.id))
        if texts or notices or any(r.status_code != 403 for r in sends):
            delivered_after_block.append((n, sorted(r.status_code for r in sends), len(texts), len(notices)))
    assert not delivered_after_block, \
        f"(round, answers to the ten sends, messages stored, notices) after the block had committed: {delivered_after_block}"


# ---- `opened` is final --------------------------------------------------------------------------------------------

def test_a_prompt_the_customer_opened_is_never_recorded_as_expired(w):
    """The customer opens a prompt while ten polls of the same customer (the 1-second sync of other tabs) overlap
    the open. Whatever the interleaving: the open that answered 200 leaves the prompt ``opened``, linked to its
    conversation, its text the first message there — and opening it again answers the same conversation."""
    rounds, lost = 25, []
    for n in range(rounds):
        shop = w.commerce.shop(f"shop-{n}", f"Duka {n}")
        member, customer = w.user(f"Member {n}"), w.user(f"Customer {n}")
        w.commerce.member(shop, member)
        w.enter(customer, shop)
        pid = w.prompt(member, shop, w.ref_of(member, shop), f"Karibu {n}").json()["id"]

        def open_(c):
            time.sleep(random.uniform(0, 0.02))
            return c.post(f"{API}/prompts/{pid}/open", headers=w.h(customer))

        def poll(c):
            out = []
            for _ in range(4):
                out.append(c.get(f"{API}/me/sync", headers=w.h(customer)).status_code)
            return out

        results = _together([open_] + [poll] * 10)
        opened = results[0]
        assert all(code == 200 for polls in results[1:] for code in polls)
        assert opened.status_code == 200, opened.text
        (state, conversation_id), = _facts(w, "SELECT state, conversation_id FROM sf_prompts WHERE id = :p", p=pid)
        again = TestClient(app).post(f"{API}/prompts/{pid}/open", headers=w.h(customer))
        if state != "opened" or conversation_id != opened.json()["conversation_id"] or again.status_code != 200:
            lost.append((n, state, again.status_code))
        first, = _facts(w, "SELECT body FROM sf_messages WHERE conversation_id = :c AND seq = 1",
                        c=opened.json()["conversation_id"])
        assert first[0] == f"Karibu {n}"
    print(f"\n[open vs poll] {rounds} rounds: opened prompt recorded as something else in {len(lost)}")
    assert not lost, f"a prompt that was opened was recorded as not opened in {len(lost)}/{rounds} rounds: {lost[:5]}"


# ---- markers only move forward --------------------------------------------------------------------------------------

def test_read_and_delivered_markers_never_move_backwards(w):
    """Twelve simultaneous "read up to …" of one customer (several tabs) with different positions, the highest
    among them: the marker ends at the highest — never at whichever request happened to commit last."""
    a = w.commerce.shop("shop-a", "Duka A")
    member = w.user("Member")
    w.commerce.member(a, member)
    regressed = []
    for n in range(8):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)
        for i in range(15):
            assert w.say(member, cid, f"m{i}", shop_id=a).status_code == 201
        positions = list(range(4, 15)) + [15]
        random.shuffle(positions)

        def read(seq):
            return lambda c: c.post(f"{API}/me/conversations/{cid}/read", headers=w.h(customer), json={"seq": seq})

        answers = _together([read(seq) for seq in positions])
        assert all(r.status_code == 200 for r in answers), [r.text for r in answers if r.status_code != 200][:2]
        (read_seq, delivered_seq), = _facts(
            w, "SELECT customer_read_seq, customer_delivered_seq FROM sf_conversations WHERE id = :c", c=cid)
        if read_seq != 15 or delivered_seq != 15:
            regressed.append((n, read_seq, delivered_seq))
    assert not regressed, f"the read marker ended below the highest position that was read: {regressed}"


# ---- one live call --------------------------------------------------------------------------------------------------

def test_ten_simultaneous_call_taps_ring_the_shop_once(w):
    a = w.commerce.shop("shop-a", "Duka A")
    member = w.user("Member")
    w.commerce.member(a, member)
    doubled = []
    for n in range(5):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)
        answers = _together([lambda c: c.post(f"{API}/me/conversations/{cid}/calls", headers=w.h(customer))] * 10)
        codes = sorted(r.status_code for r in answers)
        live = _facts(w, "SELECT id FROM sf_calls WHERE conversation_id = :c AND state = 'ringing'", c=cid)
        if len(live) != 1 or codes.count(201) != 1 or any(c not in (201, 409) for c in codes):
            doubled.append((n, len(live), codes))
    assert not doubled, f"more than one ringing call (or an error) from simultaneous taps: {doubled}"


def test_call_taps_that_all_passed_the_live_call_check_still_ring_once(w, monkeypatch):
    """The same invariant with the interleaving forced: three taps are held at the step between "no call is live"
    and the insert (the rate-limit round trip to Redis) until all three are there — on a schema without a unique
    index on live calls, a check that is not made under a lock lets all three ring. With the conversation's row
    lock the second tap cannot even make its check before the first has committed."""
    from PE.weespas.shopfloor import store as sf_store
    a = w.commerce.shop("shop-a", "Duka A")
    member = w.user("Member")
    w.commerce.member(a, member)
    real_hit = sf_store.hit
    gate = {}

    def hit(name, key):
        if name == "call_customer":
            try:
                gate["rendezvous"].wait(timeout=1.5)       # met by the other taps — or alone, after 1.5 s
            except threading.BrokenBarrierError:
                pass
        return real_hit(name, key)

    monkeypatch.setattr(sf_store, "hit", hit)
    doubled = []
    for n in range(3):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)
        gate["rendezvous"] = threading.Barrier(3)
        answers = _together([lambda c: c.post(f"{API}/me/conversations/{cid}/calls", headers=w.h(customer))] * 3)
        codes = sorted(r.status_code for r in answers)
        live = _facts(w, "SELECT id FROM sf_calls WHERE conversation_id = :c AND state = 'ringing'", c=cid)
        if len(live) != 1 or codes != [201, 409, 409]:
            doubled.append((n, len(live), codes))
    assert not doubled, f"(round, ringing calls, answers): {doubled}"


def test_a_hang_up_racing_a_block_never_fails_and_closes_the_call_once(w):
    """Hang-up locks the call and writes the conversation; block wrote the conversation and then the call. Both
    now lock the conversation first: neither is ever the victim of a deadlock, the call is ended exactly once and
    its system line written once."""
    a = w.commerce.shop("shop-a", "Duka A")
    member = w.user("Member")
    w.commerce.member(a, member)
    problems = []
    for n in range(12):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)
        start = TestClient(app).post(f"{API}/me/conversations/{cid}/calls", headers=w.h(customer))
        assert start.status_code == 201, start.text
        call_id = start.json()["id"]

        def guarded(fn):
            def run(c):
                try:
                    return fn(c).status_code
                except Exception as exc:                   # noqa: BLE001 — a server error must be visible
                    return f"{type(exc).__name__}: {str(exc)[:160]}"
            return run

        codes = _together([
            guarded(lambda c: c.post(f"{API}/me/calls/{call_id}/end", headers=w.h(customer))),
            guarded(lambda c: c.post(f"{API}/shops/{a}/conversations/{cid}/block", headers=w.h(member))),
            guarded(lambda c: c.get(f"{API}/me/sync", headers=w.h(customer))),
            guarded(lambda c: c.get(f"{API}/me/sync", headers=w.h(customer))),
        ])
        lines = _facts(w, "SELECT id FROM sf_messages WHERE call_id = :k", k=call_id)
        (state,), = _facts(w, "SELECT state FROM sf_calls WHERE id = :k", k=call_id)
        if codes != [200, 200, 200, 200] or len(lines) != 1 or state != "ended":
            problems.append((n, codes, len(lines), state))
    assert not problems, f"hang-up vs block: {problems}"


# ---- one upload is one message and one file ---------------------------------------------------------------------------

def test_one_upload_sent_six_times_at_once_is_one_message_and_one_file(w):
    a = w.commerce.shop("shop-a", "Duka A")
    member = w.user("Member")
    w.commerce.member(a, member)
    image = png()
    for n in range(3):
        customer = w.user(f"Customer {n}")
        cid = w.conversation(customer, a)

        def upload(c):
            try:
                r = c.post(f"{API}/me/conversations/{cid}/attachments", headers=w.h(customer),
                           files={"file": ("photo.png", image, "image/png")},
                           data={"kind": "image", "client_id": f"retry-{n}"})
                return r.status_code, (r.json().get("id") if r.status_code == 201 else r.text[:120])
            except Exception as exc:                       # noqa: BLE001 — a server error must be visible
                return 500, f"{type(exc).__name__}: {str(exc)[:160]}"

        answers = _together([upload] * 6)
        messages = _facts(w, "SELECT id, attachment_id FROM sf_messages WHERE conversation_id = :c "
                             "AND attachment_id IS NOT NULL", c=cid)
        rows = _facts(w, "SELECT id FROM sf_attachments WHERE conversation_id = :c", c=cid)
        assert [code for code, _ in answers] == [201] * 6, answers
        assert len({mid for _, mid in answers}) == 1, answers          # everyone got THE message
        assert len(messages) == 1 and len(rows) == 1, (messages, rows)
    # every file on disk belongs to a committed attachment row — nothing is left of the copies that lost
    root = cfg.attachment_root()
    on_disk = sorted(p.name for d in ("quarantine", "released") for p in (root / d).iterdir() if p.is_file())
    known = sorted(r[0] for r in _facts(w, "SELECT id FROM sf_attachments"))
    assert on_disk == known, f"files without a row (unreachable, even by erasure): {set(on_disk) - set(known)}"
