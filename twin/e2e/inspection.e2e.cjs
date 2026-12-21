// M13 — professional verification and inspection evidence in the Twin workbench, in a real browser against the real twin
// API, its audited database functions, the evidence object store and a disposable PostgreSQL database (twin/e2e/stack.py).
//
// The journey: a professional records a credential with its document → a designated credential reviewer verifies it in
// the review queue → the owner assigns the professional to the building (through the API with an ownership attestation,
// which in a deployment the Weespas property owner area does) → the professional submits an inspection with two photos
// (one taken 40 m from the building, one 800 m away — the second is FLAGGED by the database) and a report → the reviewer
// takes it under review → the professional attests it professionally verified → the owner reads it; a stranger cannot.
//
// WHAT IS REAL: the twin API process, the database roles and audited functions, the SHA-256 computed at upload, the EXIF
// position read and the PostGIS distance check, the web client. WHAT IS NOT: the session authority is the TEST stand-in
// (authority_stub.py); the building is a DEVELOPMENT (test) identity; every account, credential, photo and document is a
// SYNTHETIC fixture; the reviewer designation is a TEST FIXTURE. Nothing here is real-data evidence.
const fs = require('fs');
const { test, expect, request: playwrightRequest } = require('@playwright/test');

const state = JSON.parse(fs.readFileSync(process.env.TWIN_E2E_STATE, 'utf8'));
const M = state.m13;
const INSPECTOR = 'weespas-pro-e2e-0301';
const OWNER = 'weespas-owner-e2e-0013';
const STRANGER = 'weespas-user-e2e-0099';
const REG = `TEST/E2E-${Date.now().toString(36)}`;

async function authority(path, data) {
  const ctx = await playwrightRequest.newContext();
  const r = await ctx.post(`${state.authority_url}${path}`, { data });
  expect(r.ok(), `${path} → ${r.status()}`).toBeTruthy();
  const body = await r.json();
  await ctx.dispose();
  return body;
}
const token = async (sub, role) => (await authority('/__test/token', { sub, role })).token;
const attestation = async (sub) => (await authority('/__test/ownership-attestation', { sub, wsp: M.wsp_id })).attestation;

// a SYNTHETIC JPEG-framed file with an EXIF GPS block (not a photograph) — twin/inspection/files.py jpeg_with_gps, ported
function jpegWithGps(lon, lat) {
  const be16 = (n) => Buffer.from([(n >> 8) & 255, n & 255]);
  const be32 = (n) => { const b = Buffer.alloc(4); b.writeUInt32BE(n >>> 0); return b; };
  const rat3 = (v) => {
    v = Math.abs(v); const d = Math.floor(v); const m = Math.floor((v - d) * 60); const s = Math.round(((v - d) * 60 - m) * 60 * 10000);
    return Buffer.concat([be32(d), be32(1), be32(m), be32(1), be32(s), be32(10000)]);
  };
  const entry = (tag, type, count, value) => Buffer.concat([be16(tag), be16(type), be32(count), value]);
  const ascii = (c) => Buffer.from([c.charCodeAt(0), 0, 0, 0]);
  const tiff = Buffer.concat([
    Buffer.from('MM'), be16(42), be32(8),
    be16(1), entry(0x8825, 4, 1, be32(26)), be32(0),
    be16(4), entry(1, 2, 2, ascii(lat >= 0 ? 'N' : 'S')), entry(2, 5, 3, be32(80)), entry(3, 2, 2, ascii(lon >= 0 ? 'E' : 'W')),
    entry(4, 5, 3, be32(104)), be32(0), rat3(lat), rat3(lon),
  ]);
  const app1 = Buffer.concat([Buffer.from('Exif\0\0', 'binary'), tiff]);
  const body = Buffer.from('synthetic e2e fixture, not a photograph');
  return Buffer.concat([Buffer.from([0xff, 0xd8, 0xff, 0xe1]), be16(app1.length + 2), app1,
                        Buffer.from([0xff, 0xfe]), be16(body.length + 2), body, Buffer.from([0xff, 0xd9])]);
}
const east = (m) => M.lon + m / (111320 * Math.cos((M.lat * Math.PI) / 180));
const PDF = Buffer.from('%PDF-1.4\n% SYNTHETIC e2e fixture - not a real document\n%%EOF\n');

async function open(browser, sub, role) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const tok = await token(sub, role);
  await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
  await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 60_000 });
  await page.evaluate((v) => window.__twin3dE2E.jumpTo(v), { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 });
  const panel = page.getByTestId('inspection-panel');
  await expect(panel).toBeVisible({ timeout: 90_000 });
  await expect(panel).toHaveAttribute('data-wsp', M.wsp_id);
  return { context, page, panel, tok };
}

test.describe.configure({ mode: 'serial' });

test('a professional is verified by a reviewer, submits inspection evidence, attests it, and the owner reads it', async ({ browser }, testInfo) => {
  // 1. the professional records a credential with its document — pending until a reviewer acts
  const pro = await open(browser, INSPECTOR, 'user');
  await pro.panel.getByTestId('professional-load').click();
  await pro.panel.getByTestId('credential-open').click();
  await pro.panel.getByTestId('credential-body').fill('Engineers Board of Kenya (TEST FIXTURE)');
  await pro.panel.getByTestId('credential-number').fill(REG);
  await pro.panel.getByTestId('credential-document').setInputFiles({ name: 'registration.pdf', mimeType: 'application/pdf', buffer: PDF });
  await pro.panel.getByTestId('credential-submit').click();
  const mine = pro.panel.getByTestId('my-credential').filter({ hasText: REG });
  await expect(mine).toHaveAttribute('data-in-force', 'false');
  await expect(mine).toContainText('Pending verification');

  // 2. an undesignated staff member has no queue; the designated reviewer verifies it (a recorded, human action)
  const staff = await open(browser, 'weespas-staff-e2e-0499', 'staff');
  await staff.panel.getByTestId('review-load').click();
  await expect(staff.panel.getByTestId('review-forbidden')).toBeVisible();
  await staff.context.close();
  const rev = await open(browser, M.reviewer, 'staff');
  await rev.panel.getByTestId('review-load').click();
  const item = rev.panel.getByTestId('review-item').filter({ hasText: REG });
  await expect(item).toBeVisible();
  await expect(item).toContainText('Development data');
  await item.getByRole('textbox', { name: 'Reason (recorded)' }).fill('registration document checked (TEST FIXTURE)');
  await item.getByTestId('review-verify').click();
  await expect(rev.panel.getByTestId('review-item').filter({ hasText: REG }).getByTestId('review-state')).toContainText('Verified (document reviewed)');

  // 3. the owner assigns the professional (Weespas proxies this in a deployment: the twin web client holds no attestation)
  const proApi = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${pro.tok}` } });
  const me = await (await proApi.get('/v1/professional/me')).json();
  const credential = me.credentials.find((c) => c.registration_number === REG);
  expect(credential.in_force).toBe(true);
  const ownerTok = await token(OWNER, 'agent');
  const ownerApi = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${ownerTok}` } });
  const asg = await ownerApi.post(`/v1/assets/${encodeURIComponent(M.wsp_id)}/inspection-assignments`, {
    headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER) },
    data: { action: 'assign', credential_uid: credential.credential_uid, scope: 'external walls and roof (TEST FIXTURE)',
            valid_until: new Date(Date.now() + 3 * 86400_000).toISOString() } });
  expect(asg.status(), await asg.text()).toBe(201);

  // 4. the professional submits an inspection: two photos (40 m and 800 m from the building) and a report
  await pro.context.close();
  const pro2 = await open(browser, INSPECTOR, 'user');
  const panel = pro2.panel;
  await panel.getByTestId('inspections-load').click();
  await expect(panel.getByTestId('inspections')).toHaveAttribute('data-capacity', 'assigned_professional');
  await expect(panel.getByTestId('inspections-development-data')).toBeVisible();
  const form = panel.getByTestId('inspection-submit');
  await form.getByTestId('inspection-findings-input').fill('Hairline cracking at the north-east corner (TEST FIXTURE).');
  await form.getByTestId('inspection-scope-input').fill('external walls (TEST FIXTURE)');
  await form.getByTestId('inspection-photos').setInputFiles([
    { name: 'near.jpg', mimeType: 'image/jpeg', buffer: jpegWithGps(east(40), M.lat) },
    { name: 'far.jpg', mimeType: 'image/jpeg', buffer: jpegWithGps(east(800), M.lat) }]);
  await form.getByTestId('inspection-report').setInputFiles({ name: 'report.pdf', mimeType: 'application/pdf', buffer: PDF });
  await form.getByTestId('inspection-submit-button').click();
  const ins = panel.getByTestId('inspection-item').first();
  await expect(ins).toHaveAttribute('data-state', 'submitted');
  await expect(ins.locator('[data-testid="inspection-file"][data-location="within_tolerance"]')).toHaveCount(1);
  await expect(ins.locator('[data-testid="inspection-file"][data-location="flagged_beyond_tolerance"]')).toHaveCount(1);
  await expect(ins.getByTestId('inspection-flagged')).toContainText('1 location flag');
  // a submitted inspection cannot be attested yet: no action is offered to the professional
  await expect(ins.getByTestId('inspection-professionally_verified')).toHaveCount(0);

  // 5. the reviewer takes it under review
  await rev.context.close();
  const rev2 = await open(browser, M.reviewer, 'staff');
  const rpanel = rev2.panel;
  await rpanel.getByTestId('inspections-load').click();
  await expect(rpanel.getByTestId('inspections')).toHaveAttribute('data-capacity', 'credential_reviewer');
  const rins = rpanel.getByTestId('inspection-item').first();
  await rins.getByTestId(`inspection-reason-${await rins.getAttribute('data-uid')}`).fill('completeness checked (TEST FIXTURE)');
  await rins.getByTestId('inspection-under_review').click();
  await expect(rpanel.getByTestId('inspection-item').first()).toHaveAttribute('data-state', 'under_review');
  await expect(rpanel.getByTestId('inspection-item').first().getByTestId('inspection-professionally_verified')).toHaveCount(0);   // never the reviewer

  // 6. the professional attests it — their credential was verified BEFORE, and is in force
  await pro2.context.close();
  const pro3 = await open(browser, INSPECTOR, 'user');
  const panel2 = pro3.panel;
  await panel2.getByTestId('inspections-load').click();
  const pins = panel2.getByTestId('inspection-item').first();
  await expect(pins).toHaveAttribute('data-state', 'under_review');
  await pins.getByTestId(`inspection-reason-${await pins.getAttribute('data-uid')}`).fill('I attest these observations within the stated scope (TEST FIXTURE)');
  await pins.getByTestId('inspection-professionally_verified').click();
  await expect(panel2.getByTestId('inspection-item').first()).toHaveAttribute('data-state', 'professionally_verified');

  // 7. the owner reads it (audited) — with the credential it rests on and the flagged photo; a stranger cannot
  const own = await open(browser, OWNER, 'agent');
  await own.panel.getByTestId('inspections-load').click();
  await expect(own.panel.getByTestId('inspections')).toHaveAttribute('data-capacity', 'owner');
  const oins = own.panel.getByTestId('inspection-item').first();
  await expect(oins).toHaveAttribute('data-state', 'professionally_verified');
  await expect(oins.getByTestId('inspection-credential')).toContainText('document review');
  await expect(oins.getByTestId('inspection-flagged')).toBeVisible();
  await expect(own.panel.getByTestId('inspections-disclaimer')).toContainText('not a structural-safety certification');
  // the owner's view of the bytes: the service checks them against the SHA-256 recorded at upload
  const view = await (await ownerApi.get(`/v1/assets/${encodeURIComponent(M.wsp_id)}/inspections`)).json();
  for (const f of view.inspections[0].files) {
    const r = await ownerApi.get(f.href);
    expect(r.status()).toBe(200);
    expect(r.headers()['x-evidence-sha256']).toBe(f.sha256);
  }
  const str = await open(browser, STRANGER, 'user');
  await str.panel.getByTestId('inspections-load').click();
  await expect(str.panel.getByTestId('inspections-forbidden')).toBeVisible();

  await own.page.screenshot({ path: testInfo.outputPath('m13-owner-inspection.png'), fullPage: false });
  for (const c of [pro3.context, rev2.context, own.context, str.context]) await c.close();
  await proApi.dispose();
  await ownerApi.dispose();
});
