# Weespas Business Suite — strategy, architecture and its place in M18 – M23

> **Owner direction of 2026-12-24** (transcribed below) integrated by engineering into the existing roadmap
> ([roadmap-m13-m23.md](roadmap-m13-m23.md), [implementation plan](implementation-plan-m13-m23.md)) **without a new
> milestone chain and without duplicating** work packages already planned. Acceptance criteria here are **PROPOSED**;
> approving M18 – M23 as governing scope and their criteria is the Owner's decision **OD-46** (open). Status lives in
> [`STATUS.md`](../insar-city-digital-twin/milestones/STATUS.md) only.

## 1. The direction (Owner, 2026-12-24 — transcribed)

Weespas becomes an **integrated Business Management and Commerce Platform** — the *Weespas Business Suite* — for
businesses of every size, used by **Owner, Manager and Staff**. A business adopts it **progressively**: it starts
with **POS, Inventory and Sales**, then adds **CRM, Accounting, People / HR, Marketing, Customer Support,
Procurement, BI / Analytics, Projects / Tasks** as it grows. The existing **boosting and promotions** stay; marketing
grows to **agent-assisted external marketing through controlled integrations with approvals**. **Affordability, fair
value and transparent pricing** are principles. **Commerce remains the shared business platform** with modular
domains — Business core, POS & Sales, Inventory, Procurement, CRM, Finance, People, Marketing, Customer Service,
Projects & Tasks, Analytics, Operations — on the **shared Commerce PostgreSQL with logical separation and strict
access boundaries**. **Independent platform capabilities remain independent**: Weespas Identity, the Twin, Mobility &
Relay, Notifications, the Agent Control Layer. Every capability is traceable in the capability register.
*"Start small. Operate effectively. Grow progressively."*

## 2. Architecture (decided — derived from the documents, Owner direction 2026-12-22)

| Decision | Rests on |
|---|---|
| **One Commerce service, one Commerce database.** Each domain is a package `commerce/domains/<domain>/` (models, services, routers) over the shared database; **no new database, scheduler or service**. Cross-domain reads go through the owning domain's service functions, never another domain's tables | the direction above; roadmap §2 ("reuse existing authorities"); CLAUDE.md §5 |
| **Logical separation = the database's own boundaries.** Every domain table is under forced row-level security with the business / shop scope of the existing permission engine; a domain that works across shops uses its own purpose role (the existing `commerce_ranking` / `commerce_staff` pattern); append-only records keep their guards | OD-27 (row security), OD-28 (purpose roles), M7 (verified principal) |
| **Roles are the existing ones.** Owner / Manager / Staff and their permissions come from the permission engine (`core/permissions.py`) and memberships; a module adds permissions to the catalogue, never a parallel role system | M8 / WP-C8; WD-26, WD-27 |
| **Progressive adoption = module enablement per business** on the M18-D control plane: a module is OFF / SIMULATION / PILOT / LIVE / SUSPENDED **per business**, refused by the backend when not enabled; enabling a module never moves data or grants permissions by itself | M18-D; WD-09; AC-18C-2 ("category alone activates nothing") |
| **Independent capabilities are called, not absorbed**: identity and sessions (Weespas), places and buildings (Twin), delivery (Mobility & Relay), messages (Notifications), agents (Agent Control Layer, M23). The suite never stores their authority | roadmap §2; M21 – M23 |
| **Pricing is shown before it applies.** A module's price and what it includes are shown where it is enabled; nothing is charged by engineering (fees and billing are Owner decisions — OD-64) | the affordability principle; no simulated sale is ever a payment (CLAUDE.md §2) |

## 3. Modules → milestones (no duplication: existing work packages are reused)

| Module | Adoption stage | Milestone | Existing work it builds on (reused) | New work (BS work package) |
|---|---|---|---|---|
| Business core (profile, branches, roles, module enablement) | start | **M18** | M7 businesses / branches, M8 permission engine, M18-D control plane | **M18-BS1** module registry and per-business enablement |
| POS & Sales | start | **M18** | M18-N Counter & Retail POS, M9 orders, M10 receipts | — (M18-N) + **M18-BS2** sales workspace on Desktop / Mobile |
| Inventory | start | **M18** | M9 inventory ledger, transfers, variants | **M18-BS2** (same workspace) |
| Analytics (operational) | start | **M18** | existing shop analytics, live viewers, WeesStock profile | **M18-BS3** owner / manager dashboards from existing records |
| Transparent pricing | start | **M18** | — | **M18-BS4** plan catalogue shown before enablement (no billing) |
| Procurement | operate | **M19** | M19 supplier network and procurement | — |
| CRM | operate | **M19** | followers, orders, reviews, contact visibility (consent) | **M19-BS1** customer records and segments that honour contact-visibility consent |
| Customer Support | operate | **M19** | shop floor (M12), order notices | **M19-BS2** support cases tied to orders / conversations |
| Projects & Tasks | operate | **M19** | memberships, permission engine | **M19-BS3** tasks assigned to staff, linked to orders / procurement |
| Finance / Accounting | operate | **M20** | M20 country-aware finance, tax, invoicing; M10 financial records | — |
| People / HR | operate | **M20** | memberships, shop floor duty profiles | **M20-BS1** staff records, shifts and attendance; payroll *preparation* (a payout is a financial operation under M20 approvals) |
| Operations (delivery) | grow | **M21 / M22** | Mobility, Relay | — (integration only) |
| Marketing (boosts, promotions, external) | grow | **M23** | boosts, promotions, flash sales, sponsored slots | **M23-BS1** agent-assisted external marketing through controlled integrations, every send approved by a person |
| BI / Analytics (advanced) | grow | **M23** | M18-BS3 | **M23-BS2** forecasting and recommendations under the Agent Control Layer (proposals only) |

## 4. Principles (each a review question for every BS work package)

1. **Start small** — a business can run on POS + Inventory + Sales alone; no module is a prerequisite of another
   except where data requires it (Finance needs Sales records, not the reverse).
2. **No orphaned capability** — backend → API → permission → screen → user action → observable result → a journey test.
3. **Same identity, same records, every surface** — Mobile and Desktop show one version of the business.
4. **Consent and contact visibility hold everywhere** — CRM never widens who sees a phone number.
5. **Money stays with the financial authority** — payroll, refunds and payouts are M20 financial operations.
6. **Agents propose, people decide** — external marketing and recommendations need a person's approval (M17-C8).
7. **Transparent value** — a price, and what it buys, is visible before anything is enabled.
8. **Development data is labelled** — every module is exercised on synthetic data first (two-tap rule).

## 5. Proposed acceptance criteria (PROPOSED — OD-46)

| ID | Work package | Criterion |
|---|---|---|
| AC-18BS-1 | M18-BS1 | A business enables and disables each module; a disabled module's API refuses (backend), its data stays intact, and enabling it grants no permission by itself |
| AC-18BS-2 | M18-BS1 | Every module and its permissions appear in the capability register with intended user, surface and acceptance evidence; none is backend-only |
| AC-18BS-3 | M18-BS2 | A new business runs a day of sales on POS + Inventory alone (Desktop and Mobile), with stock and receipts consistent across both surfaces |
| AC-18BS-4 | M18-BS3 | Owner and Manager dashboards show sales and stock figures equal to the underlying records; Staff see only what their duty profile allows |
| AC-18BS-5 | M18-BS4 | A module's price and inclusions are shown before enablement; nothing is charged without an Owner-approved fee schedule |
| AC-19BS-1 | M19-BS1 | CRM customer records and segments never show a contact detail the customer has not made visible to that shop |
| AC-19BS-2 | M19-BS2 | A support case is linked to its order or conversation, visible only to the business's permitted staff, and its outcome is recorded |
| AC-19BS-3 | M19-BS3 | Tasks are assigned only to members of the business, respect duty profiles, and link to their order or purchase |
| AC-20BS-1 | M20-BS1 | Staff records, shifts and attendance are business-private; payroll preparation produces figures, and any payout passes the M20 financial approvals |
| AC-23BS-1 | M23-BS1 | No external marketing message is sent without a person's approval of that exact message and audience; consent and opt-out are honoured |
| AC-23BS-2 | M23-BS2 | Forecasts and recommendations are proposals with their basis shown; none changes prices, stock or spend without a person |

## 6. Decisions this opens

| ID | Decision | Safe default |
|---|---|---|
| **OD-64** | Module pricing, fee schedule and what each plan includes | no module is charged; prices are not shown as offers until approved |
| OD-46 (existing) | Approval of M18 – M23 scope and criteria, including this plan | criteria stay PROPOSED; M18 starts from its engineering foundations |
