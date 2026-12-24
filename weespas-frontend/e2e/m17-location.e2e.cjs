// M17 in a real browser on the real built app and the real Weespas API (run-auth-e2e.sh; disposable PostgreSQL):
//
//   AC-17B-1  navigator.geolocation is INSTRUMENTED (every call counted) — with the browser permission PRE-GRANTED and
//             without it: 0 calls on the first load and on later loads of /, /trade and a reload, before the person
//             chooses "Allow location".
//   AC-17B-2  "Not now" leaves the page usable (search still works); "Choose location manually" gives nearby results
//             with NO device call; "Allow location" makes exactly one call.
//   AC-17B-3  the notice states that the VPN stays on, that Weespas does not change it, and that a VPN does not hide an
//             explicitly shared location — and is shown in the chosen language.
//   AC-17A-1   the LAN selector sits beside the logo on phone, tablet and desktop; in this PRODUCTION build the four
//             unreviewed locales are listed but not selectable (the release rule; persistence of a chosen locale is
//             component-tested in development).
const path = require('path');
const fs = require('fs');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');

const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'm17-location');
fs.mkdirSync(SHOTS, { recursive: true });
const POINT = { latitude: -1.2921, longitude: 36.8219 };

async function instrumented(browser, { granted, viewport } = {}) {
  const ctx = await browser.newContext({
    ...(viewport || { viewport: { width: 1280, height: 860 } }),
    ...(granted ? { permissions: ['geolocation'], geolocation: POINT } : {}),
  });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 204, body: '' }));
  await ctx.addInitScript(() => {
    window.__geoCalls = Number(sessionStorage.getItem('__geoCalls') || 0);
    const geo = navigator.geolocation;
    if (!geo) return;
    for (const fn of ['getCurrentPosition', 'watchPosition']) {
      const real = geo[fn].bind(geo);
      geo[fn] = (...args) => {
        window.__geoCalls += 1;
        sessionStorage.setItem('__geoCalls', String(window.__geoCalls));
        return real(...args);
      };
    }
  });
  return ctx;
}
const calls = (page) => page.evaluate(() => window.__geoCalls);

for (const granted of [true, false]) {
  test(`AC-17B-1: no geolocation call before "Allow location" (browser permission ${granted ? 'PRE-GRANTED' : 'not granted'})`, async ({ browser }) => {
    const ctx = await instrumented(browser, { granted });
    const page = await ctx.newPage();
    for (const url of ['/', '/trade', '/']) {
      await page.goto(url);
      await page.waitForLoadState('networkidle').catch(() => {});
    }
    await page.reload();
    await page.waitForLoadState('networkidle').catch(() => {});
    expect(await calls(page)).toBe(0);
    await page.screenshot({ path: path.join(SHOTS, `b1-no-call-${granted ? 'granted' : 'prompt'}.png`) });
    await ctx.close();
  });
}

test('AC-17B-2 / 3: Not now keeps the page usable; manual area calls nothing; Allow calls once; the notice is accurate', async ({ browser }) => {
  const ctx = await instrumented(browser, { granted: true });
  const page = await ctx.newPage();
  await page.goto('/');
  await page.getByTestId('search-locate').first().click();
  const dialog = page.getByTestId('location-consent');
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Your VPN connection remains on. Weespas will not disable or change it.');
  await expect(dialog).toContainText('A VPN does not hide a location you explicitly choose to share.');
  await expect(dialog).toContainText('OpenStreetMap');
  await page.screenshot({ path: path.join(SHOTS, 'b3-notice-en.png') });
  await page.getByTestId('location-not-now').click();
  await expect(dialog).toBeHidden();
  expect(await calls(page)).toBe(0);
  await expect(page.getByTestId('search-locate').first()).toBeEnabled();                   // still usable

  await page.getByTestId('search-locate').first().click();
  await page.getByTestId('location-manual').click();
  await page.getByRole('combobox').selectOption('Kilimani, Nairobi');
  await page.getByText('Use this area').click();
  await expect(dialog).toBeHidden();
  expect(await calls(page)).toBe(0);                                                       // manual: no device call
  await expect(page.getByTestId('search-locate').first()).toHaveAttribute('aria-label', 'Location set');

  await page.evaluate(() => { localStorage.removeItem('pe.location.discovery'); });
  await page.getByTestId('search-locate').first().click();
  await page.getByTestId('location-allow').click();
  await expect(dialog).toBeHidden();
  await expect.poll(() => calls(page)).toBe(1);                                            // exactly one, after Allow
  await ctx.close();
});

const VIEWPORTS = {
  phone: { ...devices['Pixel 5'] }, tablet: { viewport: { width: 820, height: 1180 } }, desktop: { viewport: { width: 1440, height: 900 } },
};
for (const [name, vp] of Object.entries(VIEWPORTS)) {
  test(`AC-17A-1: the LAN selector beside the logo (${name}); unreviewed locales listed, not selectable`, async ({ browser }) => {
    const ctx = await instrumented(browser, { viewport: vp });
    const page = await ctx.newPage();
    await page.goto('/');
    const logo = page.locator('.navbar__logo');
    const selector = page.getByTestId('lang-selector');
    await expect(selector).toBeVisible();
    const [lb, sb] = [await logo.boundingBox(), await selector.boundingBox()];
    expect(sb.x).toBeGreaterThanOrEqual(lb.x + lb.width - 1);                                  // to the logo's right …
    expect(Math.abs((sb.y + sb.height / 2) - (lb.y + lb.height / 2))).toBeLessThan(24);       // … on its line
    await selector.click();
    // a PRODUCTION build (this stack): the five rows of 24 §2.1, no pseudo-locale; the four whose protected text is not
    // human-reviewed (OD-40) are listed but NOT selectable, and say why — the release rule, visible
    const options = page.getByRole('option');
    await expect(options).toHaveCount(5);
    await expect(options.nth(0)).toContainText('ENG-KE');
    for (const [i, code] of [[1, 'SWA-TZ'], [2, 'FR-CD'], [3, 'SOM-SO'], [4, 'AMH-ET']]) {
      await expect(options.nth(i)).toContainText(code);
      await expect(options.nth(i)).toHaveAttribute('aria-disabled', 'true');
      await expect(options.nth(i)).toContainText('Translation not yet reviewed');
    }
    await expect(options.nth(4)).toContainText('Amharic — አማርኛ');
    await page.screenshot({ path: path.join(SHOTS, `a1-selector-${name}.png`) });
    // (closure 2026-12-24) force: Playwright will not click an aria-disabled element at all — the click is delivered
    // so the APP's refusal is what is tested (the page stays en-KE below)
    await options.nth(1).click({ force: true });                                                // refused: unreviewed
    await page.keyboard.press('Escape');
    await page.reload();
    await expect(page.locator('html')).toHaveAttribute('lang', 'en-KE');
    expect(await calls(page)).toBe(0);
    await ctx.close();
  });
}
