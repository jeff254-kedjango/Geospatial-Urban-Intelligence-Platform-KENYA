#!/usr/bin/env python3
"""ONE shop under load through the real HTTP API (hardening round 2026-12-22, H16) — throughput, latency, database
behaviour, and — after the run — every invariant, exactly.

Started by dev/bench/commerce-shop-load.sh, which makes the DISPOSABLE PostgreSQL (+ PostGIS) cluster and Redis
(ci/lib.sh), provisions the production role model, installs the schema with the migration credential and registers a
throwaway authority key — then runs this file, which:

  1. starts the real application (dev/bench/commerce_load_app.py) under uvicorn with ``--workers`` PROCESSES on the
     restricted runtime role ``commerce_app`` (row-level security, verify-only start-up), each worker with its own
     connection pool and its own in-process state;
  2. seeds one business / one shop through the API as the persons themselves (the Owner, two Managers) with
     ``--items`` published items (and ``--catalogue`` extra ones for the scale measurement);
  3. runs ``--customers`` customer threads (browse → basket → checkout with an Idempotency-Key, some retried at once
     under the same key → read the order → sometimes withdraw it) and ``--staff`` staff threads (list the shop's
     orders → accept → prepare → ready → collect; some cancelled; stock received) plus readers, for ``--seconds``;
  4. samples the database every second (connections of the runtime role by state against the pools, lock waits,
     deadlocks, dead tuples of the hot tables) and the resident memory of every worker;
  5. stops the load and CHECKS, with the cluster superuser's rights (the truth, whatever a row policy shows): stock + sold − returned = initial + received for every
     unit; the ledger continues and ends at the balance (services/inventory.py ``reconcile``); one order per checked-
     out basket and per first-answer checkout; every history gap-free; order totals = their lines; no financial
     record, receipt or outbox row was created by this (un-paid) activity; nothing answered 5xx.

Everything is SYNTHETIC development data in a disposable database. Prints a summary and writes ``--out`` (JSON).
Exit status: 0 when every invariant holds and no request answered 5xx (503 ``overloaded`` — admission control — is
counted and reported separately), 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import signal
import statistics
import subprocess  # nosec B404 — fixed argv, this harness's own server
import sys
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
import jwt
from sqlalchemy import create_engine, text

API = "/api/v1"
CLIENT_TIMEOUT_S = 60.0
HERE = Path(__file__).resolve().parent


def pct(values: list, p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = min(len(values) - 1, max(0, int(round(p / 100.0 * (len(values) - 1)))))
    return round(values[k] * 1000.0, 1)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.lat: dict[str, list] = defaultdict(list)
        self.codes: dict[str, dict] = defaultdict(lambda: defaultdict(int))
        self.errors: dict[str, int] = defaultdict(int)
        self.samples: list[str] = []
        self.server: dict[str, dict] = defaultdict(lambda: defaultdict(float))

    def add(self, route: str, seconds: float, status: int, body: str = "", timing: Optional[dict] = None) -> None:
        with self.lock:
            self.lat[route].append(seconds)
            self.codes[route][status] += 1
            if timing:                                    # the server's own account (dev/bench/pe_bench_timing.py)
                t = self.server[route]
                t["n"] += 1
                for k in ("app", "db", "dbq", "pool"):
                    t[k] += float(timing.get(k, 0.0))
            if status >= 500:
                self.errors[f"{status}"] += 1
                if len(self.samples) < 20:
                    self.samples.append(f"{route} {status} {body[:200]}")

    def summary(self, elapsed: float) -> dict:
        routes = {}
        for route, lat in sorted(self.lat.items()):
            routes[route] = {"n": len(lat), "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99),
                             "max_ms": round(max(lat) * 1000.0, 1),
                             "codes": {str(k): v for k, v in sorted(self.codes[route].items())}}
            t = self.server.get(route)
            if t and t["n"]:
                # per request, as the SERVER measured it: time in the application, time inside database statements
                # (lock waits included), how many statements, time waiting for a pooled connection
                routes[route]["server"] = {"app_ms_mean": round(t["app"] / t["n"], 1),
                                           "db_ms_mean": round(t["db"] / t["n"], 1),
                                           "statements_mean": round(t["dbq"] / t["n"], 1),
                                           "pool_wait_ms_mean": round(t["pool"] / t["n"], 2)}
        total = sum(len(v) for v in self.lat.values())
        return {"requests": total, "rps": round(total / max(elapsed, 0.001), 1), "routes": routes,
                "server_errors": dict(self.errors), "error_samples": self.samples}


class Actor:
    """One person: its own HTTP connection pool and bearer token."""

    def __init__(self, base: str, sub: str, key: str, stats: Stats):
        self.sub, self.stats = sub, stats
        self.http = httpx.Client(base_url=base, timeout=CLIENT_TIMEOUT_S)
        self._key, self._token, self._exp = key, None, 0.0

    def head(self) -> dict:
        if time.time() > self._exp - 60:
            exp = datetime.now(timezone.utc) + timedelta(minutes=30)
            self._token = jwt.encode({"sub": self.sub, "role": "user", "scope": "commerce_trade",
                                      "scopes": ["read:feed", "create:trades"], "exp": exp}, self._key,
                                     algorithm="RS256")
            self._exp = exp.timestamp()
        return {"Authorization": f"Bearer {self._token}"}

    def call(self, route: str, method: str, path: str, *, json_body=None, headers=None, params=None):
        t0 = time.monotonic()
        try:
            r = self.http.request(method, path, json=json_body, params=params,
                                  headers={**self.head(), **(headers or {})})
        except httpx.HTTPError as exc:
            self.stats.add(route, time.monotonic() - t0, 599, type(exc).__name__)      # 599: no answer (client side)
            return None
        self.stats.add(route, time.monotonic() - t0, r.status_code, r.text if r.status_code >= 500 else "",
                       server_timing(r.headers.get("server-timing")))
        return r


def server_timing(value: Optional[str]) -> dict:
    """``Server-Timing`` of dev/bench/pe_bench_timing.py → {app, db, pool (ms), dbq (statements)}."""
    out: dict = {}
    for part in (value or "").split(","):
        bits = [b.strip() for b in part.split(";")]
        for b in bits[1:]:
            k, _, v = b.partition("=")
            try:
                out[bits[0]] = float(v)
            except ValueError:
                pass
    return out


def ok(r, status=200):
    if r is None or r.status_code != status:
        raise RuntimeError(f"seed step failed: {getattr(r, 'status_code', None)} {getattr(r, 'text', '')[:300]}")
    return r.json() if r.content else None


# ----------------------------- the world -----------------------------

def seed(base: str, key: str, stats: Stats, args) -> dict:
    owner, managers = "load-owner", ["load-manager", "load-manager-a"]
    o = Actor(base, owner, key, stats)
    business = ok(o.call("seed", "POST", f"{API}/businesses", json_body={"trading_name": "Load Traders"}), 201)
    shop = ok(o.call("seed", "POST", f"{API}/shops", json_body={
        "name": "Load Branch", "display_name": "Load storefront", "lat": -1.292, "lng": 36.8219,
        "business_id": business["business_id"]}), 201)
    for i, who in enumerate(managers):
        body = {"invitee_user_uuid": who, "role": "manager", **({"shop_id": shop["id"]} if i else {})}
        inv = ok(o.call("seed", "POST", f"{API}/businesses/{business['business_id']}/invitations", json_body=body), 201)
        ok(Actor(base, who, key, stats).call("seed", "POST", f"{API}/me/invitations/{inv['invitation_id']}/accept"), 201)
    m = Actor(base, managers[0], key, stats)
    items = []
    for i in range(args.items + args.catalogue):
        hot = i < args.items
        item = ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/catalogue/items", json_body={
            "title": f"{'Hot' if hot else 'Shelf'} item {i:05d}", "price_cents": 1000 + 50 * (i % 97),
            "stock_qty": args.stock if hot else 3}), 201)
        ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/catalogue/items/{item['id']}/publish"))
        if hot:
            items.append(item["id"])
    # one of the hot items has variants (the aggregate path of services/inventory.py)
    shirt = ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/catalogue/items", json_body={
        "title": "Hot shirt", "price_cents": 90000, "stock_qty": 0}), 201)
    variants = []
    for name in ("S", "M", "L"):
        shirt = ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/catalogue/items/{shirt['id']}/variants",
                          json_body={"name": name, "price_cents": 90000, "stock_qty": args.stock}), 201)
    ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/catalogue/items/{shirt['id']}/publish"))
    variants = [(shirt["id"], v["id"]) for v in shirt["variants"]]
    ok(m.call("seed", "POST", f"{API}/shops/{shop['id']}/offers", json_body={
        "name": "Load offer", "kind": "percent", "percent_off": 10,
        "ends_at": (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()}), 201)
    return {"business_id": business["business_id"], "shop_id": shop["id"], "owner": owner, "staff": [owner] + managers,
            "items": items, "variants": variants}


# ----------------------------- the actors -----------------------------

def customer_loop(i: int, base: str, key: str, world: dict, stats: Stats, stop: threading.Event, tally: dict,
                  seed_no: int) -> None:
    rng = random.Random(seed_no * 1000 + i)
    shop = world["shop_id"]
    units = [(x, None) for x in world["items"]] + world["variants"]
    n = 0
    while not stop.is_set():
        n += 1
        me = Actor(base, f"load-customer-{i}-{n}-{uuid.uuid4().hex[:6]}", key, stats)
        try:
            me.call("GET /shops/{id}/items", "GET", f"{API}/shops/{shop}/items", params={"limit": 20})
            picks = rng.sample(units, rng.choice((1, 2, 3, 3, 5)))
            for listing_id, variant_id in picks:
                me.call("PUT /shops/{id}/basket/items", "PUT", f"{API}/shops/{shop}/basket/items", json_body={
                    "listing_id": listing_id, "variant_id": variant_id, "quantity": 1 + rng.randrange(3)})
            me.call("GET /shops/{id}/basket", "GET", f"{API}/shops/{shop}/basket")
            idem = {"Idempotency-Key": f"load-{uuid.uuid4().hex}"}
            body = {"fulfilment_method": "collection"}
            if rng.random() < 0.15:
                # an impatient client: the same checkout twice at once, one key
                twin = Actor(base, me.sub, key, stats)
                out = [None, None]

                def send(k, who):
                    out[k] = who.call("POST /shops/{id}/basket/checkout", "POST", f"{API}/shops/{shop}/basket/checkout",
                                      json_body=body, headers=idem)
                threads = [threading.Thread(target=send, args=(0, me)), threading.Thread(target=send, args=(1, twin))]
                [t.start() for t in threads]
                [t.join() for t in threads]
                twin.http.close()
                good = [r for r in out if r is not None and r.status_code in (200, 201)]
                with tally["lock"]:
                    tally["double_sent"] += 1
                    if len({r.json()["id"] for r in good}) > 1:
                        tally["double_orders"] += 1
                r = good[0] if good else out[0]
            else:
                r = me.call("POST /shops/{id}/basket/checkout", "POST", f"{API}/shops/{shop}/basket/checkout",
                            json_body=body, headers=idem)
            retries = 0
            while (r is None or r.status_code >= 500) and retries < 6 and not stop.is_set():
                # the outcome is UNKNOWN (no answer, 503): the same action again under the SAME key, as the web
                # client does — it must give the one order, never a second
                retries += 1
                time.sleep(min(2.0, 0.25 * retries))
                r = me.call("POST /shops/{id}/basket/checkout (retry, same key)", "POST",
                            f"{API}/shops/{shop}/basket/checkout", json_body=body, headers=idem)
            if retries:
                with tally["lock"]:
                    tally["checkout_retried"] += 1
            if r is None or r.status_code not in (200, 201):
                with tally["lock"]:
                    if r is None or r.status_code >= 500:
                        tally["checkout_unanswered"] += 1      # the client never learnt the outcome
                    else:
                        tally["checkout_refused"] += 1
                continue
            order = r.json()
            with tally["lock"]:
                tally["orders"].add(order["id"])
                tally["buyers"][order["id"]] = me.sub
            me.call("GET /me/shop-orders/{id}", "GET", f"{API}/me/shop-orders/{order['id']}")
            if rng.random() < 0.10:
                c = me.call("POST /me/shop-orders/{id}/cancel", "POST", f"{API}/me/shop-orders/{order['id']}/cancel",
                            json_body={"reason": "changed my mind"})
                if c is not None and c.status_code == 200:
                    with tally["lock"]:
                        tally["customer_cancelled"] += 1
            me.call("GET /me/shop-orders", "GET", f"{API}/me/shop-orders")
            if rng.random() < 0.2:
                me.call("GET /me/baskets", "GET", f"{API}/me/baskets")
        finally:
            me.http.close()
        if tally["think"]:
            stop.wait(rng.random() * tally["think"])


NEXT = {"placed": "accepted", "accepted": "prepared", "prepared": "ready", "ready": "collected"}


def staff_loop(i: int, base: str, key: str, world: dict, stats: Stats, stop: threading.Event, tally: dict,
               seed_no: int) -> None:
    rng = random.Random(seed_no * 7000 + i)
    shop = world["shop_id"]
    me = Actor(base, world["staff"][i % len(world["staff"])], key, stats)
    while not stop.is_set():
        r = me.call("GET /shops/{id}/shop-orders", "GET", f"{API}/shops/{shop}/shop-orders", params={"limit": 50})
        rows = r.json()["items"] if r is not None and r.status_code == 200 else []
        open_rows = [o for o in rows if o["fulfilment_status"] in NEXT]
        rng.shuffle(open_rows)
        for o in open_rows[:8]:
            if stop.is_set():
                break
            if rng.random() < 0.06:
                c = me.call("POST /shops/{id}/shop-orders/{id}/cancel", "POST",
                            f"{API}/shops/{shop}/shop-orders/{o['id']}/cancel", json_body={"reason": "cannot fulfil"})
                if c is not None and c.status_code == 200:
                    with tally["lock"]:
                        tally["shop_cancelled"] += 1
                continue
            m = me.call("POST /shops/{id}/shop-orders/{id}/fulfilment", "POST",
                        f"{API}/shops/{shop}/shop-orders/{o['id']}/fulfilment",
                        json_body={"to": NEXT[o["fulfilment_status"]]})
            if m is not None and m.status_code == 200:
                with tally["lock"]:
                    tally["moves"] += 1
            elif m is not None and m.status_code == 409:
                with tally["lock"]:
                    tally["move_conflicts"] += 1
        if rng.random() < 0.3:
            me.call("GET /shops/{id}/shop-orders/{id}", "GET",
                    f"{API}/shops/{shop}/shop-orders/{rows[0]['id']}") if rows else None
        if rng.random() < 0.25:
            unit = rng.choice([(x, None) for x in world["items"]] + world["variants"])
            a = me.call("POST /shops/{id}/inventory/adjustments", "POST", f"{API}/shops/{shop}/inventory/adjustments",
                        json_body={"listing_id": unit[0], "variant_id": unit[1], "delta": 5, "reason": "received"},
                        headers={"Idempotency-Key": f"load-adj-{uuid.uuid4().hex}"})
            if a is not None and a.status_code == 201:
                with tally["lock"]:
                    tally["received"][f"{unit[0]}:{unit[1] or ''}"] += 5
        if rng.random() < 0.2:
            me.call("GET /shops/{id}/inventory", "GET", f"{API}/shops/{shop}/inventory", params={"limit": 100})
        if rng.random() < 0.2:
            me.call("GET /shops/{id}/catalogue", "GET", f"{API}/shops/{shop}/catalogue", params={"limit": 50})
        stop.wait(0.05 + rng.random() * 0.2)
    me.http.close()


def reader_loop(i: int, base: str, key: str, world: dict, stats: Stats, stop: threading.Event) -> None:
    rng = random.Random(i)
    me = Actor(base, f"load-reader-{i}", key, stats)
    shop = world["shop_id"]
    while not stop.is_set():
        me.call("GET /shops/{id}/items", "GET", f"{API}/shops/{shop}/items", params={"limit": 20})
        me.call("GET /catalogue/items/{id}", "GET", f"{API}/catalogue/items/{rng.choice(world['items'])}")
        me.call("GET /shops/{id}/profile", "GET", f"{API}/shops/{shop}/profile")
        stop.wait(0.05 + rng.random() * 0.1)
    me.http.close()


# ----------------------------- the database and the workers, sampled -----------------------------

def children(pid: int) -> list[int]:
    out = []
    try:
        for task in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{task}/children") as f:
                for c in f.read().split():
                    out.append(int(c))
                    out += children(int(c))
    except OSError:
        pass
    return out


def rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


def cpu_seconds(pid: int) -> float:
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return 0.0


def sampler(admin, server_pid: int, stop: threading.Event, series: list, every: float) -> None:
    t0 = time.monotonic()
    while not stop.wait(every):
        row = {"t": round(time.monotonic() - t0, 1)}
        try:
            with admin.connect() as c:
                acts = c.execute(text(
                    "SELECT usename, state, count(*), count(*) FILTER (WHERE wait_event_type = 'Lock') "
                    "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() "
                    "GROUP BY 1, 2")).all()
                row["connections"] = {f"{u}:{s}": int(n) for u, s, n, _w in acts}
                row["app_connections"] = sum(int(n) for u, _s, n, _w in acts if u == "commerce_app")
                row["sweeper_connections"] = sum(int(n) for u, _s, n, _w in acts if u == "commerce_sweeper")
                row["idle_in_transaction"] = sum(int(n) for _u, s, n, _w in acts if s == "idle in transaction")
                row["lock_waiters"] = sum(int(w) for *_x, w in acts)
                row["deadlocks"] = int(c.execute(text(
                    "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()")).scalar() or 0)
                row["oldest_xact_s"] = float(c.execute(text(
                    "SELECT coalesce(max(extract(epoch FROM now() - xact_start)), 0) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid() AND xact_start IS NOT NULL"))
                    .scalar() or 0)
                row["tables"] = {r[0]: {"live": int(r[1]), "dead": int(r[2]), "bytes": int(r[3])} for r in c.execute(text(
                    "SELECT relname, n_live_tup, n_dead_tup, pg_total_relation_size(relid) FROM pg_stat_user_tables "
                    "WHERE relname IN ('listings', 'listing_variants', 'shop_orders', 'baskets', 'basket_lines', "
                    "'inventory_ledger', 'idempotency_keys', 'shop_order_events', 'shop_order_notices')"))}
        except Exception as exc:  # noqa: BLE001 - a sample is best effort
            row["error"] = type(exc).__name__
        workers = children(server_pid)
        row["worker_rss_kb"] = {str(p): rss_kb(p) for p in workers if rss_kb(p)}
        row["worker_cpu_s"] = round(sum(cpu_seconds(p) for p in workers), 2)
        try:
            with open("/proc/loadavg") as f:
                row["loadavg_1m"] = float(f.read().split()[0])
        except OSError:
            pass
        series.append(row)


# ----------------------------- the invariants -----------------------------

def check(admin, world: dict, tally: dict, args) -> list[str]:
    problems: list[str] = []
    shop = world["shop_id"]
    with admin.connect() as c:

        def scalar(sql, **p):
            return c.execute(text(sql), p).scalar()

        # 1. stock: initial + received − sold (orders not cancelled) = the balance, per unit
        units = [(x, None) for x in world["items"]] + world["variants"]
        for listing_id, variant_id in units:
            k = f"{listing_id}:{variant_id or ''}"
            sold = scalar("SELECT coalesce(sum(l.quantity), 0) FROM shop_order_lines l JOIN shop_orders o ON o.id = "
                          "l.order_id WHERE l.listing_id = :i AND l.variant_id IS NOT DISTINCT FROM :v "
                          "AND o.fulfilment_status <> 'cancelled'", i=listing_id, v=variant_id)
            balance = scalar("SELECT stock_qty FROM listing_variants WHERE id = :v", v=variant_id) if variant_id \
                else scalar("SELECT stock_qty FROM listings WHERE id = :i", i=listing_id)
            want = args.stock + tally["received"][k] - int(sold)
            if int(balance) != want:
                problems.append(f"stock of {k}: {balance}, expected {want} (initial {args.stock} + received "
                                f"{tally['received'][k]} − sold {sold})")
        if scalar("SELECT count(*) FROM listings WHERE stock_qty < 0") or scalar(
                "SELECT count(*) FROM listing_variants WHERE stock_qty < 0"):
            problems.append("a negative stock exists")
        drift = scalar("SELECT count(*) FROM listings l WHERE l.has_variants AND l.stock_qty <> (SELECT coalesce("
                       "sum(v.stock_qty), 0) FROM listing_variants v WHERE v.listing_id = l.id)")
        if drift:
            problems.append(f"{drift} item(s) show a stock their variants do not hold")
        # 2. the ledger (every unit: continuous, ends at the balance)
        from sqlalchemy.orm import Session

        from PE.commerce.services import inventory
        with Session(bind=c) as db:
            problems += [f"ledger: {p}" for p in inventory.reconcile(db, shop)[:10]]
        # 3. orders: one per checked-out basket; every order the clients were told of exists, and no other
        n_orders = scalar("SELECT count(*) FROM shop_orders WHERE shop_id = :s", s=shop)
        known = {r[0] for r in c.execute(text("SELECT id FROM shop_orders WHERE shop_id = :s"), {"s": shop})}
        missing = [o for o in tally["orders"] if o not in known]
        if missing:
            problems.append(f"{len(missing)} order(s) were answered to a client and do not exist")
        # an order nobody was told of can only be one whose every answer was lost (no answer within the client's
        # time-out, 6 retries under the same key included) — never more than those
        if n_orders - len(tally["orders"]) > tally["checkout_unanswered"] or n_orders < len(tally["orders"]):
            problems.append(f"{n_orders} orders in the database, {len(tally['orders'])} distinct orders answered, "
                            f"{tally['checkout_unanswered']} checkout(s) never answered")
        if tally["double_orders"]:
            problems.append(f"{tally['double_orders']} same-key double checkouts were answered with two orders")
        for name, sql in (
            ("baskets checked out without their order",
             "SELECT count(*) FROM baskets b WHERE b.status = 'checked_out' AND NOT EXISTS (SELECT 1 FROM shop_orders "
             "o WHERE o.basket_id = b.id AND o.id = b.shop_order_id)"),
            ("orders whose basket is not checked out",
             "SELECT count(*) FROM shop_orders o JOIN baskets b ON b.id = o.basket_id WHERE b.status <> 'checked_out'"),
            ("orders whose total is not the sum of their lines",
             "SELECT count(*) FROM shop_orders o WHERE o.total_cents <> (SELECT sum(l.line_total_cents) FROM "
             "shop_order_lines l WHERE l.order_id = o.id) OR o.line_count <> (SELECT count(*) FROM shop_order_lines l "
             "WHERE l.order_id = o.id)"),
            ("orders whose history has a gap or a duplicate",
             "SELECT count(*) FROM (SELECT order_id FROM shop_order_events GROUP BY order_id HAVING count(*) <> "
             "max(seq) + 1 OR min(seq) <> 0) x"),
            ("orders whose last history state is not their state",
             "SELECT count(*) FROM shop_orders o WHERE o.fulfilment_status <> (SELECT e.to_status FROM "
             "shop_order_events e WHERE e.order_id = o.id AND e.to_status IS NOT NULL ORDER BY e.seq DESC LIMIT 1)"),
            ("cancelled orders whose stock was not returned exactly once per line",
             "SELECT count(*) FROM shop_orders o WHERE o.fulfilment_status = 'cancelled' AND (SELECT count(*) FROM "
             "inventory_ledger g WHERE g.reference_type = 'shop_order' AND g.reference_id = o.id AND g.reason = "
             "'order_cancelled') <> o.line_count"),
            ("orders not cancelled with a stock return",
             "SELECT count(*) FROM shop_orders o WHERE o.fulfilment_status <> 'cancelled' AND EXISTS (SELECT 1 FROM "
             "inventory_ledger g WHERE g.reference_type = 'shop_order' AND g.reference_id = o.id AND g.reason = "
             "'order_cancelled')"),
            ("orders whose sale rows are not one per line",
             "SELECT count(*) FROM shop_orders o WHERE (SELECT count(*) FROM inventory_ledger g WHERE "
             "g.reference_type = 'shop_order' AND g.reference_id = o.id AND g.reason = 'sale') <> o.line_count"),
            ("financial records", "SELECT count(*) FROM financial_records"),
            ("shop receipts", "SELECT count(*) FROM shop_receipts"),
            ("receipt outbox rows", "SELECT count(*) FROM receipt_outbox"),
            ("legacy receipts", "SELECT count(*) FROM receipts"),
        ):
            n = scalar(sql)
            if n:
                problems.append(f"{n} {name}")
        # 4. the principal of every pooled connection was the request's own (no context carried between requests):
        #    each order belongs to the person it was answered to, and its sale rows are in that person's name
        owners = dict(c.execute(text("SELECT id, buyer_uuid FROM shop_orders WHERE shop_id = :s"), {"s": shop}).all())
        wrong = [o for o, who in tally["buyers"].items() if owners.get(o) != who]
        if wrong:
            problems.append(f"{len(wrong)} order(s) belong to another person than the one they were answered to")
        n = scalar("SELECT count(*) FROM inventory_ledger g JOIN shop_orders o ON o.id = g.reference_id WHERE "
                   "g.reference_type = 'shop_order' AND g.reason = 'sale' AND g.actor_user_uuid <> o.buyer_uuid")
        if n:
            problems.append(f"{n} sale row(s) written in another person's name than the order's buyer")
        n = scalar("SELECT count(*) FROM baskets b JOIN shop_orders o ON o.basket_id = b.id WHERE b.customer_uuid <> "
                   "o.buyer_uuid")
        if n:
            problems.append(f"{n} order(s) made from another person's basket")
        idem = scalar("SELECT count(*) FROM idempotency_keys WHERE scope LIKE 'shop-order:%'")
        if idem != n_orders:
            problems.append(f"{idem} checkout idempotency rows for {n_orders} orders")
    return problems


def scale_probe(base: str, key: str, world: dict, stats: Stats, admin) -> dict:
    """Query count and latency of the list screens at this data size (pg_stat_statements is not assumed: the count is
    the difference of the runtime role's statements through pg_stat_database xact/tup is too coarse — so the harness
    asks the server for its own count: the request log is not parsed either; it times the calls and reports rows)."""
    out = {}
    m = Actor(base, world["staff"][1], key, stats)
    c = Actor(base, "load-probe-customer", key, stats)
    shop = world["shop_id"]
    for name, who, path, params in (
        ("seller order list (50)", m, f"{API}/shops/{shop}/shop-orders", {"limit": 50}),
        ("seller order list (100)", m, f"{API}/shops/{shop}/shop-orders", {"limit": 100}),
        ("seller catalogue (100)", m, f"{API}/shops/{shop}/catalogue", {"limit": 100}),
        ("seller inventory (200)", m, f"{API}/shops/{shop}/inventory", {"limit": 200}),
        ("public items (100)", c, f"{API}/shops/{shop}/items", {"limit": 100}),
    ):
        lat = []
        rows = None
        for _ in range(15):
            t0 = time.monotonic()
            r = who.http.get(path, params=params, headers=who.head())
            lat.append(time.monotonic() - t0)
            rows = len(r.json().get("items", [])) if r.status_code == 200 else f"HTTP {r.status_code}"
        out[name] = {"rows": rows, "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95)}
    # a basket with 50 lines
    with admin.connect() as conn:
        ids = [r[0] for r in conn.execute(text(
            "SELECT id FROM listings WHERE shop_id = :s AND NOT has_variants AND is_active AND stock_qty > 0 "
            "ORDER BY id LIMIT 50"), {"s": shop})]
    for listing_id in ids:
        c.http.put(f"{API}/shops/{shop}/basket/items", headers=c.head(),
                   json={"listing_id": listing_id, "variant_id": None, "quantity": 1})
    lat = []
    for _ in range(15):
        t0 = time.monotonic()
        r = c.http.get(f"{API}/shops/{shop}/basket", headers=c.head())
        lat.append(time.monotonic() - t0)
    out["basket with 50 lines"] = {"rows": len(r.json().get("lines", [])) if r.status_code == 200 else r.status_code,
                                   "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95)}
    c.http.delete(f"{API}/shops/{shop}/basket", headers=c.head())
    return out


PLANS = (
    ("seller order list", "SELECT * FROM shop_orders WHERE shop_id = :s ORDER BY created_at DESC, id DESC LIMIT 51"),
    ("seller order list, one status", "SELECT * FROM shop_orders WHERE shop_id = :s AND fulfilment_status = 'placed' "
                                      "ORDER BY created_at DESC, id DESC LIMIT 51"),
    ("acceptance due scan (lazy, one shop)",
     "SELECT id FROM shop_orders WHERE fulfilment_status = 'placed' AND acceptance_deadline IS NOT NULL AND "
     "acceptance_deadline <= now() AND shop_id = :s ORDER BY acceptance_deadline, id LIMIT 50"),
    ("customer order list", "SELECT * FROM shop_orders WHERE buyer_uuid = :u ORDER BY created_at DESC, id DESC LIMIT 21"),
    ("order lines of one order", "SELECT * FROM shop_order_lines WHERE order_id = :o ORDER BY position, id"),
    ("order history of one order", "SELECT * FROM shop_order_events WHERE order_id = :o ORDER BY seq"),
    ("public items of the shop",
     "SELECT * FROM listings WHERE shop_id = :s AND is_active AND catalogue_status = 'published' AND post_kind = "
     "'product' AND stock_qty > 0 ORDER BY created_at DESC, id DESC LIMIT 21"),
    ("seller catalogue", "SELECT * FROM listings WHERE shop_id = :s AND post_kind = 'product' AND catalogue_status "
                         "<> 'removed' ORDER BY created_at DESC, id DESC LIMIT 51"),
    ("inventory balances (title order)",
     "SELECT * FROM listings WHERE shop_id = :s AND post_kind = 'product' AND catalogue_status <> 'removed' "
     "ORDER BY lower(title), id LIMIT 101"),
    ("inventory ledger of the shop", "SELECT * FROM inventory_ledger WHERE shop_id = :s ORDER BY id DESC LIMIT 51"),
    ("open orders of one unit (conversion / archive guard)",
     "SELECT l.id FROM shop_order_lines l JOIN shop_orders o ON o.id = l.order_id WHERE l.listing_id = :i AND "
     "l.variant_id IS NULL AND o.fulfilment_status NOT IN ('delivered', 'collected', 'cancelled') LIMIT 1"),
    ("active basket of a customer", "SELECT * FROM baskets WHERE customer_uuid = :u AND shop_id = :s AND status = "
                                    "'active'"),
    ("checkout idempotency key", "SELECT * FROM idempotency_keys WHERE scope = :k AND idem_key = 'x'"),
)


def plans(admin, world: dict) -> dict:
    """EXPLAIN (ANALYZE) of the hot predicates at this data size — as the cluster superuser (the row policies add
    their own index-driven sub-selects for a runtime role; this shows whether the predicate itself has an index)."""
    out = {}
    with admin.connect() as c:
        c.execute(text("ANALYZE"))
        sizes = {t: int(c.execute(text(f"SELECT count(*) FROM {t}")).scalar()) for t in (  # nosec B608 - fixed names
            "listings", "shop_orders", "shop_order_lines", "shop_order_events", "inventory_ledger", "baskets",
            "idempotency_keys")}
        shop = world["shop_id"]
        buyer, order = c.execute(text("SELECT buyer_uuid, id FROM shop_orders WHERE shop_id = :s LIMIT 1"),
                                 {"s": shop}).first() or ("nobody", "none")
        params = {"s": shop, "u": buyer, "o": order, "i": world["items"][0], "k": f"shop-order:{buyer}:{shop}"}
        for name, sql in PLANS:
            used = {k: v for k, v in params.items() if f":{k}" in sql}
            plan = c.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql), used).scalar()[0]
            nodes, scans = [], []

            def walk(n):
                nodes.append(n["Node Type"])
                if n["Node Type"] == "Seq Scan":
                    scans.append(n.get("Relation Name"))
                for child in n.get("Plans", []):
                    walk(child)
            walk(plan["Plan"])
            out[name] = {"ms": round(plan["Execution Time"], 3), "nodes": nodes, "seq_scans": scans,
                         "indexes": sorted({n.get("Index Name") for n in _nodes(plan["Plan"]) if n.get("Index Name")})}
    return {"rows": sizes, "plans": out}


def _nodes(n):
    yield n
    for child in n.get("Plans", []):
        yield from _nodes(child)


# ----------------------------- main -----------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--admin-url", required=True, help="superuser URL of the DISPOSABLE database (ci/lib.sh)")
    ap.add_argument("--jwt-key", required=True, help="throwaway RS256 private key the tokens are signed with")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--customers", type=int, default=20)
    ap.add_argument("--staff", type=int, default=3)
    ap.add_argument("--readers", type=int, default=4)
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--items", type=int, default=12)
    ap.add_argument("--catalogue", type=int, default=0, help="extra published items (the scale measurement)")
    ap.add_argument("--stock", type=int, default=100000)
    ap.add_argument("--think", type=float, default=0.0, help="max seconds a customer waits between journeys")
    ap.add_argument("--sample-every", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=16)
    ap.add_argument("--profile", action="store_true", help="sample the workers' stacks (where the time goes)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--server-log", required=True)
    args = ap.parse_args()

    if "@127.0.0.1:" not in args.admin_url:
        print("refused: the load harness runs against a disposable local cluster only", file=sys.stderr)
        return 2
    key = Path(args.jwt_key).read_text()
    base = f"http://127.0.0.1:{args.port}"
    admin = create_engine(args.admin_url, pool_size=2, max_overflow=2)
    log = open(args.server_log, "w")
    profile_dir = None
    if args.profile:
        profile_dir = args.out[:-5] + ".profile" if args.out.endswith(".json") else args.out + ".profile"
        os.makedirs(profile_dir, exist_ok=True)
    server = subprocess.Popen(  # nosec B603
        [sys.executable, "-m", "uvicorn", "pe_bench_timing:app", "--app-dir", str(HERE), "--host", "127.0.0.1",
         "--port", str(args.port), "--workers", str(args.workers), "--log-level", "warning"],
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        env={**os.environ, "BENCH_INNER_APP": "commerce_load_app:app",   # observes only: Server-Timing per request
             **({"PE_LOAD_PROFILE": profile_dir} if profile_dir else {})})
    result = {"args": vars(args), "started": datetime.now(timezone.utc).isoformat()}
    try:
        for _ in range(240):
            try:
                if httpx.get(base + "/health", timeout=2.0).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if server.poll() is not None:
                raise RuntimeError("the server exited during start-up (see the server log)")
            time.sleep(0.5)
        else:
            raise RuntimeError("the server did not answer /health")
        seed_stats = Stats()
        t0 = time.monotonic()
        world = seed(base, key, seed_stats, args)
        result["seed_seconds"] = round(time.monotonic() - t0, 1)
        stats = Stats()
        tally = {"lock": threading.Lock(), "orders": set(), "double_sent": 0, "double_orders": 0,
                 "buyers": {}, "checkout_refused": 0, "checkout_retried": 0, "checkout_unanswered": 0, "customer_cancelled": 0, "shop_cancelled": 0, "moves": 0, "move_conflicts": 0,
                 "received": defaultdict(int), "think": args.think}
        stop, sample_stop, series = threading.Event(), threading.Event(), []
        threads = [threading.Thread(target=customer_loop, args=(i, base, key, world, stats, stop, tally, args.seed))
                   for i in range(args.customers)]
        threads += [threading.Thread(target=staff_loop, args=(i, base, key, world, stats, stop, tally, args.seed))
                    for i in range(args.staff)]
        threads += [threading.Thread(target=reader_loop, args=(i, base, key, world, stats, stop))
                    for i in range(args.readers)]
        watch = threading.Thread(target=sampler, args=(admin, server.pid, sample_stop, series, args.sample_every))
        watch.start()
        t0 = time.monotonic()
        [t.start() for t in threads]
        time.sleep(args.seconds)
        stop.set()
        [t.join(timeout=120) for t in threads]
        elapsed = time.monotonic() - t0
        time.sleep(2.0)                                   # the pools settle: nothing may stay in a transaction
        sample_stop.set()
        watch.join(timeout=30)
        result["load"] = stats.summary(elapsed)
        result["elapsed_seconds"] = round(elapsed, 1)
        result["tally"] = {k: (len(v) if isinstance(v, set) else dict(v) if isinstance(v, defaultdict) else v)
                           for k, v in tally.items() if k not in ("lock", "buyers")}
        result["scale"] = scale_probe(base, key, world, Stats(), admin)
        result["plans"] = plans(admin, world)
        problems = check(admin, world, tally, args)
        good = [s for s in series if "error" not in s]
        first, last = (good[0], good[-1]) if good else ({}, {})
        quarter = max(1, len(good) // 4)
        rss = [sum(s["worker_rss_kb"].values()) for s in good if s.get("worker_rss_kb")]
        result["database"] = {
            "samples": len(good),
            "pool_limit_per_worker": 30, "workers": args.workers,
            "app_connections_max": max((s["app_connections"] for s in good), default=0),
            "app_connections_last": last.get("app_connections"),
            "sweeper_connections_max": max((s["sweeper_connections"] for s in good), default=0),
            "idle_in_transaction_max": max((s["idle_in_transaction"] for s in good), default=0),
            "idle_in_transaction_after_load": last.get("idle_in_transaction"),
            "lock_waiters_max": max((s["lock_waiters"] for s in good), default=0),
            "lock_waiters_mean": round(statistics.fmean([s["lock_waiters"] for s in good]), 2) if good else 0,
            "oldest_transaction_s_max": round(max((s["oldest_xact_s"] for s in good), default=0), 2),
            "deadlocks": (last.get("deadlocks", 0) - first.get("deadlocks", 0)) if good else None,
            "tables_first": first.get("tables"), "tables_last": last.get("tables"),
        }
        result["memory"] = {
            "workers_rss_mb_first_quarter_mean": round(statistics.fmean(rss[:quarter]) / 1024.0, 1) if rss else None,
            "workers_rss_mb_last_quarter_mean": round(statistics.fmean(rss[-quarter:]) / 1024.0, 1) if rss else None,
            "workers_rss_mb_max": round(max(rss) / 1024.0, 1) if rss else None,
        }
        result["series_every_10th"] = good[::10]
        five = {k: v for k, v in result["load"]["server_errors"].items()}
        overloaded = sum(r["codes"].get("503", 0) for r in result["load"]["routes"].values())
        unanswered = five.get("599", 0)
        other_5xx = sum(v for v in five.values()) - overloaded - unanswered
        if other_5xx:
            problems.append(f"{other_5xx} request(s) answered 5xx other than 503: {result['load']['error_samples'][:3]}")
        if unanswered:
            problems.append(f"{unanswered} request(s) got no answer within {CLIENT_TIMEOUT_S:.0f} s")
        result["unanswered_599"] = unanswered
        cpu = [s["worker_cpu_s"] for s in good if "worker_cpu_s" in s]
        loads = [s["loadavg_1m"] for s in good if "loadavg_1m" in s]
        result["host"] = {"cores": os.cpu_count(),
                          "loadavg_1m_first": loads[0] if loads else None, "loadavg_1m_max": max(loads) if loads else None,
                          "workers_cpu_cores_mean": round((cpu[-1] - cpu[0]) / max(elapsed, 1.0), 2) if len(cpu) > 1 else None}
        if result["database"]["deadlocks"]:
            problems.append(f"{result['database']['deadlocks']} deadlock(s) detected by PostgreSQL")
        if result["database"]["idle_in_transaction_after_load"]:
            problems.append("a connection was left in a transaction after the load stopped")
        result["overloaded_503"] = overloaded
        result["invariant_problems"] = problems
        result["verdict"] = "PASS" if not problems else "FAIL"
    except Exception as exc:  # noqa: BLE001 - the run's own failure is its result
        result["verdict"], result["invariant_problems"] = "FAIL", [f"harness: {type(exc).__name__}: {exc}"]
    finally:
        try:
            os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=20)
        except Exception:  # noqa: BLE001
            try:
                os.killpg(server.pid, signal.SIGKILL)
            except Exception:  # noqa: BLE001
                pass
        log.close()
        admin.dispose()
    if profile_dir:
        total: dict = defaultdict(int)
        for name in os.listdir(profile_dir):
            try:
                for stack, n in json.loads(Path(profile_dir, name).read_text()):
                    total[stack] += n
            except (OSError, ValueError):
                pass
        samples = total.pop("(samples)", 0) or 1
        result["profile"] = {"samples": samples, "top": [
            {"share": round(n / samples, 4), "stack": stack}
            for stack, n in sorted(total.items(), key=lambda kv: -kv[1])[:40]]}
    result["finished"] = datetime.now(timezone.utc).isoformat()
    Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True, default=str))
    load = result.get("load", {})
    print(f"verdict: {result['verdict']}  requests: {load.get('requests')}  rps: {load.get('rps')}  "
          f"orders: {result.get('tally', {}).get('orders')}  503 overloaded: {result.get('overloaded_503')}")
    for route, r in (load.get("routes") or {}).items():
        sv = r.get("server") or {}
        print(f"  {route:52s} n={r['n']:6d} p50={r['p50_ms']:8.1f} p95={r['p95_ms']:8.1f} p99={r['p99_ms']:8.1f} "
              f"srv app={sv.get('app_ms_mean', '-'):>7} db={sv.get('db_ms_mean', '-'):>7} "
              f"stmts={sv.get('statements_mean', '-'):>5} codes={r['codes']}")
    print("  database:", json.dumps({k: v for k, v in (result.get("database") or {}).items()
                                     if not k.startswith("tables")}))
    print("  memory:", json.dumps(result.get("memory")), " host:", json.dumps(result.get("host")))
    print("  scale:", json.dumps(result.get("scale")))
    for name, plan in ((result.get("plans") or {}).get("plans") or {}).items():
        print(f"  plan {name:52s} {plan['ms']:8.3f} ms  seq scans: {plan['seq_scans'] or '-'}  indexes: {plan['indexes']}")
    for row in ((result.get("profile") or {}).get("top") or [])[:25]:
        print(f"  profile {row['share'] * 100:5.1f}%  {row['stack'][:200]}")
    for p in result["invariant_problems"][:12]:
        print("  PROBLEM:", p)
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
