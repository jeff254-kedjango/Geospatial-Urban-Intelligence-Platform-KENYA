// Contact visibility (Owner direction of 2026-12-22) — from signed-in browsers against the REAL services
// (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built app, the real Weespas API — where every phone number lives — and the
// real Commerce API as `commerce_app` on its provisioned role model, disposable PostgreSQL; Commerce reaches Weespas over
// the internal door with its own service secret). Nothing is mocked and no identity is invented (shop-ops-helpers.cjs).
//
//   "when a user does transactions with the shop they can see the name of the buyer and partial phone numbers of the
//    buyer … but when users subscribe to a shop … then their phone numbers can be seen by the shop … and they should be
//    notified of this. They should however be told that they can always block, or unsubscribe … to withdraw this …"
//
//   T  TRANSACTION   the customer places an order → the seller's order screens show the buyer's NAME and the MASKED
//                    number; NO response the seller's browser received (orders, subscribers, the viewing card, the shop
//                    floor) contains the full number, its national digits, or a 7-digit run of it
//   S  SUBSCRIBE     Follow → the notice (keyboard: focus inside, Tab trapped, Escape = no subscription) → confirm →
//                    the in-app notification → the shop's subscribers screen shows the FULL number; the disclosure is
//                    attributed; Staff (403), another shop's Owner (404) and the customer (404) are refused
//   U  UNSUBSCRIBE   the number is gone on the shop's NEXT read, and from the open subscribers screen without a reload
//   B  BLOCK         the shop is served nothing, the subscription is gone, it cannot be followed again while blocked,
//                    and unblocking does not bring the number back
//   E  EXISTING      a subscription made before the rule shows the shop nothing; its follower is told (notification),
//                    is asked once (the prompt; "Decide later" changes nothing), and only "Keep following" shares
//   L  LAYOUT        phone / tablet / desktop × both themes: screenshots, no sideways scroll, an axe scan with zero
//                    serious / critical violations on the new screens, no console errors, no uncaught page error
//
// The masked number each assertion expects is computed by the ONE masking function (weespas/services/phone_masking.py),
// loaded from its file — this spec holds no second implementation.
// Evidence: <E2E output>/contact-visibility.json and screenshots in <E2E output>/contact-visibility/.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const { test, expect, devices } = require('@playwright/test');
const { apiContext, OUTPUT_ROOT } = require('./helpers.cjs');
const {
  DOWNSTREAM, COMMERCE, newPoint, locatedAt, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi,
  expectNoSidewaysScroll, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });
test.setTimeout(300_000);

const SHOTS = path.join(OUTPUT_ROOT, 'contact-visibility');
const REPO = path.resolve(__dirname, '..', '..');
const MASKING = path.join(REPO, 'weespas', 'services', 'phone_masking.py');
const FIXTURE = path.join(__dirname, 'contact_visibility_fixture.py');
const VISIBILITY = '/account/phone-visibility';
const POLL = { timeout: 45_000, intervals: [1_000] };      // the subscribers screen asks again every 20 s
const S = { evidence: { steps: [], console: [], pageErrors: [], axe: {}, screenshots: [], unread: [] } };
const step = (name, detail = {}) => S.evidence.steps.push({ step: name, at: new Date().toISOString(), ...detail });
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });

function python() {
  const exe = process.env.COMMERCE_PYTHON;
  if (!exe || !process.env.E2E_PG_PORT) throw new Error('COMMERCE_PYTHON and E2E_PG_PORT must be exported to this run (see the launcher)');
  return exe;
}

/** The partial number a shop sees — by the ONE masking function, loaded from its file. */
function maskOf(phone) {
  const code = 'import importlib.util, sys\n'
    + 's = importlib.util.spec_from_file_location("pm", sys.argv[1]); m = importlib.util.module_from_spec(s)\n'
    + 's.loader.exec_module(m); print(m.mask_for_shop(sys.argv[2]))';
  return execFileSync(python(), ['-I', '-c', code, MASKING, phone], { encoding: 'utf8' }).trim();
}

function fixture(...args) {
  const [action, ...rest] = args;
  const out = execFileSync(python(), [FIXTURE, action, process.env.E2E_PG_PORT, ...rest],
    { encoding: 'utf8', env: { ...process.env, COMMERCE_ENV: 'development' }, stdio: ['ignore', 'pipe', 'pipe'] });
  return JSON.parse(out);
}

/** Every way the number could be written in an answer: itself, its national digits (with and without the trunk 0),
 *  and every 7-digit run of the national part — the mask never shows more than 2 adjacent digits after the prefix. */
function tracesOf(phone) {
  const national = phone.replace(/^\+254/, '');
  const runs = [];
  for (let i = 0; i + 7 <= national.length; i += 1) runs.push(national.slice(i, i + 7));
  return [phone, phone.slice(1), `0${national}`, national, ...runs];
}
const leaks = (text, phone) => tracesOf(phone).filter((t) => text.includes(t));

/** Record the BODY of every API answer a page receives (Weespas and Commerce), and what the page logs. */
function watch(page, who, log) {
  const api = process.env.E2E_API_URL.replace(/\/api\/v1$/, '');
  page.on('response', (res) => {
    const url = res.url();
    if (!url.startsWith(COMMERCE) && !url.startsWith(api)) return;
    const entry = { who, method: res.request().method(), url, status: res.status(), body: null };
    log.push(entry);
    entry.read = res.text().then((t) => { entry.body = t; }, () => { entry.body = ''; });
  });
  page.on('pageerror', (e) => S.evidence.pageErrors.push(`${who}: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error') S.evidence.console.push({ who, text: m.text().slice(0, 300) }); });
}
/** Every answer the page received, with its body. A request the browser itself abandoned (a navigation away while
 *  it was in flight) has no body to read and its read never settles: it is given ten seconds, then recorded as
 *  `unread` in the evidence — the page never received it, so it showed nothing of it. An answer that DID arrive
 *  (a status and a finished body) is always read and scanned. */
async function bodies(page, log) {
  await page.waitForLoadState('networkidle').catch(() => {});
  await Promise.all(log.map((e) => (e.body !== null ? null : Promise.race([
    e.read,
    new Promise((resolve) => setTimeout(resolve, 10_000)).then(() => {
      if (e.body === null) { e.body = ''; e.unread = true; S.evidence.unread.push({ who: e.who, method: e.method, url: e.url.replace(/[0-9a-f-]{36}/g, ':id') }); }
    }),
  ]))));
  return log;
}

/** Let the FINITE animations end (a dialog's entrance, a toast) — an endless one (a pulsing dot) never "finishes" and
 *  is not waited for; three seconds at most. */
async function settle(page) {
  await Promise.race([
    page.evaluate(() => Promise.all(document.getAnimations()
      .filter((a) => Number.isFinite(a.effect?.getComputedTiming().endTime ?? Infinity))
      .map((a) => a.finished.catch(() => {})))).catch(() => {}),
    new Promise((resolve) => setTimeout(resolve, 3_000)),
  ]);
}

async function shot(page, name) {
  fs.mkdirSync(SHOTS, { recursive: true });
  await settle(page);
  // animations: 'disabled' — finite ones are fast-forwarded, endless ones (the unread dot, "Open now") are stopped for
  // the capture; a capture that does not come back in 20 s is tried once more, then fails the test (it never hangs it)
  const capture = () => page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false, animations: 'disabled', timeout: 20_000 });
  await capture().catch(() => capture());
  S.evidence.screenshots.push(`${name}.png`);
}

/** axe on one region: the serious / critical violations (the journey requires none). */
async function axe(page, selector, label) {
  const { default: AxeBuilder } = require('@axe-core/playwright');
  await settle(page);
  const results = await new AxeBuilder({ page }).include(selector).withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze();
  const all = results.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.map((n) => n.target.join(' ')).slice(0, 5) }));
  S.evidence.axe[label] = all;
  return all.filter((v) => v.impact === 'serious' || v.impact === 'critical');
}

async function subscribersOf(person, shopId) {
  const api = await commerceApi(person);
  const res = await api.get(`shops/${shopId}/subscribers`);
  const out = { status: res.status(), text: await res.text() };
  out.json = out.status === 200 ? JSON.parse(out.text) : null;
  await api.dispose();
  return out;
}

async function inbox(person) {
  const api = await apiContext(person.token);
  const rows = await ok(await api.get('notifications'));
  await api.dispose();
  return rows.filter((n) => n.kind === 'phone_visibility');
}

const storefront = (shop) => `/shop/${shop.sellerId}?branch=${shop.id}`;

test.beforeAll(async () => {
  for (const tag of ['owner', 'customer', 'old', 'rival', 'staff']) S[tag] = await makePerson(`cv-${tag}`);
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Mawasiliano', 1, S.point);
  S.shop = S.business.shops[0];
  S.rivalBusiness = await createBusiness(S.rival, 'Jirani', 1, { lat: S.point.lat + 0.01, lng: S.point.lng + 0.01 });
  S.rivalShop = S.rivalBusiness.shops[0];
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  await ok(await api.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) } }));
  S.item = await ok(await api.post(`${s}/catalogue/items`, { data: { title: `E2E Unga ${crypto.randomBytes(3).toString('hex')}`, price_cents: 20000, stock_qty: 20 } }), 201);
  await ok(await api.post(`${s}/catalogue/items/${S.item.id}/publish`, { data: {} }));
  // the other business's shop has something on sale too (its storefront is where the layout journey opens the notice)
  const rivalApi = await commerceApi(S.rival);
  const other = await ok(await rivalApi.post(`shops/${S.rivalShop.id}/catalogue/items`, { data: { title: `E2E Sukari ${crypto.randomBytes(3).toString('hex')}`, price_cents: 15000, stock_qty: 5 } }), 201);
  await ok(await rivalApi.post(`shops/${S.rivalShop.id}/catalogue/items/${other.id}/publish`, { data: {} }));
  await rivalApi.dispose();
  // a Staff member (a duty profile holds no operation until the Owner approves a grid — OD-29: default deny)
  const invited = await ok(await api.post(`businesses/${S.business.id}/invitations`,
    { data: { invitee_user_uuid: S.staff.uuid, role: 'staff', duty_profile: 'customer_assistant', shop_id: S.shop.id } }), 201);
  await api.dispose();
  const staffApi = await commerceApi(S.staff);
  await ok(await staffApi.post(`me/invitations/${invited.invitation_id}/accept`), 201);
  await staffApi.dispose();
  // "old" followed the shop BEFORE the rule: a subscription without a notice (only a database of that time has one)
  S.legacy = fixture('legacy-follow', S.old.uuid, S.shop.id);
  expect(S.legacy).toMatchObject({ notice_version: null, accepted: false, confirmed: false });
  S.masked = maskOf(S.customer.phone);
  expect(S.masked).toMatch(/^\+2547X\d\dX\d\dXX$/);
  expect(S.masked).not.toBe(S.customer.phone);
  step('world', { shop: S.shop.id, masked_form: S.masked.replace(/\d/g, 'd') });
});

test.afterAll(async () => {
  for (const key of ['ownerContext', 'customerContext', 'oldContext']) await S[key]?.close();
  writeEvidence('contact-visibility.json', S.evidence);
});

// ---- T: a transaction → the name and the MASKED number ------------------------------------------------------------

test('T the seller’s order screens show the buyer’s name and the masked number; no answer the seller’s browser received carries the number', async ({ browser }) => {
  // the customer places an order (their own token) and visits the shop (they are on the viewing card / shop floor)
  const customerApi = await commerceApi(S.customer);
  await ok(await customerApi.put(`shops/${S.shop.id}/basket/items`, { data: { listing_id: S.item.id, variant_id: null, quantity: 2 } }));
  S.order = await ok(await customerApi.post(`shops/${S.shop.id}/basket/checkout`, { data: { fulfilment_method: 'collection' }, headers: idem() }), 201);
  expect(S.order.buyer_contact ?? null).toBeNull();                       // the customer's own answer: no contact block
  await ok(await customerApi.post(`shops/${S.shop.id}/heartbeat`, { data: { session_id: `cv-${crypto.randomUUID()}` } }));
  await customerApi.dispose();
  // presence (the viewing card's answer) names the visitor and carries no phone field at all
  const ownerApi = await commerceApi(S.owner);
  const viewers = await ownerApi.get(`shops/${S.shop.id}/live-viewers`);
  expect(viewers.status()).toBe(200);
  const viewersText = await viewers.text();
  expect(JSON.parse(viewersText).count).toBeGreaterThanOrEqual(1);
  expect(viewersText).not.toContain('"phone"');
  expect(leaks(viewersText, S.customer.phone)).toEqual([]);
  await ownerApi.dispose();

  S.ownerContext = await browser.newContext();
  S.ownerLog = [];
  const page = await S.ownerContext.newPage();
  S.ownerPage = page;
  watch(page, 'owner', S.ownerLog);
  await signInViaUi(page, S.owner);

  await page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  const row = page.locator(`[data-testid="shop-order-row"][data-order-id="${S.order.id}"]`);
  await expect(row).toBeVisible();
  await expect(row.getByTestId('buyer-name')).toHaveText(S.customer.name);
  await expect(row.getByTestId('buyer-phone-masked')).toHaveText(S.masked);
  await expect(page.getByRole('columnheader', { name: 'Buyer' })).toBeVisible();
  await row.getByTestId('shop-order-open').click();
  const buyer = page.getByTestId('order-view').getByTestId('order-buyer');
  await expect(buyer).toContainText(`Buyer: ${S.customer.name}`);
  await expect(buyer.getByTestId('buyer-phone-masked')).toHaveText(S.masked);
  await expect(page.locator('a[href^="tel:"]')).toHaveCount(0);          // a masked number is not a link to call
  await shot(page, 'T-seller-order-masked-desktop');
  // a fulfilment move answers with the same contact block
  const [moved] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/fulfilment$/.test(new URL(r.url()).pathname)),
    page.getByTestId('order-move').first().click(),
  ]);
  expect(moved.status()).toBe(200);
  expect((await moved.json()).buyer_contact).toEqual({ name: S.customer.name, phone_masked: S.masked });

  // every other place a seller looks: subscribers (nobody yet), the seller console (viewing card), the shop floor
  await page.goto(`/trade/sell/shops/${S.shop.id}/subscribers`);
  await expect(page.getByTestId('subscribers-empty')).toBeVisible();
  await expect(page.getByTestId('subscribers-counts')).toHaveAttribute('data-sharing', '0');
  await page.goto('/trade/sell');
  await page.waitForLoadState('networkidle');
  await page.goto(`/trade/sell/shops/${S.shop.id}/floor`);
  await page.waitForLoadState('networkidle');

  const log = await bodies(page, S.ownerLog);
  const found = log.filter((e) => e.body && leaks(e.body, S.customer.phone).length)
    .map((e) => ({ url: e.url, traces: leaks(e.body, S.customer.phone) }));
  expect(found, 'an answer the seller’s browser received carries the buyer’s number').toEqual([]);
  // the partial number is where it belongs, exactly as the rule masks it — and nothing else looks like a phone
  const contacts = log.filter((e) => e.body && e.body.includes('"phone_masked"'));
  expect(contacts.length).toBeGreaterThan(0);
  for (const e of contacts) {
    for (const m of e.body.matchAll(/"phone_masked"\s*:\s*"([^"]*)"/g)) expect(m[1]).toBe(S.masked);
    expect(e.body).not.toMatch(/"phone"\s*:\s*"\+?\d{7,}"/);
  }
  for (const e of log.filter((x) => /\/live-viewers/.test(x.url) && x.body)) expect(e.body).not.toContain('"phone"');
  S.ownerLogMark = log.length;
  step('transaction', { answers_scanned: log.length, contact_answers: contacts.length });
});

// ---- S: subscribing → the notice → the notification → the full number ----------------------------------------------

test('S Follow opens the notice (keyboard: trapped, Escape subscribes to nothing); confirming notifies the customer and shows the shop the full number', async ({ browser }) => {
  S.customerContext = await consentedContext(browser, { ...locatedAt(S.point) });
  S.customerLog = [];
  const page = await S.customerContext.newPage();
  S.customerPage = page;
  watch(page, 'customer', S.customerLog);
  await signInViaUi(page, S.customer);
  const follows = [];
  page.on('request', (r) => { if (/\/shops\/[^/]+\/follow$/.test(new URL(r.url()).pathname)) follows.push(r.method()); });

  await page.goto(storefront(S.shop));
  const follow = page.getByTestId('storefront-follow');
  await expect(follow).toHaveText('Follow');
  await expect(page.getByTestId('storefront-phone-visibility')).toHaveCount(0);

  // keyboard: Enter on the button opens the notice; focus is inside it, on Cancel
  await follow.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByTestId('phone-notice-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute('role', 'dialog');
  await expect(dialog).toHaveAttribute('aria-modal', 'true');
  await expect(page.getByRole('dialog', { name: 'This shop will see your phone number' })).toBeVisible();
  await expect(page.getByTestId('phone-notice-body')).toContainText('can see your full phone number');
  await expect(page.getByTestId('phone-notice-body')).toContainText('unsubscribe from the shop, or block it');
  await expect(page.getByTestId('phone-notice-shop')).toContainText(S.shop.name);
  await expect(page.getByTestId('phone-notice-cancel')).toBeFocused();
  // Tab never leaves the dialog (forwards and backwards, more presses than it has controls)
  for (const key of ['Tab', 'Tab', 'Tab', 'Tab', 'Shift+Tab', 'Shift+Tab', 'Shift+Tab', 'Shift+Tab', 'Shift+Tab']) {
    await page.keyboard.press(key);
    expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="phone-notice-dialog"]')), `focus after ${key}`).toBe(true);
  }
  expect(await axe(page, '[data-testid="phone-notice-dialog"]', 'notice-dialog-desktop-light'), 'axe: the notice').toEqual([]);
  await shot(page, 'S-notice-dialog-desktop-light');
  // Escape: no subscription — nothing was sent, the button says Follow, focus is back on it
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(follow).toHaveText('Follow');
  await expect(follow).toBeFocused();
  expect(follows, 'Escape sent nothing').toEqual([]);
  expect((await subscribersOf(S.owner, S.shop.id)).json.subscriber_count).toBe(1);        // only the pre-rule follower
  expect(await inbox(S.customer)).toEqual([]);

  // confirm: one POST with the notice version; the button flips only after the server answered
  await follow.click();
  await expect(page.getByTestId('phone-notice-body')).toBeVisible();
  const [answered] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/follow$/.test(new URL(r.url()).pathname)),
    page.getByTestId('phone-notice-confirm').click(),
  ]);
  expect(answered.status()).toBe(200);
  expect(JSON.parse(answered.request().postData())).toEqual({ follow: true, phone_notice_version: '2026-12-22', source: 'subscribe' });
  expect(await answered.json()).toMatchObject({ following: true, phone_visibility: 'visible' });
  await expect(dialog).toHaveCount(0);
  await expect(follow).toHaveText('Following');
  await expect(page.getByTestId('storefront-phone-visibility')).toContainText('This shop can see your phone number.');
  await shot(page, 'S-storefront-following-desktop-light');

  // the notification: durable, in the customer's own inbox, naming the shop and how to withdraw — and no number
  const notes = await inbox(S.customer);
  expect(notes).toHaveLength(1);
  expect(notes[0].title).toBe(`${S.shop.name} can now see your phone number`);
  expect(notes[0].body).toContain('unsubscribe from the shop or block it');
  expect(notes[0].link).toBe(VISIBILITY);
  expect(leaks(JSON.stringify(notes), S.customer.phone)).toEqual([]);
  await page.getByRole('button', { name: /^Notifications/ }).click();
  const item = page.locator('.notif__item', { hasText: 'can now see your phone number' }).first();
  await expect(item).toBeVisible();
  await shot(page, 'S-notification-desktop-light');
  await item.click();
  await page.waitForURL((u) => u.pathname === VISIBILITY);
  const mine = page.locator(`[data-testid="pv-visible"][data-shop-id="${S.shop.id}"]`);
  await expect(mine).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Can see your phone number now (1)' })).toBeVisible();
  expect(await axe(page, '[data-testid="phone-visibility-page"]', 'visibility-page-desktop-light'), 'axe: who can see my number').toEqual([]);
  await shot(page, 'S-who-can-see-desktop-light');

  // the shop: the subscribers screen the Owner left open shows the number on its next poll — no reload
  const owner = S.ownerPage;
  await owner.goto(`/trade/sell/shops/${S.shop.id}/subscribers`);
  const subscriber = owner.getByTestId('subscriber-row').filter({ hasText: S.customer.name });
  await expect(subscriber).toBeVisible();
  await expect(subscriber.getByTestId('subscriber-phone')).toHaveText(S.customer.phone);
  await expect(subscriber.getByRole('link', { name: S.customer.phone })).toHaveAttribute('href', `tel:${S.customer.phone}`);
  await expect(owner.getByTestId('subscribers-counts')).toContainText('2 subscribers · 1 shares a phone number · 1 does not');
  expect(await axe(owner, '[data-testid="subscribers-panel"]', 'subscribers-desktop-light'), 'axe: subscribers').toEqual([]);
  await shot(owner, 'S-subscribers-full-number-desktop-light');

  // who may read it
  const staffApi = await commerceApi(S.staff);
  expect(await answer(await staffApi.get(`shops/${S.shop.id}/subscribers`))).toEqual([403, 'permission-denied']);
  await staffApi.dispose();
  for (const who of [S.rival, S.customer, S.old]) {
    const refused = await subscribersOf(who, S.shop.id);
    expect(refused.status, `${who.name} is refused`).toBe(404);
    expect(leaks(refused.text, S.customer.phone)).toEqual([]);
  }
  const rival = await subscribersOf(S.rival, S.rivalShop.id);
  expect(rival.json.items).toEqual([]);                                 // another shop sees nothing of this customer
  // every disclosure is attributed — who, which shop, which subscribers — and no audit row holds a number
  const audit = fixture('audit', S.shop.id);
  const served = audit.decisions.filter((d) => d.effect === 'performed' && d.detail?.subscribers_served?.includes(S.customer.uuid));
  expect(served.length).toBeGreaterThanOrEqual(1);
  expect(served.every((d) => d.actor === S.owner.uuid && d.role === 'owner')).toBe(true);
  expect(audit.decisions.some((d) => d.actor === S.staff.uuid && d.effect === 'refused')).toBe(true);
  expect(audit.phone_like_values).toEqual([]);
  step('subscribed', { follow_requests: follows, disclosures_attributed: served.length });
});

// ---- U: unsubscribing withdraws at once ------------------------------------------------------------------------------

test('U unsubscribing: the number is gone on the shop’s next read, and leaves the open subscribers screen without a reload', async () => {
  const owner = S.ownerPage;
  const navigations = [];
  owner.on('framenavigated', (f) => { if (f === owner.mainFrame()) navigations.push(f.url()); });
  await expect(owner.getByTestId('subscriber-row').filter({ hasText: S.customer.name })).toBeVisible();

  const page = S.customerPage;
  await page.goto(VISIBILITY);
  const mine = page.locator(`[data-testid="pv-visible"][data-shop-id="${S.shop.id}"]`);
  const [gone] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'DELETE' && /\/follow$/.test(new URL(r.url()).pathname)),
    mine.getByTestId('pv-unsubscribe').click(),
  ]);
  expect(gone.status()).toBe(200);
  const unsubscribedAt = Date.now();
  // the shop's very next read (asked the moment the unsubscribe answered)
  const next = await subscribersOf(S.owner, S.shop.id);
  expect(next.json.items.map((i) => i.name)).not.toContain(S.customer.name);
  expect(leaks(next.text, S.customer.phone)).toEqual([]);
  step('unsubscribed', { next_read_ms_after: Date.now() - unsubscribedAt, sharing_count: next.json.sharing_count });
  await expect(page.getByTestId('pv-message')).toContainText('It can no longer see your phone number.');
  await expect(mine).toHaveCount(0);
  await expect(page.getByTestId('pv-visible-empty')).toBeVisible();

  // the screen the Owner has open: the row leaves on its own poll — no reload, no navigation
  await expect(owner.getByTestId('subscriber-row').filter({ hasText: S.customer.name })).toHaveCount(0, POLL);
  await expect(owner.getByText(S.customer.phone)).toHaveCount(0);
  expect(navigations, 'the Owner’s page did not navigate or reload').toEqual([]);
  expect(await owner.evaluate((phone) => document.body.innerText.includes(phone), S.customer.phone)).toBe(false);
  await shot(owner, 'U-subscribers-after-unsubscribe-desktop-light');
  // the order still shows the MASKED number (the transaction stands; the subscription is what was withdrawn)
  const ownerApi = await commerceApi(S.owner);
  const order = await ok(await ownerApi.get(`shops/${S.shop.id}/shop-orders/${S.order.id}`));
  await ownerApi.dispose();
  expect(order.buyer_contact).toEqual({ name: S.customer.name, phone_masked: S.masked });
  await page.goto(storefront(S.shop));
  await expect(page.getByTestId('storefront-follow')).toHaveText('Follow');
});

// ---- B: blocking -------------------------------------------------------------------------------------------------------

test('B blocking the shop: it is served nothing, it cannot be followed again while blocked, and unblocking does not bring the number back', async () => {
  const page = S.customerPage;
  // subscribed again (a NEW subscription, a NEW notice, a second notification)
  await page.getByTestId('storefront-follow').click();
  await page.getByTestId('phone-notice-confirm').click();
  await expect(page.getByTestId('storefront-follow')).toHaveText('Following');
  expect((await subscribersOf(S.owner, S.shop.id)).text).toContain(S.customer.phone);
  expect(await inbox(S.customer)).toHaveLength(2);

  await page.goto(VISIBILITY);
  const mine = page.locator(`[data-testid="pv-visible"][data-shop-id="${S.shop.id}"]`);
  await mine.getByTestId('pv-block').click();
  const confirm = page.getByTestId('pv-block-dialog');
  await expect(page.getByRole('dialog', { name: `Block ${S.shop.name}?` })).toBeVisible();
  await expect(page.getByTestId('pv-block-cancel')).toBeFocused();
  expect(await axe(page, '[data-testid="pv-block-dialog"]', 'block-dialog-desktop-light'), 'axe: the block dialog').toEqual([]);
  await shot(page, 'B-block-dialog-desktop-light');
  await page.keyboard.press('Escape');                                   // Escape blocks nothing
  await expect(confirm).toHaveCount(0);
  expect((await subscribersOf(S.owner, S.shop.id)).text).toContain(S.customer.phone);
  await mine.getByTestId('pv-block').click();
  const [blocked] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'PUT' && /\/shopfloor\/me\/blocks\//.test(new URL(r.url()).pathname)),
    page.getByTestId('pv-block-confirm').click(),
  ]);
  expect(blocked.status()).toBe(200);
  // the shop's next read
  const next = await subscribersOf(S.owner, S.shop.id);
  expect(leaks(next.text, S.customer.phone)).toEqual([]);
  await expect(page.getByTestId('pv-message')).toContainText(`You blocked ${S.shop.name}`);
  await expect(mine).toHaveCount(0);
  const row = page.locator(`[data-testid="pv-blocked"][data-shop-id="${S.shop.id}"]`);
  await expect(row).toContainText(S.shop.name);
  await shot(page, 'B-blocked-desktop-light');

  // no silent re-subscription: the API refuses, and the storefront says why — nothing is created
  const api = await commerceApi(S.customer);
  expect(await answer(await api.post(`shops/${S.shop.id}/follow`, { data: { follow: true, phone_notice_version: '2026-12-22' } }))).toEqual([409, 'shop-blocked']);
  expect(await answer(await api.post(`shops/${S.shop.id}/follow`))).toEqual([409, 'phone-notice-required']);   // the released toggle
  expect((await ok(await api.get(`shops/${S.shop.id}/profile`))).following).toBe(false);
  await page.goto(storefront(S.shop));
  await page.getByTestId('storefront-follow').click();
  await page.getByTestId('phone-notice-confirm').click();
  await expect(page.getByTestId('phone-notice-error')).toContainText('You have blocked this shop');
  await shot(page, 'B-follow-refused-while-blocked-desktop-light');
  await page.getByTestId('phone-notice-cancel').click();
  await expect(page.getByTestId('storefront-follow')).toHaveText('Follow');
  expect(leaks((await subscribersOf(S.owner, S.shop.id)).text, S.customer.phone)).toEqual([]);
  expect(await inbox(S.customer)).toHaveLength(2);                       // the refused attempt notified nobody

  // unblock: still nothing — the old consent does not come back
  await page.goto(VISIBILITY);
  await row.getByTestId('pv-unblock').click();
  await expect(page.getByTestId('pv-message')).toContainText('still cannot see your phone number unless you subscribe to it again');
  await expect(row).toHaveCount(0);
  await expect(page.getByTestId('pv-visible-empty')).toBeVisible();
  expect(leaks((await subscribersOf(S.owner, S.shop.id)).text, S.customer.phone)).toEqual([]);
  expect((await ok(await api.get(`shops/${S.shop.id}/profile`))).following).toBe(false);
  await api.dispose();
  step('blocked-and-unblocked');
});

// ---- E: a subscription that predates the rule ------------------------------------------------------------------------

test('E a subscription made before the rule shows the shop nothing until its follower accepts the one-time prompt', async ({ browser }) => {
  // the shop: that follower is counted, never listed
  const before = await subscribersOf(S.owner, S.shop.id);
  expect(before.json.items.map((i) => i.name)).not.toContain(S.old.name);
  expect(before.json.subscriber_count).toBeGreaterThanOrEqual(1);
  expect(leaks(before.text, S.old.phone)).toEqual([]);

  S.oldContext = await consentedContext(browser, { ...locatedAt(S.point) });
  const page = await S.oldContext.newPage();
  watch(page, 'old', []);
  await signInViaUi(page, S.old);
  await page.goto('/trade');
  const prompt = page.getByTestId('phone-visibility-prompt');
  await expect(prompt).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'Shops you follow and your phone number' })).toBeVisible();
  await expect(prompt).toContainText('none of them can see your number');
  const entry = prompt.locator(`[data-testid="pv-prompt-shop"][data-shop-id="${S.shop.id}"]`);
  await expect(entry).toContainText(S.shop.name);
  await expect(entry.getByRole('button', { name: `Keep following — they can see my number: ${S.shop.name}` })).toBeVisible();
  await expect(entry.getByRole('button', { name: `Unfollow ${S.shop.name}` })).toBeVisible();
  expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="phone-visibility-prompt"]'))).toBe(true);
  expect(await axe(page, '[data-testid="phone-visibility-prompt"]', 'existing-prompt-desktop-light'), 'axe: the one-time prompt').toEqual([]);
  await shot(page, 'E-existing-prompt-desktop-light');
  // told of the change, once — in the inbox
  const told = await inbox(S.old);
  expect(told).toHaveLength(1);
  expect(told[0].title).toBe('Shops you follow and your phone number');
  expect(told[0].link).toBe(VISIBILITY);
  // "Decide later" (Escape): nothing changes, and it does not come back in this session
  await page.keyboard.press('Escape');
  await expect(prompt).toHaveCount(0);
  expect(leaks((await subscribersOf(S.owner, S.shop.id)).text, S.old.phone)).toEqual([]);
  await page.goto('/trade');
  await page.waitForLoadState('networkidle');
  await expect(prompt).toHaveCount(0);

  // the same choice is on "Who can see my number"
  await page.goto(VISIBILITY);
  const undecided = page.locator(`[data-testid="pv-undecided"][data-shop-id="${S.shop.id}"]`);
  await expect(undecided).toContainText('cannot see your number');
  await expect(page.getByTestId('pv-visible-empty')).toBeVisible();
  await shot(page, 'E-who-can-see-undecided-desktop-light');
  const [kept] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/follow$/.test(new URL(r.url()).pathname)),
    undecided.getByTestId('pv-keep').click(),
  ]);
  expect(JSON.parse(kept.request().postData())).toEqual({ follow: true, phone_notice_version: '2026-12-22', source: 'existing' });
  expect(await kept.json()).toMatchObject({ following: true, phone_visibility: 'visible' });
  await expect(page.getByTestId('pv-message')).toContainText('It can now see your phone number.');
  await expect(page.locator(`[data-testid="pv-visible"][data-shop-id="${S.shop.id}"]`)).toBeVisible();
  // now — and only now — the shop sees that follower's number; the follower was notified of it
  const after = await subscribersOf(S.owner, S.shop.id);
  expect(after.json.items.map((i) => [i.name, i.phone])).toContainEqual([S.old.name, S.old.phone]);
  expect((await inbox(S.old)).map((n) => n.title).sort()).toEqual(
    ['Shops you follow and your phone number', `${S.shop.name} can now see your phone number`].sort());
  step('existing-subscription-accepted');
});

// ---- L: layout, themes, accessibility ------------------------------------------------------------------------------

test('L the new screens at phone / tablet / desktop in both themes: nothing scrolls sideways, axe finds nothing serious, the console is clean', async ({ browser }) => {
  const VIEWPORTS = [
    ['phone', { ...devices['Pixel 5'] }],
    ['tablet', { viewport: { width: 820, height: 1180 }, hasTouch: true }],
    ['desktop', { viewport: { width: 1280, height: 800 } }],
  ];
  // the two people stay signed in as they are (their sessions of the journeys above): one sign-in each, six screens
  const oldState = await S.oldContext.storageState();
  const ownerState = await S.ownerContext.storageState();
  for (const theme of ['light', 'sunset']) {
    for (const [name, options] of VIEWPORTS) {
      const tag = `${name}-${theme}`;
      // the follower ("old": one shop can see the number) — who can see my number, and the notice on another shop
      const ctx = await consentedContext(browser, { ...options, ...locatedAt(S.point), storageState: oldState });
      if (theme === 'sunset') await ctx.addInitScript(() => { try { window.localStorage.setItem('weespas_theme', 'sunset'); } catch { /* */ } });
      const page = await ctx.newPage();
      watch(page, `old-${tag}`, []);
      await page.goto(VISIBILITY);
      if (theme === 'sunset') await expect(page.locator('html')).toHaveAttribute('data-theme', 'sunset');
      await expect(page.locator(`[data-testid="pv-visible"][data-shop-id="${S.shop.id}"]`)).toBeVisible();
      await expectNoSidewaysScroll(page, `who can see my number (${tag})`);
      expect(await axe(page, '[data-testid="phone-visibility-page"]', `visibility-page-${tag}`), `axe: who can see my number (${tag})`).toEqual([]);
      await shot(page, `L-who-can-see-${tag}`);
      await page.goto(storefront(S.rivalShop));
      await page.getByTestId('storefront-follow').click();
      await expect(page.getByTestId('phone-notice-body')).toBeVisible();
      await expectNoSidewaysScroll(page, `the notice (${tag})`);
      const box = await page.getByTestId('phone-notice-dialog').boundingBox();
      const view = page.viewportSize();
      expect(box.x >= 0 && box.x + box.width <= view.width + 1 && box.y >= 0, `the notice fits the screen (${tag})`).toBe(true);
      for (const id of ['phone-notice-cancel', 'phone-notice-confirm']) {
        const b = await page.getByTestId(id).boundingBox();
        expect(b.y + b.height, `${id} is on the screen (${tag})`).toBeLessThanOrEqual(view.height + 1);
        expect(b.height, `${id} is a comfortable target (${tag})`).toBeGreaterThanOrEqual(34);
      }
      expect(await axe(page, '[data-testid="phone-notice-dialog"]', `notice-dialog-${tag}`), `axe: the notice (${tag})`).toEqual([]);
      await shot(page, `L-notice-${tag}`);
      await page.getByTestId('phone-notice-cancel').click();
      await expect(page.getByTestId('storefront-follow')).toHaveText('Follow');
      await ctx.close();

      // the Owner: the subscribers and the order with its masked buyer
      const octx = await browser.newContext({ ...options, storageState: ownerState });
      if (theme === 'sunset') await octx.addInitScript(() => { try { window.localStorage.setItem('weespas_theme', 'sunset'); } catch { /* */ } });
      const owner = await octx.newPage();
      watch(owner, `owner-${tag}`, []);
      await owner.goto(`/trade/sell/shops/${S.shop.id}/subscribers`);
      await expect(owner.getByTestId('subscriber-row').filter({ hasText: S.old.name })).toBeVisible();
      await expectNoSidewaysScroll(owner, `subscribers (${tag})`);
      expect(await axe(owner, '[data-testid="subscribers-panel"]', `subscribers-${tag}`), `axe: subscribers (${tag})`).toEqual([]);
      await shot(owner, `L-subscribers-${tag}`);
      await owner.goto(`/trade/sell/shops/${S.shop.id}/orders`);
      const row = owner.locator(`[data-testid="shop-order-row"][data-order-id="${S.order.id}"]`);
      await expect(row.getByTestId('buyer-phone-masked')).toHaveText(S.masked);
      await expectNoSidewaysScroll(owner, `orders (${tag})`);
      await shot(owner, `L-orders-masked-${tag}`);
      await octx.close();
    }
  }
  // nothing was subscribed by looking
  expect((await subscribersOf(S.rival, S.rivalShop.id)).json.subscriber_count).toBe(0);

  // the console: no uncaught error anywhere in this journey; the only console errors are the browser's own lines for
  // the refusals this journey provoked on purpose (409 shop-blocked / phone-notice-required)
  expect(S.evidence.pageErrors, 'uncaught page errors').toEqual([]);
  const unexpected = S.evidence.console.filter((c) => !/Failed to load resource: the server responded with a status of 409/.test(c.text));
  expect(unexpected, 'console errors').toEqual([]);
  step('layout', { screenshots: S.evidence.screenshots.length });
});
