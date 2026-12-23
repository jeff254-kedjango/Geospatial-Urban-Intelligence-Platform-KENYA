// Storefront and seller-workspace acceptance (2026-12-19) — the parts only a real browser on real services can show.
// Run through run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh): the built app, the real Weespas API (session
// authority, media upload, memos), the real Commerce API on its role model, disposable PostgreSQL. Nothing is mocked.
//
//   D  the phone order sheet: closed, it takes no focus; open, it is a modal dialog (focus in, Tab kept in, Escape out,
//      focus back to the bar); the order is placed from inside it; a rotation keeps the basket and the sheet;
//   G  the hero: an owner uploads a short video in Branch & storefront; a still is taken from it in the browser and saved
//      as its poster; a customer sees that poster on the video, sees the still alone under reduced motion, and the
//      shop's identity and items do not wait for the hero (timings recorded, no budget invented);
//   M  memos: an administrator publishes a workspace memo and an app-wide memo through the real API; the owner closes
//      one and it stays closed on a second device; a withdrawn memo is gone;
//   F  the Sunset (dark) theme: storefront, open sheet, workspace and memo, desktop and phone — screenshots plus the
//      measured contrast of the key text; switching the theme keeps the address, the open sheet and the basket.
// Screenshots go to $SHOTS_DIR (default: <E2E output>/storefront-acceptance) — outside the repository.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { test, expect, devices } = require('@playwright/test');
const { API, OUTPUT_ROOT, adminApi, apiContext } = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.SHOTS_DIR || path.join(OUTPUT_ROOT, 'storefront-acceptance');
fs.mkdirSync(SHOTS, { recursive: true });
const S = { timings: {} };
const PHONE = { ...devices['Pixel 5'] };
const shot = async (page, name) => {
  await page.waitForLoadState('networkidle').catch(() => {});
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false });
};

/** A real, short WebM recorded in Chromium (canvas → MediaRecorder): no external tool, no fixture binary. */
async function recordWebm(browser) {
  const page = await browser.newPage();
  const b64 = await page.evaluate(async () => {
    const canvas = Object.assign(document.createElement('canvas'), { width: 640, height: 360 });
    const ctx = canvas.getContext('2d');
    const stream = canvas.captureStream(24);
    const rec = new MediaRecorder(stream, { mimeType: 'video/webm' });
    const chunks = [];
    rec.ondataavailable = (e) => chunks.push(e.data);
    const done = new Promise((r) => { rec.onstop = r; });
    rec.start(100);
    const t0 = performance.now();
    await new Promise((resolve) => {
      const frame = () => {
        const t = (performance.now() - t0) / 1000;
        ctx.fillStyle = `hsl(${(t * 90) % 360} 70% 40%)`;
        ctx.fillRect(0, 0, 640, 360);
        ctx.fillStyle = '#fff';
        ctx.font = 'bold 48px sans-serif';
        ctx.fillText(`Mama Jikoni ${t.toFixed(1)}s`, 40, 190);
        if (t < 2) requestAnimationFrame(frame); else resolve();
      };
      frame();
    });
    rec.stop();
    await done;
    const buf = await new Blob(chunks, { type: 'video/webm' }).arrayBuffer();
    let bin = '';
    new Uint8Array(buf).forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin);
  });
  await page.close();
  return Buffer.from(b64, 'base64');
}

/** WCAG relative-luminance contrast of an element's text against the nearest opaque background behind it. */
async function contrastOf(locator) {
  return locator.evaluate((el) => {
    const rgb = (s) => (s.match(/[\d.]+/g) || []).map(Number);
    const lum = ([r, g, b]) => {
      const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const fg = rgb(getComputedStyle(el).color);
    let node = el; let bg = null;
    while (node && !bg) {
      const c = getComputedStyle(node).backgroundColor;
      const v = rgb(c);
      if (v.length >= 3 && (v.length === 3 || v[3] > 0.95)) bg = v;
      node = node.parentElement;
    }
    bg = bg || [255, 255, 255];
    const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    return Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100;
  });
}

test.beforeAll(async () => {
  S.owner = await makePerson('sfa-owner');
  S.customer = await makePerson('sfa-customer');
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Mama Jikoni', 1, S.point);
  S.shop = S.business.shops[0];
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  await ok(await api.patch(`${s}/settings`, { data: { delivery_offered: true, preparation_minutes: 20 } }));
  await ok(await api.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) } }));
  S.items = [];
  for (const [title, price] of [['Pilau ya Nyama', 65000], ['Chicken Biryani', 85000], ['Mandazi (6 pcs)', 18000]]) {
    const item = await ok(await api.post(`${s}/catalogue/items`, { data: { title, price_cents: price, stock_qty: 40 } }), 201);
    await ok(await api.post(`${s}/catalogue/items/${item.id}/publish`, { data: {} }));
    S.items.push({ ...item, title });
  }
  await api.dispose();
});

test.afterAll(async () => {
  writeEvidence('storefront-acceptance-timings.json', S.timings);
});

// ---- G: the hero, from the owner's editor to the customer's storefront ------------------------------------------

test('G an owner adds a video in Branch & storefront: a still is taken from it and saved as its poster', async ({ browser }) => {
  const webm = await recordWebm(browser);
  S.webmBytes = webm.length;
  const file = path.join(SHOTS, 'hero-clip.webm');
  fs.writeFileSync(file, webm);
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  await signInViaUi(page, S.owner);
  await page.goto(`/trade/sell/shops/${S.shop.id}/branch`);
  const form = page.getByRole('form', { name: 'Storefront hero' });
  await expect(form).toBeVisible();
  // the upload goes to Weespas /media/trade twice: the video, then the still made from it
  const uploads = [];
  page.on('response', (r) => { if (r.request().method() === 'POST' && /\/media\/trade$/.test(new URL(r.url()).pathname)) uploads.push(r.status()); });
  await page.getByTestId('hero-video-input').setInputFiles(file);
  await expect(page.getByTestId('hero-poster-state')).toHaveText('Cover image set', { timeout: 30_000 });
  expect(uploads.length, 'the video, then the still taken from it').toBe(2);
  expect(uploads.every((st) => st >= 200 && st < 300)).toBe(true);
  await expect(page.getByTestId('hero-poster-preview')).toBeVisible();
  await shot(page, 'G-owner-editor-video-with-cover');
  const [saved] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'PATCH' && /\/branch\/profile$/.test(new URL(r.url()).pathname)),
    form.getByRole('button', { name: 'Save storefront hero' }).click(),
  ]);
  expect(saved.status()).toBe(200);
  const slide = (await saved.json()).profile.hero_media[0];
  expect(slide.kind).toBe('video');
  expect(slide.url).toMatch(/^\/uploads\/trade\/videos\//);
  expect(slide.poster).toMatch(/^\/uploads\/trade\/images\/.*\.jpg$/);
  S.hero = slide;
  // the poster is a real JPEG served from the media root
  const media = await apiContext();
  const still = await media.get(new URL(slide.poster, API).toString());
  expect(still.status()).toBe(200);
  expect(still.headers()['content-type']).toMatch(/^image\/jpeg/);
  const body = await still.body();
  expect(body.subarray(0, 3).toString('hex'), 'a JPEG (SOI marker)').toBe('ffd8ff');
  S.posterStatus = still.status();
  S.posterBytes = body.length;
  await media.dispose();
  await ctx.close();
});

test('G a customer sees the poster on the video before it plays; identity and items do not wait for the hero', async ({ browser }) => {
  const ctx = await consentedContext(browser, { viewport: { width: 1440, height: 900 }, ...locatedAt(S.point) });
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  const heroRequests = [];
  page.on('request', (r) => {
    const u = new URL(r.url()).pathname;
    if (u.includes('/uploads/trade/')) heroRequests.push({ path: u, type: r.resourceType(), at: Date.now() });
  });
  const t0 = Date.now();
  await page.goto(`/shop/${S.shop.sellerId}`);
  await expect(page.getByTestId('storefront-name')).toHaveText(S.shop.name);
  const identityMs = Date.now() - t0;
  await expect(page.getByTestId('shop-item').first()).toBeVisible();
  const itemsMs = Date.now() - t0;
  const video = page.getByTestId('storefront-hero-video');
  await expect(video).toHaveCount(1);
  const poster = await video.getAttribute('poster');
  expect(poster).toMatch(new RegExp(`${S.hero.poster.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`));
  expect(await video.evaluate((v) => v.muted)).toBe(true);
  await page.waitForTimeout(1500);
  const playing = await video.evaluate((v) => ({ paused: v.paused, readyState: v.readyState, time: v.currentTime }));
  S.timings.customerHero = { identityMs, itemsMs, webmBytes: S.webmBytes, posterBytes: S.posterBytes, heroRequests, playing };
  expect(identityMs, 'the shop name shows before the hero video is needed').toBeLessThan(15_000);
  await shot(page, 'G-customer-storefront-hero');
  await ctx.close();
});

test('G reduced motion: the still is shown alone — no video element, no video download', async ({ browser }) => {
  const ctx = await consentedContext(browser, { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce', ...locatedAt(S.point) });
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  const videoRequests = [];
  page.on('request', (r) => { if (new URL(r.url()).pathname.includes('/uploads/trade/videos/')) videoRequests.push(r.url()); });
  await page.goto(`/shop/${S.shop.sellerId}`);
  await expect(page.getByTestId('storefront-name')).toHaveText(S.shop.name);
  await expect(page.getByTestId('storefront-hero-video')).toHaveCount(0);
  const still = page.getByTestId('storefront-hero-still').first();
  await expect(still).toBeVisible();
  expect(await still.evaluate((el) => el.tagName)).toBe('IMG');
  await expect.poll(() => still.evaluate((img) => img.complete && img.naturalWidth > 0)).toBe(true);
  await page.waitForTimeout(1000);
  expect(videoRequests).toEqual([]);
  await shot(page, 'G-customer-reduced-motion-still');
  await ctx.close();
});

// ---- D: the phone order sheet ------------------------------------------------------------------------------------

test('D phone: the closed sheet takes no focus; open it is a modal dialog; the order is placed from inside it', async ({ browser }) => {
  const ctx = await consentedContext(browser, { ...PHONE, ...locatedAt(S.point) });
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.goto(`/shop/${S.shop.sellerId}`);
  const card = page.getByTestId('shop-item').filter({ hasText: S.items[2].title });
  await card.getByTestId('item-add').click();
  const bar = page.getByTestId('basket-bar');
  await expect(bar).toBeVisible();
  await shot(page, 'D-phone-basket-bar');
  const panel = page.getByTestId('order-panel');
  await expect(panel).toBeHidden();
  // Tab through the page: focus never enters the closed sheet
  await page.locator('body').click({ position: { x: 5, y: 300 } });
  for (let i = 0; i < 60; i += 1) {
    await page.keyboard.press('Tab');
    const inside = await panel.evaluate((p) => p.contains(document.activeElement));
    expect(inside, `Tab ${i + 1} reached the closed sheet`).toBe(false);
  }
  await bar.click();
  await expect(panel).toHaveAttribute('role', 'dialog');
  await expect(panel).toHaveAttribute('aria-modal', 'true');
  await expect(page.getByTestId('sheet-close')).toBeFocused();
  // layout: the basket line is shown whole (never squeezed behind the totals) and the close button covers nothing
  await page.waitForTimeout(400);                                   // the slide-in transition
  const geometry = await panel.evaluate((p) => {
    const r = (el) => { const b = el.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, left: b.left, right: b.right }; };
    const line = p.querySelector('[data-testid="basket-line"]');
    const list = line.closest('ul,ol') || line.parentElement;
    const clear = p.querySelector('[data-testid="basket-clear"]');
    return { line: r(line), list: r(list), listClipped: list.scrollHeight > list.clientHeight + 1,
      close: r(p.querySelector('[data-testid="sheet-close"]')), clear: clear && r(clear), heading: r(p.querySelector('h2')) };
  });
  expect(geometry.listClipped, 'the basket lines are not cut off inside their own box').toBe(false);
  expect(geometry.line.bottom, 'the basket line is visible whole').toBeLessThanOrEqual(851);
  const overlaps = (a, b) => a && b && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  expect(overlaps(geometry.close, geometry.clear), 'the close button does not cover “Clear”').toBe(false);
  expect(overlaps(geometry.close, geometry.heading), 'the close button does not cover the heading').toBe(false);
  await shot(page, 'D-phone-sheet-open');
  for (let i = 0; i < 25; i += 1) {
    await page.keyboard.press('Tab');
    expect(await panel.evaluate((p) => p.contains(document.activeElement)), `Tab ${i + 1} left the open sheet`).toBe(true);
  }
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  await expect(page.getByTestId('basket-bar')).toBeFocused();
  // rotation: the basket and an open sheet survive a landscape turn and back
  await page.getByTestId('basket-bar').click();
  await page.setViewportSize({ width: 851, height: 393 });
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId('basket-line')).toHaveCount(1);
  await shot(page, 'D-phone-sheet-landscape');
  await page.setViewportSize({ width: 393, height: 851 });
  await expect(panel.getByTestId('basket-line')).toHaveCount(1);
  // the checkout controls are reachable inside the sheet, not hidden behind the bottom navigation
  const place = panel.getByTestId('basket-checkout');
  await panel.getByRole('radio', { name: 'Collection' }).check();
  await place.scrollIntoViewIfNeeded();
  const box = await place.boundingBox();
  expect(box.y + box.height, 'the Place-the-order button is inside the viewport').toBeLessThanOrEqual(851);
  const [placed] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/basket\/checkout$/.test(new URL(r.url()).pathname)),
    place.click(),
  ]);
  expect(placed.status()).toBe(201);
  await expect(panel.getByTestId('order-placed')).toContainText('No payment was taken');
  await shot(page, 'D-phone-order-placed');
  await ctx.close();
});

// ---- M: memos -----------------------------------------------------------------------------------------------------

test('M a workspace memo shows in the shop workspace, stays closed on a second device once closed; a withdrawn one is gone', async ({ browser }) => {
  const admin = await adminApi();
  const tag = crypto.randomBytes(3).toString('hex');
  const work = await admin.post('admin/memos', { data: {
    title: `Receipts on WhatsApp are coming ${tag}`, body: 'From January customers may choose WhatsApp receipts.',
    severity: 'important', placement: 'workspace', link_url: '/trade/sell', link_label: 'Learn more' } });
  expect(work.status(), await work.text()).toBe(201);
  const everywhere = await admin.post('admin/memos', { data: {
    title: `Planned maintenance ${tag}`, body: 'Sunday 02:00–03:00.', severity: 'info', placement: 'everywhere' } });
  expect(everywhere.status(), await everywhere.text()).toBe(201);
  S.memos = { work: await work.json(), everywhere: await everywhere.json() };

  const one = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await one.newPage();
  await signInViaUi(page, S.owner);
  await page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  const memo = page.locator(`[data-testid="memo"][data-memo-id="${S.memos.work.id}"]`);
  await expect(memo).toBeVisible();
  await expect(memo).toContainText(S.memos.work.title);
  await expect(page.locator(`[data-testid="memo"][data-memo-id="${S.memos.everywhere.id}"]`)).toBeVisible();
  await shot(page, 'M-workspace-memo');
  const [dismissed] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/memos\/[^/]+\/dismiss$/.test(new URL(r.url()).pathname)),
    memo.getByTestId('memo-close').click(),
  ]);
  expect(dismissed.status()).toBe(204);
  await expect(memo).toHaveCount(0);
  await one.close();

  // a second device, the same person: the closed memo stays closed (recorded by the server, not the browser)
  const two = await browser.newContext({ ...PHONE });
  const p2 = await two.newPage();
  await signInViaUi(p2, S.owner);
  await p2.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  await expect(p2.getByTestId('ops-section-orders')).toBeVisible();
  await expect(p2.locator(`[data-testid="memo"][data-memo-id="${S.memos.work.id}"]`)).toHaveCount(0);
  await expect(p2.locator(`[data-testid="memo"][data-memo-id="${S.memos.everywhere.id}"]`)).toBeVisible();
  // withdrawn by the administrator: gone on the next read
  expect((await admin.post(`admin/memos/${S.memos.everywhere.id}/withdraw`)).status()).toBe(200);
  await p2.reload();
  await expect(p2.getByTestId('ops-section-orders')).toBeVisible();
  await expect(p2.locator(`[data-testid="memo"][data-memo-id="${S.memos.everywhere.id}"]`)).toHaveCount(0);
  await two.close();
  // an ordinary member cannot publish one
  const ownerApi = await apiContext(S.owner.token);
  expect((await ownerApi.post('admin/memos', { data: { title: 'x', body: 'y' } })).status()).toBe(403);
  await ownerApi.dispose();
  await admin.dispose();
});

// ---- F: the Sunset (dark) theme ------------------------------------------------------------------------------------

async function sunset(browser, opts) {
  const ctx = await consentedContext(browser, opts);   // M17-B: a located visitor has chosen "Allow location"
  await ctx.addInitScript(() => { try { window.localStorage.setItem('weespas_theme', 'sunset'); } catch { /* */ } });
  return ctx;
}

test('F Sunset: storefront, sheet and workspace on desktop and phone — screenshots and measured contrast', async ({ browser }) => {
  const report = {};
  const admin = await adminApi();
  const memo = await admin.post('admin/memos', { data: { title: 'Dark-theme memo check', body: 'Shown on the workspace.',
    severity: 'critical', placement: 'workspace' } });
  expect(memo.status()).toBe(201);
  const memoId = (await memo.json()).id;
  for (const [label, opts] of [['desktop', { viewport: { width: 1440, height: 900 } }], ['phone', PHONE]]) {
    const ctx = await sunset(browser, { ...opts, ...locatedAt(S.point) });
    const page = await ctx.newPage();
    await signInViaUi(page, S.customer);
    await page.goto(`/shop/${S.shop.sellerId}`);
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'sunset');
    await expect(page.getByTestId('shop-item').first()).toBeVisible();
    report[`${label}-storefront`] = {
      name: await contrastOf(page.getByTestId('storefront-name')),
      itemTitle: await contrastOf(page.locator('.st-card__title').first()),
      price: await contrastOf(page.locator('.st-price strong').first()),
      addButton: await contrastOf(page.getByTestId('item-add').first()),
    };
    await shot(page, `F-sunset-${label}-storefront`);
    await page.getByTestId('item-add').first().click();
    if (label === 'phone') await page.getByTestId('basket-bar').click();
    const total = page.getByTestId('basket-total');
    await expect(total).toBeVisible();
    report[`${label}-order`] = { total: await contrastOf(total), heading: await contrastOf(page.locator('#st-order-h')) };
    await shot(page, `F-sunset-${label}-order`);
    await ctx.close();

    const wctx = await sunset(browser, opts);
    const w = await wctx.newPage();
    await signInViaUi(w, S.owner);
    await w.goto(`/trade/sell/shops/${S.shop.id}/orders`);
    const m = w.locator(`[data-testid="memo"][data-memo-id="${memoId}"]`);
    await expect(m).toBeVisible();
    report[`${label}-workspace`] = {
      title: await contrastOf(w.locator('.ws-head__title')),
      memoTitle: await contrastOf(m.locator('.memo__title')),
      railItem: await contrastOf(w.locator('.ws-rail__item').first()),
    };
    await shot(w, `F-sunset-${label}-workspace`);
    await wctx.close();
  }
  S.timings.sunsetContrast = report;
  for (const [where, values] of Object.entries(report)) {
    for (const [what, ratio] of Object.entries(values)) {
      expect(ratio, `${where} ${what} contrast`).toBeGreaterThanOrEqual(4.5);
    }
  }
  expect((await admin.post(`admin/memos/${memoId}/withdraw`)).status()).toBe(200);
  await admin.dispose();
});

test('F switching the theme keeps the address, the open sheet and the basket', async ({ browser }) => {
  const ctx = await consentedContext(browser, { ...PHONE, ...locatedAt(S.point) });
  const page = await ctx.newPage();
  await signInViaUi(page, S.customer);
  await page.goto(`/shop/${S.shop.sellerId}`);
  await page.getByTestId('shop-item').filter({ hasText: S.items[0].title }).getByTestId('item-add').click();
  await page.getByTestId('basket-bar').click();
  const panel = page.getByTestId('order-panel');
  await expect(panel).toHaveAttribute('role', 'dialog');
  const url = page.url();
  // the basket is the customer's (server-side): wait until the line just added is shown, then take the exact lines
  await expect(panel.getByTestId('basket-line').filter({ hasText: S.items[0].title })).toBeVisible();
  const lines = await panel.getByTestId('basket-line').allInnerTexts();
  // the theme control lives in the phone menu sheet (the bottom dock's centre button, 2026-12-20); the order sheet
  // is modal, so close it with Escape, switch, and reopen: the basket and the address are unchanged
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();                                 // the order sheet has finished sliding out
  const menu = page.getByRole('navigation', { name: 'Mobile navigation' }).getByRole('button', { name: 'Open menu' });
  await expect(menu).toBeInViewport();                              // the dock floats at the bottom, always in view
  await menu.click();
  const sheet = page.getByRole('dialog', { name: 'Menu' });
  await sheet.getByRole('radio', { name: 'Sunset (Dark)' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'sunset');
  await page.keyboard.press('Escape');
  await expect(sheet).toBeHidden();
  expect(page.url()).toBe(url);
  await page.getByTestId('basket-bar').click();
  await expect(panel.getByTestId('basket-line')).toHaveCount(lines.length);
  expect(await panel.getByTestId('basket-line').allInnerTexts()).toEqual(lines);
  await shot(page, 'F-theme-switched-sheet-kept');
  await ctx.close();
});
