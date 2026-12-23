// The listing card's "Floor plan" label (PRIV-PROP-02), as tested acceptance requirements, in a real browser on the
// real Weespas API (PostgreSQL under the production role model: weespas_app with row-level security). Run through
// run-auth-e2e.sh (ci/test-e2e.sh pr|release). Nothing is mocked; the plans are real files uploaded by the listing's
// agent through the API with an acknowledged sharing choice.
//
//   FP-1  loaded only on hover / tap: a page of cards asks for no document; pointing at a label asks once.
//   FP-2  the owner's sharing decides: public plans for everyone; "interested users only" for a signed-in user who
//         saved the listing (and the owner); private for the owner only — never for an anonymous visitor, a signed-in
//         user who is not interested, or an interested user.
//   FP-3  every authorised view is logged: each list and each file download the card makes is a row of
//         property_document_access_log with the caller (principal + account) and the outcome.
//   FP-4  a private (or not-eligible interested) plan is indistinguishable from "no plan": the same UI text, and the
//         same status, body and headers from the API (list and file).
//   FP-5  a PDF opens in a NEW tab; the original page stays where it was.
//   FP-6  Escape closes the preview (desktop pop-up and phone sheet), focus goes back to the label on the phone.
// Evidence: <E2E output>/floor-plan-privacy.json; screenshots in $SHOTS_DIR.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const { test, expect, devices } = require('@playwright/test');
const h = require('./helpers.cjs');
const { newPoint, locatedAt, signInViaUi, writeEvidence, consentedContext } = require('./shop-ops-helpers.cjs');
const P = require('./perf-helpers.cjs');

// Not serial: every requirement is its own test (a failure restarts the worker, which stages the data again).
test.setTimeout(240_000);

const SHOTS = process.env.SHOTS_DIR || path.join(h.OUTPUT_ROOT, 'floor-plan-privacy');
fs.mkdirSync(SHOTS, { recursive: true });
const DESKTOP = { viewport: { width: 1440, height: 900 } };
const PHONE = { ...devices['Pixel 5'] };
const PDF = Buffer.from('%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n');
const S = { evidence: {} };

/** Read-only look at the disposable e2e database (as its provisioning superuser — the cluster dies with the run). */
function sql(query) {
  let psql = 'psql';
  try { execFileSync('psql', ['--version'], { stdio: 'ignore' }); } catch {
    const dirs = fs.readdirSync('/usr/lib/postgresql').sort((a, b) => Number(a) - Number(b));
    psql = `/usr/lib/postgresql/${dirs[dirs.length - 1]}/bin/psql`;
  }
  const out = execFileSync(psql, ['-h', '127.0.0.1', '-p', String(process.env.E2E_PG_PORT || 15441), '-U', 'weespas_e2e', '-d', 'weespas_e2e',
    '-At', '-F', '\t', '-c', query], { encoding: 'utf8', env: { ...process.env, PGOPTIONS: '-c default_transaction_read_only=on -c statement_timeout=60000' } });
  return out.split('\n').filter(Boolean).map((line) => line.split('\t'));
}

const shot = async (page, name) => { await page.screenshot({ path: path.join(SHOTS, `${name}.png`) }).catch(() => {}); };

const docsRequests = (log) => log.filter((u) => /\/properties\/[^/]+\/documents/.test(u));

async function asVisitor(browser, who, options = DESKTOP) {
  const ctx = await consentedContext(browser, { ...options, ...locatedAt(S.point), ...(who && S.states[who] ? { storageState: S.states[who] } : {}) });
  const page = await ctx.newPage();
  const log = [];
  page.on('request', (req) => { if (req.url().startsWith(h.API.replace(/\/$/, ''))) log.push(req.url()); });
  return { ctx, page, log };
}

const card = (page, key) => page.locator('.property-grid .property-card').filter({ hasText: S.listings[key].title });

/** Where a visitor finds a listing's card: the home grid — except that the home feed leaves out what the visitor has
 *  saved, so the interested user finds the listings they saved on /favorites. */
const pageOf = (who, key) => (who === 'saver' && (key === 'int' || key === 'priv') ? '/favorites' : '/');

/** Go to the page holding `key`'s card (if not already there); a page of cards must ask for no document (FP-1). */
async function showCard(page, log, who, key) {
  const where = pageOf(who, key);
  if (new URL(page.url()).pathname !== where || page.url() === 'about:blank') {
    const before = docsRequests(log).length;
    await page.goto(where);
    await expect(card(page, key)).toBeVisible({ timeout: 30_000 });
    await page.waitForLoadState('networkidle').catch(() => {});
    expect(docsRequests(log).slice(before), `FP-1: ${where}, a page of cards, asks for no document`).toEqual([]);
  }
}

/** Point at a card's label; what does the pop-up show? */
async function hoverPlan(page, key) {
  const chip = card(page, key).getByTestId('floor-plan-chip');
  await chip.scrollIntoViewIfNeeded();
  await chip.hover();
  const pop = page.getByTestId('floor-plan-pop');
  await expect(pop).toBeVisible();
  await expect(pop.locator('[data-testid="floor-plan-loading"]')).toHaveCount(0, { timeout: 15_000 });
  const shows = await pop.evaluate((el) => (el.querySelector('[data-testid="floor-plan-image"]') ? 'image'
    : el.querySelector('[data-testid="floor-plan-file"]') ? 'file'
      : el.querySelector('[data-testid="floor-plan-none"]') ? 'none'
        : el.querySelector('[data-testid="floor-plan-error"]') ? 'error' : 'unknown'));
  const text = (await pop.innerText()).trim();
  return { shows, text, pop, chip };
}

async function away(page) {
  await page.mouse.move(3, 3);
  await expect(page.getByTestId('floor-plan-pop')).toBeHidden();
}

test.beforeAll(async ({ browser }) => {
  S.point = newPoint();
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  S.owner = await h.signUpViaApi(h.newPerson('plan-owner'));
  const admin = await h.adminApi();
  expect((await admin.patch(`admin/users/${S.owner.id}/roles`, { data: { roles: ['user', 'agent'] } })).status()).toBe(200);
  await admin.dispose();
  S.user = await h.signUpViaApi(h.newPerson('plan-user'));
  S.saver = await h.signUpViaApi(h.newPerson('plan-saver'));
  const tag = crypto.randomBytes(2).toString('hex');
  const wee = await h.apiContext(S.owner.token);
  S.listings = {};
  for (const [i, key] of ['pub', 'int', 'priv', 'none', 'pdf'].entries()) {
    const title = `Plan ${key} ${tag} flat`;
    const created = await wee.post('properties', { data: {
      title, description: 'Two bedrooms. Synthetic listing.', price: 50000 + i * 1000, currency: 'KES', listing_type: 'rent',
      category: 'apartment', bedrooms: 2, location_name: 'Kilimani', latitude: S.point.lat + i * 0.001, longitude: S.point.lng + i * 0.001,
    } });
    expect(created.status(), await created.text()).toBe(201);
    S.listings[key] = { id: (await created.json()).id, title };
  }
  const upload = async (key, visibility, { pdf = false, title = 'Ground floor' } = {}) => {
    const r = await wee.post(`properties/${S.listings[key].id}/documents`, { multipart: {
      file: pdf ? { name: 'plan.pdf', mimeType: 'application/pdf', buffer: PDF } : { name: 'plan.png', mimeType: 'image/png', buffer: P.floorPlanPng() },
      kind: 'floor_plan', title, visibility, acknowledged: 'true',
    } });
    expect(r.status(), await r.text()).toBe(201);
    return (await r.json()).id;
  };
  // An older plan of the "interested" listing that the owner DELETED: the owner's list still names it (flagged
  // deleted) — the card must never pick it.
  const old = await upload('int', 'interested', { title: 'Old plan' });
  expect((await wee.delete(`properties/${S.listings.int.id}/documents/${old}`)).status()).toBe(204);
  S.docs = { int: await upload('int', 'interested'), pub: await upload('pub', 'public'), priv: await upload('priv', 'private'),
    pdf: await upload('pdf', 'public', { pdf: true, title: 'Floor plan PDF' }), intDeleted: old };
  await wee.dispose();
  // the interested user saved the interested and the private listing
  const sv = await h.apiContext(S.saver.token);
  for (const key of ['int', 'priv']) {
    const r = await sv.post('favorites', { data: { property_id: S.listings[key].id } });
    expect([200, 201]).toContain(r.status());
  }
  await sv.dispose();
  S.states = {};
  for (const who of ['user', 'saver', 'owner']) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    await signInViaUi(page, S[who]);
    await page.waitForLoadState('networkidle').catch(() => {});
    S.states[who] = await ctx.storageState();
    await ctx.close();
  }
  S.since = sql('SELECT now()')[0][0];
});

test.afterAll(async () => { writeEvidence(`floor-plan-privacy-${Date.now()}.json`, S.evidence); });

// who → listing → what the card shows (the approved policy, written out independently of the code)
const EXPECTED = {
  anonymous: { pub: 'image', int: 'none', priv: 'none', none: 'none', pdf: 'file' },
  user: { pub: 'image', int: 'none', priv: 'none', none: 'none', pdf: 'file' },
  saver: { pub: 'image', int: 'image', priv: 'none', none: 'none', pdf: 'file' },
  owner: { pub: 'image', int: 'image', priv: 'image', none: 'none', pdf: 'file' },
};

for (const who of Object.keys(EXPECTED)) {
  test(`FP-1/2/4 ${who}: nothing is asked before pointing; each card shows exactly what the owner shares with this visitor`, async ({ browser }) => {
    const { ctx, page, log } = await asVisitor(browser, who === 'anonymous' ? null : who);
    const seen = {};
    const texts = {};
    for (const key of ['pub', 'none', 'pdf', 'int', 'priv']) {
      await showCard(page, log, who, key);
      const before = docsRequests(log).length;
      const r = await hoverPlan(page, key);
      seen[key] = r.shows;
      texts[key] = r.text;
      const asked = docsRequests(log).slice(before);
      // one list; a file only when there is one for this visitor
      expect(asked.filter((u) => /\/documents$/.test(new URL(u).pathname)), `${key}: one list request`).toHaveLength(1);
      expect(asked.filter((u) => /\/file$/.test(new URL(u).pathname)), `${key}: file requests`).toHaveLength(['image', 'file'].includes(EXPECTED[who][key]) ? 1 : 0);
      if (key === 'int' || key === 'priv') await shot(page, `FP-${who}-${key}`);
      await away(page);
      // pointing again costs nothing (cached)
      const again = docsRequests(log).length;
      await hoverPlan(page, key);
      expect(docsRequests(log).length, `${key}: pointing again asks nothing`).toBe(again);
      await away(page);
    }
    S.evidence[`FP-${who}`] = { seen, texts };
    expect(seen).toEqual(EXPECTED[who]);
    // FP-4: whatever is withheld reads exactly like a listing without a plan
    for (const key of ['int', 'priv']) if (seen[key] === 'none') expect(texts[key], `${key} reads like no plan`).toBe(texts.none);
    await ctx.close();
  });
}

test('FP-4 the API: a withheld plan answers exactly like no plan — list and file, status, body and headers', async () => {
  const VOLATILE = /^(date|x-request-id|x-correlation-id|server-timing|x-response-time)$/i;
  const view = async (api, url) => {
    const r = await api.get(url);
    // a session cookie's VALUE is random per visitor; whether one is set is compared
    const headers = Object.fromEntries(Object.entries(r.headers()).filter(([k]) => !VOLATILE.test(k))
      .map(([k, v]) => [k, k === 'set-cookie' ? v.replace(/=([^;]*)/, '=<value>') : v]).sort());
    return { status: r.status(), body: await r.text(), headers };
  };
  const ghost = crypto.randomUUID();
  const compare = {};
  for (const [who, token] of [['anonymous', null], ['user', S.user.token], ['saver', S.saver.token]]) {
    const api = await h.apiContext(token || undefined);
    // the first request of a new client may be handed a session cookie; ask once so every compared answer is a
    // second-or-later request of the same client
    await api.get(`properties/${S.listings.pub.id}/documents`);
    const noneList = await view(api, `properties/${S.listings.none.id}/documents`);
    const privList = await view(api, `properties/${S.listings.priv.id}/documents`);
    const privFile = await view(api, `properties/${S.listings.priv.id}/documents/${S.docs.priv}/file`);
    const ghostFile = await view(api, `properties/${S.listings.none.id}/documents/${ghost}/file`);
    const ghostOnPriv = await view(api, `properties/${S.listings.priv.id}/documents/${ghost}/file`);
    compare[who] = { noneList, privList, privFile, ghostFile };
    expect(privList, `${who}: the private listing's list = a listing without a plan`).toEqual(noneList);
    expect(privFile.status).toBe(404);
    expect(privFile, `${who}: the private file = a document that does not exist`).toEqual(ghostFile);
    expect(privFile).toEqual(ghostOnPriv);
    if (who !== 'saver') {
      const intList = await view(api, `properties/${S.listings.int.id}/documents`);
      const intFile = await view(api, `properties/${S.listings.int.id}/documents/${S.docs.int}/file`);
      expect(intList, `${who}: interested-only for a non-eligible caller = no plan`).toEqual(noneList);
      expect(intFile).toEqual(ghostFile);
    }
    await api.dispose();
  }
  S.evidence['FP-4-api'] = compare;
});

test('FP-3 every authorised view from the card is in property_document_access_log, with the caller and the outcome', async ({ browser }) => {
  // the views, from the card, in a real browser — each visitor points at the cards of this test
  const since = sql('SELECT now()')[0][0];
  const views = { anonymous: ['pub', 'priv'], user: ['int', 'pdf'], saver: ['int', 'priv'], owner: ['priv'] };
  for (const [who, keys] of Object.entries(views)) {
    const { ctx, page, log } = await asVisitor(browser, who === 'anonymous' ? null : who);
    for (const key of keys) { await showCard(page, log, who, key); await hoverPlan(page, key); await away(page); }
    await ctx.close();
  }
  S.since = since;
const ids = Object.values(S.listings).map((l) => `'${l.id}'`).join(',');
  const rows = sql(`SELECT principal, coalesce(actor_user_id, ''), property_id, coalesce(document_id, ''), action, outcome, coalesce(detail, '')
                    FROM property_document_access_log WHERE property_id IN (${ids}) AND occurred_at >= '${S.since}' ORDER BY occurred_at, id`);
  const got = rows.map(([principal, actor, property, document, action, outcome, detail]) => ({ principal, actor, property, document, action, outcome, detail }));
  S.evidence['FP-3-log'] = got;
  const has = (want) => got.some((r) => Object.entries(want).every(([k, v]) => r[k] === v));
  const L = S.listings;
  // anonymous: lists and the public files
  expect(has({ principal: 'public', actor: '', property: L.pub.id, action: 'list', outcome: 'allowed', detail: 'shown=1' })).toBe(true);
  expect(has({ principal: 'public', actor: '', property: L.pub.id, document: S.docs.pub, action: 'download', outcome: 'allowed', detail: 'public' })).toBe(true);
  expect(has({ principal: 'public', actor: '', property: L.priv.id, action: 'list', outcome: 'allowed', detail: 'shown=0' })).toBe(true);
  // a signed-in user who is not interested: the list of the interested listing shows nothing — and is still recorded
  expect(has({ principal: 'user', actor: S.user.id, property: L.int.id, action: 'list', outcome: 'allowed', detail: 'shown=0' })).toBe(true);
  expect(has({ principal: 'user', actor: S.user.id, property: L.pdf.id, document: S.docs.pdf, action: 'download', outcome: 'allowed', detail: 'public' })).toBe(true);
  // the interested user: the interested plan, list and file, under their own account
  expect(has({ principal: 'user', actor: S.saver.id, property: L.int.id, action: 'list', outcome: 'allowed', detail: 'shown=1' })).toBe(true);
  expect(has({ principal: 'user', actor: S.saver.id, property: L.int.id, document: S.docs.int, action: 'download', outcome: 'allowed', detail: 'interested' })).toBe(true);
  expect(has({ principal: 'user', actor: S.saver.id, property: L.priv.id, action: 'list', outcome: 'allowed', detail: 'shown=0' })).toBe(true);
  // the owner
  expect(has({ principal: 'user', actor: S.owner.id, property: L.priv.id, document: S.docs.priv, action: 'download', outcome: 'allowed', detail: 'owner' })).toBe(true);
  // nobody but the owner ever downloaded the private plan; the deleted plan was never fetched by anyone
  expect(got.filter((r) => r.document === S.docs.priv && r.action === 'download' && r.outcome === 'allowed').every((r) => r.actor === S.owner.id)).toBe(true);
  expect(got.filter((r) => r.document === S.docs.intDeleted)).toEqual([]);
  // one file download recorded per file the browser fetched (every authorised view is a row)
  for (const who of ['user', 'saver', 'owner']) {
    expect(got.filter((r) => r.actor === S[who].id && r.action === 'list').length, `${who}: every list is a row`).toBe(views[who].length);
  }
  expect(got.filter((r) => r.principal === 'public' && r.action === 'list').length, 'anonymous: every list is a row').toBe(views.anonymous.length);
});

test('FP-5 a PDF plan opens in a new tab; the listing page stays', async ({ browser }) => {
  const { ctx, page } = await asVisitor(browser, 'user');
  await page.goto('/');
  await expect(card(page, 'pdf')).toBeVisible({ timeout: 30_000 });
  const { shows, pop } = await hoverPlan(page, 'pdf');
  expect(shows).toBe('file');
  const link = pop.getByRole('link', { name: 'Open' });
  await expect(link).toHaveAttribute('target', '_blank');
  const before = page.url();
  // The new tab must RECEIVE the plan: a browser with a PDF viewer shows it (the tab's address becomes the plan's object
  // URL); the headless test browser has no PDF viewer and hands the PDF over as a download of that object URL instead.
  // An empty tab (about:blank, nothing received) is the failure.
  const downloads = [];
  ctx.on('page', (p) => p.on('download', (d) => downloads.push(d.url())));
  const [tab] = await Promise.all([ctx.waitForEvent('page'), link.click()]);
  tab.on('download', (d) => downloads.push(d.url()));
  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline && !/^blob:/.test(tab.url()) && !downloads.some((u) => /^blob:/.test(u))) await page.waitForTimeout(200);
  const received = /^blob:/.test(tab.url()) ? 'shown in the tab' : downloads.some((u) => /^blob:/.test(u)) ? 'delivered to the tab as the PDF file' : `nothing (${tab.url()})`;
  S.evidence['FP-5'] = { received, tabUrl: tab.url().slice(0, 5), downloads: downloads.map((u) => u.slice(0, 5)), stayed: page.url() === before, pages: ctx.pages().length };
  expect(received, 'the new tab received the PDF').not.toMatch(/^nothing/);
  expect(tab).not.toBe(page);
  expect(page.url(), 'the original browsing context stays on the listings').toBe(before);
  await expect(card(page, 'pdf')).toBeVisible();
  await ctx.close();
});

test('FP-6 Escape closes the preview: the desktop pop-up, and the phone sheet (focus back on the label)', async ({ browser }) => {
  {
    const { ctx, page } = await asVisitor(browser, 'saver');
    await page.goto('/favorites');
    await expect(card(page, 'int')).toBeVisible({ timeout: 30_000 });
    const { shows } = await hoverPlan(page, 'int');
    expect(shows).toBe('image');
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('floor-plan-pop')).toBeHidden();
    await ctx.close();
  }
  {
    const { ctx, page } = await asVisitor(browser, 'saver', PHONE);
    await page.goto('/favorites');
    const chip = card(page, 'int').getByTestId('floor-plan-chip');
    await expect(chip).toBeVisible({ timeout: 30_000 });
    await chip.scrollIntoViewIfNeeded();
    await chip.tap();
    const sheet = page.getByRole('dialog', { name: `Floor plan of ${S.listings.int.title}` });
    await expect(sheet).toBeVisible();
    await expect(sheet.getByRole('img', { name: 'Floor plan — Ground floor' })).toBeVisible();
    await shot(page, 'FP-6-phone-sheet');
    await page.keyboard.press('Escape');
    await expect(sheet).toBeHidden();
    await expect(chip).toBeFocused();
    await ctx.close();
  }
});
