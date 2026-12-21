# M13 hardening — baseline and gap register (H13-GAP, AC-13H-1)

> Engineering record, 2026-12-19, candidate branch `work/m13-redesign-01`. **Live status is only in
> [`milestones/STATUS.md`](../milestones/STATUS.md)**; this register records findings, evidence and what each matter
> still depends on. Nothing here records an Owner decision, approval, key or acceptance. Engineering threshold ≠ Owner
> acceptance ≠ real-world validation.

## 0. Baseline

| Item | Value |
|---|---|
| Base commit | `58d874faf61cf28bef9cdb0936b7240803fc8dcc` (main, "feat: refine storefront and seller workspace experience") |
| Ancestry | `24f9c33` (Trajectory A) **is an ancestor** of the base (`git merge-base --is-ancestor 24f9c33 58d874f` → 0) |
| Working copy | isolated worktree `~/.cache/pe-worktrees/m13-redesign-01`, branch `work/m13-redesign-01`; the main checkout untouched |
| Evidence root | `~/.local/share/pe-evidence/2026-12-19-m13-redesign-01/` (`A-*` storefront acceptance, `C-H13-*` hardening) |
| Databases | every write on disposable clusters (`dev/audit/runner.sh`, `weespas/tests/postgres/conftest.py`); the standing cluster was not written |

## 1. Matters A – E of source 07 §1.2

| # | Matter | Evidence | Impact | Authority dependency | Status (engineering) | Acceptance criterion |
|---|---|---|---|---|---|---|
| A | Sales phase ran without the network guard | `dev/seed/sales.py` had no `install_network_guard()`; now the first statement of `execute()`. Probe `dev/seed/tests/sales_guard_probe.py` runs the real sales phase in-process: a raw connect to 192.0.2.10:80 and a lookup of `pe-seed-probe.invalid` are **refused by the guard and counted**; no payment / receipt / settlement / notification / messaging / tax module is imported. Evidence `C-H13-SEED/` | A future rerun could not prove absence of external calls | none | **Implemented**, tests pass (3/3). The 20,000 recorded sales were **not** rerun. libpq is not intercepted by Python socket auditing — database safety relies on target validation (`parse_target`) and role controls (documented in the probe and the guard) | AC-13H-7, AC-13H-8 |
| B | One shop linked to an identity other than its own placement candidate | Requires read-only inspection of the standing databases (run `75ba61c48a00fe88`). This session has no standing credentials (`dev/dev.env` absent) and must not use backup credentials | One development link may point at the wrong development identity (development data only; no genuine identity involved) | **Owner/operator**: run the prepared read-only query (§4); resolution authority is OD-60 | **NOT VERIFIED** — prepared, not run. Nothing was written; no `shops.wsp_id` change | AC-13H-13 |
| C | Two Twin candidates held (`geometry_matches_an_existing_asset`) | as B | Two shops cannot be linked until review | Owner/operator (read-only query, §4); OD-60 for any resolution | **NOT VERIFIED** — kept held; no forced registration | AC-13H-13 |
| D | One ambiguous, one unresolved shop reference | as B; these are legitimate outcomes | none (they stay unlinked) | none to keep them unlinked | Kept unlinked; the reference CLI now fails loudly when it cannot see the shops (H13-REF) instead of reporting "unknown" | AC-13H-12, AC-13H-13 |
| E | Financial activation blocked | Default deny unchanged; simulated sales write no financial record (AC-13H-8 test asserts the sales source names no financial table writer) | none — intended | Owner (activation decisions; OD-38 etc.) | Unchanged; not activated; no approval fabricated | AC-13H-15, AC-13H-16 |

## 2. Findings of the implementation plan §1 (source 07 row) and of this hardening round

| Finding | Evidence | Fix in this round | Status | Criterion |
|---|---|---|---|---|
| **SF-1 (critical)** `sf_member_grants` writable by the member's own transaction; `sf_member()` trusted it | `e3f4a5b6c7d8` policies `sfg_create/change/remove` admitted `user_id = weespas_doc_user()` | Forward migration `a5b6c7d8e9f0`: `sf_member()` reads only the verified assertion's `sfa` claim + account epoch `ae`; `sf_member_grants` owner-only, rows deleted; role model `migration_only` + `restricted_read`; Weespas `authority._grant/_close` rebind the request's verified principal, write nothing | Implemented; disposable-PostgreSQL suite (see the M13 report for counts) | AC-13H-2, AC-13H-3 |
| SF-2 Catalogue check compared names only | `security.findings` passed a database still on the released grant-reading `sf_member` | `security.authority_findings`: function body and `sfg_*` expressions checked; start-up and `db_migrate audit` refuse | Implemented + tests | AC-13H-5 |
| SF-3 Ownership columns changeable through a permitted UPDATE | e.g. a `read` member could set `sf_conversations.customer_user_id` | `sf_keep_columns` BEFORE UPDATE trigger on five tables (immutable / set-once / set-once-to-self), owner exempt, declared as role-model guards | Implemented + tests | AC-13H-5 |
| SF-4 Nine capabilities not distinct | Commerce has 6 shop-floor permission keys; attachments, customer controls and moderation have no key of their own; the database knows 4 rights; call state changes after accept and conversation end use the `read` right | 2026-12-20 (round 5): three Commerce keys added — `customers.call.manage` (GET door, cached like a read, not attributed: polled with every call signal; the accept stays attributed), `customers.attachment.send`, `customers.control.manage` (attributed) — every duty-profile bundle still empty (OD-29 default deny; the grid proposal lists them, not policy). Weespas `authority.CAPABILITIES` maps them to the rights `manage` / `attach` / `control`; call connected / signal / end need `call-manage`, a member's attachment needs `attachment`, block / end / report-and-block need `control` (asked before the report is written). Forward Weespas revision `b6c7d8e9f0a1`: `sf_member` knows seven rights (no repeats), `sfk_change` drops `read` (the accepting member with `manage`, `answer`, `control`), call system lines need answer / manage / control, shop blocks need `control`, trigger `sf_right_columns` on `sf_conversations` (ending needs `control`, sequence a write right, the customer's read markers the customer); the start-up catalogue check refuses the four-right `sf_member`, a read-admitting `sfk_change` and a missing trigger | **Implemented** — see the M13 status for the recorded result. Limits: presence (Redis) and the customer profile (the customer's own `users` row) have no shop-floor row, so PostgreSQL has nothing of theirs to enforce; platform moderation is Weespas's staff role, not a Commerce decision | AC-13H-4 |
| SF-5 Uploader can change its own attachment's scan state | `sfa_change` admits `uploader_user_id = U` (the scanner runs in the uploader's request) | 2026-12-20 (round 5), revision `b6c7d8e9f0a1`: the uploader may insert its attachment only quarantined and unscanned (`sfa_create`); the verdict is written under the SCANNER principal — an assertion of purpose `attachment_scan` naming one attachment, no subject, presented by the API credential (`sf_scanner`; purpose added to the `weespas-api` key profile) — bound only around that statement (`shopfloor/attachments.py`), and only from quarantined / scan_failed (an infected verdict is final). When the scanner principal cannot be established the attachment stays quarantined (fail closed) | **Implemented** — see the M13 status. Limits: the scanner principal is signed by the same API process (not a separate worker); a key registered before this purpose existed (e.g. the standing development environment) leaves scans quarantined until a key is registered with the current profile (an operator step: new kid, `python -m PE.ops.db assertion-key-register --profile weespas-api`) | AC-13H-5 |
| SEED-1 Rerun moved a shop before detecting a placement collision | `dev/seed/commerce.py` sent `PATCH /location` first | Placement read first; differing plan blocked ("never moves a shop") before any PATCH; API-confirmed point recorded and read back | Implemented; seed-geo test PASS (1/1) | AC-13H-9 |
| REF-1 Runtime credential produced "N unknown shops" as a result | `building_references.py` | `_visibility_refusal` (RLS on shops, no bypass, not the references purpose → refuse); all-unknown apply → `EXIT_REFUSED` "FAILED: none of the N entries…" | Implemented; Commerce sqlite 168/168, pg 65/65 | AC-13H-12 |
| ORIG-1 No per-record origin in Commerce | plan §1 | 2026-12-20 (round 5): one mode helper per service over a shared vocabulary (`ops/data_origin.py`; `commerce/core/data_origin.py`, `twin/data_origin.py`, `weespas/core/data_origin.py`) derives the mode from the existing tap (`COMMERCE_ENV` / `TWIN_ENV` / `APP_ENV`): production or unset → real, development (/ test) → synthetic, anything else refuses to start; in real mode a database carrying the development marker or synthetic provenance is refused at start-up and per operation (reference export / apply, link-references, by-building). Origin (`real` / `synthetic`, from `synthetic_provenance` for shop + business, from Twin `origin_class`) is carried in the reference bundle and result, discovery `provenance.origin`, Weespas responses and both frontends' labels; mismatched shop / business / identity origins are refused (counted, never linked) in Twin `link_tx`, Twin eligibility, Commerce export / apply / by-building and the Weespas marker routes. A `commerce_references` read policy on `synthetic_provenance` stops that role from reading synthetic shops as real | **Implemented** (OD-59 stays OPEN: the safe default — no new mode — is what is built) — see the M13 status. Limits: no real identity exists in any test registry (the real side of the link / eligibility rules is unit-tested); Weespas' marker refusal is tested with a stand-in engine; frontend evidence is component tests | AC-13H-17 |
| FIN-1 Financial hardening / usability on the development tap | plan §1 | 2026-12-20 (round 5): **defect found and fixed** — `financial_records_guard` (`commerce/core/rls_financial.py`) checked chain and net but not the state a record moves its order to (by direct SQL a Manager with an authority could write a payment labelled `refunded`, a second settlement, a refund before settlement, a correction back to `settled`); the guard now derives the one valid next state (the rule of `services/financial_records.py`) and start-up refuses a guard without it. New disposable-PostgreSQL suite `commerce/tests/test_c13_financial_hardening_postgres.py` (concurrent approve / reject, concurrent submissions and refunds, double revocation, cross-business direct SQL, attributable audit, state transitions); browser journey `weespas-frontend/e2e/finance.e2e.cjs` test 7 drives every remaining financial write through its screen (rail stub, reversal, correction, adjustment, chargeback), commissions `not_assessed`, no approval / Owner-decision / activation request | **Implemented** — see the M13 status. Limit: a Staff member's use of a delegation runs through the API, not a screen (no Staff duty profile holds `sales.order.read` under the empty bundles — OD-29); the pr tier runs the desktop project only | AC-13H-15, AC-13H-16 |
| PRE-1 Pre-existing PostgreSQL test failures on `58d874f` **and** `dc6d55b` | `A-postgres-compare/` | backup-credential RLS pin (shop-floor tables), previous-release seed through the current `User` model, old-install fixtures blocked by shop-floor dependencies on `weespas_doc_user()`, backup-restore guard count (erasure trigger declared), governance-migration table pin | Fixed (test-shape / declaration drift, no guard weakened) | — |

## 3. Shop Floor inventory (H13.1) — operations → rights → Commerce permission

| Operation (Weespas) | Commerce permission | Database right (`sfa`) | Tables written |
|---|---|---|---|
| presence list | `customers.presence.read` | — (no shop-floor row) | — |
| customer profile | `customers.profile.read` | — | — |
| conversations / messages read, mark read | `customers.conversation.read` | `read` | `sf_conversations` (the shop's read / delivered seq only) |
| reply | `customers.conversation.reply` | `reply` | `sf_messages` |
| prompt | `customers.prompt.send` | `prompt` | `sf_prompts` |
| call accept / decline | `customers.call.answer` | `answer` | `sf_calls` |
| call connected / end / signal (after accept) | `customers.call.manage` (since 2026-12-20; was conversation read — SF-4) | `manage` (the accepting member only) | `sf_calls` |
| attachments (member upload) | `customers.attachment.send` (since 2026-12-20) | `attach`; created quarantined; verdict by the scanner principal (SF-5) | `sf_attachments` |
| customer controls: block / unblock, end a conversation, report-and-block | `customers.control.manage` (since 2026-12-20; was reply / read) | `control` | `sf_blocks`, `sf_conversations`, `sf_calls`, `sf_prompts` |
| moderation | Weespas staff role | `sf_moderator()` | `sf_reports` |

## 4. Prepared read-only commands for the Owner / operator (matters B, C, D and AC-13H-10)

Run on the standing cluster **only by the Owner**, every session read-only:

```
export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'
dev/seed/standing.sh status                 # AC-13H-10: counts, link provenance, genuine admissions, financial tables, receipts
```

Matter B / C / D detail is printed by the same status run (references, held candidates); the evidence file is to be
kept under `~/.local/share/pe-evidence/<date>-standing-reconciliation/` and recorded with
`dev/audit/pe-audit record M13 --criterion AC-13H-10 --status … --evidence <file>`.
