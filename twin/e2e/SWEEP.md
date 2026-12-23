# UX sweep of the Twin web client (`twin.sweep.cjs`)

Not an acceptance suite: an investigation run of the Twin web client (`InSAR-Final-main/frontend`: the city workspace /
3D view with the building inspector, and the identity-review workbench) in a real browser on the throwaway stack of
`twin/e2e/stack.py` (SYNTHETIC fixture, TEST identities, TEST authority). It records and never judges; the acceptance
configuration (`playwright.config.cjs`, `*.e2e.cjs`) does not match it.

What it records (`$SWEEP_OUT/twin-*.jsonl`, `shots/`): every view × role (signed out, user, owner, staff,
administrator) × viewport with the probes of `weespas-frontend/e2e/sweep-probes.cjs`; the `?wt=` token (address bar,
history, storage, Referer, reload, Back, framing by a foreign origin); script payloads in an owner's statement and in
the URL parameters the client reads; a failing / slow twin API and recovery; bundle and load figures, frame times
while panning, heap / DOM nodes / listeners over view switches and 5 minutes on the 3D view; keyboard focus order.

```
export PE_SKIP_NPM_CI=1 PE_REPORTS=<evidence dir>/reports SWEEP_OUT=<evidence dir>/sweep
flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-twin-e2e.sh --web-build \
    --config playwright.sweep.config.cjs twin.sweep.cjs
```

`--web-build` serves the production bundle (plus the 3D view's test hook). Frame times here are software-rendered
(SwiftShader) on a shared host: exploratory, never P-07 / P-08 acceptance evidence (05 §1.2).
Knobs: `SWEEP_VIEWPORTS=p393,d1280`, `SWEEP_SOAK_MIN=5`.
