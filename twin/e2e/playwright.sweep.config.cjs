// Playwright configuration of the UX SWEEP of the Twin web client (*.sweep.cjs) — an INVESTIGATION instrument, not
// an acceptance suite (the acceptance configuration matches *.e2e.cjs only; CI never runs this). Same throwaway stack:
//
//   flock "${PE_TEST_LOCK:-$HOME/.local/share/pe-test-coordination/host-wide.lock}" ci/netns.sh ci/test-twin-e2e.sh --web-build \
//       --config playwright.sweep.config.cjs twin.sweep.cjs
//
// (--web-build: the PRODUCTION bundle + the 3D view's test hook, so sizes and headers are those of a build.)
const base = require('./playwright.config.cjs');

module.exports = {
  ...base,
  testMatch: /.*\.sweep\.cjs$/,
  timeout: 1_800_000,
  use: { ...base.use, trace: 'off', screenshot: 'off', navigationTimeout: 60_000 },
};
