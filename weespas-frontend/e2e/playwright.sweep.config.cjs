// Playwright configuration of the UX SWEEP (*.sweep.cjs) — an INVESTIGATION instrument, not an acceptance suite:
// its specs record what a real browser sees on the disposable stack and never join the acceptance suites or the CI
// floors (the acceptance configuration matches *.e2e.cjs only). Run through the same stack runner, lock outside,
// inside the network namespace (see SWEEP.md):
//
//   flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-e2e.sh pr \
//       --config weespas-frontend/e2e/playwright.sweep.config.cjs routes.sweep.cjs
//
// (run-auth-e2e.sh passes its own --config first; Playwright uses the last one given.)
const base = require('./playwright.config.cjs');

module.exports = {
  ...base,
  testMatch: /.*\.sweep\.cjs$/,
  timeout: 3_600_000,
  use: { ...base.use, trace: 'off', screenshot: 'off', actionTimeout: 15_000, navigationTimeout: 45_000 },
  projects: [base.projects.find((p) => p.name === 'desktop')],
};
