"""What establishing the database principal costs, per transaction (Commerce hardening pass 2, 2026-12-23).

Record: docs/commerce/concurrency-and-load.md §6. Mechanism measured: ops/db/assertions.py (pe_auth.challenge(), the
presenter's RSA proof of possession, pe_auth.establish()), as commerce/core/tenancy.py runs it at every transaction
begin.

DISPOSABLE PostgreSQL only: a throwaway cluster of its own (db_readiness_bench.Cluster, removed afterwards), or — with
--admin-url — a NEW database on a disposable cluster somebody else started (ci/lib.sh pe_start_pg); the database and its
prefixed roles are dropped afterwards. Never a standing database. Run under the shared lock:

    flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" env PYTHONPATH=<directory that contains PE> \\
        .ci-work/venvs/commerce/bin/python dev/bench/db_principal_cost.py --out <result.json> [--runs 2000]

What it reports (milliseconds; p50 / p95 / mean over --runs, ONE connection, after --warm warm-up runs):

  round_trip          SELECT 1 on the runtime connection (the floor of any statement here)
  challenge           SELECT pe_auth.challenge() (assigns the transaction id)
  client_sign         Presenter.proof(): the RSA-2048 PKCS #1 v1.5 signature made by the presenting process
  establish_miss      SELECT pe_auth.establish(...) for an assertion this backend has not seen: the issuer's signature
                      AND the proof are verified (two RS256 verifications in PL/pgSQL), the cache row and the binding
                      are written
  establish_hit       the same for an assertion already verified on this backend: the proof only, and the binding
  context_set         SELECT set_config('pe.view_session', '', true) — the third statement of every transaction begin
  begin_hit           everything a transaction begin costs for a cached assertion, as the application runs it:
                      challenge + sign + establish + the heartbeat setting (statements: see "statements_per_begin")
  begin_miss          the same for a new assertion (without minting it: the session authority's cost, not Commerce's)
  txn_empty           BEGIN … ROLLBACK with one SELECT 1 and no principal (what a transaction costs anyway)
  server.*            inside the server, clock_timestamp() around a PL/pgSQL loop (no round trip, no planner):
                      rs256_valid (one whole verification), modexp65537 (its modular exponentiation alone), os2ip of a
                      256-octet value, b64url_decode of a signature — to split establish_hit into "RSA" and "the rest";
                      modexp65537_by_mod: the same exponentiation reduced with mod() instead of Barrett (not installed)

The 1-minute load average is recorded before and after: on a shared host the tails are the host's, not the code's.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

_HERE = Path(__file__).resolve().parent


def _stats(samples: list[float]) -> dict:
    xs = sorted(samples)

    def pct(p):
        return xs[max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))]

    return {"n": len(xs), "p50": round(pct(50), 4), "p95": round(pct(95), 4), "p99": round(pct(99), 4),
            "mean": round(statistics.fmean(xs), 4), "min": round(xs[0], 4)}


def _loadavg() -> str:
    try:
        return Path("/proc/loadavg").read_text().strip()
    except OSError:
        return "unavailable"


def _timed(fn, warm: int, runs: int) -> dict:
    for _ in range(warm):
        fn()
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t) * 1000)
    return _stats(out)


class Statements:
    """Counts the statements sent on an engine (the round trips of a transaction begin)."""

    def __init__(self, engine):
        from sqlalchemy import event
        self.n = 0
        event.listen(engine, "before_cursor_execute", self._on)

    def _on(self, *_):
        self.n += 1


def measure(admin_url: str, runs: int, warm: int) -> dict:
    from PE.ops.db import assertions as A
    from PE.ops.db import privileges as P

    tag = uuid.uuid4().hex[:8]
    name = f"principal_cost_{tag}"
    model = P.COMMERCE.with_prefix(f"pc{tag}_")
    base = make_url(admin_url)
    auto = create_engine(base, isolation_level="AUTOCOMMIT")
    with auto.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    admin = create_engine(base.set(database=name))
    app_role = model.owner[: -len(P.COMMERCE.owner)] + "commerce_app"
    result: dict = {"loadavg_before": _loadavg(), "runs": runs, "warm": warm}
    try:
        signer, public_pem = A.generate_signer(f"authority-{tag}", A.ISSUER_AUTHORITY)
        with admin.begin() as c:
            P.provision(c, model, log=lambda *_: None)
            A.register_key(c, kid=signer.kid, issuer=A.ISSUER_AUTHORITY, audience=A.AUD_COMMERCE,
                           public_pem=public_pem, purposes=["tenant"], presenters=[app_role], max_lifetime_s=300)
            result["server_version"] = c.execute(text("SHOW server_version")).scalar()
            result["fsync"] = c.execute(text("SHOW fsync")).scalar()
            result["pe_auth_version"] = A.installed_version(c)
            result["pgcrypto_available"] = c.execute(text(
                "SELECT default_version FROM pg_available_extensions WHERE name = 'pgcrypto'")).scalar()
        presenter = A.process_presenter()                # the key core/tenancy.py proves possession of
        mint = lambda: signer.mint(audience=A.AUD_COMMERCE, purpose="tenant",          # noqa: E731
                                   subject=str(uuid.uuid4()), cnf=presenter.jwk(), lifetime_s=300)
        eng = create_engine(base.set(database=name, username=app_role, password=None), pool_size=1, max_overflow=0)
        counter = Statements(eng)
        with eng.connect() as conn:
            dbapi = conn.connection.dbapi_connection
            cur = dbapi.cursor()
            dbapi.rollback()

            def sql(statement, params=None):
                cur.execute(statement, params)
                return cur.fetchone()[0]

            # ---- the parts, each timed alone (DB-API level: no SQLAlchemy statement construction in the numbers) ----
            result["round_trip"] = _timed(lambda: sql("SELECT 1"), warm, runs)
            dbapi.rollback()

            def challenge():
                sql("SELECT pe_auth.challenge()")
                dbapi.rollback()
            result["challenge"] = _timed(challenge, warm, runs)

            fixed = mint()
            result["client_sign"] = _timed(lambda: presenter.proof("12345.67890", fixed), warm, runs)
            result["issuer_mint"] = _timed(mint, min(warm, 20), min(runs, 200))

            def establish_only(assertion_of):
                samples = []
                for i in range(warm + runs):
                    a = assertion_of()
                    ch = sql("SELECT pe_auth.challenge()")
                    proof = presenter.proof(ch, a)
                    t = time.perf_counter()
                    sql("SELECT pe_auth.establish(%s, %s, %s)", (a, A.AUD_COMMERCE, proof))
                    if i >= warm:
                        samples.append((time.perf_counter() - t) * 1000)
                    dbapi.rollback()
                return _stats(samples)

            # a HIT needs the verification COMMITTED (pe_auth.verified is read by digest; a rolled-back row is gone)
            sql("SELECT pe_auth.establish(%s, %s, %s)",
                (fixed, A.AUD_COMMERCE, presenter.proof(sql("SELECT pe_auth.challenge()"), fixed)))
            dbapi.commit()
            result["establish_hit"] = establish_only(lambda: fixed)
            result["establish_miss"] = establish_only(mint)

            def context_set():
                sql("SELECT set_config('pe.view_session', '', true)")
                dbapi.rollback()
            result["context_set"] = _timed(context_set, warm, runs)

            def txn_empty():
                sql("SELECT 1")
                dbapi.rollback()
            result["txn_empty"] = _timed(txn_empty, warm, runs)
            cur.close()

            # ---- a whole transaction begin, exactly as commerce/core/tenancy.py runs it -----------------------------
            import os

            from sqlalchemy.orm import Session

            # (the Commerce settings need a database URL to be importable; nothing connects to it)
            os.environ.setdefault("DATABASE_URL", "sqlite://")
            os.environ.setdefault("COMMERCE_ENV", "development")
            os.environ.setdefault("SESSION_AUTHORITY_MODE", "disabled")
            from PE.commerce.core import tenancy

            def begin(assertion_of):
                samples, statements = [], []
                for i in range(warm + runs):
                    scope = tenancy.Scope(principal="bench-user", assertion=assertion_of())
                    s = Session(bind=conn, autoflush=False)
                    s.info["pe_scope"] = scope
                    before = counter.n
                    t = time.perf_counter()
                    s.connection()                       # after_begin: the context of this transaction
                    if i >= warm:
                        samples.append((time.perf_counter() - t) * 1000)
                        statements.append(counter.n - before)
                    s.rollback()
                    s.close()
                    conn.rollback()
                return _stats(samples), sorted(set(statements))

            result["begin_hit"], result["statements_per_begin"] = begin(lambda: fixed)
            result["begin_miss"], _ = begin(mint)
        eng.dispose()

        # ---- inside the server: the RS256 verification on its own ---------------------------------------------------
        parts = fixed.split(".")
        with admin.begin() as c:
            c.execute(text("""
DO $bench$
DECLARE k pe_auth.issuer_key%ROWTYPE; v_si text := :si; v_sig bytea; v_s numeric; ok boolean; x numeric; b bytea;
        t0 timestamptz; n integer := :n; i integer; j integer; y numeric; r jsonb := '{}'::jsonb;
BEGIN
    SELECT * INTO k FROM pe_auth.issuer_key WHERE kid = :kid;
    v_sig := pe_auth.b64url_decode(:sig);
    v_s := pe_auth.os2ip(v_sig);
    FOR i IN 1 .. 50 LOOP ok := pe_auth.rs256_valid(v_si, v_sig, k.modulus, k.barrett_mu, k.modulus_digits, k.modulus_bytes); END LOOP;
    IF NOT ok THEN RAISE EXCEPTION 'bench: the signature must verify'; END IF;
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP ok := pe_auth.rs256_valid(v_si, v_sig, k.modulus, k.barrett_mu, k.modulus_digits, k.modulus_bytes); END LOOP;
    r := r || jsonb_build_object('rs256_valid', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP x := pe_auth.modexp65537(v_s, k.modulus, k.barrett_mu, k.modulus_digits); END LOOP;
    r := r || jsonb_build_object('modexp65537', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    -- the alternative reduction, for the record: mod() (one division and one multiplication in C) instead of Barrett
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP
        y := v_s;
        FOR j IN 1 .. 16 LOOP y := mod(y * y, k.modulus); END LOOP;
        y := mod(y * v_s, k.modulus);
    END LOOP;
    IF y <> x THEN RAISE EXCEPTION 'bench: the two reductions disagree'; END IF;
    r := r || jsonb_build_object('modexp65537_by_mod', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP x := pe_auth.os2ip(v_sig); END LOOP;
    r := r || jsonb_build_object('os2ip', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP b := pe_auth.b64url_decode(:sig); END LOOP;
    r := r || jsonb_build_object('b64url_decode', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    t0 := clock_timestamp();
    FOR i IN 1 .. n LOOP b := sha256(convert_to(v_si || i::text, 'UTF8')); END LOOP;
    r := r || jsonb_build_object('sha256', extract(epoch FROM clock_timestamp() - t0) * 1000 / n);
    PERFORM set_config('bench.out', r::text, false);
END $bench$"""), {"si": parts[0] + "." + parts[1], "sig": parts[2], "kid": signer.kid, "n": runs})
            result["server"] = {k: round(float(v), 4) for k, v in
                                json.loads(c.execute(text("SELECT current_setting('bench.out')")).scalar()).items()}
    finally:
        admin.dispose()
        with auto.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            for role in reversed(model.all_roles):
                c.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        auto.dispose()
    result["loadavg_after"] = _loadavg()
    hit = result["establish_hit"]["p50"]
    result["derived"] = {
        "hit_rsa_share_of_establish": round(result["server"]["rs256_valid"] / hit, 3) if hit else None,
        "begin_hit_p50_minus_parts": round(result["begin_hit"]["p50"] - (
            result["challenge"]["p50"] + result["client_sign"]["p50"] + hit + result["context_set"]["p50"]), 4),
    }
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--admin-url", help="superuser URL of a DISPOSABLE cluster (default: start a throwaway cluster)")
    ap.add_argument("--pg-bin", help="PostgreSQL bin directory for the throwaway cluster")
    ap.add_argument("--runs", type=int, default=2000)
    ap.add_argument("--warm", type=int, default=100)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    cluster = None
    if args.admin_url:
        url = args.admin_url
        if make_url(url).port == 5433:
            print("refused: 5433 is the standing cluster", file=sys.stderr)
            return 2
    else:
        spec = importlib.util.spec_from_file_location("db_readiness_bench", _HERE / "db_readiness_bench.py")
        rb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rb)
        # as ci/lib.sh pe_pg_setup: the newest server that has PostGIS (the Commerce role model creates it)
        pg_bin = Path(args.pg_bin) if args.pg_bin else next(
            b for b in sorted(Path("/usr/lib/postgresql").glob("*/bin"), key=lambda b: -int(b.parent.name))
            if Path(f"/usr/share/postgresql/{b.parent.name}/extension/postgis.control").exists())
        cluster = rb.Cluster(pg_bin).start()
        url = cluster.url()
    try:
        result = measure(url, args.runs, args.warm)
    finally:
        if cluster is not None:
            cluster.stop()
    result["database_class"] = "DISPOSABLE (throwaway cluster)" if cluster is not None else \
        "DISPOSABLE (a new database on the cluster of --admin-url; dropped)"
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
