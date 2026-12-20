// Measurement helpers for the layout / performance audit (perf-audit.e2e.cjs) — a real browser on the built app
// and the real services. Nothing here asserts a budget: the numbers are recorded as they are, per run, so a report
// can show before / after. The host is shared, so every figure is a median of several cold loads.
const zlib = require('zlib');

/** Installed before any page script: LCP, CLS, long tasks and the slowest interaction (Event Timing). */
function installObservers() {
  window.__perf = { lcp: 0, cls: 0, longTasks: 0, blocking: 0, slowestEvent: 0, shifts: [] };
  const label = (n) => (n && n.nodeType === 1 ? `${n.tagName.toLowerCase()}${n.dataset && n.dataset.testid ? `[${n.dataset.testid}]` : ''}${typeof n.className === 'string' && n.className ? `.${n.className.trim().split(/\s+/)[0]}` : ''}` : 'text');
  const watch = (type, fn, extra = {}) => {
    try { new PerformanceObserver((list) => list.getEntries().forEach(fn)).observe({ type, buffered: true, ...extra }); } catch { /* unsupported */ }
  };
  watch('largest-contentful-paint', (e) => { window.__perf.lcp = e.startTime; window.__perf.lcpElement = `${label(e.element)} ${Math.round(e.size)}px²`; });
  watch('layout-shift', (e) => {
    if (e.hadRecentInput) return;
    window.__perf.cls += e.value;
    // which boxes moved, and by how much — so a report can name the cause
    window.__perf.shifts.push({ at: Math.round(e.startTime), value: Math.round(e.value * 1000) / 1000,
      moved: (e.sources || []).slice(0, 4).map((s) => `${label(s.node)} ${Math.round(s.previousRect.y)}→${Math.round(s.currentRect.y)}`) });
  });
  watch('longtask', (e) => { window.__perf.longTasks += 1; window.__perf.blocking += Math.max(0, e.duration - 50); });
  watch('event', (e) => { if (e.duration > window.__perf.slowestEvent) window.__perf.slowestEvent = e.duration; }, { durationThreshold: 16 });
}

const kindOf = (url, type) => {
  if (/\/api\/v1\//.test(url)) return 'api';
  if (type === 'script' || /\.js(\?|$)/.test(url)) return 'js';
  if (type === 'stylesheet' || /\.css(\?|$)/.test(url)) return 'css';
  if (type === 'font') return 'font';
  if (type === 'image' || type === 'media') return 'media';
  return 'other';
};

/** Every request the page makes: kind, path, status and the bytes that crossed the wire. */
function recordNetwork(page) {
  const log = [];
  const pending = [];
  page.on('requestfinished', (req) => {
    pending.push((async () => {
      const res = await req.response().catch(() => null);
      const sizes = await req.sizes().catch(() => null);
      const u = new URL(req.url());
      log.push({
        kind: kindOf(req.url(), req.resourceType()), method: req.method(), path: u.pathname, status: res ? res.status() : 0,
        bytes: sizes ? sizes.responseBodySize + sizes.responseHeadersSize : 0,
      });
    })());
  });
  return { log, settle: () => Promise.all(pending.splice(0)) };
}

function summarise(log) {
  const out = { requests: log.length, bytes: 0 };
  for (const kind of ['js', 'css', 'api', 'font', 'media', 'other']) {
    const rows = log.filter((r) => r.kind === kind);
    out[kind] = { requests: rows.length, bytes: rows.reduce((n, r) => n + r.bytes, 0) };
    out.bytes += out[kind].bytes;
  }
  return out;
}

/** performance.now() of the first frame in which `selector` is in the document. */
async function whenPresent(page, selector, timeout = 60_000) {
  const handle = await page.waitForFunction((s) => (document.querySelector(s) ? performance.now() : 0), selector, { polling: 'raf', timeout });
  return Math.round(await handle.jsonValue());
}

/** Frame pacing while the page is scrolled down and back for `ms`: the share of frames slower than 33 ms. */
async function scrollFrames(page, ms = 1600) {
  return page.evaluate((duration) => new Promise((resolve) => {
    const frames = [];
    let last = performance.now();
    const start = last;
    const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
    const tick = (now) => {
      frames.push(now - last);
      last = now;
      const t = (now - start) / duration;
      window.scrollTo(0, Math.round(max * (t < 0.5 ? t * 2 : (1 - t) * 2)));
      if (now - start < duration) requestAnimationFrame(tick);
      else {
        const sorted = frames.slice(1).sort((a, b) => a - b);
        resolve({
          frames: sorted.length,
          p50: Math.round(sorted[Math.floor(sorted.length * 0.5)] * 10) / 10,
          p95: Math.round(sorted[Math.floor(sorted.length * 0.95)] * 10) / 10,
          slowShare: Math.round((sorted.filter((f) => f > 33).length / Math.max(1, sorted.length)) * 1000) / 10,
        });
      }
    };
    requestAnimationFrame(tick);
  }), ms);
}

/** What lies outside the viewport sideways under `rootSelector`, and which boxes scroll sideways. */
async function layoutAudit(page, rootSelector) {
  return page.evaluate((root) => {
    const vw = document.documentElement.clientWidth;
    const name = (el) => `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}${typeof el.className === 'string' && el.className ? `.${el.className.trim().split(/\s+/).slice(0, 2).join('.')}` : ''}`;
    const out = { viewport: vw, pageOverflow: document.documentElement.scrollWidth - vw, cutOff: [], slidable: [] };
    const seen = new Set();
    for (const el of document.querySelectorAll(`${root} *`)) {
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      if (!r.width || !r.height || cs.visibility === 'hidden' || cs.display === 'none') continue;
      if (el.closest('.leaflet-container') && !el.classList.contains('leaflet-container')) continue;   // a map's tiles pan: by design
      if (/(auto|scroll)/.test(cs.overflowX) && el.scrollWidth > el.clientWidth + 1) {
        out.slidable.push({ el: name(el), content: el.scrollWidth, box: el.clientWidth, scrollbarHidden: cs.scrollbarWidth === 'none' });
      }
      if (r.right > vw + 1 || r.left < -1) {
        // inside a box that scrolls sideways → reachable by sliding; inside a clipping box → cut off for good
        let a = el.parentElement;
        let how = 'overflows the page';
        while (a && a !== document.body) {
          const s = getComputedStyle(a);
          if (/(auto|scroll)/.test(s.overflowX) && a.scrollWidth > a.clientWidth + 1) { how = 'in a slidable box'; break; }
          if (/(hidden|clip)/.test(s.overflowX) && a.getBoundingClientRect().right <= vw + 1) { how = 'clipped'; break; }
          a = a.parentElement;
        }
        if (how !== 'in a slidable box') {
          const key = `${name(el)}|${how}`;
          if (!seen.has(key)) { seen.add(key); out.cutOff.push({ el: name(el), left: Math.round(r.left), right: Math.round(r.right), how }); }
        }
      }
    }
    return out;
  }, rootSelector);
}

const median = (xs) => {
  const s = xs.filter((x) => typeof x === 'number').sort((a, b) => a - b);
  return s.length ? s[Math.floor(s.length / 2)] : null;
};

// ---- a real PNG, drawn here (no fixture binary): a simple floor plan ---------------------------------------------
function crc32(buf) {
  let c;
  let crc = 0xffffffff;
  for (let n = 0; n < buf.length; n += 1) {
    c = (crc ^ buf[n]) & 0xff;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    crc = (crc >>> 8) ^ c;
  }
  return (crc ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}
/** A 640 × 420 greyscale drawing: an outer wall and three rooms. */
function floorPlanPng(width = 640, height = 420) {
  const wall = (x, y) => x < 6 || y < 6 || x >= width - 6 || y >= height - 6
    || (Math.abs(x - Math.round(width * 0.55)) < 3 && y < height * 0.6)
    || (Math.abs(y - Math.round(height * 0.6)) < 3 && x > width * 0.25)
    || (Math.abs(x - Math.round(width * 0.25)) < 3 && y > height * 0.35);
  const raw = Buffer.alloc((width + 1) * height);
  for (let y = 0; y < height; y += 1) {
    raw[y * (width + 1)] = 0;                                   // filter: none
    for (let x = 0; x < width; x += 1) raw[y * (width + 1) + 1 + x] = wall(x, y) ? 30 : 245;
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; ihdr[9] = 0; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;   // 8-bit greyscale
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0)),
  ]);
}

module.exports = { installObservers, recordNetwork, summarise, whenPresent, scrollFrames, layoutAudit, median, floorPlanPng };
