// /trade on phones, tablets and the desktop (Owner, 2026-12-20) — on the REAL stack: the production build, the real
// Weespas and Commerce APIs, disposable PostgreSQL (run-auth-e2e.sh with E2E_DOWNSTREAM=1). Everything is seeded
// through the APIs the app itself uses (sign-up, businesses / shops / catalogue items / publish, POST /posts,
// POST /boosts, POST /listings/{id}/flash-sale). The short videos are real short-video POSTS in Commerce; their media
// files do not exist in this stack (there is no video pipeline here), so a tile shows its fallback — the section, its
// tiles and their order are what is checked, not playback.
//
// Asserted:
//   (a) phone 393 × 851: the exact section order down the page — composer → Trending pills → WeesStock → Quick Buys →
//       4 posts → Short Videos → 4 posts → (Flash Sales) → 4 posts → Quick Buys → 4 posts → Trending → … — with
//       Flash Sales ABSENT while no flash deal is live, and present (two columns, arrows when > 6) once deals are;
//       the timeline holds posts only;
//   (b) Quick Buys is a carousel of two columns × three rows (Owner, 2026-12-22 — was 2 × 6) with its arrows on
//       EITHER SIDE of the grid, level with the cards (never under them), and they page it. The arrows are OVERLAID
//       on the grid's left / right edge (UX sweep F-10: as columns of their own they left the cards 121 px wide on a
//       360 px phone): the two columns use the section's whole width, and the whole section stands between the navbar
//       and the floating cart on a 393 × 851 and on a 360 × 740 screen; the desktop rail is two columns × three rows;
//   (c) Buy puts the item in the shop basket: the floating cart appears bottom-left with the right count; its dialog
//       lists the basket of every shop with the storefront's basket component and links to the order history;
//   (d) the floating cart stays on other pages (/, /shop/…, /trade/orders), clear of the dock and the basket bar;
//   (e) the feed glitch: a business with a near and a far branch + other nearby businesses → the far branch's items
//       come after every nearby item of the other businesses, and no business appears twice in a row where the rule
//       (commerce services/feed_order.py) can avoid it;
//   (f) nothing extends past the viewport sideways (phone, tablet), the page never scrolls sideways; desktop keeps
//       its three columns; screenshots of phone, tablet and desktop in both themes.
const fs = require('fs');
const path = require('path');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });
test.setTimeout(600_000);

const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'trade-mobile');
fs.mkdirSync(SHOTS, { recursive: true });
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const PHONE = { ...devices['Pixel 5'], viewport: { width: 393, height: 851 } };
const TABLET = { viewport: { width: 820, height: 1180 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true };
const DESKTOP = { viewport: { width: 1280, height: 800 } };
const S = { evidence: {} };
const KM = 1 / 111.32;

async function items(api, shopId, prefix, n, price = 5000) {
  const ids = [];
  for (let i = 0; i < n; i += 1) {
    const it = await ok(await api.post(`shops/${shopId}/catalogue/items`, {
      data: { title: `${prefix} ${String(i + 1).padStart(2, '0')}`, description: 'Synthetic item (development data).', price_cents: price + i * 100, stock_qty: 40 },
    }), 201);
    await ok(await api.post(`shops/${shopId}/catalogue/items/${it.id}/publish`, { data: {} }));
    ids.push(String(it.id));
  }
  return ids;
}

async function posts(person, point, n, label, extra = {}) {
  const api = await commerceApi(person);
  const ids = [];
  for (let i = 0; i < n; i += 1) {
    const p = await ok(await api.post('posts', { data: { body: `${label} ${i + 1} — development data`, lat: point.lat, lng: point.lng, author_name: label, ...extra(i) } }), 201);
    ids.push(String(p.id));
  }
  await api.dispose();
  return ids;
}

async function open(browser, options, point = S.point, theme = null) {
  const ctx = await consentedContext(browser, { ...options, ...locatedAt(point), storageState: S.state });
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  if (theme) await ctx.addInitScript((t) => { try { localStorage.setItem('weespas_theme', t); } catch { /* storage off */ } }, theme);
  const page = await ctx.newPage();
  return { ctx, page };
}

/** The phone / tablet column, top to bottom: the fixed sections, then posts and cycle sections, as a list of names. */
async function sectionOrder(page) {
  return page.evaluate(() => {
    const col = document.querySelector('[data-testid="trade-compact"]');
    const out = [];
    for (const el of col.querySelectorAll('.composer, [data-section], [data-testid="timeline-post"]')) {
      if (el.classList.contains('composer')) out.push('composer');
      else if (el.dataset.testid === 'timeline-post') out.push(el.dataset.postKind === 'post' ? 'P' : `NOT-A-POST(${el.dataset.postKind})`);
      else out.push(el.dataset.section);
    }
    return out;
  });
}

/** Scroll down the timeline until `n` posts are rendered (the next pages load as the end comes near; the
 *  "Show more posts" button is the fallback). */
async function loadPosts(page, n) {
  await expect.poll(async () => {
    const have = await page.getByTestId('timeline-post').count();
    if (have < n) {
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const more = page.getByTestId('timeline-more');
      if (await more.isVisible().catch(() => false) && await more.isEnabled().catch(() => false)) await more.click().catch(() => {});
    }
    return have;
  }, { timeout: 90_000, intervals: [500, 1000, 1500] }).toBeGreaterThanOrEqual(n);
}

async function noSideways(page, where, root = '.trade-page') {
  // The site navbar is not part of this page (another workstream owns it): audited and recorded separately, not asserted.
  S.evidence[`navbar ${where}`] = await P.layoutAudit(page, 'nav.navbar');
  const audit = await P.layoutAudit(page, root);
  S.evidence[`layout ${where}`] = audit;
  expect(audit.pageOverflow, `${where}: the page does not scroll sideways`).toBeLessThanOrEqual(0);
  expect(audit.cutOff, `${where}: nothing cut off sideways`).toEqual([]);
  return audit;
}

const overlap = (a, b) => a && b && a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

test.beforeAll(async ({ browser }) => {
  S.point = newPoint();
  S.buyer = await makePerson('trade-buyer');
  // Two nearby businesses with products (Quick Buys), three posters, and a shop that boosts (Trending).
  S.grocer = await makePerson('trade-grocer');
  S.hardware = await makePerson('trade-hardware');
  S.grocerBiz = await createBusiness(S.grocer, 'Grocer', 2, S.point);
  S.hardwareBiz = await createBusiness(S.hardware, 'Hardware', 1, { lat: S.point.lat + 0.3 * KM, lng: S.point.lng });
  const g = await commerceApi(S.grocer);
  S.grocerItems = [...await items(g, S.grocerBiz.shops[0].id, 'Sukuma', 9), ...await items(g, S.grocerBiz.shops[1].id, 'Unga', 9, 12000)];
  const hw = await commerceApi(S.hardware);
  S.hardwareItems = await items(hw, S.hardwareBiz.shops[0].id, 'Nails', 6, 30000);
  for (const id of S.grocerItems.slice(0, 3)) await ok(await g.post('boosts', { data: { target_type: 'listing', target_id: id, tier: 'mtaa', duration_seconds: 7200 } }), 201);
  await hw.dispose();
  await g.dispose();
  S.posters = [await makePerson('trade-poster-a'), await makePerson('trade-poster-b'), await makePerson('trade-poster-c')];
  S.posts = [];
  for (const [k, p] of S.posters.entries()) S.posts.push(...await posts(p, S.point, 9, `Neighbour ${'ABC'[k]} says`, () => ({})));
  S.videos = await posts(S.posters[0], S.point, 3, 'Clip', (i) => ({ is_short_video: true, media_urls: [`/uploads/trade/videos/e2e-clip-${i}.mp4`] }));

  // The feed-glitch world, at a point of its own (few nearby items, so the feed widens and the far branch shows).
  S.glitchPoint = newPoint();
  S.a = await makePerson('glitch-a');
  S.b = await makePerson('glitch-b');
  S.c = await makePerson('glitch-c');
  const aApi = await commerceApi(S.a);
  const aBiz = await ok(await aApi.post('businesses', { data: { trading_name: `Six Branch Co ${Date.now()}` } }), 201);
  const mk = async (api, biz, name, km) => ok(await api.post('shops', { data: { name, display_name: name, business_id: biz, lat: S.glitchPoint.lat + km * KM, lng: S.glitchPoint.lng } }), 201);
  const aNear = await mk(aApi, aBiz.business_id, 'Six Branch Near', 0.2);
  const aFar = await mk(aApi, aBiz.business_id, 'Six Branch Far', 8);
  await items(aApi, aNear.id, 'A near', 4);
  S.aFarItems = await items(aApi, aFar.id, 'A far', 4);                    // the freshest items of all — created last below
  await aApi.dispose();
  const bBiz = await createBusiness(S.b, 'Bee', 1, { lat: S.glitchPoint.lat + 0.4 * KM, lng: S.glitchPoint.lng });
  const cBiz = await createBusiness(S.c, 'Cee', 1, { lat: S.glitchPoint.lat + 0.7 * KM, lng: S.glitchPoint.lng });
  const bApi = await commerceApi(S.b);
  await items(bApi, bBiz.shops[0].id, 'B', 3);
  await bApi.dispose();
  const cApi = await commerceApi(S.c);
  await items(cApi, cBiz.shops[0].id, 'C', 3);
  await cApi.dispose();
  S.glitch = { aSeller: String(aNear.seller_id), aFarShop: String(aFar.id), aNearShop: String(aNear.id) };

  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  await signInViaUi(page, S.buyer);
  await page.waitForLoadState('networkidle').catch(() => {});
  S.state = await ctx.storageState();
  await ctx.close();
});

test.afterAll(async () => { writeEvidence('trade-mobile.json', S.evidence); });

test('phone: the section order, posts only, no Flash Sales while none is live, Quick Buys 2 × 3 with side arrows', async ({ browser }) => {
  const { ctx, page } = await open(browser, PHONE);
  await page.goto('/trade');
  await expect(page.getByTestId('trade-compact')).toBeVisible();
  await expect(page.getByTestId('trending-pills')).toBeVisible();
  await expect(page.getByTestId('quick-buys-top-grid')).toBeVisible();
  await loadPosts(page, 24);
  const order = await sectionOrder(page);
  S.evidence['phone order (no flash)'] = order;
  const expected = ['composer', 'trending', 'markets', 'quick',
    'P', 'P', 'P', 'P', 'shorts', 'P', 'P', 'P', 'P', 'quick', 'P', 'P', 'P', 'P', 'trending',
    'P', 'P', 'P', 'P', 'shorts', 'P', 'P', 'P', 'P', 'quick', 'P', 'P', 'P', 'P', 'trending'];
  expect(order.slice(0, expected.length)).toEqual(expected);
  expect(order.filter((x) => x.startsWith('NOT-A-POST'))).toEqual([]);
  expect(order).not.toContain('flash');
  await expect(page.locator('[data-testid^="flash-sales"]')).toHaveCount(0);

  // Quick Buys: 6 cards in two columns and three rows, inside the viewport; the arrows sit LEFT and RIGHT of the grid,
  // vertically within it — the person never scrolls past the cards to page them — and they page it
  const grid = page.getByTestId('quick-buys-top-grid');
  await grid.scrollIntoViewIfNeeded();
  const boxes = await grid.getByTestId('quick-buy-card').evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top + window.scrollY), right: r.right }; }));
  expect(boxes).toHaveLength(6);
  expect(new Set(boxes.map((b) => b.x)).size).toBe(2);
  expect(new Set(boxes.map((b) => b.y)).size).toBe(3);
  expect(Math.max(...boxes.map((b) => b.right))).toBeLessThanOrEqual(393);
  const g = await grid.boundingBox();
  const pb = await page.getByTestId('quick-buys-top-prev').boundingBox();
  const nb = await page.getByTestId('quick-buys-top-next').boundingBox();
  // overlaid on the grid's LEFT and RIGHT edge: each arrow straddles (or touches) its edge, takes none of the grid's
  // width, is a ≥ 40 px target inside the viewport, and sits vertically within the cards — never under them
  expect(pb.x, 'the previous arrow starts at / before the grid\'s left edge').toBeLessThanOrEqual(g.x + 2);
  expect(pb.x + pb.width, '… and reaches it').toBeGreaterThanOrEqual(g.x - 2);
  expect(pb.x + pb.width / 2, '… on the left edge region').toBeLessThanOrEqual(g.x + 28);
  expect(nb.x + nb.width, 'the next arrow ends at / after the grid\'s right edge').toBeGreaterThanOrEqual(g.x + g.width - 2);
  expect(nb.x, '… and reaches it').toBeLessThanOrEqual(g.x + g.width + 2);
  expect(nb.x + nb.width / 2, '… on the right edge region').toBeGreaterThanOrEqual(g.x + g.width - 28);
  for (const b of [pb, nb]) {
    expect(b.y, 'an arrow is level with the cards, not under them').toBeGreaterThanOrEqual(g.y);
    expect(b.y + b.height).toBeLessThanOrEqual(g.y + g.height);
    expect(Math.min(b.width, b.height), 'a ≥ 40 px tap target').toBeGreaterThanOrEqual(40);
    expect(b.x).toBeGreaterThanOrEqual(0);
  }
  expect(nb.x + nb.width).toBeLessThanOrEqual(393);
  // the arrows take no layout width: the two columns span the section's content box, and a card is wider than the
  // 138 px the gutter version left it
  const geo = await page.getByTestId('quick-buys-top').evaluate((sec) => {
    const cs = getComputedStyle(sec); const r = sec.getBoundingClientRect();
    const cards = Array.from(sec.querySelectorAll('[data-testid="quick-buy-card"]')).map((c) => c.getBoundingClientRect());
    // a text row is cut vertically when its box is lower than its content (the title is clamped to whole lines: its
    // box must be a whole number of its 17 px lines) — and a PRICE is never cut sideways either
    const clipped = Array.from(sec.querySelectorAll('.tp-card__meta, .st-price, .tp-card__buy')).filter((e) => e.scrollHeight > e.clientHeight + 1).length
      + Array.from(sec.querySelectorAll('.tp-card__title')).filter((e) => { const lh = parseFloat(getComputedStyle(e).lineHeight); return !(lh >= parseFloat(getComputedStyle(e).fontSize) * 1.25) || Math.abs(e.clientHeight / lh - Math.round(e.clientHeight / lh)) > 0.05; }).length
      + Array.from(sec.querySelectorAll('.st-price')).filter((e) => e.scrollWidth > e.clientWidth + 1).length;
    const bodyOverflow = Array.from(sec.querySelectorAll('.tp-card__body')).filter((e) => e.scrollHeight > e.clientHeight + 1).length;
    return { content: r.width - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth),
      cardW: cards.map((c) => Math.round(c.width)), cardH: Array.from(new Set(cards.map((c) => Math.round(c.height)))), clipped, bodyOverflow };
  });
  S.evidence['phone quick buys geometry'] = { grid: g, prev: pb, next: nb, ...geo };
  expect(g.width, 'the grid is as wide as the section\'s content box').toBeGreaterThanOrEqual(geo.content - 1);
  expect(Math.min(...geo.cardW), 'two columns at the full width (was 138 px with arrow gutters)').toBeGreaterThanOrEqual(165);
  expect(geo.cardH, 'every card of the page has one height').toHaveLength(1);
  expect(geo.clipped, 'no text row of a card is clipped, no price is cut').toBe(0);
  expect(geo.bodyOverflow, 'no card body overflows its fixed height').toBe(0);
  // the whole page of the carousel — six cards and both arrows — fits one phone screen
  const section = await page.getByTestId('quick-buys-top').boundingBox();
  expect(section.height, 'the Quick Buys carousel fits one 851 px screen').toBeLessThanOrEqual(851);
  await page.getByTestId('quick-buys-top').screenshot({ path: path.join(SHOTS, 'phone-quick-buys-carousel.png') });
  const firstBefore = await grid.getByTestId('quick-buy-card').first().getAttribute('data-item-id');
  await expect(page.getByTestId('quick-buys-top-page')).toHaveText(/^1 \/ [2-9]/);
  await page.getByTestId('quick-buys-top-next').click();
  await expect(page.getByTestId('quick-buys-top-page')).toHaveText(/^2 \//);
  expect(await grid.getByTestId('quick-buy-card').first().getAttribute('data-item-id')).not.toBe(firstBefore);
  await page.getByTestId('quick-buys-top-prev').click();
  await expect(page.getByTestId('quick-buys-top-page')).toHaveText(/^1 \//);

  await page.evaluate(() => window.scrollTo(0, 0));
  await noSideways(page, 'phone /trade');
  await page.screenshot({ path: path.join(SHOTS, 'phone-light-top.png') });
  // a tall page at the phone's pixel ratio: viewport shots down the page instead of one full-page image
  for (const [k, y] of [1200, 2600, 4200].entries()) {
    await page.evaluate((top) => window.scrollTo(0, top), y);
    await page.waitForTimeout(300);
    await page.screenshot({ path: path.join(SHOTS, `phone-light-scroll-${k + 1}.png`) });
  }
  await ctx.close();
});

test('phone: with live flash deals the cycle includes Flash Sales (two columns, arrows when more than six)', async ({ browser }) => {
  const g = await commerceApi(S.grocer);
  for (const id of S.grocerItems.slice(9, 16)) {
    await ok(await g.post(`listings/${id}/flash-sale`, { data: { flash_price_cents: 1000, duration_seconds: 3600 } }));
  }
  await g.dispose();
  const { ctx, page } = await open(browser, PHONE);
  await page.goto('/trade');
  await expect(page.getByTestId('trade-compact')).toBeVisible();
  await loadPosts(page, 24);
  const order = await sectionOrder(page);
  S.evidence['phone order (flash live)'] = order;
  const expected = ['composer', 'trending', 'markets', 'quick',
    'P', 'P', 'P', 'P', 'shorts', 'P', 'P', 'P', 'P', 'flash', 'P', 'P', 'P', 'P', 'quick', 'P', 'P', 'P', 'P', 'trending',
    'P', 'P', 'P', 'P', 'shorts', 'P', 'P', 'P', 'P', 'flash'];
  expect(order.slice(0, expected.length)).toEqual(expected);
  // a section mounts as it comes near the viewport: bring its (space-reserving) slot into view first
  await page.locator('[data-testid="cycle-flash"]').first().scrollIntoViewIfNeeded();
  const flash = page.getByTestId('flash-sales-0');
  await flash.scrollIntoViewIfNeeded();
  await expect(flash.getByTestId('flash-sale-card')).toHaveCount(6);
  const xs = await flash.getByTestId('flash-sale-card').evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().left)));
  expect(new Set(xs).size).toBe(2);
  await page.getByTestId('flash-sales-0-next').click();
  await expect(flash.getByTestId('flash-sale-card')).toHaveCount(1);
  await noSideways(page, 'phone /trade with flash');
  await flash.screenshot({ path: path.join(SHOTS, 'phone-flash-sales.png') });
  await ctx.close();
  // Flash Sales is a NATIONWIDE grid: end this run's deals (the seller's own DELETE route) so a later run on the same
  // stack — the release tier runs this file once per project — starts again with no live deal.
  const end = await commerceApi(S.grocer);
  for (const id of S.grocerItems.slice(9, 16)) await ok(await end.delete(`listings/${id}/flash-sale`));
  await end.dispose();
});

test('phone: Buy fills the shop basket — the floating cart appears with the count, its dialog lists every basket, and it follows the person', async ({ browser }) => {
  const { ctx, page } = await open(browser, PHONE);
  await page.goto('/trade');
  const grid = page.getByTestId('quick-buys-top-grid');
  await expect(grid).toBeVisible();
  await expect(page.getByTestId('floating-cart')).toHaveCount(0);
  const cards = grid.getByTestId('quick-buy-card');
  const first = cards.first();
  const firstShop = await first.getAttribute('data-shop-id');
  const put = page.waitForResponse((r) => r.request().method() === 'PUT' && /\/basket\/items$/.test(new URL(r.url()).pathname));
  await first.getByTestId('trade-buy').click();
  expect((await put).status()).toBe(200);
  const cart = page.getByTestId('floating-cart');
  await expect(cart).toBeVisible();
  await expect(cart).toHaveAttribute('data-count', '1');
  await expect(first.getByTestId('stepper-quantity')).toHaveText('1');
  // a second item from ANOTHER shop
  const otherIndex = (await cards.evaluateAll((els) => els.map((e) => e.dataset.shopId))).findIndex((id) => id !== firstShop);
  expect(otherIndex, 'the first Quick Buys page holds items of more than one shop').toBeGreaterThan(0);
  const other = cards.nth(otherIndex);
  const otherShop = await other.getAttribute('data-shop-id');
  expect(otherShop).not.toBe(firstShop);
  await other.getByTestId('trade-buy').click();
  await expect(cart).toHaveAttribute('data-count', '2');

  // placement: bottom-left, above the dock, inside the viewport
  const vp = page.viewportSize();
  const cartBox = await cart.boundingBox();
  const dock = await page.locator('nav.bottom-nav').boundingBox();
  expect(cartBox.x).toBeLessThan(vp.width / 2);
  expect(cartBox.x).toBeGreaterThanOrEqual(0);
  expect(cartBox.y + cartBox.height).toBeLessThanOrEqual(dock.y);
  expect(overlap(cartBox, dock)).toBeFalsy();
  await page.screenshot({ path: path.join(SHOTS, 'phone-floating-cart.png') });

  // the dialog: both baskets with the storefront basket component and the order history
  await cart.click();
  const dialog = page.getByTestId('floating-cart-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute('aria-modal', 'true');
  await expect(page.getByTestId('floating-cart-close')).toBeFocused();
  await expect(dialog.getByTestId('floating-cart-basket')).toHaveCount(2);
  expect((await dialog.getByTestId('floating-cart-basket').evaluateAll((els) => els.map((e) => e.dataset.shopId))).sort()).toEqual([firstShop, otherShop].sort());
  await expect(dialog.getByTestId('basket-line')).toHaveCount(2);
  await expect(dialog.getByTestId('checkout-form')).toHaveCount(2);
  // each basket card shows its whole panel (nothing clipped inside the card), and its checkout button can be reached
  const clipped = await dialog.getByTestId('floating-cart-basket').evaluateAll((els) => els.map((e) => e.scrollHeight - e.clientHeight));
  expect(Math.max(...clipped), 'no basket card clips its own content').toBeLessThanOrEqual(1);
  await dialog.getByTestId('basket-checkout').last().scrollIntoViewIfNeeded();
  await expect(dialog.getByTestId('basket-checkout').last()).toBeInViewport();
  await expect(dialog.getByTestId('floating-cart-orders')).toHaveAttribute('href', '/trade/orders');
  await page.screenshot({ path: path.join(SHOTS, 'phone-floating-cart-dialog.png') });
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(cart).toBeFocused();

  // it follows the person: /, the shop (above the basket bar), the order history
  for (const where of ['/', `/trade/shops/${firstShop}`, '/trade/orders']) {
    await page.goto(where);
    await expect(page.getByTestId('floating-cart')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('floating-cart')).toHaveAttribute('data-count', '2');
    const box = await page.getByTestId('floating-cart').boundingBox();
    const d = await page.locator('nav.bottom-nav').boundingBox();
    expect(overlap(box, d), `${where}: not over the dock`).toBeFalsy();
    const bar = page.getByTestId('basket-bar');
    if (await bar.count()) {
      expect(overlap(box, await bar.boundingBox()), `${where}: not over the storefront basket bar`).toBeFalsy();
      S.evidence['shop page: basket bar and floating cart'] = { cart: box, bar: await bar.boundingBox() };
    }
    await page.screenshot({ path: path.join(SHOTS, `phone-cart-on-${where === '/' ? 'home' : where.split('/').slice(1, 3).join('-')}.png`) });
  }
  await ctx.close();
});

for (const [name, device] of [['393 × 851', PHONE], ['360 × 740', { ...devices['Pixel 5'], viewport: { width: 360, height: 740 }, screen: { width: 360, height: 740 } }]]) {
  test(`phone ${name}: the whole Quick Buys carousel stands between the navbar and the floating cart / dock; the arrows overlay the grid`, async ({ browser }) => {
    // the buyer's basket is not empty (the test above): the floating cart is on screen
    const { ctx, page } = await open(browser, device);
    await page.goto('/trade');
    const section = page.getByTestId('quick-buys-top');
    await expect(page.getByTestId('quick-buys-top-grid')).toBeVisible();
    await expect(page.getByTestId('floating-cart')).toBeVisible({ timeout: 20_000 });
    // bring the section's top just under the navbar, at rest (the site scrolls smoothly)
    await page.evaluate(() => {
      const sec = document.querySelector('[data-testid="quick-buys-top"]');
      const nav = document.querySelector('nav.navbar').getBoundingClientRect();
      window.scrollTo({ top: window.scrollY + sec.getBoundingClientRect().top - nav.bottom - 6, behavior: 'instant' });
    });
    await page.waitForTimeout(300);
    const nav = await page.locator('nav.navbar').boundingBox();
    const dock = await page.locator('nav.bottom-nav').boundingBox();
    const cart = await page.getByTestId('floating-cart').boundingBox();
    const sec = await section.boundingBox();
    const grid = await page.getByTestId('quick-buys-top-grid').boundingBox();
    const cards = await page.getByTestId('quick-buys-top-grid').getByTestId('quick-buy-card').evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }; }));
    S.evidence[`quick buys fit ${name}`] = { navbarBottom: nav.y + nav.height, sectionTop: sec.y, sectionBottom: sec.y + sec.height, cartTop: cart.y, dockTop: dock.y, sectionHeight: sec.height, cards };
    expect(sec.y, 'the section starts below the navbar').toBeGreaterThanOrEqual(nav.y + nav.height);
    expect(sec.y + sec.height, 'the section ends above the floating cart').toBeLessThanOrEqual(cart.y);
    expect(sec.y + sec.height, '… and above the dock').toBeLessThanOrEqual(dock.y);
    expect(cards).toHaveLength(6);
    expect(new Set(cards.map((c) => c.x)).size).toBe(2);
    expect(Math.min(...cards.map((c) => c.w)), `cards on ${name}`).toBeGreaterThanOrEqual(name.startsWith('360') ? 145 : 160);
    expect(grid.width).toBeGreaterThanOrEqual(2 * Math.min(...cards.map((c) => c.w)));
    await page.screenshot({ path: path.join(SHOTS, `phone-quick-buys-fit-${name.replace(/[^0-9]+/g, 'x')}.png`) });
    await section.screenshot({ path: path.join(SHOTS, `phone-quick-buys-section-${name.replace(/[^0-9]+/g, 'x')}.png`) });
    await ctx.close();
  });
}

test('feed glitch: a far branch does not ride on a near branch, and no business runs back to back', async ({ browser }) => {
  const { ctx, page } = await open(browser, DESKTOP, S.glitchPoint);
  const feeds = [];
  page.on('response', async (r) => { if (/\/api\/v1\/feed\?/.test(r.url())) feeds.push(r.url()); });
  await page.goto('/trade');
  const feed = page.locator('.product-feed');
  await expect(feed.getByTestId('product-card').first()).toBeVisible({ timeout: 30_000 });
  for (let i = 0; i < 6 && await page.getByRole('button', { name: 'Show more' }).count(); i += 1) {
    await page.getByRole('button', { name: 'Show more' }).click();
    await page.waitForTimeout(600);
  }
  const cards = await feed.getByTestId('product-card').evaluateAll((els) => els.map((e) => ({
    title: e.querySelector('h3, .product-card__title')?.textContent?.trim() ?? '', shop: e.dataset.shopId, seller: e.dataset.sellerId,
    distance: Number(e.dataset.distanceM), sponsored: e.dataset.sponsored === 'true',
  })));
  const organic = cards.filter((c) => !c.sponsored);
  S.evidence['feed glitch order'] = organic.map((c) => `${c.title} @${c.distance}m`);
  const far = organic.map((c, i) => (c.shop === S.glitch.aFarShop ? i : -1)).filter((i) => i >= 0);
  expect(far.length, 'the far branch is in the (widened) feed at all').toBe(4);
  const nearOthers = organic.map((c, i) => (c.seller !== S.glitch.aSeller && c.distance < 2000 ? i : -1)).filter((i) => i >= 0);
  expect(nearOthers.length).toBe(6);
  expect(Math.max(...nearOthers), 'every nearby item of the other businesses comes before the far branch').toBeLessThan(Math.min(...far));
  // each item carries its own branch's distance
  for (const i of far) expect(organic[i].distance).toBeGreaterThan(7000);
  // no business twice in a row while another business's item is near enough (current or next band)
  const BANDS = [500, 1000, 2000, 5000, 10000, 20000];
  const band = (d) => BANDS.filter((e) => d > e).length;
  for (let k = 0; k + 1 < organic.length; k += 1) {
    if (organic[k].seller !== organic[k + 1].seller) continue;
    const b = band(organic[k + 1].distance);
    const others = organic.slice(k + 1).filter((c) => c.seller !== organic[k].seller && band(c.distance) <= b + 1);
    expect(others, `avoidable repeat at ${k}: ${S.evidence['feed glitch order'].join(' | ')}`).toEqual([]);
  }
  await page.screenshot({ path: path.join(SHOTS, 'desktop-feed-glitch.png') });
  await ctx.close();
});

test('tablet and desktop layouts, both themes; nothing cut off sideways', async ({ browser }) => {
  for (const theme of ['light', 'sunset']) {
    const phone = await open(browser, PHONE, S.point, theme);
    await phone.page.goto('/trade');
    await expect(phone.page.getByTestId('quick-buys-top-grid')).toBeVisible();
    await noSideways(phone.page, `phone ${theme}`);
    await phone.page.screenshot({ path: path.join(SHOTS, `phone-${theme}.png`) });
    await phone.ctx.close();

    const tab = await open(browser, TABLET, S.point, theme);
    await tab.page.goto('/trade');
    await expect(tab.page.getByTestId('trade-compact')).toBeVisible();
    await expect(tab.page.getByTestId('quick-buys-top-grid')).toBeVisible();
    const cols = await tab.page.getByTestId('quick-buys-top-grid').getByTestId('quick-buy-card')
      .evaluateAll((els) => new Set(els.map((e) => Math.round(e.getBoundingClientRect().left))).size);
    expect(cols, 'tablet Quick Buys: three columns').toBe(3);
    await loadPosts(tab.page, 8);
    await noSideways(tab.page, `tablet ${theme}`);
    await tab.page.screenshot({ path: path.join(SHOTS, `tablet-${theme}.png`) });
    await tab.page.evaluate(() => window.scrollTo(0, 1400));
    await tab.page.screenshot({ path: path.join(SHOTS, `tablet-${theme}-timeline.png`) });
    await tab.ctx.close();

    const desk = await open(browser, DESKTOP, S.point, theme);
    await desk.page.goto('/trade');
    await expect(desk.page.getByTestId('trending-rail')).toBeVisible();
    await expect(desk.page.locator('.trade-page__rail-right')).toBeVisible();
    await expect(desk.page.locator('.product-feed').getByTestId('product-card').first()).toBeVisible();
    await expect(desk.page.getByTestId('trade-compact')).toHaveCount(0);
    await expect(desk.page.locator('.trade-page__rail-right').getByTestId('quick-buys-grid')).toBeVisible();
    // the rail: two columns × three rows (six a page), the WeesStock Markets grid's 8 px gap, the pager under the grid
    const rail = await desk.page.locator('.trade-page__rail-right').getByTestId('quick-buys-grid').getByTestId('quick-buy-card')
      .evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), right: Math.round(r.right) }; }));
    S.evidence[`desktop rail ${theme}`] = rail;
    expect(rail, 'desktop rail Quick Buys: six a page').toHaveLength(6);
    expect(new Set(rail.map((b) => b.x)).size, 'desktop rail Quick Buys: two columns').toBe(2);
    expect(new Set(rail.map((b) => b.y)).size, 'desktop rail Quick Buys: three rows').toBe(3);
    const xs = Array.from(new Set(rail.map((b) => b.x))).sort((a, b) => a - b);
    expect(xs[1] - (xs[0] + rail[0].w), 'the Markets grid\'s 8 px gap').toBeGreaterThanOrEqual(7);
    expect(xs[1] - (xs[0] + rail[0].w)).toBeLessThanOrEqual(9);
    await desk.page.locator('.trade-page__rail-right').getByTestId('quick-buys').screenshot({ path: path.join(SHOTS, `desktop-quick-buys-rail-${theme}.png`) }).catch(() => {});
    await noSideways(desk.page, `desktop ${theme}`);
    await desk.page.screenshot({ path: path.join(SHOTS, `desktop-${theme}.png`) });
    await desk.ctx.close();
  }
});
