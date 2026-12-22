// M15 — the 4D twin and integrated risk in the Twin workbench, in a real browser against the real twin API, its
// bi-temporal reads (twin 0030) and a disposable PostgreSQL database (twin/e2e/stack.py).
//
// The journey: a signed-in user opens a registered building → reads its history (record times, each with the period it
// describes) → asks what was known about 2015 → compares 2015 with 2022 (computed from the versions, not interpolated) →
// asks for the integrated risk: a STATE with every input and why it does not count — never a score, never "safe".
//
// WHAT IS REAL: the twin API process, the database functions and row security, the web client. WHAT IS NOT: the
// building is a DEVELOPMENT (test) identity; its `m15_storeys` history is a SYNTHETIC fixture (stack.py m15_fixture);
// the session authority is the TEST stand-in. Nothing here is real-data evidence.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const M = state.m15;

async function token(sub, role) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}/__test/token`, { data: { sub, role } });
  expect(r.ok()).toBeTruthy();
  const t = (await r.json()).token;
  await ctx.dispose();
  return t;
}

async function open(page, sub, role) {
  const tok = await token(sub, role);
  await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
  await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 60_000 });
  await page.evaluate((v) => window.__twin3dE2E.jumpTo(v), { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 });
  return tok;
}

// words that may appear only inside a negation ("not a safety certification", "NOT evidence of … stability")
const CLAIM = /\b(safe|safety|stable|stability|low risk|no risk|no hazard)\b/gi;
const NEGATED = /\b(not|never|no|nor|NOT)\b[^.;:]{0,80}$/i;
function claims(text) {
  const out = [];
  for (const m of text.matchAll(CLAIM)) if (!NEGATED.test(text.slice(0, m.index))) out.push(text.slice(Math.max(0, m.index - 60), m.index + 20));
  return out;
}

test.describe.configure({ mode: 'serial' });

test('history, the building at an instant, a comparison — what was known, never interpolated', async ({ page }) => {
  test.setTimeout(240_000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await open(page, 'weespas-user-e2e-0151', 'user');
  const panel = page.getByTestId('history-panel');
  await expect(panel).toBeVisible({ timeout: 90_000 });
  await expect(panel).toHaveAttribute('data-wsp', M.wsp_id);

  // the history: by record time, each change with the period it describes
  await panel.getByTestId('history-load').click();
  const events = panel.getByTestId('history-event');
  await expect(events.first()).toBeVisible();
  const recorded = panel.locator('[data-testid="history-event"][data-kind="assertion_recorded"]').filter({ hasText: 'm15 storeys' });
  await expect(recorded).toHaveCount(2);
  await expect(recorded.nth(0)).toContainText('m15 storeys = 7');
  await expect(recorded.nth(1)).toContainText('m15 storeys = 9');
  await expect(recorded.nth(0)).toContainText('simulated (development data)');
  await expect(panel.locator('[data-testid="history-event"][data-kind="geometry_recorded"]')).toHaveCount(1);

  // what was known (now) about mid-2015, and about mid-2015 as known before the second value was recorded
  await panel.getByTestId('history-valid-at').fill('2015-06-01T12:00');
  await panel.getByTestId('history-state-load').click();
  const st = panel.getByTestId('history-state');
  await expect(st.locator('[data-attribute="m15_storeys"]')).toContainText('7');
  await expect(st.getByTestId('history-state-geometry')).toContainText('Footprint version 1');
  await panel.getByTestId('history-valid-at').fill('2022-06-01T12:00');
  await panel.getByTestId('history-known-at').fill('2024-01-15T12:00');
  await panel.getByTestId('history-state-load').click();
  // about 2022, believed on 2024-01-15: only the first value (valid until 2020) was recorded — nothing for 2022
  await expect(st.locator('[data-attribute="m15_storeys"]')).toHaveCount(0);
  await expect(st).toContainText('not a low or safe value');

  // the comparison of two instants, from the versions
  await panel.getByTestId('history-known-at').fill('');
  await panel.getByTestId('history-compare-from').fill('2015-06-01T12:00');
  await panel.getByTestId('history-compare-to').fill('2022-06-01T12:00');
  await panel.getByTestId('history-compare-load').click();
  const row = panel.locator('[data-testid="history-compare-attribute"]').filter({ hasText: 'm15 storeys' });
  await expect(row).toHaveAttribute('data-change', 'changed');
  await expect(row).toContainText('(7 → 9)');
  await expect(panel.getByTestId('history-compare-result')).toContainText('nothing is interpolated');
  await expect(panel.getByTestId('history-compare-geometry')).toContainText('unchanged');
  await panel.screenshot({ path: test.info().outputPath('m15-history.png') });
  expect(errors).toEqual([]);
});

test('integrated risk: a state with every input and why it does not count — never a score, never "safe"', async ({ page }) => {
  test.setTimeout(240_000);
  await open(page, 'weespas-user-e2e-0152', 'user');
  const panel = page.getByTestId('risk-panel');
  await expect(panel).toBeVisible({ timeout: 90_000 });
  await panel.getByTestId('risk-load').click();
  const result = panel.getByTestId('risk-result');
  await expect(result).toHaveAttribute('data-composite', 'not_assessable');     // development data: nothing is validated
  await expect(panel.getByTestId('risk-count')).toContainText('0 of');
  const inputs = panel.getByTestId('risk-input');
  expect(await inputs.count()).toBeGreaterThanOrEqual(2);
  await expect(panel.locator('[data-testid="risk-input"][data-input="ground_movement"]')).toHaveCount(1);
  await expect(panel.locator('[data-testid="risk-input"][data-input="building_condition"]')).toHaveCount(1);
  await expect(panel.getByTestId('risk-missing')).toHaveCount(await inputs.count());   // each says why it does not count
  await expect(panel.getByTestId('risk-disclaimer')).toContainText('not a safety certification');
  const text = await panel.innerText();
  // "score" may appear only negated ("no score, no weighting"): the composite is never a number
  expect(text.match(/\b(score|grade|rating)\b/gi)?.length ?? 0).toBe((text.match(/\bno (score|grade|rating)\b/gi) ?? []).length);
  expect(text).not.toMatch(/\b\d+(\.\d+)?\s*\/\s*(10|100)\b/);     // no "7 / 10"-style figure
  expect(claims(text), 'a claim word outside a negation').toEqual([]);
  // the API answer itself, to the same rule (the screen shows what the API said)
  const api = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${await token('weespas-user-e2e-0152', 'user')}` } });
  const doc = await (await api.get(`/v1/assets/${encodeURIComponent(M.wsp_id)}/integrated-risk`)).json();
  expect(Object.keys(doc)).not.toContain('score');
  expect(claims(JSON.stringify(doc))).toEqual([]);
  await api.dispose();
  await panel.screenshot({ path: test.info().outputPath('m15-integrated-risk.png') });
});
