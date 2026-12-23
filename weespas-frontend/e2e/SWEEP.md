# UX sweep (`*.sweep.cjs`) — Playwright as an investigation instrument

Not an acceptance suite. The sweep drives the **production build** of this SPA against the real Weespas + Commerce
services on the disposable stack of `run-auth-e2e.sh`, looks at every route the way a user and an attacker would, and
**records** what it sees (JSON lines + screenshots). It asserts nothing about the product; a spec fails only when the
harness itself breaks. `playwright.config.cjs` matches `*.e2e.cjs` only, so the sweep never joins the acceptance
suites, `ci/test-e2e.sh` floors or the audit tool.

| File | What it records | Output (`$SWEEP_OUT`) |
|---|---|---|
| `sweep-world.cjs` | stages the world once per stack run, through the application's own APIs: a shop with 60 items (long names, no images, one item with 12 variants), 30 orders in mixed states, a 25-line basket, 40 posts, Owner / Manager / Staff, a property agent, an empty account, a rival tenant and a **hostile seller** whose every string is a script payload | cached beside the run's SMS outbox |
| `sweep-probes.cjs` | one visit's probes: console / page errors, failed and 4xx / 5xx requests, sideways overflow, what the dock / navbar cover, tap targets, truncated text, computed font families (and who wears the logo face), web-font status, images, forms, landmarks, LCP / CLS, axe | — |
| `routes.sweep.cjs` | every route of `src/App.tsx` × role (signed out, customer, Owner, Manager, Staff, empty account, agent, administrator) × 360 / 393 / 820 / 1280 / 1920 × light (+ sunset at 360 and 1280, reduced motion at 393), axe, a 20 s idle request count | `visits.jsonl`, `shots/` |
| `states.sweep.cjs` | failing API (500, aborted) and recovery, failing session check, offline action, slow 3G, forms, Back / Forward + scroll restoration, dialogs (name, focus, trap, Escape), keyboard-only journeys, 200 % / 400 % zoom and 200 % text | `states.jsonl` |
| `security.sweep.cjs` | headers / CSP / framing, where the session lives, stored + reflected script payloads, HTML / SVG uploads, open redirects and return-to, Back after sign-out, a second account in the same tab, changed ids in the page's own API calls, what each seller role's browser receives, force-enabled controls | `security.jsonl` |
| `perf.sweep.cjs` | per route (desktop, phone with the CPU slowed 4×): LCP, FCP, CLS, blocking time, requests / bytes by kind, JS and CSS shipped vs used, images; heap / DOM nodes / listeners over 50 navigations and 5 minutes on `/trade` | `perf.jsonl` |

## Running it

Always under the shared lock, lock **outside**, inside the private network namespace (CLAUDE.md §4):

```
export E2E_JWT_KEY_DIR=<a directory OUTSIDE the repository with a throwaway insar_jwt_{private,public}.pem>   # see dev/audit/browser.sh
export PE_SKIP_NPM_CI=1 PE_REPORTS=<evidence dir>/reports SWEEP_OUT=<evidence dir>/sweep
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-e2e.sh pr \
    --config "$PWD/weespas-frontend/e2e/playwright.sweep.config.cjs" routes.sweep.cjs security.sweep.cjs
```

(`run-auth-e2e.sh` passes the acceptance configuration first; Playwright uses the last `--config`.)

Knobs: `SWEEP_SCALE=smoke` (a small world), `SWEEP_ROLES=customer,owner`, `SWEEP_VIEWPORTS=p393,d1280`,
`SWEEP_IDLE=0` (skip the idle count), `PERF_RUNS=3`, `SWEEP_SOAK_MIN=5`.

Nothing leaves the namespace: a request to a public host (Google Fonts, map tiles) **fails** there and is recorded by
host under `external` — that failure is the evidence of the dependency, not a defect of the run.

The last full sweep and its report: `~/.local/share/pe-evidence/2026-12-22-hardening/ux-sweep/REPORT.md`.
The Twin client's sweep: `twin/e2e/SWEEP.md`.
