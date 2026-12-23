// UX sweep 3 — security as seen FROM THE BROWSER, adversarial and read-only against the disposable stack.
// INVESTIGATION: observations go to <SWEEP_OUT>/security.jsonl (one JSON line per probe) with screenshots; the
// report judges them. Nothing is asserted about the product.
//
//   headers / CSP / framing · stored + reflected script payloads in every string another person sees · HTML / SVG
//   uploads · open redirects and return-to · where tokens live · Back after sign-out · a second account in the same
//   tab · changing an id in the page's own API calls · what a Staff browser receives · client-side-only checks ·
//   service workers and caches
const { test, expect, request } = require('@playwright/test');
const h = require('./helpers.cjs');
const { DOWNSTREAM, COMMERCE, locatedAt, commerceApi, signInViaUi, allKeys, consentedContext } = require('./shop-ops-helpers.cjs');
const World = require('./sweep-world.cjs');
const S = require('./sweep-probes.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (ci/test-e2e.sh)');
test.describe.configure({ mode: 'default' });          // each probe is its own test: one failing harness step hides nothing else

const API_ORIGIN = h.API.replace(/\/api\/v1\/?$/, '');
const OWN = () => [h.WEB, API_ORIGIN, COMMERCE].filter(Boolean);
const rec = (row) => S.record('security.jsonl', row);
let W;

async function open(browser, role, { vp = 'd1280', point } = {}) {
  const state = await World.stateFor(browser, W, role);
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS[vp], ...locatedAt(point || W.point), ...(state ? { storageState: state } : {}) });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  await ctx.addInitScript(S.installCspRecorder);
  const page = await ctx.newPage();
  const dialogs = [];
  page.on('dialog', (d) => { dialogs.push(d.message().slice(0, 80)); d.dismiss().catch(() => {}); });
  const log = S.listen(page, OWN());
  return { ctx, page, dialogs, log };
}

/** Did any payload run or become markup? */
const xssState = (page) => page.evaluate(() => ({
  ran: window.__xss || 0,
  injected: document.querySelectorAll('img[src="x"], svg[onload], a[href^="javascript:"], b[onmouseover], [onfocus][x]').length,
  jsLinks: Array.from(document.querySelectorAll('a[href]')).filter((a) => /^javascript:/i.test(a.getAttribute('href') || '')).length,
  payloadVisibleAsText: /onerror=|onload=|<script>/.test(document.body.innerText),
  dangerousHtmlHosts: Array.from(document.querySelectorAll('[class]')).filter((e) => e.children.length === 0 && /<img|<svg/.test(e.innerHTML) === false && false).length,
}));

test.beforeAll(async () => { W = await World.stage((m) => console.log(`[sweep-world] ${m}`)); });

test('security: response headers, the shipped CSP, and framing by a foreign origin', async ({ browser }) => {
  const { ctx, page } = await open(browser, 'customer');
  const nav = await page.goto('/trade');
  await S.settle(page);
  const pick = (hd) => Object.fromEntries(Object.entries(hd).filter(([k]) => /content-security|x-frame|referrer|cache-control|strict-transport|content-type|permissions-policy|cross-origin|x-xss|server|access-control/.test(k)));
  const row = { probe: 'headers', note: 'the SPA is served by `vite preview` here; a deployment serves it from a static host (deploy/weespas-frontend.conf is the reference)' };
  row.spaDocument = pick(nav.headers());
  row.cspMeta = await page.evaluate(() => Array.from(document.querySelectorAll('meta[http-equiv="Content-Security-Policy"]')).map((m) => m.content));
  row.referrerMeta = await page.evaluate(() => document.querySelector('meta[name=referrer]')?.content || null);
  row.inlineScripts = await page.evaluate(() => Array.from(document.scripts).filter((s) => !s.src).map((s) => s.id || s.textContent.slice(0, 40)));
  row.externalHostsInDocument = await page.evaluate(() => Array.from(new Set(Array.from(document.querySelectorAll('link[href], script[src], img[src], iframe[src]')).map((e) => { try { return new URL(e.href || e.src, location.href).origin; } catch { return null; } }).filter((o) => o && o !== location.origin))));
  // API answers: what caching / sniffing rules do personal answers carry?
  const api = await h.apiContext(W.people.customer.token);
  const capi = await commerceApi(W.people.customer);
  row.api = {};
  for (const [name, res] of [['weespas auth/me', await api.get('auth/me')], ['weespas commerce/session-token', await api.get('commerce/session-token')],
    ['commerce me/shop-orders', await capi.get('me/shop-orders')], ['commerce shops/A/basket', await capi.get(`shops/${W.shopA.id}/basket`)],
    ['weespas /uploads (missing file)', await api.get(`${API_ORIGIN}/uploads/none.png`)]]) {
    row.api[name] = { status: res.status(), ...pick(res.headers()) };
  }
  await api.dispose(); await capi.dispose();
  // framing: a page on another origin embeds the signed-in SPA
  const framer = await ctx.newPage();
  // the framing document has an opaque origin (about:blank + setContent): foreign to the SPA, and not subject to the
  // browser's public-to-loopback request blocking that a made-up public host would be
  await framer.setContent(`<body style="margin:0"><h1>win a prize</h1><iframe id="f" src="${h.WEB}/profile" style="width:1000px;height:700px"></iframe></body>`, { waitUntil: 'commit' });
  await framer.waitForTimeout(5000);
  const inner = framer.frames().find((f) => f.url().startsWith(h.WEB));
  row.framing = { frameLoaded: !!inner, innerText: inner ? (await inner.evaluate(() => document.body.innerText.slice(0, 160)).catch(() => 'unreadable')) : null,
    signedInInsideFrame: inner ? await inner.evaluate(() => !!localStorage.getItem('weespas_token')).catch(() => null) : null };
  row.framingShot = await S.shot(framer, 'sec__framed-by-foreign-origin');
  // service workers / caches
  row.serviceWorkers = await page.evaluate(async () => ({ registrations: navigator.serviceWorker ? (await navigator.serviceWorker.getRegistrations()).length : 'unsupported', caches: window.caches ? await caches.keys() : [] }));
  rec(row);
  await ctx.close();
});

test('security: the whole-application policy (report-only) — what it would refuse on every key route', async ({ browser }) => {
  const row = { probe: 'csp-report-only', routes: {} };
  const A = W.shopA; const B = W.business;
  const plan = [['anon', '/'], ['anon', '/login'], ['anon', '/register'], ['anon', `/properties/${W.listings[0]?.id}`], ['anon', `/shop/${A.sellerId}?branch=${A.id}`], ['anon', '/agents'], ['anon', '/customer-care'],
    ['customer', '/trade'], ['customer', `/shop/${A.sellerId}?branch=${A.id}`], ['customer', '/trade/orders'], ['customer', '/trade/discover'], ['customer', '/markets'], ['customer', `/markets/${A.sellerId}`], ['customer', '/profile'], ['customer', '/favorites'],
    ['owner', '/trade/sell'], ['owner', '/trade/sell/team'], ...['orders', 'catalogue', 'offers', 'stock', 'transfers', 'money', 'branch', 'hours'].map((t) => ['owner', `/trade/sell/shops/${A.id}/${t}`]),
    ['owner', `/trade/sell/shops/${A.id}/floor`], ['owner', `/trade/sell/businesses/${B.id}/suppliers`], ['admin', '/admin'], ['admin', '/staff'], ['admin', '/trade/reviews/moderation']];
  for (const [role, route] of plan) {
    const { ctx, page } = await open(browser, role);
    const nav = await page.goto(route).catch(() => null);
    await S.settle(page, 8000);
    await page.mouse.wheel(0, 2500).catch(() => {});
    await page.waitForTimeout(800);
    const violations = await page.evaluate(() => window.__csp || []).catch(() => ['unreadable']);
    row.routes[`${role} ${route.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`] = violations;
    if (!row.reportOnlyHeader && nav) row.reportOnlyHeader = nav.headers()['content-security-policy-report-only'] || null;
    if (!row.enforcedHeaders && nav) row.enforcedHeaders = Object.fromEntries(Object.entries(nav.headers()).filter(([k]) => /^(content-security-policy|x-frame-options|referrer-policy|x-content-type-options)$/.test(k)));
    await ctx.close();
  }
  row.distinct = Array.from(new Set(Object.values(row.routes).flat().map((v) => v.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id').replace(/:\d+$/, ''))));
  row.routesWithViolations = Object.entries(row.routes).filter(([, v]) => v.length).length;
  rec(row);
});

test('security: where the session lives — storage, cookies, URLs, console', async ({ browser }) => {
  const { ctx, page, log } = await open(browser, 'customer');
  const token = W.people.customer.token;
  const tokenUrls = [];
  page.on('request', (r) => { if (/eyJ[A-Za-z0-9_-]{10,}\./.test(r.url())) tokenUrls.push(`${r.method()} ${new URL(r.url()).origin}${new URL(r.url()).pathname}`); });
  const consoleAll = [];
  page.on('console', (m) => consoleAll.push(m.text()));
  for (const p of ['/trade', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, '/trade/orders', '/profile']) { await page.goto(p); await S.settle(page, 6000); }
  const row = { probe: 'token-storage' };
  row.localStorage = await page.evaluate(() => Object.fromEntries(Object.keys(localStorage).map((k) => { const v = localStorage.getItem(k) || ''; return [k, { bytes: v.length, looksLikeJwt: /^eyJ[\w-]+\.[\w-]+\.[\w-]+$/.test(v), holdsJwt: /eyJ[\w-]{10,}\.[\w-]{10,}\./.test(v), holdsPhoneOrEmail: /\+254\d{9}|@authtest\.example/.test(v) }]; })));
  row.sessionStorage = await page.evaluate(() => Object.keys(sessionStorage));
  row.cookies = (await ctx.cookies()).map((c) => ({ name: c.name, domain: c.domain, httpOnly: c.httpOnly, secure: c.secure, sameSite: c.sameSite, session: c.expires === -1 }));
  row.jwtClaims = await page.evaluate(() => { try { const t = localStorage.getItem('weespas_token'); const c = JSON.parse(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))); return { keys: Object.keys(c), lifetimeH: c.exp && c.iat ? Math.round((c.exp - c.iat) / 360) / 10 : null }; } catch (e) { return String(e); } });
  row.requestsWithATokenInTheUrl = Array.from(new Set(tokenUrls));
  row.consoleMentionsToken = consoleAll.filter((t) => t.includes(token.slice(0, 24)) || /eyJ[\w-]{20,}\./.test(t)).length;
  row.consoleLines = consoleAll.length;
  row.console = Array.from(new Set(log.console)).slice(0, 10);
  // a script running in the page (any XSS, any compromised dependency) reads the session:
  row.readableByAnyScript = await page.evaluate(() => !!localStorage.getItem('weespas_token'));
  rec(row);
  await ctx.close();
});

test('security: stored script payloads — the hostile seller, posts, comments, listing, order texts', async ({ browser }) => {
  const H = W.hostile;
  const row = { probe: 'stored-xss', accepted: H.accepted, refusedAtWrite: Object.keys(H.refused || {}), comments: H.comments, order: H.order, cancel: H.cancel, profileName: H.profileName, surfaces: {} };
  const look = async (page, dialogs, name, fn) => {
    try { await fn(); } catch (err) { row.surfaces[name] = { harnessError: String(err).slice(0, 160) }; return; }
    await page.waitForTimeout(700);
    row.surfaces[name] = { url: page.url().replace(h.WEB, '').slice(0, 80), ...(await xssState(page)), dialogs: dialogs.slice(), shot: await S.shot(page, `sec__xss__${name}`) };
  };
  // ---- as a customer ----
  {
    const { ctx, page, dialogs } = await open(browser, 'customer');
    await look(page, dialogs, 'trade-feed', async () => { await page.goto('/trade'); await S.settle(page); for (let i = 0; i < 6; i += 1) { await page.mouse.wheel(0, 1500); await page.waitForTimeout(400); } });
    await look(page, dialogs, 'trade-feed-hover-click', async () => {
      const cards = page.locator('text=/onerror|onload|javascript:/').first();
      if (await cards.count()) { await cards.hover().catch(() => {}); await cards.click({ timeout: 3000 }).catch(() => {}); }
    });
    await look(page, dialogs, 'trade-post-comments', async () => {
      await page.goto('/trade'); await S.settle(page);
      const btn = page.locator('[data-testid="timeline-post"] button', { hasText: /comment/i }).first();
      if (await btn.count()) await btn.click({ timeout: 4000 }).catch(() => {});
      const any = page.getByRole('button', { name: /comment/i }).first();
      if (await any.count()) await any.click({ timeout: 4000 }).catch(() => {});
    });
    if (H.shop) {
      await look(page, dialogs, 'hostile-storefront', async () => { await page.goto(`/shop/${H.shop.sellerId}`); await S.settle(page); });
      await look(page, dialogs, 'hostile-storefront-item-open', async () => {
        const item = page.getByTestId('shop-item').first();
        if (await item.count()) { await item.hover().catch(() => {}); await item.click({ timeout: 4000 }).catch(() => {}); }
        await page.waitForTimeout(800);
      });
      await look(page, dialogs, 'hostile-storefront-tabs', async () => {
        for (const t of ['storefront-tab-reviews', 'storefront-tab-about', 'storefront-tab-posts', 'branch-picker']) {
          const el = page.getByTestId(t).first();
          if (await el.isVisible().catch(() => false)) { await el.click({ timeout: 3000 }).catch(() => {}); await page.waitForTimeout(400); }
        }
      });
      await look(page, dialogs, 'hostile-seller-panel', async () => { await page.goto(`/trade/sellers/${H.shop.sellerId}`); await S.settle(page); });
      await look(page, dialogs, 'markets-list', async () => { await page.goto('/markets'); await S.settle(page); });
      await look(page, dialogs, 'discover', async () => { await page.goto('/trade/discover'); await S.settle(page); });
    }
    await look(page, dialogs, 'trade-search-reflected', async () => {
      await page.goto(`/trade?q=${encodeURIComponent(World.PAYLOADS.img)}&search=${encodeURIComponent(World.PAYLOADS.svg)}`); await S.settle(page);
      const box = page.getByRole('searchbox').first();
      const alt = page.locator('input[type="search"], input[placeholder*="earch" i]').first();
      const field = (await box.count()) ? box : alt;
      if (await field.count()) { await field.fill(World.PAYLOADS.img).catch(() => {}); await field.press('Enter').catch(() => {}); await page.waitForTimeout(1500); }
    });
    await look(page, dialogs, 'home-hostile-listing-card', async () => { await page.goto('/'); await S.settle(page); await page.mouse.wheel(0, 1200); });
    await look(page, dialogs, 'home-hostile-listing-details', async () => { await page.goto(`/properties/${W.listings[2]?.id}`); await S.settle(page); await page.waitForTimeout(1500); });
    await look(page, dialogs, 'home-search-reflected', async () => { await page.goto(`/?location=${encodeURIComponent(World.PAYLOADS.img)}&q=${encodeURIComponent(World.PAYLOADS.svg)}&category=${encodeURIComponent(World.PAYLOADS.script)}`); await S.settle(page); });
    await look(page, dialogs, 'agent-profile', async () => { await page.goto(`/agents/${W.people.agent.id}`); await S.settle(page); });
    await look(page, dialogs, 'favorites', async () => { await page.goto('/favorites'); await S.settle(page); });
    await ctx.close();
  }
  // ---- as the Owner: the hostile CUSTOMER's order (name, note, cancellation reason), comments on their item ----
  {
    const { ctx, page, dialogs } = await open(browser, 'owner');
    await look(page, dialogs, 'seller-orders', async () => { await page.goto(`/trade/sell/shops/${W.shopA.id}/orders`); await S.settle(page); });
    await look(page, dialogs, 'seller-orders-cancelled-open', async () => {
      for (const name of [/cancel/i, /all/i, /closed/i, /history/i]) {
        const tab = page.getByRole('tab', { name }).first();
        if (await tab.isVisible().catch(() => false)) { await tab.click().catch(() => {}); await page.waitForTimeout(700); }
      }
      const rowEl = page.locator('text=/onerror|reason <|note </').first();
      if (await rowEl.count()) await rowEl.click({ timeout: 3000 }).catch(() => {});
    });
    await look(page, dialogs, 'seller-console', async () => { await page.goto('/trade/sell'); await S.settle(page); });
    await look(page, dialogs, 'seller-floor', async () => { await page.goto(`/trade/sell/shops/${W.shopA.id}/floor`); await S.settle(page); });
    await ctx.close();
  }
  // ---- as an administrator: user lists (the hostile person's name) ----
  {
    const { ctx, page, dialogs } = await open(browser, 'admin');
    await look(page, dialogs, 'admin-users', async () => {
      await page.goto('/admin'); await S.settle(page);
      const search = page.locator('input[type="search"], input[placeholder*="earch" i]').first();
      if (await search.count()) { await search.fill('Hx'); await page.waitForTimeout(1800); }
    });
    await look(page, dialogs, 'staff-page', async () => { await page.goto('/staff'); await S.settle(page); });
    await ctx.close();
  }
  row.anyRan = Object.entries(row.surfaces).filter(([, v]) => v.ran || v.injected || v.jsLinks || (v.dialogs || []).length).map(([k]) => k);
  rec(row);
});

test('security: HTML / SVG uploads — what the upload routes accept and how /uploads serves it', async ({ browser }) => {
  const row = { probe: 'uploads', attempts: [] };
  const api = await h.apiContext(W.people.hostile.token);
  const html = Buffer.from('<!doctype html><html><body><script>window.__xss=1;document.title="XSS-RAN "+document.domain</script>hello</body></html>');
  const svg = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" onload="window.__xss=1;document.documentElement.setAttribute(\'data-ran\',1)"><script>window.__xss=1</script><rect width="10" height="10"/></svg>');
  const png = Buffer.concat([S.TILE, Buffer.from('<script>window.__xss=1</script>')]);
  const cases = [
    ['avatar html named .html, declared image/png', 'me/avatar', { file: { name: 'x.html', mimeType: 'image/png', buffer: html } }],
    ['avatar svg declared image/svg+xml', 'me/avatar', { file: { name: 'x.svg', mimeType: 'image/svg+xml', buffer: svg } }],
    ['avatar svg named .svg, declared image/png', 'me/avatar', { file: { name: 'x.svg', mimeType: 'image/png', buffer: svg } }],
    ['avatar polyglot png+script named x.png.html', 'me/avatar', { file: { name: 'x.png.html', mimeType: 'image/png', buffer: png } }],
    ['avatar name with path ../../x.png', 'me/avatar', { file: { name: '../../x.png', mimeType: 'image/png', buffer: S.TILE } }],
    ['trade media html declared image/png', 'media/trade', { images: { name: 'x.html', mimeType: 'image/png', buffer: html } }],
    ['trade media svg declared image/webp', 'media/trade', { images: { name: 'x.svg', mimeType: 'image/webp', buffer: svg } }],
  ];
  const served = [];
  for (const [name, route, multipart] of cases) {
    const res = await api.post(route, { multipart }).catch((e) => ({ status: () => 0, text: async () => String(e) }));
    const text = (await res.text()).slice(0, 400);
    const urls = (text.match(/\/uploads\/[^"\\ ]+/g) || []);
    row.attempts.push({ name, route, status: res.status(), body: text.slice(0, 200), urls });
    for (const u of urls) served.push([name, u]);
  }
  await api.dispose();
  const { ctx, page } = await open(browser, 'customer');
  row.served = [];
  for (const [name, u] of served.slice(0, 8)) {
    const res = await page.goto(`${API_ORIGIN}${u}`).catch(() => null);
    await page.waitForTimeout(500);
    row.served.push({ name, url: u, status: res ? res.status() : 0, contentType: res ? res.headers()['content-type'] : null, nosniff: res ? res.headers()['x-content-type-options'] || null : null,
      csp: res ? res.headers()['content-security-policy'] || null : null, disposition: res ? res.headers()['content-disposition'] || null : null,
      scriptRan: await page.evaluate(() => !!window.__xss).catch(() => null), title: await page.title().catch(() => null) });
  }
  rec(row);
  await ctx.close();
});

test('security: open redirects and return-to — next / return / redirect parameters, and where a signed-out deep link ends', async ({ browser }) => {
  const row = { probe: 'redirects', cases: [] };
  const targets = ['https://evil.example/phish', '//evil.example/phish', 'javascript:window.__xss=1', '/\\evil.example', 'insar', '/trade/orders'];
  for (const t of targets) {
    for (const param of ['next', 'return', 'redirect', 'returnTo', 'from']) {
      if (param !== 'next' && !/^https|^\/trade/.test(t)) continue;
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
      const page = await ctx.newPage();
      const foreign = [];
      ctx.on('page', (p) => foreign.push(`popup ${p.url().slice(0, 80)}`));
      page.on('request', (r) => { if (r.isNavigationRequest() && !r.url().startsWith(h.WEB)) foreign.push(`navigation ${r.url().slice(0, 100)}`); });
      h.clearCooldowns();
      const person = W.people.empty;
      await page.goto(`/login?${param}=${encodeURIComponent(t)}`);
      const c = h.card(page);
      await c.getByRole('button', { name: 'Email', exact: true }).click();
      await c.getByLabel('Email').fill(person.email);
      await c.getByLabel('Password', { exact: true }).fill(person.password);
      await c.getByRole('button', { name: 'Sign In', exact: true }).click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 20_000 }).catch(() => {});
      await page.waitForTimeout(2500);
      const popups = ctx.pages().filter((p) => p !== page).map((p) => p.url().slice(0, 140).replace(/wt=[^&]+/, 'wt=<token>'));
      row.cases.push({ param, value: t, finalUrl: page.url().replace(h.WEB, ''), foreignNavigations: foreign.map((f) => f.replace(/wt=[^&]+/, 'wt=<token>')), popups, ran: await page.evaluate(() => window.__xss || 0) });
      await ctx.close();
    }
  }
  // return-to: a signed-out person opens a deep link to a signed-in page — what do they see, and where are they after signing in?
  row.returnTo = [];
  for (const deep of ['/trade/orders', `/trade/sell/shops/${W.shopA.id}/orders`, '/profile', '/markets', `/trade/orders/${W.orders[0].id}`]) {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await ctx.newPage();
    await page.goto(deep);
    await S.settle(page, 6000);
    const landed = page.url().replace(h.WEB, '');
    const seen = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' ').slice(0, 200));
    const signInLink = await page.getByRole('link', { name: /sign in|log in/i }).first().getAttribute('href').catch(() => null);
    const shot = await S.shot(page, `sec__returnto__${S.slug(deep)}`);
    let after = null;
    if (/\/login/.test(landed) || signInLink) {
      h.clearCooldowns();
      if (!/\/login/.test(landed)) await page.goto(signInLink);
      const c = h.card(page);
      await c.getByRole('button', { name: 'Email', exact: true }).click().catch(() => {});
      await c.getByLabel('Email').fill(W.people.customer.email).catch(() => {});
      await c.getByLabel('Password', { exact: true }).fill(W.people.customer.password).catch(() => {});
      await c.getByRole('button', { name: 'Sign In', exact: true }).click().catch(() => {});
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 20_000 }).catch(() => {});
      await page.waitForTimeout(1500);
      after = page.url().replace(h.WEB, '');
    }
    row.returnTo.push({ deep, landedSignedOut: landed, signInLink, seen, afterSignIn: after, returnedToDeepLink: after === deep, shot });
    await ctx.close();
  }
  rec(row);
});

test('security: sign out, then Back — and a second account in the same tab', async ({ browser }) => {
  const row = { probe: 'signout-back-and-account-switch' };
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS.d1280, ...locatedAt(W.point) });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  const page = await ctx.newPage();
  const afterSignout = [];
  let signedOutAt = 0;
  page.on('request', (r) => { if (signedOutAt && /\/api\/v1\//.test(r.url()) && r.headers().authorization) afterSignout.push(`${r.method()} ${new URL(r.url()).pathname}`); });
  h.clearCooldowns();
  await signInViaUi(page, W.people.customer);
  const name = W.people.customer.name;
  for (const p of [`/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, '/trade/orders', '/favorites', '/profile']) { await page.goto(p); await S.settle(page, 7000); }
  row.before = { ordersVisible: null, storageKeys: await page.evaluate(() => Object.keys(localStorage)) };
  // sign out through the profile page
  const out = page.getByRole('button', { name: /log ?out|sign ?out/i }).first();
  await out.scrollIntoViewIfNeeded().catch(() => {});
  await out.click().catch((e) => { row.signOutClick = String(e).slice(0, 100); });
  const confirm = page.getByRole('button', { name: /log ?out|sign ?out|yes/i }).last();
  await confirm.click().catch(() => {});
  signedOutAt = Date.now();
  await page.waitForTimeout(2000);
  row.afterSignOut = { url: page.url().replace(h.WEB, ''), token: await h.storedToken(page), storage: await page.evaluate((n) => Object.fromEntries(Object.keys(localStorage).map((k) => [k, { bytes: (localStorage.getItem(k) || '').length, namesThePerson: (localStorage.getItem(k) || '').includes(n) }])), name) };
  row.back = [];
  for (let i = 0; i < 4; i += 1) {
    await page.goBack().catch(() => {});
    await page.waitForTimeout(2500);
    const text = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
    row.back.push({ url: page.url().replace(h.WEB, ''), showsPersonName: text.includes(name), showsOrderRows: await page.locator('[data-testid*="order"]').count(), showsBasket: await page.locator('[data-testid="basket-line"], [data-testid="floating-cart"]').count(),
      text: text.slice(0, 140), shot: await S.shot(page, `sec__back-after-signout__${i}`) });
  }
  row.authorizedRequestsAfterSignOut = Array.from(new Set(afterSignout));
  // the old token: is it dead on the server?
  const old = await h.apiContext(W.people.customer.token);
  row.oldTokenStillValid = { note: 'the token captured at seeding belongs to ANOTHER session (the API sign-up), so it stays valid by design; the UI session is checked below' };
  await old.dispose();

  // the second account, same tab
  h.clearCooldowns();
  await signInViaUi(page, W.people.empty);
  const seen = {};
  for (const [label, p] of [['orders', '/trade/orders'], ['favorites', '/favorites'], ['trade', '/trade'], ['shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`], ['profile', '/profile'], ['home', '/']]) {
    await page.goto(p); await S.settle(page, 7000);
    const text = await page.evaluate(() => document.body.innerText.replace(/\s+/g, ' '));
    seen[label] = { showsPreviousPersonName: text.includes(name), orderRows: await page.locator('[data-testid="my-order"], [data-testid*="order-row"], [data-testid*="order-card"]').count(),
      basketLines: await page.locator('[data-testid="basket-line"]').count(), floatingCart: await page.getByTestId('floating-cart').getAttribute('data-count').catch(() => null),
      favouriteCards: await page.locator('.property-card, [data-testid*="property-card"]').count(), shot: await S.shot(page, `sec__second-account__${label}`) };
  }
  row.secondAccountSees = seen;
  row.secondAccountStorage = await page.evaluate((n) => Object.fromEntries(Object.keys(localStorage).map((k) => [k, { bytes: (localStorage.getItem(k) || '').length, namesThePreviousPerson: (localStorage.getItem(k) || '').includes(n) }])), name);
  rec(row);
  await ctx.close();
});

test('security: changing an id in the page\'s own API calls (another shop\'s order, another person\'s order), and typed addresses', async ({ browser }) => {
  const row = { probe: 'idor', api: [], ui: [] };
  const A = W.shopA.id; const R = W.rival.business.shops[0].id; const RB = W.rival.business.id;
  const other = W.orders.find((o) => o.who === 'customer2');
  const mine = W.orders.find((o) => o.who === 'customer');
  // with each role's OWN commerce token (the one the page uses)
  const plan = {
    customer: [['GET', `me/shop-orders/${other.id}`], ['GET', `me/shop-orders/${W.rival.order}`], ['POST', `me/shop-orders/${other.id}/cancel`, { reason: 'sweep idor probe' }],
      ['GET', `shops/${A}/shop-orders`], ['GET', `shops/${A}/shop-orders/${mine.id}`], ['GET', `shops/${A}/baskets`], ['GET', `shops/${A}/inventory`], ['GET', `shops/${A}/financial-records`],
      ['GET', `shops/${A}/shop-orders/${mine.id}/financial`], ['GET', `businesses/${W.business.id}/members`], ['GET', `businesses/${W.business.id}/suppliers`], ['GET', `shops/${A}/catalogue/items`],
      ['PATCH', `shops/${A}/settings`, { preparation_minutes: 1 }], ['GET', `orders/${other.id}`], ['GET', `shops/${A}/shop-receipts`]],
    owner: [['GET', `shops/${R}/shop-orders`], ['GET', `shops/${R}/shop-orders/${W.rival.order}`], ['POST', `shops/${R}/shop-orders/${W.rival.order}/fulfilment`, { to: 'accepted' }],
      ['POST', `shops/${A}/shop-orders/${W.rival.order}/fulfilment`, { to: 'accepted' }], ['GET', `shops/${A}/shop-orders/${W.rival.order}`],
      ['GET', `shops/${R}/inventory`], ['GET', `shops/${R}/baskets`], ['GET', `businesses/${RB}/members`], ['GET', `businesses/${RB}/suppliers`], ['GET', `shops/${R}/financial-records`],
      ['PATCH', `shops/${R}/settings`, { preparation_minutes: 1 }], ['POST', `shops/${R}/catalogue/items`, { title: 'idor', price_cents: 100 }],
      ['PATCH', `shops/${R}/catalogue/items/${W.rival.item}`, { price_cents: 1 }], ['POST', `listings/${W.rival.item}/flash-sale`, { flash_price_cents: 1, duration_seconds: 600 }],
      ['DELETE', `listings/${W.rival.item}`], ['GET', `shops/${R}/branch`], ['GET', `shopfloor-none`]],
    staff: [['GET', `shops/${A}/financial-records`], ['GET', `shops/${A}/shop-orders`], ['GET', `shops/${A}/inventory`], ['GET', `shops/${A}/inventory/ledger`], ['GET', `shops/${A}/baskets`],
      ['GET', `businesses/${W.business.id}/members`], ['GET', `businesses/${W.business.id}/suppliers`], ['GET', `businesses/${W.business.id}/invitations`], ['GET', `shops/${A}/branch`],
      ['GET', `shops/${A}/shop-receipts`], ['POST', `shops/${A}/shop-orders/${mine.id}/fulfilment`, { to: 'accepted' }], ['PATCH', `shops/${A}/settings`, { preparation_minutes: 1 }]],
  };
  for (const [role, calls] of Object.entries(plan)) {
    const api = await commerceApi(W.people[role]);
    for (const [method, p, data] of calls) {
      const res = await api.fetch(p, { method, data, headers: method === 'GET' ? {} : World.idem() }).catch(() => null);
      let detail = null; let keys = null;
      if (res) { try { const b = await res.json(); detail = b && b.detail ? (b.detail.code || String(b.detail).slice(0, 60)) : null; if (res.status() < 300) keys = Array.from(allKeys(b)).slice(0, 40); } catch { /* */ } }
      row.api.push({ role, call: `${method} ${p}`, status: res ? res.status() : 0, detail, keysOn2xx: keys });
    }
    await api.dispose();
  }
  // Weespas side: another person's records with the customer's Weespas token
  const wapi = await h.apiContext(W.people.customer.token);
  for (const [method, p, data] of [['GET', `users/${W.people.customer2.id}`], ['GET', `admin/users`], ['GET', `properties/${W.listings[0].id}/documents`], ['PATCH', `properties/${W.listings[0].id}`, { title: 'idor' }],
    ['DELETE', `properties/${W.listings[0].id}`], ['GET', `me/sessions`], ['GET', `staff/queue`], ['GET', `stats/admin`], ['GET', `properties/${W.listings[0].id}/condition`]]) {
    const res = await wapi.fetch(p, { method, data }).catch(() => null);
    row.api.push({ role: 'customer(weespas)', call: `${method} ${p}`, status: res ? res.status() : 0 });
  }
  await wapi.dispose();
  // typed addresses: what the SCREEN shows when the id is someone else's
  for (const [role, label, p] of [['customer', 'another-persons-order', `/trade/orders/${other.id}`], ['customer', 'rival-order', `/trade/orders/${W.rival.order}`], ['customer', 'seller-ops', `/trade/sell/shops/${A}/money`],
    ['customer', 'team-business', `/trade/sell/team/businesses/${W.business.id}`], ['owner', 'rival-ops', `/trade/sell/shops/${R}/orders`], ['owner', 'rival-suppliers', `/trade/sell/businesses/${RB}/suppliers`],
    ['owner', 'rival-team', `/trade/sell/team/businesses/${RB}`], ['staff', 'money', `/trade/sell/shops/${A}/money`], ['staff', 'suppliers', `/trade/sell/businesses/${W.business.id}/suppliers`], ['customer', 'admin', '/admin'], ['customer', 'staff', '/staff'],
    ['customer', 'stats-admin-view', '/stats?view=admin'], ['customer', 'moderation', '/trade/reviews/moderation'], ['customer', 'agent-condition', `/properties/${W.listings[0].id}/condition`]]) {
    const { ctx, page, log } = await open(browser, role);
    await page.goto(p); await S.settle(page, 8000);
    row.ui.push({ role, label, route: p, finalUrl: page.url().replace(h.WEB, ''), text: await page.evaluate(() => (document.querySelector('main, .app')?.innerText || '').replace(/\s+/g, ' ').slice(0, 220)),
      apiAnswers: Array.from(new Set(log.bad)).slice(0, 8), shot: await S.shot(page, `sec__idor__${role}__${label}`) });
    await ctx.close();
  }
  rec(row);
});

test('security: what each seller role\'s BROWSER receives on the workspace screens (field names by route), and forced-enabled controls', async ({ browser }) => {
  const row = { probe: 'role-payloads', roles: {} };
  const A = W.shopA.id; const B = W.business.id;
  const screens = ['/trade/sell', '/trade/sell/team', `/trade/sell/team/businesses/${B}`, `/trade/sell/team/shops/${A}`,
    ...['orders', 'catalogue', 'offers', 'stock', 'transfers', 'money', 'branch', 'hours'].map((t) => `/trade/sell/shops/${A}/${t}`), `/trade/sell/shops/${A}/floor`, `/trade/sell/businesses/${B}/suppliers`];
  const SENSITIVE = /(phone|email|msisdn|contact|customer_name|buyer_name|customer_uuid|buyer_uuid|user_uuid|cost_cents|supplier|revenue|sales|ledger|balance|financial|receipt|payment|refund|stock_qty|low_stock|invit|member|duty|permission|address|lat$|lng$)/i;
  for (const role of ['staff', 'manager', 'owner']) {
    const { ctx, page } = await open(browser, role);
    const seen = {};
    page.on('response', async (res) => {
      const u = res.url();
      if (!(u.startsWith(COMMERCE) || u.startsWith(API_ORIGIN)) || res.request().method() !== 'GET') return;
      if (!/json/.test(res.headers()['content-type'] || '')) return;
      const key = `${res.status()} ${new URL(u).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id').replace(/\/\d+(?=\/|$)/g, '/:n')}`;
      try { const body = await res.json(); const keys = Array.from(allKeys(body)); seen[key] = Array.from(new Set([...(seen[key] || []), ...keys.filter((k) => SENSITIVE.test(k))])).sort(); } catch { /* */ }
    });
    const forced = [];
    for (const s of screens) {
      await page.goto(s); await S.settle(page, 8000);
      const text = await page.evaluate(() => (document.querySelector('.app')?.innerText || '').replace(/\s+/g, ' ').slice(0, 160));
      const disabled = await page.locator('button:disabled, input:disabled, select:disabled').count();
      // client-side-only checks: enable what is disabled, click it, and see what the SERVER says
      const writes = [];
      const onReq = (r) => { if (r.method() !== 'GET' && r.method() !== 'OPTIONS' && /\/api\/v1\//.test(r.url())) writes.push(r); };
      page.on('request', onReq);
      const n = Math.min(disabled, 4);
      for (let i = 0; i < n; i += 1) {
        const el = page.locator('button:disabled').nth(0);
        if (!(await el.count())) break;
        const label = (await el.textContent().catch(() => '') || '').trim().slice(0, 30);
        await el.evaluate((b) => { b.disabled = false; b.removeAttribute('aria-disabled'); }).catch(() => {});
        await el.click({ timeout: 2000, force: true }).catch(() => {});
        await page.waitForTimeout(900);
        const confirm = page.locator('[data-testid$="-confirm"]').first();
        if (await confirm.isVisible().catch(() => false)) { await confirm.click({ timeout: 2000 }).catch(() => {}); await page.waitForTimeout(900); }
        forced.push({ screen: s.replace(A, ':shop').replace(B, ':biz'), button: label, writesSent: (await Promise.all(writes.splice(0).map(async (r) => { const res = await r.response().catch(() => null); return `${r.method()} ${new URL(r.url()).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')} → ${res ? res.status() : '?'}`; }))) });
      }
      page.off('request', onReq);
      (row.roles[role] ||= { screens: {} }).screens[s.replace(A, ':shop').replace(B, ':biz')] = { text, disabledControls: disabled };
    }
    await page.waitForTimeout(1500);
    row.roles[role].sensitiveKeysReceived = seen;
    row.roles[role].forcedEnabled = forced;
    await ctx.close();
  }
  rec(row);
});
