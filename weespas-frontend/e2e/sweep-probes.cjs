// Probes of the UX sweep (*.sweep.cjs): what ONE visit of one route records. Nothing here asserts — the sweep is an
// investigation instrument; every observation is written as a JSON line and judged in the report.
// Shared by the Weespas sweep and (required by path) the Twin sweep.
const fs = require('fs');
const path = require('path');
const P = require('./perf-helpers.cjs');

const OUT = process.env.SWEEP_OUT
  || path.join(process.env.E2E_OUTPUT_DIR || path.join(require('os').tmpdir(), 'sweep-results'), 'sweep');
fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });

const VIEWPORTS = {
  p360: { viewport: { width: 360, height: 740 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
  p393: { viewport: { width: 393, height: 851 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
  t820: { viewport: { width: 820, height: 1180 }, deviceScaleFactor: 1, isMobile: true, hasTouch: true },
  d1280: { viewport: { width: 1280, height: 800 } },
  d1920: { viewport: { width: 1920, height: 1080 } },
};
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');

function record(file, row) {
  fs.appendFileSync(path.join(OUT, file), `${JSON.stringify(row)}\n`);
}
const slug = (s) => String(s).replace(/[^a-zA-Z0-9@._-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 90) || 'root';

/** Listeners that collect what the page says and asks for. External hosts are recorded by host (nothing leaves the
 *  namespace: a request to a public host FAILS here — that failure is itself the evidence of the dependency). */
function listen(page, ownOrigins = []) {
  const log = { console: [], pageErrors: [], failed: [], bad: [], external: {}, requests: [] };
  const own = (url) => ownOrigins.some((o) => url.startsWith(o));
  page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) log.console.push(`${m.type()}: ${m.text().slice(0, 300)}`); });
  page.on('pageerror', (e) => log.pageErrors.push(String(e).slice(0, 400)));
  page.on('requestfailed', (r) => {
    const u = r.url();
    if (u.startsWith('data:') || u.startsWith('blob:')) return;
    if (!own(u)) { const host = new URL(u).host; log.external[host] = (log.external[host] || 0) + 1; return; }
    log.failed.push(`${r.method()} ${new URL(u).pathname} ${r.failure()?.errorText}`);
  });
  page.on('request', (r) => {
    const u = r.url();
    if (u.startsWith('data:') || u.startsWith('blob:')) return;
    let parsed; try { parsed = new URL(u); } catch { return; }
    if (!own(u)) { log.external[parsed.host] = log.external[parsed.host] || 0; return; }
    log.requests.push({ t: Date.now(), m: r.method(), p: parsed.pathname, q: parsed.search.slice(0, 80), type: r.resourceType() });
  });
  page.on('response', (res) => {
    const u = res.url();
    if (!own(u) || res.status() < 400) return;
    log.bad.push(`${res.request().method()} ${new URL(u).pathname} ${res.status()}`);
  });
  return log;
}

/** Everything measured in the page after it settled. `dock` / `navbar` are selectors of the fixed bars. */
async function inPage(page, { phone, logoSelectors = [], dock = 'nav.bottom-nav', navbar = 'nav.navbar' } = {}) {
  return page.evaluate(async ({ phone, logoSelectors, dock, navbar }) => {
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    const name = (el) => `${el.tagName.toLowerCase()}${el.dataset && el.dataset.testid ? `[${el.dataset.testid}]` : ''}${el.id ? `#${el.id}` : ''}${typeof el.className === 'string' && el.className ? `.${el.className.trim().split(/\s+/).slice(0, 2).join('.')}` : ''}`;
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) return false;
      const cs = getComputedStyle(el);
      return cs.visibility !== 'hidden' && cs.display !== 'none' && Number(cs.opacity) > 0.05;
    };
    const first = (ff) => ff.split(',')[0].trim().replace(/^["']|["']$/g, '');
    const out = {};

    // ---- typography: headings' families; who else wears the logo face; which web fonts are really loaded ----
    const isLogo = (el) => logoSelectors.some((s) => el.matches(s) || el.closest(s));
    const headings = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6')).filter(visible);
    const fam = {};
    for (const hEl of headings) { const f = first(getComputedStyle(hEl).fontFamily); fam[f] = (fam[f] || 0) + 1; }
    out.headingFamilies = fam;
    out.headingsInLogoFace = headings.filter((hEl) => /plus jakarta/i.test(first(getComputedStyle(hEl).fontFamily))).map((hEl) => `${name(hEl)} "${(hEl.textContent || '').trim().slice(0, 24)}" ${isLogo(hEl) ? '(a wordmark)' : '(NOT a wordmark)'}`).slice(0, 6);
    out.headingOutline = headings.slice(0, 40).map((hEl) => `${hEl.tagName.toLowerCase()}:${(hEl.textContent || '').trim().slice(0, 40)}`);
    out.h1Count = headings.filter((x) => x.tagName === 'H1').length;
    const wearsLogoFace = [];
    const bodyFamilies = {};
    for (const el of document.querySelectorAll('body *')) {
      if (!visible(el)) continue;
      const hasText = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
      if (!hasText) continue;
      const f = first(getComputedStyle(el).fontFamily);
      bodyFamilies[f] = (bodyFamilies[f] || 0) + 1;
      if (/plus jakarta/i.test(f) && !isLogo(el) && wearsLogoFace.length < 12) wearsLogoFace.push(`${name(el)} "${(el.textContent || '').trim().slice(0, 30)}"`);
    }
    out.textFamilies = bodyFamilies;
    out.wearsLogoFace = wearsLogoFace;
    try { await Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 400))]); } catch { /* */ }
    out.fonts = {
      nunitoLoaded: Array.from(document.fonts).some((f) => /nunito/i.test(f.family) && f.status === 'loaded'),
      jakartaLoaded: Array.from(document.fonts).some((f) => /jakarta/i.test(f.family) && f.status === 'loaded'),
      declared: Array.from(new Set(Array.from(document.fonts).map((f) => `${f.family.replace(/["']/g, '')}:${f.status}`))).slice(0, 20),
    };

    // ---- layout: sideways overflow ----
    out.pageOverflow = document.documentElement.scrollWidth - vw;

    // ---- text cut with an ellipsis and no way to read it ----
    const trunc = [];
    for (const el of document.querySelectorAll('body *')) {
      if (!visible(el)) continue;
      const cs = getComputedStyle(el);
      const clamp = cs.webkitLineClamp && cs.webkitLineClamp !== 'none';
      const cutX = cs.textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth + 1;
      const cutY = clamp && el.scrollHeight > el.clientHeight + 1;
      if ((cutX || cutY) && !el.title && !el.getAttribute('aria-label') && !(el.closest('[title]'))) {
        if (trunc.length < 10) trunc.push(`${name(el)} "${(el.textContent || '').trim().slice(0, 50)}"`);
        out.truncatedNoTitle = (out.truncatedNoTitle || 0) + 1;
      }
    }
    out.truncatedSamples = trunc;

    // ---- interactive elements: small tap targets (phones), unnamed controls ----
    const interactive = Array.from(document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=tab], [role=link], [role=checkbox], [role=switch]')).filter(visible);
    out.interactive = interactive.length;
    if (phone) {
      const small = [];
      for (const el of interactive) {
        const r = el.getBoundingClientRect();
        // an inline link inside a sentence is exempt (WCAG 2.5.8 inline exception)
        if (el.tagName === 'A' && getComputedStyle(el).display === 'inline') continue;
        // a control whose label enlarges the target counts with its label
        let w = r.width; let hgt = r.height;
        const lab = el.closest('label') || (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`));
        if (lab) { const lr = lab.getBoundingClientRect(); w = Math.max(w, lr.width); hgt = Math.max(hgt, lr.height); }
        if (w < 44 || hgt < 44) small.push({ el: name(el), w: Math.round(w), h: Math.round(hgt), text: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 24) });
      }
      out.smallTargets = small.length;
      out.under24 = small.filter((s) => s.w < 24 || s.h < 24).length;
      small.sort((a, b) => Math.min(a.w, a.h) - Math.min(b.w, b.h));
      const seen = new Set();
      out.smallTargetSamples = small.filter((s) => { const k = s.el; if (seen.has(k)) return false; seen.add(k); return true; }).slice(0, 12);
    }

    // ---- images: alt, lazy, natural vs shown size, broken ----
    const imgs = Array.from(document.querySelectorAll('img')).filter(visible);
    out.images = { count: imgs.length,
      noAlt: imgs.filter((i) => !i.hasAttribute('alt')).length,
      broken: imgs.filter((i) => i.complete && i.naturalWidth === 0).map((i) => (i.getAttribute('src') || '').slice(0, 80)).slice(0, 6),
      eagerBelowFold: imgs.filter((i) => i.loading !== 'lazy' && i.getBoundingClientRect().top > vh * 1.5).length,
      noDimensions: imgs.filter((i) => !i.getAttribute('width') && !i.getAttribute('height') && getComputedStyle(i).aspectRatio === 'auto').length,
      oversized: imgs.filter((i) => i.naturalWidth > i.getBoundingClientRect().width * devicePixelRatio * 2 && i.naturalWidth > 400)
        .map((i) => `${(i.currentSrc || '').split('/').pop().slice(0, 40)} ${i.naturalWidth}→${Math.round(i.getBoundingClientRect().width)}`).slice(0, 5),
      noSrcset: imgs.filter((i) => !i.srcset && i.naturalWidth > 400).length };

    // ---- form controls: names, autocomplete, types ----
    const controls = Array.from(document.querySelectorAll('input:not([type=hidden]), select, textarea')).filter(visible);
    const accName = (el) => (el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') && (document.getElementById(el.getAttribute('aria-labelledby').split(' ')[0]) || {}).textContent)
      || (el.id && (document.querySelector(`label[for="${CSS.escape(el.id)}"]`) || {}).textContent) || (el.closest('label') || {}).textContent || el.title || '').trim();
    const want = (el) => { const hint = `${el.name} ${el.id} ${el.type} ${el.placeholder} ${accName(el)}`.toLowerCase();
      if (el.type === 'password') return 'current-password|new-password'; if (/e-?mail/.test(hint)) return 'email'; if (/phone|tel|mobile/.test(hint)) return 'tel';
      if (/otp|verification code|one.time/.test(hint)) return 'one-time-code'; if (/full name|your name|^name /.test(hint)) return 'name'; return null; };
    out.forms = { controls: controls.length,
      unnamed: controls.filter((c) => !accName(c)).map((c) => `${name(c)} type=${c.type} placeholder="${(c.placeholder || '').slice(0, 24)}"`).slice(0, 8),
      placeholderOnly: controls.filter((c) => !accName(c) && c.placeholder).length,
      missingAutocomplete: controls.filter((c) => want(c) && !c.getAttribute('autocomplete')).map((c) => `${name(c)} (${want(c)})`).slice(0, 8),
      requiredNoMarker: controls.filter((c) => (c.required || c.getAttribute('aria-required') === 'true') && !/\*|required/i.test(accName(c))).length,
      smallFont: controls.filter((c) => parseFloat(getComputedStyle(c).fontSize) < 16).length };

    // ---- landmarks ----
    out.landmarks = { main: document.querySelectorAll('main, [role=main]').length, nav: document.querySelectorAll('nav, [role=navigation]').length,
      header: document.querySelectorAll('header, [role=banner]').length, footer: document.querySelectorAll('footer, [role=contentinfo]').length,
      skipLink: !!document.querySelector('a[href^="#"]:first-of-type.skip-link, a.skip-link, a[href="#main"], a[href="#main-content"]'),
      liveRegions: document.querySelectorAll('[aria-live], [role=status], [role=alert]').length, lang: document.documentElement.lang || null };
    out.title = document.title;

    // ---- what the fixed bars cover: at the very end of the page, is anything interactive under the dock? ----
    const covered = async (bar, atBottom) => {
      const b = document.querySelector(bar);
      if (!b || !visible(b)) return null;
      window.scrollTo({ top: atBottom ? document.documentElement.scrollHeight : 0, behavior: 'instant' });   // the app scrolls smoothly: measure at rest
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      await new Promise((r) => setTimeout(r, 120));
      const br = b.getBoundingClientRect();
      const hits = [];
      for (const el of interactive) {
        if (b.contains(el)) continue;
        let fixed = false;
        for (let a = el; a && a !== document.body; a = a.parentElement) { const p = getComputedStyle(a).position; if (p === 'fixed' || p === 'sticky') { fixed = true; break; } }
        if (fixed) continue;
        const r = el.getBoundingClientRect();
        const cx = r.left + r.width / 2; const cy = r.top + r.height / 2;
        if (cx < 0 || cx > vw || cy < br.top || cy > br.bottom) continue;
        const top = document.elementFromPoint(cx, cy);
        if (top && b.contains(top) && hits.length < 6) hits.push(`${name(el)} "${(el.textContent || '').trim().slice(0, 24)}"`);
      }
      return hits;
    };
    out.underDock = await covered(dock, true);
    out.docHeight = document.documentElement.scrollHeight;
    out.underNavbar = await covered(navbar, false);
    window.scrollTo({ top: 0, behavior: 'instant' });

    // ---- states on screen ----
    const text = (document.body.innerText || '');
    out.textLength = text.length;
    out.errorTexts = Array.from(new Set((text.match(/[^\n]*(couldn.t|could not|failed|went wrong|try again|unavailable|not found|error)[^\n]*/gi) || []).map((s) => s.trim().slice(0, 100)))).slice(0, 6);
    out.devLabel = /development data/i.test(text);
    out.spinners = document.querySelectorAll('[class*="skeleton"], [class*="spinner"], [class*="loader"], [aria-busy="true"]').length;
    out.perf = window.__perf ? { lcp: Math.round(window.__perf.lcp), lcpElement: window.__perf.lcpElement, cls: Math.round(window.__perf.cls * 1000) / 1000,
      longTasks: window.__perf.longTasks, blocking: Math.round(window.__perf.blocking), shifts: window.__perf.shifts.slice(0, 6) } : null;
    out.xss = window.__xss || 0;
    // what the whole-application policy (report-only) would have refused on this page
    out.csp = (window.__csp || []).slice(0, 12);
    out.cspCount = (window.__csp || []).length;
    return out;
  }, { phone: !!phone, logoSelectors, dock, navbar });
}

/** axe-core over the page (WCAG 2 A / AA + best practices), reduced to what a report needs. */
async function axe(page, { include, rules } = {}) {
  let AxeBuilder;
  try { AxeBuilder = require('@axe-core/playwright').default; } catch { return { error: '@axe-core/playwright not installed' }; }
  try {
    let b = rules ? new AxeBuilder({ page }).withRules(rules) : new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice']);
    if (include) b = b.include(include);
    const res = await b.analyze();
    return { violations: res.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length, help: v.help,
      targets: v.nodes.slice(0, 4).map((n) => `${String(n.target[0]).slice(0, 90)}${n.any && n.any[0] && n.any[0].data && n.any[0].data.contrastRatio ? ` (${n.any[0].data.contrastRatio}:1 fg ${n.any[0].data.fgColor} bg ${n.any[0].data.bgColor})` : ''}`) })) };
  } catch (err) { return { error: String(err).slice(0, 200) }; }
}

async function shot(page, name, { full = false } = {}) {
  const file = path.join(OUT, 'shots', `${slug(name)}.png`);
  try { await page.screenshot({ path: file, fullPage: full, animations: 'disabled', timeout: 20_000 }); } catch { return null; }
  return file;
}

/** Wait for the page to settle: network idle (bounded) and no route loader. */
async function settle(page, ms = 9000) {
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  await page.waitForLoadState('networkidle', { timeout: ms }).catch(() => {});
  await page.waitForTimeout(500);
}

/** Installed before any page script: every `securitypolicyviolation` the document raises (enforced or report-only). */
function installCspRecorder() {
  window.__csp = [];
  document.addEventListener('securitypolicyviolation', (e) => {
    const row = `${e.disposition} ${e.effectiveDirective} ${String(e.blockedURI).slice(0, 90)}${e.sourceFile ? ` @ ${String(e.sourceFile).split('/').pop()}:${e.lineNumber}` : ''}`;
    if (!window.__csp.includes(row)) window.__csp.push(row);
  });
}

module.exports = { installCspRecorder, OUT, VIEWPORTS, TILE, record, slug, listen, inPage, axe, shot, settle, P };
