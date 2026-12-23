"""Commerce hardening pass 2 (2026-12-23) — the cost and the guarantees of the DATABASE PRINCIPAL, on PostgreSQL as the
restricted runtime role (tests/operations_pg_support.py: production provisioning, the real application, one pool,
every request its own session). Record: docs/commerce/concurrency-and-load.md §6.

    H17-A1  what establishing the principal costs the main routes: statements and transactions per request, how many
            establishments find the assertion already verified on their backend (hit) and how many do not (miss),
            and the share of the request's statement time they take — measured through the real application with
            ONE assertion per request, as a deployment has (the session authority answers once per request)
            — and the pin: the heartbeat context costs no statement of its own (H17-A: it was a third statement at
            every transaction begin and a second one at every unbinding)
    H17-A2 … A8  the guarantees no optimisation of the establishment may weaken, attacked on the CACHED path with
            plain SQL as the restricted role and through core/tenancy.py: only a fresh proof of THIS assertion for
            THIS transaction binds; two principals interleaved on one backend; RESET ALL / DISCARD ALL / SET ROLE /
            SET SESSION AUTHORIZATION; expiry on a warm connection; a binding under a reused backend pid; the
            verifier's tables closed to the runtime role; the context of a transaction is exactly its scope's
"""
from __future__ import annotations

import json
import os
import time
import uuid

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError

from PE.commerce.core import tenancy
from PE.ops.db import assertions as A

from .governance_support import API, auth, business, member, shop
from .operations_pg_support import build_database, drop_database, serving
from .operations_support import basket_put, checkout, create_item
from .test_schema_postgis import _PG_URL
from .test_tenant_isolation_postgres import ALICE, BOB, _assertion, iso  # noqa: F401  (iso: the seeded fixture)

pytestmark = [
    pytest.mark.postgis,
    pytest.mark.skipif(not _PG_URL, reason="COMMERCE_TEST_PG_URL not set"),
]

OWNER, MANAGER, BUYER = "h17-owner", "h17-manager", "h17-buyer"
AUD = A.AUD_COMMERCE


@pytest.fixture(scope="module")
def ops():
    from PE.commerce.core.config import settings
    it = build_database("h17p")
    previous = settings.admission_max_inflight
    settings.admission_max_inflight = 0
    try:
        with serving(it) as clients:
            client = clients()
            it.business_id = business(client, OWNER, "H17 Traders")["business_id"]
            it.a = shop(client, OWNER, "H17 Branch", it.business_id, lat=-1.292, lng=36.8219)["id"]
            member(client, OWNER, it.business_id, MANAGER, "manager")
            it.items = [create_item(client, MANAGER, it.a, f"Thing {i}", price_cents=1000 * (i + 1),
                                    stock_qty=10_000)["id"] for i in range(3)]
        yield it
    finally:
        settings.admission_max_inflight = previous
        drop_database(it)


class RequestAssertions:
    """ONE assertion per person per request — what a deployment has (core/auth.py: the session authority's answer
    carries the assertion of THAT request; every transaction of the request presents the same one). The suites'
    default source mints a new one at every transaction begin, which would make every establishment a miss."""

    def __init__(self, it):
        self.it, self.minted = it, {}

    def new_request(self):
        self.minted = {}

    def __call__(self, sub):
        if sub not in self.minted:
            self.minted[sub] = self.it.signer.mint(audience=A.AUD_COMMERCE, purpose="tenant", subject=sub,
                                                   cnf=A.process_presenter().jwk())
        return self.minted[sub]


class Trace:
    """Every statement the application sends on the engine, classified and timed (client side: the round trip).

    An establishment is a HIT when the database already holds the verified assertion: ``pe_auth.verified`` is read
    by digest, so a row COMMITTED by any backend counts, and so does one written earlier in the same transaction; a
    row written in a transaction that was rolled back is gone (the next establishment verifies the issuer's
    signature again)."""

    def __init__(self):
        self.rows, self.begins, self._t, self._verified, self._pending = [], 0, {}, set(), {}

    @staticmethod
    def kind(statement: str) -> str:
        s = " ".join(statement.split())
        if "pe_auth.establish" in s:
            return "establish"
        if "pe_auth.challenge" in s:
            return "challenge"
        if "pe_auth.clear" in s:
            return "clear"
        if s.startswith("SELECT set_config("):               # the heartbeat context, in a statement of its own
            return "context"
        return "app"

    def _before(self, conn, cursor, statement, parameters, context, executemany):
        self._t[id(cursor)] = time.perf_counter()

    def _after(self, conn, cursor, statement, parameters, context, executemany):
        ms = (time.perf_counter() - self._t.pop(id(cursor))) * 1000
        kind = self.kind(statement)
        if kind == "establish":
            assertion = parameters.get("a") if isinstance(parameters, dict) else None
            pending = self._pending.setdefault(id(conn.connection.dbapi_connection), set())
            kind = "establish_hit" if assertion in self._verified or assertion in pending else "establish_miss"
            pending.add(assertion)
        self.rows.append((kind, ms))

    def _begin(self, conn):
        self.begins += 1

    def _commit(self, conn):
        self._verified |= self._pending.pop(id(conn.connection.dbapi_connection), set())

    def _rollback(self, conn):
        self._pending.pop(id(conn.connection.dbapi_connection), None)

    def attach(self, engine):
        event.listen(engine, "before_cursor_execute", self._before)
        event.listen(engine, "after_cursor_execute", self._after)
        event.listen(engine, "begin", self._begin)
        event.listen(engine, "commit", self._commit)
        event.listen(engine, "rollback", self._rollback)

    def detach(self, engine):
        event.remove(engine, "before_cursor_execute", self._before)
        event.remove(engine, "after_cursor_execute", self._after)
        event.remove(engine, "begin", self._begin)
        event.remove(engine, "commit", self._commit)
        event.remove(engine, "rollback", self._rollback)

    def take(self) -> dict:
        out = {"statements": len(self.rows), "transactions": self.begins}
        for kind in ("challenge", "establish_hit", "establish_miss", "context", "clear", "app"):
            out[kind] = sum(1 for k, _ in self.rows if k == kind)
            out[kind + "_ms"] = round(sum(ms for k, ms in self.rows if k == kind), 3)
        out["principal_statements"] = out["statements"] - out["app"]
        out["statement_ms"] = round(sum(ms for _, ms in self.rows), 3)
        out["principal_ms"] = round(out["statement_ms"] - out["app_ms"], 3)
        self.rows, self.begins = [], 0
        return out


def _engine_of(client_factory):
    """The pool ``serving`` made: the engine behind the request sessions (one request, read from its session)."""
    from PE.commerce.core.database import get_db
    from PE.commerce.main import app
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        return db.get_bind()
    finally:
        gen.close()


def _most(value) -> int:
    """A per-request count: the same every time (an int), or the largest seen (a list of the values seen)."""
    return max(value) if isinstance(value, list) else value


def _median(values):
    xs = sorted(values)
    return xs[len(xs) // 2]


def _profile(ops, repeat: int = 15) -> dict:
    """The four routes, ``repeat`` times each on a warm pool; per route the per-request figures (statement counts are
    the same every time — asserted — and the times are medians)."""
    out = {}
    with serving(ops, pool_size=2) as clients:
        client = clients()
        engine = _engine_of(clients)
        source = RequestAssertions(ops)
        default_source, tenancy.ASSERTION_SOURCE = tenancy.ASSERTION_SOURCE, source
        trace = Trace()
        trace.attach(engine)
        try:
            def run(name, call, prepare=None):
                samples = []
                for i in range(repeat + 2):
                    if prepare is not None:
                        source.new_request()
                        prepare(i)
                        trace.take()
                    source.new_request()
                    t = time.perf_counter()
                    response = call(i)
                    wall = (time.perf_counter() - t) * 1000
                    assert response.status_code < 300, f"{name}: {response.status_code} {response.text}"
                    sample = trace.take()
                    sample["request_ms"] = round(wall, 3)
                    if i >= 2:                                                 # two warm-up requests
                        samples.append(sample)
                counts = {k: sorted({s[k] for s in samples}) for k in samples[0] if not k.endswith("_ms")}
                out[name] = {**{k: (v[0] if len(v) == 1 else v) for k, v in counts.items()},
                             **{k: round(_median([s[k] for s in samples]), 3) for k in samples[0] if k.endswith("_ms")}}
                out[name]["principal_share_of_statement_ms"] = round(
                    out[name]["principal_ms"] / out[name]["statement_ms"], 3) if out[name]["statement_ms"] else None

            run(READ, lambda i: client.get(f"{API}/shops/{ops.a}/items", params={"limit": 20}, headers=auth(BUYER)))
            run("PUT /shops/{id}/basket/items",
                lambda i: client.put(f"{API}/shops/{ops.a}/basket/items", headers=auth(BUYER),
                                     json={"listing_id": ops.items[0], "variant_id": None, "quantity": 1 + i % 3}))

            def fill(i):
                who = f"h17-co-{uuid.uuid4().hex[:8]}"
                for item in ops.items:
                    basket_put(client, who, ops.a, item, 1)
                fill.who = who
            run("POST /shops/{id}/basket/checkout (3 lines)",
                lambda i: checkout(client, fill.who, ops.a, expect=None), prepare=fill)
            run("GET /shops/{id}/shop-orders (seller list)",
                lambda i: client.get(f"{API}/shops/{ops.a}/shop-orders", params={"limit": 20},
                                     headers=auth(MANAGER)))
        finally:
            trace.detach(engine)
            tenancy.ASSERTION_SOURCE = default_source
    return out


def _keep(name: str, data: dict) -> None:
    """The figures, kept beside the run's log when H17_OUT names a directory (the evidence directory)."""
    root = os.environ.get("H17_OUT")
    if root:
        os.makedirs(root, exist_ok=True)
        tag = os.environ.get("H17_TAG", "run")
        with open(os.path.join(root, f"h17-{name}-{tag}-{time.strftime('%H%M%S')}.json"), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)


READ = "GET /shops/{id}/items"


def test_h17_a1_what_the_principal_costs_the_main_routes(ops, record_property):
    profile = _profile(ops)
    with open("/proc/loadavg") as f:
        loadavg = f.read().strip()
    _keep("principal-profile", {**profile, "loadavg": loadavg})
    for route, figures in profile.items():
        record_property(route, json.dumps(figures, sort_keys=True))
    for route, figures in profile.items():
        established = _most(figures["establish_hit"]) + _most(figures["establish_miss"])
        # every transaction of a signed-in request established its principal …
        assert established >= 1 and _most(figures["challenge"]) == established, (route, figures)
        # … with the issuer's signature verified once per request (one assertion per request) …
        assert _most(figures["establish_miss"]) <= 1, (route, figures)
        # … and the heartbeat context rides in the statement that establishes or drops the principal: a transaction
        # begin costs two statements (the challenge, the establishment), the unbinding at the end of the request one
        assert _most(figures["context"]) == 0, (route, figures)
        assert _most(figures["principal_statements"]) <= 2 * established + _most(figures["clear"]), (route, figures)
        assert _most(figures["clear"]) <= 1, (route, figures)
    assert _most(profile[READ]["principal_statements"]) <= 3, profile[READ]


# ====================================================================================================================
# The guarantees an optimisation of the establishment must not weaken — attacked with plain SQL as the restricted
# runtime role, on the CACHED path (the assertion already verified on the cluster: the path every later transaction
# of a request takes). tests/test_principal_authenticity_postgres.py holds the first-presentation attacks.
# ====================================================================================================================

def _principal(c):
    return c.execute(text("SELECT commerce_principal()")).scalar()


def _businesses(c) -> list:
    return sorted(r[0] for r in c.execute(text("SELECT id FROM businesses")))


def _private_rows(c) -> int:
    return sum(c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in ("businesses", "orders", "receipts"))


def _refused(c, assertion: str, proof: str, reason: str) -> None:
    """``assertion`` presented with ``proof`` in the transaction open on ``c`` (its challenge already taken)."""
    with pytest.raises(DBAPIError) as exc:
        with c.begin_nested():
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": assertion, "aud": AUD, "p": proof})
    assert exc.value.orig.pgcode == "28000" and reason in str(exc.value.orig), str(exc.value.orig)
    assert _principal(c) is None


def _one_connection(iso):
    return create_engine(iso.url(iso.role("commerce_app")), pool_size=1, max_overflow=0)


def _cached(iso, c, who: str, **mint) -> str:
    """An assertion for ``who`` whose verification is COMMITTED in the cache (every later presentation is a hit)."""
    token = _assertion(iso, who, **mint)
    with c.begin():
        A.establish(c, token, AUD)
        assert _principal(c) == who
    return token


def test_h17_a2_a_cached_assertion_binds_only_with_a_fresh_proof_of_itself_for_this_transaction(iso):
    """Both assertions are cached; the attacker holds both texts and every proof ever sent (pg_stat_activity, a
    statement log) but not the presenter's private key."""
    eng, other = _one_connection(iso), _one_connection(iso)
    try:
        with eng.connect() as c, other.connect() as o:
            alice, bob = _cached(iso, c, ALICE), _cached(iso, c, BOB)
            with c.begin():
                challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
                old_proof = A.process_presenter().proof(challenge, alice)
                c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": alice, "aud": AUD, "p": old_proof})
                assert _principal(c) == ALICE
            with c.begin():
                challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
                proof_alice = A.process_presenter().proof(challenge, alice)
                _refused(c, bob, proof_alice, "proof of possession")             # a proof of ANOTHER cached assertion
                _refused(c, alice, old_proof, "proof of possession")             # the proof of an earlier transaction
                _refused(c, alice, A.Presenter().proof(challenge, alice), "proof of possession")   # another key
                _refused(c, alice, "AAAA", "proof of possession")
                assert _private_rows(c) == 0
                with o.begin():                                                  # this transaction's proof, elsewhere
                    o.execute(text("SELECT pe_auth.challenge()"))
                    _refused(o, alice, proof_alice, "proof of possession")
                    assert _private_rows(o) == 0
                c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": alice, "aud": AUD, "p": proof_alice})
                assert _principal(c) == ALICE and _businesses(c) == ["biz-A"]    # and the legitimate one binds
            with c.begin():                                                      # a cached assertion without a proof
                with pytest.raises(DBAPIError) as exc:                           # of this transaction: nothing
                    with c.begin_nested():
                        c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"),
                                  {"a": alice, "aud": AUD, "p": proof_alice})
                assert "no challenge" in str(exc.value.orig) and _principal(c) is None
    finally:
        eng.dispose()
        other.dispose()


def test_h17_a3_two_principals_interleaved_on_one_connection_never_see_each_other(iso):
    """One backend, two cached assertions, 240 transactions: Alice, Bob, nobody, in turn; a third of them rolled
    back; a transaction that established nothing has no principal, whatever the one before it did."""
    eng = _one_connection(iso)
    try:
        with eng.connect() as c:
            tokens = {ALICE: _cached(iso, c, ALICE), BOB: _cached(iso, c, BOB)}
            mine = {ALICE: ["biz-A"], BOB: ["biz-B"], None: []}
            pid = c.connection.dbapi_connection.get_backend_pid()
            for i in range(240):
                who = (ALICE, BOB, None)[i % 3]
                tx = c.begin()
                if who is not None:
                    A.establish(c, tokens[who], AUD)
                assert (_principal(c), _businesses(c)) == (who, mine[who]), i
                (tx.rollback if i % 4 == 0 else tx.commit)()
            assert c.connection.dbapi_connection.get_backend_pid() == pid
            with c.begin():                                   # inside ONE transaction: the latest establishment only
                A.establish(c, tokens[ALICE], AUD)
                A.establish(c, tokens[BOB], AUD)
                assert (_principal(c), _businesses(c)) == (BOB, ["biz-B"])
                c.execute(text("SELECT pe_auth.clear()"))
                assert (_principal(c), _businesses(c)) == (None, [])
    finally:
        eng.dispose()


def test_h17_a4_session_resets_and_role_changes_make_no_principal_and_keep_none(iso):
    """What the runtime credential can type between two transactions of a warm connection — RESET ALL, DISCARD ALL,
    RESET / SET ROLE, RESET / SET SESSION AUTHORIZATION — neither carries the last principal over nor makes one;
    the legitimate presentation works afterwards; inside a bound transaction none of them changes whose it is."""
    eng = _one_connection(iso)
    try:
        with eng.connect() as c:
            token = _cached(iso, c, ALICE)
            raw = c.connection.dbapi_connection
            for statement in ("RESET ALL", "DISCARD ALL", "RESET ROLE", "RESET SESSION AUTHORIZATION",
                              "SET SESSION AUTHORIZATION DEFAULT", "DISCARD PLANS", "DISCARD SEQUENCES",
                              "DISCARD TEMP", "SET ROLE NONE"):
                with c.begin():
                    A.establish(c, token, AUD)
                    assert _principal(c) == ALICE
                raw.autocommit = True                         # (DISCARD ALL runs outside a transaction block only)
                cur = raw.cursor()
                cur.execute(statement)
                cur.close()
                raw.autocommit = False
                with c.begin():
                    assert _principal(c) is None and _private_rows(c) == 0, statement
                with c.begin():                               # and the legitimate presenter is not locked out
                    A.establish(c, token, AUD)
                    assert (_principal(c), _businesses(c)) == (ALICE, ["biz-A"]), statement
            # becoming another role: refused for the runtime credential, in or out of a bound transaction
            for target in (iso.model.verifier, iso.model.owner, iso.model.migrator, iso.role("commerce_staff"),
                           iso.model.backup):
                for statement in (f'SET ROLE "{target}"', f'SET SESSION AUTHORIZATION "{target}"',
                                  f'SET LOCAL ROLE "{target}"'):
                    with c.begin():
                        with pytest.raises(DBAPIError) as exc:
                            with c.begin_nested():
                                c.exec_driver_sql(statement)
                        assert exc.value.orig.pgcode == "42501", (statement, str(exc.value.orig))
                        assert _principal(c) is None and _private_rows(c) == 0, statement
                    with c.begin():
                        A.establish(c, token, AUD)
                        with pytest.raises(DBAPIError):
                            with c.begin_nested():
                                c.exec_driver_sql(statement)
                        assert (_principal(c), _businesses(c)) == (ALICE, ["biz-A"]), statement
            with c.begin():                                   # settings are not the principal: a reset changes nothing
                A.establish(c, token, AUD)
                for statement in ("RESET ALL", "RESET ROLE", "RESET SESSION AUTHORIZATION", "DISCARD PLANS",
                                  "SELECT set_config('pe.principal', 'bob', true)"):
                    c.exec_driver_sql(statement)
                    assert (_principal(c), _businesses(c)) == (ALICE, ["biz-A"]), statement
            with c.begin():
                assert _principal(c) is None
    finally:
        eng.dispose()


def test_h17_a5_an_assertion_that_expires_on_a_warm_connection_stops_and_is_not_bound_again(iso):
    eng = _one_connection(iso)
    try:
        with eng.connect() as c:
            token = _cached(iso, c, ALICE, lifetime_s=6)
            expires = A.describe(token)["claims"]["exp"]
            with c.begin():
                A.establish(c, token, AUD)                    # a hit, still in force
                assert (_principal(c), _businesses(c)) == (ALICE, ["biz-A"])
                time.sleep(max(0.0, expires - time.time()) + 0.3)
                assert (_principal(c), _businesses(c)) == (None, [])           # the next statement of the SAME
            with c.begin():                                                    # transaction: expired
                challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
                _refused(c, token, A.process_presenter().proof(challenge, token), "expired")
                assert _private_rows(c) == 0
    finally:
        eng.dispose()


def test_h17_a6_a_binding_left_under_a_backend_pid_is_never_read_by_the_next_backend_of_that_pid(iso):
    """A backend that ends leaves its last binding row behind (the table is keyed by pid); the operating system may
    give that pid to a later backend. Simulated with the superuser's rights: Alice's binding, left by a backend that
    is gone, is moved under the pid of a NEW backend — which reads nothing from it, before and after it has a
    transaction id of its own, and still establishes its own principal."""
    old, new = _one_connection(iso), _one_connection(iso)
    try:
        with old.connect() as c:
            _cached(iso, c, ALICE)
            old_pid = c.connection.dbapi_connection.get_backend_pid()
        old.dispose()
        with new.connect() as c:
            pid = c.connection.dbapi_connection.get_backend_pid()
            with iso.engine(None).begin() as su:
                su.execute(text("DELETE FROM pe_auth.binding WHERE backend_pid = :n"), {"n": pid})
                moved = su.execute(text("UPDATE pe_auth.binding SET backend_pid = :n WHERE backend_pid = :o"),
                                   {"n": pid, "o": old_pid}).rowcount
                assert moved == 1
                assert su.execute(text("SELECT claims ->> 'sub' FROM pe_auth.binding WHERE backend_pid = :n"),
                                  {"n": pid}).scalar() == ALICE
            with c.begin():
                assert _principal(c) is None and _private_rows(c) == 0
                c.execute(text("SELECT pe_auth.challenge()"))                  # now this transaction has an id
                assert _principal(c) is None and _private_rows(c) == 0
            with c.begin():
                A.establish(c, _assertion(iso, BOB), AUD)
                assert (_principal(c), _businesses(c)) == (BOB, ["biz-B"])
    finally:
        new.dispose()


def test_h17_a7_the_runtime_credential_cannot_read_or_write_what_the_establishment_keeps(iso):
    """The cache and the binding are the verifier's alone: the runtime role can neither read a cached assertion's
    presenter key or a binding, nor plant a row that would make the next establishment cheaper for it."""
    with iso.engine("commerce_app").connect() as c:
        for statement in ("SELECT * FROM pe_auth.verified", "SELECT * FROM pe_auth.binding",
                          "SELECT * FROM pe_auth.issuer_key", "DELETE FROM pe_auth.binding",
                          "UPDATE pe_auth.binding SET xact = pg_current_xact_id()",
                          "INSERT INTO pe_auth.verified SELECT * FROM pe_auth.verified",
                          "TRUNCATE pe_auth.verified",
                          "SELECT pe_auth.rs256_valid('a', '\\x00'::bytea, 3, 1, 1, 1)",
                          "SELECT pe_auth.modexp65537(2, 3, 1, 1)"):
            with c.begin():
                with pytest.raises(DBAPIError) as exc:
                    c.exec_driver_sql(statement)
                assert exc.value.orig.pgcode == "42501", (statement, str(exc.value.orig))


# ----------------------------- through the application's own layer (core/tenancy.py) -----------------------------

def _scoped(engine, scope):
    from sqlalchemy.orm import Session
    db = Session(bind=engine, autoflush=False)
    tenancy.bind(db, scope)
    return db


def _context(db) -> tuple:
    return (db.execute(text("SELECT commerce_principal()")).scalar(),
            db.execute(text("SELECT current_setting('pe.view_session', true)")).scalar() or "")


def test_h17_a8_the_context_of_a_transaction_is_exactly_its_scopes_and_ends_with_it(iso):
    """core/tenancy.py on one pooled backend: the principal and the heartbeat session of a transaction are those of
    the scope bound to its session — set at its begin, replaced when the scope changes inside it, gone when it ends
    — and a refused assertion leaves a transaction with neither."""
    eng = _one_connection(iso)
    mint = lambda who: _assertion(iso, who)                   # noqa: E731
    try:
        db = _scoped(eng, tenancy.Scope(principal=ALICE, view_session="sess-alice", assertion=mint(ALICE)))
        assert _context(db) == (ALICE, "sess-alice")
        db.commit()
        assert _context(db) == (ALICE, "sess-alice")          # the next transaction of the session: established again
        previous = tenancy.bind(db, tenancy.Scope(principal=None, view_session="sess-anon"))   # mid-transaction
        assert _context(db) == (None, "sess-anon")
        tenancy.restore(db, previous)
        assert _context(db) == (ALICE, "sess-alice")
        tenancy.bind(db, tenancy.ANONYMOUS)
        assert _context(db) == (None, "")
        db.close()
        with eng.connect() as c:                              # the same backend, no session scope: nothing carried
            with c.begin():
                assert _principal(c) is None
                assert (c.execute(text("SELECT current_setting('pe.view_session', true)")).scalar() or "") == ""
        db = _scoped(eng, tenancy.Scope(principal=BOB, view_session="sess-bob", assertion=mint(BOB)))
        assert _context(db) == (BOB, "sess-bob")
        db.rollback()
        db.close()
        forged = mint(ALICE)[:-6] + "AAAAAA"                  # an altered signature: the database refuses
        db = _scoped(eng, tenancy.Scope(principal=ALICE, view_session="sess-x", assertion=forged))
        with pytest.raises(DBAPIError) as exc:
            db.execute(text("SELECT 1"))
        assert exc.value.orig.pgcode == "28000"
        db.rollback()
        db.close()
        with eng.connect() as c:
            with c.begin():
                assert _principal(c) is None
                assert (c.execute(text("SELECT current_setting('pe.view_session', true)")).scalar() or "") == ""
    finally:
        eng.dispose()
