"""The Commerce application for dev/bench/commerce_shop_load.py — the REAL app (PE.commerce.main:app), unchanged, with
one stand-in: the database assertion of the acting person.

In a deployment the Weespas session authority answers every protected request and hands Commerce the database
assertion of the account for THAT REQUEST (ops/db/assertions.py; core/auth.py ``db_assertion``). The shop-load harness
runs Commerce alone (SESSION_AUTHORITY_MODE=disabled, development only), so this module signs the assertion itself
with the THROWAWAY authority key of the disposable database it was registered in (PE_LOAD_AUTHORITY_KEY /
PE_LOAD_AUTHORITY_KID) — through the same hook the PostgreSQL suites use (core/tenancy.py ``ASSERTION_SOURCE``) —
ONCE PER REQUEST, as in a deployment: every transaction of one request presents the same assertion (PostgreSQL then
verifies the issuer's signature once and this process's proof of possession per transaction), and the next request
gets a new one. Each uvicorn worker process imports this module, so each has its own presenter key, its own
connection pool and its own in-process state — which is the point of the run.

Refuses to load unless COMMERCE_ENV=development and the database is a local one.
"""
import contextvars
import os

from PE.commerce.core import tenancy
from PE.commerce.core.config import settings
from PE.commerce.main import app as _commerce
from PE.ops.db import assertions as A

if settings.is_production() or "@127.0.0.1:" not in settings.database_url:
    raise RuntimeError("commerce_load_app is a development load harness for a disposable local database only")

_signer = A.load_signer(key_path=os.environ["PE_LOAD_AUTHORITY_KEY"], kid=os.environ["PE_LOAD_AUTHORITY_KID"],
                        issuer=A.ISSUER_AUTHORITY)
_request: contextvars.ContextVar = contextvars.ContextVar("pe_load_request_assertions", default=None)


def _assertion(sub: str) -> str:
    minted = _request.get()
    if minted is None:                                    # outside a request (a worker's own session)
        return _signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub, cnf=A.process_presenter().jwk())
    if sub not in minted:
        minted[sub] = _signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                   cnf=A.process_presenter().jwk())
    return minted[sub]


tenancy.ASSERTION_SOURCE = _assertion


async def app(scope, receive, send):
    """The Commerce application, with one assertion per person per REQUEST (the dict lives as long as the request;
    the endpoint's worker thread sees it — a context variable is copied into the threadpool)."""
    if scope["type"] != "http":
        return await _commerce(scope, receive, send)
    token = _request.set({})
    try:
        await _commerce(scope, receive, send)
    finally:
        _request.reset(token)


# ----------------------------- where the time goes (PE_LOAD_PROFILE=<dir>; off by default) -----------------------------
# A sampling profile of THIS worker: every 10 ms, the innermost frames of every thread that is serving a request
# (idle threadpool threads are left out). Written to <dir>/profile-<pid>.json when the worker stops; the harness adds
# the workers' files up. It observes only; it is how the load run attributes time (the database, a lock wait, the
# proof-of-possession signature, serialisation …) instead of guessing.
if os.environ.get("PE_LOAD_PROFILE"):
    import atexit
    import collections
    import json
    import sys
    import threading
    import time

    _counts: collections.Counter = collections.Counter()
    _IDLE = ("queue.py:get", "threading.py:wait", "selectors.py:select", "thread.py:_worker")

    def _sample() -> None:
        me, ticks = threading.get_ident(), 0
        while True:
            time.sleep(0.01)
            ticks += 1
            if ticks % 500 == 0:                          # (a worker process ends without running exit handlers)
                _dump()
            for tid, frame in sys._current_frames().items():
                if tid == me:
                    continue
                stack, f = [], frame
                while f is not None and len(stack) < 5:
                    stack.append(f"{os.path.basename(f.f_code.co_filename)}:{f.f_code.co_name}")
                    f = f.f_back
                if stack and not (stack[0] in _IDLE and len(stack) > 1 and stack[1] in _IDLE + ("_base.py:run",)):
                    _counts[" < ".join(stack[:4])] += 1
                    _counts["(samples)"] += 1

    def _dump() -> None:
        path = os.path.join(os.environ["PE_LOAD_PROFILE"], f"profile-{os.getpid()}.json")
        with open(path + ".tmp", "w") as fh:
            json.dump(_counts.most_common(80), fh)
        os.replace(path + ".tmp", path)

    threading.Thread(target=_sample, daemon=True, name="pe-load-profile").start()
    atexit.register(_dump)
