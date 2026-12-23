// UX sweep 4 — performance of every key route of the Weespas SPA on the real stack (production build). MEASUREMENT,
// not a gate: no threshold is asserted (none is documented for this application — see the report); the numbers go to
// <SWEEP_OUT>/perf.jsonl. Conventions of perf-audit.e2e.cjs / perf-helpers.cjs: cold loads, medians, a phone profile
// with the CPU slowed 4×.
//
//   per route × profile: LCP, CLS (+ what moved), long tasks / blocking time, requests and bytes by kind, JS and CSS
//   shipped vs used, the largest responses, images (lazy? sized? responsive?)
//   memory: 50 in-application navigations; 5 minutes on the /trade feed (scrolling) — heap, DOM nodes, listeners
const { test } = require('@playwright/test');
const h = require('./helpers.cjs');
const { DOWNSTREAM, COMMERCE, locatedAt, consentedContext } = require('./shop-ops-helpers.cjs');
const World = require('./sweep-world.cjs');
const S = require('./sweep-probes.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (ci/test-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const RUNS = Number(process.env.PERF_RUNS || 3);
const rec = (row) => S.record('perf.jsonl', row);
const PROFILES = [{ name: 'desktop', vp: 'd1280', cpu: 1 }, { name: 'phone-4x', vp: 'p393', cpu: 4 }];
let W;

test.beforeAll(async () => { W = await World.stage((m) => console.log(`[sweep-world] ${m}`)); });

const routes = () => [
  ['anon', 'home', '/'], ['anon', 'login', '/login'], ['anon', 'shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`], ['anon', 'agents', '/agents'],
  ['customer', 'trade', '/trade'], ['customer', 'shop', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`], ['customer', 'orders', '/trade/orders'], ['customer', 'discover', '/trade/discover'],
  ['customer', 'markets', '/markets'], ['customer', 'profile', '/profile'], ['customer', 'property', `/properties/${W.listings[0]?.id}`],
  ['owner', 'sell', '/trade/sell'], ['owner', 'ops-orders', `/trade/sell/shops/${W.shopA.id}/orders`], ['owner', 'ops-catalogue', `/trade/sell/shops/${W.shopA.id}/catalogue`],
  ['owner', 'ops-stock', `/trade/sell/shops/${W.shopA.id}/stock`], ['owner', 'ops-money', `/trade/sell/shops/${W.shopA.id}/money`], ['owner', 'team', '/trade/sell/team'], ['admin', 'admin', '/admin'],
];

async function coldLoad(browser, role, route, profile, coverage) {
  const state = await World.stateFor(browser, W, role);
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS[profile.vp], ...locatedAt(W.point), ...(state ? { storageState: state } : {}) });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  const page = await ctx.newPage();
  await page.addInitScript(S.P.installObservers);
  const cdp = await ctx.newCDPSession(page);
  if (profile.cpu > 1) await cdp.send('Emulation.setCPUThrottlingRate', { rate: profile.cpu });
  if (coverage) {
    await cdp.send('Profiler.enable'); await cdp.send('Profiler.startPreciseCoverage', { callCount: false, detailed: true });
    await cdp.send('DOM.enable'); await cdp.send('CSS.enable'); await cdp.send('CSS.startRuleUsageTracking');
  }
  const net = S.P.recordNetwork(page);
  const t0 = Date.now();
  await page.goto(route, { waitUntil: 'commit' });
  await page.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => {});
  const idleMs = Date.now() - t0;
  await page.waitForTimeout(700);
  await net.settle();
  const vitals = await page.evaluate(() => ({ ...window.__perf, dom: document.querySelectorAll('*').length,
    nav: (() => { const n = performance.getEntriesByType('navigation')[0]; return n ? { ttfb: Math.round(n.responseStart), dcl: Math.round(n.domContentLoadedEventEnd), load: Math.round(n.loadEventEnd) } : null; })(),
    fcp: Math.round((performance.getEntriesByName('first-contentful-paint')[0] || {}).startTime || 0) }));
  const out = { idleMs, lcp: Math.round(vitals.lcp), lcpElement: vitals.lcpElement, fcp: vitals.fcp, cls: Math.round(vitals.cls * 1000) / 1000, shifts: vitals.shifts.filter((s) => s.value >= 0.005).slice(0, 5),
    longTasks: vitals.longTasks, blocking: Math.round(vitals.blocking), dom: vitals.dom, nav: vitals.nav, network: S.P.summarise(net.log),
    largest: net.log.slice().sort((a, b) => b.bytes - a.bytes).slice(0, 6).map((r) => `${r.kind} ${r.path.split('/').slice(-2).join('/').slice(-50)} ${Math.round(r.bytes / 1024)} KiB`),
    apiCalls: net.log.filter((r) => r.kind === 'api').length,
    duplicateApi: Object.entries(net.log.filter((r) => r.kind === 'api' && r.method === 'GET').reduce((m, r) => { m[r.path] = (m[r.path] || 0) + 1; return m; }, {})).filter(([, n]) => n > 1).map(([p, n]) => `${n}× ${p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`).slice(0, 8) };
  if (coverage) {
    const cov = await cdp.send('Profiler.takePreciseCoverage');
    let total = 0; let used = 0; const per = [];
    for (const s of cov.result) {
      if (!s.url.startsWith(h.WEB) || !/\.js/.test(s.url)) continue;
      const len = Math.max(0, ...s.functions.flatMap((f) => f.ranges.map((r) => r.endOffset)));
      const mark = new Uint8Array(len);
      const ranges = s.functions.flatMap((f) => f.ranges).sort((a, b) => (b.endOffset - b.startOffset) - (a.endOffset - a.startOffset));
      for (const r of ranges) mark.fill(r.count > 0 ? 1 : 0, r.startOffset, r.endOffset);          // outer first, inner overrides
      const u = mark.reduce((n, x) => n + x, 0);
      total += len; used += u; per.push([s.url.split('/').pop().slice(0, 40), Math.round(len / 1024), Math.round((1 - u / Math.max(1, len)) * 100)]);
    }
    out.js = { files: per.length, totalKB: Math.round(total / 1024), unusedKB: Math.round((total - used) / 1024), unusedPct: total ? Math.round((1 - used / total) * 100) : null,
      biggest: per.sort((a, b) => b[1] - a[1]).slice(0, 6).map(([n, kb, pct]) => `${n} ${kb} KB (${pct}% unused)`) };
    const css = await cdp.send('CSS.stopRuleUsageTracking');
    out.css = { rules: css.ruleUsage.length, usedRules: css.ruleUsage.filter((r) => r.used).length,
      bytes: Math.round(css.ruleUsage.reduce((n, r) => n + (r.endOffset - r.startOffset), 0) / 1024), unusedPct: css.ruleUsage.length ? Math.round((1 - css.ruleUsage.filter((r) => r.used).reduce((n, r) => n + (r.endOffset - r.startOffset), 0) / Math.max(1, css.ruleUsage.reduce((n, r) => n + (r.endOffset - r.startOffset), 0))) * 100) : null };
    out.images = await page.evaluate(() => { const imgs = Array.from(document.images); return { total: imgs.length, lazy: imgs.filter((i) => i.loading === 'lazy').length, withSrcset: imgs.filter((i) => i.srcset).length,
      withDimensions: imgs.filter((i) => i.getAttribute('width') && i.getAttribute('height')).length, decodingAsync: imgs.filter((i) => i.decoding === 'async').length,
      largest: imgs.filter((i) => i.naturalWidth).sort((a, b) => b.naturalWidth * b.naturalHeight - a.naturalWidth * a.naturalHeight).slice(0, 3).map((i) => `${(i.currentSrc || '').split('/').pop().slice(0, 30)} ${i.naturalWidth}×${i.naturalHeight} shown ${Math.round(i.getBoundingClientRect().width)}×${Math.round(i.getBoundingClientRect().height)}`) }; });
    out.scrollFrames = await S.P.scrollFrames(page).catch(() => null);
  }
  await ctx.close();
  return out;
}

test('perf: every key route, cold, desktop and a slowed phone', async ({ browser }) => {
  for (const [role, label, route] of routes()) {
    for (const profile of PROFILES) {
      const runs = [];
      for (let i = 0; i < RUNS; i += 1) {
        try { runs.push(await coldLoad(browser, role, route, profile, i === 0)); } catch (err) { runs.push({ harnessError: String(err).slice(0, 160) }); }
      }
      const good = runs.filter((r) => !r.harnessError);
      const med = (k) => S.P.median(good.map((r) => k.split('.').reduce((o, p) => (o == null ? o : o[p]), r)));
      rec({ probe: 'route', role, label, route, profile: profile.name, runs: good.length,
        median: { lcp: med('lcp'), fcp: med('fcp'), cls: med('cls'), blocking: med('blocking'), longTasks: med('longTasks'), idleMs: med('idleMs'), ttfb: med('nav.ttfb'), dom: med('dom'),
          requests: med('network.requests'), bytes: med('network.bytes'), jsBytes: med('network.js.bytes'), cssBytes: med('network.css.bytes'), apiBytes: med('network.api.bytes'), mediaBytes: med('network.media.bytes'), fontBytes: med('network.font.bytes'), apiCalls: med('apiCalls') },
        worst: { lcp: Math.max(...good.map((r) => r.lcp)), cls: Math.max(...good.map((r) => r.cls)) },
        first: good[0] || runs[0] });
    }
  }
});

test('perf: memory — 50 in-application navigations, then 5 minutes on the /trade feed', async ({ browser }) => {
  const state = await World.stateFor(browser, W, 'customer');
  const ctx = await consentedContext(browser, { ...S.VIEWPORTS.d1280, ...locatedAt(W.point), storageState: state });
  await ctx.route(/tile\.openstreetmap\.org/, (r) => r.fulfill({ status: 200, contentType: 'image/png', body: S.TILE }));
  const page = await ctx.newPage();
  const log = S.listen(page, [h.WEB, h.API.replace(/\/api\/v1\/?$/, ''), COMMERCE]);
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Performance.enable');
  const metrics = async () => {
    await cdp.send('HeapProfiler.collectGarbage').catch(() => {});
    await page.waitForTimeout(300);
    await cdp.send('HeapProfiler.collectGarbage').catch(() => {});
    const m = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((x) => [x.name, x.value]));
    return { heapMB: Math.round(m.JSHeapUsedSize / 1e5) / 10, nodes: m.Nodes, listeners: m.JSEventListeners, documents: m.Documents, frames: m.Frames };
  };
  const go = async (p) => { await page.evaluate((u) => { window.history.pushState({}, '', u); window.dispatchEvent(new PopStateEvent('popstate')); }, p); await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {}); await page.waitForTimeout(250); };
  await page.goto('/trade'); await S.settle(page);
  const cycle = ['/trade', `/shop/${W.shopA.sellerId}?branch=${W.shopA.id}`, '/trade/orders', '/', '/markets', '/trade/discover', '/profile', '/favorites', `/trade/orders/${W.orders[0].id}`, '/trade/sell'];
  for (const p of cycle) await go(p);                                     // every chunk loaded once: the baseline excludes first-load cost
  await go('/trade');
  const samples = [{ n: 0, ...(await metrics()) }];
  for (let i = 1; i <= 50; i += 1) {
    await go(cycle[i % cycle.length]);
    if (i % 10 === 0) { await go('/trade'); samples.push({ n: i, ...(await metrics()) }); }
  }
  rec({ probe: 'memory-50-navigations', samples, growth: { heapMB: Math.round((samples[samples.length - 1].heapMB - samples[0].heapMB) * 10) / 10, nodes: samples[samples.length - 1].nodes - samples[0].nodes, listeners: samples[samples.length - 1].listeners - samples[0].listeners },
    pageErrors: log.pageErrors.slice(0, 5) });

  // five minutes on the feed: scroll down a screen every 5 s, back to the top every minute
  await go('/trade');
  const minutes = Number(process.env.SWEEP_SOAK_MIN || 5);
  const start = Date.now();
  const from = log.requests.length;
  const long = [{ t: 0, ...(await metrics()), posts: await page.getByTestId('timeline-post').count() }];
  let tick = 0;
  while (Date.now() - start < minutes * 60_000) {
    tick += 1;
    await page.mouse.wheel(0, tick % 12 === 0 ? -100000 : 900);
    await page.waitForTimeout(5000);
    if (tick % 6 === 0) long.push({ t: Math.round((Date.now() - start) / 1000), ...(await metrics()), posts: await page.getByTestId('timeline-post').count(), dom: await page.evaluate(() => document.querySelectorAll('*').length) });
  }
  const during = log.requests.slice(from);
  const by = {};
  for (const r of during) by[`${r.m} ${r.p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`] = (by[`${r.m} ${r.p.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`] || 0) + 1;
  rec({ probe: 'memory-5min-trade-feed', minutes, samples: long, requests: during.length, requestsPerMinute: Math.round(during.length / minutes),
    top: Object.fromEntries(Object.entries(by).sort((a, b) => b[1] - a[1]).slice(0, 15)), pageErrors: log.pageErrors.slice(0, 5), console: Array.from(new Set(log.console)).slice(0, 8) });
  await ctx.close();
});
