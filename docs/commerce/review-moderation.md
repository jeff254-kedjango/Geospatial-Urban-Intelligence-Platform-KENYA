# Review moderation and disputes (M13 / WP-C13, AC-C13-2)

> Engineering record of what is built. Specification: [15 §11](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance)
> items 5, 7, 8, 10, 11, 12. Criterion **AC-C13-2**: "A reported review enters moderation; a decision and its reason
> are in the audit log; a dispute follows the M13 workflow to a recorded outcome." Status lives only in
> [milestones/STATUS.md](../insar-city-digital-twin/milestones/STATUS.md).
>
> **OD-38** (reviews: unverified content, moderation, ranking, disputes) and **Q-06** (dispute SLA and adjudicator) are
> **OPEN Owner decisions**. Everything below is their **engineering safe default** — conservative and reversible. No
> choice here is the Owner's; the decision record is the
> [owner-decision register, update of 2026-12-21](../insar-city-digital-twin/m5-2/owner-decision-register.md#update--2026-12-21-od-38--q-06-safe-default-of-review-moderation-and-disputes-engineering-not-a-decision).
> The engineering threshold of AC-C13-2 is not Owner acceptance.

## 1. The workflow

| Step | Who | What happens | Where it is recorded |
|---|---|---|---|
| Report | any signed-in person except the reviewer | One report per person per review: a reason code (`abusive`, `false_or_misleading`, `personal_information`, `spam`, `other`) and an optional note (≤ 500). The first report opens the review's moderation case; later reports join it. **The review stays shown and keeps counting**, marked "Under review". | `review_reports` (append-only), `review_moderation_cases` |
| Decide | a platform moderator (Weespas `staff` / `admin` token — `require_staff`) | `hide` or `keep`, with a **required reason** (blank refused at the schema, the service and a CHECK). `hide` soft-hides the review: out of every public list and every rating (storefront, feed badge, shop profile, discovery, shop ranking); the row and its reports stay. A decision is final for its case. | the case row; **and** `business_identity_events` (event `review_moderation_decided`, actor = the moderator's verified subject, `actor_kind = platform`, detail: case, review, decision, **reason**, moderator role, report count, resulting visibility) — same transaction |
| Dispute | the party the decision went against: the **reviewer** of a hidden review; the **shop's seller account** of a kept one | Once per decision, with a statement (≤ 1000). The provisional first-response date — 30 days, 06 §7 "a provisional SLA … is a product decision (Q-06)" — is stored and shown as provisional; **nothing happens automatically** when it passes. | `review_disputes` |
| Outcome | a platform moderator **other than the one who decided** and never the person who disputed | `upheld` (the decision stands) or `overturned` (the visibility is reversed), with a **required reason**. Final. | the dispute row (+ the case's visibility); **and** `business_identity_events` (event `review_dispute_resolved`, with the reason and the resulting visibility) — same transaction |

**Why "stays visible, marked" and not "hidden pending review".** Both were offered as safe defaults. The visible-and-
marked option is the more conservative one here: hiding on a report would let any single report — a competitor, the
shop itself — suppress a verified-purchase review and change a rating with no person deciding, i.e. an automated
sanction (the DPIA's line for M12 reports: "no automated sanction"). Keeping it shown changes nothing until a named
moderator decides with a reason, and every decision is reversible on dispute. If the Owner chooses otherwise under
OD-38, the switch is one rule in `services/review_moderation.py` (`visible_clause`) and the report path.

**Ratings.** A hidden review counts nowhere it would be shown (OD-38's ranking part is open; the safe default is that
the displayed list and the displayed count agree). The WeesStock credit score (`services/credit_score.py`) is
unchanged — a private financial measure, not a displayed rating; recorded as a limitation.

## 2. The audit log — the existing one

Commerce has no "M13 general audit log" yet (M13-CORE is not built). The moderation actions use the **existing
append-only audit log of the business** — `business_identity_events` (models/business.py; append-only for every
runtime role, `ops/db/privileges.py` COMMERCE.append_only) — of the business whose shop's listing the review is
about. No second audit log was built. The business Owner reads these rows under the existing owner policy; platform
moderation reads and appends **only** the two moderation events (`core/rls_moderation.py`). The moderator's screen
shows the case's rows back from that table (`GET /moderation/review-cases/{id}` → `audit`).

The moderator identity in the row is the Commerce token's verified `sub` (RS256 + the Weespas session authority, as
every request). The database role is `commerce_staff`, which carries no per-person database assertion — the same level
as the existing staff comment moderation and sponsored-cap decisions (limitation, unchanged).

## 3. Identity exposure (OD-38 safe default)

Follows the existing review attribution (`schemas/review.py` `PublicReviewOut`): **no response to a party carries the
reviewer's account id, a reporter's account id or the moderator's account id**. A party learns what was decided and
why, and its own role on the case (reviewer / shop / reporter). The moderators' queue shows the review as the public
sees it, the report reasons and notes (not who reported) and, in the audit trail, the moderators' own subjects.

## 4. Data, migration, row security

| Table | Rows | Policies (PostgreSQL, `core/rls_moderation.py`) | Guards |
|---|---|---|---|
| `review_reports` | one per (review, reporter) | read: the reporter; staff. insert: the reporter, into the review's OPEN case (via the view) | append-only (`commerce_append_only`), registered |
| `review_moderation_cases` | one OPEN per review (partial UNIQUE) | read: opener, reporters, the reviewer, the shop's seller account; staff. insert: a person who is not the reviewer, open + undecided + not hidden, columns matching the review. update: staff only | `review_moderation_case_guard`: identity fixed, decision never rewritten, visibility = the decision, changed later only after an overturned dispute, no delete; no truncate |
| `review_disputes` | one per case | read: whoever reads the case. insert: the reviewer of a hidden / the shop of a kept review. update: staff only | `review_dispute_guard`: statement fixed, outcome never rewritten, the deciding moderator refused, no delete; no truncate |
| `business_identity_events` | (existing) | + staff: select / insert of `review_moderation_decided` / `review_dispute_resolved` as `platform` only | existing append-only |
| view `review_moderation_flags` | per review: `hidden`, `open_case_id` | owner-owned aggregate (not writable) | — |

**Migration** (additive, both engines): three new tables, created by `create_all`; the view and the SQLite triggers
with every `create_all`; on PostgreSQL the policies and guards by `apply_row_security`. No existing table gains a
column. Upgrade from the previous release (`078105d`) is tested on SQLite and PostgreSQL
(`tests/test_review_moderation_migration.py`: no row changed, the tables empty, every review still shown, idempotent,
schema parity with a fresh install).

## 5. API and screens

| Route | Access | Screen |
|---|---|---|
| `POST /reviews/{review_id}/reports` | `SELF` | Storefront → Reviews → **Report** (dialog: reason pills, optional note) — `components/moderation/ReviewReportDialog.tsx` |
| `GET /sellers/{id}/reviews` (`under_review` added) | `DISCOVERY` | Storefront review row: "Under review" chip |
| `GET /me/review-moderation`, `POST /me/review-moderation/{case_id}/dispute` | `SELF` | `/trade/reviews/moderation` — `pages/ReviewModerationPage.tsx` (linked from the seller console, My orders and the report dialog) |
| `GET /moderation/review-cases?view=open\|disputed\|decided`, `GET /moderation/review-cases/{id}`, `POST …/decision`, `POST /moderation/review-disputes/{id}/outcome` | `PLATFORM` (`require_staff`, the `commerce_staff` purpose role; 503 in production without it) | Staff dashboard → **Review moderation** — `components/moderation/ReviewModerationQueue.tsx` |

The e2e stack (`weespas-frontend/e2e/run-auth-e2e.sh`) now gives Commerce its staff credential
(`COMMERCE_STAFF_DATABASE_URL`), as production does.

## 6. Evidence and limitations

Checks (milestone file `M13.toml`, AC-C13-2): `tests/test_moderation.py`, `tests/test_disputes.py` (commerce-sqlite
and commerce-postgres), `tests/test_review_moderation_postgres.py` and `tests/test_review_moderation_migration.py`,
component tests, and the browser journey `weespas-frontend/e2e/review-moderation.e2e.cjs` (pr tier).

Limitations (stated, not hidden):

- **No screen writes a review** (capability register O-2 / CAP-014): the browser journey writes the review through the
  API as the buyer of a settled order. Unverified reviews and shop replies (15 §11 item 5) are not built (OD-38 open;
  `reputation.review.reply` stays planned).
- **Disputes by the shop** are the seller account's (the business Owner's) only; no Manager / Staff permission exists
  for it (the catalogue is OD-29's; nothing added).
- **Q-06**: the adjudicator is "another platform moderator" and the 30-day first response is displayed as provisional;
  no escalation, no SLA enforcement, no notification to the parties (they read their page).
- Moderator read access is not separately logged (as for M12 reports; DPIA residual).
