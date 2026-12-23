"""Hardening round 2026-12-22 (weespas-hunt): what an OPEN contact stream costs the worker that serves it.

GET /insar/contact/stream is a server-sent-events response that stays open for up to an hour
(CONTACT_SSE_MAX_CONNECTION_S). Starlette's TestClient buffers a streaming response in full, so the only honest
way to look at open streams is a real server: these tests start the real application under uvicorn on a loopback
port of this process, authorize with a real telemetry token of a real device session, hold real streams open
against the suite's disposable Redis, and then look at the worker — its admission slots, its database pool, and
whether anybody else is still served.

INVARIANTS
  * an open stream holds no request slot: with more streams open than the worker admits requests, every other
    route is still served;
  * an open stream holds no database connection (it re-decides its session on short-lived ones);
  * streams have a bound of their own per worker: beyond it a fast 503 — and requests are still served;
  * a closed stream gives its slot back.
"""
from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn

from PE.weespas.core.config import settings
from PE.weespas.core.database import SessionLocal, engine
from PE.weespas.main import app
from PE.weespas.middleware.admission import AdmissionLimit
from PE.weespas.services import event_bus, session_service
from PE.weespas.services.auth_service import create_access_token, create_insar_telemetry_token
from tests.auth_helpers import make_user

STREAM = "/api/v1/insar/contact/stream"


def _admission() -> AdmissionLimit:
    if app.middleware_stack is None:
        app.middleware_stack = app.build_middleware_stack()
    layer = app.middleware_stack
    while layer is not None and not isinstance(layer, AdmissionLimit):
        layer = getattr(layer, "app", None)
    assert layer is not None, "the application has no admission control layer"
    return layer


@pytest.fixture
def server(auth_redis_url, auth_redis, monkeypatch):
    url, _owned = auth_redis_url
    monkeypatch.setattr(settings, "redis_url", url)                 # the stream's Pub/Sub: the disposable Redis
    monkeypatch.setattr(settings, "contact_sse_heartbeat_s", 0.2)   # a closed client is noticed within 0.2 s
    monkeypatch.setattr(event_bus, "_client", None)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not srv.started:
        assert time.time() < deadline and thread.is_alive(), "the server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.should_exit = True
        thread.join(timeout=30)
        event_bus._client = None


@pytest.fixture
def tokens(server):
    with SessionLocal() as db:
        user = make_user(db)
        sid = session_service.create_session(db, user.id, user_agent="h16-stream").id
        epoch = int(user.auth_epoch or 0)
        return {"telemetry": {"Authorization": f"Bearer {create_insar_telemetry_token(user.id, 'user', epoch, sid)}"},
                "access": {"Authorization": f"Bearer {create_access_token(user.id, 'user', epoch, sid)}"}}


class Streams:
    """Real open SSE connections, each read up to its first frame."""

    def __init__(self, base: str, headers: dict):
        self.base, self.headers = base, headers
        self.client = httpx.Client(timeout=httpx.Timeout(10.0, read=10.0),
                                   limits=httpx.Limits(max_connections=100))
        self.open: list = []
        self.readers: list = []

    def connect(self) -> int:
        cm = self.client.stream("GET", self.base + STREAM, headers=self.headers)
        response = cm.__enter__()
        if response.status_code == 200:
            lines = response.iter_lines()
            first = next(lines)
            assert first.startswith(": connected"), first
            # the line iterator is kept with the connection: abandoning it closes the stream (httpx / httpcore
            # close a response whose body iterator is finalised)
            self.open.append(cm)
            self.readers.append(lines)
        else:
            response.read()
            cm.__exit__(None, None, None)
        return response.status_code

    def close(self) -> None:
        for lines in self.readers:
            lines.close()
        for cm in self.open:
            cm.__exit__(None, None, None)
        self.open, self.readers = [], []
        self.client.close()


def _wait_for(predicate, seconds: float = 10.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_open_streams_hold_no_request_slot_and_no_database_connection(server, tokens):
    admission = _admission()
    more_than_the_request_bound = int(settings.admission_max_inflight) + 4       # 16 with the shipped 12
    streams = Streams(server, tokens["telemetry"])
    try:
        codes = [streams.connect() for _ in range(more_than_the_request_bound)]
        assert codes == [200] * more_than_the_request_bound, \
            f"streams beyond the request bound were refused — they were holding request slots: {codes}"
        assert _wait_for(lambda: admission.inflight == 0), f"open streams hold {admission.inflight} request slots"
        assert admission.streams == more_than_the_request_bound

        # everybody else is still served, at once
        with httpx.Client(timeout=10.0) as c:
            answers = [c.get(f"{server}/api/v1/auth/me", headers=tokens["access"]).status_code for _ in range(10)]
        assert answers == [200] * 10, f"other routes were shed while the streams were open: {answers}"

        # ... and no open stream sits on a pooled database connection
        assert _wait_for(lambda: engine.pool.checkedout() == 0), \
            f"{engine.pool.checkedout()} database connections are held by {len(streams.open)} idle streams"
    finally:
        streams.close()
    assert _wait_for(lambda: admission.streams == 0), f"closed streams kept {admission.streams} stream slots"
    assert admission.inflight == 0


def test_streams_have_their_own_bound_per_worker(server, tokens):
    admission = _admission()
    saved = admission.max_streams
    admission.max_streams = 3
    streams = Streams(server, tokens["telemetry"])
    try:
        assert [streams.connect() for _ in range(3)] == [200, 200, 200]
        t0 = time.monotonic()
        assert streams.connect() == 503                                   # the fourth: refused, fast
        assert time.monotonic() - t0 < 2.0
        with httpx.Client(timeout=10.0) as c:
            assert c.get(f"{server}/api/v1/auth/me", headers=tokens["access"]).status_code == 200
        # a slot given back is a slot available again
        streams.readers.pop().close()
        streams.open.pop().__exit__(None, None, None)
        assert _wait_for(lambda: admission.streams == 2)
        assert streams.connect() == 200
    finally:
        streams.close()
        admission.max_streams = saved
    assert _wait_for(lambda: admission.streams == 0)
