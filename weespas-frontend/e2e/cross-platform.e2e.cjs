// @ts-check
// The cross-platform suite (M13 / WP-C13, AC-C13-3; 15 §11 item 5): ONE person, end to end, in a real browser, through
// every platform the plan names —
//
//   identity → discovery → shop floor → basket → order → payment → receipt → notification → WeeStock
//
// against the REAL services of run-auth-e2e.sh with E2E_DOWNSTREAM=1 (ci/test-e2e.sh pr): the production build of this
// frontend, the real Weespas API (session authority, shop floor, notifications inbox; 2 workers, role-separated
// PostgreSQL), the real Commerce API as `commerce_app` on its provisioned role model, the receipt outbox dispatcher (a
// production process on `commerce_sweeper`, run here one pass at a time with its own --once), Redis, disposable PostgreSQL.
// Nothing is mocked, no identity is invented, no money moves:
//
//   1 identity      the customer signs in through the sign-in screen; Weespas mints the Commerce token for the session
//   2 discovery     /trade/discover finds the shop by its name; its card opens the storefront
//   3 shop floor    "Chat with this shop": the customer writes, the shop's Manager answers in the floor console
//   4 basket        the customer adds the item on the storefront; the basket shows the SERVER's line and total
//   5 order         checkout (collection) places exactly ONE order; the customer opens it
//   6 payment       the Manager records a CASH payment in the order's Money panel (a record, not a payment provider) under
//                   a TEST-ONLY synthetic financial authority in the throwaway database (finance_test_authority.py, the
//                   mechanism of finance.e2e.cjs; withdrawn in afterAll) — default deny is restored afterwards
//   7 receipt       the customer's order page shows the receipt, NOT A TAX INVOICE
//   8 notification  the dispatcher hands the receipt event to Weespas; the customer's bell shows ONE in-app notice that
//                   carries no amount; it opens the order with the receipt
//   9 WeeStock      the shop's Owner opts in to WeesStock Markets in the seller console; the customer sees the shop on
//                   /markets; the WeeStock answers carry no identifier of the customer, the order or the receipt (the
//                   contract pe-commerce-financial-record/1 — docs/commerce/weestock-financial-record-contract.md). The
//                   opt-in is withdrawn in afterAll.
//
// Every account and shop is SYNTHETIC development data made through the real APIs. The shop side (Owner, Manager,
// catalogue) is set up through the real member routes; everything the customer does is done in the browser.
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect } = require('@playwright/test');
const { apiContext } = require('./helpers.cjs');
const {
  DOWNSTREAM, COMMERCE, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, recordCommerce,
  clickAndWait, unitsIn, allKeys, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/WT6lzcAAAAASUVORK5CYII=', 'base64');
const TAG = `Xp${crypto.randomBytes(3).toString('hex')}`;
const PRICE = 85000;                                     // KES 850, whole units
const S = { calls: [], steps: [] };
const step = (name, detail = {}) => S.steps.push({ step: name, at: new Date().toISOString(), ...detail });
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });

/** Record / withdraw the TEST-ONLY synthetic financial authority in the throwaway Commerce database. */
function testAuthority(action) {
  const python = process.env.COMMERCE_PYTHON;
  const port = process.env.E2E_PG_PORT;
  if (!python || !port) throw new Error('COMMERCE_PYTHON and E2E_PG_PORT must be exported to this run (see the launcher)');
  return execFileSync(python, [path.join(__dirname, 'finance_test_authority.py'), action, port, 'commerce_e2e'],
    { encoding: 'utf8', env: { ...process.env, COMMERCE_ENV: 'development' }, stdio: ['ignore', 'pipe', 'pipe'] });
}

/** One pass of the receipt outbox dispatcher — the production process (python -m PE.commerce.services.receipt_outbox
 *  --once: the same `_tick` its loop runs), on the background-job credential `commerce_sweeper` of THIS throwaway
 *  stack, delivering to THIS stack's Weespas with Commerce's own service secret. Run from an empty directory so no
 *  `.env` file is read. Returns the tick's summary (JSON printed by the CLI). */
function dispatchReceipts() {
  const python = process.env.COMMERCE_PYTHON;
  const pg = process.env.E2E_PG_PORT;
  const api = process.env.E2E_API_URL;
  const secret = process.env.COMMERCE_INTROSPECTION_SECRET;
  if (!python || !pg || !api || !secret) {
    throw new Error('COMMERCE_PYTHON, E2E_PG_PORT, E2E_API_URL and COMMERCE_INTROSPECTION_SECRET must be exported to this run (see the launcher)');
  }
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'xp-dispatch-'));
  try {
    return execFileSync(python, ['-m', 'PE.commerce.services.receipt_outbox', '--once'], {
      cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], env: {
        ...process.env, COMMERCE_ENV: 'development',
        DATABASE_URL: `postgresql+psycopg2://commerce_app@127.0.0.1:${pg}/commerce_e2e`,
        COMMERCE_SWEEPER_DATABASE_URL: `postgresql+psycopg2://commerce_sweeper@127.0.0.1:${pg}/commerce_e2e`,
        WEESPAS_URL: new URL(api).origin, WEESPAS_INTROSPECTION_SECRET: secret,
      },
    }).trim();
  } finally {
    fs.rmSync(cwd, { recursive: true, force: true });
  }
}

async function signedIn(browser, person, who, options = {}) {
  const context = await browser.newContext(options);
  await context.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  const page = await context.newPage();
  recordCommerce(page, who, S.calls, { bodies: true });
  await signInViaUi(page, person);
  return { context, page };
}

test.beforeAll(async () => {
  S.owner = await makePerson('xp-owner');
  S.manager = await makePerson('xp-manager');
  S.customer = await makePerson('xp-customer');
  S.point = newPoint();
  S.business = await createBusiness(S.owner, `${TAG} Duka`, 1, S.point);
  S.shop = S.business.shops[0];
  const owner = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  await ok(await owner.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '23:59' })) } }));
  S.itemTitle = `${TAG} Kikapu`;
  const item = await ok(await owner.post(`${s}/catalogue/items`, { data: { title: S.itemTitle, price_cents: PRICE, stock_qty: 12 } }), 201);
  await ok(await owner.post(`${s}/catalogue/items/${item.id}/publish`, { data: {} }));
  S.item = item.id;
  // The Owner appoints the shop's Manager; the Manager accepts with their own token.
  const invitation = await ok(await owner.post(`businesses/${S.business.id}/invitations`,
    { data: { invitee_user_uuid: S.manager.uuid, role: 'manager', shop_id: S.shop.id } }), 201);
  await owner.dispose();
  const manager = await commerceApi(S.manager);
  await ok(await manager.post(`me/invitations/${invitation.invitation_id}/accept`), 201);
  await manager.dispose();
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  let withdrawn = 'not attempted (no authority was granted)';
  if (S.granted) {
    try { withdrawn = testAuthority('withdraw').trim(); } catch (err) { withdrawn = `FAILED: ${err.stderr || err.message}`; }
  }
  let unlisted = 'not attempted (never listed)';
  if (S.listed) {
    const owner = await commerceApi(S.owner);
    const res = await owner.post('weesstock/me/listing', { data: { listed: false } });
    unlisted = `${res.status()}`;
    await owner.dispose();
  }
  for (const key of ['customerContext', 'managerContext', 'ownerContext']) await S[key]?.close();
  writeEvidence(`cross-platform-${testInfo.project.name}.json`, {
    tag: TAG, shop_id: S.shop?.id, order_id: S.order?.id ?? null, receipt_id: S.receiptId ?? null,
    authority_granted: S.granted ?? null, authority_withdrawn: withdrawn, weesstock_unlisted: unlisted,
    steps: S.steps, calls: S.calls.map(({ body, ...rest }) => rest),
  });
  // The stack is shared with the other journeys (finance.e2e.cjs starts from default deny): leaving the TEST-ONLY
  // authority or the opt-in behind is a failure of this journey, not a detail.
  if (S.granted) expect(withdrawn).toMatch(/^withdraw: owner decision #\d+ recorded in commerce_e2e/);
  if (S.listed) expect(unlisted).toBe('200');
});

// ---- 1 identity ---------------------------------------------------------------------------------------------------
test('1 identity: the customer signs in; Weespas mints the Commerce token for this session', async ({ browser }) => {
  const minted = [];
  const ctx = S.customerContext = await consentedContext(browser, locatedAt(S.point));
  await ctx.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  const page = S.customerPage = await ctx.newPage();
  recordCommerce(page, 'customer', S.calls, { bodies: true });
  page.on('response', (res) => { if (res.url().endsWith('/commerce/session-token')) minted.push(res.status()); });
  await signInViaUi(page, S.customer);
  await page.goto('/trade/discover');
  await expect.poll(() => minted.filter((s) => s === 200).length, { message: 'the page minted a Commerce token' }).toBeGreaterThan(0);
  // the Commerce identity the page acts with is the signed-in person's own (Commerce resolves it from the token)
  await expect.poll(() => S.calls.filter((c) => c.who === 'customer' && c.status === 200).length).toBeGreaterThan(0);
  expect(S.calls.filter((c) => c.who === 'customer' && c.status === 401)).toEqual([]);
  step('identity', { commerce_tokens_minted: minted.length });
});

// ---- 2 discovery --------------------------------------------------------------------------------------------------
test('2 discovery: the shop is found by name on /trade/discover and its card opens the storefront', async () => {
  const page = S.customerPage;
  await page.getByTestId('discover-q').fill(TAG);
  const [answer] = await Promise.all([
    page.waitForResponse((r) => r.url().startsWith(`${COMMERCE}/api/v1/discovery/shops`) && r.request().method() === 'GET'),
    page.getByTestId('discover-search').click(),
  ]);
  expect(answer.status()).toBe(200);
  const card = page.locator(`[data-testid="discover-shop"][data-shop="${S.shop.id}"]`).first();
  await expect(card).toBeVisible({ timeout: 30_000 });
  const body = await answer.json();
  const mine = body.shops.find((c) => c.shop_id === S.shop.id);
  expect(mine, 'the discovery answer lists the shop').toBeTruthy();
  // discovery publishes no private field and none of the owner's identity (15 §14.2)
  expect([...allKeys(body)].filter((k) => /^(stock_qty|supplier.*|owner_user_uuid|user_uuid|registration.*)$/.test(k))).toEqual([]);
  expect(JSON.stringify(body)).not.toContain(S.owner.uuid);
  const provenance = await card.getByTestId('discover-provenance').allInnerTexts();
  step('discovery', { cards: body.shops.length, provenance_labels: provenance });
  await card.getByTestId('discover-open').click();
  await expect(page).toHaveURL(new RegExp(`/shop/[^?]+\\?branch=${S.shop.id}$`));
  await expect(page.getByTestId('storefront')).toBeVisible();
  await expect(page.getByRole('heading', { level: 1, name: S.shop.name })).toBeVisible();
  S.shopUrl = page.url();
});

// ---- 3 shop floor -------------------------------------------------------------------------------------------------
test('3 shop floor: the customer opens a chat with the shop; the shop’s Manager answers from the floor console', async ({ browser }) => {
  const page = S.customerPage;
  const opened = page.waitForResponse((r) => /\/shopfloor\/shops\/[^/]+\/conversation$/.test(new URL(r.url()).pathname) && r.request().method() === 'POST');
  await page.getByTestId('sf-chat-launcher').click();
  expect((await opened).status()).toBeLessThan(300);
  const win = page.getByTestId('sf-window');
  await expect(win).toHaveAttribute('data-state', 'expanded');
  await expect(win).toContainText(S.shop.name);
  const question = `${TAG}: is the kikapu in stock?`;
  await win.getByTestId('sf-message-input').fill(question);
  await win.getByTestId('sf-message-input').press('Enter');
  await expect(win.locator('[data-testid="sf-message"][data-from="customer"]').last()).toContainText(question);

  const manager = await signedIn(browser, S.manager, 'manager');
  S.managerContext = manager.context;
  S.managerPage = manager.page;
  await manager.page.goto(`/trade/sell/shops/${S.shop.id}/floor`);
  await expect(manager.page.getByTestId('sfc-root')).toBeVisible();
  const conversation = manager.page.getByTestId('sfc-conversation').first();
  await expect(conversation).toBeVisible({ timeout: 30_000 });
  await conversation.click();
  const thread = manager.page.getByTestId('sfc-thread');
  await expect(thread.locator('[data-testid="sf-message"][data-from="customer"]').last()).toContainText(question);
  // the shop sees a pseudonym, never the customer's name or phone (OD-36 interim default)
  await expect(manager.page.getByTestId('sfc-customer-card')).not.toContainText(S.customer.name);
  await expect(manager.page.getByTestId('sfc-customer-card')).not.toContainText(S.customer.phone);
  await thread.getByTestId('sf-message-input').fill('Ndio — two left, karibu!');
  await thread.getByTestId('sf-send').click();
  const reply = win.locator('[data-testid="sf-message"][data-from="shop"]').last();
  await expect(reply).toContainText('two left', { timeout: 15_000 });
  await expect(reply).toContainText(S.manager.name);
  step('shop-floor', { customer_message: 'delivered', shop_reply: 'shown' });
  await page.getByTestId('sf-window-minimise').click();
  await expect(win).toHaveAttribute('data-state', 'minimised');
});

// ---- 4 basket -----------------------------------------------------------------------------------------------------
test('4 basket: the customer adds the item on the storefront; line and total are the server’s', async () => {
  const page = S.customerPage;
  const card = page.locator(`[data-testid="shop-item"][data-item-id="${S.item}"]`);
  await expect(card).toBeVisible();
  const add = await clickAndWait(page, card.getByTestId('item-add'), 'PUT', /\/basket\/items$/);
  expect(add.status()).toBe(200);
  expect(Object.keys(add.request().postDataJSON()).sort()).toEqual(['listing_id', 'quantity', 'variant_id']);   // never a price
  const more = await clickAndWait(page, card.getByTestId('stepper-more'), 'PUT', /\/basket\/items$/);
  expect(more.status()).toBe(200);
  await expect(page.getByTestId('basket-line')).toHaveCount(1);
  const api = await commerceApi(S.customer);
  const basket = await ok(await api.get(`shops/${S.shop.id}/basket`));
  await api.dispose();
  expect(basket.lines.map((l) => [l.title, l.quantity, l.unit_price_cents])).toEqual([[S.itemTitle, 2, PRICE]]);
  expect(basket.total_cents).toBe(2 * PRICE);
  expect(unitsIn(await page.getByTestId('basket-total').innerText())).toBe(basket.total_cents / 100);
  step('basket', { lines: 1, total_cents: basket.total_cents });
});

// ---- 5 order ------------------------------------------------------------------------------------------------------
test('5 order: checkout places exactly ONE order; the customer opens it', async () => {
  const page = S.customerPage;
  const collection = page.getByRole('radio', { name: 'Collection' });
  if (await collection.count()) await collection.check();
  const placed = await clickAndWait(page, page.getByTestId('basket-checkout'), 'POST', /\/basket\/checkout$/);
  expect(placed.status(), await placed.text()).toBe(201);
  expect(placed.request().headers()['idempotency-key'], 'the checkout carried an Idempotency-Key').toBeTruthy();
  expect(placed.request().postDataJSON()).not.toHaveProperty('total_cents');
  S.order = await placed.json();
  expect([S.order.fulfilment_status, S.order.financial_state, S.order.total_cents]).toEqual(['placed', 'none', 2 * PRICE]);
  await expect(page.getByTestId('order-placed')).toContainText('No payment was taken');
  await page.getByTestId('order-placed-open').click();
  await expect(page).toHaveURL(new RegExp(`/trade/orders/${S.order.id}$`));
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  await expect(page.getByTestId('customer-receipt')).toHaveCount(0);           // nothing paid yet: no receipt
  const api = await commerceApi(S.customer);
  expect((await ok(await api.get('me/shop-orders'))).items.map((o) => o.id)).toEqual([S.order.id]);
  await api.dispose();
  step('order', { order_id: S.order.id, total_cents: S.order.total_cents });
});

// ---- 6 payment ----------------------------------------------------------------------------------------------------
test('6 payment: the Manager records a cash payment in the order’s Money panel (TEST-ONLY authority; no money moves)', async () => {
  S.granted = testAuthority('grant').trim();
  expect(S.granted).toMatch(/^grant: owner decision #\d+ recorded in commerce_e2e \(SYNTHETIC test Owner key /);
  const page = S.managerPage;
  await page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  await page.locator(`[data-testid="shop-order-row"][data-order-id="${S.order.id}"]`).getByTestId('shop-order-open').click();
  const money = page.getByTestId('order-money');
  await expect(money).toBeVisible();
  await expect(money.getByTestId('finance-policy-label')).toContainText('approved financial authority');
  await money.locator('[data-testid="money-open"][data-action="cash"]').click();
  await expect(money.getByTestId('money-amount-fixed')).toContainText('KES 1,700');
  const [paid] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/payments\/cash$/.test(new URL(r.url()).pathname)),
    money.getByTestId('money-submit').click(),
  ]);
  expect(paid.status(), await paid.text()).toBe(201);
  expect(paid.request().headers()['idempotency-key']).toBeTruthy();
  const written = await paid.json();
  expect([written.replayed, written.record.record_type, written.record.method, written.record.amount_cents, written.financial.financial_state])
    .toEqual([false, 'payment', 'cash', 2 * PRICE, 'settled']);
  expect(written.settlement.commission_status).toBe('not_assessed');
  await expect(money.getByTestId('finance-state')).toContainText('Paid and settled');
  S.receiptId = written.receipt.id;
  await expect(money.getByTestId('shop-receipt')).toHaveAttribute('data-receipt-id', S.receiptId);
  // exactly one payment write left the browser
  expect(S.calls.filter((c) => c.who === 'manager' && c.method === 'POST' && /\/payments\/cash$/.test(c.path))).toHaveLength(1);
  step('payment', { method: 'cash', amount_cents: written.record.amount_cents, receipt_id: S.receiptId });
});

// ---- 7 receipt ----------------------------------------------------------------------------------------------------
test('7 receipt: the customer’s order page shows the receipt — NOT A TAX INVOICE', async () => {
  const page = S.customerPage;
  await page.reload();
  const receipt = page.getByTestId('customer-receipt');
  await expect(receipt).toBeVisible();
  await expect(receipt).toHaveAttribute('data-receipt-id', S.receiptId);
  await expect(receipt.getByTestId('receipt-tax-notice-top')).toHaveText('NOT A TAX INVOICE');
  await expect(receipt.getByTestId('receipt-total')).toContainText('KES 1,700');
  await expect(receipt).not.toContainText(S.manager.uuid);
  step('receipt', { receipt_id: S.receiptId });
});

// ---- 8 notification -----------------------------------------------------------------------------------------------
test('8 notification: the dispatcher files ONE in-app notice; the bell shows it without the amount; it opens the receipt', async () => {
  // Delivery is asynchronous by design: the payment committed the receipt AND its outbox event; nothing reached the
  // inbox yet. The dispatcher (a separate process in production) runs one pass here.
  const weespas = await apiContext(S.customer.token);
  const receiptNotices = async () => (await ok(await weespas.get('notifications'))).filter((n) => n.kind === 'commerce_receipt');
  expect(await receiptNotices()).toEqual([]);
  S.dispatch = [dispatchReceipts()];
  await expect.poll(async () => (await receiptNotices()).length, {
    message: `the receipt notice reached the customer's inbox (dispatcher: ${S.dispatch.join(' | ')})`, timeout: 15_000,
  }).toBe(1);
  // a second pass delivers nothing more: the event is done, the inbox still holds exactly one notice
  S.dispatch.push(dispatchReceipts());
  expect(await receiptNotices()).toHaveLength(1);
  const [notice] = await receiptNotices();
  await weespas.dispose();
  expect(notice.title).toContain(S.business.name);            // the trading name; no amount, no item
  expect(notice.link).toBe(`/trade/orders/${S.order.id}`);
  const preview = `${notice.title} ${notice.body}`;
  expect(preview).not.toMatch(/KES|1,700|1700|17\.00/);                   // a preview never carries the amount (AC-C10-5)
  expect(preview).not.toContain(S.itemTitle);
  // the Owner sees the delivery recorded on the receipt
  const owner = await commerceApi(S.owner);
  const receipts = await ok(await owner.get(`shops/${S.shop.id}/shop-receipts`));
  await owner.dispose();

  const page = S.customerPage;
  await page.goto('/trade');
  const bell = page.getByRole('button', { name: /^Notifications \(\d+ unread\)$/ });
  await expect(bell).toBeVisible({ timeout: 20_000 });
  await bell.click();
  const panel = page.getByRole('dialog', { name: 'Notifications' });
  const item = panel.locator('.notif__item').filter({ hasText: notice.title });
  await expect(item).toHaveCount(1);
  await item.click();
  await expect(page).toHaveURL(new RegExp(`/trade/orders/${S.order.id}$`));
  await expect(page.getByTestId('customer-receipt')).toHaveAttribute('data-receipt-id', S.receiptId);
  step('notification', {
    kind: notice.kind, title: notice.title, link: notice.link, dispatcher_passes: S.dispatch,
    delivery_state: receipts.items?.find?.((r) => r.id === S.receiptId)?.delivery?.state ?? null,
  });
});

// ---- 9 WeeStock ---------------------------------------------------------------------------------------------------
test('9 WeeStock: the Owner opts in on the seller console; the customer sees the shop on Markets; no customer, order or receipt identifier in WeeStock', async ({ browser }) => {
  const owner = await signedIn(browser, S.owner, 'owner');
  S.ownerContext = owner.context;
  await owner.page.goto('/trade/sell');
  const toggle = owner.page.getByTestId('weesstock-listed');
  await expect(toggle).toBeEnabled({ timeout: 30_000 });
  await expect(toggle).not.toBeChecked();
  // The switch is CONTROLLED by the server's answer (WeesStockCard: `checked` is the listing the service returns), so
  // it turns on only once the POST answered — a click, then the server's state, not Playwright's check() (which
  // demands the state change synchronously with the click).
  S.listed = true;                                       // from here on afterAll withdraws the opt-in
  const [listed] = await Promise.all([
    owner.page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/weesstock/me/listing')),
    toggle.click(),
  ]);
  expect(listed.status(), await listed.text()).toBe(200);
  expect(await listed.json()).toEqual({ listed: true });
  await expect(toggle).toBeChecked();

  const page = S.customerPage;
  const [market] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/weesstock/markets') && r.request().method() === 'GET'),
    page.goto('/markets'),
  ]);
  expect(market.status()).toBe(200);
  const row = page.getByTestId('market-row').filter({ hasText: S.business.name });
  await expect(row.first()).toBeVisible({ timeout: 30_000 });
  const body = await market.json();
  const entry = body.entries.find((e) => e.seller_id === S.shop.sellerId);
  expect(entry, 'the consenting seller is on the market').toBeTruthy();
  // the contract: aggregates only — nothing that names the customer, the order or the receipt
  const text = JSON.stringify(body);
  for (const secret of [S.customer.uuid, S.customer.id, S.order.id, S.receiptId]) expect(text).not.toContain(String(secret));
  expect([...allKeys(body)].filter((k) => /^(buyer_uuid|actor_user_uuid|correlation_id|delegation_id|lines|issued_by)$/.test(k))).toEqual([]);
  // the market detail of the shop opens from its row
  await row.first().click();
  await expect(page).toHaveURL(new RegExp(`/markets/${S.shop.sellerId}$`));
  step('weesstock', { listed: true, entry_revenue_cents: entry.revenue_cents ?? null, entry_score: entry.score ?? null });
});
