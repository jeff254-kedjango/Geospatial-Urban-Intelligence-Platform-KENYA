// Review moderation and disputes (M13 / WP-C13, AC-C13-2) — from signed-in browsers against the REAL services
// (run-auth-e2e.sh with E2E_DOWNSTREAM=1: the built app, the real Weespas API, the real Commerce API as `commerce_app`
// with platform moderation on `commerce_staff`, disposable PostgreSQL). Nothing is mocked; every person signs up
// through Weespas (shop-ops-helpers.cjs); the platform moderators are the stack's bootstrapped administrator and a
// second person the administrator makes `staff` through the Weespas admin API.
//
// "A reported review enters moderation; a decision and its reason are in the audit log; a dispute follows the M13
//  workflow to a recorded outcome." OD-38 / Q-06 are OPEN — what is driven is their safe default:
//
//   (1) a neighbour REPORTS a verified review on the storefront → the review stays shown, marked "Under review";
//   (2) the administrator opens the QUEUE on the Staff dashboard, cannot record a decision without a reason, HIDES it
//       with a reason → the AUDIT ROW (decision + reason, by the moderator, platform) is shown under the case; the
//       storefront no longer shows the review;
//   (3) the reviewer sees the decision and its reason under Review moderation and DISPUTES it;
//   (4) the moderator who decided is told another must adjudicate; a SECOND moderator OVERTURNS it with a reason →
//       the outcome row is in the audit log; the reviewer sees the outcome; the review is shown again.
// The review itself is written through the API (the buyer of a settled order — no screen writes one yet: capability
// register O-2). Desktop (the `pr` tier); nothing extends past the viewport sideways.
const crypto = require('crypto');
const { test, expect } = require('@playwright/test');
const { adminApi, loadAdmin, passwordLoginViaUi, storedToken } = require('./helpers.cjs');
const {
  DOWNSTREAM, newPoint, commerceApi, makePerson, ok, createBusiness, signInViaUi, expectNoSidewaysScroll, writeEvidence,
} = require('./shop-ops-helpers.cjs');

test.skip(!DOWNSTREAM, 'needs commerce: run with E2E_DOWNSTREAM=1 (see run-auth-e2e.sh)');
test.describe.configure({ mode: 'serial' });

const S = { evidence: { steps: [] } };
const idem = () => ({ 'Idempotency-Key': crypto.randomUUID() });
const tag = crypto.randomBytes(3).toString('hex');
const REVIEW_BODY = `E2E moderation ${tag}: the attendant was rude and called me names`;
const DECISION_REASON = `E2E ${tag}: insults a member of staff by name — a personal attack, not about the purchase`;
const STATEMENT = `E2E ${tag}: it is my honest experience of a real purchase; I can show the receipt`;
const OUTCOME_REASON = `E2E ${tag}: the receipt matches the order; the account is about the service`;

async function signInAdmin(page) {
  const admin = loadAdmin();
  await passwordLoginViaUi(page, admin.email, admin.password);
  await expect.poll(() => storedToken(page)).not.toBeNull();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'));
}

function step(name, detail = {}) { S.evidence.steps.push({ step: name, at: new Date().toISOString(), ...detail }); }

test.beforeAll(async () => {
  for (const who of ['owner', 'buyer', 'reporter', 'second']) S[who] = await makePerson(`mod-${who}`);
  // the second moderator: a Weespas staff member, made so by the administrator through the real admin API
  const admin = await adminApi();
  const promoted = await admin.patch(`admin/users/${S.second.id}/role`, { data: { role: 'staff' } });
  expect(promoted.status(), await promoted.text()).toBe(200);
  await admin.dispose();

  S.business = await createBusiness(S.owner, 'Maoni', 1, newPoint());
  S.shop = S.business.shops[0];
  const owner = await commerceApi(S.owner);
  const listing = await ok(await owner.post(`shops/${S.shop.id}/listings`, {
    data: { title: `E2E kettle ${tag}`, price_cents: 150000, stock_qty: 5, pricing_mode: 'fixed' },
  }), 201);
  await owner.dispose();
  // the buyer of a SETTLED order writes the (verified) review
  const buyer = await commerceApi(S.buyer);
  const order = await ok(await buyer.post('orders', { data: { listing_id: listing.id }, headers: idem() }), 201);
  const settled = await ok(await buyer.post(`orders/${order.id}/settle`, { headers: idem() }));
  expect(settled.status).toBe('SETTLED');
  S.review = await ok(await buyer.post(`orders/${order.id}/review`, { data: { rating: 1, body: REVIEW_BODY } }), 201);
  expect(S.review.verified).toBe(true);
  await buyer.dispose();
  step('setup', { shop: S.shop.id, review: S.review.id });
});

test.afterAll(async ({}, testInfo) => {      // eslint-disable-line no-empty-pattern
  for (const key of ['reporterContext', 'adminContext', 'buyerContext', 'secondContext']) await S[key]?.close();
  writeEvidence(`review-moderation-${testInfo.project.name}.json`, S.evidence);
});

const reviewRow = (page) => page.locator(`[data-testid="storefront-review"][data-review-id="${S.review.id}"]`);

async function openReviews(page) {
  await page.goto(`/trade/shops/${S.shop.id}`);
  await expect(page.getByTestId('storefront')).toBeVisible();
  await page.getByTestId('storefront-tab-reviews').click();
}

test('(1) a neighbour reports the review: it enters moderation and stays shown, marked "Under review"', async ({ browser }) => {
  S.reporterContext = await browser.newContext();
  const page = S.reporterPage = await S.reporterContext.newPage();
  await signInViaUi(page, S.reporter);
  await openReviews(page);
  const row = reviewRow(page);
  await expect(row).toBeVisible();
  await expect(row.getByTestId('review-basis')).toHaveText('✓ Verified purchase');
  await expect(row.getByTestId('review-under-review')).toHaveCount(0);

  await row.getByTestId('review-report').click();
  const dialog = page.getByTestId('review-report-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute('aria-modal', 'true');
  await expect(dialog).toContainText('does not hide the review');
  await expect(dialog.getByTestId('review-report-submit')).toBeDisabled();       // a reason first
  await dialog.getByTestId('review-report-reason-abusive').check();
  await dialog.getByTestId('review-report-note').fill('Names the attendant and insults her');
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/reviews\/[^/]+\/reports$/.test(new URL(r.url()).pathname)),
    dialog.getByTestId('review-report-submit').click(),
  ]);
  expect(res.status()).toBe(201);
  const report = await res.json();
  S.caseId = report.case_id;
  expect(report.review_state).toBe('under_review');
  await expect(dialog.getByTestId('review-report-done')).toBeVisible();
  await dialog.getByTestId('review-report-finish').click();
  await expect(dialog).toHaveCount(0);
  // still shown — marked, not hidden
  await expect(row).toBeVisible();
  await expect(row.getByTestId('review-under-review')).toHaveText('Under review');
  await expectNoSidewaysScroll(page, 'storefront reviews');
  step('reported', { case: S.caseId });
});

test('(2) the queue → a decision needs its reason → hide → the audit row is shown; the storefront drops the review', async ({ browser }) => {
  S.adminContext = await browser.newContext();
  const page = S.adminPage = await S.adminContext.newPage();
  await signInAdmin(page);
  await page.goto('/staff');
  const queue = page.getByTestId('review-moderation-queue');
  await expect(queue).toBeVisible();
  await queue.getByTestId('modq-view-open').click();
  const item = queue.locator(`[data-testid="modq-item"][data-case-id="${S.caseId}"]`);
  await expect(item).toBeVisible();
  await item.click();
  const detail = queue.locator(`[data-testid="modq-detail"][data-case-id="${S.caseId}"]`);
  await expect(detail).toBeVisible();
  await expect(detail.getByTestId('mod-review')).toContainText(REVIEW_BODY);
  await expect(detail.getByTestId('mod-review-state')).toHaveText('Under review');
  await expect(detail.getByTestId('modq-report')).toContainText('Names the attendant and insults her');
  await expect(detail.getByTestId('modq-audit-empty')).toBeVisible();

  await detail.getByTestId('modq-decision-hide').check();
  await expect(detail.getByTestId('modq-decision-submit')).toBeDisabled();       // no decision without its reason
  await detail.getByTestId('modq-decision-reason').fill(DECISION_REASON);
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/moderation\/review-cases\/[^/]+\/decision$/.test(new URL(r.url()).pathname)),
    detail.getByTestId('modq-decision-submit').click(),
  ]);
  expect(res.status()).toBe(200);
  const decided = await res.json();
  expect([decided.decision, decided.decision_reason, decided.review_visible]).toEqual(['hide', DECISION_REASON, false]);
  expect(decided.audit.map((a) => [a.event, a.actor_kind, a.detail.reason])).toEqual(
    [['review_moderation_decided', 'platform', DECISION_REASON]]);

  // the audit row, on screen, under the case (the queue followed it to "Decided")
  await expect(queue.getByTestId('modq-view-decided')).toHaveAttribute('aria-selected', 'true');
  const row = detail.locator('[data-testid="modq-audit-row"][data-event="review_moderation_decided"]');
  await expect(row).toBeVisible();
  await expect(row).toContainText('Decision: hide');
  await expect(row.getByTestId('modq-audit-reason')).toContainText(DECISION_REASON);
  await expect(detail.getByTestId('mod-review-state')).toHaveText('Hidden');
  await expectNoSidewaysScroll(page, 'staff dashboard');
  await page.screenshot({ path: require('path').join(require('./helpers.cjs').OUTPUT_ROOT, 'review-moderation-audit.png'), fullPage: false });

  // the storefront no longer shows it (soft-hidden — never deleted)
  await openReviews(S.reporterPage);
  await expect(S.reporterPage.getByTestId('storefront-reviews-empty')).toBeVisible();
  await expect(reviewRow(S.reporterPage)).toHaveCount(0);
  step('decided', { decision: 'hide', audit: decided.audit.map((a) => a.id) });
});

test('(3) the reviewer sees the decision and its reason, and disputes it', async ({ browser }) => {
  S.buyerContext = await browser.newContext();
  const page = S.buyerPage = await S.buyerContext.newPage();
  await signInViaUi(page, S.buyer);
  await page.goto('/trade/reviews/moderation');
  const card = page.locator(`[data-testid="my-moderation-case"][data-case-id="${S.caseId}"]`);
  await expect(card).toBeVisible();
  await expect(card).toContainText('You wrote this review');
  await expect(card.getByTestId('my-moderation-decision-value')).toHaveText('Hidden by a moderator');
  await expect(card.getByTestId('my-moderation-decision-reason')).toHaveText(DECISION_REASON);
  await expect(card).not.toContainText(loadAdmin().id);                          // never who moderated
  await expect(card.getByTestId('dispute-submit')).toBeDisabled();
  await card.getByTestId('dispute-statement').fill(STATEMENT);
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/me\/review-moderation\/[^/]+\/dispute$/.test(new URL(r.url()).pathname)),
    card.getByTestId('dispute-submit').click(),
  ]);
  expect(res.status()).toBe(201);
  const dispute = await res.json();
  S.disputeId = dispute.id;
  expect([dispute.opened_role, dispute.state]).toEqual(['reviewer', 'open']);
  await expect(card.getByTestId('my-moderation-dispute')).toHaveAttribute('data-state', 'open');
  await expect(card.getByTestId('my-moderation-dispute-open')).toContainText('provisional');
  await expect(card.getByTestId('dispute-form')).toHaveCount(0);                 // once
  await expectNoSidewaysScroll(page, 'review moderation page');
  step('disputed', { dispute: S.disputeId });
});

test('(4) the deciding moderator may not adjudicate; a second moderator overturns it → outcome recorded, review back', async ({ browser }) => {
  // the moderator who decided: the screen says another moderator records the outcome (the server refuses it too)
  const adminPage = S.adminPage;
  await adminPage.goto('/staff');
  const queue = adminPage.getByTestId('review-moderation-queue');
  await queue.getByTestId('modq-view-disputed').click();
  await queue.locator(`[data-testid="modq-item"][data-case-id="${S.caseId}"]`).click();
  await expect(queue.getByTestId('modq-outcome-not-mine')).toBeVisible();
  await expect(queue.getByTestId('modq-outcome-form')).toHaveCount(0);

  S.secondContext = await browser.newContext();
  const page = await S.secondContext.newPage();
  await signInViaUi(page, S.second);
  await page.goto('/staff');
  const q2 = page.getByTestId('review-moderation-queue');
  await expect(q2).toBeVisible();
  await q2.getByTestId('modq-view-disputed').click();
  await q2.locator(`[data-testid="modq-item"][data-case-id="${S.caseId}"]`).click();
  const detail = q2.locator(`[data-testid="modq-detail"][data-case-id="${S.caseId}"]`);
  await expect(detail.getByTestId('modq-dispute')).toContainText(STATEMENT);
  await detail.getByTestId('modq-outcome-overturned').check();
  await expect(detail.getByTestId('modq-outcome-submit')).toBeDisabled();        // no outcome without its reason
  await detail.getByTestId('modq-outcome-reason').fill(OUTCOME_REASON);
  const [res] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && /\/moderation\/review-disputes\/[^/]+\/outcome$/.test(new URL(r.url()).pathname)),
    detail.getByTestId('modq-outcome-submit').click(),
  ]);
  expect(res.status()).toBe(200);
  const out = await res.json();
  expect([out.dispute.state, out.dispute.outcome, out.dispute.outcome_reason, out.review_visible])
    .toEqual(['resolved', 'overturned', OUTCOME_REASON, true]);
  expect(out.audit.map((a) => [a.event, a.actor_kind])).toEqual(
    [['review_moderation_decided', 'platform'], ['review_dispute_resolved', 'platform']]);
  expect(out.audit[0].actor).not.toBe(out.audit[1].actor);                       // two different moderators
  const outcomeRow = detail.locator('[data-testid="modq-audit-row"][data-event="review_dispute_resolved"]');
  await expect(outcomeRow).toBeVisible();
  await expect(outcomeRow.getByTestId('modq-audit-reason')).toContainText(OUTCOME_REASON);
  await expect(detail.getByTestId('modq-audit-row')).toHaveCount(2);

  // the reviewer sees the recorded outcome and its reason
  await S.buyerPage.reload();
  const card = S.buyerPage.locator(`[data-testid="my-moderation-case"][data-case-id="${S.caseId}"]`);
  await expect(card.getByTestId('my-moderation-outcome-value')).toHaveText('Overturned — the review is shown');
  await expect(card.getByTestId('my-moderation-outcome-reason')).toHaveText(OUTCOME_REASON);

  // the storefront shows the review again
  await openReviews(S.reporterPage);
  await expect(reviewRow(S.reporterPage)).toBeVisible();
  await expect(reviewRow(S.reporterPage).getByTestId('review-under-review')).toHaveCount(0);
  step('resolved', { outcome: 'overturned', audit: out.audit.map((a) => [a.event, a.created_at]) });
});
