// Closed-shop order acceptance (Owner instruction of 2026-12-20; docs/commerce/shop-operations.md §9.7) — from
// signed-in browsers against the REAL services (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built app, the real
// Weespas API, the real Commerce API as `commerce_app`, the order-acceptance worker on `commerce_sweeper`, disposable
// PostgreSQL). Nothing is mocked; every person signs up through Weespas (shop-ops-helpers.cjs).
//
// "Shops that are closed should not receive an order unless the owner accepts the order within five minutes. If a
//  shop is closed they have up to 5 minutes to accept an order before the order is automatically cancelled. When an
//  order is cancelled you must notify the buyer who made the order."
//
//   (1) a shop that is CLOSED now (the server's evaluation: closed days around today); the customer places an order
//       in the storefront → the order page says it waits for the shop, by when, with a countdown;
//   (2) the owner sees it first in the Orders section, with its countdown, and accepts it → the customer's page shows
//       it accepted (the order continues normally);
//   (3) a second order is left alone: when the window ends (shortened for this stack ONLY through its configuration —
//       E2E_CLOSED_SHOP_ACCEPTANCE_SECONDS, run-auth-e2e.sh; production refuses anything but 300 s) the system cancels
//       it — nobody has the page open — the customer sees the reason, and a notification is in the customer's bell.
// Desktop and phone (the `release` tier runs both projects); nothing extends past a phone's width.
const crypto = require('crypto');
const { test, expect } = require('@playwright/test');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, ok, createBusiness, signInViaUi, expectNoSidewaysScroll,
  writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { evidence: {} };
const REASON = 'The shop was closed and did not accept within 5 minutes';
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });

/** The shop-local calendar date `offset` days from now, in the shop's IANA zone. */
function localDate(timeZone, offset) {
  const d = new Date(Date.now() + offset * 86_400_000);
  return new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(d);
}

test.beforeAll(async () => {
  for (const tag of ['owner', 'customer']) S[tag] = await makePerson(`closed-${tag}`);
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Usiku', 1, S.point);
  S.shop = S.business.shops[0];
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  // CLOSED now: closed exceptions on yesterday, today and tomorrow (shop-local), no weekly schedule — a configured
  // shop the server evaluates as closed (not "unknown").
  const tz = (await ok(await api.get(`${s}/hours`))).timezone;
  for (const offset of [-1, 0, 1]) {
    await ok(await api.put(`${s}/hours/exceptions/${localDate(tz, offset)}`, { data: { closed: true, note: 'e2e: closed' } }));
  }
  const hours = await ok(await api.get(`${s}/hours`));
  expect(hours.status.state).toBe('closed');
  S.window = hours.acceptance_window_seconds;
  expect(S.window, 'the stack shortened the window through its configuration').toBeLessThan(300);
  S.item = { title: `E2E Night tea ${crypto.randomBytes(3).toString('hex')}` };
  S.item.id = (await ok(await api.post(`${s}/catalogue/items`, { data: { title: S.item.title, price_cents: 25000, stock_qty: 20 } }), 201)).id;
  await ok(await api.post(`${s}/catalogue/items/${S.item.id}/publish`, { data: {} }));
  await api.dispose();
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  for (const key of ['customerContext', 'ownerContext']) await S[key]?.close();
  writeEvidence(`closed-shop-orders-${testInfo.project.name}.json`, S.evidence);
});

test('(1)+(2) a closed shop: the customer\'s order waits with a countdown; the owner accepts it in the Orders section', async ({ browser }, testInfo) => {
  // the owner is signed in first, ready to act within the window
  S.ownerContext = await browser.newContext();
  const ownerPage = await S.ownerContext.newPage();
  await signInViaUi(ownerPage, S.owner);
  S.customerContext = await consentedContext(browser, locatedAt(S.point));
  const page = S.customerPage = await S.customerContext.newPage();
  await signInViaUi(page, S.customer);

  // the storefront says closed (the server's evaluation); the customer orders anyway
  await page.goto(`/trade/shops/${S.shop.id}`);
  await expect(page.getByTestId('storefront')).toBeVisible();
  await expect(page.getByTestId('open-status')).toHaveAttribute('data-state', 'closed');
  const card = page.locator(`[data-testid="shop-item"][data-item-id="${S.item.id}"]`);
  await card.getByTestId('item-add').click();
  await expect(card.getByTestId('stepper-quantity')).toHaveText('1');
  if (!(await page.getByTestId('basket-checkout').isVisible())) await page.getByTestId('basket-bar').click();   // phone: the basket sheet
  // told BEFORE ordering: the basket says the shop is closed and has the window to accept (ClosedShopNotice)
  const notice = page.getByTestId('closed-shop-notice');
  await expect(notice).toBeVisible();
  await expect(notice).toContainText('This shop is closed right now');
  expect(Number(await notice.getAttribute('data-window-seconds'))).toBeGreaterThan(0);
  const collection = page.getByRole('radio', { name: 'Collection' });
  if (await collection.count()) await collection.check();
  const [placed] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/basket\/checkout$/.test(r.url())),
    page.getByTestId('basket-checkout').click(),
  ]);
  expect(placed.status()).toBe(201);
  const order = await placed.json();
  S.first = order.id;
  expect(order.fulfilment_status).toBe('placed');
  expect(order.acceptance.state).toBe('awaiting');
  expect(order.acceptance.window_seconds).toBe(S.window);
  await page.getByTestId('order-placed-open').click();
  await expect(page).toHaveURL(new RegExp(`/trade/orders/${order.id}$`));

  // the customer: waiting for the shop, by when, counting down from the server's deadline
  const status = page.getByTestId('acceptance-status');
  await expect(status).toHaveAttribute('data-state', 'awaiting');
  await expect(status).toContainText('Waiting for the shop to accept');
  await expect(page.getByTestId('acceptance-explainer')).toContainText('this order is cancelled automatically');
  const t1 = await page.getByTestId('acceptance-countdown').innerText();
  expect(t1).toMatch(/^\d+:\d\d$/);
  await expect.poll(async () => page.getByTestId('acceptance-countdown').innerText(), { timeout: 5_000 }).not.toBe(t1);
  await expectNoSidewaysScroll(page, 'the order waiting for the shop');
  await page.screenshot({ path: testInfo.outputPath('customer-awaiting.png'), fullPage: true });

  // the owner: first in the Orders section, with its countdown and what happens at zero → Accept
  await ownerPage.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  const queue = ownerPage.getByTestId('awaiting-orders');
  await expect(queue).toBeVisible({ timeout: 20_000 });
  const waiting = queue.locator(`[data-testid="awaiting-order"][data-order-id="${order.id}"]`);
  await expect(waiting.getByTestId('acceptance-countdown')).toHaveText(/^\d+:\d\d$/);
  await expect(waiting.getByTestId('acceptance-explainer')).toContainText('cancelled automatically, its stock is released and the customer is told');
  await expectNoSidewaysScroll(ownerPage, 'the shop\'s Orders section with an order waiting');
  await ownerPage.screenshot({ path: testInfo.outputPath('owner-awaiting.png'), fullPage: true });
  const [accepted] = await Promise.all([
    ownerPage.waitForResponse((r) => r.request().method() === 'POST' && /\/fulfilment$/.test(r.url())),
    waiting.getByTestId('awaiting-accept').click(),
  ]);
  expect(accepted.status(), await accepted.text()).toBe(200);
  expect(accepted.request().postDataJSON()).toEqual({ to: 'accepted' });
  await expect(queue).toHaveCount(0);

  // the customer sees it accepted (the page re-asks while it waits; a reload shows the same)
  await expect(page.getByTestId('acceptance-status')).toHaveAttribute('data-state', 'accepted', { timeout: 20_000 });
  await expect(page.getByTestId('order-status')).toHaveAttribute('data-status', 'accepted');
  S.evidence.first = { order: order.id, window_seconds: S.window, countdown_seen: t1, accepted: true };
});

test('(3) left alone, the order is cancelled automatically at its deadline; the customer sees why and is notified', async () => {
  const api = await commerceApi(S.customer);
  const s = `shops/${S.shop.id}`;
  await ok(await api.put(`${s}/basket/items`, { data: { listing_id: S.item.id, variant_id: null, quantity: 2 } }));
  const order = await ok(await api.post(`${s}/basket/checkout`, { data: { fulfilment_method: 'collection' }, headers: idem() }), 201);
  expect(order.acceptance.state).toBe('awaiting');
  const deadline = Date.parse(order.acceptance.deadline);
  await api.dispose();

  // nobody has the order open: wait past the deadline + a worker tick, then look
  const page = S.customerPage;
  await page.goto('/trade');
  await page.waitForTimeout(Math.max(0, deadline - Date.now()) + 6_000);
  const owner = await commerceApi(S.owner);
  // the WORKER cancelled it (read with the owner's token, the system's attribution is visible to the shop)
  const shopView = await ok(await owner.get(`${s}/shop-orders/${order.id}`));
  expect(shopView.fulfilment_status).toBe('cancelled');
  expect(shopView.cancellation).toMatchObject({ reason: REASON, by_role: 'system', by_user_uuid: 'system' });
  const ledger = (await ok(await owner.get(`${s}/inventory/ledger`, { params: { reason: 'order_cancelled' } }))).entries
    .filter((e) => e.reference_id === order.id);
  expect(ledger.map((e) => [e.delta, e.actor_kind])).toEqual([[2, 'system']]);
  await owner.dispose();

  await page.goto(`/trade/orders/${order.id}`);
  await expect(page.getByTestId('acceptance-status')).toHaveAttribute('data-state', 'expired');
  await expect(page.getByTestId('acceptance-status')).toContainText('Cancelled automatically');
  await expect(page.getByTestId('order-cancel-reason')).toHaveText(REASON);
  await expect(page.getByTestId('my-order-cancel-open')).toHaveCount(0);
  await expectNoSidewaysScroll(page, 'the order cancelled automatically');

  // the notification is in the customer's bell (delivered by the worker to the Weespas inbox)
  await page.reload();
  const bell = page.getByRole('button', { name: /^Notifications/ });
  await expect(bell).toHaveAccessibleName(/unread/, { timeout: 30_000 });
  await bell.click();
  const panel = page.getByRole('dialog', { name: 'Notifications' });
  await expect(panel).toContainText(`Your order at ${S.shop.name}`, { timeout: 15_000 });
  await expect(panel).toContainText('did not accept within 5 minutes');
  S.evidence.second = { order: order.id, cancelled_by: 'system', reason: REASON, notified: true };
});
