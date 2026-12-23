// Performance of /trade, before → after the 2026-12-20 redesign — MEASUREMENT, not a gate (no budget is approved).
// Run through run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh): the real Weespas and Commerce APIs, disposable
// PostgreSQL, production builds.
//
// Two builds of the frontend are measured on the SAME stack and the SAME seeded data:
//   after   the build under test (E2E_DIST, built by run-auth-e2e.sh from this tree);
//   before  when TRADE_PERF_BEFORE_DIR names a copy of weespas-frontend at the base commit (with its node_modules),
//           it is built here with the same API / media origins.
// Both are served to the browser the same way — every request to the web origin that is not an API call is answered
// from the build's files (Playwright routing; the API calls go to the real services) — so neither has a serving
// advantage, and the page origin (CORS, cookies, storage) is the same for both. A page answered by routing has no
// loopback address of its own, so Chromium's Local Network Access check would block its calls to the loopback APIs;
// this spec therefore launches its own Chromium with that check off — for BOTH builds alike.
//
// Per build and profile (desktop 1440 × 900; phone Pixel 5 with the CPU slowed 4×), PERF_RUNS cold loads:
//   load      time to the first VISIBLE post and to the first VISIBLE product card, LCP, CLS (+ what moved),
//             long tasks / blocking time, DOM size
//   network   requests and bytes by kind (js, css, api, media, …) and the API paths asked for
//   use       frame pacing while scrolling the page down and back
// Output: <E2E output>/trade-perf.json (medians + every run).
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect, devices, chromium } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });
test.setTimeout(1_800_000);

const RUNS = Number(process.env.PERF_RUNS || 3);
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const PROFILES = [
  { name: 'desktop', options: { viewport: { width: 1440, height: 900 } }, cpu: 1 },
  { name: 'phone', options: { ...devices['Pixel 5'] }, cpu: 4 },
];
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.png': 'image/png',
  '.webp': 'image/webp', '.woff2': 'font/woff2', '.json': 'application/json', '.ico': 'image/x-icon', '.webmanifest': 'application/manifest+json' };
const S = { report: { runs: RUNS, builds: {} } };

/** Answer the page (navigations) and the build's own files from `dist`; anything else goes to the real servers. */
async function serveFrom(ctx, dist) {
  const web = new URL(process.env.E2E_WEB_URL);
  await ctx.route((url) => url.origin === web.origin, (route) => {
    const req = route.request();
    const u = new URL(req.url());
    const file = path.join(dist, decodeURIComponent(u.pathname));
    if (req.resourceType() === 'document') {
      return route.fulfill({ status: 200, body: fs.readFileSync(path.join(dist, 'index.html')), contentType: 'text/html' });
    }
    if (file.startsWith(dist) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      return route.fulfill({ status: 200, body: fs.readFileSync(file), contentType: TYPES[path.extname(file)] || 'application/octet-stream' });
    }
    return route.continue();
  });
}

/** performance.now() of the first frame in which an element matching `selector` is laid out (has a box — not hidden
 *  by display:none; it may be below the fold, as the phone timeline's first post is by design). */
async function whenVisible(page, selector, timeout = 90_000) {
  const handle = await page.waitForFunction((s) => {
    for (const el of document.querySelectorAll(s)) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden') return performance.now();
    }
    return 0;
  }, selector, { polling: 'raf', timeout });
  return Math.round(await handle.jsonValue());
}

async function open(browser, profile, dist) {
  const ctx = await consentedContext(browser, { ...profile.options, ...locatedAt(S.point), storageState: S.state });
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  await serveFrom(ctx, dist);
  const page = await ctx.newPage();
  await page.addInitScript(P.installObservers);
  if (profile.cpu > 1) {
    const cdp = await ctx.newCDPSession(page);
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: profile.cpu });
  }
  return { ctx, page, net: P.recordNetwork(page) };
}

const medians = (runs, keys) => Object.fromEntries(keys.map((k) => [k, P.median(runs.map((r) => k.split('.').reduce((o, p) => (o == null ? o : o[p]), r)))]));

test.beforeAll(async ({ browser }) => {
  S.owner = await makePerson('tperf-owner');
  S.customer = await makePerson('tperf-customer');
  S.point = newPoint();
  const biz = await createBusiness(S.owner, 'Soko la Trade', 2, S.point);
  const api = await commerceApi(S.owner);
  const ids = [];
  for (const shop of biz.shops) {
    for (let i = 0; i < 12; i += 1) {
      const it = await ok(await api.post(`shops/${shop.id}/catalogue/items`, { data: { title: `Bidhaa ${shop.name.slice(-1)}${i + 1}`, description: 'Synthetic item (development data).', price_cents: 5000 + i * 300, stock_qty: 30 } }), 201);
      await ok(await api.post(`shops/${shop.id}/catalogue/items/${it.id}/publish`, { data: {} }));
      ids.push(String(it.id));
    }
  }
  for (const id of ids.slice(0, 3)) await ok(await api.post('boosts', { data: { target_type: 'listing', target_id: id, tier: 'mtaa', duration_seconds: 7200 } }), 201);
  for (const id of ids.slice(3, 6)) await ok(await api.post(`listings/${id}/flash-sale`, { data: { flash_price_cents: 1000, duration_seconds: 3600 } }));
  await api.dispose();
  for (const tag of ['tperf-poster-a', 'tperf-poster-b']) {
    const poster = await makePerson(tag);
    const p = await commerceApi(poster);
    for (let i = 0; i < 8; i += 1) await ok(await p.post('posts', { data: { body: `${tag} post ${i + 1} — development data`, lat: S.point.lat, lng: S.point.lng } }), 201);
    await p.dispose();
  }

  S.builds = { after: process.env.E2E_DIST };
  const before = process.env.TRADE_PERF_BEFORE_DIR;
  if (before) {
    const out = fs.mkdtempSync(path.join(os.tmpdir(), 'trade-perf-before-'));
    execFileSync(process.execPath, [path.join(before, 'node_modules/vite/bin/vite.js'), 'build', '--outDir', out, '--emptyOutDir', '--logLevel', 'warn'], {
      cwd: before, stdio: 'inherit',
      env: { ...process.env, VITE_API_BASE_URL: process.env.E2E_API_URL, VITE_MEDIA_ORIGINS: process.env.E2E_MEDIA_URL, WEESPAS_ALLOW_LOOPBACK_BUILD: '1' },
    });
    S.builds.before = out;
  }
  S.report.buildsMeasured = Object.keys(S.builds);

  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.waitForLoadState('networkidle').catch(() => {});
  S.state = await ctx.storageState();
  await ctx.close();
});

test.afterAll(async () => { writeEvidence('trade-perf.json', S.report); });

test('/trade: load, network and scrolling — before and after', async () => {
  const browser = await chromium.launch({ args: ['--disable-features=LocalNetworkAccessChecks,BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessSendPreflights'] });
  // A post card (the timeline / feed) and a product card (Quick Buys / Flash Sales / Trending) — both builds' classes.
  const marks = {
    firstPost: '[data-testid="product-card"]',
    firstProduct: '[data-testid="quick-buy-card"], [data-testid="flash-sale-card"], .quick-buy-card, .flash-sale-card, [data-testid="trending-card"], [data-testid="trending-pill"]',
  };
  for (const [build, dist] of Object.entries(S.builds)) {
    const out = S.report.builds[build] = {};
    for (const profile of PROFILES) {
      const runs = [];
      for (let i = 0; i < RUNS; i += 1) {
        const { ctx, page, net } = await open(browser, profile, dist);
        await page.goto('/trade', { waitUntil: 'commit' });
        const result = {};
        // A mark that never appears is recorded as null (the base build shows no product card on a phone at all —
        // its product rails are not laid out below 1101 px).
        for (const [name, selector] of Object.entries(marks)) result[name] = await whenVisible(page, selector, 30_000).catch(() => null);
        await page.waitForLoadState('networkidle').catch(() => {});
        await page.waitForTimeout(800);
        await net.settle();
        const vitals = await page.evaluate(() => ({ ...window.__perf, dom: document.querySelectorAll('*').length }));
        Object.assign(result, {
          lcp: Math.round(vitals.lcp), lcpElement: vitals.lcpElement, cls: Math.round(vitals.cls * 1000) / 1000,
          shifts: vitals.shifts.filter((s) => s.value >= 0.005), longTasks: vitals.longTasks, blocking: Math.round(vitals.blocking),
          dom: vitals.dom, network: P.summarise(net.log),
        });
        if (i === 0) {
          result.apiPaths = [...new Set(net.log.filter((r) => r.kind === 'api').map((r) => `${r.method} ${r.path.replace(/[0-9a-f]{8}-[0-9a-f-]{27,}/g, ':id')}`))].sort();
          result.layout = await P.layoutAudit(page, '#root');
        }
        result.scroll = await P.scrollFrames(page);
        runs.push(result);
        await ctx.close();
      }
      out[profile.name] = {
        median: medians(runs, ['firstPost', 'firstProduct', 'lcp', 'cls', 'longTasks', 'blocking', 'dom', 'scroll.p95', 'scroll.slowShare',
          'network.requests', 'network.bytes', 'network.js.requests', 'network.js.bytes', 'network.css.bytes', 'network.api.requests', 'network.media.requests']),
        runs,
      };
    }
  }
  await browser.close();
  expect(S.report.builds.after.phone.median.firstPost).not.toBeNull();
});
