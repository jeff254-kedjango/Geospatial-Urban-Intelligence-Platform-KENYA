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
| SF-4 Nine capabilities not distinct | Commerce has 6 shop-floor permission keys; attachments, customer controls and moderation have no key of their own; the database knows 4 rights; call state changes after accept and conversation end use the `read` right | — | **OPEN (HARDEN)**: needs new Commerce permission keys (assignment to duty profiles stays OD-29, default deny), Weespas route mapping and per-right policies; the per-signal Commerce round-trip cost of requiring `call` on ICE trickle needs a design | AC-13H-4 |
| SF-5 Uploader can change its own attachment's scan state | `sfa_change` admits `uploader_user_id = U` (the scanner runs in the uploader's request) | — | **OPEN**: needs the scanner to run under a separate principal (worker) | AC-13H-5 |
| SEED-1 Rerun moved a shop before detecting a placement collision | `dev/seed/commerce.py` sent `PATCH /location` first | Placement read first; differing plan blocked ("never moves a shop") before any PATCH; API-confirmed point recorded and read back | Implemented; seed-geo test PASS (1/1) | AC-13H-9 |
| REF-1 Runtime credential produced "N unknown shops" as a result | `building_references.py` | `_visibility_refusal` (RLS on shops, no bypass, not the references purpose → refuse); all-unknown apply → `EXIT_REFUSED` "FAILED: none of the N entries…" | Implemented; Commerce sqlite 168/168, pg 65/65 | AC-13H-12 |
| ORIG-1 No per-record origin in Commerce | plan §1 | — | **OPEN** (OD-59 safe default: no new `PE_DATA_MODE`; origin from the existing taps) | AC-13H-17 |
| FIN-1 Financial hardening / usability on the development tap | plan §1 | finance browser journey rerun (storefront acceptance item A) | Partially evidenced; criteria not yet wired | AC-13H-15, AC-13H-16 |
| PRE-1 Pre-existing PostgreSQL test failures on `58d874f` **and** `dc6d55b` | `A-postgres-compare/` | backup-credential RLS pin (shop-floor tables), previous-release seed through the current `User` model, old-install fixtures blocked by shop-floor dependencies on `weespas_doc_user()`, backup-restore guard count (erasure trigger declared), governance-migration table pin | Fixed (test-shape / declaration drift, no guard weakened) | — |

## 3. Shop Floor inventory (H13.1) — operations → rights → Commerce permission

| Operation (Weespas) | Commerce permission | Database right (`sfa`) | Tables written |
|---|---|---|---|
| presence list | `customers.presence.read` | — (no shop-floor row) | — |
| customer profile | `customers.profile.read` | — | — |
| conversations / messages read, mark read, end conversation | `customers.conversation.read` | `read` | `sf_conversations` (state, read / delivered seq), `sf_calls` (end on conversation end) |
| reply, shop-side block | `customers.conversation.reply` | `reply` | `sf_messages`, `sf_blocks` |
| prompt | `customers.prompt.send` | `prompt` | `sf_prompts` |
| call accept / decline | `customers.call.answer` | `answer` | `sf_calls` |
| call connected / end / signal (after accept) | `customers.conversation.read` (SF-4) | `read` or `answer` | `sf_calls` |
| attachments | (none — SF-4) | via conversation visibility; uploader | `sf_attachments` |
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
