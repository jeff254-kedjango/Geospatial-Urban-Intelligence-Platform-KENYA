// M13 — the building OWNER's professional-verification journey, in a real browser, across REAL Weespas and twin
// processes (run-auth-e2e.sh starts the twin side for this spec; findings M13-H01, H02, H04, H14 audit order, H15, H19, H20).
//
//   owner signs in → dashboard → "Inspections & professionals" → assigns the professional by the credential reference the
//   professional gave them (scope + valid-until) → the professional submits an inspection with two photos and a report →
//   a designated reviewer reads the evidence and takes it under review → the professional attests it → the owner reads
//   the result, opens every file (re-hashed in the browser), reads the history → renews → withdraws with a reason → the
//   professional can no longer submit or read. Another agent, an ordinary user and nobody at all are refused everywhere.
//
// WHO ACTS WHERE. Every OWNER step is made in the Weespas web client — no owner call goes to an API directly; the
// assignment is the one the screen sends. The PROFESSIONAL and the REVIEWER work in the Twin workbench, which this
// stack does not serve: here they act through the REAL twin API with REAL Weespas session tokens (introspected at this
// Weespas; the twin database decides from the assertion Weespas's session authority signs). Their SCREEN journey — the
// same calls, driven through the Twin web client — is twin/e2e/inspection.e2e.cjs. Stated plainly so that nothing here
// is read as a screen test of the workbench.
//
// WHAT IS REAL: the Weespas API (role-separated PostgreSQL, real sessions, its ownership rule, the ownership
// attestation it signs), the twin API and database (migration 0029's audited functions, the evidence object store, the
// SHA-256 computed at upload, the EXIF position read and the PostGIS distance check), the HTTP hop between them, the
// production build of the web client in Chromium. WHAT IS NOT REAL-WORLD DATA: every account is a throwaway; the
// building identity is a DEVELOPMENT identity for a genuine M4 candidate footprint ("Development data" on every
// screen); the credential, its document, the photos (drawn on a canvas — not photographs) and the report are SYNTHETIC;
// the reviewer designation is a TEST FIXTURE written into the throwaway twin database. Nothing here is real-data evidence.
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { test, expect, request: playwrightRequest } = require('@playwright/test');
const h = require('./helpers.cjs');

const TWIN = process.env.E2E_TWIN === '1';
test.skip(!TWIN, 'needs the twin beside Weespas: run with E2E_TWIN=1 E2E_TWIN_POINTS=… (see run-auth-e2e.sh)');

const STATE = TWIN ? JSON.parse(fs.readFileSync(process.env.E2E_TWIN_STATE, 'utf8')) : {};
const RUN_DIR = path.dirname(process.env.E2E_OUTBOX || os.tmpdir());
const SHOTS = path.join(process.env.E2E_OUTPUT_DIR || os.tmpdir(), 'm13-owner-screens');
const PDF = Buffer.from('%PDF-1.4\n% SYNTHETIC e2e fixture - not a real document\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n');
const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');

// No screen may assert structural safety: these words may appear only inside the negated disclaimers below.
const NEGATED_DISCLAIMERS = [
  'not a structural-safety certification',
  'not a safety guarantee',
  'not a regulatory determination',
  'not evidence of good condition',
];
function safetyClaims(text) {
  let t = text.toLowerCase().replace(/[‘’]/g, "'").replace(/\s+/g, ' ');
  for (const phrase of NEGATED_DISCLAIMERS) t = t.split(phrase).join(' ');
  return ['safe', 'sound', 'certified', 'structurally', 'guarantee'].filter((w) => t.includes(w));
}

function twinSide(args) {
  return execFileSync(process.env.E2E_TWIN_PYTHON, ['-m', 'PE.twin.e2e.m12_twin_side', ...args],
    { encoding: 'utf8', env: process.env, stdio: ['ignore', 'pipe', 'pipe'] });
}
const twinRows = (sql, params = {}) => JSON.parse(twinSide(['query', '--state', process.env.E2E_TWIN_STATE, sql, '--params', JSON.stringify(params)]));

async function withRoles(tag, roles) {
  const person = await h.signUpViaApi(h.newPerson(tag));
  if (roles) {
    const admin = await h.adminApi();
    const grant = await admin.patch(`admin/users/${person.id}/roles`, { data: { roles } });
    expect(grant.status(), await grant.text()).toBe(200);
    await admin.dispose();
  }
  return person;
}

/** The twin API as `person`: a REAL Weespas telemetry token of their session (GET /insar/session-token), re-minted per use. */
async function twinApi(person) {
  const api = await h.apiContext(person.token);
  const r = await api.get('insar/session-token');
  expect(r.status(), await r.text()).toBe(200);
  const { token } = await r.json();
  await api.dispose();
  return playwrightRequest.newContext({ baseURL: STATE.api_url, extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
}

/** A listing of `owner` at the genuine candidate's interior point, linked to the building by the REAL reference workflow. */
async function linkedListing(owner, tag) {
  const seeded = h.runPython(['-m', 'PE.weespas.e2e.seed_listing_e2e', 'category', 'apartment']);
  expect(seeded.status, seeded.stderr).toBe(0);
  const api = await h.apiContext(owner.token);
  const created = await api.post('properties', { data: {
    title: `M13 e2e flat ${tag}`, description: 'Synthetic listing for the inspection journey.', price: 52000, currency: 'KES',
    listing_type: 'rent', category: 'apartment', location_name: 'Kilimani',
    latitude: STATE.listing_point.lat, longitude: STATE.listing_point.lon } });
  expect(created.status(), await created.text()).toBe(201);
  const listing = await created.json();
  const bundle = path.join(RUN_DIR, `m13-refs-${tag}.json`);
  const result = path.join(RUN_DIR, `m13-refs-${tag}.result.json`);
  const exported = h.runPython(['-m', 'PE.weespas.scripts.building_references', 'export', '--out', bundle]);
  expect(exported.status, exported.stderr).toBe(0);
  twinSide(['link', '--state', process.env.E2E_TWIN_STATE, bundle, '--out', result]);
  const applied = h.runPython(['-m', 'PE.weespas.scripts.building_references', 'apply', result]);
  expect(applied.status, applied.stderr).toBe(0);
  const identity = await (await api.get(`properties/${listing.id}/building-identity`)).json();
  expect(identity.status).toBe('linked');
  expect(identity.wsp_id).toBe(STATE.wsp_id);
  await api.dispose();
  return listing;
}

async function signIn(page, person) {
  await h.passwordLoginViaUi(page, person.email, person.password);
  await expect.poll(() => h.storedToken(page), { timeout: 20_000 }).toBeTruthy();
}

// An EXIF GPS block (twin/inspection/files.py reads it; the position never comes from the client)
function exifApp1(lon, lat) {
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
  const body = Buffer.concat([Buffer.from('Exif\0\0', 'binary'), tiff]);
  return Buffer.concat([Buffer.from([0xff, 0xe1]), be16(body.length + 2), body]);
}
/** A REAL, decodable JPEG drawn by this browser on a canvas (a labelled test card — not a photograph) with an EXIF
 *  position spliced in after the SOI marker. */
async function testCardJpeg(page, label, lon, lat) {
  const b64 = await page.evaluate((text) => {
    const c = document.createElement('canvas'); c.width = 96; c.height = 64;
    const g = c.getContext('2d'); g.fillStyle = '#8a5a2b'; g.fillRect(0, 0, 96, 64);
    g.fillStyle = '#ffffff'; g.font = '12px sans-serif'; g.fillText('TEST CARD', 8, 24); g.fillText(text, 8, 44);
    return c.toDataURL('image/jpeg', 0.85).split(',')[1];
  }, label);
  const jpg = Buffer.from(b64, 'base64');
  expect(jpg[0] === 0xff && jpg[1] === 0xd8).toBe(true);
  return Buffer.concat([jpg.subarray(0, 2), exifApp1(lon, lat), jpg.subarray(2)]);
}
const east = (m) => STATE.footprint_centre.lon + m / (111320 * Math.cos((STATE.footprint_centre.lat * Math.PI) / 180));

/** Console errors, page errors and failed requests of a page — the journey must produce none of its own. */
function watch(page) {
  const seen = { console: [], pageErrors: [], failed: [] };
  // The site's shell asks fonts.googleapis.com / fonts.gstatic.com for its typefaces (index.html — not this screen). The
  // run has no route out (ci/netns.sh), so that one request cannot resolve: it is recorded apart, never as this
  // screen's failure. Every other failed request or console error counts.
  const FONTS = /fonts\.(googleapis|gstatic)\.com/;
  seen.fonts = 0;
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    if (/ERR_NAME_NOT_RESOLVED|ERR_INTERNET_DISCONNECTED/.test(m.text()) && FONTS.test((m.location() || {}).url || '')) { seen.fonts += 1; return; }
    // this spec's own probe of a REVOKED object URL (fetch(blob:…) must fail — that is the assertion): not a page error
    if (/ERR_FILE_NOT_FOUND/.test(m.text()) && String((m.location() || {}).url || '').startsWith('blob:')) { seen.revokedProbes = (seen.revokedProbes || 0) + 1; return; }
    seen.console.push(m.text());
  });
  page.on('pageerror', (e) => seen.pageErrors.push(String(e)));
  // a request the page itself cancelled (a navigation, a reload, a download of a blob: URL) is not a failed request
  page.on('requestfailed', (r) => { const why = r.failure() ? r.failure().errorText : ''; if (FONTS.test(r.url())) { seen.fonts += 1; return; } if (!/ERR_ABORTED/.test(why) && !r.url().startsWith('blob:')) seen.failed.push(`${r.method()} ${r.url()} ${why}`); });
  return seen;
}

async function openInspections(page, listing) {
  await page.goto('/stats');
  const link = page.locator(`[data-testid="inspections-link-${listing.id}"], [data-testid="inspections-link-card-${listing.id}"]`).locator('visible=true').first();
  await expect(link).toBeVisible({ timeout: 30_000 });
  await link.click();
  await expect(page).toHaveURL(new RegExp(`/properties/${listing.id}/inspections`));
  await expect(page.getByTestId('assign-section')).toBeVisible({ timeout: 30_000 });
}

async function assign(page, reference, scope, days) {
  await page.getByTestId('assign-reference').fill(reference);
  await page.getByTestId('assign-scope').fill(scope);
  const day = new Date(Date.now() + days * 86400_000);
  const ymd = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
  await page.getByTestId('assign-until').fill(ymd);
  await page.getByTestId('assign-review').click();
}

test.describe.configure({ mode: 'serial' });

// shared by the tests of this file (serial): the world the first journey builds
const W = {};

test('the owner assigns a professional, reads the verified inspection with its evidence and history, renews, withdraws; everyone else is refused', async ({ page, browser }, testInfo) => {
  test.setTimeout(600_000);
  fs.mkdirSync(SHOTS, { recursive: true });
  const tag = `${testInfo.project.name}-${Date.now().toString(36)}`;
  const REG = `TEST/E2E-${Date.now().toString(36)}`;
  const owner = await withRoles('m13owner', ['user', 'agent']);
  const otherOwner = await withRoles('m13other', ['user', 'agent']);
  const stranger = await withRoles('m13stranger', null);
  const pro = await withRoles('m13pro', null);
  const reviewer = await withRoles('m13reviewer', ['user', 'staff']);
  twinSide(['designate-reviewer', '--state', process.env.E2E_TWIN_STATE, '--subject', reviewer.id]);     // TEST FIXTURE designation
  const listing = await linkedListing(owner, tag);
  Object.assign(W, { owner, otherOwner, stranger, pro, reviewer, listing });

  // ---- the professional records a credential (pending); the reviewer OPENS its document, then verifies it -----------------
  let proApi = await twinApi(pro);
  const recorded = await proApi.post('/v1/professional/credentials', { data: {
    profession: 'structural_engineer', body: 'Engineers Board of Kenya (TEST FIXTURE)', registration_number: REG,
    expires_on: new Date(Date.now() + 300 * 86400_000).toISOString().slice(0, 10), document: { content_base64: PDF.toString('base64') } } });
  expect(recorded.status(), await recorded.text()).toBe(201);
  const credentialUid = (await recorded.json()).credential.credential_uid;
  W.credentialUid = credentialUid;
  let revApi = await twinApi(reviewer);
  const queue = await (await revApi.get('/v1/professional/review-queue')).json();
  const queued = queue.credentials.find((c) => c.credential_uid === credentialUid);
  expect(queued.development_data).toBe(true);
  expect(queued.documents).toHaveLength(1);
  const docRead = await revApi.get(`/v1/evidence/${queued.documents[0].file_uid}`, { headers: { 'X-Access-Reason': 'credential review: reading the registration document (TEST)' } });
  expect(docRead.status()).toBe(200);
  expect(sha256(await docRead.body())).toBe(queued.documents[0].sha256);
  const verify = await revApi.post(`/v1/professional/credentials/${credentialUid}/reviews`, { data: {
    decision: 'verified', method: 'document_review', reason: 'registration document checked (TEST FIXTURE)',
    reverify_by: new Date(Date.now() + 200 * 86400_000).toISOString().slice(0, 10) } });
  expect(verify.status(), await verify.text()).toBe(201);
  // M13-H14: the reviewer's read of the document IS audited, and its audit row precedes the decision
  const order = twinRows(`SELECT a.action, a.at < r.recorded_at
                            FROM restricted_access_audit a, professional_credential_review r
                           WHERE a.subject = :rev AND a.action = 'evidence.file.read.credential_reviewer' AND a.reason LIKE :f
                             AND r.credential_uid = CAST(:c AS uuid) AND r.reviewer_subject = :rev`,
  { rev: reviewer.id, f: `credential_document ${queued.documents[0].file_uid}:%`, c: credentialUid });
  expect(order).toEqual([['evidence.file.read.credential_reviewer', true]]);

  // ---- the owner: dashboard → Inspections & professionals -----------------------------------------------------------------
  const seen = watch(page);
  await signIn(page, owner);
  await openInspections(page, listing);
  await expect(page.getByTestId('inspections-disclaimer')).toContainText('not a structural-safety certification');
  await expect(page.getByTestId('inspections-wording')).toContainText('A condition statement you record yourself cannot');
  await expect(page.getByTestId('development-data-badge')).toContainText('Development data');
  await expect(page.getByTestId('assignments-none-active')).toBeVisible();
  await expect(page.getByTestId('inspections-empty')).toContainText('not evidence of good condition');
  await expect(page.getByTestId('assign-no-directory')).toContainText('There is no directory of professionals');

  // a reference nobody holds: the registry's refusal, nothing recorded
  await assign(page, crypto.randomUUID(), 'external walls and roof (TEST FIXTURE)', 3);
  await expect(page.getByTestId('assign-confirm')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('assign-confirm-button').click();
  await expect(page.getByTestId('assign-error')).toContainText('no professional holds this credential reference', { timeout: 30_000 });
  await page.getByTestId('assign-change').click();

  // the reference the professional gave the owner: reviewed, then assigned — through the screen, with the attestation Weespas signs
  await assign(page, credentialUid, 'external walls and roof (TEST FIXTURE)', 3);
  const confirm = page.getByTestId('assign-confirm');
  await expect(confirm).toBeVisible({ timeout: 30_000 });
  const summary = confirm.getByTestId('assign-credential-summary');
  await expect(summary).toBeVisible();
  W.summaryAvailable = (await summary.getAttribute('data-available')) === 'true';
  if (W.summaryAvailable) {                      // a registry with the owner lookup: the public summary, before anything is recorded
    await expect(summary).toContainText(REG);
    await expect(confirm.getByTestId('assign-credential-state')).toContainText('Verified by a designated reviewer and in force');
  } else {                                       // a registry without it: said so — nothing is guessed
    await expect(summary).toContainText('returned no summary for this reference');
  }
  expect(twinRows('SELECT count(*) FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w', { w: STATE.wsp_id })).toEqual([[0]]);
  await testInfo.attach('assign-confirm.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });
  const assignPosts = [];
  page.on('request', (r) => { if (r.method() === 'POST' && r.url().endsWith('/inspections/assignments')) assignPosts.push(r.url()); });
  await page.getByTestId('assign-confirm-button').dblclick();                                  // a double click sends ONE request
  const result = page.getByTestId('assignment-result');
  await expect(result).toHaveAttribute('data-credential-in-force', 'true', { timeout: 30_000 });
  await expect(result).toContainText('The professional is assigned until');
  expect(assignPosts).toHaveLength(1);
  const active = page.getByTestId('assignments-active').getByTestId('assignment-item');
  await expect(active).toHaveCount(1);
  await expect(active.getByTestId('assignment-state')).toHaveText('In force');
  await expect(active.getByTestId('assignment-scope')).toHaveText('external walls and roof (TEST FIXTURE)');
  await expect(active.getByTestId('assignment-credential-state')).toContainText('verified by a designated reviewer and in force');
  await expect(active.getByTestId('assignment-reference')).toHaveText(credentialUid);
  expect(twinRows(`SELECT s.action, s.assigned_by_subject, s.professional_subject, s.scope, s.basis, s.development_data, s.valid_until > now()
                     FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w ORDER BY s.recorded_at`, { w: STATE.wsp_id }))
    .toEqual([['assign', owner.id, pro.id, 'external walls and roof (TEST FIXTURE)', 'owner_link', true, true]]);

  // ---- the professional submits an inspection: two photos (40 m and 800 m from the building) and a report ------------------
  const near = await testCardJpeg(page, 'near', east(40), STATE.footprint_centre.lat);
  const far = await testCardJpeg(page, 'far', east(800), STATE.footprint_centre.lat);
  proApi = await twinApi(pro);
  const submitted = await proApi.post('/v1/inspections', { data: {
    wsp_id: STATE.wsp_id, credential_uid: credentialUid, inspected_on: new Date(Date.now() - 86400_000).toISOString().slice(0, 10), method: 'visual_external',
    findings: 'Hairline cracking at the north-east corner (TEST FIXTURE).', scope: 'external walls (TEST FIXTURE)', idempotency_key: `e2e-${Date.now().toString(36)}`,
    files: [{ category: 'site_photo', content_base64: near.toString('base64') }, { category: 'site_photo', content_base64: far.toString('base64') },
            { category: 'inspection_report', content_base64: PDF.toString('base64') }] } });
  expect(submitted.status(), await submitted.text()).toBe(201);
  const inspectionUid = (await submitted.json()).inspection.inspection_uid;
  W.inspectionUid = inspectionUid;

  // ---- the reviewer reads the evidence, then takes the inspection under review ------------------------------------------
  revApi = await twinApi(reviewer);
  const rview = await (await revApi.get(`/v1/assets/${encodeURIComponent(STATE.wsp_id)}/inspections`)).json();
  expect(rview.capacity).toBe('credential_reviewer');
  const rfiles = rview.inspections[0].files;
  const report = rfiles.find((f) => f.category === 'inspection_report');
  const photo = rfiles.find((f) => f.location_check === 'flagged_beyond_tolerance');
  expect((await revApi.get(report.href)).status()).toBe(200);                                   // C5: a reviewer reads it
  expect((await revApi.get(photo.href)).status()).toBe(403);                                    // C3: not without break-glass
  // … nor with a reason too short to be one (refused: 403 by the database's rule, or 422 where the API checks it first)
  expect([403, 422]).toContain((await revApi.get(`${photo.href}?break_glass=true`, { headers: { 'X-Access-Reason': 'short' } })).status());
  const glass = await revApi.get(`${photo.href}?break_glass=true`, { headers: { 'X-Access-Reason': 'comparing the flagged photo with the stated findings (TEST)' } });
  expect(glass.status()).toBe(200);
  expect(sha256(await glass.body())).toBe(photo.sha256);
  const taken = await revApi.post(`/v1/inspections/${inspectionUid}/transitions`, { data: { to: 'under_review', reason: 'completeness checked (TEST FIXTURE)' } });
  expect(taken.status(), await taken.text()).toBe(200);
  expect((await revApi.post(`/v1/inspections/${inspectionUid}/transitions`, { data: { to: 'professionally_verified', reason: 'a reviewer never attests' } })).status()).toBe(403);
  // ---- the professional attests it --------------------------------------------------------------------------------------
  proApi = await twinApi(pro);
  const attested = await proApi.post(`/v1/inspections/${inspectionUid}/transitions`, { data: { to: 'professionally_verified', reason: 'I attest these observations within the stated scope (TEST FIXTURE)' } });
  expect(attested.status(), await attested.text()).toBe(200);

  // ---- the owner reads the result -------------------------------------------------------------------------------------------
  await page.reload();
  const item = page.getByTestId('inspection-item');
  await expect(item).toHaveCount(1, { timeout: 30_000 });
  await expect(item).toHaveAttribute('data-state', 'professionally_verified');
  await expect(item.getByTestId('inspection-state')).toHaveText('Professionally verified');
  await expect(item.getByTestId('inspection-development')).toContainText('Development data');
  await expect(item.getByTestId('inspection-findings')).toContainText('Hairline cracking at the north-east corner');
  await expect(item.getByTestId('inspection-credential')).toContainText(REG);
  await expect(item.getByTestId('inspection-credential')).toContainText('not an automatic register query');
  await expect(item.getByTestId('inspection-verified-meaning')).toContainText('not a structural-safety certification');
  await expect(item.getByTestId('inspection-flagged')).toContainText('1 location flag');
  // the history: every event, oldest first, with the capacity of who acted and the reason
  const events = item.getByTestId('inspection-history-event');
  await expect(events).toHaveCount(3);
  expect(await events.evaluateAll((els) => els.map((e) => [e.getAttribute('data-state'), e.getAttribute('data-capacity')])))
    .toEqual([['submitted', 'inspector'], ['under_review', 'credential_reviewer'], ['professionally_verified', 'inspector']]);
  await expect(events.nth(1)).toContainText('completeness checked (TEST FIXTURE)');
  await expect(events.nth(2)).toContainText('I attest these observations within the stated scope (TEST FIXTURE)');

  // every evidence file: opened on the click through Weespas (never a public URL), re-hashed in the browser
  const fileRequests = [];
  page.on('request', (r) => { if (/\/inspections\/evidence\//.test(r.url())) fileRequests.push({ url: r.url(), auth: !!r.headers().authorization }); });
  const files = item.getByTestId('inspection-file');
  await expect(files).toHaveCount(3);
  expect(fileRequests).toHaveLength(0);                                                          // nothing was fetched before a click
  const flagged = item.locator('[data-testid="inspection-file"][data-location="flagged_beyond_tolerance"]');
  await expect(flagged.getByTestId('inspection-file-flag')).toContainText('FLAGGED');           // the flag sits beside its photo
  for (const loc of ['within_tolerance', 'flagged_beyond_tolerance']) {
    const f = item.locator(`[data-testid="inspection-file"][data-location="${loc}"]`);
    await f.getByTestId('inspection-file-open').click();
    await expect(f.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true', { timeout: 30_000 });
    const img = f.getByTestId('inspection-file-preview');
    await expect(img).toBeVisible();
    expect(await img.getAttribute('src')).toMatch(/^blob:/);                                     // an object URL of this page
    await expect.poll(() => img.evaluate((el) => el.complete && el.naturalWidth)).toBe(96);     // it really is the picture
  }
  const pdf = item.locator('[data-testid="inspection-file"][data-category="inspection_report"]');
  await pdf.getByTestId('inspection-file-open').click();
  await expect(pdf.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true', { timeout: 30_000 });
  await expect(pdf.getByTestId('inspection-file-preview')).toHaveCount(0);                       // a PDF is a download
  const [download] = await Promise.all([page.waitForEvent('download'), pdf.getByTestId('inspection-file-save').click()]);
  expect(download.suggestedFilename()).toMatch(/^inspection-evidence-[0-9a-f-]{36}\.pdf$/);
  expect(sha256(fs.readFileSync(await download.path()))).toBe(sha256(PDF));
  expect(fileRequests).toHaveLength(3);
  for (const r of fileRequests) { expect(r.url.startsWith(process.env.E2E_API_URL)).toBe(true); expect(r.auth).toBe(true); }
  // each owner read of a file is audited at the twin, as the owner
  expect(twinRows(`SELECT count(*) FROM restricted_access_audit WHERE subject = :o AND action = 'evidence.file.read.owner'`, { o: owner.id })).toEqual([[3]]);
  // M13-H19: closing a preview releases its object URL — the picture is gone from the page
  const first = item.locator('[data-testid="inspection-file"][data-location="within_tolerance"]');
  const blobUrl = await first.getByTestId('inspection-file-preview').getAttribute('src');
  await first.getByTestId('inspection-file-close').click();
  await expect(first.getByTestId('inspection-file-preview')).toHaveCount(0);
  expect(await page.evaluate(async (u) => { try { await fetch(u); return 'still readable'; } catch { return 'revoked'; } }, blobUrl)).toBe('revoked');
  await first.getByTestId('inspection-file-open').click();
  await expect(first.getByTestId('inspection-file-preview')).toBeVisible({ timeout: 30_000 });

  // no text of the page asserts structural safety (the negated disclaimers aside)
  const pageText = await page.locator('.cond-page').innerText();
  expect(pageText.length).toBeGreaterThan(800);
  expect(safetyClaims(pageText)).toEqual([]);
  fs.writeFileSync(path.join(SHOTS, `owner-result-${testInfo.project.name}.png`), await page.screenshot({ fullPage: true }));

  // ---- renew: a NEW time box; the earlier record is kept ------------------------------------------------------------------
  const asg = page.getByTestId('assignments-active').getByTestId('assignment-item');
  await asg.getByTestId('assignment-renew').click();
  const later = new Date(Date.now() + 20 * 86400_000);
  await asg.getByTestId('assignment-renew-until').fill(`${later.getFullYear()}-${String(later.getMonth() + 1).padStart(2, '0')}-${String(later.getDate()).padStart(2, '0')}`);
  await asg.getByTestId('assignment-renew-confirm').click();
  await expect(page.getByTestId('assignment-result')).toHaveAttribute('data-action', 'renew', { timeout: 30_000 });
  await expect(page.getByTestId('assignments-active').getByTestId('assignment-item')).toHaveCount(1);
  expect(twinRows(`SELECT s.action FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w ORDER BY s.recorded_at`, { w: STATE.wsp_id }))
    .toEqual([['assign'], ['assign']]);

  // ---- another agent, an ordinary user, nobody: refused on every route; nothing learnt; nothing left in the twin -----------
  const other = await browser.newContext();
  const visitor = await other.newPage();
  await signIn(visitor, otherOwner);
  await visitor.goto(`/properties/${listing.id}/inspections`);
  await expect(visitor.getByTestId('inspections-refusal')).toBeVisible({ timeout: 30_000 });
  await expect(visitor.getByTestId('assign-section')).toHaveCount(0);
  await expect(visitor.getByTestId('inspections-section')).toHaveCount(0);
  await expect(visitor.locator('body')).not.toContainText(REG);
  await expect(visitor.locator('body')).not.toContainText('Hairline cracking');
  fs.writeFileSync(path.join(SHOTS, `other-owner-refusal-${testInfo.project.name}.png`), await visitor.screenshot({ fullPage: true }));
  await other.close();
  const someFile = (await (await (await twinApi(reviewer)).get(`/v1/assets/${encodeURIComponent(STATE.wsp_id)}/inspections`)).json()).inspections[0].files[0].file_uid;
  const base = `properties/${listing.id}/inspections`;
  for (const [who, person, want] of [['another agent', otherOwner, 403], ['an ordinary user', stranger, 403], ['the professional', pro, 403],
                                     ['the reviewer', reviewer, 403], ['nobody', null, 401]]) {
    const api = await h.apiContext(person ? person.token : undefined);
    const tries = [
      ['GET inspections', await api.get(base)],
      ['GET credential', await api.get(`${base}/credentials/${credentialUid}`)],
      ['GET evidence', await api.get(`${base}/evidence/${someFile}`)],
      ['POST assign', await api.post(`${base}/assignments`, { data: { action: 'assign', credential_uid: credentialUid, scope: 'TEST', valid_until: new Date(Date.now() + 86400_000).toISOString() } })],
      ['POST withdraw', await api.post(`${base}/assignments`, { data: { action: 'withdraw', credential_uid: credentialUid, reason: 'TEST' } })],
      ['POST contest', await api.post(`${base}/${inspectionUid}/contest`, { data: { reason: 'TEST' } })],
    ];
    for (const [what, r] of tries) {
      expect(r.status(), `${who}: ${what}`).toBe(want);
      const text = await r.text();
      expect(text, `${who}: ${what}`).not.toContain('wsp:');
      expect(text, `${who}: ${what}`).not.toContain(REG);
    }
    await api.dispose();
  }
  // the refused callers left nothing at the twin through Weespas: no ownership link, no assignment in their name
  expect(twinRows(`SELECT (SELECT count(*) FROM property_owner_link WHERE subject = ANY(:s)),
                          (SELECT count(*) FROM inspection_assignment WHERE assigned_by_subject = ANY(:s))`, { s: [otherOwner.id, stranger.id, pro.id, reviewer.id] })).toEqual([[0, 0]]);
  // the assignment is still in force after all of that: the professional still reads the building's records
  expect((await (await twinApi(pro)).get(`/v1/assets/${encodeURIComponent(STATE.wsp_id)}/inspections`)).status()).toBe(200);

  // ---- withdraw, with a reason: the professional loses access at once -----------------------------------------------------
  const live = page.getByTestId('assignments-active').getByTestId('assignment-item');
  await live.getByTestId('assignment-withdraw').click();
  await live.getByTestId('assignment-withdraw-confirm').click();
  await expect(live.getByTestId('assignment-error')).toContainText('State why you withdraw');    // a reason is required
  await live.getByTestId('assignment-withdraw-reason').fill('the works are finished (TEST FIXTURE)');
  await live.getByTestId('assignment-withdraw-confirm').click();
  const withdrawn = page.getByTestId('assignment-result');
  await expect(withdrawn).toHaveAttribute('data-action', 'withdraw', { timeout: 30_000 });
  await expect(withdrawn).toContainText('can no longer submit inspections');
  await expect(page.getByTestId('assignments-none-active')).toBeVisible({ timeout: 30_000 });
  const ended = page.getByTestId('assignment-item');                 // a registry that lists ended assignments shows it as withdrawn
  if (await ended.count()) await expect(ended.first()).toHaveAttribute('data-state', 'withdrawn');
  expect(twinRows(`SELECT s.action, s.scope, s.assigned_by_subject FROM inspection_assignment s JOIN asset a USING (asset_uid)
                    WHERE a.wsp_id = :w ORDER BY s.recorded_at DESC LIMIT 1`, { w: STATE.wsp_id }))
    .toEqual([['withdraw', 'the works are finished (TEST FIXTURE)', owner.id]]);
  proApi = await twinApi(pro);
  const again = await proApi.post('/v1/inspections', { data: {
    wsp_id: STATE.wsp_id, credential_uid: credentialUid, inspected_on: new Date(Date.now() - 86400_000).toISOString().slice(0, 10), method: 'visual_external',
    findings: 'A second inspection after the withdrawal (TEST FIXTURE).', scope: 'TEST FIXTURE', idempotency_key: `e2e-late-${Date.now().toString(36)}`,
    files: [{ category: 'inspection_report', content_base64: PDF.toString('base64') }] } });
  expect(again.status(), await again.text()).toBe(403);                                           // no longer submits
  expect((await proApi.get(`/v1/assets/${encodeURIComponent(STATE.wsp_id)}/inspections`)).status()).toBe(403);   // nor reads
  expect(twinRows('SELECT count(*) FROM inspection_record r JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w', { w: STATE.wsp_id })).toEqual([[1]]);
  // the inspection stays on the owner's record, with its evidence
  await expect(page.getByTestId('inspection-item')).toHaveCount(1);
  await testInfo.attach('owner-after-withdrawal.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });

  // the journey's own page threw nothing; what the browser logged and any failed request is kept with the report (the
  // one deliberate refusal above — an unknown reference, 404 — is an answer the browser logs). The screen is examined
  // for console errors and failed requests, state by state, in the viewport test below.
  await testInfo.attach('owner-page-console-and-requests.json', { body: Buffer.from(JSON.stringify(seen, null, 1)), contentType: 'application/json' });
  expect(seen.pageErrors).toEqual([]);
  expect(seen.failed).toEqual([]);
  expect(seen.console.filter((t) => !/status of 404/.test(t))).toEqual([]);
});

test('the screen under failure: the registry unreachable, a refused action, a second click, a file cut off, a session that ends mid-action', async ({ page }) => {
  test.setTimeout(300_000);
  test.skip(!W.listing, 'the first journey of this file builds the world');
  const { owner, listing, credentialUid } = W;
  await signIn(page, owner);
  const api = process.env.E2E_API_URL.replace(/\/$/, '');
  const base = `${api}/properties/${listing.id}/inspections`;

  // 1. the list cannot be read: an error with a retry — and the retry works once the registry answers again
  let fail = true;
  await page.route(base, async (route) => (fail && route.request().method() === 'GET'
    ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'twin-unavailable', message: 'The building registry is temporarily unavailable; try again shortly' } }) })
    : route.continue()));
  await page.goto(`/properties/${listing.id}/inspections`);
  await expect(page.getByTestId('inspections-unavailable')).toContainText('cannot be reached right now', { timeout: 30_000 });
  await expect(page.getByTestId('assign-section')).toHaveCount(0);
  fail = false;
  await page.getByTestId('inspections-retry').click();
  await expect(page.getByTestId('assign-section')).toBeVisible({ timeout: 30_000 });
  await page.unroute(base);

  // 2. an assignment the server refuses mid-way (the connection drops): nothing recorded, entries kept, said so
  await assign(page, credentialUid, 'roof only (TEST FIXTURE)', 5);
  await expect(page.getByTestId('assign-confirm')).toBeVisible({ timeout: 30_000 });
  let posts = 0;
  await page.route(`${base}/assignments`, async (route) => { posts += 1; await new Promise((r) => setTimeout(r, 700)); await route.abort('connectionreset'); });
  await page.getByTestId('assign-confirm-button').dblclick();
  await expect(page.getByTestId('assign-error')).toContainText('nothing was recorded', { timeout: 30_000 });
  expect(posts).toBe(1);                                                                          // the second click sent nothing
  await expect(page.getByTestId('assign-confirm-scope')).toHaveText('roof only (TEST FIXTURE)');  // the entries are kept
  await expect(page.getByTestId('assignment-result')).toHaveCount(0);
  await page.unroute(`${base}/assignments`);
  // … and a slow answer: the button stays disabled while the request is in flight, and one request is sent
  let slow = 0;
  await page.route(`${base}/assignments`, async (route) => { slow += 1; await new Promise((r) => setTimeout(r, 1500)); await route.continue(); });
  const go = page.getByTestId('assign-confirm-button');
  await go.click();
  await expect(go).toBeDisabled();
  await expect(go).toHaveAttribute('aria-busy', 'true');
  await expect(page.getByTestId('assignment-result')).toHaveAttribute('data-action', 'assign', { timeout: 30_000 });
  expect(slow).toBe(1);
  await page.unroute(`${base}/assignments`);

  // 3. an evidence file cut off half-way: an error, no preview; trying again reads it
  const photo = page.locator('[data-testid="inspection-file"][data-location="within_tolerance"]');
  await expect(photo).toBeVisible({ timeout: 30_000 });
  let cut = true;
  await page.route(`${base}/evidence/**`, async (route) => (cut ? route.abort('connectionreset') : route.continue()));
  await photo.getByTestId('inspection-file-open').click();
  await expect(photo.getByTestId('inspection-file-error')).toBeVisible({ timeout: 30_000 });
  await expect(photo.getByTestId('inspection-file-preview')).toHaveCount(0);
  cut = false;
  await photo.getByTestId('inspection-file-open').click();                                        // "Try again"
  await expect(photo.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'true', { timeout: 30_000 });
  await page.unroute(`${base}/evidence/**`);
  // … and bytes that are not the recorded ones (tampered in transit): never shown
  const flagged = page.locator('[data-testid="inspection-file"][data-location="flagged_beyond_tolerance"]');
  await page.route(`${base}/evidence/**`, async (route) => route.fulfill({ status: 200, contentType: 'image/jpeg', body: Buffer.from('not the recorded bytes') }));
  await flagged.getByTestId('inspection-file-open').click();
  await expect(flagged.getByTestId('inspection-file-checked')).toHaveAttribute('data-match', 'false', { timeout: 30_000 });
  await expect(flagged.getByTestId('inspection-file-preview')).toHaveCount(0);
  await expect(flagged.getByTestId('inspection-file-save')).toHaveCount(0);
  await page.unroute(`${base}/evidence/**`);

  // 4. the session ends mid-action (signed out everywhere from another device): the withdrawal is refused by the REAL
  //    server, nothing is recorded, and the person is sent to sign in — no success is claimed (the password was changed
  //    on another device, which ends every session of the account)
  const elsewhere = await h.apiContext(owner.token);
  const NEXT = 'm13-elsewhere-pass-1';
  const out = await elsewhere.post('auth/change-password', { data: { old_password: owner.password, new_password: NEXT } });
  expect(out.status(), await out.text()).toBe(200);
  await elsewhere.dispose();
  W.owner = { ...owner, password: NEXT };
  const live = page.getByTestId('assignments-active').getByTestId('assignment-item').first();
  await live.getByTestId('assignment-withdraw').click();
  await live.getByTestId('assignment-withdraw-reason').fill('withdrawn after the session ended (TEST FIXTURE)');
  await live.getByTestId('assignment-withdraw-confirm').click();
  await expect(page).toHaveURL(/\/login/, { timeout: 30_000 });
  expect(twinRows(`SELECT s.action FROM inspection_assignment s JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w ORDER BY s.recorded_at DESC LIMIT 1`, { w: STATE.wsp_id }))
    .toEqual([['assign']]);                                                                       // the withdrawal was NOT recorded
});

test('the owner screen on a phone, a tablet and a desktop, in both themes: nothing cut off, nothing under the dock, keyboard and labels, axe', async ({ browser }, testInfo) => {
  test.setTimeout(420_000);
  test.skip(!W.listing, 'the first journey of this file builds the world');
  test.skip(testInfo.project.name !== 'desktop', 'this test sets its own viewports: one project is enough');
  const { listing } = W;
  // a fresh sign-in (the previous test ended the owner's sessions on purpose)
  const owner = W.owner;
  let AxeBuilder = null;
  try { ({ default: AxeBuilder } = require('@axe-core/playwright')); } catch { /* reported below */ }
  expect(AxeBuilder, '@axe-core/playwright must be in NODE_PATH (ci/e2e-tools)').not.toBeNull();
  fs.mkdirSync(SHOTS, { recursive: true });
  const findings = [];
  for (const [device, viewport, mobile] of [['phone', { width: 393, height: 851 }, true], ['tablet', { width: 820, height: 1180 }, true], ['desktop', { width: 1440, height: 900 }, false]]) {
    for (const theme of ['light', 'sunset']) {
      const context = await browser.newContext({ viewport, hasTouch: mobile, isMobile: device === 'phone' });
      await context.addInitScript((t) => { try { window.localStorage.setItem('weespas_theme', t); } catch { /* storage unavailable */ } }, theme);
      const page = await context.newPage();
      const seen = watch(page);
      await signIn(page, owner);
      await page.goto(`/properties/${listing.id}/inspections`);
      await expect(page.getByTestId('assign-section')).toBeVisible({ timeout: 30_000 });
      await expect(page.getByTestId('inspection-item')).toHaveCount(1, { timeout: 30_000 });
      expect(await page.evaluate(() => document.documentElement.getAttribute('data-theme'))).toBe(theme);
      // open a photo and the review step so the screenshot shows the whole screen in use
      const photo = page.locator('[data-testid="inspection-file"][data-location="within_tolerance"]');
      await photo.getByTestId('inspection-file-open').click();
      await expect(photo.getByTestId('inspection-file-preview')).toBeVisible({ timeout: 30_000 });
      const name = `${device}-${theme}`;
      // nothing is cut off sideways: the page does not scroll horizontally and no element of the screen sticks out
      const overflow = await page.evaluate(() => {
        const root = document.documentElement;
        const out = [];
        for (const el of document.querySelectorAll('.cond-page *')) {
          const r = el.getBoundingClientRect();
          if (r.width > 0 && (r.right > root.clientWidth + 1 || r.left < -1)) out.push(`${el.tagName.toLowerCase()}.${String(el.className).slice(0, 40)} [${Math.round(r.left)}, ${Math.round(r.right)}]`);
        }
        return { scroll: root.scrollWidth - root.clientWidth, out: out.slice(0, 8) };
      });
      if (overflow.scroll > 1 || overflow.out.length) findings.push(`${name}: sideways overflow ${JSON.stringify(overflow)}`);
      // nothing sits under the bottom dock: with the page scrolled to its end, the last control is above the dock
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const under = await page.evaluate(() => {
        const dock = document.querySelector('nav.bottom-nav');
        const controls = [...document.querySelectorAll('.cond-page button, .cond-page a, .cond-page input, .cond-page textarea')].filter((e) => e.getBoundingClientRect().height > 0);
        const last = controls[controls.length - 1];
        if (!dock || !last || getComputedStyle(dock).display === 'none') return null;
        const d = dock.getBoundingClientRect(); const l = last.getBoundingClientRect();
        return l.bottom > d.top + 1 ? `last control bottom ${Math.round(l.bottom)} > dock top ${Math.round(d.top)}` : null;
      });
      if (under) findings.push(`${name}: under the dock — ${under}`);
      // every control has an accessible name; every field has a label
      const unnamed = await page.evaluate(() => [...document.querySelectorAll('.cond-page button, .cond-page a, .cond-page input, .cond-page textarea, .cond-page select')]
        .filter((el) => {
          const label = el.getAttribute('aria-label') || (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.textContent) || el.textContent;
          return !(label || '').trim();
        }).map((el) => el.outerHTML.slice(0, 120)));
      if (unnamed.length) findings.push(`${name}: controls without a name ${JSON.stringify(unnamed)}`);
      // keyboard: the assign form is reached and walked with Tab, and the focused control shows a focus indicator
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.getByTestId('assign-reference').focus();
      const order = [];
      for (let i = 0; i < 8; i += 1) {             // a date field takes several Tab presses (day, month, year): count each control once
        const at = await page.evaluate(() => document.activeElement?.getAttribute('data-testid'));
        if (order[order.length - 1] !== at) order.push(at);
        if (at === 'assign-review') break;
        await page.keyboard.press('Tab');
      }
      if (JSON.stringify(order) !== JSON.stringify(['assign-reference', 'assign-scope', 'assign-until', 'assign-review'])) findings.push(`${name}: tab order ${JSON.stringify(order)}`);
      const focusShown = await page.evaluate(() => {
        const el = document.activeElement; const cs = getComputedStyle(el);
        return (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || cs.boxShadow !== 'none';
      });
      if (!focusShown) findings.push(`${name}: the focused "Review assignment" button shows no focus indicator`);
      // axe: no serious or critical violation on this screen
      const axe = await new AxeBuilder({ page }).include('.cond-page').withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
      const serious = axe.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
        .map((v) => `${v.id} (${v.impact}) × ${v.nodes.length}: ${v.nodes.slice(0, 3).map((n) => `${String(n.target[0]).slice(0, 80)}${n.any?.[0]?.data?.contrastRatio ? ` ${n.any[0].data.contrastRatio}:1` : ''}`).join(' | ')}`);
      if (serious.length) findings.push(`${name}: axe ${JSON.stringify(serious)}`);
      fs.writeFileSync(path.join(SHOTS, `screen-${name}.png`), await page.screenshot({ fullPage: true }));
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      fs.writeFileSync(path.join(SHOTS, `screen-${name}-end.png`), await page.screenshot());
      if (seen.pageErrors.length || seen.console.length || seen.failed.length) findings.push(`${name}: ${JSON.stringify(seen)}`);
      await context.close();
    }
  }
  fs.writeFileSync(path.join(SHOTS, 'findings.json'), JSON.stringify(findings, null, 1));
  expect(findings).toEqual([]);
});
