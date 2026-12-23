// Hardening round 2026-12-22 (H16) — ONE shop, many people at the same instant, from REAL browsers against the
// real services (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built app, the real Weespas API as the session
// authority, the real Commerce API as `commerce_app` on its provisioned role model, disposable PostgreSQL).
// Nothing is mocked and no identity is invented (shop-ops-helpers.cjs). Record: docs/commerce/concurrency-and-load.md.
//
//   (1) SIX customers, each in its own browser context, hold the last THREE units of one item in their baskets
//       and press "Place order" at the same instant. Exactly three orders exist, the stock is 0 — never below —
//       and each of the three who lost sees, WITHOUT reloading: a plain refusal that says no order was placed,
//       the line of the basket marked as no longer available in that quantity, and a button that still works
//       (no spinner left turning, no error page, no 5xx).
//   (2) TWO members of the shop (the Owner and a Manager, two browsers) press "Accept" on the same order at the
//       same instant: the order is accepted ONCE; the one whose press came second is told plainly, and BOTH
//       screens show the same order, accepted, without a reload.
//   (3) A member accepts an order at the instant its customer cancels it (two browsers): exactly one of the two
//       happens, the stock agrees with it, and both screens end on the same state without a reload.
const crypto = require('crypto');
const { test, expect } = require('@playwright/test');
const {
  DOWNSTREAM, newPoint, locatedAt, commerceApi, makePerson, answer, ok, createBusiness, signInViaUi, recordCommerce,
  clickAndWait, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });
test.setTimeout(300_000);

const S = { calls: [], contexts: [] };
const CUSTOMERS = 6;
const UNITS = 3;

async function stockOf(api, shopId, title) {
  const stock = await ok(await api.get(`shops/${shopId}/inventory`));
  return stock.items.find((u) => u.title === title).stock_qty;
}

/** Every page at once: resolve when ALL the presses have been answered. */
const together = (actions) => Promise.all(actions.map((act) => act()));

test.beforeAll(async () => {
  test.setTimeout(300_000);
  S.owner = await makePerson('race-owner');
  S.manager = await makePerson('race-manager');
  S.customers = [];
  for (let i = 0; i < CUSTOMERS; i += 1) S.customers.push(await makePerson(`race-customer-${i}`));
  S.point = newPoint();
  S.business = await createBusiness(S.owner, 'Mbio', 1, S.point);
  S.shop = S.business.shops[0];
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  // open all week (no closed-shop acceptance window in this spec), collection only
  await ok(await api.put(`${s}/hours`, { data: { weekly: [0, 1, 2, 3, 4, 5, 6].map((weekday) => ({ weekday, opens: '00:00', closes: '00:00' })) } }));
  // a second member of the shop: a Manager, invited by the Owner and accepted by the person — through the API
  const invitation = await ok(await api.post(`businesses/${S.business.id}/invitations`, { data: { invitee_user_uuid: S.manager.uuid, role: 'manager' } }), 201);
  const asManager = await commerceApi(S.manager);
  await ok(await asManager.post(`me/invitations/${invitation.invitation_id}/accept`), 201);
  await asManager.dispose();
  const id = crypto.randomBytes(3).toString('hex');
  S.item = { title: `E2E Last three ${id}` };
  S.item.id = (await ok(await api.post(`${s}/catalogue/items`, { data: { title: S.item.title, price_cents: 70000, stock_qty: UNITS } }), 201)).id;
  await ok(await api.post(`${s}/catalogue/items/${S.item.id}/publish`, { data: {} }));
  await api.dispose();
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  for (const context of S.contexts) await context.close();
  writeEvidence(`concurrent-checkout-browser-calls-${testInfo.project.name}.json`, { shedReadsRetried: S.shedReads ?? null, calls: S.calls });
});

test('(1) six customers press "Place order" for the last three units at the same instant: three orders, three plain refusals, nothing oversold', async ({ browser }) => {
  const owner = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  const pages = [];
  for (const [i, customer] of S.customers.entries()) {
    const context = await consentedContext(browser, locatedAt(S.point));
    S.contexts.push(context);
    const page = await context.newPage();
    page.on('pageerror', (err) => S.calls.push({ who: `customer-${i}`, pageerror: String(err) }));
    recordCommerce(page, `customer-${i}`, S.calls);
    await signInViaUi(page, customer);
    await page.goto(`/trade/shops/${S.shop.id}`);
    await expect(page.getByTestId('storefront')).toBeVisible();
    const card = page.locator(`[data-testid="shop-item"][data-item-id="${S.item.id}"]`);
    const put = await clickAndWait(page, card.getByTestId('item-add'), 'PUT', /\/basket\/items$/);
    expect(put.status()).toBe(200);
    await expect(page.getByTestId('basket-line')).toHaveCount(1);
    await expect(page.getByTestId('basket-checkout')).toBeEnabled();
    pages.push(page);
  }
  // a basket reserves nothing: all six hold a line, three units exist
  expect(await stockOf(owner, S.shop.id, S.item.title)).toBe(UNITS);

  // ---- the instant ----
  const answers = await together(pages.map((page) => () => clickAndWait(page, page.getByTestId('basket-checkout'), 'POST', /\/basket\/checkout$/)));
  const outcome = await Promise.all(answers.map((res) => answer(res)));
  const statuses = outcome.map(([status]) => status).sort();
  expect(statuses, JSON.stringify(outcome)).toEqual([201, 201, 201, 409, 409, 409]);
  expect(outcome.filter(([status]) => status === 409).map(([, code]) => code)).toEqual(['insufficient-stock', 'insufficient-stock', 'insufficient-stock']);

  // exactly three units sold, never below zero; three orders, each to a different customer
  expect(await stockOf(owner, S.shop.id, S.item.title)).toBe(0);
  const orders = (await ok(await owner.get(`${s}/shop-orders`, { params: { limit: 50 } }))).items;
  expect(orders).toHaveLength(UNITS);
  expect(new Set(orders.map((o) => o.buyer_uuid)).size).toBe(UNITS);
  const sales = (await ok(await owner.get(`${s}/inventory/ledger`, { params: { reason: 'sale' } }))).entries;
  expect(sales.map((e) => [e.delta, e.balance_after]).sort()).toEqual([[-1, 0], [-1, 1], [-1, 2]]);
  S.orders = orders.map((o) => o.id);

  // ---- what each person sees, without a reload ----
  S.winners = [];
  S.losers = [];
  for (const [i, page] of pages.entries()) {
    const [status] = outcome[i];
    if (status === 201) {
      S.winners.push(i);
      await expect(page.getByTestId('order-placed')).toContainText('No payment was taken');
      // every screen re-read at the same instant, and some of those reads were shed by admission control (503 +
      // Retry-After): they are asked again — no failed-read message is left on a winner's screen, and the floating
      // cart no longer counts the basket that became the order
      await expect(page.getByTestId('ops-refusal')).toHaveCount(0, { timeout: 20_000 });
      await expect(page.getByTestId('floating-cart-count')).toHaveCount(0, { timeout: 20_000 });
      continue;
    }
    S.losers.push(i);
    const refusal = page.getByTestId('checkout-form').getByTestId('ops-refusal');
    await expect(refusal).toHaveAttribute('data-code', 'insufficient-stock');
    await expect(refusal).toContainText('No order was placed.');
    await expect(page.getByTestId('order-placed')).toHaveCount(0);
    // the basket shows WHY, on the line itself — re-read from the server, not left as it was before the press
    const line = page.getByTestId('basket-line');
    await expect(line).toHaveCount(1);
    await expect(line).toHaveAttribute('data-problem', 'insufficient-stock');
    await expect(page.getByTestId('checkout-problem-lines')).toContainText(S.item.title);
    // nothing is left turning: the button is a button again, and the page is still the shop's page
    await expect(page.getByTestId('basket-checkout')).toBeVisible();
    await expect(page.getByTestId('basket-checkout')).not.toHaveAttribute('aria-busy', 'true');
    await expect(page.getByTestId('storefront')).toBeVisible();
    // … and the item is no longer offered as available on this screen (the storefront re-read the shop's items)
    const card = page.locator(`[data-testid="shop-item"][data-item-id="${S.item.id}"]`);
    await expect.poll(async () => (await card.count()) === 0 || (await card.getByTestId('item-add').isDisabled()),
      { message: 'the sold-out item is gone from the storefront, or can no longer be added', timeout: 15_000 }).toBe(true);
  }
  expect([S.winners.length, S.losers.length]).toEqual([3, 3]);
  // pressing again changes nothing: still refused, still nothing ordered, never a 5xx
  const again = await clickAndWait(pages[S.losers[0]], pages[S.losers[0]].getByTestId('basket-checkout'), 'POST', /\/basket\/checkout$/);
  expect(await answer(again)).toEqual([409, 'insufficient-stock']);
  expect(await stockOf(owner, S.shop.id, S.item.title)).toBe(0);
  // No server fault. A READ shed by admission control (503 "overloaded", Retry-After) under the burst is expected —
  // it was retried (above: every screen converged) — but no action (a checkout, a basket write) was ever shed
  // without an answer, and nothing answered 500.
  const faults = S.calls.filter((c) => c.status >= 500);
  expect(faults.filter((c) => c.status !== 503 || c.method !== 'GET')).toEqual([]);
  S.shedReads = faults.length;
  expect(S.calls.filter((c) => c.pageerror)).toEqual([]);
  S.customerPages = pages;
  await owner.dispose();
});

test('(2) two members press "Accept" on one order at the same instant: accepted once, both screens agree without a reload', async ({ browser }) => {
  const order = S.orders[0];
  const screens = [];
  for (const [who, person] of [['owner', S.owner], ['manager', S.manager]]) {
    const context = await browser.newContext();
    S.contexts.push(context);
    const page = await context.newPage();
    page.on('pageerror', (err) => S.calls.push({ who, pageerror: String(err) }));
    recordCommerce(page, who, S.calls);
    await signInViaUi(page, person);
    await page.goto(`/trade/sell/shops/${S.shop.id}/orders`);
    await page.locator(`[data-testid="shop-order-row"][data-order-id="${order}"]`).getByTestId('shop-order-open').click();
    const detail = page.getByTestId('shop-order-detail');
    await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
    await expect(detail.locator('[data-testid="order-move"][data-to="accepted"]')).toBeEnabled();
    screens.push({ who, page, detail });
  }
  const answers = await together(screens.map(({ page, detail }) => () => clickAndWait(page, detail.locator('[data-testid="order-move"][data-to="accepted"]'), 'POST', /\/fulfilment$/)));
  const outcome = await Promise.all(answers.map((res) => answer(res)));
  expect(outcome.map(([status]) => status).sort(), JSON.stringify(outcome)).toEqual([200, 409]);
  const lost = outcome.findIndex(([status]) => status === 409);
  expect(['invalid-transition', 'order-changed']).toContain(outcome[lost][1]);
  // one history: placed, accepted — once
  const api = await commerceApi(S.owner);
  const now = await ok(await api.get(`shops/${S.shop.id}/shop-orders/${order}`));
  expect(now.history.map((h) => h.to_status)).toEqual(['placed', 'accepted']);
  await api.dispose();
  for (const { who, detail } of screens) {
    await expect(detail.getByTestId('order-status'), `${who}'s screen`).toHaveAttribute('data-status', 'accepted');
    await expect(detail.locator('[data-testid="order-move"][data-to="accepted"]'), `${who}: "Accept" is no longer offered`).toHaveCount(0);
    await expect(detail.getByTestId('order-event')).toHaveCount(2);
  }
  // the one whose press came second is told, in words — and is not left with a broken screen
  const refusal = screens[lost].detail.getByTestId('ops-refusal');
  await expect(refusal).toBeVisible();
  await expect(refusal).not.toContainText(/500|Internal|undefined|\[object/);
  await expect(screens[1 - lost].detail.getByTestId('ops-refusal')).toHaveCount(0);
  S.staff = screens;
});

test('(3) a member accepts at the instant the customer cancels: one of the two happens, the stock agrees, both screens converge', async () => {
  const api = await commerceApi(S.owner);
  const s = `shops/${S.shop.id}`;
  const order = S.orders[1];
  const buyer = (await ok(await api.get(`${s}/shop-orders/${order}`))).buyer_uuid;
  const customerIndex = S.customers.findIndex((c) => c.uuid === buyer);
  const customerPage = S.customerPages[customerIndex];
  await customerPage.goto(`/trade/orders/${order}`);
  await expect(customerPage.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  await customerPage.getByTestId('my-order-cancel-open').click();
  await customerPage.locator('#my-order-cancel-reason').fill('e2e: changed my mind at the same instant');
  await expect(customerPage.getByTestId('my-order-cancel-confirm')).toBeEnabled();

  const { page: staffPage, detail } = S.staff[1];
  await staffPage.goto(`/trade/sell/shops/${S.shop.id}/orders`);
  await staffPage.locator(`[data-testid="shop-order-row"][data-order-id="${order}"]`).getByTestId('shop-order-open').click();
  await expect(detail.getByTestId('order-status')).toHaveAttribute('data-status', 'placed');
  await expect(detail.locator('[data-testid="order-move"][data-to="accepted"]')).toBeEnabled();

  const [accepted, cancelled] = await together([
    () => clickAndWait(staffPage, detail.locator('[data-testid="order-move"][data-to="accepted"]'), 'POST', /\/fulfilment$/),
    () => clickAndWait(customerPage, customerPage.getByTestId('my-order-cancel-confirm'), 'POST', /\/cancel$/),
  ]);
  const outcome = [await answer(accepted), await answer(cancelled)];
  expect(outcome.map(([status]) => status).sort(), JSON.stringify(outcome)).toEqual([200, 409]);
  const final = (await ok(await api.get(`${s}/shop-orders/${order}`))).fulfilment_status;
  expect(final).toBe(outcome[0][0] === 200 ? 'accepted' : 'cancelled');
  // the stock agrees with the one outcome: a cancelled order returned its unit, once
  expect(await stockOf(api, S.shop.id, S.item.title)).toBe(final === 'cancelled' ? 1 : 0);
  const returned = (await ok(await api.get(`${s}/inventory/ledger`, { params: { reason: 'order_cancelled' } }))).entries;
  expect(returned.filter((e) => e.reference_id === order)).toHaveLength(final === 'cancelled' ? 1 : 0);
  // both screens end on that state, without a reload; the loser was told
  await expect(detail.getByTestId('order-status'), 'the member’s screen').toHaveAttribute('data-status', final);
  await expect(customerPage.getByTestId('order-status'), 'the customer’s screen').toHaveAttribute('data-status', final);
  const loserRefusal = outcome[0][0] === 409 ? detail.getByTestId('ops-refusal') : customerPage.getByTestId('ops-refusal');
  await expect(loserRefusal).toBeVisible();
  await expect(loserRefusal).not.toContainText(/500|Internal|undefined|\[object/);
  if (final === 'accepted') {
    await expect(customerPage.getByTestId('my-order-cancel-confirm')).toHaveCount(0);    // cancelling is no longer offered
  } else {
    await expect(detail.locator('[data-testid="order-move"]')).toHaveCount(0);
  }
  expect(S.calls.filter((c) => c.status >= 500 && (c.status !== 503 || c.method !== 'GET'))).toEqual([]);
  expect(S.calls.filter((c) => c.pageerror)).toEqual([]);
  await api.dispose();
});
