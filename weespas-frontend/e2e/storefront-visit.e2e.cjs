// The storefront's "Visit" card and the navigation refresh (2026-12-20), in a real browser on real services.
// Run through run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh): the built app, the real Weespas and Commerce
// APIs on their role models, disposable PostgreSQL. Nothing is mocked; map tiles are answered locally (no request
// leaves the stack).
//
//   B  the branch picker: a business with two branches — one open now, one closed today by an hours exception; the
//      visitor stands at the second. A dropdown (not a row of chips) lists both with their distance from the visitor,
//      nearest first, and open / closed as each branch's own hours say; "View on map" opens the branches on a map
//      with directions; "Shop at this branch" switches the page to that branch.
//   H  the hours card: the service's status in words, seven day tiles with today lit, the ways of receiving an order.
//   N  the navigation: the desktop floating dock (Trade current on a storefront) with the Services mega menu; the phone
//      bottom dock whose centre button opens the services as a full-screen sheet.
//   F  the footer on /shop: the one site footer (not the slim app footer), painted in the navbar's colour — Light and
//      Sunset, computed in the browser.
// Screenshots go to $SHOTS_DIR (default: <E2E output>/storefront-visit) — outside the repository.
const fs = require('fs');
const path = require('path');
const { test, expect, devices } = require('@playwright/test');
const { OUTPUT_ROOT } = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.SHOTS_DIR || path.join(OUTPUT_ROOT, 'storefront-visit');
fs.mkdirSync(SHOTS, { recursive: true });
const S = { evidence: {} };
const PHONE = { ...devices['Pixel 5'] };
const DESKTOP = { viewport: { width: 1440, height: 900 } };
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');

const shot = async (page, name) => {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false });
};

/** Today in Nairobi (the shops' timezone), as YYYY-MM-DD. */
const nairobiToday = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Africa/Nairobi', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());

async function newPage(browser, options, person) {
  const ctx = await consentedContext(browser, { ...options, ...locatedAt(S.visitor) });
  // map tiles: answered here, so the map renders and nothing leaves the stack
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  const page = await ctx.newPage();
  if (person) await signInViaUi(page, person);
  return { ctx, page };
}

test.beforeAll(async () => {
  S.owner = await makePerson('visit-owner');
  S.customer = await makePerson('visit-customer');
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Duka la Visit', 2, S.point);
  [S.a, S.b] = S.business.shops;
  S.visitor = { lat: S.point.lat + 0.0004, lng: S.point.lng + 0.0004 };   // standing at branch B
  const api = await commerceApi(S.owner);
  const allDay = { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) };
  for (const shop of [S.a, S.b]) {
    const s = `shops/${shop.id}`;
    await ok(await api.patch(`${s}/settings`, { data: { delivery_offered: true, preparation_minutes: 15 } }));
    await ok(await api.put(`${s}/hours`, { data: allDay }));
    const item = await ok(await api.post(`${s}/catalogue/items`, { data: { title: `Chapati ${shop.name.slice(-1)}`, price_cents: 3000, stock_qty: 50 } }), 201);
    await ok(await api.post(`${s}/catalogue/items/${item.id}/publish`, { data: {} }));
  }
  // branch B is closed today (an exception), so the two branches differ
  await ok(await api.put(`shops/${S.b.id}/hours/exceptions/${nairobiToday()}`, { data: { closed: true, note: 'Stocktake' } }));
  await api.dispose();
});

test.afterAll(async () => {
  writeEvidence('storefront-visit.json', S.evidence);
});

test('B the branch picker: a dropdown of both branches, nearest first, with distance and open / closed; map; switching branch', async ({ browser }) => {
  const { ctx, page } = await newPage(browser, DESKTOP, S.customer);
  await page.goto(`/shop/${S.a.sellerId}`);
  const trigger = page.getByTestId('branch-picker');
  await expect(trigger).toBeVisible();
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByTestId('branch-current')).toHaveText(S.a.name);
  // no row of branch chips any more
  await expect(page.locator('.st-branches')).toHaveCount(0);
  const panel = page.getByTestId('storefront-branches');
  await expect(panel).toBeHidden();

  await trigger.click();
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  await expect(panel).toBeVisible();
  const cards = panel.getByTestId('storefront-branch');
  await expect(cards).toHaveCount(2);
  // nearest first: the visitor stands at B
  await expect(cards.nth(0).getByTestId('branch-name')).toHaveText(S.b.name);
  await expect(cards.nth(0)).toContainText('Nearest');
  await expect(cards.nth(0).getByTestId('branch-distance')).toHaveText('You are here');
  await expect(cards.nth(1).getByTestId('branch-distance')).toHaveText(/^\d+ m away$/);
  // open / closed, as each branch's own hours say
  await expect(cards.nth(0).getByTestId('branch-status')).toHaveAttribute('data-state', 'closed');
  await expect(cards.nth(1).getByTestId('branch-status')).toHaveAttribute('data-state', 'open');
  await expect(cards.nth(1).getByTestId('branch-status')).toHaveText('Open · closes 23:59');
  await expect(cards.nth(1).getByTestId('branch-choose')).toHaveAttribute('aria-pressed', 'true');
  S.evidence.distances = await cards.getByTestId('branch-distance').allInnerTexts();
  S.evidence.statuses = await cards.getByTestId('branch-status').allInnerTexts();
  await page.waitForTimeout(350);                                   // the slide-in transition
  await shot(page, 'B-desktop-branch-dropdown');

  // Escape closes it and gives focus back
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  await expect(trigger).toBeFocused();

  // View on map → a modal map, focused on that branch, with directions
  await trigger.click();
  await cards.nth(0).getByTestId('branch-view-map').click();
  const dialog = page.getByRole('dialog', { name: 'Branches on the map' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByTestId('branch-map')).toBeVisible();
  await expect(dialog.locator('.leaflet-marker-icon.branch-dot')).toHaveCount(2);
  await expect(dialog.locator('.branch-dot--focus')).toHaveAttribute('title', S.b.name);
  const card = dialog.getByTestId('branch-map-card');
  await expect(card).toContainText(S.b.name);
  const href = await card.getByTestId('branch-directions').getAttribute('href');
  expect(href).toMatch(/^https:\/\/www\.google\.com\/maps\/dir\/\?api=1&destination=-?\d+(\.\d+)?,-?\d+(\.\d+)?$/);
  S.evidence.directions = href;
  await page.waitForTimeout(400);
  await shot(page, 'B-desktop-branch-map');

  // Shop at this branch: the page switches to B (address and contents)
  await card.getByTestId('branch-map-choose').click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`[?&]branch=${S.b.id}`));
  await expect(page.getByTestId('storefront-name')).toHaveText(S.b.name);
  await expect(page.getByTestId('branch-current')).toHaveText(S.b.name);
  await ctx.close();
});

test('H the hours card: the status in words, the week with today lit, the ways as chips', async ({ browser }) => {
  const { ctx, page } = await newPage(browser, DESKTOP, S.customer);
  await page.goto(`/shop/${S.a.sellerId}`);
  const hours = page.getByTestId('shop-hours');
  await expect(hours).toBeVisible();
  await expect(hours.getByTestId('open-status')).toHaveAttribute('data-state', 'open');
  await expect(hours.getByTestId('open-status-next')).toHaveText(/^Closes today at 23:59$/);
  await expect(hours.getByTestId('shop-weekday')).toHaveCount(7);
  await expect(hours.locator('[aria-current="date"]')).toHaveCount(1);
  await expect(hours.locator('[aria-current="date"]')).toContainText('Today');
  await expect(hours.getByTestId('shop-fulfilment').getByRole('listitem')).toHaveText(['Collection', 'Delivery', 'Ready in about 15 min']);
  // no printout: the old one-line week is gone
  await expect(hours).not.toContainText('Monday 00:00–23:59 ·');
  await hours.scrollIntoViewIfNeeded();
  await shot(page, 'H-desktop-visit-card');
  // the closed branch: its card says so, with the exception in the days ahead
  await page.goto(`/shop/${S.a.sellerId}?branch=${S.b.id}`);
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', 'closed');
  await expect(page.getByTestId('open-status-next')).toHaveText('Opens tomorrow at 00:00');
  await expect(page.getByTestId('shop-exceptions')).toContainText('Closed — Stocktake');
  await page.getByTestId('shop-hours').scrollIntoViewIfNeeded();
  await shot(page, 'H-desktop-visit-card-closed');
  await ctx.close();
});

test('N the desktop dock: Trade is current on a storefront; Services opens the mega menu', async ({ browser }) => {
  const { ctx, page } = await newPage(browser, DESKTOP, S.customer);
  await page.goto(`/shop/${S.a.sellerId}`);
  const bar = page.locator('nav.navbar .navbar__inner');
  await expect(bar).toBeVisible();
  const radius = await bar.evaluate((el) => parseFloat(getComputedStyle(el).borderTopLeftRadius));
  expect(radius, 'the bar is a rounded, floating pill').toBeGreaterThan(20);
  await expect(page.getByTestId('navbar-trade')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByRole('navigation', { name: 'Mobile navigation' })).toBeHidden();
  await shot(page, 'N-desktop-dock');
  await page.locator('button.navbar__help-trigger').hover();
  const mega = page.locator('.mega-menu--open');
  await expect(mega).toBeVisible();
  await expect(mega.getByRole('menuitem')).toHaveCount(6);
  await page.waitForTimeout(250);
  await shot(page, 'N-desktop-mega-menu');
  await ctx.close();
});

test('N the phone: a floating bottom dock; its centre button opens the services as a full-screen sheet, not a dropdown', async ({ browser }) => {
  const { ctx, page } = await newPage(browser, PHONE, S.customer);
  await page.goto(`/shop/${S.a.sellerId}`);
  const dock = page.getByRole('navigation', { name: 'Mobile navigation' });
  await expect(dock).toBeVisible();
  await expect(dock.getByRole('link', { name: 'Trade' })).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('.navbar__links .navbar__dock .navbar__icon-btn[aria-label="Homes"]')).toBeHidden();
  await shot(page, 'N-phone-storefront-dock');
  const fab = dock.getByRole('button', { name: 'Open menu' });
  await fab.click();
  const sheet = page.getByRole('dialog', { name: 'Menu' });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByRole('button', { name: 'Close menu' })).toBeFocused();
  const box = await sheet.boundingBox();
  const vp = page.viewportSize();
  expect(box.width, 'the sheet spans the screen').toBeGreaterThanOrEqual(vp.width - 1);
  expect(box.y + box.height, 'it rises from the bottom edge').toBeGreaterThanOrEqual(vp.height - 2);
  for (const tile of ['insar', 'trade', 'sell', 'orders', 'agents', 'care', 'message']) {
    await expect(sheet.getByTestId(`mobile-menu-${tile}`)).toBeVisible();
  }
  await page.waitForTimeout(500);
  await shot(page, 'N-phone-menu-sheet');
  await page.keyboard.press('Escape');
  await expect(sheet).toBeHidden();
  await expect(fab).toBeFocused();
  // the branch picker and the map on a phone
  await page.getByTestId('branch-picker').scrollIntoViewIfNeeded();
  await page.getByTestId('branch-picker').click();
  await expect(page.getByTestId('storefront-branches')).toBeVisible();
  await page.waitForTimeout(350);
  await shot(page, 'B-phone-branch-dropdown');
  await page.getByTestId('storefront-branches').getByTestId('branch-view-map').first().click();
  await expect(page.getByRole('dialog', { name: 'Branches on the map' })).toBeVisible();
  await page.waitForTimeout(450);
  await shot(page, 'B-phone-branch-map');
  await page.getByRole('button', { name: 'Close map' }).click();
  await ctx.close();
});

test('F the footer on a storefront: the one site footer, in the navbar colour — Light and Sunset', async ({ browser }) => {
  const { ctx, page } = await newPage(browser, DESKTOP, S.customer);
  S.evidence.footer = {};
  for (const theme of ['light', 'sunset']) {
    await page.goto(`/shop/${S.a.sellerId}`);
    await page.evaluate((t) => {
      localStorage.setItem('weespas_theme', t);
      document.documentElement.setAttribute('data-theme', t);
    }, theme);
    await page.reload();
    await expect(page.locator('footer.footer')).toHaveCount(1);
    await expect(page.getByTestId('app-footer')).toHaveCount(0);
    const colours = await page.evaluate(() => ({
      navbar: getComputedStyle(document.querySelector('nav.navbar .navbar__inner')).backgroundColor,
      footer: getComputedStyle(document.querySelector('footer.footer')).backgroundColor,
      theme: document.documentElement.getAttribute('data-theme'),
    }));
    S.evidence.footer[theme] = colours;
    expect(colours.footer, `${theme}: footer and navbar share one colour`).toBe(colours.navbar);
    await page.locator('footer.footer').scrollIntoViewIfNeeded();
    await shot(page, `F-${theme}-storefront-footer`);
  }
  await ctx.close();
});
