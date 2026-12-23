// UX sweep 2 — states and interaction of the Weespas SPA on the real stack. INVESTIGATION: observations go to
// <SWEEP_OUT>/states.jsonl (one JSON line per probe) with screenshots; nothing about the product is asserted.
//
//   a failing API (500 / aborted) from the first request, then restored · offline in mid-session · slow 3G ·
//   forms (empty submit, inline messages, error focus, Enter, double submit) · Back / Forward and scroll restoration ·
//   dialogs and sheets (name, focus in, focus trap, Escape, focus back) · keyboard-only journeys (sign in, add to
//   basket → checkout, the seller accepts an order, follow a shop) · 200 % zoom and 200 % text on the key flows
const { test } = require('@playwright/test');
const h = require('./helpers.cjs');
const { DOWNSTREAM, COMMERCE, locatedAt, consentedContext } = require('./shop-ops-helpers.cjs');
const World = require('./sweep-world.cjs');
const S = require('./sweep-probes.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (ci/test-e2e.sh)');

const API_ORIGIN = h.API.replace(/\/api\/v1\/?$/, '');
const OWN = () => [h.WEB, API_ORIGIN, COMMERCE].filter(Boolean);
const rec = (row) => S.record('states.jsonl', row);
let W;

async function open(browser, role, { vp = 'd1280', point, extra = {} } = {}) {
  const state = await World.stateFor(browser, W, role);
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS[vp], ...locatedAt(point || W.point), ...(state ? { storageState: state } : {}), ...extra });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  await ctx.addInitScript(S.P.installObservers);
  await ctx.addInitScript(S.installCspRecorder);
  const page = await ctx.newPage();
  const log = S.listen(page, OWN());
  return { ctx, page, log };
}

const screenState = (page) => page.evaluate(() => {
  const text = (document.querySelector('.app') || document.body).innerText.replace(/\s+/g, ' ');
  return {
    textLength: text.length,
    errorLines: Array.from(new Set((document.body.innerText.match(/[^\n]*(couldn.t|could not|failed|went wrong|try again|unavailable|offline|no connection|error)[^\n]*/gi) || []).map((s) => s.trim().slice(0, 110)))).slice(0, 6),
    retryControls: Array.from(document.querySelectorAll('button, a')).filter((b) => b.offsetParent && /retry|try again|reload|refresh/i.test(b.textContent || '')).map((b) => (b.textContent || '').trim().slice(0, 30)).slice(0, 5),
    alerts: Array.from(document.querySelectorAll('[role=alert], [role=status], [aria-live]')).map((e) => (e.textContent || '').trim().slice(0, 90)).filter(Boolean).slice(0, 5),
    busy: document.querySelectorAll('[aria-busy="true"], [class*="skeleton"], [class*="spinner"], [class*="loader"], [class*="radar"]').length,
    blank: text.length < 80,
  };
});

test.beforeAll(async () => { W = await World.stage((m) => console.log(`[sweep-world] ${m}`)); });

const keyRoutes = () => [
  ['anon', 'home', '/'], ['customer', 'trade', '/trade'], ['customer', 'shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`],
  ['customer', 'orders', '/trade/orders'], ['customer', 'markets', '/markets'], ['customer', 'discover', '/trade/discover'], ['customer', 'profile', '/profile'],
  ['owner', 'seller-orders', `/trade/sell/shops/${W.shopA.id}/orders`], ['owner', 'seller-catalogue', `/trade/sell/shops/${W.shopA.id}/catalogue`], ['owner', 'seller-console', '/trade/sell'],
  ['owner', 'team', '/trade/sell/team'], ['admin', 'admin', '/admin'],
];

test('states: every API answer fails (500, then aborted) from the first request — what is shown, how many requests in 15 s, and recovery without a reload', async ({ browser }) => {
  for (const [mode, status] of [['500', 500], ['network', 0]]) {
    for (const [role, label, route] of keyRoutes()) {
      const { ctx, page, log } = await open(browser, role, { vp: 'p393' });
      let failing = true; let hits = 0; const hitBy = {};
      // the session check itself is let through (a 5xx there is a different question: see the "session" probe)
      await ctx.route(/\/api\/v1\//, (r) => {
        const p = new URL(r.request().url()).pathname;
        if (!failing || /\/auth\/me$|\/commerce\/session-token$/.test(p)) return r.continue();
        hits += 1; hitBy[`${r.request().method()} ${p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`] = (hitBy[`${r.request().method()} ${p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`] || 0) + 1;
        return status ? r.fulfill({ status, contentType: 'application/json', body: '{"detail":"sweep: injected failure"}' }) : r.abort('connectionfailed');
      });
      const row = { probe: 'failing-api', mode, role, label, route };
      try {
        await page.goto(route, { waitUntil: 'domcontentloaded' });
        await page.waitForTimeout(15_000);
        row.requestsIn15s = hits;
        row.top = Object.fromEntries(Object.entries(hitBy).sort((a, b) => b[1] - a[1]).slice(0, 6));
        row.shown = await screenState(page);
        row.url = page.url().replace(h.WEB, '');
        row.shot = await S.shot(page, `state__fail-${mode}__${role}__${label}`);
        failing = false;
        const before = hits;
        await page.waitForTimeout(12_000);
        row.afterRestore = { ...(await screenState(page)), newRequestsWhileWaiting: log.requests.filter((r) => /\/api\/v1\//.test(r.p)).length };
        row.recoveredByItself = row.afterRestore.errorLines.length === 0 && !row.afterRestore.blank;
        const retry = page.locator('button, a').filter({ hasText: /retry|try again/i }).first();
        if (!row.recoveredByItself && await retry.isVisible().catch(() => false)) {
          await retry.click().catch(() => {}); await S.settle(page, 6000);
          row.afterRetry = await screenState(page);
          row.recoveredByRetry = row.afterRetry.errorLines.length === 0 && !row.afterRetry.blank;
        }
        row.shotAfter = await S.shot(page, `state__fail-${mode}__${role}__${label}__after`);
        row.hitsBefore = before;
      } catch (err) { row.harnessError = String(err).slice(0, 200); }
      row.pageErrors = Array.from(new Set(log.pageErrors)).slice(0, 4);
      rec(row);
      await ctx.close();
    }
  }
});

test('states: the session check and the Commerce token fail (503) on a signed-in reload', async ({ browser }) => {
  for (const [label, pattern] of [['auth-me-503', /\/auth\/me$/], ['commerce-token-503', /\/commerce\/session-token$/]]) {
    for (const route of ['/trade', '/trade/orders', `/trade/sell/shops/${W.shopA.id}/orders`]) {
      const { ctx, page } = await open(browser, route.includes('/sell/') ? 'owner' : 'customer');
      let failing = true; let hits = 0;
      await ctx.route(pattern, (r) => { if (!failing) return r.continue(); hits += 1; return r.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"sweep"}' }); });
      await page.goto(route); await page.waitForTimeout(12_000);
      const row = { probe: 'session-check-fails', label, route, hitsIn12s: hits, url: page.url().replace(h.WEB, ''), stillSignedIn: !!(await h.storedToken(page)), shown: await screenState(page),
        shot: await S.shot(page, `state__${label}__${S.slug(route)}`) };
      failing = false; await page.waitForTimeout(10_000);
      row.afterRestore = await screenState(page);
      row.urlAfter = page.url().replace(h.WEB, '');
      rec(row);
      await ctx.close();
    }
  }
});

test('states: offline in mid-session (an action while offline, then back online) and a slow 3G first load', async ({ browser }) => {
  // offline: the customer on the storefront taps Add; on /trade taps Buy; the owner accepts an order
  for (const [role, label, route, action] of [
    ['customer2', 'shop-add', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, async (page) => page.getByTestId('item-add').nth(1).click({ timeout: 5000 })],
    ['customer2', 'trade-buy', '/trade', async (page) => page.getByTestId('trade-buy').first().click({ timeout: 5000 })],
    ['owner', 'seller-order-action', `/trade/sell/shops/${W.shopA.id}/orders`, async (page) => { await page.getByTestId('shop-order-open').first().click({ timeout: 5000 }); await page.waitForTimeout(800); await page.locator('button').filter({ hasText: /^(accept|mark|prepar|ready|collect)/i }).first().click({ timeout: 5000 }); }],
  ]) {
    const { ctx, page, log } = await open(browser, role, { vp: 'p393' });
    const row = { probe: 'offline-action', role, label, route };
    try {
      await page.goto(route); await S.settle(page);
      await ctx.setOffline(true);
      const t0 = Date.now();
      await action(page).catch((e) => { row.actionError = String(e).slice(0, 120); });
      await page.waitForTimeout(4000);
      row.whileOffline = await screenState(page);
      row.toasts = await page.evaluate(() => Array.from(document.querySelectorAll('[class*="toast"]')).map((e) => (e.textContent || '').trim().slice(0, 100)).slice(0, 4));
      row.shot = await S.shot(page, `state__offline__${label}`);
      await ctx.setOffline(false);
      await page.waitForTimeout(8000);
      row.backOnline = await screenState(page);
      row.failedRequests = log.failed.slice(0, 6);
      row.retriedByItself = log.requests.filter((r) => r.t > t0 + 4000 && r.m !== 'GET' && /\/api\/v1\//.test(r.p)).map((r) => `${r.m} ${r.p}`.slice(0, 80)).slice(0, 5);
      row.shotAfter = await S.shot(page, `state__offline__${label}__back-online`);
    } catch (err) { row.harnessError = String(err).slice(0, 200); }
    rec(row);
    await ctx.close();
  }
  // slow 3G (400 ms latency, 400 kbit/s): what is on screen at 1.5 s / 4 s / 10 s, and when content arrives
  for (const [role, label, route, contentSel] of [['anon', 'home', '/', '.property-card, [data-testid*="property"]'], ['customer', 'trade', '/trade', '[data-testid="timeline-post"], [data-testid="product-card"], [data-testid="quick-buy-card"]'],
    ['customer', 'shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, '[data-testid="shop-item"]'], ['customer', 'orders', '/trade/orders', '[data-testid*="order"]'],
    ['owner', 'seller-orders', `/trade/sell/shops/${W.shopA.id}/orders`, '[data-testid*="order"]']]) {
    const { ctx, page } = await open(browser, role, { vp: 'p393' });
    const cdp = await ctx.newCDPSession(page);
    await cdp.send('Network.enable');
    await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 400, downloadThroughput: (400 * 1024) / 8, uploadThroughput: (400 * 1024) / 8 });
    const row = { probe: 'slow-3g', role, label, route, at: {} };
    const t0 = Date.now();
    try {
      const arrival = page.waitForSelector(contentSel, { timeout: 90_000 }).then(() => Date.now() - t0, () => null);
      await page.goto(route, { waitUntil: 'commit' });
      for (const ms of [1500, 4000, 10_000]) {
        await page.waitForTimeout(Math.max(0, ms - (Date.now() - t0)));
        row.at[ms] = { ...(await screenState(page).catch(() => ({}))), shot: await S.shot(page, `state__slow3g__${label}__${ms}ms`) };
      }
      row.contentMs = await arrival;
      row.perf = await page.evaluate(() => (window.__perf ? { lcp: Math.round(window.__perf.lcp), cls: Math.round(window.__perf.cls * 1000) / 1000, shifts: window.__perf.shifts.slice(0, 5) } : null));
    } catch (err) { row.harnessError = String(err).slice(0, 200); }
    rec(row);
    await ctx.close();
  }
});

test('states: forms — empty submit, inline messages, error focus, Enter, double submit, paste', async ({ browser }) => {
  // sign-in and sign-up
  for (const [label, route] of [['login', '/login'], ['register', '/register']]) {
    const { ctx, page } = await open(browser, 'anon', { vp: 'p393' });
    const posts = [];
    page.on('request', (r) => { if (r.method() === 'POST' && /\/auth\//.test(r.url())) posts.push(new URL(r.url()).pathname); });
    await page.goto(route); await S.settle(page, 5000);
    const c = h.card(page);
    const row = { probe: 'form', label };
    row.fields = await c.locator('input, select, textarea').evaluateAll((els) => els.filter((e) => e.type !== 'hidden' && e.offsetParent).map((e) => ({ id: e.id, type: e.type, name: e.name, autocomplete: e.getAttribute('autocomplete'), inputmode: e.getAttribute('inputmode'), required: e.required,
      ariaRequired: e.getAttribute('aria-required'), maxLength: e.maxLength > 0 ? e.maxLength : null, label: ((e.id && document.querySelector(`label[for="${e.id}"]`)) || e.closest('label') || {}).textContent || e.getAttribute('aria-label') || null,
      fontPx: parseFloat(getComputedStyle(e).fontSize) })));
    // empty submit
    const submit = c.locator('button[type="submit"], button').filter({ hasText: /send code|create account|sign in|continue/i }).first();
    row.submitDisabledWhenEmpty = await submit.isDisabled().catch(() => null);
    await submit.click({ timeout: 3000 }).catch(() => {});
    await page.waitForTimeout(800);
    row.afterEmptySubmit = await page.evaluate(() => { const a = document.activeElement; return {
      focused: a ? `${a.tagName.toLowerCase()}#${a.id}` : null,
      invalid: Array.from(document.querySelectorAll('[aria-invalid="true"]')).map((e) => e.id || e.name).slice(0, 6),
      describedErrors: Array.from(document.querySelectorAll('[aria-invalid="true"][aria-describedby]')).length,
      messages: Array.from(document.querySelectorAll('[role=alert], .field-error, [class*="error"]')).filter((e) => e.offsetParent && (e.textContent || '').trim()).map((e) => (e.textContent || '').trim().slice(0, 80)).slice(0, 6),
      nativeValidity: Array.from(document.querySelectorAll('input:invalid')).length }; });
    row.postsAfterEmptySubmit = posts.splice(0);
    row.shotEmpty = await S.shot(page, `state__form__${label}__empty-submit`);
    // invalid values
    if (label === 'login') {
      await c.getByLabel('Phone number').fill('12').catch(() => {});
      await page.keyboard.press('Enter');
      await page.waitForTimeout(800);
      row.enterSubmitsPhone = { posts: posts.splice(0), messages: await page.evaluate(() => Array.from(document.querySelectorAll('[role=alert], [class*="error"]')).filter((e) => e.offsetParent).map((e) => (e.textContent || '').trim().slice(0, 80)).slice(0, 4)) };
      await c.getByRole('button', { name: 'Email', exact: true }).click().catch(() => {});
      await c.getByLabel('Email').fill('not-an-email').catch(() => {});
      await c.getByLabel('Password', { exact: true }).fill('x').catch(() => {});
      await page.keyboard.press('Enter');
      await page.waitForTimeout(1500);
      row.invalidEmail = { posts: posts.splice(0), messages: await page.evaluate(() => Array.from(document.querySelectorAll('[role=alert], [class*="error"]')).filter((e) => e.offsetParent).map((e) => (e.textContent || '').trim().slice(0, 80)).slice(0, 4)),
        focused: await page.evaluate(() => `${document.activeElement.tagName.toLowerCase()}#${document.activeElement.id}`) };
      // wrong password, double click on submit
      await c.getByLabel('Email').fill(W.people.empty.email).catch(() => {});
      await c.getByLabel('Password', { exact: true }).fill('wrong-password-zz').catch(() => {});
      const btn = c.getByRole('button', { name: 'Sign In', exact: true });
      await btn.dblclick({ timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(2500);
      row.wrongPasswordDoubleClick = { posts: posts.splice(0), messages: await page.evaluate(() => Array.from(document.querySelectorAll('[role=alert], [class*="error"]')).filter((e) => e.offsetParent).map((e) => (e.textContent || '').trim().slice(0, 100)).slice(0, 4)),
        passwordKept: (await c.getByLabel('Password', { exact: true }).inputValue().catch(() => '')).length > 0,
        focused: await page.evaluate(() => `${document.activeElement.tagName.toLowerCase()}#${document.activeElement.id}`) };
      row.shotWrong = await S.shot(page, 'state__form__login__wrong-password');
      // password manager affordances
      row.passwordToggle = await c.getByRole('button', { name: /show|hide/i }).count();
      row.pasteIntoPassword = await c.getByLabel('Password', { exact: true }).evaluate((el) => { const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true }); return el.dispatchEvent(ev); }).catch(() => null);
    } else {
      await c.getByLabel('Full Name').fill('A').catch(() => {});
      await c.getByLabel('Phone Number').fill('123').catch(() => {});
      await c.getByLabel('Email').fill('bad@').catch(() => {});
      await c.getByLabel('Password', { exact: true }).fill('short').catch(() => {});
      row.submitDisabledBeforeTerms = await submit.isDisabled().catch(() => null);
      row.disabledReasonShown = await page.evaluate(() => /agree|accept the terms|required/i.test((document.querySelector('.register-card button[disabled]') || {}).title || '') || !!document.querySelector('.register-card [aria-describedby] ~ .hint'));
      await c.getByRole('checkbox').check().catch(() => {});
      row.submitDisabledAfterTerms = await submit.isDisabled().catch(() => null);
      await c.getByLabel('Password', { exact: true }).focus().catch(() => {});
      await page.keyboard.press('Enter');
      await page.waitForTimeout(1200);
      row.invalidValues = { posts: posts.splice(0), ...(await page.evaluate(() => ({ focused: `${document.activeElement.tagName.toLowerCase()}#${document.activeElement.id}`,
        invalid: Array.from(document.querySelectorAll('[aria-invalid="true"]')).map((e) => e.id || e.name), messages: Array.from(document.querySelectorAll('[role=alert], [class*="error"]')).filter((e) => e.offsetParent && (e.textContent || '').trim()).map((e) => (e.textContent || '').trim().slice(0, 90)).slice(0, 6) }))) };
      row.shotInvalid = await S.shot(page, 'state__form__register__invalid');
      row.passwordRules = await page.evaluate(() => (document.querySelector('.register-card')?.innerText.match(/[^\n]*(at least|characters|password must)[^\n]*/gi) || []).slice(0, 3));
    }
    rec(row);
    await ctx.close();
  }
  // the checkout form and the post composer (customer2: its own small basket)
  {
    const { ctx, page } = await open(browser, 'customer2', { vp: 'p393' });
    const writes = [];
    page.on('request', (r) => { if (r.method() !== 'GET' && r.method() !== 'OPTIONS' && r.url().startsWith(COMMERCE)) writes.push(`${r.method()} ${new URL(r.url()).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`); });
    const row = { probe: 'form', label: 'composer+checkout' };
    await page.goto('/trade'); await S.settle(page);
    await page.getByTestId('composer-open').click({ timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(500);
    const composer = page.locator('[data-testid="composer"] textarea, .composer textarea').first();
    if (await composer.count()) {
      row.composer = { label: await composer.evaluate((e) => e.getAttribute('aria-label') || (e.id && (document.querySelector(`label[for="${e.id}"]`) || {}).textContent) || null), placeholder: await composer.getAttribute('placeholder'), maxLength: await composer.getAttribute('maxlength') };
      const post = page.locator('[data-testid="composer"] button[type="submit"], .composer button[type="submit"]').first();
      row.composer.postDisabledWhenEmpty = await post.isDisabled().catch(() => null);
      await composer.fill('Sweep post — development data (double submit probe)').catch(() => {});
      await post.dblclick({ timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(2500);
      row.composer.writesOnDoubleClick = writes.splice(0);
      await composer.fill(`${'x'.repeat(5200)}`).catch(() => {});
      await page.waitForTimeout(400);
      row.composer.longText = { length: (await composer.inputValue().catch(() => '')).length, counter: await page.locator('.composer').innerText().then((t) => (t.match(/\d+\s*\/\s*\d+/) || [null])[0]).catch(() => null) };
      row.composer.shot = await S.shot(page, 'state__form__composer-long');
    } else row.composer = 'not found';
    await page.goto(`/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`); await S.settle(page);
    await page.getByTestId('item-add').nth(1).click({ timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(1500);
    const bar = page.getByTestId('basket-bar');
    if (await bar.isVisible().catch(() => false)) await bar.click().catch(() => {});
    await page.waitForTimeout(800);
    const form = page.getByTestId('checkout-form').first();
    if (await form.isVisible().catch(() => false)) {
      row.checkout = { fields: await form.locator('input, select, textarea').evaluateAll((els) => els.filter((e) => e.offsetParent).map((e) => ({ type: e.type, name: e.name, label: ((e.id && document.querySelector(`label[for="${e.id}"]`)) || e.closest('label') || {}).textContent?.trim().slice(0, 40) || e.getAttribute('aria-label'), maxLength: e.maxLength > 0 ? e.maxLength : null }))) };
      writes.splice(0);
      const go = page.getByTestId('basket-checkout').first();
      await go.dblclick({ timeout: 4000 }).catch(() => {});
      await page.waitForTimeout(3500);
      row.checkout.writesOnDoubleClick = writes.splice(0);
      row.checkout.after = await screenState(page);
      row.checkout.shot = await S.shot(page, 'state__form__checkout-after-double-click');
    } else row.checkout = 'checkout form not reached';
    rec(row);
    await ctx.close();
  }
});

test('states: Back / Forward through the application, scroll restoration on the feed, refresh', async ({ browser }) => {
  const { ctx, page } = await open(browser, 'customer', { vp: 'p393' });
  const row = { probe: 'history', steps: [] };
  const snap = async (what) => row.steps.push({ what, url: page.url().replace(h.WEB, ''), title: await page.title(), h1: await page.locator('h1').first().textContent({ timeout: 1500 }).catch(() => null), scrollY: await page.evaluate(() => Math.round(scrollY)),
    focus: await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? document.activeElement.tagName.toLowerCase() : 'body')) });
  await page.goto('/trade'); await S.settle(page);
  for (let i = 0; i < 5; i += 1) { await page.mouse.wheel(0, 1400); await page.waitForTimeout(500); }
  await snap('feed scrolled');
  const before = await page.evaluate(() => Math.round(scrollY));
  // into a shop from the feed (a link in a card), then Back
  const link = page.locator('a[href^="/shop/"]').filter({ hasNot: page.locator('nav') }).first();
  const linkVisible = await link.isVisible().catch(() => false);
  if (linkVisible) await link.click({ timeout: 5000 }).catch(() => {}); else await page.evaluate((u) => { history.pushState({}, '', u); dispatchEvent(new PopStateEvent('popstate')); }, `/shop/${W.shopA.sellerId}`);
  await S.settle(page, 6000); await snap('shop from feed');
  await page.goBack(); await S.settle(page, 6000); await snap('Back to feed');
  row.feedScrollRestored = { before, after: await page.evaluate(() => Math.round(scrollY)), postsRendered: await page.getByTestId('timeline-post').count() };
  row.shotBack = await S.shot(page, 'state__history__feed-after-back');
  await page.goForward(); await S.settle(page, 5000); await snap('Forward to shop');
  // the dock: each destination, then Back through all of them
  const dock = await page.locator('nav.bottom-nav a[href]').evaluateAll((els) => els.map((a) => a.getAttribute('href')));
  row.dock = dock;
  for (const href of dock.slice(0, 5)) { await page.locator(`nav.bottom-nav a[href="${href}"]`).first().click({ timeout: 4000 }).catch(() => {}); await S.settle(page, 4000); await snap(`dock ${href}`); }
  for (let i = 0; i < Math.min(5, dock.length); i += 1) { await page.goBack(); await page.waitForTimeout(900); await snap('Back'); }
  // focus / title after a client-side navigation (screen readers: is the change announced?)
  row.routeAnnouncer = await page.evaluate(() => !!document.querySelector('[aria-live][class*="route"], [data-route-announcer], #route-announcer'));
  // refresh keeps the place
  await page.goto(`/trade/sell`); await S.settle(page, 5000); await page.reload(); await S.settle(page, 5000); await snap('reload /trade/sell');
  rec(row);
  await ctx.close();
});

test('states: dialogs and sheets — name, focus in, focus trap, Escape, focus back, scroll lock, fit', async ({ browser }) => {
  const audit = async (page, label, opener) => {
    const row = { probe: 'dialog', label };
    try {
      const before = await page.locator('[role="dialog"], [aria-modal="true"]').count();
      if (opener) { await opener.scrollIntoViewIfNeeded({ timeout: 4000 }).catch(() => {}); await opener.click({ timeout: 5000 }); }
      await page.waitForTimeout(900);
      const dlg = page.locator('[role="dialog"]:visible, [aria-modal="true"]:visible').last();
      if (!(await dlg.count()) || (opener && (await page.locator('[role="dialog"], [aria-modal="true"]').count()) === before && !(await dlg.isVisible().catch(() => false)))) { row.opened = false; row.note = 'no element with role=dialog / aria-modal appeared'; row.shot = await S.shot(page, `state__dialog__${label}__none`); return rec(row); }
      row.opened = true;
      Object.assign(row, await dlg.evaluate((d) => { const r = d.getBoundingClientRect(); const lb = d.getAttribute('aria-labelledby');
        return { role: d.getAttribute('role'), ariaModal: d.getAttribute('aria-modal'), name: d.getAttribute('aria-label') || (lb && (document.getElementById(lb) || {}).textContent) || null,
          focusInside: d.contains(document.activeElement), focused: document.activeElement ? `${document.activeElement.tagName.toLowerCase()}${document.activeElement.dataset.testid ? `[${document.activeElement.dataset.testid}]` : ''}` : null,
          fits: r.left >= -1 && r.right <= innerWidth + 1 && r.top >= -1 && r.bottom <= innerHeight + 1, box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)], viewport: [innerWidth, innerHeight],
          scrollLocked: getComputedStyle(document.body).overflow === 'hidden' || getComputedStyle(document.documentElement).overflow === 'hidden',
          closeButton: Array.from(d.querySelectorAll('button')).some((b) => /close|cancel|dismiss|×/i.test((b.getAttribute('aria-label') || '') + (b.textContent || ''))),
          backgroundInert: Array.from(document.querySelectorAll('#root > *, .app > *')).some((e) => e.inert || e.getAttribute('aria-hidden') === 'true') }; }));
      row.shot = await S.shot(page, `state__dialog__${label}`);
      let escaped = 0;
      for (let i = 0; i < 30; i += 1) { await page.keyboard.press('Tab'); if (!(await dlg.evaluate((d) => d.contains(document.activeElement)).catch(() => true))) escaped += 1; }
      for (let i = 0; i < 6; i += 1) { await page.keyboard.press('Shift+Tab'); if (!(await dlg.evaluate((d) => d.contains(document.activeElement)).catch(() => true))) escaped += 1; }
      row.focusLeftDialogTimes = escaped;
      await page.keyboard.press('Escape');
      await page.waitForTimeout(600);
      row.escapeCloses = !(await dlg.isVisible().catch(() => false));
      row.focusAfterClose = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()}${document.activeElement.dataset.testid ? `[${document.activeElement.dataset.testid}]` : ''} "${(document.activeElement.textContent || '').trim().slice(0, 20)}"` : 'body (focus lost)'));
      if (!row.escapeCloses) { await page.locator('[role="dialog"]:visible button').filter({ hasText: /close|cancel|×/i }).first().click({ timeout: 2000 }).catch(() => {}); await page.mouse.click(2, 2).catch(() => {}); }
    } catch (err) { row.harnessError = String(err).slice(0, 200); }
    rec(row);
  };
  const plan = [
    ['customer', 'p393', '/trade', [['floating-cart', (p) => p.getByTestId('floating-cart')], ['quick-buys-filter', (p) => p.getByRole('button', { name: /filter/i }).first()],
      ['notifications', (p) => p.getByRole('button', { name: /notification/i }).first()], ['mobile-menu', (p) => p.getByRole('button', { name: /menu|more/i }).first()], ['navbar-search', (p) => p.getByRole('button', { name: /search/i }).first()]]],
    ['customer', 'd1280', '/trade', [['floating-cart-desktop', (p) => p.getByTestId('floating-cart')], ['notifications-desktop', (p) => p.getByRole('button', { name: /notification/i }).first()],
      ['seller-hover-panel', (p) => p.locator('a[href^="/trade/sellers/"]').first()]]],
    ['customer', 'p393', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, [['basket-sheet', (p) => p.getByTestId('basket-bar')], ['branch-picker', (p) => p.getByTestId('branch-picker')], ['item-detail', (p) => p.getByTestId('shop-item').first()]]],
    ['customer', 'p393', `/properties/${W.listings[0]?.id}`, [['property-details-deeplink', null]]],
    ['customer', 'd1280', '/', [['advanced-search', (p) => p.getByRole('button', { name: /advanced|filters/i }).first()], ['save-search', (p) => p.getByRole('button', { name: /save search/i }).first()],
      ['property-card', (p) => p.locator('.property-card, [data-testid*="property-card"]').first()]]],
    ['customer', 'p393', '/profile', [['edit-profile', (p) => p.getByRole('button', { name: /edit profile|edit/i }).first()], ['preferences', (p) => p.getByRole('button', { name: /preferences|settings/i }).first()],
      ['delete-account', (p) => p.getByRole('button', { name: /delete/i }).first()], ['role-application', (p) => p.getByRole('button', { name: /apply|become/i }).first()]]],
    ['agent', 'd1280', '/profile', [['add-property', (p) => p.getByRole('button', { name: /add (a )?(property|listing)|new listing|list a property/i }).first()]]],
    ['owner', 'p393', '/trade/sell', [['seller-modal', (p) => p.getByRole('button', { name: /new|add|create|boost|flash/i }).first()]]],
    ['owner', 'd1280', `/trade/sell/shops/${W.shopA.id}/catalogue`, [['catalogue-add', (p) => p.getByRole('button', { name: /add|new/i }).first()]]],
    ['owner', 'd1280', `/trade/sell/shops/${W.shopA.id}/floor`, [['shop-floor', (p) => p.getByRole('button', { name: /chat|open|prompt|message/i }).first()]]],
  ];
  for (const [role, vp, route, openers] of plan) {
    for (const [label, mk] of openers) {
      const { ctx, page } = await open(browser, role, { vp });
      await page.goto(route); await S.settle(page, 7000);
      const opener = mk ? mk(page) : null;
      if (opener && !(await opener.isVisible().catch(() => false))) { rec({ probe: 'dialog', label: `${label}@${vp}`, opened: false, note: 'opener not found on the page (harness could not reach it)' }); await ctx.close(); continue; }
      await audit(page, `${label}@${vp}`, opener);
      await ctx.close();
    }
  }
});

test('states: keyboard only — sign in, add to basket → checkout, the seller accepts an order, follow a shop', async ({ browser }) => {
  /** Press Tab until the focused element matches; every stop is recorded (name, visible focus indication, on screen, covered). */
  const tabTo = async (page, selector, max = 120) => {
    const trail = [];
    for (let i = 0; i < max; i += 1) {
      await page.keyboard.press('Tab');
      await page.waitForTimeout(260);                                    // a smooth scroll into view finishes first
      const stop = await page.evaluate((sel) => {
        const el = document.activeElement;
        if (!el || el === document.body) return { el: 'body', match: false };
        const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
        const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) >= 1) || (cs.boxShadow && cs.boxShadow !== 'none');
        const cx = Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)); const cy = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
        const top = document.elementFromPoint(cx, cy);
        return { el: `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}`, name: (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '').trim().slice(0, 28),
          ring: !!ring, onScreen: r.bottom > 0 && r.top < innerHeight && r.width > 0, covered: !!top && !el.contains(top) && !top.contains(el), match: el.matches(sel) };
      }, selector);
      trail.push(stop);
      if (stop.match) break;
    }
    const last = trail[trail.length - 1] || {};
    return { reached: !!last.match, presses: trail.length, noRing: trail.filter((s) => s.el !== 'body' && !s.ring).map((s) => `${s.el} "${s.name}"`).slice(0, 8), noRingCount: trail.filter((s) => s.el !== 'body' && !s.ring).length,
      offScreen: trail.filter((s) => s.el !== 'body' && !s.onScreen).length, covered: trail.filter((s) => s.covered).map((s) => `${s.el} "${s.name}"`).slice(0, 6), first: trail.slice(0, 6).map((s) => `${s.el}:${s.name}`), skipLinkFirst: /skip/i.test((trail[0] || {}).name || '') };
  };
  // 1. sign in
  {
    const { ctx, page } = await open(browser, 'anon');
    const row = { probe: 'keyboard', journey: 'sign-in' };
    h.clearCooldowns();
    await page.goto('/login'); await S.settle(page, 5000);
    row.autofocus = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()}#${document.activeElement.id}` : 'none'));
    row.order = [];
    row.reachedEmailSwitch = false;
    for (let i = 0; i < 60; i += 1) {                                     // forwards through the page until the "Email" method button
      if (await page.evaluate(() => /^email$/i.test((document.activeElement.textContent || '').trim()))) { row.reachedEmailSwitch = true; break; }
      await page.keyboard.press(i < 6 ? 'Shift+Tab' : 'Tab');
      row.order.push(await page.evaluate(() => `${document.activeElement.tagName.toLowerCase()}:${(document.activeElement.textContent || document.activeElement.getAttribute('aria-label') || '').trim().slice(0, 18)}`));
    }
    row.pressesToEmailSwitch = row.order.length;
    row.order = row.order.slice(0, 14);
    await page.keyboard.press('Enter');
    row.switchKeepsFocus = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()}:${(document.activeElement.textContent || '').trim().slice(0, 18)}` : 'body (focus lost)'));
    row.toEmailField = await tabTo(page, '.login-card input[type="email"], .login-card input[name="email"], .login-card input[autocomplete="email"], .login-card input[autocomplete="username"]', 12);
    await page.keyboard.type(W.people.empty.email);
    await page.keyboard.press('Tab');
    row.passwordFocused = await page.evaluate(() => document.activeElement.type === 'password');
    await page.keyboard.type(W.people.empty.password);
    await page.keyboard.press('Enter');
    await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 15_000 }).catch(() => {});
    row.signedIn = !!(await h.storedToken(page));
    row.focusAfterSignIn = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? document.activeElement.tagName.toLowerCase() : 'body'));
    row.shot = await S.shot(page, 'state__keyboard__after-sign-in');
    rec(row);
    await ctx.close();
  }
  // 2. add to basket → checkout (customer2, desktop)
  {
    const { ctx, page } = await open(browser, 'customer2');
    const row = { probe: 'keyboard', journey: 'add-to-basket-checkout' };
    const writes = [];
    page.on('response', (r) => { const q = r.request(); if (q.method() !== 'GET' && q.method() !== 'OPTIONS' && r.url().startsWith(COMMERCE)) writes.push(`${q.method()} ${new URL(r.url()).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')} ${r.status()}`); });
    await page.goto(`/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`); await S.settle(page);
    row.toAdd = await tabTo(page, '[data-testid="item-add"]', 150);
    row.focusShot = await S.shot(page, 'state__keyboard__focus-on-add');
    await page.keyboard.press('Enter'); await page.waitForTimeout(1500);
    row.afterEnterOnItem = { writes: writes.splice(0), dialog: await page.locator('[role="dialog"]:visible').count(), focus: await page.evaluate(() => `${document.activeElement.tagName.toLowerCase()}${document.activeElement.dataset.testid ? `[${document.activeElement.dataset.testid}]` : ''}`) };
    row.toCheckout = { presses: 0, reached: false };
    for (let i = 0; i < 700; i += 1) { await page.keyboard.press('Tab'); row.toCheckout.presses = i + 1; if (await page.evaluate(() => document.activeElement.dataset.testid === 'basket-checkout')) { row.toCheckout.reached = true; break; } }
    row.checkoutFocusShot = await S.shot(page, 'state__keyboard__focus-on-checkout');
    if (row.toCheckout.reached) { await page.keyboard.press('Enter'); await page.waitForTimeout(3500); }
    row.focusAfterCheckout = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()}${document.activeElement.dataset.testid ? `[${document.activeElement.dataset.testid}]` : ''}` : 'body (focus lost)'));
    row.checkoutWrites = writes.splice(0);
    row.after = await screenState(page);
    row.announced = await page.evaluate(() => Array.from(document.querySelectorAll('[role=status], [role=alert], [aria-live]')).map((e) => (e.textContent || '').trim().slice(0, 80)).filter(Boolean).slice(0, 4));
    row.shot = await S.shot(page, 'state__keyboard__after-checkout');
    rec(row);
    await ctx.close();
  }
  // 3. the seller accepts an order
  {
    const { ctx, page } = await open(browser, 'owner');
    const row = { probe: 'keyboard', journey: 'seller-accepts-order' };
    const writes = [];
    page.on('response', (r) => { const q = r.request(); if (q.method() !== 'GET' && q.method() !== 'OPTIONS' && r.url().startsWith(COMMERCE)) writes.push(`${q.method()} ${new URL(r.url()).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')} ${r.status()}`); });
    await page.goto(`/trade/sell/shops/${W.shopA.id}/orders`); await S.settle(page);
    row.buttons = await page.locator('main button, .app button').evaluateAll((els) => Array.from(new Set(els.filter((e) => e.offsetParent).map((e) => (e.textContent || '').trim().slice(0, 24)))).slice(0, 30));
    row.toOpen = await tabTo(page, '[data-testid="shop-order-open"]', 120);
    await page.keyboard.press('Enter'); await page.waitForTimeout(1200);
    row.afterOpen = await page.evaluate(() => ({ focus: document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()}${document.activeElement.dataset.testid ? `[${document.activeElement.dataset.testid}]` : ''}` : 'body (focus lost)',
      dialog: document.querySelectorAll('[role=dialog]').length, buttons: Array.from(document.querySelectorAll('button')).filter((b) => b.offsetParent).map((b) => (b.textContent || '').trim().slice(0, 22)).filter((t) => /accept|prepar|ready|collect|cancel|note/i.test(t)).slice(0, 8) }));
    row.toAcceptByName = { presses: 0, reached: false };
    for (let i = 0; i < 80; i += 1) { await page.keyboard.press('Tab'); row.toAcceptByName.presses = i + 1; if (await page.evaluate(() => /^(accept|mark|prepar|ready|collect)/i.test((document.activeElement.textContent || '').trim()))) { row.toAcceptByName.reached = true; row.toAcceptByName.label = await page.evaluate(() => document.activeElement.textContent.trim().slice(0, 30)); break; } }
    row.focusShot = await S.shot(page, 'state__keyboard__focus-on-accept');
    await page.keyboard.press('Enter'); await page.waitForTimeout(1200);
    const confirm = page.locator('[data-testid$="-confirm"]:visible').first();
    row.confirmStep = await confirm.count();
    if (row.confirmStep) { row.confirmFocused = await confirm.evaluate((e) => e === document.activeElement || e.contains(document.activeElement)); await page.keyboard.press('Tab'); await page.keyboard.press('Enter'); await page.waitForTimeout(1500); }
    row.writes = writes.splice(0);
    row.focusAfter = await page.evaluate(() => (document.activeElement && document.activeElement !== document.body ? `${document.activeElement.tagName.toLowerCase()} "${(document.activeElement.textContent || '').trim().slice(0, 20)}"` : 'body (focus lost)'));
    row.announced = await page.evaluate(() => Array.from(document.querySelectorAll('[role=status], [role=alert], [aria-live]')).map((e) => (e.textContent || '').trim().slice(0, 80)).filter(Boolean).slice(0, 4));
    rec(row);
    await ctx.close();
  }
  // 4. follow a shop
  {
    const { ctx, page } = await open(browser, 'customer2');
    const row = { probe: 'keyboard', journey: 'follow-shop' };
    const writes = [];
    page.on('response', (r) => { const q = r.request(); if (q.method() === 'POST' && /\/follow$/.test(new URL(r.url()).pathname)) writes.push(`${r.status()}`); });
    await page.goto(`/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`); await S.settle(page);
    row.toFollow = { presses: 0, reached: false };
    for (let i = 0; i < 80; i += 1) { await page.keyboard.press('Tab'); row.toFollow.presses = i + 1; if (await page.evaluate(() => /follow/i.test((document.activeElement.textContent || '') + (document.activeElement.getAttribute('aria-label') || '')))) { row.toFollow.reached = true; break; } }
    row.before = await page.evaluate(() => ({ text: (document.activeElement.textContent || '').trim(), pressed: document.activeElement.getAttribute('aria-pressed') }));
    await page.keyboard.press('Enter'); await page.waitForTimeout(1500);
    row.after = await page.evaluate(() => ({ text: (document.activeElement.textContent || '').trim(), pressed: document.activeElement.getAttribute('aria-pressed'), stillFocused: document.activeElement !== document.body }));
    row.followPosts = writes;
    row.announced = await page.evaluate(() => Array.from(document.querySelectorAll('[role=status], [role=alert], [aria-live]')).map((e) => (e.textContent || '').trim().slice(0, 80)).filter(Boolean).slice(0, 4));
    rec(row);
    await ctx.close();
  }
});

test('states: 200 % zoom (reflow) and 200 % text on the key flows', async ({ browser }) => {
  const flows = [['anon', 'login', '/login'], ['anon', 'home', '/'], ['customer', 'trade', '/trade'], ['customer', 'shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`], ['customer', 'orders', '/trade/orders'],
    ['owner', 'seller-orders', `/trade/sell/shops/${W.shopA.id}/orders`], ['owner', 'seller-catalogue', `/trade/sell/shops/${W.shopA.id}/catalogue`], ['customer', 'profile', '/profile']];
  for (const [role, label, route] of flows) {
    for (const [mode, vp, textScale] of [
      ['zoom200-of-1280', { viewport: { width: 640, height: 400 }, deviceScaleFactor: 2 }, null],          // browser zoom 200 % on a 1280 × 800 screen
      ['zoom400-of-1280', { viewport: { width: 320, height: 256 }, deviceScaleFactor: 4 }, null],          // WCAG 1.4.10 reflow
      ['text200-phone', S.VIEWPORTS.p393, 2], ['text200-desktop', S.VIEWPORTS.d1280, 2]]) {
      const state = await World.stateFor(browser, W, role);
      const ctx = await consentedContext(browser, { ...vp, ...locatedAt(W.point), ...(state ? { storageState: state } : {}) });
      await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
      const page = await ctx.newPage();
      const row = { probe: 'zoom', mode, role, label, route };
      try {
        await page.goto(route); await S.settle(page, 7000);
        if (textScale) { await page.evaluate((k) => { document.documentElement.style.fontSize = `${k * 100}%`; }, textScale); await page.waitForTimeout(600); }
        const audit = await S.P.layoutAudit(page, '.app');
        row.pageOverflow = audit.pageOverflow; row.cutOff = audit.cutOff.slice(0, 8); row.cutOffCount = audit.cutOff.length;
        Object.assign(row, await page.evaluate((scaled) => {
          const vis = (el) => { const r = el.getBoundingClientRect(); return r.width && r.height && getComputedStyle(el).visibility !== 'hidden'; };
          const nm = (el) => `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}${typeof el.className === 'string' && el.className ? `.${el.className.trim().split(/\s+/)[0]}` : ''}`;
          const clipped = []; let fixedPx = 0; let textEls = 0;
          for (const el of document.querySelectorAll('.app *')) {
            if (!vis(el)) continue;
            const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
            if (!own) continue;
            textEls += 1;
            const cs = getComputedStyle(el);
            if (/(hidden|clip)/.test(cs.overflow + cs.overflowX + cs.overflowY) && (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2) && cs.textOverflow !== 'ellipsis' && cs.webkitLineClamp === 'none' && clipped.length < 8) clipped.push(`${nm(el)} "${(el.textContent || '').trim().slice(0, 30)}"`);
            if (scaled && parseFloat(cs.fontSize) < 20) fixedPx += 1;
          }
          const fixed = Array.from(document.querySelectorAll('.app *')).filter((e) => ['fixed', 'sticky'].includes(getComputedStyle(e).position) && vis(e));
          const covered = fixed.reduce((n, e) => { const r = e.getBoundingClientRect(); return n + Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0)) * Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0)); }, 0);
          return { clippedText: clipped, textElements: textEls, textNotScaled: scaled ? fixedPx : null, fixedBarsCoverPct: Math.round((covered / (innerWidth * innerHeight)) * 100) };
        }, !!textScale));
        row.shot = await S.shot(page, `state__${mode}__${role}__${label}`);
      } catch (err) { row.harnessError = String(err).slice(0, 200); }
      rec(row);
      await ctx.close();
    }
  }
});
