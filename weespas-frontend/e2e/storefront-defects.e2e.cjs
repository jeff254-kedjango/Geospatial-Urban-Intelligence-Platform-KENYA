// The storefront's reported defects (round 5, 2026-12-20), each reproduced in a real browser on real services.
// Run through run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh): the built app, the real Weespas and Commerce
// APIs on their role models, disposable PostgreSQL. Nothing is mocked except where a test says so (a delayed
// sign-in restore, a failing hours answer — both routed in the browser; map tiles are answered locally).
//
//   D2  stacking: the open branch list of the Visit card can never be covered by what follows it (the order panel,
//       the product cards, the phone basket bar) — measured for EVERY branch card with elementFromPoint, and as
//       geometry (the list overlaps no later content) — with no z-index work-around; the open / close motion
//       animates transform / opacity only and stops under reduced motion.
//   D3  entrance animations: while a route enters, no ancestor of a `position: fixed` element (the basket bar, the
//       order sheet, a scrim) has a transform / filter that would make it the containing block; the basket bar stays
//       on screen through the entrance.
//   D4  a returning customer reloading a shop never sees "We couldn't load this shop" (or the sign-in prompt) while
//       the Weespas session and the Commerce token are being restored.
//   D5  failing opening-hours answers (500 / 503 / 401 / 404): a bounded number of requests over 15 s (no loop, also
//       for the branch picker's hours), and a clear error state with a way to try again.
//   D6  the navbar does not shift when a returning customer's sign-in is restored (desktop and phone).
//   D7  storefront buttons (Follow, Chat, tabs, Add, branch picker, search) do not jump while the page loads; CLS.
//   D8  the phone viewport (393 × 851 and 360 × 740): in every state of the storefront, no element extends past the
//       viewport sideways or is cut off at its edge; a sideways scroller needs a visible affordance; at the end of
//       the page nothing is hidden under the bottom dock / basket bar.
//
// Measurements go to <E2E output>/storefront-defects.json; screenshots to $SHOTS_DIR (outside the repository).
const fs = require('fs');
const path = require('path');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  DOWNSTREAM, COMMERCE, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
// Not serial: each defect is its own test, and one failing must not hide the others (a failure restarts the worker,
// which stages the data again).
test.setTimeout(240_000);

const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'storefront-defects');
fs.mkdirSync(SHOTS, { recursive: true });
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const PIXEL5 = { ...devices['Pixel 5'] };                                    // 393 × 851 (the project's phone)
const PHONE_360 = { ...devices['Pixel 5'], viewport: { width: 360, height: 740 }, screen: { width: 360, height: 740 } };
const DESKTOP = { viewport: { width: 1280, height: 800 } };
const S = { evidence: {} };
const CATEGORIES = ['prepared-food', 'fresh-produce', 'meat-fish', 'bakery-goods', 'beverages', 'groceries',
  'electronics-phones', 'stationery-books', 'beauty-care', 'hardware-tools'];

const shot = async (page, name) => {
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) }).catch(() => {});
};

async function open(browser, options, { signedIn = true, reducedMotion } = {}) {
  const ctx = await consentedContext(browser, {
    ...options, ...locatedAt(S.visitor), ...(signedIn ? { storageState: S.state } : {}), ...(reducedMotion ? { reducedMotion } : {}),
  });
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  return { ctx, page: await ctx.newPage() };
}

/** The customer's basket in shop A holds one item (put there through the real customer route). */
async function ensureBasket() {
  const api = await commerceApi(S.customer);
  await ok(await api.put(`shops/${S.shop.id}/basket/items`, { data: { listing_id: S.itemIds[0], quantity: 1 } }));
  await api.dispose();
}

async function openShop(page, { basketBar = false } = {}) {
  // ?branch= names shop A (the long catalogue, the basket): Commerce does not order a seller's shops, so the
  // storefront's default branch is not guaranteed to be A
  await page.goto(`/shop/${S.shop.sellerId}?branch=${S.shop.id}`);
  await expect(page.getByTestId('shop-item').first()).toBeVisible({ timeout: 30_000 });
  if (basketBar) await expect(page.getByTestId('basket-bar')).toBeVisible();
}

test.beforeAll(async ({ browser }) => {
  S.owner = await makePerson('defects-owner');
  S.customer = await makePerson('defects-customer');
  S.point = newPoint();
  S.visitor = { lat: S.point.lat + 0.0002, lng: S.point.lng + 0.0002 };
  S.business = await createBusiness(S.owner, 'Duka la Defects', 4, S.point);
  [S.shop] = S.business.shops;
  const api = await commerceApi(S.owner);
  S.itemIds = [];
  for (const shop of S.business.shops) {
    await ok(await api.patch(`shops/${shop.id}/settings`, { data: { delivery_offered: true, preparation_minutes: 20 } }));
    await ok(await api.put(`shops/${shop.id}/hours`, { data: { weekly: [
      ...[0, 1, 2, 3, 4].map((weekday) => ({ weekday, opens: '08:00', closes: '20:00' })),
      { weekday: 5, opens: '07:00', closes: '11:00' }, { weekday: 5, opens: '15:00', closes: '21:00' },
      { weekday: 6, opens: '00:00', closes: '23:59' },
    ] } }));
    await ok(await api.patch(`shops/${shop.id}/branch/profile`, { data: { description: 'Fresh food cooked every morning, groceries, phones and stationery — collection or delivery around the estate.' } }));
    const count = shop.id === S.shop.id ? 24 : 1;                       // a long catalogue in branch A
    for (let i = 0; i < count; i += 1) {
      const item = await ok(await api.post(`shops/${shop.id}/catalogue/items`, { data: {
        title: `Bidhaa ${i + 1} ${shop.name.slice(-1)}`, price_cents: 9000 + i * 500, stock_qty: 40, product_category: CATEGORIES[i % CATEGORIES.length],
      } }), 201);
      await ok(await api.post(`shops/${shop.id}/catalogue/items/${item.id}/publish`, { data: {} }));
      if (shop.id === S.shop.id) S.itemIds.push(item.id);
    }
  }
  // A shop whose name is long (the hero must wrap it, never push it off a phone screen) — another seller's, so the
  // branch list of the first business stays four.
  const longOwner = await makePerson('defects-long');
  const lapi = await commerceApi(longOwner);
  const long = await ok(await lapi.post('businesses', { data: { trading_name: 'Wanjiku Long Name Trading' } }), 201);
  const longShop = await ok(await lapi.post('shops', { data: {
    name: 'Mama Wanjiku’s Supermarket & General Merchandise Wholesalers-and-Distributors of Kiambu Road (Ruaka)',
    display_name: 'Mama Wanjiku', business_id: long.business_id, lat: S.point.lat - 0.0006, lng: S.point.lng - 0.0006,
  } }), 201);
  S.longShop = { id: String(longShop.id), sellerId: String(longShop.seller_id) };
  await ok(await lapi.put(`shops/${S.longShop.id}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '06:00', closes: '22:00' })) } }));
  const li = await ok(await lapi.post(`shops/${S.longShop.id}/catalogue/items`, { data: { title: 'Unga wa ngano 2 kg', price_cents: 21000, stock_qty: 10 } }), 201);
  await ok(await lapi.post(`shops/${S.longShop.id}/catalogue/items/${li.id}/publish`, { data: {} }));
  await lapi.dispose();
  await api.dispose();

  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.waitForLoadState('networkidle').catch(() => {});
  S.state = await ctx.storageState();
  await ctx.close();
});

// one file per worker (a failure restarts the worker; nothing is overwritten)
test.afterAll(async () => { writeEvidence(`storefront-defects-${Date.now()}.json`, S.evidence); });

// ---------------------------------------------------------------------------------------------------------------
// D2 — the branch list's stacking
// ---------------------------------------------------------------------------------------------------------------

/** Every branch card centred in the viewport in turn: is the element at its centre inside the list? And does the
 *  open list overlap any LATER content of the page (tabs, order panel, product cards) — i.e. is it painted over it? */
const stackingProbe = (page) => page.evaluate(async () => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  // the picker scrolls itself into view (smoothly) after opening: wait until the page has stopped scrolling
  const still = async () => { let last = -1; let calm = 0; while (calm < 8) { await frame(); calm = scrollY === last ? calm + 1 : 0; last = scrollY; } };
  await still();
  const panel = document.querySelector('[data-testid="storefront-branches"]');
  const cards = Array.from(panel.querySelectorAll('[data-testid="storefront-branch"]'));
  const hits = [];
  for (const card of cards) {
    card.scrollIntoView({ block: 'center', behavior: 'instant' });
    await still();
    const r = card.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    hits.push({ inside: !!hit && panel.contains(hit), hit: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className).split(' ')[0]}${hit.dataset && hit.dataset.testid ? `[${hit.dataset.testid}]` : ''}` : null, y: Math.round(r.top) });
  }
  panel.scrollIntoView({ block: 'start' });
  const pr = panel.getBoundingClientRect();
  const later = Array.from(document.querySelectorAll('.st-bar, [data-testid="order-panel"], [data-testid="shop-item"], [data-testid="shop-search"]'))
    .filter((el) => getComputedStyle(el).position !== 'fixed' && !el.closest('[style*="position: fixed"]'))
    .filter((el) => { const r = el.getBoundingClientRect(); return r.width && r.height && !(r.bottom <= pr.top || r.top >= pr.bottom || r.right <= pr.left || r.left >= pr.right); })
    .map((el) => el.dataset.testid || el.className);
  // a raised ancestor (the former work-around) or any z-index rule naming it
  const raised = !!document.querySelector('.st-about--raised');
  let ruleNamesRaise = false;
  for (const sheet of Array.from(document.styleSheets)) {
    let rules = [];
    try { rules = Array.from(sheet.cssRules); } catch { /* cross-origin */ }
    const walk = (list) => list.forEach((r) => { if (r.cssRules) walk(Array.from(r.cssRules)); if (r.selectorText && /st-about--raised/.test(r.selectorText)) ruleNamesRaise = true; });
    walk(rules);
  }
  const about = document.querySelector('.st-about');
  return { hits, overlapsLater: later, raised, ruleNamesRaise, aboutZ: about ? getComputedStyle(about).zIndex : null,
    panelPosition: getComputedStyle(panel).position };
});

/** What is animating inside the picker right now: the animated properties of every running animation. */
const pickerMotion = (page) => page.evaluate(() => {
  const root = document.querySelector('.st-branch-picker');
  return document.getAnimations().filter((a) => a.effect && a.effect.target && root.contains(a.effect.target)).map((a) => {
    const props = a.transitionProperty ? [a.transitionProperty]
      : Array.from(new Set(a.effect.getKeyframes().flatMap((k) => Object.keys(k)).filter((k) => !['offset', 'computedOffset', 'easing', 'composite'].includes(k))));
    return { kind: a.constructor.name, props, duration: a.effect.getTiming().duration };
  });
});

for (const [name, options] of [['desktop', DESKTOP], ['phone', PIXEL5]]) {
  test(`D2 ${name}: the open branch list is never covered — every card on top, no overlap with later content, no z-index hack; motion is transform/opacity`, async ({ browser }) => {
    await ensureBasket();
    const { ctx, page } = await open(browser, options);
    await openShop(page, { basketBar: name === 'phone' });
    const trigger = page.getByTestId('branch-picker');
    await trigger.scrollIntoViewIfNeeded();
    await trigger.click();
    const panel = page.getByTestId('storefront-branches');
    await expect(panel.getByTestId('storefront-branch')).toHaveCount(4);
    const motion = [];
    for (let i = 0; i < 4; i += 1) { motion.push(...await pickerMotion(page)); await page.waitForTimeout(40); }
    await page.waitForTimeout(400);
    const probe = await stackingProbe(page);
    S.evidence[`D2-${name}`] = { probe, motion };
    await shot(page, `D2-${name}-branch-list-open`);
    expect(probe.hits.map((x) => x.inside), `every branch card is on top (${JSON.stringify(probe.hits)})`).toEqual([true, true, true, true]);
    expect(probe.overlapsLater, 'the open list overlaps nothing that follows it on the page').toEqual([]);
    expect(probe.raised, 'no raised-ancestor work-around').toBe(false);
    expect(probe.ruleNamesRaise, 'no CSS rule for the work-around').toBe(false);
    expect(['auto', '0']).toContain(probe.aboutZ);
    for (const m of motion) {
      for (const p of m.props) expect(['opacity', 'transform', 'visibility'], `animated property ${p} (${m.kind})`).toContain(p);
    }
    // the LAST branch can be chosen with a real press
    await panel.getByTestId('branch-choose').last().click();
    await expect(page).toHaveURL(/[?&]branch=/);
    await expect(panel).toBeHidden();
    // close motion: open again and close with Escape — only transform / opacity animate
    await trigger.click();
    await expect(panel).toBeVisible();
    await page.waitForTimeout(400);
    await page.keyboard.press('Escape');
    const closing = [];
    for (let i = 0; i < 4; i += 1) { closing.push(...await pickerMotion(page)); await page.waitForTimeout(30); }
    S.evidence[`D2-${name}`].closing = closing;
    for (const m of closing) for (const p of m.props) expect(['opacity', 'transform', 'visibility']).toContain(p);
    await expect(panel).toBeHidden();
    await ctx.close();
  });
}

test('D2 reduced motion: the branch list opens and closes without animation', async ({ browser }) => {
  const { ctx, page } = await open(browser, PIXEL5, { reducedMotion: 'reduce' });
  await openShop(page);
  const trigger = page.getByTestId('branch-picker');
  await trigger.scrollIntoViewIfNeeded();
  await trigger.click();
  const running = await pickerMotion(page);
  S.evidence['D2-reduced'] = running;
  expect(running.filter((m) => m.duration > 1), 'nothing animates under reduced motion').toEqual([]);
  await expect(page.getByTestId('storefront-branches')).toBeVisible();
  await page.keyboard.press('Escape');
  expect((await pickerMotion(page)).filter((m) => m.duration > 1)).toEqual([]);
  await expect(page.getByTestId('storefront-branches')).toBeHidden();
  await ctx.close();
});

// ---------------------------------------------------------------------------------------------------------------
// D3 — entrance animations and fixed content
// ---------------------------------------------------------------------------------------------------------------

/** Sample every frame for `ms`: each `position: fixed` element inside the route wrapper, whether an ancestor makes
 *  itself its containing block (transform, filter, perspective, contain, will-change), and the basket bar's box. */
const startFixedSampler = (page, ms) => page.evaluate((duration) => {
  window.__fixed = { frames: 0, trapped: [], bar: [] };
  const t0 = performance.now();
  const traps = (cs) => (cs.transform !== 'none' && cs.transform) || (cs.filter !== 'none' && cs.filter) || (cs.perspective !== 'none' && cs.perspective)
    || (/paint|layout|strict|content/.test(cs.contain) && cs.contain) || (/transform|filter|perspective/.test(cs.willChange) && cs.willChange)
    || (cs.backdropFilter && cs.backdropFilter !== 'none' && cs.backdropFilter);
  const tick = () => {
    window.__fixed.frames += 1;
    const t = Math.round(performance.now() - t0);
    for (const el of document.querySelectorAll('.page-transition *')) {
      const cs = getComputedStyle(el);
      if (cs.position !== 'fixed' || cs.display === 'none') continue;
      for (let a = el.parentElement; a && a !== document.documentElement; a = a.parentElement) {
        const why = traps(getComputedStyle(a));
        if (why) { window.__fixed.trapped.push({ t, fixed: el.dataset.testid || el.className, ancestor: a.className || a.tagName, why: String(why).slice(0, 60) }); break; }
      }
    }
    const bar = document.querySelector('[data-testid="basket-bar"]');
    if (bar) { const r = bar.getBoundingClientRect(); window.__fixed.bar.push({ t, top: Math.round(r.top), bottom: Math.round(r.bottom), vh: innerHeight }); }
    if (performance.now() - t0 < duration) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}, ms);

test('D3 phone: while the route enters, nothing makes itself the containing block of the fixed basket bar; the bar stays on screen', async ({ browser }) => {
  await ensureBasket();
  const { ctx, page } = await open(browser, PIXEL5);
  await openShop(page, { basketBar: true });
  // leave for Trade inside the app, then come back: the storefront renders from the cache during the entrance
  await page.getByTestId('shop-page-back').click();
  await expect(page).toHaveURL(/\/trade/);
  await page.waitForTimeout(800);
  await startFixedSampler(page, 1500);
  await page.goBack();
  await page.waitForTimeout(1700);
  const log = await page.evaluate(() => window.__fixed);
  const off = log.bar.filter((b) => b.bottom > b.vh || b.top < 0);
  S.evidence.D3 = { frames: log.frames, trapped: log.trapped.slice(0, 30), trappedCount: log.trapped.length, barSamples: log.bar.length, offScreen: off.slice(0, 10) };
  expect(log.bar.length, 'the basket bar was rendered during the entrance').toBeGreaterThan(0);
  expect(log.trapped, 'no ancestor of a fixed element creates a containing block during the entrance').toEqual([]);
  expect(off, 'the basket bar is on screen in every frame of the entrance').toEqual([]);
  // the order sheet opened right after arriving also sits at the bottom of the viewport
  await page.getByTestId('basket-bar').click();
  const sheet = page.getByTestId('order-panel');
  await expect(sheet).toHaveAttribute('role', 'dialog');
  await page.waitForTimeout(500);
  const box = await sheet.boundingBox();
  expect(Math.round(box.y + box.height)).toBeLessThanOrEqual(page.viewportSize().height + 1);
  await ctx.close();
});

// ---------------------------------------------------------------------------------------------------------------
// D4 — no error while the session is being restored
// ---------------------------------------------------------------------------------------------------------------

const watchFor = (testids) => {
  window.__seen = {};
  const check = () => { for (const id of testids) if (document.querySelector(`[data-testid="${id}"]`)) window.__seen[id] = (window.__seen[id] || 0) + 1; };
  new MutationObserver(check).observe(document, { childList: true, subtree: true });
};

for (const [name, options] of [['desktop', DESKTOP], ['phone', PIXEL5]]) {
  test(`D4 ${name}: a returning customer reloading a shop never sees a loading error while the sign-in is restored`, async ({ browser }) => {
    const { ctx, page } = await open(browser, options);
    await page.addInitScript(watchFor, ['storefront-error', 'storefront-signin', 'storefront-signin-gate']);
    // a slow network: the session check and the Commerce token each take a moment
    const slow = (ms) => async (route) => { await new Promise((r) => setTimeout(r, ms)); await route.continue(); };
    await page.route(/\/api\/v1\/auth\/me(\?|$)/, slow(1500));
    await page.route(/\/api\/v1\/commerce\/session-token(\?|$)/, slow(1500));
    await openShop(page);
    await page.reload();
    await expect(page.getByTestId('shop-item').first()).toBeVisible({ timeout: 30_000 });
    const seen = await page.evaluate(() => window.__seen);
    S.evidence[`D4-${name}`] = seen;
    expect(seen, 'no error and no sign-in prompt was ever shown to a signed-in customer').toEqual({});
    await ctx.close();
  });
}

test('D4 a visitor who is not signed in gets the sign-in invitation, not a loading error', async ({ browser }) => {
  const { ctx, page } = await open(browser, DESKTOP, { signedIn: false });
  await page.addInitScript(watchFor, ['storefront-error']);
  await page.goto(`/shop/${S.shop.sellerId}`);
  await expect(page.getByTestId('storefront-signin-gate')).toBeVisible();
  await expect(page.getByTestId('storefront-signin-gate').getByRole('link', { name: 'Sign in' })).toBeVisible();
  expect(await page.evaluate(() => window.__seen)).toEqual({});
  await ctx.close();
});

// ---------------------------------------------------------------------------------------------------------------
// D5 — failing hours answers
// ---------------------------------------------------------------------------------------------------------------

for (const status of [500, 503, 401, 404]) {
  test(`D5 hours answering ${status}: a bounded number of requests over 20 s, a clear error state, and a retry`, async ({ browser }) => {
    const { ctx, page } = await open(browser, DESKTOP);
    const hits = [];
    const hoursRe = /\/api\/v1\/shops\/([^/?]+)\/hours(\?|$)/;
    await page.route((url) => url.href.startsWith(COMMERCE) && hoursRe.test(url.pathname), async (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      hits.push({ at: Date.now(), shop: hoursRe.exec(new URL(route.request().url()).pathname)[1] });
      const detail = status === 404 ? { code: 'not_found' } : status === 401 ? 'Invalid token' : { code: 'unavailable' };
      return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ detail }) });
    });
    const t0 = Date.now();
    await page.goto(`/shop/${S.shop.sellerId}`);
    await expect(page.getByTestId('storefront')).toBeVisible({ timeout: 30_000 });
    // the branch picker asks for the other branches' hours too
    const trigger = page.getByTestId('branch-picker');
    await trigger.hover();
    await trigger.click();
    await page.waitForTimeout(800);
    await page.keyboard.press('Escape');
    await page.waitForTimeout(Math.max(0, 20_000 - (Date.now() - t0)));
    const perShop = {};
    for (const x of hits) perShop[x.shop] = (perShop[x.shop] || 0) + 1;
    const late = hits.filter((x) => x.at - t0 > 12_000);
    S.evidence[`D5-${status}`] = { total: hits.length, perShop, late: late.length };
    // bounded: at most one retry of a server fault per shop, none for an answer; nothing keeps asking
    for (const [shop, n] of Object.entries(perShop)) expect(n, `requests for shop ${shop}`).toBeLessThanOrEqual(status >= 500 ? 3 : 2);
    expect(late.length, 'no request after the first seconds (no loop)').toBe(0);
    const err = page.getByTestId('shop-hours-error');
    await expect(err).toBeVisible();
    await expect(err).toContainText(/opening hours/i);
    const retry = err.getByRole('button', { name: /try again/i });
    await expect(retry).toBeVisible();
    const before = hits.length;
    await retry.click();
    await expect.poll(() => hits.length).toBeGreaterThan(before);
    await page.waitForTimeout(1500);
    // a 5xx may be retried once; a 401 is renewed once by the Commerce client (a fresh token, then the answer)
    expect(hits.length - before, 'one press, one bounded attempt').toBeLessThanOrEqual(status >= 500 || status === 401 ? 2 : 1);
    await shot(page, `D5-hours-${status}`);
    await ctx.close();
  });
}

// ---------------------------------------------------------------------------------------------------------------
// D6 / D7 — no layout shift while the sign-in is restored and the page loads
// ---------------------------------------------------------------------------------------------------------------

/** Installed before any page script: every frame, the page-relative box of each watched selector (first match). */
function installPositionSampler(selectors) {
  window.__pos = {};
  const tick = () => {
    for (const s of selectors) {
      const el = document.querySelector(s);
      if (!el) continue;
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden') continue;
      // A card far below the fold is not rendered yet (`content-visibility: auto` on .st-card): its contents have only
      // a placeholder position until the card comes near the viewport. Nobody can see those; they are not sampled.
      if (el.closest('.st-card') && (r.bottom < 0 || r.top > innerHeight)) continue;
      // a fixed element (the navbar) is measured in the viewport; anything else on the page
      const fixed = !!el.closest('nav.navbar');
      (window.__pos[s] = window.__pos[s] || []).push([Math.round(performance.now()), Math.round(r.left + (fixed ? 0 : scrollX)), Math.round(r.top + (fixed ? 0 : scrollY)), Math.round(r.width), Math.round(r.height), Math.round(scrollY), document.documentElement.clientWidth]);
    }
    if (performance.now() < 20_000) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/** The largest movement (x / y / width) of each selector from its first sighting to its last. */
const movement = (pos) => Object.fromEntries(Object.entries(pos).map(([s, rows]) => {
  const [, x0, y0, w0] = rows[0];
  let worst = 0;
  let when = null;
  for (const [t, x, y, w] of rows) {
    const d = Math.max(Math.abs(x - x0), Math.abs(y - y0), Math.abs(w - w0));
    if (d > worst) { worst = d; when = t; }
  }
  return [s, { moved: worst, at: when, first: rows[0][0], samples: rows.length, from: rows[0].slice(1), to: rows[rows.length - 1].slice(1) }];
}));

const NAV = ['.navbar__logo', '.navbar__search-slot', '.navbar__mobile-search', '.navbar__help-trigger', '.navbar__theme-slot', '.navbar__inner'];

for (const [name, options] of [['desktop', DESKTOP], ['phone', PIXEL5]]) {
  test(`D6 ${name}: the navbar does not shift while a returning customer's sign-in is restored`, async ({ browser }) => {
    const { ctx, page } = await open(browser, options);
    await page.addInitScript(installPositionSampler, NAV);
    await page.addInitScript(P.installObservers);
    // every layout shift with a moved box INSIDE the site navbar (nav.navbar)
    await page.addInitScript(() => {
      window.__navShifts = [];
      new PerformanceObserver((list) => list.getEntries().forEach((e) => {
        const inNav = (e.sources || []).filter((src) => src.node && src.node.nodeType === 1 && src.node.closest('nav.navbar'));
        if (inNav.length && e.value > 0) window.__navShifts.push({ at: Math.round(e.startTime), value: e.value, moved: inNav.map((src) => `${src.node.className} ${Math.round(src.previousRect.x)},${Math.round(src.previousRect.y)}→${Math.round(src.currentRect.x)},${Math.round(src.currentRect.y)}`) });
      })).observe({ type: 'layout-shift', buffered: true });
    });
    await page.route(/\/api\/v1\/auth\/me(\?|$)/, async (route) => { await new Promise((r) => setTimeout(r, 1200)); await route.continue(); });
    await page.goto('/shop/' + S.shop.sellerId);
    await expect(page.getByTestId('shop-item').first()).toBeVisible({ timeout: 30_000 });
    await page.waitForTimeout(800);
    const { pos, perf } = await page.evaluate(() => ({ pos: window.__pos, perf: window.__perf }));
    const moved = movement(pos);
    const navShifts = await page.evaluate(() => window.__navShifts);
    S.evidence[`D6-${name}`] = { moved, navShifts };
    for (const [sel, m] of Object.entries(moved)) expect(m.moved, `${sel} moved ${m.moved}px at ${m.at} ms`).toBeLessThanOrEqual(1);
    expect(navShifts, 'no layout shift inside the navbar').toEqual([]);
    await ctx.close();
  });
}

const BUTTONS = ['[data-testid="storefront-follow"]', '.st-identity__chat', '[data-testid="storefront-tab-shop"]', '[data-testid="storefront-tab-reviews"]',
  '[data-testid="branch-picker"]', '[data-testid="shop-search"]', '[data-testid="item-add"]', '[data-testid="shop-category"]'];

for (const [name, options] of [['desktop', DESKTOP], ['phone', PIXEL5]]) {
  test(`D7 ${name}: storefront buttons do not jump while the page loads; CLS is recorded`, async ({ browser }) => {
    const runs = [];
    for (let i = 0; i < 2; i += 1) {
      const { ctx, page } = await open(browser, options);
      await page.addInitScript(installPositionSampler, BUTTONS);
      await page.addInitScript(P.installObservers);
      await page.goto('/shop/' + S.shop.sellerId);
      await expect(page.getByTestId('item-add').first()).toBeVisible({ timeout: 30_000 });
      await page.waitForLoadState('networkidle').catch(() => {});
      await page.waitForTimeout(800);
      const { pos, perf } = await page.evaluate(() => ({ pos: window.__pos, perf: window.__perf }));
      runs.push({ moved: movement(pos), cls: Math.round(perf.cls * 1000) / 1000, shifts: perf.shifts.filter((s) => s.value >= 0.001) });
      await ctx.close();
    }
    S.evidence[`D7-${name}`] = runs;
    for (const run of runs) {
      for (const [sel, m] of Object.entries(run.moved)) expect(m.moved, `${sel} moved ${m.moved}px at ${m.at} ms`).toBeLessThanOrEqual(1);
      expect(run.cls, `CLS ${JSON.stringify(run.shifts)}`).toBeLessThan(0.02);
    }
  });
}

// ---------------------------------------------------------------------------------------------------------------
// D8 — the phone viewport, every state
// ---------------------------------------------------------------------------------------------------------------

/** Every visible element of the document: does it extend past the viewport sideways (or is it cut off at the
 *  viewport's edge by a clipping ancestor)? Every sideways scroller: does it show a visible affordance (prev / next
 *  buttons marked data-scroll="prev|next")? `within` limits the audit to one overlay. */
const viewportAudit = (page, within = null) => page.evaluate((root) => {
  const vw = document.documentElement.clientWidth;
  const name = (el) => `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}${typeof el.className === 'string' && el.className.trim() ? `.${el.className.trim().split(/\s+/).slice(0, 2).join('.')}` : ''}`;
  const visible = (el) => (el.checkVisibility ? el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : true);
  const out = { vw, pageOverflow: document.documentElement.scrollWidth - vw, outside: [], scrollers: [] };
  const seen = new Set();
  const base = root ? document.querySelector(root) : document.body;
  for (const el of base.querySelectorAll('*')) {
    if (el.closest('.leaflet-container') && !el.classList.contains('leaflet-container')) continue;     // map tiles pan
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    if (r.width <= 1 && r.height <= 1) continue;                     // a visually-hidden (screen-reader) element
    const cs = getComputedStyle(el);
    if (/(auto|scroll)/.test(cs.overflowX) && el.scrollWidth > el.clientWidth + 1) {
      const host = el.parentElement;
      const affordance = Array.from((host || el).querySelectorAll('[data-scroll="prev"], [data-scroll="next"]')).some((b) => visible(b) && b.getBoundingClientRect().width > 0);
      out.scrollers.push({ el: name(el), content: el.scrollWidth, box: el.clientWidth, affordance });
    }
    if (r.right > vw + 0.5 || r.left < -0.5) {
      let how = 'past the viewport';
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const s = getComputedStyle(a);
        if (/(auto|scroll)/.test(s.overflowX) && a.scrollWidth > a.clientWidth + 1) { how = 'in a sideways scroller'; break; }
        if (/(hidden|clip)/.test(s.overflowX)) { const ar = a.getBoundingClientRect(); if (ar.right <= vw + 0.5 && ar.left >= -0.5) { how = 'cut off'; break; } }
      }
      if (how === 'in a sideways scroller') continue;                     // judged by its scroller's affordance
      const key = `${name(el)}|${how}`;
      if (!seen.has(key)) { seen.add(key); out.outside.push({ el: name(el), left: Math.round(r.left), right: Math.round(r.right), how }); }
    }
  }
  return out;
}, within);

/** At the end of the page (or of an overlay's scroller), is any control / text hidden under a fixed bottom bar
 *  (the dock, the basket bar)? Checked by hit-testing the centre of every visible control and text block in the
 *  lower part of the viewport. */
const bottomAudit = (page, scope = null) => page.evaluate((root) => {
  const bars = Array.from(document.querySelectorAll('.bottom-nav, [data-testid="basket-bar"]'))
    .filter((b) => b.checkVisibility() && getComputedStyle(b).position === 'fixed');
  const base = root ? document.querySelector(root) : document.body;
  const hidden = [];
  for (const el of base.querySelectorAll('a, button, input, select, textarea, [role="tab"], p, h1, h2, h3, li, small')) {
    if (bars.some((b) => b.contains(el))) continue;
    if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const cx = Math.min(Math.max(r.left + r.width / 2, 1), innerWidth - 1);
    const cy = r.top + r.height / 2;
    if (cy < innerHeight / 2 || cy > innerHeight - 1) continue;
    const hit = document.elementFromPoint(cx, cy);
    const bar = hit && bars.find((b) => b.contains(hit));
    if (bar) hidden.push({ el: `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}.${String(el.className).split(' ')[0]}`, under: bar.className.split(' ')[0], text: (el.textContent || '').trim().slice(0, 40) });
  }
  return hidden;
}, scope);

for (const [name, options] of [['393x851', PIXEL5], ['360x740', PHONE_360]]) {
  test(`D8 ${name}: every storefront state fits the phone — nothing past the viewport, no scroller without an affordance, nothing hidden under the dock`, async ({ browser }) => {
    await ensureBasket();
    const { ctx, page } = await open(browser, options);
    const audit = {};
    const record = async (state, within) => { audit[state] = await viewportAudit(page, within); await shot(page, `D8-${name}-${state}`); };

    // a long shop name in the hero
    await page.goto(`/shop/${S.longShop.sellerId}`);
    await expect(page.getByTestId('storefront-name')).toBeVisible({ timeout: 30_000 });
    await page.waitForLoadState('networkidle').catch(() => {});
    await record('long-name-hero');

    await openShop(page, { basketBar: true });
    await page.waitForLoadState('networkidle').catch(() => {});
    await page.evaluate(() => window.scrollTo(0, 0));
    await record('hero-identity');
    await page.getByTestId('shop-hours').scrollIntoViewIfNeeded();
    await record('about-visit-closed');
    await page.getByTestId('branch-picker').click();
    await expect(page.getByTestId('storefront-branches')).toBeVisible();
    await page.waitForTimeout(450);
    await record('visit-picker-open');
    await page.getByTestId('storefront-branches').getByTestId('branch-view-map').first().click();
    await expect(page.getByRole('dialog', { name: 'Branches on the map' })).toBeVisible();
    await page.waitForTimeout(450);
    await record('map-dialog', '[data-testid="branch-map-dialog-root"]');
    audit['map-dialog-bottom'] = await bottomAudit(page, '[data-testid="branch-map-dialog-root"]');
    await page.getByRole('button', { name: 'Close map' }).click();
    await page.keyboard.press('Escape');
    await page.getByTestId('shop-search').scrollIntoViewIfNeeded();
    await record('catalogue-toolbar');
    await page.getByTestId('shop-item').nth(6).scrollIntoViewIfNeeded();
    await record('product-grid');
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(400);
    await record('footer');
    audit['page-end-under-dock'] = await bottomAudit(page);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.getByTestId('storefront-tab-reviews').click();
    await page.waitForTimeout(400);
    await record('reviews-tab');
    await page.getByTestId('storefront-tab-shop').click();
    await page.getByTestId('basket-bar').click();
    await expect(page.getByTestId('order-panel')).toHaveAttribute('role', 'dialog');
    await page.waitForTimeout(500);
    await record('order-sheet', '[data-testid="order-panel"]');
    await page.getByTestId('order-panel').evaluate((el) => { el.scrollTop = el.scrollHeight; });
    await page.waitForTimeout(200);
    audit['order-sheet-end-under-dock'] = await bottomAudit(page, '[data-testid="order-panel"]');
    S.evidence[`D8-${name}`] = audit;

    const problems = [];
    for (const [state, a] of Object.entries(audit)) {
      if (Array.isArray(a)) { if (a.length) problems.push({ state, hiddenUnderBar: a }); continue; }
      if (a.pageOverflow > 0) problems.push({ state, pageOverflow: a.pageOverflow });
      if (a.outside.length) problems.push({ state, outside: a.outside });
      const blind = a.scrollers.filter((s) => !s.affordance);
      if (blind.length) problems.push({ state, scrollersWithoutAffordance: blind });
    }
    expect(problems, JSON.stringify(problems, null, 1)).toEqual([]);
    await ctx.close();
  });
}

// D8b — the navbar at tablet widths (reported by the trade workstream's browser run: at 820 px the account avatar
// reached 864 px). Signed in (the widest bar: saved, bell, Trade, avatar), on a storefront, at 820 and 768 px.
for (const width of [820, 768]) {
  test(`D8b navbar at ${width} px: every part of the bar inside the viewport, the page does not scroll sideways`, async ({ browser }) => {
    const { ctx, page } = await open(browser, { viewport: { width, height: 1000 } });
    await openShop(page);
    await expect(page.locator('nav.navbar')).toBeVisible();
    const nav = await viewportAudit(page, 'nav.navbar');
    const all = await viewportAudit(page);
    S.evidence[`D8b-${width}`] = { nav, pageOverflow: all.pageOverflow };
    await shot(page, `D8b-navbar-${width}`);
    expect(nav.outside, 'nothing of the navbar past the viewport').toEqual([]);
    expect(all.pageOverflow, 'the page does not scroll sideways').toBeLessThanOrEqual(0);
    if (width > 768) {
      const avatar = await page.locator('nav.navbar .navbar__avatar').first().boundingBox();
      expect(avatar, 'the account avatar is shown').not.toBeNull();
      expect(avatar.x + avatar.width).toBeLessThanOrEqual(width);
    }
    await ctx.close();
  });
}
