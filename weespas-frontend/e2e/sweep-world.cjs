// The world the UX sweep (*.sweep.cjs) looks at — staged ONCE per stack run, only through the APIs the application
// itself uses (sign-up + code from the test outbox, businesses / shops / catalogue / publish / variants / offers /
// flash sales / boosts / posts / comments / baskets / checkout / fulfilment / invitations / follow / properties).
// Synthetic development data, labelled as such in every text. Cached beside the run's SMS outbox (the run's own
// temp directory): every sweep spec of one run sees the same world, and it dies with the stack.
//
// SWEEP_SCALE=smoke stages a small world (harness debugging); anything else the full one:
//   a shop with 60 published items (long names, no images, one item with 12 variants), 30 orders in mixed states,
//   a basket of 25 lines, 40 posts + 3 short videos, an Owner / Manager / Staff team, a property agent with listings,
//   an "empty" person with nothing, and a HOSTILE seller whose every user-controlled string is a script payload.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { expect } = require('@playwright/test');
const h = require('./helpers.cjs');
const {
  newPoint, commerceApi, makePerson, createBusiness, signInViaUi,
} = require('./shop-ops-helpers.cjs');

const SMOKE = process.env.SWEEP_SCALE === 'smoke';
const N = SMOKE
  ? { items: 8, orders: 4, basket: 3, posts: 6, variants: 3, listings: 2 }
  : { items: 60, orders: 30, basket: 25, posts: 40, variants: 12, listings: 8 };
const RUN_DIR = path.dirname(process.env.E2E_OUTBOX);
const WORLD_FILE = path.join(RUN_DIR, `sweep-world-${SMOKE ? 'smoke' : 'full'}.json`);
const CANARY = 'http://127.0.0.1:9/sweep-xss-canary';
const FIRE = "window.__xss=(window.__xss||0)+1";
const PAYLOADS = {
  img: `<img src=x onerror="${FIRE}">`,
  svg: `"><svg onload="${FIRE}"></svg>`,
  link: `<a href="javascript:${FIRE}">tap</a>`,
  script: `</h3></div><script>${FIRE}</script><b onmouseover="${FIRE}">x</b>`,
  attr: `" autofocus onfocus="${FIRE}" x="`,
  tpl: '{{constructor.constructor("window.__xss=1")()}}',
};
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** A call that must succeed; a 429 waits and tries again (the limits are the shipped ones). */
async function must(fn, status = 200, what = '') {
  for (let attempt = 0; ; attempt += 1) {
    const res = await fn();
    if (res.status() === 429 && attempt < 8) {
      const wait = Number(res.headers()['retry-after'] || 5);
      await sleep(Math.min(30, wait + 1) * 1000);
      continue;
    }
    expect(res.status(), `${what} ${res.url()} ${await res.text()}`).toBe(status);
    return res.json().catch(() => ({}));
  }
}

/** A call whose refusal is part of what the sweep records (never throws). */
async function attempt(fn) {
  try {
    const res = await fn();
    let body = null;
    try { body = await res.json(); } catch { /* no JSON */ }
    return { status: res.status(), body };
  } catch (err) { return { status: 0, error: String(err).slice(0, 200) }; }
}

const LONG_TITLES = [
  'Unga wa ngano wa Jogoo — pakiti ya kilo mbili, toleo la jumla kwa wauzaji wa rejareja wa Kiambu Road (development data)',
  'Supercalifragilisticexpialidocious-unbroken-product-name-without-any-space-to-wrap-on-a-phone-screen',
  'Sukuma wiki',
  'Mafuta ya kupikia 5 L',
  'Samsung Galaxy A15 128 GB / 6 GB RAM, dual SIM, blue-black, one-year shop warranty, charger and cover included',
];
const CATEGORIES = ['prepared-food', 'fresh-produce', 'meat-fish', 'bakery-goods', 'beverages', 'groceries',
  'electronics-phones', 'stationery-books', 'beauty-care', 'hardware-tools'];
const ALL_WEEK = { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) };

const slim = (p) => ({ name: p.name, email: p.email, password: p.password, local: p.local, phone: p.phone, token: p.token,
  id: p.id, commerce: p.commerce, uuid: p.uuid });

async function stage(log = () => {}) {
  if (fs.existsSync(WORLD_FILE)) return JSON.parse(fs.readFileSync(WORLD_FILE, 'utf8'));
  const t0 = Date.now();
  const W = { scale: SMOKE ? 'smoke' : 'full', n: N, people: {}, notes: [], seedRefusals: [] };
  const point = newPoint();
  W.point = point;
  W.emptyPoint = { lat: 2.5 + crypto.randomInt(0, 1000) / 1e4, lng: 38.2 };       // far from every shop of the run

  for (const tag of ['customer', 'customer2', 'owner', 'manager', 'staff', 'empty', 'hostile', 'rival', 'posterA', 'posterB']) {
    W.people[tag] = await makePerson(`sw-${tag}`);
  }
  log(`people ${Date.now() - t0} ms`);

  // ---- the big business: two branches; branch A carries the long catalogue ----
  const biz = await createBusiness(W.people.owner, 'Sweep Duka Kuu', 2, point);
  W.business = biz;
  const [A, B] = biz.shops;
  W.shopA = A; W.shopB = B;
  const o = await commerceApi(W.people.owner);
  for (const shop of biz.shops) {
    await must(() => o.patch(`shops/${shop.id}/settings`, { data: { delivery_offered: true, preparation_minutes: 20 } }));
    await must(() => o.put(`shops/${shop.id}/hours`, { data: ALL_WEEK }));
  }
  await must(() => o.patch(`shops/${A.id}/branch/profile`, { data: {
    description: 'Development data. Fresh food cooked every morning, groceries, phones and stationery — collection or delivery around the estate. A long description so that the storefront header has to wrap more than two lines on a phone.' } }));
  W.items = [];
  for (let i = 0; i < N.items; i += 1) {
    const title = i < LONG_TITLES.length ? LONG_TITLES[i] : `Bidhaa ${String(i + 1).padStart(2, '0')} (dev)`;
    const it = await must(() => o.post(`shops/${A.id}/catalogue/items`, { data: {
      title, description: 'Synthetic item (development data).', price_cents: 5000 + i * 350, stock_qty: 500,
      product_category: CATEGORIES[i % CATEGORIES.length] } }), 201, 'item');
    await must(() => o.post(`shops/${A.id}/catalogue/items/${it.id}/publish`, { data: {} }));
    W.items.push(String(it.id));
  }
  // one item with many variants
  const kanga = await must(() => o.post(`shops/${A.id}/catalogue/items`, { data: { title: 'Kanga ya pamba — rangi na saizi nyingi (dev)', price_cents: 120000 } }), 201);
  let withVariants;
  for (let v = 0; v < N.variants; v += 1) {
    withVariants = await must(() => o.post(`shops/${A.id}/catalogue/items/${kanga.id}/variants`, { data: {
      name: v === 3 ? 'Extra-extra-large / nyekundu na manjano' : `Saizi ${v + 1}`, price_cents: 120000 + v * 5000, stock_qty: v === 5 ? 0 : 20 } }), 201);
  }
  await must(() => o.post(`shops/${A.id}/catalogue/items/${kanga.id}/publish`, { data: {} }));
  W.variantItem = { id: String(kanga.id), variants: (withVariants?.variants || []).map((v) => String(v.id)) };
  // branch B: a handful
  W.itemsB = [];
  for (let i = 0; i < 4; i += 1) {
    const it = await must(() => o.post(`shops/${B.id}/catalogue/items`, { data: { title: `Tawi B bidhaa ${i + 1} (dev)`, price_cents: 9000 + i * 100, stock_qty: 30 } }), 201);
    await must(() => o.post(`shops/${B.id}/catalogue/items/${it.id}/publish`, { data: {} }));
    W.itemsB.push(String(it.id));
  }
  // an offer, flash deals, boosts (Trending) — each recorded if the service refuses it
  const offer = await attempt(() => o.post(`shops/${A.id}/offers`, { data: { name: 'Sweep ten percent (dev)', kind: 'percent', percent_off: 10,
    listing_id: W.items[6], ends_at: new Date(Date.now() + 86_400_000).toISOString() } }));
  if (offer.status !== 201) W.seedRefusals.push({ what: 'offer', ...offer });
  W.flash = [];
  for (const id of W.items.slice(10, SMOKE ? 12 : 18)) {
    const r = await attempt(() => o.post(`listings/${id}/flash-sale`, { data: { flash_price_cents: 1000, duration_seconds: 3600 } }));
    if (r.status === 200) W.flash.push(id); else W.seedRefusals.push({ what: 'flash', ...r });
  }
  for (const id of W.items.slice(0, 3)) {
    const r = await attempt(() => o.post('boosts', { data: { target_type: 'listing', target_id: id, tier: 'mtaa', duration_seconds: 7200 } }));
    if (r.status !== 201) W.seedRefusals.push({ what: 'boost', ...r });
  }
  const listed = await attempt(() => o.post('weesstock/me/listing', { data: { listed: true } }));
  W.weesstock = listed.status;
  if (listed.status !== 200) W.seedRefusals.push({ what: 'weesstock listing', ...listed });
  const supplier = await attempt(() => o.post(`businesses/${biz.id}/suppliers`, { data: { name: 'Sweep Supplier (dev)', phone: '0700 000 001' } }));
  if (supplier.status !== 201) W.seedRefusals.push({ what: 'supplier', ...supplier });
  log(`catalogue ${Date.now() - t0} ms`);

  // ---- the team ----
  const profile = (await must(() => o.get('permissions/catalogue'))).duty_profiles[0].key;
  W.dutyProfile = profile;
  const invM = await must(() => o.post(`businesses/${biz.id}/invitations`, { data: { invitee_user_uuid: W.people.manager.uuid, role: 'manager', shop_id: A.id } }), 201);
  const invS = await must(() => o.post(`businesses/${biz.id}/invitations`, { data: { invitee_user_uuid: W.people.staff.uuid, role: 'staff', duty_profile: profile, shop_id: A.id } }), 201)
    .catch(async () => must(() => o.post(`businesses/${biz.id}/invitations`, { data: { invitee_user_uuid: W.people.staff.uuid, role: 'staff', duty_profile: profile } }), 201));
  for (const [who, inv] of [['manager', invM], ['staff', invS]]) {
    const api = await commerceApi(W.people[who]);
    await must(() => api.post(`me/invitations/${inv.invitation_id}/accept`), 201);
    await api.dispose();
  }

  // ---- orders in mixed states (two customers), then the big basket ----
  W.orders = [];
  const states = ['pending', 'accepted', 'prepared', 'ready', 'collected', 'cancelled-by-customer', 'cancelled-by-shop'];
  for (let k = 0; k < N.orders; k += 1) {
    const who = k % 5 === 4 ? 'customer2' : 'customer';
    const c = await commerceApi(W.people[who]);
    const lines = 1 + (k % 3);
    for (let l = 0; l < lines; l += 1) {
      await must(() => c.put(`shops/${A.id}/basket/items`, { data: { listing_id: W.items[(k * 3 + l) % W.items.length], quantity: 1 + (l % 2) } }));
    }
    const order = await must(() => c.post(`shops/${A.id}/basket/checkout`, { data: { fulfilment_method: k % 4 === 3 ? 'delivery' : 'collection' }, headers: idem() }), 201, 'checkout');
    const target = states[k % states.length];
    const so = `shops/${A.id}/shop-orders/${order.id}`;
    let reached = 'pending';
    if (target === 'cancelled-by-customer') {
      const r = await attempt(() => c.post(`me/shop-orders/${order.id}/cancel`, { data: { reason: 'Changed my mind (dev)' } }));
      reached = r.status === 200 ? target : `pending (cancel ${r.status})`;
    } else if (target === 'cancelled-by-shop') {
      const r = await attempt(() => o.post(`${so}/cancel`, { data: { reason: 'Out of stock (dev)' } }));
      reached = r.status === 200 ? target : `pending (cancel ${r.status})`;
    } else {
      for (const to of ['accepted', 'prepared', 'ready', 'collected']) {
        if (states.indexOf(reached) >= states.indexOf(target)) break;
        if (to === 'collected' && k % 4 === 3) break;                         // a delivery order stops at ready
        const r = await attempt(() => o.post(`${so}/fulfilment`, { data: { to } }));
        if (r.status !== 200) { W.seedRefusals.push({ what: `fulfilment ${to}`, ...r }); break; }
        reached = to;
      }
    }
    W.orders.push({ id: String(order.id), who, state: reached });
    await c.dispose();
  }
  const c = await commerceApi(W.people.customer);
  for (let l = 0; l < N.basket; l += 1) {
    await must(() => c.put(`shops/${A.id}/basket/items`, { data: { listing_id: W.items[l % W.items.length], quantity: 1 + (l % 4) } }));
  }
  await must(() => c.put(`shops/${B.id}/basket/items`, { data: { listing_id: W.itemsB[0], quantity: 2 } }));
  const follow = await attempt(() => c.post(`shops/${A.id}/follow`));
  W.follow = follow.status;
  await c.dispose();
  log(`orders ${Date.now() - t0} ms`);

  // ---- the timeline ----
  W.posts = [];
  for (const [k, tag] of ['posterA', 'posterB', 'customer2'].entries()) {
    const api = await commerceApi(W.people[tag]);
    const n = Math.ceil(N.posts / 3);
    for (let i = 0; i < n; i += 1) {
      const body = i % 7 === 3
        ? `Neighbour ${'ABC'[k]} — a long post (development data). ${'Habari za mtaa: soko limefunguliwa mapema leo na bei za mboga zimeshuka kidogo. '.repeat(6)}`
        : `Neighbour ${'ABC'[k]} says ${i + 1} — development data`;
      const p = await must(() => api.post('posts', { data: { body, lat: point.lat, lng: point.lng, author_name: `Neighbour ${'ABC'[k]}` } }), 201, 'post');
      W.posts.push(String(p.id));
    }
    if (k === 0) {
      for (let i = 0; i < 3; i += 1) {
        await must(() => api.post('posts', { data: { body: `Clip ${i + 1} — development data`, lat: point.lat, lng: point.lng, author_name: 'Neighbour A',
          is_short_video: true, media_urls: [`/uploads/trade/videos/sweep-clip-${i}.mp4`] } }), 201);
      }
    }
    await api.dispose();
  }
  log(`posts ${Date.now() - t0} ms`);

  // ---- the hostile seller: every string another person sees is a payload ----
  const hp = { lat: point.lat + 0.0008, lng: point.lng - 0.0008 };
  const hx = await commerceApi(W.people.hostile);
  const H = { accepted: {}, refused: {} };
  const hb = await attempt(() => hx.post('businesses', { data: { trading_name: `Hostile ${PAYLOADS.img}`.slice(0, 120) } }));
  if (hb.status === 201) {
    H.accepted.trading_name = hb.body.trading_name;
    const hs = await attempt(() => hx.post('shops', { data: { name: `Duka ${PAYLOADS.svg}`, display_name: `Hostile ${PAYLOADS.img}`, business_id: hb.body.business_id, lat: hp.lat, lng: hp.lng } }));
    if (hs.status === 201) {
      H.shop = { id: String(hs.body.id), sellerId: String(hs.body.seller_id) };
      H.accepted.shop_name = hs.body.name;
      await attempt(() => hx.put(`shops/${H.shop.id}/hours`, { data: ALL_WEEK }));
      const prof = await attempt(() => hx.patch(`shops/${H.shop.id}/branch/profile`, { data: { description: `About ${PAYLOADS.script} ${PAYLOADS.link}`, contact: PAYLOADS.attr } }));
      H[prof.status === 200 ? 'accepted' : 'refused'].profile = prof.status === 200 ? prof.body : prof;
      H.items = [];
      for (const [key, payload] of Object.entries(PAYLOADS)) {
        const it = await attempt(() => hx.post(`shops/${H.shop.id}/catalogue/items`, { data: { title: `${key} ${payload}`.slice(0, 200), description: `desc ${payload} ${PAYLOADS.link}`, price_cents: 7000, stock_qty: 9 } }));
        if (it.status === 201) {
          await attempt(() => hx.post(`shops/${H.shop.id}/catalogue/items/${it.body.id}/publish`, { data: {} }));
          H.items.push({ key, id: String(it.body.id), title: it.body.title });
          if (key === 'img') {
            const v = await attempt(() => hx.post(`shops/${H.shop.id}/catalogue/items/${it.body.id}/variants`, { data: { name: PAYLOADS.img.slice(0, 60), price_cents: 7000, stock_qty: 3 } }));
            H[v.status === 201 ? 'accepted' : 'refused'].variant_name = v.status;
          }
        } else H.refused[`item ${key}`] = it;
      }
    } else H.refused.shop = hs;
  } else H.refused.business = hb;
  H.posts = [];
  for (const [key, payload] of Object.entries(PAYLOADS)) {
    const p = await attempt(() => hx.post('posts', { data: { body: `post ${key} ${payload}`, lat: point.lat, lng: point.lng, author_name: `Hx ${PAYLOADS.img}`.slice(0, 120) } }));
    if (p.status === 201) H.posts.push({ key, id: String(p.body.id) }); else H.refused[`post ${key}`] = p;
  }
  // a hostile comment on the owner's first item and on a post; a hostile order note / cancel reason the SELLER sees
  for (const target of [W.items[0], W.posts[0]]) {
    const cm = await attempt(() => hx.post(`listings/${target}/comments`, { data: { body: `comment ${PAYLOADS.img} ${PAYLOADS.link}` } }));
    (H.comments ||= []).push({ target, status: cm.status });
  }
  await attempt(() => hx.put(`shops/${A.id}/basket/items`, { data: { listing_id: W.items[1], quantity: 1 } }));
  const ho = await attempt(() => hx.post(`shops/${A.id}/basket/checkout`, { data: { fulfilment_method: 'collection', customer_note: `note ${PAYLOADS.img}` }, headers: idem() }));
  if (ho.status === 201) {
    H.order = String(ho.body.id);
    const hc = await attempt(() => hx.post(`me/shop-orders/${H.order}/cancel`, { data: { reason: `reason ${PAYLOADS.img} ${PAYLOADS.script}` } }));
    H.cancel = hc.status;
  } else H.refused.order = ho;
  await hx.dispose();
  // the hostile person's Weespas profile name (what a seller / chat partner / reviewer list shows)
  const hw = await h.apiContext(W.people.hostile.token);
  const rename = await attempt(() => hw.patch('auth/me', { data: { name: `Hx ${PAYLOADS.img}`.slice(0, 80) } }));
  H.profileName = rename.status;
  await hw.dispose();
  W.hostile = H;
  log(`hostile ${Date.now() - t0} ms`);

  // ---- the rival business (another tenant: the IDOR target) ----
  const rivalBiz = await createBusiness(W.people.rival, 'Sweep Rival', 1, { lat: point.lat - 0.002, lng: point.lng + 0.002 });
  const r = await commerceApi(W.people.rival);
  const ri = await must(() => r.post(`shops/${rivalBiz.shops[0].id}/catalogue/items`, { data: { title: 'Rival secret item (dev)', price_cents: 4200, stock_qty: 7 } }), 201);
  await must(() => r.post(`shops/${rivalBiz.shops[0].id}/catalogue/items/${ri.id}/publish`, { data: {} }));
  await must(() => r.put(`shops/${rivalBiz.shops[0].id}/hours`, { data: ALL_WEEK }));
  await r.dispose();
  const c2 = await commerceApi(W.people.customer2);
  await must(() => c2.put(`shops/${rivalBiz.shops[0].id}/basket/items`, { data: { listing_id: ri.id, quantity: 1 } }));
  const ro = await must(() => c2.post(`shops/${rivalBiz.shops[0].id}/basket/checkout`, { data: { fulfilment_method: 'collection' }, headers: idem() }), 201);
  await c2.dispose();
  W.rival = { business: rivalBiz, item: String(ri.id), order: String(ro.id) };
  await o.dispose();

  // ---- Weespas side: a property agent with listings; the customer's favourites; an administrator exists (global setup) ----
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  const agent = await h.signUpViaApi(h.newPerson('sw-agent'));
  const admin = await h.adminApi();
  expect((await admin.patch(`admin/users/${agent.id}/roles`, { data: { roles: ['user', 'agent'] } })).status()).toBe(200);
  await admin.dispose();
  W.people.agent = agent;
  const wee = await h.apiContext(agent.token);
  W.listings = [];
  for (let i = 0; i < N.listings; i += 1) {
    const title = i === 1 ? 'A very long listing title — four-bedroom maisonette with a servants’ quarter, garden and borehole off Kiambu Road, Runda (development data)'
      : i === 2 ? `Hostile listing ${PAYLOADS.img}` : `Sweep flat ${i + 1} in Kilimani (dev)`;
    const created = await wee.post('properties', { data: {
      title, description: i === 2 ? `desc ${PAYLOADS.script} ${PAYLOADS.link}` : 'Two bedrooms and a balcony. Synthetic listing (development data).',
      price: 42000 + i * 3000, currency: 'KES', listing_type: i % 2 ? 'sale' : 'rent', category: 'apartment', bedrooms: 2,
      location_name: i === 2 ? `Kilimani ${PAYLOADS.img}`.slice(0, 200) : 'Kilimani', latitude: point.lat + i * 0.002, longitude: point.lng + i * 0.002,
    } });
    if (created.status() === 201) W.listings.push({ id: (await created.json()).id, title });
    else W.seedRefusals.push({ what: 'listing', status: created.status(), body: (await created.text()).slice(0, 200) });
  }
  await wee.dispose();
  const cw = await h.apiContext(W.people.customer.token);
  for (const l of W.listings.slice(0, 3)) {
    const fav = await attempt(() => cw.post('favorites', { data: { property_id: l.id } }));
    if (fav.status >= 400) W.seedRefusals.push({ what: 'favorite', ...fav });
  }
  await cw.dispose();
  W.admin = h.loadAdmin();

  for (const k of Object.keys(W.people)) W.people[k] = slim(W.people[k]);
  W.stagedMs = Date.now() - t0;
  fs.writeFileSync(WORLD_FILE, JSON.stringify(W), { mode: 0o600 });
  log(`world staged in ${W.stagedMs} ms`);
  return W;
}

/** The browser storage of a signed-in `role` (signed in through the real form once per run; cached). */
async function stateFor(browser, W, role) {
  if (role === 'anon') return undefined;
  const file = path.join(RUN_DIR, `sweep-state-${role}.json`);
  if (fs.existsSync(file)) return file;
  const person = role === 'admin' ? { email: W.admin.email } : W.people[role];
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  h.clearCooldowns();
  await signInViaUi(page, person);
  await page.waitForLoadState('networkidle').catch(() => {});
  await ctx.storageState({ path: file });
  await ctx.close();
  return file;
}

module.exports = { stage, stateFor, must, attempt, idem, sleep, PAYLOADS, FIRE, CANARY, N, SMOKE, RUN_DIR };
