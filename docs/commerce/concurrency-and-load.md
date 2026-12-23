# Commerce — one shop, many people at once: invariants, mechanisms, measurements, limits

Hardening round of 2026-12-22 (H16). The question it answers: *what happens when 10–20 transactions happen in one
shop simultaneously?* Everything below was established on **disposable** PostgreSQL clusters with the application on
the restricted runtime role `commerce_app` under row-level security, on **synthetic development data** — it is
engineering evidence; it is not Owner acceptance and not a real-world validation.

How to reproduce (each under the shared lock, from the repository root):

```
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" bash dev/audit/runner.sh commerce-postgres <log> <junit> \
    tests/test_h16_shop_concurrency_postgres.py tests/test_h16_money_concurrency_postgres.py \
    tests/test_h16_engagement_concurrency_postgres.py tests/test_h16_bounds.py tests/test_h16_query_budget.py
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" bash dev/audit/runner.sh commerce-sqlite <log> <junit> \
    tests/test_h16_bounds.py tests/test_h16_query_budget.py
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" dev/bench/commerce-shop-load.sh <out.json> --seconds 240 [--profile]   # load
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" dev/bench/commerce-shop-load.sh <out.json> --seconds 600 --think 0.5   # endurance
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-e2e.sh pr concurrent-checkout.e2e.cjs      # browsers
```

`H16_ROUNDS` (default 20) is how many times each race is repeated. The races release 6–40 threads from a barrier, each
with its own HTTP client, session, transaction and database-verified principal, through one connection pool.

## 1. The invariants, and what holds each

| # | Invariant (one sentence) | Mechanism — the database is the last line | Proof |
|---|---|---|---|
| I-1 | A unit of stock is sold once: the balance never goes below zero and `initial + received − sold + returned = balance` for every unit. | One conditional statement per unit (`UPDATE … SET stock = stock + d WHERE stock + d >= 0`), units in ascending key order, then the aggregates in ascending id; `CHECK (stock_qty >= 0)` on both tables; the append-only ledger whose guard refuses a row whose `balance_after` is not the balance. | `test_operations_concurrency_postgres.py` (existing), `test_h16_03…`, the load run's check |
| I-2 | A stock-holding unit is the variant **or** the item, never both: an item with variants shows exactly the sum of its variants. | The item's own statement carries `has_variants = false`; the conversion to variants and the archiving of a variant wait for the open orders of that unit (under the unit's row lock); the ledger guard refuses a row without a variant for an item that has variants. | `test_h16_01…` (3 tests), `test_h16_02…`, `test_h16_13…` |
| I-3 | One basket becomes at most one order; a checkout sent twice (one key) is one order and every answer names it. | The basket row lock; `UNIQUE (basket_id)` on `shop_orders`; `UNIQUE (scope, idem_key)`; the loser re-reads the first result. | existing + the load run (15 % of checkouts are sent twice at once) |
| I-4 | An order's total is the sum of its lines at the prices the server computed in the transaction that placed it, and every amount fits what can be stored and paid. | Prices computed server-side inside the checkout transaction (one `now`); `CHECK`s on lines and totals; a basket above 2,000,000,000 cents is refused (`order-total-too-large`). | `test_h16_12…`, load check "total = sum of lines" |
| I-5 | An order moves one legal step at a time; two writers of one order run one after the other; it is cancelled once and its stock returns once. | Every write locks the order row first (`SELECT … FOR UPDATE`) and decides on the row it then reads; the version check stays; the database guard repeats the machine; lock order **order → stock**. | `test_h16_05…`, `test_h16_06…`, existing fulfilment / acceptance races |
| I-6 | An order placed while the shop was closed is accepted before its deadline or cancelled by the system — exactly one of the two, exactly once. | One conditional statement each (`… AND acceptance_deadline > :now` / `<= :now`) on the same row. | `test_closed_shop_acceptance_postgres.py` (existing; rerun) |
| I-7 | A legacy order opened or settled N times at once under one key is one order / one settlement / one receipt, and every same-key answer is that result. | `uq_idempotency_scope_key`, `uq_orders_open_per_buyer_listing`, the version check, `uq_receipt_order`; the loser is answered with the first request's order. | `test_h16_07…`, `test_h16_08…` |
| I-8 | The financial chain of an order has one payment, never refunds more than was paid, and never forks. | The order row lock taken before the key is read; `UNIQUE (shop_order_id, seq)`; `financial_records_guard`. A use limit of a delegation is counted under a transaction lock on the delegation. A refusal by the database is answered as a refusal (403 / 409), never 500. | `test_c13_financial_hardening_postgres.py` (existing), `test_h16_10…`, `test_h16_11…` |
| I-9 | A receipt notice is delivered at least once and recorded once per attempt; a malformed answer is a bounded, backed-off failure. | `UNIQUE (outbox_id, attempt, channel)`; an answer naming a channel twice is one failed attempt. | `test_h16_16…`, `test_receipt_outbox.py` (existing) |
| I-10 | An inventory adjustment or transfer sent N times under one key is applied once, and every caller gets that one result. | The key is re-read after the unit's row lock / after a refusal. | `test_h16_09…` |
| I-12 | A statement never waits for a lock without a bound, and a checkout holds the units' locks for two statements per line. | `lock_timeout` on every runtime connection; the stock is moved last. | `test_h16_20…` (2 tests), the load runs |
| I-13 | A person whose membership ends in the middle of their own requests gets "before" or "after" answers — never a server fault — and nothing afterwards. | The row policies judge the membership at each statement; a database refusal (42501) is answered 403. | `test_h16_19…` |
| I-14 | Every comment on one item / inquiry to one seller written at the same instant is kept, in one gap-free sequence. | A transaction-level advisory lock on (table, scope) around `max(seq) + 1`; the unique index stays. | `test_h16_17…` (40 writers) |
| I-11 | The principal of a pooled connection is the request's own, also for writes. | `set_config(…, true)` / the verified assertion are transaction-local; every transaction re-establishes them. | load check: every order belongs to the person it was answered to; sale rows are in the buyer's name |

## 2. Defects found in this round

Each was reproduced first, on the tree before the change (the reproduction logs are kept beside the passing ones in
the evidence directory: `repro-before-fix-*` / `after-fix-*`).

| id | What happened | Why it looked right | What holds it now |
|---|---|---|---|
| H16-01 | A checkout that had read "this item has no variants" and then waited for the shop adding the item's first variant decremented the **aggregate** of the variants: the item showed stock no variant held, an order line and a ledger row named no variant, and when the variants later sold out the next legitimate checkout hit `stock_qty >= 0` on the aggregate — a 500. The same through a transfer and a legacy settlement. Sequentially too: an order placed before the conversion, cancelled after it, added its units to the aggregate. | The statement was atomic and conditional (`stock + d >= 0`) and every sequential test passed; the ledger guard compared the row with the item's balance and agreed. | `has_variants = false` in the item's own statement (services/inventory.py, services/settlement.py); the conversion waits for the item's open orders (409 `item-has-open-orders`); the ledger guard refuses a variant-less row for an item with variants; a return to an item converted before this round is skipped and logged. |
| H16-02 | A variant at stock 0 could be archived while an open order held its units; cancelling that order put stock on the archived variant — unsellable, unadjustable (the unit routes answer 404 for an archived variant), yet counted in the item's stock, so the storefront offered an item nobody could buy. | Archiving checked `stock_qty == 0` under the row lock. | Archiving waits for the variant's open orders (409 `variant-has-open-orders`). |
| H16-06 | A customer's note on an order made a simultaneous acceptance fail (409 `order-changed`), and the reverse; of three people noting one order at once, two notes were refused. | The version check is the textbook optimistic lock; one writer always won. | Every write of an order locks the order row first and decides on the row it then reads; writers queue instead of failing. |
| H16-07 | `POST /orders` (legacy) sent twice at once under ONE Idempotency-Key answered **500** — the unique index at flush / commit was not caught — exactly the double tap the key exists for; two keys racing for one negotiation answered 500 instead of 409. | The replay check ran first and the unique indexes kept the data right. | The loser is answered with the first request's order (same key) or 409 (another key). |
| H16-08 | A settlement / acceptance / counter-offer sent twice at once under one key: the loser was told 409 ("changed concurrently" / "cannot settle an order in state SETTLED") for its own successful request. | No duplicate effect — the version check held. | The loser re-reads the key and is answered with the first request's order. |
| H16-09 | An inventory adjustment or transfer sent twice at once under one key: the loser was judged again against the balance the first left — 409 `insufficient-stock` (the last unit written off), 409 `no-change` (a stock-take). | The replay check existed and the plain positive case replayed. | The key is re-read after the unit's row lock (adjustment) / after a refusal (transfer). |
| H16-10 | (a) A delegated payment refused by the database when its row was flushed (the delegation revoked between the engine's decision and the insert) answered **500**; a commit that failed for unavailability was answered "403 refused". (b) A delegation's use limit (OD-31's mechanism, off in production) was exceeded by simultaneous uses on different orders. | The database refused correctly; only the commit was wrapped. The limit was checked — by counting, under a lock on a different row. | The finance routes answer a database refusal as 403 / 409 and leave unavailability to the 503 handler; the uses of one delegation are counted under a transaction lock on the delegation. |
| H16-12 | A basket worth more than 2,147,483,647 cents (two units at the largest price; 999 units at KES 30,000) answered **500** at checkout on PostgreSQL ("integer out of range") and, on SQLite, created an order nothing could pay. The legacy routes had no upper bound on price, stock, threshold, delta or a bargain offer (the offer ceiling is 10 × the reference). | Every schema said `ge=0`; the M9 routes were bounded; the basket itself computes in Python. | 409 `order-total-too-large` above 2,000,000,000 cents (the largest amount a payment can record); the legacy routes carry the bounds of the M9 routes. |
| H16-14 | A flash price only had to be below the *comparable market* average — a cheap item among dear comparables could run a "flash sale" above its own price, and a legacy order locked at it; lowering the price below a running flash price had the same effect. A flash sale could be launched on an item with variants or a post (advertised, never buyable). | The basket path already required `flash < list price`. | Launch requires a product without variants and `flash < own price`; a flash price not below the list price is not active; the legacy order locks at the lower of the two. |
| H16-15 | The order lists (seller and customer) asked three statements per order — the shop's name, the financial state, a history row. | Each was an indexed point read. | Three statements per page. |
| H16-16 | A delivery answer naming a channel twice was recorded as two rows of one (event, attempt, channel) — refused by the unique index, read as "another dispatcher recorded it", so nothing was recorded: no attempt counted, no backoff, the event re-sent on every tick for ever (receipts and order notices). A pass that failed in an aborted transaction could not release its advisory lock. | The unique index and the retry bound were both there. | Such an answer is one failed attempt (`answer-invalid`): counted, backed off, bounded; the unlock ends the aborted transaction first. |
| H16-17 | Many people commenting on one item — or asking one seller about its items — at the same instant: the writers that lost eight rounds of the retry answered 500 ("could not assign a unique seq after retries"). Reproduced with 40 simultaneous writers (16 did not reproduce it in-process). | `max(seq) + 1` with a retry on the unique index converges — one writer per round. | A transaction-level advisory lock on (table, scope) while the next number is read and written. |
| H16-19 | A Manager removed while their own requests were in flight: those requests answered **500** (the attribution row, written under the row policy "a member in force", was refused by the database at flush). | The engine had just admitted the member; the policy was right to refuse. | A database refusal (SQLSTATE 42501) is answered 403 `permission-denied` (main.py), logged. |
| H16-20 | Under 20 simultaneous customers the checkouts of the same few items queued for seconds behind one another's row locks; a statement waited for a lock without any bound. | Each statement was atomic and the lock order was fixed — no deadlock, only a convoy. | The stock is moved last and in two statements per line; `lock_timeout` on runtime connections. |
| H16-18 | The notes of one order were unbounded (the history is returned whole with the order). | Each note is bounded in length. | At most 100 notes per order (409 `order-notes-limit`), counted under the order's row lock. |

Examined and held (no change): overselling the last units; a second checkout of one basket; double acceptance;
stock restored twice; duplicate history numbers; the closed-shop acceptance window against the sweeper; the financial
chain (two payments, refunds beyond the payment, reversal against refund); one receipt per sale; a membership revoked
in the middle of its holder's requests (H16-19: only "before" or "after" answers). There are no order or receipt
*numbers* in this service (identifiers are UUIDs), and no stored counters besides `boost_allowances.used`, which is
a conditional `UPDATE … WHERE used < cap`; follower, save, like and rating figures are computed from rows.

## 3. Measurements (2026-12-22)

`dev/bench/commerce-shop-load.sh`: the real application on `commerce_app` under uvicorn with **4 worker processes**,
one shop, **20 customers** (browse → basket of 1–5 lines → checkout with an Idempotency-Key, 15 % of them sent twice
at once under the same key → read the order → 10 % withdraw it), **3 staff** (list → accept → prepare → ready →
collect; some cancelled; stock received) and 4 readers, closed loop. After every run the harness checks, with the
superuser's rights: stock = initial + received − sold for each of the 15 units; the ledger continues and ends at the
balance; one order per checked-out basket; totals = lines; every history gap-free and ending on the order's state;
a cancelled order's stock returned once per line; every order belongs to the person it was answered to and its sale
rows are in that person's name; no financial record, receipt or outbox row.

The host is an 8-core machine **shared with other test sessions** (1-minute load average 3–10 before a run, 13–34
during it): the latencies below are those of a saturated host and are for comparison between runs on it.

| Run | Requests / s | Orders | Checkout p50 / p95 / p99 | Basket write p50 / p95 | Read (shop items) p50 / p95 | 5xx | Deadlocks | Longest transaction | Invariants |
|---|---|---|---|---|---|---|---|---|---|
| Load, 262 s, **before** H16-20 | 7.2 | 128 (+12 the client never saw) | 7.3 s / 31.7 s / 40.8 s | 2.8 s / 18.2 s | 1.2 s / 7.7 s | 1 × 500, 51 × 503 (shed), 38 no answer in 30 s | 0 | **119 s** | stock, ledger, orders, totals, histories: hold |
| Endurance, 673 s, think ≤ 0.4 s, before H16-20 | 15.9 | 812 (+2) | 5.2 s / 14.0 s / 23.1 s | 1.8 s / 3.3 s | 0.8 s / 1.7 s | 14 × 503, 3 no answer | 0 | 33 s | hold |
| Load, 253 s, **after** H16-20 (the tree of this round) | 12.5 | 246 (every one answered) | 5.3 s / 10.0 s / 13.9 s | 2.6 s / 4.9 s | 1.1 s / 2.4 s | 0 × 500, 14 × 503 (shed; 3 checkouts repeated under their key → the same order), 0 without an answer | 0 | 12 s | **every check holds exactly — verdict PASS** |

What the first load run showed (H16-20): checkouts of the same few items queued behind one another's row locks —
`lock_waiters` 4.2 on average, 10 at most; one transaction stayed open **119 s** (a database assertion lives 120 s)
and one checkout died with a 500 (`NoResultFound` reading back the order it had just written — consistent with its
principal having lapsed mid-transaction; the cause was not isolated further). Each checkout held the units' row
locks across the history row, the notice, the basket update, the idempotency row and two extra round trips per
ledger row. The checkout now writes all of that first and moves the stock last (two statements per line under the
lock: `tests/test_h16_query_budget.py`), and a runtime connection waits at most `db_lock_timeout_ms` (5 s) for a
lock (503 + Retry-After, repeated by the client under its key). On the same shared host, the same workload then
gave: 1.7 × the throughput, lock waiters 1.3 on average (7 at most), the longest transaction 12 s, the checkout's
p95 a third and its p99 a third of what they were, and no request without an answer. The medians stay in seconds
because the host itself is saturated (1-minute load 9 before that run, 21 during it); they are not a statement
about a dedicated machine.

The same harness caught a defect of this round's own first attempt at H16-20 (ledger ids taken before the unit's
lock: the ids of one unit's rows were then no longer in the order its balance changed, and `reconcile` said so on
the next run) — the ids are assigned inside the insert, under the lock.

Endurance (11 minutes): the workers' resident memory rose from 621 MB (first quarter, mean of the four) to 638 MB
(last quarter) and was flat over the last eight minutes (633 → 638 MB); the runtime role used 40–44 connections of
the 120 the four pools allow (10 + 20 each) and none stayed in a transaction after the load; the hot `listings`
rows (13 live) carried 133 dead row versions at the end (592 kB — autovacuum kept up); 0 deadlocks; the sweeper
credential was never needed.

At catalogue scale (5,013 items in the shop; one client, after the load): seller order list of 100 — 101 ms p50;
seller catalogue page of 100 — 69 ms; inventory page of 200 units — 106 ms; public items page of 100 — 64 ms; a
basket with 50 lines — 110 ms. `EXPLAIN (ANALYZE)` of the hot predicates at that size: every one index-driven
except the inventory page (title order: a sequential scan and sort of the shop's items, 8.2 ms) and — at these row
counts only — the small `shop_orders` scans.

Where a request's time goes (server-side, `Server-Timing` of dev/bench/pe_bench_timing.py, and a sampling profile
of the four workers, under the load): a public read is 7 statements, a basket write 20, a checkout of three lines
33, a fulfilment move 18 — in every case the first statements of each transaction establish the database principal
(the challenge, the proof of possession and its verification in PL/pgSQL: ops/db/assertions.py). Time inside
statements is 30–55 % of a request's time (GET items: 290 ms of 1,005 ms; checkout: 2,985 ms of 5,601 ms, its lock
waits included); of the sampled request threads, 37 % of the samples are inside a statement and about 5 % in
SQLAlchemy's statement construction; signing the proof is 1 %. The four workers used 2.6 cores between them at
12.5 requests / s. The cost of a statement on this host under this load (≈ 40 ms each on a plain read) — and the
number of statements that only establish the principal — is the largest lever left; it belongs to the database
assertion design, outside this round's scope, and is reported to the coordinator.

In real browsers (`weespas-frontend/e2e/concurrent-checkout.e2e.cjs`, one Commerce worker as the e2e stack runs it):
six customers pressing "Place order" for the last three units at the same instant → three orders, three refusals
that say no order was placed and mark the line, stock 0; the burst of re-reads that follows was partly shed by
admission control (7 reads answered 503) — the screens now ask those again (`opsRetry`) and converge without a
reload; before, a winner's screen kept a failed-read message and a stale basket count.

## 4. Limits (what this does not establish)

* The clusters run with `fsync = off` (ci/lib.sh): commit latency on a production disk is higher; the ordering of
  the results, the lock behaviour and the invariants do not depend on it.
* The load harness runs Commerce alone (`SESSION_AUTHORITY_MODE=disabled`, development only) and signs the database
  assertion itself with a throwaway key: the Weespas round trip of every protected request is not in these numbers.
* One host, shared with other test runs; the numbers are for comparison between runs on this host, not capacity
  planning. Admission control (12 requests in flight per worker, core/admission.py) is on, as deployed.
* No payment is taken by this activity: the financial path is exercised by the race suites, not by the load run.
* Not examined in this round: the Weespas side of a receipt / notice delivery under two dispatchers (the consumer's
  de-duplication), the ranking / trending caches across worker processes, the boost-cap decision racing a
  re-application (read in the source: the approved cap stays the one staff approved; not attacked with threads).

## 5. Values this round fixed, and what they rest on

| Value | Where | Derived from |
|---|---|---|
| An order's total ≤ 2,000,000,000 cents | models/operations.py `ORDER_TOTAL_MAX_CENTS` | the largest amount a payment can record (schemas/finance.py) and the 32-bit money columns |
| Legacy price ≤ 2,000,000,000 cents, stock / threshold / delta ≤ 1,000,000 | schemas/catalog.py | the bounds of the catalogue routes (schemas/operations.py) |
| Lock wait ≤ 5 s on runtime connections | core/config.py `db_lock_timeout_ms` | above the admission wait (250 ms) and the session-authority time-out (1.5 s), far below the assertion's lifetime (120 s) |
| ≤ 100 notes per order | models/operations.py `ORDER_NOTE_LIMIT` | engineering bound (no document fixes one): twice the basket's line limit |
| A read shed with 503 is asked again ≤ 3 times (0.7 / 1.4 / 2.8 s) | weespas-frontend hooks `opsRetry` | the server's `Retry-After` (1–2 s) |

## 7. Pass 2 (2026-12-23)

| id | What happened | What holds it now |
|---|---|---|
| H17-01 | The delivery dispatchers (receipt outbox and order notices) walked the whole event table oldest-first on every tick — a NOT EXISTS and two correlated sub-selects per event ever written — and took `batch × 4` undelivered rows **before** applying the backoff. Measured with 50,000 delivered events (200,000 attempt rows): an idle pass 309 ms and 352,888 shared buffers; a poisoned event plus 300 events in backoff at the head kept a new event undelivered (it would wait up to the backoff cap, one hour). A database error on one event's record ended the pass (a value too long) or was read as "another dispatcher recorded it" and recorded nothing (a CHECK), so the event was re-sent on every tick for ever. Two dispatchers could only exclude each other (a session advisory lock); two passes that did overlap sent every event twice. | A small mutable **work table** per queue (`receipt_outbox_due`, `shop_order_notice_due`: one row per event with work left), written by the database with the event (an AFTER INSERT trigger), claimed with `FOR UPDATE SKIP LOCKED` in `next_attempt_at` order under a lease that is committed before anything is sent, settled per event in its own transaction (deleted when delivered, advanced to the end of its backoff, parked when exhausted). The event and attempt tables stay append-only and the state stays derived. The work table's guard refuses a forged row, a row moved to another event, attempts going down and the deletion of an undelivered event's row (to the owner too); only the dispatcher's role reads, updates and deletes it. After: the same idle pass 3.1 ms and 0 buffers; the new event delivered on the next pass; 2 and 4 dispatchers over 200 events → 200 sends, one `delivered` row each (100 / 100 and 50 / 50 / 50 / 50). An upgraded database gets one work row per undelivered event, with the attempts it already made. `tests/test_h17_outbox.py`, `tests/test_h17_outbox_postgres.py` |
| H17-02 | (Examined, held — no change.) The Weespas reception of a delivery sent twice — in a row, and at the same instant by 2 and by 8 senders, for receipts and for order notices. | The notification's primary key is derived from the event id: the loser's INSERT is refused by the key and answered `duplicate`. One notification per event, one `delivered` answer, no 5xx, on the tree before and after this pass. `weespas/tests/postgres/test_h17_commerce_reception.py` |
| H17-03 | Several moderators deciding one review-moderation case (or adjudicating one dispute) at the same instant: one decision stood, and every other moderator was answered 403 `permission-denied` — the guard's refusal of the second UPDATE ("a decision is never rewritten"), turned into a refusal of the person by the global handler. | The case row (the dispute row, then its case) is locked first and the decision is taken on the row then read: the others are answered 409 `already-decided` / `already-resolved`; one audit row. `tests/test_h17_refusal_races_postgres.py` |
| H17-04 | The Owner removing a Manager while a Staff invitation that Manager had issued was being accepted or declined: the removal wrote `revoked` over the answer, the invitation guard refused it, the **whole removal rolled back** (403) — the Manager stayed. | The approvals and invitations the removal withdraws are locked first, in a fixed order, and decided on the rows then read: an invitation answered meanwhile is skipped, the removal succeeds, every invitation ends in exactly one state. `tests/test_h17_refusal_races_postgres.py` |
