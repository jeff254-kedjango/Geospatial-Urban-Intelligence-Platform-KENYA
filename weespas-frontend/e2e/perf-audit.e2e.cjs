// Layout and performance audit of the storefront and the home page (2026-12-20) — MEASUREMENT, not a gate.
// Run through run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh): the production build, the real Weespas and
// Commerce APIs, disposable PostgreSQL. No budget is asserted here (none is approved): the figures are written to
// <E2E output>/perf-audit.json so a change can be reported as before → after. What IS asserted elsewhere:
// storefront-visit.e2e.cjs (layout, stacking) and home-feed.e2e.cjs (home page).
//
// Per page and per profile (desktop 1440 × 900; phone Pixel 5 with the CPU slowed 4×), PERF_RUNS cold loads:
//   load      time to the page's identity and to its first item / card, LCP, CLS, long tasks, DOM size
//   network   requests and bytes on the wire by kind, and every API path the page asked for
//   use       the slowest interaction (Event Timing) for opening the branch picker; frame pacing while scrolling
//   layout    what is cut off sideways, what slides sideways, and whether the open branch list is on top
const fs = require('fs');
const path = require('path');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });
test.setTimeout(900_000);

const RUNS = Number(process.env.PERF_RUNS || 5);
const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'perf-audit');
fs.mkdirSync(SHOTS, { recursive: true });
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const PROFILES = [
  { name: 'desktop', options: { viewport: { width: 1440, height: 900 } }, cpu: 1 },
  { name: 'phone', options: { ...devices['Pixel 5'] }, cpu: 4 },
];
const S = { report: { runs: RUNS, pages: {} } };

async function open(browser, profile) {
  const ctx = await consentedContext(browser, { ...profile.options, ...locatedAt(S.point), storageState: S.state });
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  const page = await ctx.newPage();
  await page.addInitScript(P.installObservers);
  if (profile.cpu > 1) {
    const cdp = await ctx.newCDPSession(page);
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: profile.cpu });
  }
  return { ctx, page, net: P.recordNetwork(page) };
}

/** One cold load of `url`: marks, vitals, network. */
async function load(browser, profile, url, marks) {
  const { ctx, page, net } = await open(browser, profile);
  await page.goto(url, { waitUntil: 'commit' });
  const at = {};
  for (const [name, selector] of Object.entries(marks)) at[name] = await P.whenPresent(page, selector);
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.waitForTimeout(600);
  await net.settle();
  const vitals = await page.evaluate(() => ({ ...window.__perf, dom: document.querySelectorAll('*').length }));
  return { ctx, page, net, result: { ...at, lcpElement: vitals.lcpElement, shifts: vitals.shifts.filter((s) => s.value >= 0.005), lcp: Math.round(vitals.lcp), cls: Math.round(vitals.cls * 1000) / 1000, longTasks: vitals.longTasks, blocking: Math.round(vitals.blocking), dom: vitals.dom, network: P.summarise(net.log) } };
}

const medians = (runs, keys) => Object.fromEntries(keys.map((k) => [k, P.median(runs.map((r) => k.split('.').reduce((o, p) => (o == null ? o : o[p]), r)))]));

test.beforeAll(async ({ browser }) => {
  S.owner = await makePerson('perf-owner');
  S.customer = await makePerson('perf-customer');
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Soko la Perf', 4, S.point);
  [S.shop] = S.business.shops;
  const api = await commerceApi(S.owner);
  const week = { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '08:00', closes: '20:00' })) };
  for (const shop of S.business.shops) {
    await ok(await api.patch(`shops/${shop.id}/settings`, { data: { delivery_offered: true, preparation_minutes: 15 } }));
    await ok(await api.put(`shops/${shop.id}/hours`, { data: week }));
    await ok(await api.patch(`shops/${shop.id}/branch/profile`, { data: { description: 'Fresh food cooked every morning, groceries and household goods — collection or delivery around the estate.' } }));
    // every branch sells something, so the storefront lists all four; the first carries a catalogue of 24
    const count = shop.id === S.shop.id ? 24 : 1;
    for (let i = 0; i < count; i += 1) {
      const item = await ok(await api.post(`shops/${shop.id}/catalogue/items`, { data: { title: `Bidhaa ${String(i + 1).padStart(2, '0')} ${shop.name.slice(-1)}`, description: 'Synthetic item for the audit.', price_cents: 5000 + i * 250, stock_qty: 30 } }), 201);
      await ok(await api.post(`shops/${shop.id}/catalogue/items/${item.id}/publish`, { data: {} }));
    }
  }
  await api.dispose();

  // Home page: eight ordinary listings of one agent (synthetic, no photos), one of them with a public floor plan.
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  const agent = await h.signUpViaApi(h.newPerson('perf-agent'));
  const admin = await h.adminApi();
  expect((await admin.patch(`admin/users/${agent.id}/roles`, { data: { roles: ['user', 'agent'] } })).status()).toBe(200);
  await admin.dispose();
  const wee = await h.apiContext(agent.token);
  S.listings = [];
  for (let i = 0; i < 8; i += 1) {
    const created = await wee.post('properties', { data: {
      title: `Perf flat ${i + 1} in Kilimani`, description: 'Two bedrooms, a balcony and parking. Synthetic listing for the audit.',
      price: 40000 + i * 2500, currency: 'KES', listing_type: i % 2 ? 'sale' : 'rent', category: 'apartment', bedrooms: 1 + (i % 3),
      location_name: 'Kilimani', latitude: S.point.lat + i * 0.002, longitude: S.point.lng + i * 0.002,
    } });
    expect(created.status(), await created.text()).toBe(201);
    S.listings.push((await created.json()).id);
  }
  const plan = await wee.post(`properties/${S.listings[0]}/documents`, { multipart: {
    file: { name: 'plan.png', mimeType: 'image/png', buffer: P.floorPlanPng() }, kind: 'floor_plan', title: 'Ground floor', visibility: 'public', acknowledged: 'true',
  } });
  expect(plan.status(), await plan.text()).toBe(201);
  await wee.dispose();

  // one sign-in, reused by every cold load
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.waitForLoadState('networkidle').catch(() => {});
  S.state = await ctx.storageState();
  await ctx.close();
});

test.afterAll(async () => {
  writeEvidence('perf-audit.json', S.report);
});

test('storefront: load, network, interaction, scrolling and layout', async ({ browser }) => {
  const url = `/shop/${S.shop.sellerId}`;
  const marks = { identity: '[data-testid="storefront-name"]', firstItem: '[data-testid="shop-item"]' };
  const out = S.report.pages.storefront = {};
  for (const profile of PROFILES) {
    const runs = [];
    for (let i = 0; i < RUNS; i += 1) {
      const { ctx, page, net, result } = await load(browser, profile, url, marks);
      // use: open the branch picker (the slowest event of the press), then scroll the page
      await page.evaluate(() => { window.__perf.slowestEvent = 0; window.scrollTo(0, 0); });
      const picker = page.getByTestId('branch-picker');
      if (await picker.count()) {
        await picker.scrollIntoViewIfNeeded();
        await picker.click();
        await page.waitForTimeout(500);
        result.openBranchPicker = Math.round(await page.evaluate(() => window.__perf.slowestEvent));
        if (i === 0) {
          // layout, with the list open: is every branch card on top (reachable), and is anything cut off?
          result.branchListOnTop = await page.evaluate(() => {
            const panel = document.querySelector('[data-testid="storefront-branches"]');
            return Array.from(panel.querySelectorAll('[data-testid="storefront-branch"]')).map((card) => {
              card.scrollIntoView({ block: 'center' });
              const r = card.getBoundingClientRect();
              const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
              return panel.contains(hit) ? 'on top' : `under ${hit ? `${hit.tagName.toLowerCase()}.${String(hit.className).split(' ')[0]}` : 'nothing'}`;
            });
          });
          await page.screenshot({ path: path.join(SHOTS, `storefront-${profile.name}-branches-open.png`) });
        }
        await page.keyboard.press('Escape');
      }
      if (i === 0) {
        await page.evaluate(() => window.scrollTo(0, 0));
        // an item in the basket, so the phone shows its basket bar like a real visit
        const add = page.getByTestId('shop-item').first().getByTestId('item-add');
        if (await add.count()) await add.click();          // (a later profile finds it already in the server's basket)
        await page.waitForTimeout(700);
        result.layout = await P.layoutAudit(page, '[data-testid="storefront"]');
        await page.screenshot({ path: path.join(SHOTS, `storefront-${profile.name}-full.png`), fullPage: true });
        result.apiPaths = [...new Set(net.log.filter((r) => r.kind === 'api').map((r) => `${r.method} ${r.path.replace(/[0-9a-f]{8}-[0-9a-f-]{27,}/g, ':id')}`))].sort();
      }
      result.scroll = await P.scrollFrames(page);
      runs.push(result);
      await ctx.close();
    }
    out[profile.name] = {
      median: medians(runs, ['identity', 'firstItem', 'lcp', 'cls', 'longTasks', 'blocking', 'dom', 'openBranchPicker', 'scroll.p95', 'scroll.slowShare',
        'network.requests', 'network.bytes', 'network.js.bytes', 'network.css.bytes', 'network.api.requests']),
      runs,
    };
  }
});

test('home page: load, network, scrolling and layout', async ({ browser }) => {
  const marks = { hero: '.hero', firstCard: '.property-card:not(.property-card--skeleton)' };
  const out = S.report.pages.home = {};
  for (const profile of PROFILES) {
    const runs = [];
    for (let i = 0; i < RUNS; i += 1) {
      const { ctx, page, net, result } = await load(browser, profile, '/', marks);
      if (i === 0) {
        result.layout = await P.layoutAudit(page, '#listings');
        result.cardColumns = await page.evaluate(() => {
          const cards = Array.from(document.querySelectorAll('.property-grid .property-card')).slice(0, 6);
          return new Set(cards.map((c) => Math.round(c.getBoundingClientRect().left))).size;
        });
        result.shelfBeforeFirstCard = await page.evaluate(() => {
          const shelf = document.querySelector('#listings .shorts-shelf');
          const card = document.querySelector('#listings .property-card');
          return shelf && card ? !!(shelf.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING) : null;
        });
        await page.locator('#listings').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(SHOTS, `home-${profile.name}-listings.png`) });
        result.apiPaths = [...new Set(net.log.filter((r) => r.kind === 'api').map((r) => `${r.method} ${r.path.replace(/[0-9a-f]{8}-[0-9a-f-]{27,}/g, ':id')}`))].sort();
      }
      result.scroll = await P.scrollFrames(page);
      runs.push(result);
      await ctx.close();
    }
    out[profile.name] = {
      median: medians(runs, ['hero', 'firstCard', 'lcp', 'cls', 'longTasks', 'blocking', 'dom', 'scroll.p95', 'scroll.slowShare',
        'network.requests', 'network.bytes', 'network.js.bytes', 'network.css.bytes', 'network.api.requests']),
      runs,
    };
  }
});
