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
| B | One shop linked to an identity other than its own placement candidate | Requires read-only inspection of the standing databases (run `75ba61c48a00fe88`). This session has no standing credentials (`dev/dev.env` absent) and must not use backup credentials | One development link may point at the wrong development identity (development data only; no genuine identity involved) | **Owner/operator**: run the prepared read-only query (§4) — done 2026-12-21; resolution authority is OD-60 (AGREED 2026-12-21: existing Twin review workflow; the existing cases are preserved, not resolved) | *2026-12-19:* NOT VERIFIED — prepared, not run. **2026-12-21: INVESTIGATED AND CLOSED (§5, case 3)** — shop `490fb03d-cc64-5efc-a778-3684578855a4`: placement candidate held, point inside one active identity, linked to that identity; both provenances kept. Nothing was written; no `shops.wsp_id` change | AC-13H-13 |
| C | Two Twin candidates held (`geometry_matches_an_existing_asset`) | as B | Two shops cannot be linked until review | Owner/operator (read-only query, §4); OD-60 for any resolution | *2026-12-19:* NOT VERIFIED. **2026-12-21: INVESTIGATED AND CLOSED (§5, cases 1 and 2)** — both stay held as intentional synthetic review cases; no forced registration; future review through the existing Twin review workflow (OD-60, AGREED 2026-12-21) | AC-13H-13 |
| D | One ambiguous, one unresolved shop reference | as B; these are legitimate outcomes | none (they stay unlinked) | none to keep them unlinked | Kept unlinked; the reference CLI now fails loudly when it cannot see the shops (H13-REF) instead of reporting "unknown". **2026-12-21: INVESTIGATED AND CLOSED (§5, cases 4 and 5)** — the ambiguous shop has two active identities containing its point, the unresolved shop none | AC-13H-12, AC-13H-13 |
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

*2026-12-21:* the read-only inspections were made (every session `default_transaction_read_only=on`, `database_writes: 0`
in each evidence file); the results are §5 (AC-13H-13) and §6 (AC-13H-10). The historical seed was **not** rerun.

<a id="5-identity-investigation-ac-13h-13--matters-b-c-and-d-closed"></a>

## 5. Identity investigation (AC-13H-13) — matters B, C and D: closed

**Investigation closed 2026-12-21. The exceptions themselves stay exactly as they are** — they are legitimate outcomes
of a synthetic run, not defects, and their remaining held / unlinked / mismatched states are **not** investigation
failures. Authority for any future review: OD-60, **AGREED by the Owner 2026-12-21** — the existing Twin review
workflow and authorised reviewer permissions, audited; these five cases are preserved without forced registration or
resolution ([owner-decision register](../m5-2/owner-decision-register.md#update-2026-12-21-od-21-od-59-od-60-agreed)).

Evidence (standing cluster `127.0.0.1:5433`, read-only sessions, 0 writes; seed run `75ba61c48a00fe88`; development
processing run `m4run-7d5f2ec7905fd8ad`, run no. 1; placement source run `m4run-315a9a014dfc261d`):

- `~/.local/share/pe-evidence/2026-12-21-audit/M13/AC-13H-13-geometry-inspection.json` — Twin (`twin_api`, read-only),
  inspected 2026-12-21T18:59:55Z: geometry of each candidate against the active identities, the issuance-guard rule
  that blocks it, the registration report.
- `~/.local/share/pe-evidence/2026-12-21-audit/M13/AC-13H-13-case-records-224852.json` — Commerce (`commerce_app`,
  read-only) and Twin (`twin_api`, read-only), inspected 2026-12-21T19:48:52Z: the three case shops by id, the two held
  candidates' review records, the four identities involved.

Every record is **synthetic**: the shops are `simulated_development_placement` rows of the seed run, the identities
have `origin_class = simulated`, the candidates are `provisional_candidate_not_a_permanent_identity`. Genuine admitted
building identities in the run: 0 (§6).

### 5.1 The four exception categories and the five cases

| # | Category | Stable record ids | What the evidence shows | State kept | Why it is not forced |
|---|---|---|---|---|---|
| 1 | **Held candidate** (matter C) — Nakuru | Twin candidate `m4cand:2ec7905fd8ad:ed26f529a78e9eeb2bd6` (source candidate `m4cand:9a014dfc261d:1c548236250de94c39a2`, tile `tiles/r2113230.glb`, area 183.0 m², geometry sha256 `661f909c…f9b84`) | Registration outcome `not_registered`, reason `held_for_review: geometry_matches_an_existing_asset`. The issuance guard blocks it on rule **R3_containment** against active identity `wsp:building:01MA500XAS8CKG93JK3YCPTQYQ` (25.1 m², source candidate `…ce8cad60968413eb4ec3`): overlap 15.7 m² = 62.5 % of the smaller footprint, IoU 0.082, centroid distance 8.7 m, Hausdorff 16.3 m, `geometry_conflict: true`, band `review_band`. Review record: `review_required: true`, `review_state: unreviewed`, reason `review_band_link_to_other_candidate` | **Held.** Not registered (`held_candidates_registered_as_assets: 0`) | A **material geometry conflict**: a 183 m² candidate that covers most of a 25 m² active identity is neither the same building nor clearly a different one. Registering it would mint a second identity over an existing one |
| 2 | **Held candidate** (matter C) — Nairobi | Twin candidate `m4cand:2ec7905fd8ad:abcc8fb11d5275342517` (source candidate `m4cand:9a014dfc261d:a614b78d6dcd46ca1eb8`, tile `tiles/r3020223.glb`, area 107.9 m², geometry sha256 `25f41f0b…68615`) | Registration outcome `not_registered`, reason `held_for_review: geometry_matches_an_existing_asset`. Blocked on rule **R3_containment** against active identity `wsp:building:01MA5023XJQ044YF5PHGTNEHRR` (33.2 m²): overlap 27.4 m² = 82.6 % of the smaller footprint, IoU 0.241, centroid distance 4.1 m, Hausdorff 7.4 m, `geometry_conflict: true`. That identity is **already represented by an identical geometry**: its own candidate `m4cand:2ec7905fd8ad:5aabe8d907ba96997e01` (source `…6c6e40bc5bd7e4fbb8cf`) is `registered` (`resolved_by: admission`), `geometries_equal: true`, IoU 1.0, rule R1_iou_and_centroid — so a further registration over that footprint is refused by the guard. Review record: `review_required: true`, `review_state: unreviewed` | **Held / unregistered.** | The existing active identity already represents the building at that location; the held candidate overlaps it without being equal to it (see the note below) |
| 3 | **Mismatched link** (matter B) | Shop `490fb03d-cc64-5efc-a778-3684578855a4` ("Jua Bakery (demo 00368) — location 5", KE-30, point −1.2476008, 36.8863684) | **Placement provenance:** `placement_candidate_id = m4cand:9a014dfc261d:a614b78d6dcd46ca1eb8` (the held candidate of case 2), label `simulated_development_placement`. **Linked identity provenance:** `wsp_id = wsp:building:01MA5023XJQ044YF5PHGTNEHRR`, `building_identity_status = linked`, checked 2026-12-19T15:02:32+03:00; that identity's development candidate is `…6c6e40bc5bd7e4fbb8cf`. **Cause:** the shop's own placement candidate was held (case 2) and has no identity; the shop's point lies inside the held candidate **and** inside the active identity's footprint (`shop_point_inside_candidate: true`, `shop_point_inside_existing_asset: true`), and that identity is the only active footprint containing the point, so the reference workflow linked it by containment | **Linked, recorded as an exception.** Both provenances preserved as stored | The link is a point-in-footprint result of the reference workflow, not a nearest-building match; rewriting `shops.wsp_id` or the placement candidate to make them agree would manufacture a match |
| 4 | **Ambiguous reference** (matter D) | Shop `f2e142ac-2725-5ed8-ad7a-04df0830abae` ("Shamba Pharmacy (demo 00914) — location 2", KE-30, point −1.2764772, 36.9190492; placement candidate `m4cand:9a014dfc261d:34632997215db7fc259f`) | `wsp_id: null`, `building_identity_status = ambiguous`. **Two active identities contain its point:** `wsp:building:01MA5026PV7WXBMD9E6PE3BDAS` (80.1 m², candidate `…34632997215db7fc259f`) and `wsp:building:01MA5045VR5YF0NBW6EJP9HHZG` (67.2 m², candidate `…85cfb00d71a0da5a31db`) | **Unlinked.** | Choosing one of two containing identities would be a guess |
| 5 | **Unresolved reference** (matter D) | Shop `3db198bc-9569-5fb1-8a79-7f2bd896e6ac` ("Tumaini Electronics (demo 00021) — location 2", KE-31, point −0.2966087, 35.9585012; placement candidate `m4cand:9a014dfc261d:1c548236250de94c39a2` — the held candidate of case 1) | `wsp_id: null`, `building_identity_status = unresolved`. **No active footprint contains its point** (`unresolved_point_active_building_matches: []`): its own candidate is held and the overlapping identity `…01MA500XAS8CKG93JK3YCPTQYQ` does not contain the point | **Unlinked.** | There is no identity to link to; fabricating one, or taking the nearest building, is forbidden |

Run totals from the same read (`run_shop_link_summary`): linked 4,998 · ambiguous 1 · unresolved 1 (5,000 shops). The
three case shops have 0 `shop_building_reviews` and 0 `building_events`.

**Note on case 2 (recorded as the evidence states it).** The identical geometry in the Nairobi evidence is the pair
*candidate `…5aabe8d907ba96997e01` ≡ identity `…01MA5023XJ…`* (IoU 1.0) — that candidate **is registered**; it is the
identity. The **held** Nairobi candidate `…abcc8fb11d5275342517` is not geometrically identical to that identity: it is
a larger footprint (107.9 m² against 33.2 m²) that contains 82.6 % of it. It stays unregistered because an existing
identity already represents the building there and the guard classes the overlap as a conflict for review, not because
the two geometries are equal.

### 5.2 What was not done (and is asserted by the evidence)

- **No write of any kind**: both evidence files record `database_writes: 0` under read-only sessions; no
  `shops.wsp_id` value was changed, in either direction, to manufacture a match.
- **No identity fabricated, none registered by force**: `held_candidates_registered_as_assets: 0`; no review decision
  was written (`review_state` of both held candidates remains `unreviewed` in the Twin — a decision there belongs to an
  authorised reviewer in the existing review workflow, OD-60).
- **No nearest-building matching** was introduced, in the investigation or in code.
- The software rules that keep these outcomes are tested on disposable databases: AC-13H-9 (a rerun never moves a
  shop), AC-13H-12 (reference export / apply refuse instead of guessing), AC-13H-17 (mismatched origins refused).

### 5.3 Limits

Read-only inspection of development data on the standing cluster; nothing here is real-data evidence. The Identity
Verification screen was **not** opened against the standing data in this record — the stable ids above come from the
database reads. The Twin review records of the two held candidates are unchanged (unreviewed): the investigation is an
engineering record, not a reviewer's decision.

<a id="6-reconciliation-of-run-75ba61c48a00fe88-ac-13h-10"></a>

## 6. Reconciliation of run `75ba61c48a00fe88` (AC-13H-10)

Read-only, against the databases (not the manifest), 2026-12-21. Evidence:
`~/.local/share/pe-evidence/2026-12-21-audit/M13/AC-13H-10-reconciliation-213358.json` (Commerce session
`commerce_migrator` → `commerce_owner`, `read_only: on`, not superuser, no BYPASSRLS; database marker
`pe-demo-seed:development`; `database_writes: 0`). **The historical seed was not rerun and the 20,000 sales were not
replayed.**

| Item | Reconciled value | Note |
|---|---|---|
| Businesses / shops / listings / orders of the run | 1,000 / 5,000 / 25,000 / 40,000 | other rows in the same tables (72 / 64 / 135 / 6) are not of this run |
| Synthetic accounts (provenance rows) | 36,000 | |
| Placements (`dev_shop_placements`) | 5,000 of 5,000 planned | every point inside its county and inside its footprint; 0 shop points differ from the placement point |
| Candidate footprints selected | 4,501 (499 shared by more than one shop) | |
| **Synthetic / development building identities** | **4,499** (`asset` 4,499 · `identity_admission` 4,499 · `wsp_identity_ledger` 4,499) | development-pathway identities, origin class `simulated`. The 4,499 `identity_admission` rows are **development-policy** admissions of those synthetic identities |
| **Genuine building identity admissions** | **0** (`genuine_admitted_building_identities: 0`, `real_evidence_admissions: 0`) | no synthetic identity is, or is counted as, a genuine admission |
| **Linked shops** | **4,998** (`shop_building_link` provenance 4,998; Mombasa 640, Nairobi 1,804, Nakuru 2,554) | 4,997 linked to the identity of their own placement candidate; **1 linked to another identity** — the separate identity discrepancy of **AC-13H-13** (§5, case 3); 2 unlinked (§5, cases 4 and 5) |
| **Offers** | **1,272** (all attached to listings of the run) | **Source-document discrepancy:** source 07 reports 5,000 offers; the deterministic seed code, the manifest and the database agree on 1,272. The source figure is wrong; nothing was changed to match it |
| **Simulated sales** | **20,000** (`dev_simulated_sales`, all `simulated_paid`) | development records only. **No genuine financial activation:** `financial_records` 0, `financial_delegations` 0, `receipt_outbox` 0, `shop_receipts` 0; no order of the run carries a financial state |
| **Pre-existing receipts** | **250** (`receipts`, legacy) | present; current content fingerprint sha256 `56bb551f44eb2ee0f1acfb6c4ce213fc062903fb86bf98dfee7c0b46619b044d`. **No pre-run content fingerprint exists** (`historical_pre_run_fingerprint_found: false`), so byte-for-byte preservation since before the run cannot be proven — only that all 250 are present and that the run's own tables wrote none |
| Building reviews / events of seeded shops | 0 / 0 | |
| Database writes by the reconciliation | 0 | |

Status: **PASS WITH LIMITATIONS** (recorded by `dev/audit/pe-audit record M13 --criterion AC-13H-10 …`; live status in
[`STATUS.md`](../milestones/STATUS.md)). Limitations: development data only; the receipts' pre-run fingerprint is
absent; the source-07 offer figure is discrepant; one identity link is the AC-13H-13 exception.
