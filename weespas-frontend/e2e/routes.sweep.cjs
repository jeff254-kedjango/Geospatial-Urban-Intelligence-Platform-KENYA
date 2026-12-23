// UX sweep 1 — every route × role × viewport (× theme, × reduced motion on the key ones) of the Weespas SPA, on the
// real stack (production build, real Weespas + Commerce, disposable PostgreSQL / Redis). INVESTIGATION: nothing is
// asserted about the product; every visit is one JSON line in <SWEEP_OUT>/visits.jsonl plus a screenshot, judged in
// the report. A harness failure (the stack, the seed) does fail.
//
//   SWEEP_SCALE=smoke          small world (debugging the harness)
//   SWEEP_VIEWPORTS=p393,d1280 limit the viewports (default: all five)
//   SWEEP_ROLES=customer,owner limit the roles
//   SWEEP_IDLE=0               skip the 20 s idle request count
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');
const { DOWNSTREAM, locatedAt, consentedContext } = require('./shop-ops-helpers.cjs');
const World = require('./sweep-world.cjs');
const S = require('./sweep-probes.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (ci/test-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const LOGO = ['.navbar__logo', '.footer__logo', '.app-footer__logo', '.login-logo', '.register-logo', '.profile-logo'];
const OWN = () => [h.WEB, h.API.replace(/\/api\/v1\/?$/, ''), process.env.E2E_COMMERCE_URL].filter(Boolean);
const want = (env, all) => (process.env[env] ? process.env[env].split(',') : all);
const VPS = want('SWEEP_VIEWPORTS', Object.keys(S.VIEWPORTS));
let W;

/** role → [label, path] — the routes of src/App.tsx with this run's ids. */
function routesFor(role) {
  const A = W.shopA; const B = W.business;
  const pub = [
    ['home', '/'], ['property-deeplink', `/properties/${W.listings[0]?.id}`], ['property-hostile', `/properties/${W.listings[2]?.id}`],
    ['favorites', '/favorites'], ['login', '/login'], ['register', '/register'],
    ['customer-care', '/customer-care'], ['agents', '/agents'], ['agent-profile', `/agents/${W.people.agent.id}`],
    ['shop', `/shop/${A.sellerId}?branch=${A.id}`], ['shop-hostile', W.hostile.shop ? `/shop/${W.hostile.shop.sellerId}` : null],
    ['shop-unknown', '/shop/00000000-0000-0000-0000-000000000000'], ['unknown-route', '/no/such/page'],
  ];
  const gated = [['trade', '/trade'], ['trade-sell', '/trade/sell'], ['trade-orders', '/trade/orders'], ['trade-discover', '/trade/discover'],
    ['markets', '/markets'], ['profile', '/profile'], ['stats', '/stats'], ['admin', '/admin'], ['staff', '/staff']];
  const buyer = [
    ['trade', '/trade'], ['trade-seller-panel', `/trade/sellers/${A.sellerId}`], ['trade-discover', '/trade/discover'],
    ['trade-orders', '/trade/orders'], ['trade-order', `/trade/orders/${(W.orders.find((o) => o.who === 'customer') || {}).id}`],
    ['trade-shop-redirect', `/trade/shops/${A.id}`], ['markets', '/markets'], ['market-detail', `/markets/${A.sellerId}`],
    ['profile', '/profile'], ['stats', '/stats'], ['favorites', '/favorites'], ['home', '/'],
    ['shop', `/shop/${A.sellerId}?branch=${A.id}`], ['shop-hostile', W.hostile.shop ? `/shop/${W.hostile.shop.sellerId}` : null],
    ['trade-sell-nobusiness', '/trade/sell'], ['moderation-refused', '/trade/reviews/moderation'], ['admin-refused', '/admin'],
    ['seller-ops-refused', `/trade/sell/shops/${A.id}/orders`],
  ];
  const seller = [
    ['sell', '/trade/sell'], ['team', '/trade/sell/team'], ['team-business', `/trade/sell/team/businesses/${B.id}`],
    ['team-shop', `/trade/sell/team/shops/${A.id}`],
    ...['orders', 'catalogue', 'offers', 'stock', 'transfers', 'money', 'branch', 'hours'].map((t) => [`ops-${t}`, `/trade/sell/shops/${A.id}/${t}`]),
    ['ops-floor', `/trade/sell/shops/${A.id}/floor`], ['suppliers', `/trade/sell/businesses/${B.id}/suppliers`],
    ['ops-rival-refused', `/trade/sell/shops/${W.rival.business.shops[0].id}/orders`],
  ];
  const empty = [['trade', '/trade'], ['trade-orders', '/trade/orders'], ['favorites', '/favorites'], ['trade-sell', '/trade/sell'],
    ['team', '/trade/sell/team'], ['markets', '/markets'], ['trade-discover', '/trade/discover'], ['profile', '/profile'], ['stats', '/stats'], ['home', '/']];
  const agent = [['profile', '/profile'], ['stats', '/stats'], ['property-condition', `/properties/${W.listings[0]?.id}/condition`],
    ['agent-profile', `/agents/${W.people.agent.id}`], ['home', '/']];
  const admin = [['admin', '/admin'], ['staff', '/staff'], ['moderation', '/trade/reviews/moderation'], ['profile', '/profile']];
  const table = { anon: [...pub, ...gated.map(([n, p]) => [`gated-${n}`, p])], customer: buyer, owner: seller, manager: seller, staff: seller, empty, agent, admin };
  return (table[role] || []).filter(([, p]) => p && !/undefined/.test(p));
}

async function visit(browser, { role, label, route, vp, theme = 'light', reducedMotion = false, idle = false, withAxe = false, full = false }) {
  const state = await World.stateFor(browser, W, role);
  const point = role === 'empty' ? W.emptyPoint : W.point;
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS[vp], ...locatedAt(point), ...(state ? { storageState: state } : {}),
    ...(reducedMotion ? { reducedMotion: 'reduce' } : {}) });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  await ctx.addInitScript((t) => { try { localStorage.setItem('weespas_theme', t); } catch { /* */ } }, theme);
  await ctx.addInitScript(S.P.installObservers);
  await ctx.addInitScript(S.installCspRecorder);
  const page = await ctx.newPage();
  const log = S.listen(page, OWN());
  const id = `${role}__${label}__${vp}__${theme}${reducedMotion ? '__rm' : ''}`;
  const row = { id, role, label, route, vp, theme, reducedMotion };
  const t0 = Date.now();
  try {
    await page.goto(route, { waitUntil: 'domcontentloaded' });
    await S.settle(page);
    row.settledMs = Date.now() - t0;
    row.finalUrl = page.url().replace(h.WEB, '');
    row.shot = await S.shot(page, id);
    Object.assign(row, await S.inPage(page, { phone: /^p/.test(vp), logoSelectors: LOGO }));
    if (reducedMotion) {
      row.runningAnimations = await page.evaluate(() => document.getAnimations().filter((a) => a.playState === 'running' && a.effect && a.effect.getTiming().duration > 50)
        .slice(0, 8).map((a) => `${a.animationName || a.transitionProperty || 'anim'} on ${a.effect.target ? a.effect.target.className : '?'} ${a.effect.getTiming().duration}ms iter ${a.effect.getTiming().iterations}`));
    }
    if (full) row.fullShot = await S.shot(page, `${id}__full`, { full: true });
    if (withAxe) row.axe = await S.axe(page, theme === 'sunset' ? { rules: ['color-contrast'] } : {});
    row.loadRequests = log.requests.length;
    row.loadApi = log.requests.filter((r) => /\/api\/v1\//.test(r.p)).length;
    if (idle) {
      // 20 s of doing nothing: what does the page keep asking for?
      const from = Date.now();
      await page.waitForTimeout(20_000);
      const during = log.requests.filter((r) => r.t >= from);
      const by = {};
      for (const r of during) by[`${r.m} ${r.p}`] = (by[`${r.m} ${r.p}`] || 0) + 1;
      row.idle20s = { total: during.length, by: Object.fromEntries(Object.entries(by).sort((a, b) => b[1] - a[1]).slice(0, 12)) };
    }
  } catch (err) {
    row.harnessError = String(err).slice(0, 300);
  }
  row.console = Array.from(new Set(log.console)).slice(0, 12);
  row.consoleCount = log.console.length;
  row.pageErrors = Array.from(new Set(log.pageErrors)).slice(0, 8);
  row.failed = Array.from(new Set(log.failed)).slice(0, 10);
  row.bad = Array.from(new Set(log.bad)).slice(0, 14);
  row.external = log.external;
  S.record('visits.jsonl', row);
  await ctx.close();
  return row;
}

test.beforeAll(async () => {
  W = await World.stage((m) => console.log(`[sweep-world] ${m}`));
  S.record('world.jsonl', { n: W.n, seedRefusals: W.seedRefusals, hostile: W.hostile, orders: W.orders.map((o) => o.state), weesstock: W.weesstock, follow: W.follow });
});

// Which viewports each role is visited at. Layout differs by viewport, not by role: the three "full" roles get all
// five; the others the phone and the desktop. SWEEP_MATRIX="anon:p360,t820;customer:*" overrides (roles not named: skipped).
const FULL = Object.keys(S.VIEWPORTS);
const DEFAULT_MATRIX = { anon: FULL, customer: FULL, owner: FULL, manager: ['p393', 'd1280'], staff: ['p393', 'd1280'], empty: ['p360', 'p393', 'd1280'], agent: ['p393', 'd1280'], admin: ['p393', 'd1280'] };
function matrix() {
  if (process.env.SWEEP_MATRIX) {
    return Object.fromEntries(process.env.SWEEP_MATRIX.split(';').filter(Boolean).map((part) => { const [role, v] = part.split(':'); return [role, v === '*' ? FULL : v.split(',')]; }));
  }
  const roles = want('SWEEP_ROLES', Object.keys(DEFAULT_MATRIX));
  return Object.fromEntries(roles.map((r) => [r, DEFAULT_MATRIX[r].filter((v) => VPS.includes(v))]));
}
const IDLE_ROLES = ['anon', 'customer', 'owner', 'staff', 'admin', 'empty'];
for (const [role, vps] of Object.entries(matrix())) {
  test(`sweep: every route as ${role}`, async ({ browser }) => {
    const routes = routesFor(role);
    let n = 0;
    for (const [label, route] of routes) {
      for (const vp of vps) {
        // light at every viewport; axe + the full page on the phone and the desktop; the idle count on the desktop
        const key = vp === 'p393' || vp === 'd1280';
        await visit(browser, { role, label, route, vp, withAxe: key, full: vp === 'p393', idle: vp === 'd1280' && process.env.SWEEP_IDLE !== '0' && IDLE_ROLES.includes(role) });
        n += 1;
        // the second theme on the smallest phone (or the 393 one) and the desktop — contrast by axe on the desktop
        if (vp === 'd1280') { await visit(browser, { role, label, route, vp, theme: 'sunset', withAxe: true }); n += 1; }
        if (vp === (vps.includes('p360') ? 'p360' : 'p393')) { await visit(browser, { role, label, route, vp, theme: 'sunset', withAxe: !vps.includes('d1280') }); n += 1; }
        // reduced motion once per route
        if (vp === 'p393') { await visit(browser, { role, label, route, vp, reducedMotion: true }); n += 1; }
      }
    }
    console.log(`[sweep] ${role}: ${n} visits of ${routes.length} routes`);
    expect(n).toBeGreaterThan(0);
  });
}

// ---- the cards the Owner looks at: Quick Buys, Flash Sales, Trending, WeesStock Markets, product cards, storefront grid ----
const CARD_SETS = [
  ['quick-buys-top', '[data-testid="quick-buys-top"]', '[data-testid="quick-buys-top"] [data-testid="quick-buy-card"]'],
  ['quick-buys-rail', '.trade-page__rail-right [data-testid="quick-buys-grid"]', '.trade-page__rail-right [data-testid="quick-buy-card"]'],
  ['flash-sales', '[data-testid^="flash-sales-"]:not([data-testid$="-next"]):not([data-testid$="-prev"]):not([data-testid$="-page"]):not([data-testid$="-empty"])', '[data-testid="flash-sale-card"]'],
  ['trending-pills', '[data-testid="trending-pills"]', '[data-testid="trending-pill"]'],
  ['trending-rail', '[data-testid="trending-rail"]', '[data-testid="trending-card"]'],
  ['markets-section', '[data-testid="markets-section"]', '[data-testid="markets-tile"]'],
  ['product-feed', '.product-feed', '.product-feed [data-testid="product-card"]'],
  ['timeline', '[data-testid="timeline-post"]', '[data-testid="timeline-post"]'],
  ['storefront-grid', '[data-testid="shop-item"]', '[data-testid="shop-item"]'],
  ['markets-list', '[data-testid="markets-list"]', '[data-testid="market-row"]'],
  ['property-cards', '.property-card', '.property-card'],
];
test('sweep: the cards — Quick Buys, Flash Sales, Trending, WeesStock Markets, product cards, storefront grid — measured at every viewport, both themes', async ({ browser }) => {
  if (!matrix().customer) test.skip(true, 'the customer role is not in this run');
  const pages = [['trade', '/trade'], ['shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`], ['markets', '/markets'], ['home', '/']];
  for (const [label, route] of pages) {
    for (const vp of Object.keys(S.VIEWPORTS)) {
      for (const theme of ['light', 'sunset']) {
        const state = await World.stateFor(browser, W, 'customer');
        const ctx = await consentedContext(browser, { ...S.VIEWPORTS[vp], ...locatedAt(W.point), storageState: state });
        await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
        await ctx.addInitScript((t) => { try { localStorage.setItem('weespas_theme', t); } catch { /* */ } }, theme);
        const page = await ctx.newPage();
        try {
          await page.goto(route); await S.settle(page);
          if (label === 'trade') { for (let i = 0; i < 8; i += 1) { await page.mouse.wheel(0, 1600); await page.waitForTimeout(350); } await page.evaluate(() => window.scrollTo(0, 0)); await page.waitForTimeout(400); }
          for (const [name, sectionSel, cardSel] of CARD_SETS) {
            const section = page.locator(sectionSel).first();
            if (!(await section.count())) continue;
            await section.scrollIntoViewIfNeeded().catch(() => {});
            await page.waitForTimeout(250);
            const m = await page.evaluate(([sSel, cSel]) => {
              const sec = document.querySelector(sSel); const cards = Array.from(document.querySelectorAll(cSel)).filter((c) => c.getBoundingClientRect().width > 0);
              if (!sec || !cards.length) return null;
              const box = (e) => { const r = e.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top + scrollY), w: Math.round(r.width), h: Math.round(r.height) }; };
              const bs = cards.map(box);
              const cols = new Set(bs.map((b) => b.x)).size;
              const sorted = bs.slice().sort((a, b) => a.y - b.y || a.x - b.x);
              const rowGaps = []; const colGaps = [];
              for (let i = 1; i < sorted.length; i += 1) { if (sorted[i].y === sorted[i - 1].y) colGaps.push(sorted[i].x - (sorted[i - 1].x + sorted[i - 1].w)); else if (sorted[i].x === sorted[0].x) rowGaps.push(sorted[i].y - (sorted.find((b) => b.y < sorted[i].y && b.x === sorted[i].x && b.y === Math.max(...sorted.filter((q) => q.y < sorted[i].y).map((q) => q.y))) || sorted[i - 1]).y - sorted[i - 1].h); }
              const inner = cards.slice(0, 12).map((c) => {
                const cr = c.getBoundingClientRect(); const cs = getComputedStyle(c);
                const texts = Array.from(c.querySelectorAll('*')).filter((e) => Array.from(e.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim()) && e.getBoundingClientRect().width > 0);
                const clipped = texts.filter((e) => { const s = getComputedStyle(e); return (e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + 1) && /(hidden|clip)/.test(s.overflow + s.overflowX + s.overflowY); }).map((e) => `${e.tagName.toLowerCase()}.${String(e.className).split(' ')[0]} "${(e.textContent || '').trim().slice(0, 28)}" ${e.title || e.closest('[title]') ? '(title)' : '(no title)'}`);
                const outside = Array.from(c.querySelectorAll('*')).filter((e) => { const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > cr.right + 1 || r.left < cr.left - 1 || r.bottom > cr.bottom + 1); }).map((e) => `${e.tagName.toLowerCase()}.${String(e.className).split(' ')[0]}`).slice(0, 3);
                const fonts = texts.map((e) => parseFloat(getComputedStyle(e).fontSize));
                const btns = Array.from(c.querySelectorAll('button, a')).map((b) => { const r = b.getBoundingClientRect(); return `${Math.round(r.width)}x${Math.round(r.height)}`; });
                const img = c.querySelector('img, [class*="thumb"], [class*="image"], [class*="media"]');
                return { w: Math.round(cr.width), h: Math.round(cr.height), padding: cs.padding, minFont: Math.min(...fonts), maxFont: Math.max(...fonts), clipped: clipped.slice(0, 3), outside, buttons: btns.slice(0, 4), media: img ? `${Math.round(img.getBoundingClientRect().width)}x${Math.round(img.getBoundingClientRect().height)}` : null };
              });
              const sr = sec.getBoundingClientRect();
              return { cards: cards.length, cols, widths: Array.from(new Set(bs.map((b) => b.w))).slice(0, 6), heights: Array.from(new Set(bs.map((b) => b.h))).sort((a, b) => a - b).slice(0, 10), colGaps: Array.from(new Set(colGaps)).slice(0, 5), rowGaps: Array.from(new Set(rowGaps)).slice(0, 5),
                section: { w: Math.round(sr.width), h: Math.round(sr.height), x: Math.round(sr.left) }, viewport: innerWidth, inner };
            }, [sectionSel, cardSel]).catch((e) => ({ error: String(e).slice(0, 120) }));
            if (!m) continue;
            let file = null;
            try { file = require('path').join(S.OUT, 'shots', `cards__${label}__${name}__${vp}__${theme}.png`); await section.screenshot({ path: file, animations: 'disabled', timeout: 10_000 }); } catch { file = null; }
            S.record('cards.jsonl', { page: label, set: name, vp, theme, shot: file, ...m });
          }
          await S.shot(page, `cards__${label}__page__${vp}__${theme}`);
        } catch (err) { S.record('cards.jsonl', { page: label, vp, theme, harnessError: String(err).slice(0, 200) }); }
        await ctx.close();
      }
    }
  }
});
