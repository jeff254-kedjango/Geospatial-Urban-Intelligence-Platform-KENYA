// UX sweep of the Twin web client (InSAR-Final-main/frontend: the city workspace / 3D view with the building
// inspector, and the identity-review workbench) in a real browser on the throwaway twin stack (twin/e2e/stack.py).
// INVESTIGATION: nothing about the product is asserted; observations are JSON lines in <SWEEP_OUT>/twin-*.jsonl with
// screenshots beside them, judged in the report. SYNTHETIC fixture, TEST identities, TEST authority.
const fs = require('fs');
const path = require('path');
const { test, expect, request: playwrightRequest } = require('@playwright/test');
const S = require('../../weespas-frontend/e2e/sweep-probes.cjs');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const WEB = process.env.TWIN_E2E_WEB_URL;
const OWN = [WEB, state.api_url, state.authority_url];
const M = state.m12;
const FIRE = 'window.__xss=(window.__xss||0)+1';
const PAYLOAD = `<img src=x onerror="${FIRE}"><svg onload="${FIRE}"></svg><a href="javascript:${FIRE}">x</a>`;
const FIXTURE_VIEW = { center: [36.8135, -1.2885], zoom: 15.2, pitch: 55, bearing: -15 };

async function authority(p, data) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}${p}`, { data });
  expect(r.ok(), `${p} → ${r.status()}`).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body;
}
const token = async (sub, role) => (await authority('/__test/token', { sub, role })).token;
const hook = (page, fn, ...args) => page.evaluate(([f, a]) => window.__twin3dE2E[f](...a), [fn, args]);

async function ready3d(page, view) {
  const ok = await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 60_000 }).then(() => true, () => false);
  if (!ok) return false;
  if (view) await hook(page, 'jumpTo', view).catch(() => {});
  await page.waitForFunction(() => { const s = window.__twin3dE2E.stats(); return s.ready && s.settled && s.drawn > 0 && s.mapLoaded; }, null, { timeout: 90_000 }).catch(() => {});
  return true;
}

const VIEWS = [
  ['workspace', () => '/?view=3d', FIXTURE_VIEW],
  ['workspace-root', () => '/', FIXTURE_VIEW],
  ['building', () => `/?view=3d&ref=${encodeURIComponent(M.wsp_id)}`, { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 }],
  ['identity', () => '/?view=identity', null],
  ['identity-asset', () => `/?view=identity&wsp=${encodeURIComponent(Object.values(state.assets || {})[0] || M.wsp_id)}`, null],
  ['identity-unknown-proposal', () => '/?view=identity&proposal=00000000-0000-4000-8000-000000000000', null],
];
const ROLES = [['signedout', null], ['user', 'user'], ['owner', 'agent'], ['staff', 'staff'], ['admin', 'admin']];
const VPS = (process.env.SWEEP_VIEWPORTS ? process.env.SWEEP_VIEWPORTS.split(',') : Object.keys(S.VIEWPORTS));

test.describe.configure({ mode: 'serial' });

test('twin sweep: every view × role × viewport', async ({ browser }) => {
  for (const [role, r] of ROLES) {
    for (const [label, url, camera] of VIEWS) {
      for (const vp of VPS) {
        if (role !== 'staff' && !['p393', 'd1280'].includes(vp)) continue;                           // the full matrix as staff
        if (role === 'signedout' && !['workspace', 'identity'].includes(label)) continue;             // the access gate is one screen
        const ctx = await browser.newContext({ ...S.VIEWPORTS[vp] });
        await ctx.addInitScript(S.P.installObservers);
        const page = await ctx.newPage();
        const log = S.listen(page, OWN);
        const id = `twin__${role}__${label}__${vp}`;
        const row = { id, app: 'twin', role, label, vp };
        try {
          const tok = r ? await token(`sweep-${role}-0001`, r) : null;
          const target = tok ? `${url()}${url().includes('?') ? '&' : '?'}wt=${encodeURIComponent(tok)}` : url();
          row.route = url();
          const t0 = Date.now();
          await page.goto(target, { waitUntil: 'domcontentloaded' });
          if (tok && (label.startsWith('workspace') || label === 'building')) row.hooks = await ready3d(page, camera);
          if (label === 'building' && tok) await page.getByTestId('condition-panel').waitFor({ timeout: 60_000 }).catch(() => { row.conditionPanel = 'not shown'; });
          await S.settle(page, 8000);
          row.settledMs = Date.now() - t0;
          row.finalUrl = page.url().replace(WEB, '');
          row.tokenInUrl = /wt=/.test(page.url());
          row.shot = await S.shot(page, id);
          Object.assign(row, await S.inPage(page, { phone: /^p/.test(vp), dock: '[data-none]', navbar: '[data-none]' }));
          if (['p393', 'd1280'].includes(vp)) { row.axe = await S.axe(page); row.fullShot = await S.shot(page, `${id}__full`, { full: true }); }
          row.loadRequests = log.requests.length;
          if (vp === 'd1280' && role === 'staff') {
            const from = Date.now();
            await page.waitForTimeout(20_000);
            const during = log.requests.filter((q) => q.t >= from);
            const by = {};
            for (const q of during) by[`${q.m} ${q.p}`] = (by[`${q.m} ${q.p}`] || 0) + 1;
            row.idle20s = { total: during.length, by: Object.fromEntries(Object.entries(by).sort((a, b) => b[1] - a[1]).slice(0, 12)) };
          }
        } catch (err) { row.harnessError = String(err).slice(0, 300); }
        row.console = Array.from(new Set(log.console)).slice(0, 12);
        row.pageErrors = Array.from(new Set(log.pageErrors)).slice(0, 8);
        row.failed = Array.from(new Set(log.failed)).slice(0, 10);
        row.bad = Array.from(new Set(log.bad)).slice(0, 14);
        row.external = log.external;
        S.record('twin-visits.jsonl', row);
        await ctx.close();
      }
    }
  }
});

test('twin sweep: the ?wt= token — address bar, history, storage, referrer, performance entries, reload, Back', async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const tok = await token('sweep-token-0001', 'staff');
  const carried = [];
  page.on('request', (r) => {
    const hd = r.headers();
    if (r.url().includes(tok) && !r.isNavigationRequest()) carried.push(`url ${r.method()} ${new URL(r.url()).pathname}`);
    if ((hd.referer || '').includes('wt=') || (hd.referer || '').includes(tok)) carried.push(`referer ${r.method()} ${new URL(r.url()).host}${new URL(r.url()).pathname}`);
  });
  // the form the application now mints (F-20): the token in the fragment; `?wt=` is still read (the other tests here)
  const nav = await page.goto(`/?view=identity#wt=${encodeURIComponent(tok)}`);
  await S.settle(page);
  const row = { probe: 'wt-token' };
  row.responseHeaders = Object.fromEntries(Object.entries(nav.headers()).filter(([k]) => /content-security|frame|referrer|cache-control|strict-transport|content-type-options|permissions-policy|cross-origin/.test(k)));
  row.urlAfterLoad = page.url().replace(WEB, '');
  row.inPage = await page.evaluate((t) => ({
    historyLength: history.length,
    navigationEntryHasToken: performance.getEntriesByType('navigation').some((e) => e.name.includes('wt=') || e.name.includes(t)),
    resourceEntriesWithToken: performance.getEntriesByType('resource').filter((e) => e.name.includes(t)).length,
    referrerPolicyMeta: document.querySelector('meta[name=referrer]')?.content || null,
    cspMeta: document.querySelector('meta[http-equiv="Content-Security-Policy"]')?.content || null,
    localStorage: Object.keys(localStorage).map((k) => `${k}${(localStorage.getItem(k) || '').includes(t) ? ' (HOLDS THE TOKEN)' : ''}`),
    sessionStorage: Object.keys(sessionStorage).map((k) => `${k}${(sessionStorage.getItem(k) || '').includes(t) ? ' (HOLDS THE TOKEN)' : ''}`),
    documentReferrer: document.referrer,
  }), tok);
  row.requestsCarryingTokenOutsideAuthorizationHeader = Array.from(new Set(carried));
  // an outbound link / a navigation away: what Referer does the next origin get?
  const outbound = [];
  page.on('request', (r) => { if (r.isNavigationRequest() && !r.url().startsWith(WEB)) outbound.push({ to: r.url().slice(0, 80), referer: r.headers().referer || null }); });
  await page.evaluate((u) => { const a = document.createElement('a'); a.href = `${u}/login`; a.textContent = 'x'; a.id = 'sweep-out'; document.body.appendChild(a); }, state.authority_url);
  await page.click('#sweep-out').catch(() => {});
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  row.outboundNavigation = outbound;
  await page.goBack().catch(() => {});
  await S.settle(page);
  row.afterBack = { url: page.url().replace(WEB, ''), tokenInUrl: /wt=/.test(page.url()), workbench: await page.getByTestId('identity-workbench').isVisible().catch(() => false),
    text: (await page.evaluate(() => document.body.innerText.slice(0, 200))) };
  row.shotAfterBack = await S.shot(page, 'twin__wt__after-back');
  // a reload: the token lived in memory only — what does a signed-in person see?
  await page.goto(`/?view=3d#wt=${encodeURIComponent(tok)}`);
  await S.settle(page);
  await page.reload();
  await S.settle(page);
  row.afterReload = { url: page.url().slice(0, 120), workbench: await page.getByTestId('identity-workbench').isVisible().catch(() => false),
    text: (await page.evaluate(() => document.body.innerText.slice(0, 200))) };
  row.shotAfterReload = await S.shot(page, 'twin__wt__after-reload');
  // can the client be framed by another origin?
  const framer = await ctx.newPage();
  await framer.setContent(`<iframe id=f src="${WEB}/?view=identity" width=800 height=600></iframe>`, { waitUntil: 'commit' });
  await framer.waitForTimeout(3000);
  const innerFrame = framer.frames().find((f) => f.url().startsWith(WEB));
  row.framedByForeignOrigin = innerFrame ? { loaded: true, text: await innerFrame.evaluate(() => document.body.innerText.slice(0, 120)).catch(() => 'unreadable') } : { loaded: false };
  row.frameCount = framer.frames().length;
  row.frameUrl = framer.frames().map((f) => f.url().slice(0, 60));
  await S.shot(framer, 'twin__framed-by-foreign-origin');
  S.record('twin-security.jsonl', row);
  await ctx.close();
});

test('twin sweep: script payloads in what another person sees (owner statement, URL parameters)', async ({ browser }) => {
  const row = { probe: 'xss' };
  const OWNER = 'weespas-owner-e2e-0001';
  const tok = await token(OWNER, 'agent');
  const api = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${tok}` } });
  const att = (await authority('/__test/ownership-attestation', { sub: OWNER, wsp: M.wsp_id })).attestation;
  const sub = await api.post(`/v1/assets/${encodeURIComponent(M.wsp_id)}/condition/submissions`, {
    headers: { 'X-Weespas-Ownership-Attestation': att },
    data: { idempotency_key: `sweep-xss-${Date.now()}`, basis: 'document', statement: `statement ${PAYLOAD}`,
      assertions: [{ attribute: 'construction_year', value: 1998, unit: 'year' }] } });
  row.submission = { status: sub.status(), body: (await sub.text()).slice(0, 300) };
  await api.dispose();
  for (const [who, role] of [['staff', 'staff'], ['owner', 'agent']]) {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await ctx.newPage();
    const dialogs = [];
    page.on('dialog', (d) => { dialogs.push(d.message()); d.dismiss().catch(() => {}); });
    const t = who === 'owner' ? tok : await token('sweep-xss-staff', role);
    await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(t)}`);
    await ready3d(page, { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 });
    await page.getByTestId('condition-panel').waitFor({ timeout: 60_000 }).catch(() => {});
    // open everything that can be opened in the inspector
    for (const id of ['condition-owner-load', 'inspections-load', 'history-state-load', 'professional-load', 'review-load']) {
      const b = page.getByTestId(id).first();
      if (await b.isVisible().catch(() => false)) { await b.click().catch(() => {}); await page.waitForTimeout(600); }
    }
    await page.waitForTimeout(1500);
    row[who] = { xss: await page.evaluate(() => window.__xss || 0), dialogs,
      payloadShownAsText: await page.evaluate(() => document.body.innerText.includes('onerror=')),
      injectedElements: await page.evaluate(() => document.querySelectorAll('img[src="x"], svg[onload], a[href^="javascript:"]').length) };
    row[`${who}Shot`] = await S.shot(page, `twin__xss__${who}`, { full: true });
    await ctx.close();
  }
  // reflected: parameters the client reads
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const t = await token('sweep-xss-staff', 'staff');
  row.reflected = {};
  for (const [name, q] of [['ref', `/?view=3d&ref=${encodeURIComponent(PAYLOAD)}`], ['wsp', `/?view=identity&wsp=${encodeURIComponent(PAYLOAD)}`],
    ['proposal', `/?view=identity&proposal=${encodeURIComponent(PAYLOAD)}`], ['view', `/?view=${encodeURIComponent(PAYLOAD)}`],
    ['return', `/?view=3d&return=${encodeURIComponent('//evil.example/x')}`], ['return-js', `/?view=3d&return=${encodeURIComponent('javascript:alert(1)')}`],
    ['aoi', `/?aoi=${encodeURIComponent(PAYLOAD)}&building=1`]]) {
    await page.goto(`${q}&wt=${encodeURIComponent(t)}`);
    await S.settle(page, 6000);
    row.reflected[name] = { xss: await page.evaluate(() => window.__xss || 0), injected: await page.evaluate(() => document.querySelectorAll('img[src="x"], svg[onload], a[href^="javascript:"]').length),
      hostileLinks: await page.evaluate(() => Array.from(document.querySelectorAll('a[href]')).map((a) => a.href).filter((x) => /evil\.example|^javascript:/.test(x)).slice(0, 4)) };
  }
  await S.shot(page, 'twin__xss__reflected-last');
  S.record('twin-security.jsonl', row);
  await ctx.close();
});

test('twin sweep: a failing and a slow twin API — what the workspace shows, and whether it recovers without a reload', async ({ browser }) => {
  const row = { probe: 'failing-api' };
  const tok = await token('sweep-fail-0001', 'staff');
  for (const [name, status] of [['500', 500], ['503', 503], ['abort', 0]]) {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await ctx.newPage();
    const log = S.listen(page, OWN);
    let failing = true;
    let hits = 0;
    await ctx.route(/\/twin-api\//, (r) => {          // the twin API only: the session authority keeps answering
      if (!failing) return r.continue();
      hits += 1;
      return status ? r.fulfill({ status, contentType: 'application/json', body: '{"detail":"sweep: injected failure"}' }) : r.abort('connectionfailed');
    });
    await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
    await page.waitForTimeout(15_000);
    const hitsAt15 = hits;
    const shown = await page.evaluate(() => ({ text: document.body.innerText.slice(0, 600), alerts: Array.from(document.querySelectorAll('[role=alert],[role=status]')).map((e) => e.textContent.trim().slice(0, 120)).filter(Boolean).slice(0, 6),
      retryButtons: Array.from(document.querySelectorAll('button')).map((b) => b.textContent.trim()).filter((x) => /retry|try again|reload/i.test(x)).slice(0, 5) }));
    const shotFile = await S.shot(page, `twin__failing-api__${name}`);
    failing = false;                                                // the API is back
    await page.waitForTimeout(12_000);
    const recovered = await page.evaluate(() => !!window.__twin3dE2E && (() => { try { const s = window.__twin3dE2E.stats(); return { ready: s.ready, drawn: s.drawn, failed: s.failed }; } catch { return null; } })());
    const retry = page.getByRole('button', { name: /retry|try again/i }).first();
    let afterRetry = null;
    if (await retry.isVisible().catch(() => false)) { await retry.click().catch(() => {}); await page.waitForTimeout(6000); afterRetry = await page.evaluate(() => { try { const s = window.__twin3dE2E.stats(); return { ready: s.ready, drawn: s.drawn, failed: s.failed }; } catch { return null; } }); }
    row[name] = { requestsWhileFailing15s: hitsAt15, shown, shot: shotFile, recoveredWithoutAction: recovered, afterRetry,
      panelAfter: await page.getByTestId('condition-panel').isVisible().catch(() => false), pageErrors: log.pageErrors.slice(0, 5), console: Array.from(new Set(log.console)).slice(0, 8) };
    await S.shot(page, `twin__failing-api__${name}__after`);
    await ctx.close();
  }
  // slow network (emulated 3G through CDP): time to the first usable 3D frame
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 400, downloadThroughput: (400 * 1024) / 8, uploadThroughput: (400 * 1024) / 8 });
  const t0 = Date.now();
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`, { waitUntil: 'domcontentloaded' }).catch(() => {});
  await page.waitForTimeout(2500);
  row.slow3g = { at2_5s: await page.evaluate(() => ({ text: document.body.innerText.slice(0, 200), busy: document.querySelectorAll('[aria-busy=true],[class*=skeleton],[class*=spinner]').length })),
    shot: await S.shot(page, 'twin__slow3g__2.5s') };
  const usable = await page.waitForFunction(() => window.__twin3dE2E && window.__twin3dE2E.stats().usableAt !== null, null, { timeout: 180_000 }).then(() => Date.now() - t0, () => null);
  row.slow3g.usableMs = usable;
  S.record('twin-states.jsonl', row);
  await ctx.close();
});

test('twin sweep: performance — bundle, load, frame times while panning, memory over 50 view switches and 5 minutes', async ({ browser }) => {
  const row = { probe: 'perf', web: state.web_build || 'vite dev server (not a production bundle)' };
  const tok = await token('sweep-perf-0001', 'staff');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await ctx.addInitScript(S.P.installObservers);
  const page = await ctx.newPage();
  const net = S.P.recordNetwork(page);
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Performance.enable');
  await cdp.send('Profiler.enable');
  await cdp.send('Profiler.startPreciseCoverage', { callCount: false, detailed: true });
  await cdp.send('DOM.enable'); await cdp.send('CSS.enable'); await cdp.send('CSS.startRuleUsageTracking');
  const metrics = async () => {
    await cdp.send('HeapProfiler.collectGarbage').catch(() => {});
    const m = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((x) => [x.name, x.value]));
    return { heapMB: Math.round(m.JSHeapUsedSize / 1e5) / 10, nodes: m.Nodes, listeners: m.JSEventListeners, documents: m.Documents };
  };
  const t0 = Date.now();
  await page.goto(`/?view=3d&wt=${encodeURIComponent(tok)}`);
  await ready3d(page, FIXTURE_VIEW);
  row.usableMs = Date.now() - t0;
  await S.settle(page);
  await net.settle();
  row.network = S.P.summarise(net.log);
  row.largest = net.log.slice().sort((a, b) => b.bytes - a.bytes).slice(0, 8).map((r) => `${r.kind} ${r.path.slice(-60)} ${Math.round(r.bytes / 1024)} KiB`);
  row.vitals = await page.evaluate(() => ({ lcp: Math.round(window.__perf.lcp), lcpElement: window.__perf.lcpElement, cls: Math.round(window.__perf.cls * 1000) / 1000, longTasks: window.__perf.longTasks, blocking: Math.round(window.__perf.blocking),
    usableMark: (performance.getEntriesByName('twin:3d-usable')[0] || {}).startTime || null }));
  // unused JS / CSS at the moment the view is usable
  const cov = await cdp.send('Profiler.takePreciseCoverage');
  let total = 0; let used = 0;
  for (const s of cov.result) {
    if (!s.url.startsWith(WEB)) continue;
    const len = Math.max(0, ...s.functions.flatMap((f) => f.ranges.map((r) => r.endOffset)));
    const mark = new Uint8Array(len);
    for (const f of s.functions) for (const r of f.ranges) { if (r.count > 0) mark.fill(1, r.startOffset, r.endOffset); }
    for (const f of s.functions) for (const r of f.ranges) { if (r.count === 0) mark.fill(0, r.startOffset, r.endOffset); }
    total += len; used += mark.reduce((n, x) => n + x, 0);
  }
  row.jsCoverage = { totalKB: Math.round(total / 1024), usedKB: Math.round(used / 1024), unusedPct: total ? Math.round((1 - used / total) * 100) : null };
  const css = await cdp.send('CSS.stopRuleUsageTracking');
  row.cssRules = { tracked: css.ruleUsage.length, used: css.ruleUsage.filter((r) => r.used).length };

  // frame times while the camera pans (mouse drag on the map) for 8 s
  const box = await page.getByTestId('twin3d-map').boundingBox().catch(() => null);
  if (box) {
    await page.evaluate(() => { window.__frames = []; let last = performance.now(); const tick = (now) => { window.__frames.push(now - last); last = now; if (window.__frames.length < 5000) requestAnimationFrame(tick); }; requestAnimationFrame(tick); });
    const cx = box.x + box.width / 2; const cy = box.y + box.height / 2;
    const end = Date.now() + 8000;
    await page.mouse.move(cx, cy); await page.mouse.down();
    let k = 0;
    while (Date.now() < end) { k += 1; await page.mouse.move(cx + Math.sin(k / 9) * 220, cy + Math.cos(k / 13) * 140, { steps: 2 }); }
    await page.mouse.up();
    row.panFrames = await page.evaluate(() => { const f = window.__frames.slice(1).sort((a, b) => a - b); const q = (p) => Math.round(f[Math.floor(f.length * p)] * 10) / 10;
      return { frames: f.length, p50: q(0.5), p95: q(0.95), p99: q(0.99), worst: Math.round(f[f.length - 1]), over33msPct: Math.round(f.filter((x) => x > 33).length / f.length * 1000) / 10, over100ms: f.filter((x) => x > 100).length }; });
    row.renderer = await page.evaluate(() => { const c = document.createElement('canvas').getContext('webgl2'); const e = c && c.getExtension('WEBGL_debug_renderer_info'); return e ? c.getParameter(e.UNMASKED_RENDERER_WEBGL) : null; });
  }

  // 50 switches between the two views (in place — the client has no router)
  const before = await metrics();
  const samples = [before];
  for (let i = 0; i < 50; i += 1) {
    await page.goto(i % 2 ? `/?view=3d` : `/?view=identity`, { waitUntil: 'commit' }).catch(() => {});
    // an in-page switch where the client offers one (the token lives in memory: a document navigation would lose it)
    if (i === 0) row.documentNavigationKeepsSession = await page.getByTestId('identity-workbench').isVisible({ timeout: 5000 }).catch(() => false);
    if (i % 10 === 9) samples.push(await metrics());
  }
  row.memory50DocumentNavigations = samples;
  // in-place switching: the workbench's own control and the browser's Back / Forward
  await page.goto(`/?view=identity&wt=${encodeURIComponent(tok)}`);
  await page.getByTestId('identity-workbench').waitFor({ timeout: 30_000 }).catch(() => {});
  const inPlace = [await metrics()];
  for (let i = 0; i < 25; i += 1) {
    const open3d = page.getByTestId('open-3d-view');
    if (!(await open3d.isVisible().catch(() => false))) break;
    await open3d.click();
    await page.getByTestId('twin3d-view').waitFor({ timeout: 30_000 }).catch(() => {});
    await page.goBack();
    await page.getByTestId('identity-workbench').waitFor({ timeout: 30_000 }).catch(() => {});
    if (i % 5 === 4) inPlace.push(await metrics());
  }
  row.memoryInPlaceSwitches = inPlace;

  // 5 minutes on the 3D view: a pan every 10 s, heap / nodes / listeners every 30 s
  await page.getByTestId('open-3d-view').click().catch(() => {});
  await ready3d(page, FIXTURE_VIEW);
  const long = [{ t: 0, ...(await metrics()) }];
  const start = Date.now();
  const minutes = Number(process.env.SWEEP_SOAK_MIN || 5);
  while (Date.now() - start < minutes * 60_000) {
    for (let s = 0; s < 3; s += 1) {
      const j = (Date.now() - start) / 1000;
      await hook(page, 'jumpTo', { ...FIXTURE_VIEW, bearing: -15 + (j % 60), zoom: 15.2 + ((j / 10) % 3) * 0.4 }).catch(() => {});
      await page.waitForTimeout(10_000);
    }
    long.push({ t: Math.round((Date.now() - start) / 1000), ...(await metrics()) });
  }
  row.memory5min = long;
  S.record('twin-perf.jsonl', row);
  await ctx.close();
});

test('twin sweep: keyboard — focus order, visible focus, dialogs and Escape in the identity workbench and the inspector', async ({ browser }) => {
  const row = { probe: 'keyboard' };
  const tok = await token('sweep-kbd-0001', 'staff');
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await ctx.newPage();
  const walk = async (n) => {
    const stops = [];
    for (let i = 0; i < n; i += 1) {
      await page.keyboard.press('Tab');
      stops.push(await page.evaluate(() => {
        const el = document.activeElement;
        if (!el || el === document.body) return { el: 'body' };
        const cs = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || (cs.boxShadow && cs.boxShadow !== 'none');
        return { el: `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}`, name: (el.getAttribute('aria-label') || el.textContent || el.getAttribute('placeholder') || '').trim().slice(0, 30),
          focusRing: !!ring, onScreen: r.bottom > 0 && r.top < innerHeight && r.width > 0, x: Math.round(r.left), y: Math.round(r.top) };
      }));
    }
    return stops;
  };
  await page.goto(`/?view=identity&wt=${encodeURIComponent(tok)}`);
  await page.getByTestId('identity-workbench').waitFor({ timeout: 30_000 }).catch(() => {});
  await S.settle(page);
  const stops = await walk(40);
  row.identity = { stops: stops.length, noFocusRing: stops.filter((s) => s.el !== 'body' && !s.focusRing).map((s) => `${s.el} "${s.name}"`).slice(0, 12),
    offScreen: stops.filter((s) => s.el !== 'body' && !s.onScreen).map((s) => `${s.el} "${s.name}"`).slice(0, 8), order: stops.slice(0, 25).map((s) => `${s.el}:${s.name}`) };
  await S.shot(page, 'twin__keyboard__identity-focus');
  await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
  await ready3d(page, { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 });
  await page.getByTestId('condition-panel').waitFor({ timeout: 60_000 }).catch(() => {});
  const stops3 = await walk(60);
  row.workspace = { stops: stops3.length, noFocusRing: stops3.filter((s) => s.el !== 'body' && !s.focusRing).map((s) => `${s.el} "${s.name}"`).slice(0, 12),
    offScreen: stops3.filter((s) => s.el !== 'body' && !s.onScreen).map((s) => `${s.el} "${s.name}"`).slice(0, 8), order: stops3.slice(0, 30).map((s) => `${s.el}:${s.name}`),
    reachesInspector: stops3.some((s) => /condition|inspection|history|bim/.test(s.el)), canvasStops: stops3.filter((s) => /canvas/.test(s.el)).length };
  row.dialogs = await page.evaluate(() => Array.from(document.querySelectorAll('[role=dialog],[aria-modal]')).map((d) => ({ label: d.getAttribute('aria-label') || d.getAttribute('aria-labelledby'), modal: d.getAttribute('aria-modal') })));
  await S.shot(page, 'twin__keyboard__workspace-focus');
  S.record('twin-states.jsonl', row);
  await ctx.close();
});
