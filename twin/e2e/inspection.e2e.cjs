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
//
// 2026-12-21 (M13 completion round). (a) Each journey states its own time budget: the first one signs eight actors in,
// each loading the 3D workbench in software WebGL, and measured 83 – 96 s against the 90 s default of the configuration
// (it passed at 83 s and timed out at 92 s on the same tree) — the convention of the long journeys of this suite
// (identity-responsiveness, urban-panel). No assertion, wait or threshold was relaxed. (b) The reviewer now INSPECTS the
// evidence it decides on (the document is fetched through the audited route and re-hashed in the browser), and the
// professional reads the recorded decision and its reason. (c) A second journey exercises the other decisions the
// contract defines — reject, suspend — and the refusal of every account that is not a designated reviewer. The
// contract (twin/inspection/contract.py REVIEW_DECISIONS) has no "request further evidence" decision: none is driven.
//
// 2026-12-22 (hardening round, findings M13-H02 … H06, H14, H19, H20). (a) A credential decision by "document review" is
// offered only after the document was OPENED and re-checked in this session; a decision by "manual register lookup"
// needs the register consulted and the date — both are in the recorded reason. (b) Every inspection file is opened
// from the panel by the reviewer (at the point of decision; a C3 photo only as a break-glass read with a stated reason),
// by the professional and by the owner: photos are previewed from a blob: URL after their SHA-256 is re-checked, the
// report is a download. The photos are now REAL, decodable JPEGs drawn on a canvas by the browser (a labelled test
// card — still synthetic, not photographs) so that the preview is really a picture. (c) The inspection's event history
// and the professional's own record (credential reference, validity now, assignments, inspections) are read on screen.
// (d) A third journey drives the failure states with route interception, on top of the real-server journeys.
// The OWNER's assignment is still made through the API here (the twin web client holds no ownership attestation): the
// owner's own screen journey — real Weespas, its ownership rule and the attestation it signs — is
// weespas-frontend/e2e/property-inspection.e2e.cjs.
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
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
/** The EXIF block alone (APP1 segment) — spliced into a real JPEG below. */
function exifApp1(lon, lat) {
  const framed = jpegWithGps(lon, lat);
  const len = framed.readUInt16BE(4);
  return framed.subarray(2, 4 + len);
}
/** A REAL, decodable JPEG drawn by this browser on a canvas (a labelled test card — not a photograph), with the EXIF
 *  position spliced in after the SOI marker: what a camera file looks like to the service and to an <img>. */
async function testCardJpeg(page, label, lon, lat) {
  const b64 = await page.evaluate((text) => {
    const c = document.createElement('canvas'); c.width = 96; c.height = 64;
    const g = c.getContext('2d'); g.fillStyle = '#8a5a2b'; g.fillRect(0, 0, 96, 64);
    g.fillStyle = '#ffffff'; g.font = '12px sans-serif'; g.fillText('TEST CARD', 8, 24); g.fillText(text, 8, 44);
    return c.toDataURL('image/jpeg', 0.85).split(',')[1];
  }, label);
  const jpg = Buffer.from(b64, 'base64');
  return Buffer.concat([jpg.subarray(0, 2), exifApp1(lon, lat), jpg.subarray(2)]);
}
const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');
const SHOTS = path.join(process.env.E2E_OUTPUT_DIR || require('os').tmpdir(), 'm13-twin-screens');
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
  test.setTimeout(300_000);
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
  await expect(mine.getByTestId('credential-status')).toHaveAttribute('data-status', 'pending');
  // M13-H05: the reference the professional gives a building owner (there is no directory of professionals)
  const reference = (await mine.getByTestId('credential-reference').textContent()).trim();
  expect(reference).toMatch(/^[0-9a-f-]{36}$/);
  await expect(pro.panel.getByTestId('credential-reference-note')).toContainText('there is no directory of professionals');
  await expect(pro.panel.getByTestId('my-assignments-empty')).toBeVisible();
  await expect(pro.panel.getByTestId('my-inspections-empty')).toBeVisible();
  await expect(pro.panel.getByTestId('inspection-wording')).toContainText('a condition statement cannot');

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
  // the reviewer inspects the evidence it decides on: one supporting document, fetched on the click (an audited read),
  // re-hashed in the browser and equal to the SHA-256 the service recorded at upload
  await expect(item.getByTestId('review-document')).toHaveCount(1);
  // M13-H14: with a reason alone, no decision by document review is offered — the document was not opened yet
  await item.getByRole('textbox', { name: 'Reason (recorded)' }).fill('registration document checked (TEST FIXTURE)');
  for (const id of ['review-verify', 'review-reject']) await expect(item.getByTestId(id)).toBeDisabled();
  await expect(item.getByTestId('review-gate')).toContainText('Open the registration document first');
  const calls = [];                                    // the order the browser really asks in: the read, then the decision
  rev.page.on('request', (r) => { const m = /\/v1\/(evidence\/[0-9a-f-]+|professional\/credentials\/[0-9a-f-]+\/reviews)/.exec(r.url()); if (m) calls.push(`${r.method()} ${m[1].split('/')[0]}`); });
  await item.getByTestId('review-document-open').click();
  await expect(item.getByTestId('review-document-checked')).toHaveAttribute('data-match', 'true');
  await expect(item.getByTestId('review-gate')).toHaveCount(0);
  await expect(item.getByTestId('review-document-save')).toHaveAttribute('href', /^blob:/);      // a download of this page, never a public URL
  await item.getByTestId('review-verify').dblclick();                                            // a double click records ONE decision
  await expect(rev.panel.getByTestId('review-item').filter({ hasText: REG }).getByTestId('review-state')).toContainText('Verified (document reviewed)');
  expect(calls).toEqual(['GET evidence', 'POST professional']);
  await expect(rev.panel.getByTestId('review-item').filter({ hasText: REG }).getByTestId('credential-latest-review'))
    .toContainText('registration document checked (TEST FIXTURE) [document opened and re-checked in this session: sha256 ');

  // 3. the owner assigns the professional (Weespas proxies this in a deployment: the twin web client holds no attestation)
  const proApi = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${pro.tok}` } });
  const me = await (await proApi.get('/v1/professional/me')).json();
  const credential = me.credentials.find((c) => c.registration_number === REG);
  expect(credential.in_force).toBe(true);
  expect(credential.credential_uid).toBe(reference);                 // the reference on screen is the one an owner assigns by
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
  // the professional reads the outcome: in force, by a person's document review (never an automatic register check),
  // with the reviewer's recorded reason — and still labelled development data
  const verified = panel.getByTestId('my-credential').filter({ hasText: REG });
  await expect(verified).toHaveAttribute('data-in-force', 'true');
  await expect(verified).toContainText('Verified (document reviewed)');
  await expect(verified.getByTestId('credential-latest-review')).toContainText('registration document checked (TEST FIXTURE)');
  await expect(verified.getByTestId('credential-latest-review')).toContainText('not an automatic register query');
  await expect(verified).toContainText('Development data');
  await expect(verified.getByTestId('credential-status')).toHaveAttribute('data-status', 'in_force');
  // M13-H05: the assignment the owner made — building, scope, validity
  const myAsg = panel.getByTestId('my-assignment');
  await expect(myAsg).toHaveCount(1);
  await expect(myAsg).toHaveAttribute('data-state', 'in_force');
  await expect(myAsg).toHaveAttribute('data-wsp', M.wsp_id);
  await expect(myAsg).toContainText('Scope: external walls and roof (TEST FIXTURE)');
  await expect(myAsg).toContainText('In force until');
  const form = panel.getByTestId('inspection-submit');
  await form.getByTestId('inspection-findings-input').fill('Hairline cracking at the north-east corner (TEST FIXTURE).');
  await form.getByTestId('inspection-scope-input').fill('external walls (TEST FIXTURE)');
  const nearJpg = await testCardJpeg(pro2.page, 'near', east(40), M.lat);
  const farJpg = await testCardJpeg(pro2.page, 'far', east(800), M.lat);
  await form.getByTestId('inspection-photos').setInputFiles([
    { name: 'near.jpg', mimeType: 'image/jpeg', buffer: nearJpg },
    { name: 'far.jpg', mimeType: 'image/jpeg', buffer: farJpg }]);
  await form.getByTestId('inspection-report').setInputFiles({ name: 'report.pdf', mimeType: 'application/pdf', buffer: PDF });
  await form.getByTestId('inspection-submit-button').click();
  const ins = panel.getByTestId('inspection-item').first();
  await expect(ins).toHaveAttribute('data-state', 'submitted');
  await expect(ins.locator('[data-testid="inspection-file"][data-location="within_tolerance"]')).toHaveCount(1);
  await expect(ins.locator('[data-testid="inspection-file"][data-location="flagged_beyond_tolerance"]')).toHaveCount(1);
  await expect(ins.getByTestId('inspection-flagged')).toContainText('1 location flag');
  // a submitted inspection cannot be attested yet: no action is offered to the professional
  await expect(ins.getByTestId('inspection-professionally_verified')).toHaveCount(0);
  // M13-H06: the professional's own record lists the inspection with its outcome so far
  await expect(panel.getByTestId('my-inspection')).toHaveCount(1);
  await expect(panel.getByTestId('my-inspection')).toHaveAttribute('data-state', 'submitted');
  // M13-H02: the professional opens their own photo — no reason is asked of an assigned professional
  const ownPhoto = ins.locator('[data-testid="inspection-file"][data-location="within_tolerance"]');
  await expect(ownPhoto.getByTestId('inspection-file-reason')).toHaveCount(0);
  await ownPhoto.getByTestId('inspection-file-open').click();
  await expect(ownPhoto.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true');
  await expect.poll(() => ownPhoto.getByTestId('inspection-file-preview').evaluate((el) => el.complete && el.naturalWidth)).toBe(96);

  // 5. the reviewer takes it under review
  await rev.context.close();
  const rev2 = await open(browser, M.reviewer, 'staff');
  const rpanel = rev2.panel;
  await rpanel.getByTestId('inspections-load').click();
  await expect(rpanel.getByTestId('inspections')).toHaveAttribute('data-capacity', 'credential_reviewer');
  const rins = rpanel.getByTestId('inspection-item').first();
  // M13-H03: the reviewer has the evidence at the point of decision. The report (C5) opens directly …
  const evidenceCalls = [];
  rev2.page.on('request', (r) => { if (/\/v1\/evidence\//.test(r.url())) evidenceCalls.push({ url: r.url(), reason: r.headers()['x-access-reason'] || null }); });
  const rReport = rins.locator('[data-testid="inspection-file"][data-category="inspection_report"]');
  await expect(rReport.getByTestId('inspection-file-reason')).toHaveCount(0);
  await rReport.getByTestId('inspection-file-open').click();
  await expect(rReport.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true');
  const [reportDownload] = await Promise.all([rev2.page.waitForEvent('download'), rReport.getByTestId('inspection-file-save').click()]);
  expect(sha256(fs.readFileSync(await reportDownload.path()))).toBe(sha256(PDF));
  // … a photo (C3) only as a break-glass read: the reason is asked for, and the screen says the read is recorded
  const rPhoto = rins.locator('[data-testid="inspection-file"][data-location="flagged_beyond_tolerance"]');
  await expect(rPhoto.getByTestId('inspection-file-flag')).toContainText('FLAGGED');           // the location flag beside its photo
  await expect(rPhoto.getByTestId('inspection-file-break-glass-note')).toContainText('the read is recorded with your reason');
  await expect(rPhoto.getByTestId('inspection-file-open')).toBeDisabled();
  await rPhoto.getByTestId('inspection-file-reason').fill('short');
  await expect(rPhoto.getByTestId('inspection-file-open')).toBeDisabled();
  await rPhoto.getByTestId('inspection-file-reason').fill('comparing the flagged photo with the stated findings (TEST FIXTURE)');
  await rPhoto.getByTestId('inspection-file-open').click();
  await expect(rPhoto.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true');
  const rImg = rPhoto.getByTestId('inspection-file-preview');
  expect(await rImg.getAttribute('src')).toMatch(/^blob:/);
  await expect.poll(() => rImg.evaluate((el) => el.complete && el.naturalWidth)).toBe(96);
  expect(evidenceCalls).toHaveLength(2);
  expect(evidenceCalls[1].url).toContain('break_glass=true');
  expect(evidenceCalls[1].reason).toBe('comparing the flagged photo with the stated findings (TEST FIXTURE)');
  expect(evidenceCalls[0].url).not.toContain('break_glass');
  await expect(rins.getByTestId('inspection-evidence-note')).toContainText('Opened in this session: 2 of 3');
  // M13-H19: closing the preview releases its object URL
  const rBlob = await rImg.getAttribute('src');
  await rPhoto.getByTestId('inspection-file-close').click();
  await expect(rPhoto.getByTestId('inspection-file-preview')).toHaveCount(0);
  expect(await rev2.page.evaluate(async (u) => { try { await fetch(u); return 'still readable'; } catch { return 'revoked'; } }, rBlob)).toBe('revoked');
  await rev2.page.screenshot({ path: testInfo.outputPath('m13-reviewer-evidence-at-decision.png'), fullPage: false });
  await rins.getByTestId(`inspection-reason-${await rins.getAttribute('data-uid')}`).fill('completeness checked (TEST FIXTURE)');
  await rins.getByTestId('inspection-under_review').click();
  await expect(rpanel.getByTestId('inspection-item').first()).toHaveAttribute('data-state', 'under_review');
  await expect(rpanel.getByTestId('inspection-item').first().getByTestId('inspection-professionally_verified')).toHaveCount(0);   // never the reviewer
  // M13-H04: the history — who acted in which capacity, why and when
  const rHistory = rpanel.getByTestId('inspection-item').first().getByTestId('inspection-history');
  await rHistory.locator('summary').click();
  const rEvents = rHistory.getByTestId('inspection-history-event');
  await expect(rEvents).toHaveCount(2);
  await expect(rEvents.nth(0)).toContainText('by the inspecting professional');
  await expect(rEvents.nth(1)).toContainText('by a designated reviewer');
  await expect(rEvents.nth(1)).toContainText('Reason: completeness checked (TEST FIXTURE)');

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
  await expect(panel2.getByTestId('inspection-item').first().getByTestId('inspection-verified-meaning')).toContainText('not a structural-safety certification');
  await expect(panel2.getByTestId('my-inspection')).toHaveAttribute('data-state', 'professionally_verified');     // the outcome, in the professional's record

  // 7. the owner reads it (audited) — with the credential it rests on and the flagged photo; a stranger cannot
  const own = await open(browser, OWNER, 'agent');
  await own.panel.getByTestId('inspections-load').click();
  await expect(own.panel.getByTestId('inspections')).toHaveAttribute('data-capacity', 'owner');
  const oins = own.panel.getByTestId('inspection-item').first();
  await expect(oins).toHaveAttribute('data-state', 'professionally_verified');
  await expect(oins.getByTestId('inspection-credential')).toContainText('document review');
  await expect(oins.getByTestId('inspection-flagged')).toBeVisible();
  await expect(own.panel.getByTestId('inspections-disclaimer')).toContainText('not a structural-safety certification');
  // the owner opens the evidence from the panel: both photos previewed (no reason asked of the owner), the report a download
  for (const loc of ['within_tolerance', 'flagged_beyond_tolerance']) {
    const f = oins.locator(`[data-testid="inspection-file"][data-location="${loc}"]`);
    await expect(f.getByTestId('inspection-file-reason')).toHaveCount(0);
    await f.getByTestId('inspection-file-open').click();
    await expect(f.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true');
    await expect.poll(() => f.getByTestId('inspection-file-preview').evaluate((el) => el.complete && el.naturalWidth)).toBe(96);
  }
  const oReport = oins.locator('[data-testid="inspection-file"][data-category="inspection_report"]');
  await oReport.getByTestId('inspection-file-open').click();
  await expect(oReport.getByTestId('inspection-file-save')).toContainText('Download');
  await oins.getByTestId('inspection-history').locator('summary').click();
  const oEvents = oins.getByTestId('inspection-history-event');
  await expect(oEvents).toHaveCount(3);
  expect(await oEvents.evaluateAll((els) => els.map((e) => [e.getAttribute('data-state'), e.getAttribute('data-capacity')])))
    .toEqual([['submitted', 'inspector'], ['under_review', 'credential_reviewer'], ['professionally_verified', 'inspector']]);
  await expect(oEvents.nth(2)).toContainText('I attest these observations within the stated scope (TEST FIXTURE)');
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

test('a reviewer rejects and suspends with a recorded reason; the professional reads each outcome; nobody else can decide', async ({ browser }, testInfo) => {
  test.setTimeout(300_000);
  const SECOND = 'weespas-pro-e2e-0302';
  const REG2 = `${REG}-R`;
  const decision = (reason) => ({ decision: 'verified', method: 'document_review', reason,
                                  reverify_by: new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10) });
  const api = async (sub, role) => playwrightRequest.newContext({ baseURL: state.api_url,
    extraHTTPHeaders: sub ? { Authorization: `Bearer ${await token(sub, role)}` } : {} });

  // 1. a second professional records a credential with its document
  const pro = await open(browser, SECOND, 'user');
  await pro.panel.getByTestId('professional-load').click();
  await pro.panel.getByTestId('credential-open').click();
  await pro.panel.getByTestId('credential-body').fill('Board of Registration of Architects (TEST FIXTURE)');
  await pro.panel.getByTestId('credential-number').fill(REG2);
  await pro.panel.getByTestId('credential-document').setInputFiles({ name: 'registration.pdf', mimeType: 'application/pdf', buffer: PDF });
  await pro.panel.getByTestId('credential-submit').click();
  await expect(pro.panel.getByTestId('my-credential').filter({ hasText: REG2 })).toContainText('Pending verification');
  await pro.context.close();
  const holderApi = await api(SECOND, 'user');
  const pending = (await (await holderApi.get('/v1/professional/me')).json()).credentials.find((c) => c.registration_number === REG2);
  expect(pending.in_force).toBe(false);
  expect(pending.latest_review).toBeNull();
  expect(pending.development_data).toBe(true);                       // a synthetic credential is labelled, never genuine
  expect(pending.documents).toHaveLength(1);                         // the evidence is kept with THIS professional's credential
  const uid = pending.credential_uid;
  const fileUid = pending.documents[0].file_uid;

  // 2. the same decision call the screen makes, from every account that is not a designated reviewer of somebody
  //    else's credential: refused by the service (the database decides), and nothing is recorded
  for (const [who, sub, role, want] of [['a stranger', STRANGER, 'user', 403], ['an undesignated staff member', 'weespas-staff-e2e-0499', 'staff', 403],
                                        ['the holder itself', SECOND, 'user', 403], ['the building owner', OWNER, 'agent', 403],
                                        ['nobody (no session)', null, null, 401]]) {
    const ctx = await api(sub, role);
    const r = await ctx.post(`/v1/professional/credentials/${uid}/reviews`, { data: decision(`unauthorised attempt by ${who}`) });
    expect(r.status(), `${who} → ${r.status()} ${await r.text()}`).toBe(want);
    if (sub && sub !== SECOND) {                                     // nor may they read the holder's document
      const f = await ctx.get(`/v1/evidence/${fileUid}`);
      expect([403, 404], `${who} reading the document → ${f.status()}`).toContain(f.status());
    }
    await ctx.dispose();
  }
  const still = (await (await holderApi.get('/v1/professional/me')).json()).credentials.find((c) => c.credential_uid === uid);
  expect(still.in_force).toBe(false);
  expect(still.latest_review).toBeNull();

  // 3. the designated reviewer inspects the document and REJECTS it with a reason; then SUSPENDS the credential the
  //    first journey verified
  const rev = await open(browser, M.reviewer, 'staff');
  await rev.panel.getByTestId('review-load').click();
  const item = rev.panel.getByTestId('review-item').filter({ hasText: REG2 });
  await expect(item).toContainText('Development data');
  await item.getByTestId('review-document-open').click();
  await expect(item.getByTestId('review-document-checked')).toHaveAttribute('data-match', 'true');
  await item.getByRole('textbox', { name: 'Reason (recorded)' }).fill('the document does not show a current registration (TEST FIXTURE)');
  await item.getByTestId('review-reject').click();
  await expect(rev.panel.getByTestId('review-item').filter({ hasText: REG2 })).toHaveCount(0);   // a rejected credential leaves the queue
  const first = rev.panel.getByTestId('review-item').filter({ hasText: REG }).filter({ hasNotText: REG2 });
  await expect(first.getByTestId('credential-latest-review')).toHaveAttribute('data-decision', 'verified');   // the earlier decision is still on record
  await first.getByRole('textbox', { name: 'Reason (recorded)' }).fill('suspended pending re-verification (TEST FIXTURE)');
  // M13-H14: a reason alone does not unlock a decision; this one is taken by manual register lookup, which needs the
  // register consulted and the date — both recorded
  await expect(first.getByTestId('review-suspend')).toBeDisabled();
  await first.getByTestId('review-method').selectOption('manual_register_lookup');
  await expect(first.getByTestId('review-gate')).toContainText('Name the register you consulted');
  await expect(first.getByTestId('review-suspend')).toBeDisabled();
  await first.getByTestId('review-register').fill('EBK public register (TEST FIXTURE)');
  await expect(first.getByTestId('review-gate')).toHaveCount(0);
  await first.getByTestId('review-suspend').click();
  await expect(rev.panel.getByTestId('review-item').filter({ hasText: REG }).filter({ hasNotText: REG2 }).getByTestId('review-state')).toContainText('Not in force: suspended');
  await rev.context.close();

  // 4. each professional reads their own outcome, with the recorded reason; neither credential is in force
  const pro2 = await open(browser, SECOND, 'user');
  await pro2.panel.getByTestId('professional-load').click();
  const rejected = pro2.panel.getByTestId('my-credential').filter({ hasText: REG2 });
  await expect(rejected).toHaveAttribute('data-in-force', 'false');
  await expect(rejected).toContainText('Not in force: rejected');
  await expect(rejected.getByTestId('credential-latest-review')).toContainText('the document does not show a current registration (TEST FIXTURE)');
  await expect(rejected).toContainText('Development data');
  await expect(rejected.getByTestId('credential-status')).toHaveAttribute('data-status', 'rejected');   // M13-H06: historical, not usable
  await expect(rejected.getByTestId('credential-status')).toContainText('a historical record, not usable');
  await pro2.context.close();
  const pro3 = await open(browser, INSPECTOR, 'user');
  await pro3.panel.getByTestId('professional-load').click();
  const suspended = pro3.panel.getByTestId('my-credential').filter({ hasText: REG }).filter({ hasNotText: REG2 });
  await expect(suspended).toHaveAttribute('data-in-force', 'false');
  await expect(suspended).toContainText('Not in force: suspended');
  await expect(suspended.getByTestId('credential-latest-review')).toContainText('suspended pending re-verification (TEST FIXTURE)');
  await expect(suspended.getByTestId('credential-latest-review')).toContainText('[register consulted: EBK public register (TEST FIXTURE) on ');
  await expect(suspended.getByTestId('credential-latest-review')).toContainText('register looked up by hand');
  await expect(suspended.getByTestId('credential-status')).toHaveAttribute('data-status', 'suspended');
  // the assignment the owner made is still time-boxed and listed, but the suspended credential makes it unusable:
  // no submission form is offered (the service would refuse one)
  await pro3.panel.getByTestId('inspections-load').click();
  await expect(pro3.panel.getByTestId('inspection-submit-no-credential').or(pro3.panel.getByTestId('inspections-forbidden'))).toBeVisible();
  await expect(pro3.panel.getByTestId('inspection-submit')).toHaveCount(0);
  // recorded, not asserted (it is the service's rule, not this screen's): does a professional whose credential is
  // suspended still READ the building's inspection records while the assignment is in force?
  testInfo.annotations.push({ type: 'observation', description: `suspended credential + assignment in force: the inspections read answered ${
    (await pro3.panel.getByTestId('inspections-forbidden').isVisible()) ? '403 (refused)' : '200 (still readable as assigned_professional)'}` });
  await pro3.context.close();

  // 5. a credential that is not in force is not treated as valid: the owner's assignment of the rejected one is refused
  const ownerApi = await api(OWNER, 'agent');
  const asg = await ownerApi.post(`/v1/assets/${encodeURIComponent(M.wsp_id)}/inspection-assignments`, {
    headers: { 'X-Weespas-Ownership-Attestation': await attestation(OWNER) },
    data: { action: 'assign', credential_uid: uid, scope: 'TEST FIXTURE', valid_until: new Date(Date.now() + 86400_000).toISOString() } });
  const insp = await holderApi.post('/v1/inspections', { data: { wsp_id: M.wsp_id, credential_uid: uid, inspected_on: new Date().toISOString().slice(0, 10),
    method: 'visual_external', findings: 'TEST FIXTURE', scope: 'TEST FIXTURE', idempotency_key: `e2e-${Date.now().toString(36)}`,
    files: [{ category: 'inspection_report', content_base64: PDF.toString('base64') }] } });
  expect(insp.status(), `an inspection on a rejected credential (assignment answered ${asg.status()}) → ${insp.status()} ${await insp.text()}`).toBeGreaterThanOrEqual(400);
  await ownerApi.dispose();
  await holderApi.dispose();
});

test('the panel under failure and on small screens: retry, one request per click, a refused read, a session that ends; phone / tablet / desktop; axe', async ({ browser }, testInfo) => {
  test.setTimeout(420_000);
  fs.mkdirSync(SHOTS, { recursive: true });
  const findings = [];
  const watch = (page) => {
    const seen = { console: [], pageErrors: [] };
    page.on('console', (m) => { if (m.type() === 'error') seen.console.push(m.text()); });
    page.on('pageerror', (e) => seen.pageErrors.push(String(e)));
    return seen;
  };

  // ---- 1. the reviewer's queue cannot be read: an error with a retry that works -------------------------------------------
  const rev = await open(browser, M.reviewer, 'staff');
  let fail = true;
  await rev.page.route('**/v1/professional/review-queue', async (route) => (fail
    ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'database_unavailable', message: 'The service is temporarily unavailable', request_id: 'req-e2e-1' } }) })
    : route.continue()));
  await rev.panel.getByTestId('review-load').click();
  const queueBox = rev.panel.getByTestId('credential-review');
  await expect(queueBox.getByRole('alert')).toContainText('The review queue could not be loaded');
  await expect(queueBox.getByRole('alert')).toContainText('req-e2e-1');
  fail = false;
  await queueBox.getByRole('button', { name: 'Try again' }).click();
  await expect(rev.panel.getByTestId('review-list').or(rev.panel.getByTestId('review-empty'))).toBeVisible();
  await rev.page.unroute('**/v1/professional/review-queue');

  // ---- 2. inspections: a second click while loading sends nothing; a file read that is refused, cut off, then works -----
  let reads = 0;
  await rev.page.route(`**/v1/assets/*/inspections`, async (route) => { reads += 1; await new Promise((r) => setTimeout(r, 800)); await route.continue(); });
  await rev.panel.getByTestId('inspections-load').dblclick();
  await expect(rev.panel.getByTestId('inspection-list')).toBeVisible({ timeout: 30_000 });
  expect(reads).toBe(1);
  await rev.page.unroute(`**/v1/assets/*/inspections`);
  const rins = rev.panel.getByTestId('inspection-item').first();
  const report = rins.locator('[data-testid="inspection-file"][data-category="inspection_report"]');
  let mode = 'forbidden';
  await rev.page.route('**/v1/evidence/**', async (route) => {
    if (mode === 'forbidden') return route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: { code: 'forbidden', message: 'this file is not available to this account' } }) });
    if (mode === 'cut') return route.abort('connectionreset');
    if (mode === 'tampered') return route.fulfill({ status: 200, contentType: 'application/pdf', body: Buffer.from('%PDF-1.4 not the recorded bytes') });
    return route.continue();
  });
  await report.getByTestId('inspection-file-open').click();
  await expect(report.getByTestId('inspection-file-error')).toContainText('not available to this account');
  mode = 'cut';
  await report.getByTestId('inspection-file-open').click();
  await expect(report.getByTestId('inspection-file-error')).toContainText('could not be reached');
  mode = 'tampered';
  await report.getByTestId('inspection-file-open').click();
  await expect(report.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'false');
  await expect(report.getByTestId('inspection-file-save')).toHaveCount(0);                       // bytes that do not match are never offered
  mode = 'real';
  await report.getByTestId('inspection-file-open').click();
  await expect(report.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true');
  await rev.page.unroute('**/v1/evidence/**');

  // ---- 3. a decision the REAL server refuses is shown as refused (the first journey left this inspection verified:
  //         the owner contests it; contesting it again is not a transition) ----------------------------------------------------
  const own = await open(browser, OWNER, 'agent');
  await own.panel.getByTestId('inspections-load').click();
  const oins = own.panel.getByTestId('inspection-item').first();
  await expect(oins).toHaveAttribute('data-state', 'professionally_verified');
  const uid = await oins.getAttribute('data-uid');
  // the connection drops mid-action: nothing recorded, said so; then the same button records it — once
  let posts = 0;
  let drop = true;
  await own.page.route('**/v1/inspections/*/transitions', async (route) => {
    posts += 1;
    if (!drop) return route.continue();
    await new Promise((r) => setTimeout(r, 700));              // still in flight when the second click of the double click lands
    return route.abort('connectionreset');
  });
  await oins.getByTestId(`inspection-reason-${uid}`).fill('the scope stated is not what was agreed (TEST FIXTURE)');
  await oins.getByTestId('inspection-contested').dblclick();
  await expect(oins.getByTestId('inspection-action-error')).toContainText('nothing was recorded');
  expect(posts).toBe(1);
  drop = false;
  await oins.getByTestId('inspection-contested').click();
  await expect(own.panel.getByTestId('inspection-item').first()).toHaveAttribute('data-state', 'contested');
  expect(posts).toBe(2);
  await own.page.unroute('**/v1/inspections/*/transitions');
  // the REAL server refuses a transition that is not one (contesting a contested inspection): a 4xx, nothing recorded.
  // (How the panel words a refused decision is a component test — InspectionPanel.test.tsx; a reviewer's stale screen
  // of this inspection offers no decision at all, below.)
  const ownerApi = await playwrightRequest.newContext({ baseURL: state.api_url, extraHTTPHeaders: { Authorization: `Bearer ${own.tok}` } });
  const refused = await ownerApi.post(`/v1/inspections/${uid}/transitions`, { data: { to: 'contested', reason: 'contesting twice (TEST FIXTURE)' } });
  expect(refused.status()).toBeGreaterThanOrEqual(400);
  expect(refused.status()).toBeLessThan(500);
  await ownerApi.dispose();
  const stale = rev.panel.getByTestId('inspection-item').first();                               // loaded before the owner contested
  await expect(stale).toHaveAttribute('data-state', 'professionally_verified');
  await expect(stale.getByTestId('inspection-under_review')).toHaveCount(0);                     // nothing is offered on a verified inspection
  // the history shows the owner's contest with its reason
  await own.panel.getByTestId('inspection-item').first().getByTestId('inspection-history').locator('summary').click();
  await expect(own.panel.getByTestId('inspection-item').first().getByTestId('inspection-history-event').last()).toContainText('by the building owner');
  await expect(own.panel.getByTestId('inspection-item').first().getByTestId('inspection-history-event').last()).toContainText('the scope stated is not what was agreed (TEST FIXTURE)');

  // ---- 4. the session ends mid-action: the REAL service answers 401 and the client ends the session — nothing is claimed --
  await authority('/__test/account', { sub: M.reviewer, active: false });
  await report.getByTestId('inspection-file-close').click();
  await report.getByTestId('inspection-file-open').click();                                     // the next action after the session ended
  // the client ends the session for the whole workbench (lib/access.ts); where the panel is still on screen for a
  // moment it says the session ended — never that the file was read
  await expect.poll(async () => (await rev.page.getByTestId('inspection-panel').count()) === 0
    || /Your session ended/.test(await report.getByTestId('inspection-file-error').textContent().catch(() => '') || ''), { timeout: 30_000 }).toBe(true);
  await expect(report.getByTestId('inspection-file-checked')).toHaveCount(0);
  await authority('/__test/account', { sub: M.reviewer, active: true });
  await rev.context.close();
  await own.context.close();

  // ---- 5. phone, tablet, desktop: nothing cut off sideways, every control named, focus visible, axe ----------------------
  let AxeBuilder = null;
  try { ({ default: AxeBuilder } = require('@axe-core/playwright')); } catch { /* asserted below */ }
  expect(AxeBuilder, '@axe-core/playwright must be in NODE_PATH (ci/e2e-tools)').not.toBeNull();
  for (const [device, viewport] of [['desktop', { width: 1440, height: 900 }], ['tablet', { width: 820, height: 1180 }], ['phone', { width: 393, height: 851 }]]) {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    const seen = watch(page);
    const tok = await token(OWNER, 'agent');
    await page.goto(`/?view=3d&ref=${encodeURIComponent(M.wsp_id)}&wt=${encodeURIComponent(tok)}`);
    await page.waitForFunction(() => !!window.__twin3dE2E, null, { timeout: 60_000 });
    await page.evaluate((v) => window.__twin3dE2E.jumpTo(v), { center: [M.lon, M.lat], zoom: 16.5, pitch: 55, bearing: -15 });
    const panel = page.getByTestId('inspection-panel').locator('visible=true').first();
    // on a narrow screen the details are a bottom sheet that a deep link leaves collapsed: the person opens its
    // "Building" tab (the workspace's own behaviour — the dot on the tab says a building is selected)
    const tab = page.getByTestId('sheet-tab-building');
    if (await tab.isVisible().catch(() => false)) {
      await expect(page.getByTestId('inspection-panel')).toHaveCount(1, { timeout: 90_000 });
      await tab.click();
    }
    try {
      await expect(panel).toBeVisible({ timeout: 90_000 });
    } catch {
      findings.push(`${device}: the inspection panel did not become visible for a selected building`);
      fs.writeFileSync(path.join(SHOTS, `twin-panel-${device}-NOT-VISIBLE.png`), await page.screenshot());
      await context.close();
      continue;
    }
    await panel.getByTestId('inspections-load').click();
    await expect(panel.getByTestId('inspection-list')).toBeVisible({ timeout: 30_000 });
    const item = panel.getByTestId('inspection-item').first();
    const photo = item.locator('[data-testid="inspection-file"][data-location="within_tolerance"]');
    await photo.getByTestId('inspection-file-open').click();
    await expect(photo.getByTestId('inspection-file-preview')).toBeVisible({ timeout: 30_000 });
    await expect(panel.getByTestId('credential-open')).toBeVisible({ timeout: 30_000 });      // the record loads with the inspections
    // nothing of the panel sticks out of its scrolling container sideways
    const overflow = await panel.evaluate((root) => {
      let box = root.parentElement;
      while (box && !/(auto|scroll)/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
      const frame = (box || document.documentElement).getBoundingClientRect();
      const out = [];
      for (const el of root.querySelectorAll('*')) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && (r.right > frame.right + 1 || r.left < frame.left - 1)) out.push(`${el.tagName.toLowerCase()}[${el.getAttribute('data-testid') || ''}] [${Math.round(r.left)}, ${Math.round(r.right)}] frame [${Math.round(frame.left)}, ${Math.round(frame.right)}]`);
      }
      return out.slice(0, 8);
    });
    if (overflow.length) findings.push(`${device}: sideways overflow ${JSON.stringify(overflow)}`);
    const unnamed = await panel.evaluate((root) => [...root.querySelectorAll('button, a, input, textarea, select')].filter((el) => {
      const label = el.getAttribute('aria-label') || (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.textContent) || el.textContent;
      return !(label || '').trim();
    }).map((el) => el.outerHTML.slice(0, 120)));
    if (unnamed.length) findings.push(`${device}: controls without a name ${JSON.stringify(unnamed)}`);
    // keyboard: the action is reachable and the focused control shows its focus indicator
    await photo.getByTestId('inspection-file-close').focus();
    await page.keyboard.press('Tab');
    const focusShown = await page.evaluate(() => { const cs = getComputedStyle(document.activeElement); return cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0; });
    if (!focusShown) findings.push(`${device}: a control focused with the keyboard shows no focus indicator (${await page.evaluate(() => document.activeElement.outerHTML.slice(0, 100))})`);
    await panel.getByTestId('credential-open').focus();                                         // an action taken with the keyboard alone
    await page.keyboard.press('Enter');
    await expect(panel.getByTestId('credential-form')).toBeVisible();
    const axe = await new AxeBuilder({ page }).include('[data-testid="inspection-panel"]').withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
    const serious = axe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
      .map((v) => `${v.id} (${v.impact}) × ${v.nodes.length}: ${v.nodes.slice(0, 3).map((n) => `${String(n.target[0]).slice(0, 80)}${n.any?.[0]?.data?.contrastRatio ? ` ${n.any[0].data.contrastRatio}:1` : ''}`).join(' | ')}`);
    if (serious.length) findings.push(`${device}: axe ${JSON.stringify(serious)}`);
    fs.writeFileSync(path.join(SHOTS, `twin-panel-${device}.png`), await page.screenshot());
    await panel.screenshot({ path: path.join(SHOTS, `twin-panel-${device}-panel.png`) }).catch(() => {});
    if (seen.pageErrors.length) findings.push(`${device}: page errors ${JSON.stringify(seen.pageErrors)}`);
    await context.close();
  }
  fs.writeFileSync(path.join(SHOTS, 'findings.json'), JSON.stringify(findings, null, 1));
  expect(findings).toEqual([]);
});
