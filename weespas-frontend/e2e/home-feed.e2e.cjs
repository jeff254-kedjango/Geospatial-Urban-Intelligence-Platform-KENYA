// Owner feedback of 2026-12-20, in a real browser on real services (run-auth-e2e.sh with E2E_DOWNSTREAM=1; the built
// app, the real Weespas and Commerce APIs, disposable PostgreSQL):
//
//   S  storefront: the bio sits ABOVE the Visit card; the open branch list is on top of the order panel (desktop) and
//      of the product cards and the basket bar (phone) — every branch can be pressed; nothing is cut off sideways on a
//      phone in any state (page, branch list, map, order sheet), and the week of opening hours fits without sliding.
//   N  the navbar search box is 25 px longer (305 px).
//   H  home page: on a phone the listings are two per row; the short-video shelf comes before the first listing
//      cards; every card has a "Floor plan" label — pointing at it shows the plan the owner shares and pointing away
//      removes it; on a phone a tap opens it as a sheet. Nothing is asked of the server until the label is used.
// The floor plan is a real PNG uploaded by the listing's agent through the API (public, acknowledged). The one mocked
// answer is the short-video feed (no video pipeline in this stack): the shelf's POSITION is what is checked.
const fs = require('fs');
const path = require('path');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'home-feed');
fs.mkdirSync(SHOTS, { recursive: true });
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const PHONE = { ...devices['Pixel 5'] };
const DESKTOP = { viewport: { width: 1440, height: 900 } };
const S = { evidence: {} };
const shot = async (page, name) => {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
};

async function open(browser, options) {
  const ctx = await consentedContext(browser, { ...options, ...locatedAt(S.point), storageState: S.state });
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  return { ctx, page: await ctx.newPage() };
}

/** Is the centre of every branch card the card itself (not something painted over it)? */
// (Round 5: the page scrolls smoothly — reset.css — so each card is scrolled to INSTANTLY and the page is let settle
// before the hit test; before, the test hit-tested mid-scroll and passed only because the list was raised over
// everything by a z-index work-around that is gone. 'nearest' stays: a card scrolled to the bottom edge must stop
// clear of the basket bar and the dock — storefront.css scroll-margin.)
const branchCardsOnTop = (page) => page.evaluate(async () => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  const still = async () => { let last = -1; let calm = 0; while (calm < 8) { await frame(); calm = scrollY === last ? calm + 1 : 0; last = scrollY; } };
  await still();
  const panel = document.querySelector('[data-testid="storefront-branches"]');
  const out = [];
  for (const card of Array.from(panel.querySelectorAll('[data-testid="storefront-branch"]'))) {
    card.scrollIntoView({ block: 'nearest', behavior: 'instant' });
    await still();
    const r = card.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    out.push(!!hit && panel.contains(hit));
  }
  return out;
});

test.beforeAll(async ({ browser }) => {
  S.owner = await makePerson('feed-owner');
  S.customer = await makePerson('feed-customer');
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Duka la Feed', 4, S.point);
  [S.shop] = S.business.shops;
  const api = await commerceApi(S.owner);
  for (const shop of S.business.shops) {
    await ok(await api.patch(`shops/${shop.id}/settings`, { data: { delivery_offered: true, preparation_minutes: 15 } }));
    await ok(await api.put(`shops/${shop.id}/hours`, { data: { weekly: [
      ...[0, 1, 2, 3, 4].map((weekday) => ({ weekday, opens: '08:00', closes: '20:00' })),
      { weekday: 5, opens: '07:00', closes: '11:00' }, { weekday: 5, opens: '15:00', closes: '21:00' },     // a split Saturday
    ] } }));
    await ok(await api.patch(`shops/${shop.id}/branch/profile`, { data: { description: 'Fresh food cooked every morning — collection or delivery around the estate.' } }));
    for (let i = 0; i < (shop.id === S.shop.id ? 8 : 1); i += 1) {
      const item = await ok(await api.post(`shops/${shop.id}/catalogue/items`, { data: { title: `Chakula ${i + 1} ${shop.name.slice(-1)}`, price_cents: 9000 + i * 500, stock_qty: 30 } }), 201);
      await ok(await api.post(`shops/${shop.id}/catalogue/items/${item.id}/publish`, { data: {} }));
    }
  }
  await api.dispose();

  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  const agent = await h.signUpViaApi(h.newPerson('feed-agent'));
  const admin = await h.adminApi();
  expect((await admin.patch(`admin/users/${agent.id}/roles`, { data: { roles: ['user', 'agent'] } })).status()).toBe(200);
  await admin.dispose();
  const wee = await h.apiContext(agent.token);
  S.listings = [];
  for (let i = 0; i < 6; i += 1) {
    const title = `Feed flat ${i + 1} in Kilimani`;
    const created = await wee.post('properties', { data: {
      title, description: 'Two bedrooms and a balcony. Synthetic listing.', price: 42000 + i * 3000, currency: 'KES',
      listing_type: i % 2 ? 'sale' : 'rent', category: 'apartment', bedrooms: 2, location_name: 'Kilimani',
      latitude: S.point.lat + i * 0.002, longitude: S.point.lng + i * 0.002,
    } });
    expect(created.status(), await created.text()).toBe(201);
    S.listings.push({ id: (await created.json()).id, title });
  }
  [S.withPlan, S.withoutPlan] = S.listings;
  const plan = await wee.post(`properties/${S.withPlan.id}/documents`, { multipart: {
    file: { name: 'plan.png', mimeType: 'image/png', buffer: P.floorPlanPng() }, kind: 'floor_plan', title: 'Ground floor', visibility: 'public', acknowledged: 'true',
  } });
  expect(plan.status(), await plan.text()).toBe(201);
  await wee.dispose();

  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.waitForLoadState('networkidle').catch(() => {});
  S.state = await ctx.storageState();
  await ctx.close();
});

test.afterAll(async () => { writeEvidence('home-feed.json', S.evidence); });

// ---- S: storefront ----------------------------------------------------------------------------------------------

test('S desktop: the bio is above the Visit card; the open branch list is on top of the order panel; the search box is 305 px', async ({ browser }) => {
  const { ctx, page } = await open(browser, DESKTOP);
  await page.goto(`/shop/${S.shop.sellerId}`);
  await expect(page.getByTestId('shop-item').first()).toBeVisible();
  const about = await page.locator('.st-about__card').boundingBox();
  const visit = await page.locator('.st-visit').boundingBox();
  expect(about.y + about.height, 'the bio ends before the Visit card starts').toBeLessThanOrEqual(visit.y);
  expect(Math.abs(about.x - visit.x), 'same left edge').toBeLessThanOrEqual(1);
  expect(Math.abs(about.width - visit.width), 'same width').toBeLessThanOrEqual(1);

  await page.getByTestId('branch-picker').click();
  const panel = page.getByTestId('storefront-branches');
  await expect(panel.getByTestId('storefront-branch')).toHaveCount(4);
  await page.waitForTimeout(350);
  // the list reaches down over what follows on the page — and stays on top of it
  const order = await page.getByTestId('order-panel').boundingBox();
  const list = await panel.boundingBox();
  S.evidence.desktop = { listBottom: Math.round(list.y + list.height), orderPanelTop: Math.round(order.y) };
  expect(await branchCardsOnTop(page)).toEqual([true, true, true, true]);
  await shot(page, 'S-desktop-branch-list-on-top');
  // the LAST branch can be chosen (a real press, which fails if anything covers it)
  await panel.getByTestId('branch-choose').last().click();
  await expect(page).toHaveURL(/[?&]branch=/);

  const box = await page.locator('.navbar-search--inline').boundingBox();
  expect(Math.round(box.width)).toBe(305);
  await ctx.close();
});

test('S phone: the branch list is on top of the product cards and the basket bar; nothing is cut off sideways in any state', async ({ browser }) => {
  const { ctx, page } = await open(browser, PHONE);
  await page.goto(`/shop/${S.shop.sellerId}`);
  const first = page.getByTestId('shop-item').first();
  await expect(first).toBeVisible();
  const add = first.getByTestId('item-add');
  if (await add.count()) await add.click();
  await expect(page.getByTestId('basket-bar')).toBeVisible();              // the basket bar is on screen, as reported

  const audit = {};
  audit.page = await P.layoutAudit(page, '[data-testid="storefront"]');
  // the week fits: seven tiles inside the card, and the list does not slide
  const week = await page.getByTestId('shop-weekly').evaluate((el) => ({
    slides: el.scrollWidth > el.clientWidth + 1,
    tiles: Array.from(el.children).map((c) => { const r = c.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right)]; }),
    right: Math.round(el.getBoundingClientRect().right), left: Math.round(el.getBoundingClientRect().left),
  }));
  expect(week.slides, 'the week does not slide').toBe(false);
  expect(week.tiles).toHaveLength(7);
  for (const [l, r] of week.tiles) { expect(l).toBeGreaterThanOrEqual(week.left - 1); expect(r).toBeLessThanOrEqual(week.right + 1); }
  await page.getByTestId('shop-hours').scrollIntoViewIfNeeded();
  await shot(page, 'S-phone-visit-card');

  await page.getByTestId('branch-picker').click();
  const panel = page.getByTestId('storefront-branches');
  await expect(panel).toBeVisible();
  await page.waitForTimeout(450);
  expect(await branchCardsOnTop(page)).toEqual([true, true, true, true]);
  audit.branchList = await P.layoutAudit(page, '[data-testid="storefront"]');
  await shot(page, 'S-phone-branch-list-on-top');
  await panel.getByTestId('branch-view-map').last().click();
  await expect(page.getByRole('dialog', { name: 'Branches on the map' })).toBeVisible();
  await page.waitForTimeout(450);
  audit.map = await P.layoutAudit(page, '[data-testid="branch-map-dialog"]');
  await page.getByRole('button', { name: 'Close map' }).click();
  // the LAST branch can be chosen with a real press
  await panel.getByTestId('branch-choose').last().click();
  await expect(page).toHaveURL(/[?&]branch=/);

  await page.goto(`/shop/${S.shop.sellerId}`);
  await page.getByTestId('basket-bar').click();
  await expect(page.getByTestId('order-panel')).toHaveAttribute('role', 'dialog');
  await page.waitForTimeout(450);
  audit.orderSheet = await P.layoutAudit(page, '[data-testid="order-panel"]');
  S.evidence.phoneLayout = audit;
  for (const [state, a] of Object.entries(audit)) {
    expect(a.pageOverflow, `${state}: the page does not scroll sideways`).toBeLessThanOrEqual(0);
    expect(a.cutOff, `${state}: nothing is cut off sideways`).toEqual([]);
  }
  await ctx.close();
});

// ---- H: home page ------------------------------------------------------------------------------------------------

test('H phone: listings are two per row and fit the screen; a tap on “Floor plan” opens the plan as a sheet', async ({ browser }) => {
  const { ctx, page } = await open(browser, PHONE);
  const asked = [];
  page.on('request', (r) => { if (/\/properties\/[^/]+\/documents/.test(new URL(r.url()).pathname)) asked.push(r.url()); });
  await page.goto('/');
  const cards = page.locator('#listings .property-grid .property-card');
  await expect(cards.first()).toBeVisible();
  await expect(cards.nth(1)).toBeVisible();
  const measure = () => cards.evaluateAll((els) => els.slice(0, 6).map((el) => { const r = el.getBoundingClientRect(); return { left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top) }; }));
  await expect.poll(async () => new Set((await measure()).map((g) => g.left)).size, { message: 'two columns' }).toBe(2);
  const grid = await measure();
  expect(grid[0].top, 'the first two cards share a row').toBe(grid[1].top);
  const vw = page.viewportSize().width;
  for (const g of grid) { expect(g.left).toBeGreaterThanOrEqual(0); expect(g.right).toBeLessThanOrEqual(vw); }
  const audit = await P.layoutAudit(page, '#listings');
  S.evidence.homePhoneLayout = audit;
  expect(audit.pageOverflow).toBeLessThanOrEqual(0);
  expect(audit.cutOff).toEqual([]);
  await cards.first().scrollIntoViewIfNeeded();
  await shot(page, 'H-phone-two-columns');

  // nothing was asked about documents by showing the cards
  expect(asked, 'no document request until a label is used').toEqual([]);
  const card = cards.filter({ hasText: S.withPlan.title });
  await card.getByTestId('floor-plan-chip').tap();
  const sheet = page.getByRole('dialog', { name: `Floor plan of ${S.withPlan.title}` });
  await expect(sheet).toBeVisible();
  const img = sheet.getByRole('img', { name: 'Floor plan — Ground floor' });
  await expect(img).toBeVisible();
  expect(await img.evaluate((el) => el.complete && el.naturalWidth), 'the uploaded 640 px plan is drawn').toBe(640);
  expect(new URL(page.url()).pathname, 'the listing itself was not opened').toBe('/');
  await page.waitForTimeout(350);
  await shot(page, 'H-phone-floor-plan-sheet');
  await sheet.getByRole('button', { name: 'Close the floor plan' }).click();
  await expect(sheet).toBeHidden();
  await ctx.close();
});

test('H desktop: pointing at “Floor plan” shows the plan; pointing away removes it; a listing without one says so', async ({ browser }) => {
  const { ctx, page } = await open(browser, DESKTOP);
  await page.goto('/');
  const cards = page.locator('#listings .property-grid .property-card');
  await expect(cards.first()).toBeVisible();
  await expect(cards.getByTestId('floor-plan-chip')).toHaveCount(await cards.count());       // every card has the label
  const chip = cards.filter({ hasText: S.withPlan.title }).getByTestId('floor-plan-chip');
  await chip.scrollIntoViewIfNeeded();
  await chip.hover();
  const pop = page.getByTestId('floor-plan-pop');
  await expect(pop).toBeVisible();
  await expect(pop.getByRole('img', { name: 'Floor plan — Ground floor' })).toBeVisible();
  // the pop-up is inside the viewport and beside its label
  const [p, c] = [await pop.boundingBox(), await chip.boundingBox()];
  expect(p.x).toBeGreaterThanOrEqual(0);
  expect(p.x + p.width).toBeLessThanOrEqual(1440);
  expect(Math.min(Math.abs(p.y + p.height - c.y), Math.abs(c.y + c.height - p.y)), 'beside the label').toBeLessThanOrEqual(14);
  await page.waitForTimeout(250);
  await shot(page, 'H-desktop-floor-plan-hover');
  await page.mouse.move(5, 5);                                            // point away
  await expect(pop).toBeHidden();
  expect(new URL(page.url()).pathname).toBe('/');

  const other = cards.filter({ hasText: S.withoutPlan.title }).getByTestId('floor-plan-chip');
  await other.hover();
  await expect(page.getByTestId('floor-plan-none')).toHaveText(/No floor plan is shared for this listing yet\./);
  await page.mouse.move(5, 5);
  await expect(page.getByTestId('floor-plan-pop')).toBeHidden();
  await ctx.close();
});

test('H the short-video shelf comes before the first listing cards (feed answer mocked: position only)', async ({ browser }) => {
  for (const [name, options] of [['desktop', DESKTOP], ['phone', PHONE]]) {
    const { ctx, page } = await open(browser, options);
    await page.route(/\/api\/v1\/properties\/shorts(\?|$)/, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ total: 3, skip: 0, limit: 6, items: [1, 2, 3].map((n) => ({
        id: `short-${n}`, title: `Video home ${n}`, price: 50000, currency: 'KES', listing_type: 'rent', location_name: 'Kilimani',
        video: { url: '/uploads/properties/none/clip.mp4', streaming_url: null, thumbnail_url: null, duration: 12 }, main_image: null,
      })) }),
    }));
    await page.goto('/');
    const shelf = page.locator('#listings .shorts-shelf').first();
    const card = page.locator('#listings .property-grid .property-card').first();
    await expect(shelf).toBeVisible();
    await expect(card).toBeVisible();
    const [s, c] = [await shelf.boundingBox(), await card.boundingBox()];
    expect(s.y + s.height, `${name}: the shelf ends above the first card`).toBeLessThanOrEqual(c.y);
    await expect(shelf.getByRole('heading', { name: 'Watch homes near you' })).toBeVisible();
    await shelf.scrollIntoViewIfNeeded();
    await shot(page, `H-${name}-video-shelf-first`);
    await ctx.close();
  }
});
