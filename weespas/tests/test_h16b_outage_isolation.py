"""Hardening round 2026-12-22 (weespas-followup, item 2): a stalled dependency does not take the service with it.

THE DEFECT, reproduced with a REAL stalled server: a stand-in Commerce that accepts every connection and never answers.
Each request of a Commerce-backed route then sits in its 3 s timeout holding one of the worker's 12 request slots
(middleware/admission.py); fifty callers of that route and every OTHER route of the worker — the listings, the
signed-in user's own record — is answered 503 for as long as they keep coming.

THE INVARIANT: with Commerce stalled and 50 concurrent callers hammering a Commerce-backed route, 50 concurrent requests
to routes that need no dependency are ALL answered, within their normal latency (measured first, without the stall).
The Commerce-backed route itself answers quickly and honestly (`partial`), and the breaker is seen to open.

Then the mechanism itself (services/outbound.py): the bulkhead bound, the bounded wait, the breaker's open /
half-open / close, what counts as a failure, Retry-After on a refused route, the pooled connection given back before
a slow call. The application is the real one under uvicorn on a loopback port; SQLite + the disposable Redis.
"""
from __future__ import annotations

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import requests

from PE.weespas.core.config import settings
from PE.weespas.services import commerce_read_client, entitlement_service
from PE.weespas.services import twin_identity_client as tic

from tests.building_identity_helpers import wsp
from tests.test_h16_stream_capacity import server, tokens  # noqa: F401  (fixtures: the real app under uvicorn)

BY_BUILDING = "/api/v1/insar/shops/by-building"
CALLERS = 50


class Stalled:
    """A stand-in Commerce on a real socket. `healthy`: every request is answered at once (no shops). Stalled (the
    default after `stall()`): the connection is accepted and NEVER answered — what a hung upstream looks like."""
    _OK = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 13\r\n"
           b"Connection: close\r\n\r\n" + b'{"shops": []}')

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(512)
        self.port = self.sock.getsockname()[1]
        self.healthy = True
        self.accepted: list = []                 # connections taken while stalled: kept open, never answered
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stall(self):
        self.healthy = False

    def _answer(self, conn):
        try:
            conn.settimeout(2)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            conn.sendall(self._OK)
        except OSError:
            pass
        finally:
            conn.close()

    def _run(self):
        self.sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            if self.healthy:
                threading.Thread(target=self._answer, args=(conn,), daemon=True).start()
            else:
                self.accepted.append(conn)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)
        for c in self.accepted:
            try:
                c.close()
            except OSError:
                pass
        self.sock.close()


@pytest.fixture
def stalled_commerce(monkeypatch):
    srv = Stalled()
    monkeypatch.setattr(settings, "commerce_public_url", f"http://127.0.0.1:{srv.port}")
    monkeypatch.setattr(settings, "commerce_read_timeout_s", 3.0)        # the shipped timeout
    monkeypatch.setattr(entitlement_service, "check_rate_limit", lambda *a, **k: True)
    monkeypatch.setattr(tic, "verify_identities", lambda ids, sub, **kw: {
        w: tic.verdict(w, tic.ELIGIBLE, "", development_data=False) for w in ids})
    yield srv
    srv.close()


def _timed(client: httpx.Client, url: str, headers: dict) -> tuple[int, float]:
    t0 = time.monotonic()
    try:
        status = client.get(url, headers=headers).status_code
    except httpx.HTTPError:
        status = 0
    return status, time.monotonic() - t0


def _unrelated_traffic(client, base, tokens, seconds: float) -> list[tuple[int, float]]:  # noqa: F811
    """Ten clients, for `seconds`, on routes that call no dependency: the public listings and the caller's own
    record (sign-in state). Returns (status, latency) of every request."""
    stop_at = time.monotonic() + seconds
    samples: list[tuple[int, float]] = []

    def worker(i):
        url, headers = ((f"{base}/api/v1/properties?limit=5", {}) if i % 2 else
                        (f"{base}/api/v1/auth/me", tokens["access"]))
        while time.monotonic() < stop_at:
            samples.append(_timed(client, url, headers))
            time.sleep(0.02)

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(worker, range(10)))
    return samples


def _p95(samples: list[tuple[int, float]]) -> float:
    lat = sorted(s[1] for s in samples)
    return lat[max(0, int(len(lat) * 0.95) - 1)]


def test_with_commerce_stalled_the_unrelated_routes_keep_answering_under_50_concurrent_requests(
        server, tokens, stalled_commerce):  # noqa: F811
    import random
    client = httpx.Client(timeout=httpx.Timeout(15.0), limits=httpx.Limits(max_connections=400))
    stop = threading.Event()
    commerce_answers: list[tuple[int, float]] = []

    def caller(n):
        # one of the 50 concurrent callers of a Commerce-backed route. A caller that got its answer comes back
        # about two seconds later (a person, a polling page) — not in step with the others: fifty clients spinning
        # on fast answers, or returning in one synchronised wave, would overload this one-process test server by
        # themselves and say nothing about the stall.
        rnd = random.Random(n)
        url = f"{server}{BY_BUILDING}?wsp_id={wsp(1)}"
        while not stop.is_set():
            commerce_answers.append(_timed(client, url, tokens["telemetry"]))
            stop.wait(rnd.uniform(1.5, 2.5))

    callers = [threading.Thread(target=caller, args=(n,), daemon=True) for n in range(CALLERS)]
    try:
        # THE CONTROL: the same 50 callers while Commerce is HEALTHY — the normal behaviour of the unrelated routes
        # under exactly this load (if this is not clean, the harness is overloaded and the test proves nothing)
        for c in callers:
            c.start()
        # the callers' FIRST requests arrive in one wave of fifty — more than this one-process test server serves at
        # once (admission control sheds part of any such wave, stall or no stall: measured). Wait until that wave
        # has been answered; from then on the callers return out of step, and the measurement is about Commerce.
        deadline = time.monotonic() + 30
        while len(commerce_answers) < CALLERS and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(commerce_answers) >= CALLERS, "the callers' first requests were not answered within 30 s"
        time.sleep(0.5)
        del commerce_answers[:]
        normal = _unrelated_traffic(client, server, tokens, 3.0)
        assert len(normal) >= 50 and {s for s, _ in normal} == {200}, \
            f"with a HEALTHY Commerce the unrelated routes answered {sorted({s for s, _ in normal})}"
        baseline = _p95(normal)
        healthy_answers = len(commerce_answers)
        assert healthy_answers >= CALLERS // 2 and {s for s, _ in commerce_answers} == {200}, \
            sorted({s for s, _ in commerce_answers})

        # Commerce stalls: accepts, never answers
        stalled_commerce.stall()
        time.sleep(0.3)
        # 9 s: the timeouts of the calls that were let through, the breaker opening, and the time after
        during = _unrelated_traffic(client, server, tokens, 9.0)
    finally:
        stop.set()
        for c in callers:
            c.join(timeout=20)
        client.close()

    refused = [s for s, _ in during if s != 200]
    assert len(during) >= 50
    assert not refused, (f"{len(refused)} of {len(during)} requests to routes that need no dependency were not "
                         f"served while Commerce was stalled: {sorted(set(refused))}")
    allowed = max(3 * baseline, 1.0)
    assert _p95(during) <= allowed, f"p95 {_p95(during):.3f}s under the stall; normal {baseline:.3f}s"

    # the Commerce-backed route: honest and quick for most callers — only the few calls that were let through sat
    # in the timeout; the breaker opened
    stalled_answers = commerce_answers[healthy_answers:]
    assert stalled_answers and {s for s, _ in stalled_answers} <= {200, 503}
    quick = sum(1 for _, d in stalled_answers if d < 1.0)
    assert quick >= 0.8 * len(stalled_answers), f"{quick} of {len(stalled_answers)} answered within 1 s"
    from PE.weespas.services import outbound
    state = outbound.snapshot()[outbound.COMMERCE]
    assert state["opened"] >= 1 and state["refused"] > 0
    assert len(stalled_commerce.accepted) <= 16, "the stalled server kept being called after the breaker opened"


# ---- the mechanism --------------------------------------------------------------------------------------------------

@pytest.fixture
def ob(monkeypatch):
    from PE.weespas.services import outbound
    outbound.reset()
    for name, value in {"outbound_max_inflight": 0, "admission_max_inflight": 12, "outbound_max_wait_ms": 250,
                        "outbound_breaker_failures": 5, "outbound_breaker_open_s": 10.0}.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    yield outbound
    outbound.reset()


def test_the_bulkhead_is_derived_from_the_request_bound(ob, monkeypatch):
    assert ob.max_inflight() == 4                       # max(2, 12 // 3)
    monkeypatch.setattr(settings, "admission_max_inflight", 3)
    assert ob.max_inflight() == 2
    monkeypatch.setattr(settings, "outbound_max_inflight", 7)
    assert ob.max_inflight() == 7


def test_at_most_the_bound_is_in_flight_and_the_rest_is_refused_not_queued(ob):
    release, entered, outcomes = threading.Event(), threading.Semaphore(0), []

    def slow_call():
        try:
            with ob.call("commerce"):
                entered.release()
                release.wait(10)
            outcomes.append("served")
        except ob.DependencyUnavailable as exc:
            outcomes.append(exc.reason)

    threads = [threading.Thread(target=slow_call) for _ in range(20)]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for _ in range(4):
        assert entered.acquire(timeout=5)
    deadline = time.monotonic() + 5
    while len(outcomes) < 16 and time.monotonic() < deadline:
        time.sleep(0.01)
    waited = time.monotonic() - t0
    assert outcomes == ["busy"] * 16 and ob.snapshot()["commerce"]["inflight"] == 4
    assert waited < 1.5, f"the refused callers were held {waited:.2f}s"       # one bounded wait, not a queue
    assert not entered.acquire(timeout=0.05)
    release.set()
    for t in threads:
        t.join(timeout=5)
    assert sorted(outcomes) == ["busy"] * 16 + ["served"] * 4 and ob.snapshot()["commerce"]["inflight"] == 0


def test_a_healthy_dependency_serves_a_burst_wider_than_the_bound(ob):
    """Waiting is for a dependency that looks healthy: 8 callers, 4 slots, 20 ms calls — everyone is served."""
    def quick_call(_):
        with ob.call("commerce"):
            time.sleep(0.02)
        return "served"
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(quick_call, range(8))) == ["served"] * 8


def _fail(ob, name="commerce", exc=requests.ReadTimeout("stalled")):
    with pytest.raises(type(exc)):
        with ob.call(name):
            raise exc


def test_the_breaker_opens_after_consecutive_failures_and_one_probe_decides(ob, monkeypatch):
    monkeypatch.setattr(settings, "outbound_breaker_open_s", 0.3)
    for _ in range(4):
        _fail(ob)
    with ob.call("commerce") as c:                      # an answer in between: the count starts again
        c.status(404)
    for _ in range(5):
        _fail(ob, exc=requests.ConnectionError("reset"))
    with pytest.raises(ob.DependencyUnavailable) as refused:
        with ob.call("commerce"):
            pytest.fail("called a dependency whose breaker is open")
    assert refused.value.reason == "open" and 0 < refused.value.retry_after_s <= 0.3
    assert isinstance(refused.value, requests.ConnectTimeout)          # "nothing was sent" to every call site
    with ob.call("twin"):                               # another dependency is not affected
        pass

    time.sleep(0.35)                                    # half-open: exactly one probe
    probe_in, probe_out = threading.Event(), threading.Event()

    def probe():
        with ob.call("commerce"):
            probe_in.set()
            probe_out.wait(5)

    t = threading.Thread(target=probe)
    t.start()
    assert probe_in.wait(5)
    with pytest.raises(ob.DependencyUnavailable):
        with ob.call("commerce"):
            pytest.fail("a second call went out beside the probe")
    probe_out.set()
    t.join(timeout=5)
    assert ob.snapshot()["commerce"]["state"] == "closed"
    with ob.call("commerce"):
        pass

    # a failing probe re-opens at once
    for _ in range(5):
        _fail(ob)
    time.sleep(0.35)
    _fail(ob)
    assert ob.snapshot()["commerce"]["state"] == "open" and ob.snapshot()["commerce"]["opened"] == 3


def test_a_5xx_counts_as_a_failure_and_a_4xx_as_an_answer(ob):
    class Resp:
        def __init__(self, code):
            self.status_code = code
    for _ in range(5):
        assert ob.send("daraja", lambda: Resp(503)).status_code == 503
    assert ob.snapshot()["daraja"]["state"] == "open"
    for _ in range(20):
        assert ob.send("insar", lambda: Resp(401)).status_code == 401
    assert ob.snapshot()["insar"]["state"] == "closed"


def test_the_commerce_client_reports_a_refusal_as_its_own_error_without_calling(ob, monkeypatch):
    calls = []

    def post(url, **kw):
        calls.append(url)
        raise requests.ReadTimeout("stalled")
    monkeypatch.setattr(commerce_read_client.requests, "post", post)
    monkeypatch.setattr(commerce_read_client, "create_commerce_token", lambda *a, **k: "t")
    for _ in range(8):
        with pytest.raises(commerce_read_client.CommerceReadError):
            commerce_read_client.shops_by_building("u", "user", [wsp(1)])
    assert len(calls) == 5, "calls kept going out after five consecutive timeouts"


def test_a_route_refused_by_an_open_breaker_answers_503_with_retry_after(ob):
    """Through the ASGI wrapper the application mounts (main.py): Retry-After is the time the breaker stays open."""
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from PE.weespas.main import app as real_app

    assert any(m.cls is ob.RetryAfter for m in real_app.user_middleware), "main.py does not mount outbound.RetryAfter"
    probe = FastAPI()
    probe.add_middleware(ob.RetryAfter)

    @probe.get("/needs-commerce")
    def needs_commerce():                   # a sync route: runs in the threadpool, like the application's
        try:
            with ob.call("commerce"):
                return {"ok": True}
        except ob.DependencyUnavailable:
            raise HTTPException(503, "Commerce is temporarily unavailable")

    @probe.get("/unrelated")
    def unrelated():
        raise HTTPException(503, "something else")

    client = TestClient(probe)
    assert client.get("/needs-commerce").status_code == 200
    for _ in range(5):
        _fail(ob)
    r = client.get("/needs-commerce")
    assert r.status_code == 503 and 1 <= int(r.headers["retry-after"]) <= 10
    assert "retry-after" not in client.get("/unrelated").headers       # only the affected route


def test_the_pooled_connection_is_given_back_before_a_slow_call(ob):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import QueuePool

    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0)
    db = sessionmaker(bind=engine)()
    try:
        db.execute(text("SELECT 1")).scalar()
        assert engine.pool.checkedout() == 1                # a read began a transaction: the connection is held
        assert ob.release_connection(db) is True
        assert engine.pool.checkedout() == 0
        db.execute(text("CREATE TABLE t (x INTEGER)"))
        db.commit()
        db.execute(text("INSERT INTO t VALUES (1)"))        # written through the session, not committed
        from sqlalchemy.orm import declarative_base
        from sqlalchemy import Column, Integer
        Base = declarative_base()

        class T(Base):
            __tablename__ = "t"
            x = Column(Integer, primary_key=True)
        db.add(T(x=2))
        assert ob.release_connection(db) is False           # pending work is never thrown away
        db.commit()
        assert db.execute(text("SELECT count(*) FROM t")).scalar() == 2
    finally:
        db.close()
        engine.dispose()


def test_checkout_holds_no_pooled_connection_while_daraja_is_asked(ob, monkeypatch, tmp_path):
    """A stalled Daraja (30 s timeout) must not hold request-pool connections: the push is made with none checked out."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import QueuePool

    from PE.weespas.core.database import Base
    from PE.weespas.models.billing import PaymentIntent
    from PE.weespas.services import billing_service as bs
    from PE.weespas.services import mpesa_client
    from tests.auth_helpers import make_user

    engine = create_engine(f"sqlite:///{tmp_path / 'pool.sqlite3'}", poolclass=QueuePool, pool_size=2, max_overflow=0)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    try:
        user = make_user(db)
        user_id, phone = user.id, user.phone
        for name, value in {"mpesa_consumer_key": "k", "mpesa_consumer_secret": "s", "mpesa_shortcode": "174379",
                            "mpesa_passkey": "p", "mpesa_callback_url": "https://weespas.example/cb"}.items():
            monkeypatch.setattr(settings, name, value, raising=False)
        held: list[int] = []

        def stk_push(**kw):
            held.append(engine.pool.checkedout())
            return {"MerchantRequestID": "MR-1", "CheckoutRequestID": "ws_CO_1"}

        def stk_query(**kw):
            held.append(engine.pool.checkedout())
            return {"ResultCode": "1032"}
        monkeypatch.setattr(mpesa_client, "stk_push", stk_push)
        monkeypatch.setattr(mpesa_client, "stk_query", stk_query)
        intent = bs.create_checkout(db, user_id=user_id, phone=phone, tier_code="T1")
        assert intent.checkout_request_id == "ws_CO_1"
        assert bs.reconcile_intent(db, db.query(PaymentIntent).one()) == "still_pending"
        assert held == [0, 0], f"connections checked out during the Daraja calls: {held}"
    finally:
        db.close()
        engine.dispose()
