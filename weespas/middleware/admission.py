"""Admission control: a bounded number of requests in the application per worker; beyond it, a fast
503 instead of an unbounded queue.

Without it, a worker offered more than it can serve queues every excess request — in the
threadpool, in pool-checkout waits — until latency passes the clients' timeouts; it then spends its
CPU on requests nobody is waiting for any more, and goodput collapses (measured on the dev host at
1.45× its saturation throughput: ~12 % of requests still served; dev/bench/RESULTS.md). With a
bound, the requests it admits keep their latency and the rest are told at once to come back
(`Retry-After`).

A refused request has done nothing — no database, no session decision — so shedding never admits
anything: on the authority (`/internal/auth/introspect`) it is a 503, which commerce / InSAR turn
into their own fail-closed 503. Health endpoints are exempt (probes must see the worker).

The count is touched only on the event loop's thread, so it needs no lock; a request that finds no
slot re-checks every few ms until its wait runs out (no semaphore: a timed-out acquire can leak a
permit on Python 3.10, and a leaked permit here would shed everything, eventually).
"""
from __future__ import annotations

import asyncio
import json

_BODY = json.dumps({"detail": {"code": "overloaded",
                               "message": "We're very busy right now. Please try again in a moment."}}).encode()
_POLL_S = 0.005


class AdmissionLimit:
    """``streams``: path prefixes of LONG-LIVED responses (server-sent events). A stream is admitted like any
    request — its authorization runs inside the bound — but from the moment its response has started it no longer
    holds a request slot: it holds a STREAM slot (``max_streams`` per worker; beyond it, a fast 503). Counted as
    requests, a dozen open map tabs (each an hour-long stream) filled the whole bound and every other route of
    the worker answered 503 — for as long as the tabs stayed open."""

    def __init__(self, app, *, max_inflight: int, max_wait_s: float, exempt: tuple[str, ...] = ("/health",),
                 streams: tuple[str, ...] = (), max_streams: int = 0):
        self.app, self.max_inflight, self.max_wait_s, self.exempt = app, int(max_inflight), float(max_wait_s), exempt
        self.stream_paths, self.max_streams = tuple(streams), int(max_streams)
        self.inflight = 0
        self.streams = 0
        self.shed = 0

    async def _refuse(self, send) -> None:
        self.shed += 1
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"content-type", b"application/json"), (b"retry-after", b"1"),
                                (b"content-length", str(len(_BODY)).encode())]})
        await send({"type": "http.response.body", "body": _BODY})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.max_inflight <= 0 or scope["path"].startswith(self.exempt):
            return await self.app(scope, receive, send)
        is_stream = bool(self.stream_paths) and scope["path"].startswith(self.stream_paths)
        if is_stream and self.max_streams > 0 and self.streams >= self.max_streams:
            return await self._refuse(send)                # the worker's stream bound: no queueing for a stream
        if self.inflight >= self.max_inflight:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.max_wait_s
            while self.inflight >= self.max_inflight:
                if loop.time() >= deadline:
                    return await self._refuse(send)
                await asyncio.sleep(_POLL_S)
        self.inflight += 1
        holds = "request"

        async def stream_send(message):
            # the response has started: the request part (authorization, set-up) is over — hand the request slot
            # back and hold a stream slot for as long as the stream stays open
            nonlocal holds
            if holds == "request" and message["type"] == "http.response.start" and message.get("status") == 200:
                self.inflight -= 1
                self.streams += 1
                holds = "stream"
            await send(message)

        try:
            await self.app(scope, receive, stream_send if is_stream else send)
        finally:
            if holds == "request":
                self.inflight -= 1
            else:
                self.streams -= 1
