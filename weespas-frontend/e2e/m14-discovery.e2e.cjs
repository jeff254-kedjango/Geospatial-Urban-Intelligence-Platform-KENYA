// M14 — H14 discovery integrity in a real browser, on the REAL stack (AC-14H-1, AC-14H-2, AC-14H-3; 2026-12-20).
//
// WHAT IS REAL: the Weespas API (sessions, the identity question /trade/discovery/identities and its server-side check
// at the Twin registry), the Commerce API as `commerce_app` (the public discovery contract, COMMERCE_ENV=development —
// the DEVELOPMENT tap), the twin API and registry (run-auth-e2e.sh with E2E_TWIN=1: a disposable PostGIS registry
// holding ONE development identity for a genuine M4 candidate footprint), the existing shop → building reference
// workflow (Commerce export → twin resolve → Commerce apply; m14_discovery_fixture.py — nothing written to wsp_id by
// hand), and the production build of the Weespas web client in Chromium.
// WHAT IS NOT REAL-WORLD DATA: every person, business and shop is a throwaway of this run; the building identity is a
// DEVELOPMENT identity (origin simulated) — so this journey can never show, and must never show, a "verified building
// link"; one business is recorded as development-generated (synthetic_provenance, as the seeder records it). Nothing
// here is real-data evidence, and no development identity is genuine linked-shop evidence.
//
// The journey: a building with TWO businesses and THREE shops (all linked by the twin to the development identity), a
// shop of the first business with only its own point (no building link: a placement), and a shop of a development-
// generated business. A visitor signs in and uses /trade/discover. Every discovery answer the browser receives is
// recorded and checked for private keys and values.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const h = require('./helpers.cjs');
const { DOWNSTREAM, COMMERCE, commerceApi, makePerson, ok, signInViaUi, allKeys, writeEvidence } = require('./shop-ops-helpers.cjs');

const TWIN = process.env.E2E_TWIN === '1';
test.skip(!DOWNSTREAM || !TWIN, 'needs Commerce and the twin beside Weespas: run-auth-e2e.sh starts both for this spec');
test.describe.configure({ mode: 'serial' });

const STATE = TWIN ? JSON.parse(fs.readFileSync(process.env.E2E_TWIN_STATE, 'utf8')) : {};
const TAG = `M14${crypto.randomBytes(3).toString('hex')}`;
const LEGAL = `${TAG} Private Legal Holdings Ltd`;
const REGISTRATION = `REG-${TAG}-PRIVATE`;
const STOCK = 7919;                                  // a distinctive stock quantity: never in a discovery answer
// never in any discovery answer (contract §1; plan 15 §14.2; OD-25) — by NAME, at any depth
const NEVER_PUBLIC = new Set(['stock_qty', 'low_stock_threshold', 'is_low_stock', 'sku', 'supplier', 'suppliers', 'supplier_id',
  'cost_cents', 'membership_id', 'memberships', 'members', 'role', 'staff', 'buyer_uuid', 'reviewer_uuid', 'customer', 'customers',
  'order_id', 'conversation', 'registration_reference', 'legal_name', 'owner_user_uuid', 'user_uuid', 'seller_id', 'contact', 'handle',
  'property_uuid', 'credit_profile', 'credit_limit_cents', 'balance_cents', 'exposure_cents', 'revenue_cents', 'phone', 'email']);
const S = { responses: [] };

function fixture(args) {
  return execFileSync(process.env.COMMERCE_PYTHON, [path.join(__dirname, 'm14_discovery_fixture.py'), ...args],
    { encoding: 'utf8', env: { ...process.env, COMMERCE_ENV: 'development' }, stdio: ['ignore', 'pipe', 'pipe'] });
}

async function business(person, label, extra = {}) {
  const api = await commerceApi(person);
  const b = await ok(await api.post('businesses', { data: { trading_name: `${TAG} ${label}`, ...extra } }), 201);
  await api.dispose();
  return b.business_id;
}

async function shop(person, businessId, name, point, extra = {}) {
  const api = await commerceApi(person);
  const s = await ok(await api.post('shops', { data: { name: `${TAG} ${name}`, display_name: `${TAG} ${name}`, business_id: businessId,
    lat: point.lat, lng: point.lng, ...extra } }), 201);
  await api.dispose();
  return String(s.id);
}

test('M14: placement vs building link, two businesses and three shops in one building, Development data, no private data', async ({ browser }) => {
  test.setTimeout(240_000);
  expect(STATE.wsp_id, 'the twin side issued a development identity').toMatch(/^wsp:building:/);
  expect(STATE.identity.origin_class).toBe('simulated');
  const at = { lat: STATE.listing_point.lat, lng: STATE.listing_point.lon };          // inside the candidate footprint
  const away = { lat: at.lat + 0.02, lng: at.lng + 0.02 };                            // ~3 km off: no building there

  // ---- the world of this run, through the real seller routes
  const ownerA = await makePerson('m14a');
  const ownerB = await makePerson('m14b');
  const grocers = await business(ownerA, 'Grocers', { legal_name: LEGAL, registration_reference: REGISTRATION });
  const pharmacy = await business(ownerB, 'Pharmacy');
  const generated = await business(ownerB, 'Generated Goods');
  const s1 = await shop(ownerA, grocers, 'Grocers Ground', at, { floor: 'G', unit: '1' });
  const s2 = await shop(ownerA, grocers, 'Grocers Upstairs', at, { floor: '1', unit: '2' });
  const s3 = await shop(ownerB, pharmacy, 'Pharmacy Kiosk', at, { floor: 'G', unit: '3' });
  const placed = await shop(ownerA, grocers, 'Grocers Roadside', away);
  const devShop = await shop(ownerB, generated, 'Generated Stall', away);
  // a GENUINE business with a shop at the same footprint (M13 AC-13H-17: never linked to a development identity)
  const genuineBiz = await business(ownerB, 'Genuine Bakery');
  const genuineAt = await shop(ownerB, genuineBiz, 'Genuine Bakery Counter', at, { floor: 'G', unit: '4' });
  {
    const api = await commerceApi(ownerA);              // a published item with a distinctive (private) stock quantity
    const item = await ok(await api.post(`shops/${s1}/catalogue/items`, { data: { title: `${TAG} Maize flour`, price_cents: 15000, stock_qty: STOCK } }), 201);
    await ok(await api.post(`shops/${s1}/catalogue/items/${item.id}/publish`));
    await api.dispose();
  }
  // Two-tap rule + M13 AC-13H-17 (merged 2026-12-21): a DEVELOPMENT identity is linked only to development data — the
  // three shops at the footprint and their businesses are development-generated (recorded as the seeder records it),
  // and so is the third business with its stall
  for (const [kind, id] of [['business', grocers], ['business', pharmacy], ['business', generated],
                            ['shop', s1], ['shop', s2], ['shop', s3], ['shop', placed], ['shop', devShop]]) {
    fixture(['synthetic', process.env.E2E_PG_PORT, kind, id]);
  }
  // the twin LINKS the three shops at the footprint (existing reference workflow); the other two keep no building
  const linked = JSON.parse(fixture(['link', process.env.E2E_PG_PORT, process.env.E2E_TWIN_STATE, s1, s2, s3]));
  expect(linked.commerce.counts, JSON.stringify(linked)).toEqual({ linked: 3 });
  // a GENUINE shop is refused by the same workflow: its origin is not the development identity's — nothing is linked
  const refused = JSON.parse(fixture(['link', process.env.E2E_PG_PORT, process.env.E2E_TWIN_STATE, genuineAt]));
  expect(refused.commerce.counts.linked ?? 0, JSON.stringify(refused)).toBe(0);

  // ---- a visitor discovers them
  const visitor = await makePerson('m14v');
  const context = await browser.newContext();
  const page = await context.newPage();
  page.on('response', (res) => {
    const url = res.url();
    const discovery = url.startsWith(`${COMMERCE}/api/v1/discovery/`) || url.includes('/api/v1/trade/discovery/');
    if (!discovery || res.request().method() !== 'GET') return;
    S.responses.push(res.json().then((body) => ({ url: url.replace(/\?.*$/, ''), status: res.status(), body }), () => null));
  });
  await signInViaUi(page, visitor);
  await page.goto('/trade/discover');
  await page.getByTestId('discover-q').fill(TAG);
  await page.getByTestId('discover-search').click();
  const card = (id) => page.locator(`[data-testid="discover-shop"][data-shop="${id}"]`).first();
  await expect(card(s1)).toBeVisible({ timeout: 30_000 });
  for (const id of [s1, s2, s3, placed, devShop, genuineAt]) await expect(card(id)).toBeVisible();

  // AC-14H-1 / AC-14H-2: the three linked shops are DEVELOPMENT links — labelled, never verified
  for (const id of [s1, s2, s3]) {
    await expect(card(id)).toHaveAttribute('data-building', 'development', { timeout: 30_000 });
    await expect(card(id).getByTestId('discover-where')).toContainText('Development data — development building link (not a verified building)');
    // the shop is development data itself: its own label says so (no second badge for the link)
    await expect(card(id).getByTestId('discover-provenance').first()).toHaveText('Development data');
    await expect(card(id)).not.toContainText('Verified building link');
  }
  // the genuine shop at the same footprint: no building link at all, and not labelled development
  await expect(card(genuineAt)).toHaveAttribute('data-building', 'none');
  await expect(card(genuineAt).getByTestId('discover-building-open')).toHaveCount(0);
  await expect(card(genuineAt).getByTestId('discover-provenance')).toHaveCount(0);
  // a point of its own, no building link: a placement only
  await expect(card(placed)).toHaveAttribute('data-building', 'none');
  await expect(card(placed)).toHaveAttribute('data-point', 'mapped');
  await expect(card(placed).getByTestId('discover-where')).toContainText('Not linked to a building — the shop\'s own published point (a placement only)');
  await expect(card(placed).getByTestId('discover-building-open')).toHaveCount(0);
  // a development-generated business: its shop says so
  await expect(card(devShop).getByTestId('discover-provenance')).toHaveText('Development data');
  await expect(page.getByTestId('discover-results').getByText('Verified building link', { exact: false })).toHaveCount(0);

  // AC-14H-2: the building — two businesses, three shops, each its own card
  await card(s1).getByTestId('discover-building-open').click();
  const panel = page.getByTestId('discover-building');
  await expect(panel).toHaveAttribute('data-wsp', STATE.wsp_id);
  await expect(panel.getByTestId('discover-building-summary')).toHaveText('3 shops of 2 businesses — each listed separately', { timeout: 30_000 });
  await expect(panel.getByTestId('discover-building-development')).toContainText('Development data');
  const inBuilding = await panel.getByTestId('discover-shop').evaluateAll((els) => els.map((e) => [e.dataset.shop, e.dataset.business]));
  expect(new Map(inBuilding)).toEqual(new Map([[s1, grocers], [s2, grocers], [s3, pharmacy]]));
  await expect(panel).not.toContainText('Verified building link');

  // AC-14H-3: the page explains what it shows and its limits
  const limits = page.getByTestId('discover-limits');
  await limits.getByText('What you are seeing, and its limits').click();
  await expect(limits.getByTestId('discover-limits-scope')).toContainText('no licensed third-party places dataset has been acquired');
  await expect(limits.getByTestId('discover-limits-point')).toContainText('not a statement about any building');
  await expect(limits.getByTestId('discover-limits-building')).toContainText('never shown as verified');
  await expect(limits.getByTestId('discover-limits-privacy')).toContainText('never stock quantities');
  await page.screenshot({ path: path.join(h.OUTPUT_ROOT, 'm14-discover.png'), fullPage: true });
  // products too (each product card carries its shop's card): availability as a boolean, never the quantity
  await page.getByTestId('discover-mode').selectOption('products');
  await page.getByTestId('discover-q').fill(TAG);
  await page.getByTestId('discover-search').click();
  await expect(page.getByTestId('discover-product').filter({ hasText: `${TAG} Maize flour` })).toBeVisible({ timeout: 30_000 });

  // ---- every discovery answer the browser received
  await page.waitForLoadState('networkidle');
  const got = (await Promise.all(S.responses)).filter(Boolean);
  const shopsAnswers = got.filter((r) => r.url.endsWith('/discovery/shops') && r.status === 200);
  const identities = got.filter((r) => r.url.endsWith('/trade/discovery/identities') && r.status === 200);
  const buildings = got.filter((r) => r.url.endsWith('/discovery/buildings') && r.status === 200);
  expect(shopsAnswers.length && identities.length && buildings.length, JSON.stringify(got.map((r) => r.url))).toBeTruthy();
  // the Commerce cards carry the two claims apart; Commerce never says "verified"
  const cards = new Map(shopsAnswers.flatMap((r) => r.body.shops).map((c) => [c.shop_id, c]));
  for (const id of [s1, s2, s3]) {
    expect(cards.get(id).claims).toEqual({ point: 'shop_published_point', building: 'twin_link_unconfirmed', verified_building_link: false });
    expect(cards.get(id).building.wsp_id).toBe(STATE.wsp_id);
  }
  expect(cards.get(placed).claims).toEqual({ point: 'shop_published_point', building: 'none', verified_building_link: false });
  expect(cards.get(placed).building).toBeNull();
  expect(cards.get(devShop).provenance.development_data).toBe(true);
  expect(cards.get(s1).provenance.development_data).toBe(true);
  expect(cards.get(genuineAt).provenance.development_data).toBe(false);
  expect(cards.get(genuineAt).building).toBeNull();
  // Weespas: the registry's verdict for the development identity allows a DEVELOPMENT link, never a verified one
  const verdict = identities.flatMap((r) => r.body.identities).find((v) => v.wsp_id === STATE.wsp_id);
  expect(verdict).toMatchObject({ state: 'eligible', development_data: true, building_claim: 'development_building_link' });
  // the building answer: exactly the three shops, three ids, two businesses; identities kept apart
  const b = buildings.flatMap((r) => r.body.buildings).find((x) => x.wsp_id === STATE.wsp_id);
  expect(b.shops.map((c) => c.shop_id).sort()).toEqual([s1, s2, s3].sort());
  for (const c of b.shops) expect(new Set([c.shop_id, c.business_id, c.building.wsp_id]).size).toBe(3);
  // no private key at any depth, and none of the private values, in ANY discovery answer the browser received
  const keys = new Set(got.flatMap((r) => [...allKeys(r.body)]));
  expect([...keys].filter((k) => NEVER_PUBLIC.has(k))).toEqual([]);
  const text = JSON.stringify(got.map((r) => r.body));
  for (const secret of [LEGAL, REGISTRATION, ownerA.uuid, ownerB.uuid, visitor.uuid, ownerA.email, ownerB.email]) {
    expect(text.includes(secret), `a private value reached the browser: ${secret}`).toBe(false);
  }
  expect(text).not.toContain(`"stock_qty"`);
  const numbers = [];
  const walk = (v) => { if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === 'object') Object.values(v).forEach(walk); else if (typeof v === 'number') numbers.push(v); };
  got.forEach((r) => walk(r.body));
  expect(numbers.includes(STOCK), 'the stock quantity reached the browser').toBe(false);
  expect(got.some((r) => r.url.endsWith('/discovery/products') && r.body.products.some((p) => p.title === `${TAG} Maize flour` && p.in_stock === true))).toBe(true);
  writeEvidence('m14-discovery-responses.json', {
    tag: TAG, wsp_id: STATE.wsp_id, identity: STATE.identity, link: linked, refused_genuine_link: refused,
    answers: got.map((r) => ({ url: r.url.replace(COMMERCE, '<commerce>'), status: r.status, keys: [...allKeys(r.body)].sort() })),
  });
  await context.close();
});
