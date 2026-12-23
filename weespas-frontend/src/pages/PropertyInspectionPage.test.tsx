// "Inspections & professionals" (M13) — COMPONENT tests of the owner's page with a STUBBED API (jsdom; `fetch`
// replaced). They show how the screen renders each answer of weespas/routers/property_inspection.py, what it sends,
// and every state a person can meet (loading, empty, refused, unavailable + retry, a double click, a refused action,
// a session that ends mid-action, a file that does not match). They do NOT exercise the backend, the building
// registry or a real browser — that is weespas-frontend/e2e/property-inspection.e2e.cjs. All data is SYNTHETIC.
// @ts-expect-error — a Node built-in: this package carries no @types/node; vitest runs the test on Node, whose Web Crypto does the hashing (jsdom has none)
import { webcrypto } from 'node:crypto';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import PropertyInspectionPage from './PropertyInspectionPage';
import { renderWithAuth } from '../test-utils/authHarness';
import { fakeToken, profileRoute, seedSession, userWithRoles } from '../test-utils/protectedPageHarness';
import ProtectedPage from '../test-utils/ProtectedPage';
import { assignmentState, dayFromNow, endOfDayIso } from '../components/inspection/inspectionText';

const AGENT = userWithRoles('agent');
const TOKEN = fakeToken('sess-owner');
const WAIT = { timeout: 10_000 };
vi.setConfig({ testTimeout: 30_000 });

const BASE = '/properties/p-1/inspections';
const CRED = '1b2c3d4e-0000-4000-8000-123456789abc';
const BYTES = new TextEncoder().encode('SYNTHETIC TEST FIXTURE - not a photograph');
let SHA = '';
const DISCLAIMER = 'An inspection records what a credential-verified professional observed. It is not a structural-safety certification by this platform.';

const file = (uid: string, over: Record<string, unknown> = {}) => ({
  file_uid: uid, category: 'site_photo', data_class: 'C3', sha256: SHA, bytes: BYTES.length, media_type: 'image/jpeg',
  location_check: 'within_tolerance', location_label: 'Photo position within 100 m of the building', flagged: false, ...over });
const inspection = (over: Record<string, unknown> = {}) => ({
  inspection_uid: '9a000000-0000-4000-8000-000000000001', credential_uid: CRED,
  credential: { profession: 'structural_engineer', body: 'Engineers Board (TEST FIXTURE)', registration_number: 'TEST/1', expires_on: '2099-01-01',
                verified_at: '2026-12-20T08:00:00Z', verification_method: 'document_review', reverify_by: '2098-01-01', in_force_now: true },
  inspected_on: '2026-12-20', method: 'visual_external', findings: 'Hairline cracking at the north-east corner (TEST FIXTURE).', scope: 'external walls (TEST)',
  submitted_at: '2026-12-20T09:00:00Z', state: 'professionally_verified', state_label: 'Professionally verified', verified: true, location_flags: 1,
  history: [{ state: 'submitted', actor_capacity: 'inspector', reason: 'submitted by the assigned professional', at: '2026-12-20T09:00:00Z', location_flags: 0 },
            { state: 'under_review', actor_capacity: 'credential_reviewer', reason: 'completeness checked (TEST)', at: '2026-12-20T10:00:00Z', location_flags: 1 },
            { state: 'professionally_verified', actor_capacity: 'inspector', reason: 'I attest these observations (TEST)', at: '2026-12-20T11:00:00Z', location_flags: 1 }],
  files: [file('f-near'), file('f-far', { location_check: 'flagged_beyond_tolerance', location_label: 'FLAGGED: photo position more than 100 m from the building', flagged: true }),
          file('f-report', { category: 'inspection_report', data_class: 'C5', media_type: 'application/pdf', location_check: 'not_applicable', location_label: 'Not an inspection photo' })],
  development_data: true, development_label: 'Development data', ...over });
const assignment = (over: Record<string, unknown> = {}) => ({
  assignment_uid: 'a-1', credential_uid: CRED, valid_until: '2099-01-01T00:00:00Z', scope: 'external walls and roof (TEST)', in_force: true, credential_in_force: true, ...over });
const linked = (over: Record<string, unknown> = {}) => ({
  property_id: 'p-1', linked: true, link_status: 'linked', configured: true, wsp_id: 'wsp:building:01J00000000000000000000000', capacity: 'owner',
  inspections: [], assignments: [], gps_tolerance_m: 100, disclaimer: DISCLAIMER, development_data: true, development_label: 'Development data',
  development_note: 'Development data: not evidence about a real building.', max_assignment_days: 366,
  evidence_states: { submitted: 'Submitted — not verified', under_review: 'Under review — not verified', professionally_verified: 'Professionally verified' }, ...over });

type Reply = { status?: number; body?: unknown; raw?: Uint8Array } | Promise<{ status?: number; body?: unknown; raw?: Uint8Array }>;
type Handler = (call: { method: string; path: string; body: unknown }) => Reply;
const created: string[] = [];
const revoked: string[] = [];

function mount(handlers: Record<string, Handler>) {
  seedSession(TOKEN, AGENT);
  const calls: { method: string; path: string; body: unknown; authorized: boolean }[] = [];
  const all: Record<string, Handler> = { 'GET /auth/me': () => ({ body: AGENT }), [`GET ${BASE}`]: () => ({ body: linked() }), ...handlers };
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace(/^https?:\/\/[^/]+/, '').replace(/^\/api\/v1/, '').split('?')[0];
    const method = (init?.method ?? 'GET').toUpperCase();
    const headers = (init?.headers ?? {}) as Record<string, string>;
    const call = { method, path, body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined, authorized: Boolean(headers.Authorization) };
    calls.push(call);
    const handler = all[`${method} ${path}`];
    const reply = handler ? await handler(call) : { status: 404, body: { detail: 'Not Found' } };
    if (reply.raw) return new Response(reply.raw as unknown as BodyInit, { status: reply.status ?? 200, headers: { 'Content-Type': 'image/jpeg' } });
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), { status: reply.status ?? 200, headers: { 'Content-Type': 'application/json' } });
  }));
  const utils = renderWithAuth(<ProtectedPage errors={[]}><PropertyInspectionPage /></ProtectedPage>, {
    route: '/properties/p-1/inspections', path: '/properties/:propertyId/inspections', extraRoutes: profileRoute,
  });
  const of = (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path);
  return { calls, of, utils };
}

const type = (testid: string, value: string, scope: { getByTestId: typeof screen.getByTestId } = screen) =>
  fireEvent.change(scope.getByTestId(testid), { target: { value } });
const click = async (el: HTMLElement) => { await act(async () => { fireEvent.click(el); }); };

beforeEach(async () => {
  localStorage.clear();
  SHA = Array.from(new Uint8Array(await webcrypto.subtle.digest('SHA-256', BYTES))).map((b) => b.toString(16).padStart(2, '0')).join('');
  vi.stubGlobal('crypto', webcrypto);
  created.length = 0; revoked.length = 0;
  URL.createObjectURL = vi.fn(() => { const u = `blob:http://localhost/${created.length + 1}`; created.push(u); return u; });
  URL.revokeObjectURL = vi.fn((u: string) => { revoked.push(u); });
});
afterEach(() => { vi.unstubAllGlobals(); });

describe('Inspections & professionals — reading (M13-H01, H04)', () => {
  it('shows the disclaimer, the wording rule and "Development data"; an empty building says what is absent', async () => {
    mount({});
    expect(await screen.findByTestId('inspections-empty', undefined, WAIT)).toHaveTextContent('not evidence of good condition');
    expect(screen.getByTestId('inspections-disclaimer')).toHaveTextContent('not a structural-safety certification');
    expect(screen.getByTestId('inspections-wording')).toHaveTextContent('A condition statement you record yourself cannot');
    expect(screen.getByTestId('development-data-badge')).toHaveTextContent('Development data');
    expect(screen.getByTestId('assignments-none-active')).toHaveTextContent('No professional is assigned');
    expect(screen.getByTestId('assign-no-directory')).toHaveTextContent('There is no directory of professionals');
    expect(screen.getByTestId('inspections-to-condition')).toHaveAttribute('href', '/properties/p-1/condition');
  });

  it('labels every assignment state: in force (with the credential state), expired, withdrawn', async () => {
    mount({ [`GET ${BASE}`]: () => ({ body: linked({ assignments: [
      assignment(), assignment({ assignment_uid: 'a-2', credential_in_force: false }),
      assignment({ assignment_uid: 'a-3', in_force: false, valid_until: '2020-01-01T00:00:00Z' }),
      assignment({ assignment_uid: 'a-4', in_force: false, state: 'withdrawn', withdrawn_at: '2026-12-21T00:00:00Z', withdrawal_reason: 'works finished (TEST)' })] }) }) });
    const items = await screen.findAllByTestId('assignment-item', undefined, WAIT);
    expect(items.map((i) => i.getAttribute('data-state'))).toEqual(['in_force', 'in_force', 'expired', 'withdrawn']);
    expect(within(items[0]).getByTestId('assignment-credential-state')).toHaveTextContent('verified by a designated reviewer and in force');
    expect(within(items[1]).getByTestId('assignment-credential-state')).toHaveTextContent('NOT in force');
    expect(within(items[2]).getByTestId('assignment-state')).toHaveTextContent('Expired');
    expect(within(items[2]).queryByTestId('assignment-withdraw')).toBeNull();
    expect(within(items[3]).getByTestId('assignment-withdrawal-reason')).toHaveTextContent('works finished (TEST)');
    expect(within(items[3]).getByTestId('assignment-ended-note')).toHaveTextContent('can no longer submit');
    expect(within(screen.getByTestId('assignments-active')).getAllByTestId('assignment-item')).toHaveLength(2);
    expect(within(screen.getByTestId('assignments-ended')).getAllByTestId('assignment-item')).toHaveLength(2);
  });

  it('shows an inspection with its state, credential summary, flagged photo and full history', async () => {
    mount({ [`GET ${BASE}`]: () => ({ body: linked({ inspections: [inspection()] }) }) });
    const item = await screen.findByTestId('inspection-item', undefined, WAIT);
    expect(within(item).getByTestId('inspection-state')).toHaveTextContent('Professionally verified');
    expect(within(item).getByTestId('inspection-development')).toHaveTextContent('Development data');
    expect(within(item).getByTestId('inspection-credential')).toHaveTextContent('Engineers Board (TEST FIXTURE) · registration TEST/1');
    expect(within(item).getByTestId('inspection-credential')).toHaveTextContent('not an automatic register query');
    expect(within(item).getByTestId('inspection-verified-meaning')).toHaveTextContent('not a structural-safety certification');
    expect(within(item).getByTestId('inspection-flagged')).toHaveTextContent('1 location flag');
    const events = within(item).getAllByTestId('inspection-history-event');
    expect(events.map((e) => e.getAttribute('data-state'))).toEqual(['submitted', 'under_review', 'professionally_verified']);
    expect(events[1]).toHaveTextContent('Under review — not verified — by a designated reviewer');
    expect(events[1]).toHaveTextContent('Reason: completeness checked (TEST)');
    const files = within(item).getAllByTestId('inspection-file');
    expect(within(files[1]).getByTestId('inspection-file-flag')).toHaveTextContent('FLAGGED');
    // a credential that lapsed since: said in so many words
    expect(within(item).queryByTestId('inspection-credential-lapsed')).toBeNull();
  });

  it('assignment state is what the registry says, else derived from its answer', () => {
    const now = Date.parse('2026-12-22T00:00:00Z');
    expect(assignmentState(assignment() as never, now)).toBe('in_force');
    expect(assignmentState(assignment({ in_force: false }) as never, now)).toBe('expired');
    expect(assignmentState(assignment({ state: 'withdrawn' }) as never, now)).toBe('withdrawn');
    expect(assignmentState(assignment({ state: 'in_force', valid_until: '2026-12-21T00:00:00Z' }) as never, now)).toBe('expired');
    expect(endOfDayIso(dayFromNow(1))).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(endOfDayIso('soon')).toBeNull();
  });
});

describe('Inspections & professionals — states (M13-H20)', () => {
  it('a stranger: the refusal, and nothing else', async () => {
    mount({ [`GET ${BASE}`]: () => ({ status: 403, body: { detail: 'Not authorized' } }) });
    const refusal = await screen.findByTestId('inspections-refusal', undefined, WAIT);
    expect(refusal).toHaveTextContent('Only the owner of a listing');
    expect(screen.queryByTestId('assign-section')).toBeNull();
    expect(screen.queryByTestId('inspections-section')).toBeNull();
  });

  it('a listing that is not linked: nobody can be assigned, and it says why', async () => {
    mount({ [`GET ${BASE}`]: () => ({ body: { property_id: 'p-1', linked: false, link_status: 'unresolved', configured: true,
                                             not_linked: { code: 'building_not_linked', message: 'This property is not linked to a building identity yet.' } } }) });
    expect(await screen.findByTestId('inspections-not-linked', undefined, WAIT)).toHaveTextContent('nobody can be assigned until the link exists');
    expect(screen.queryByTestId('assign-section')).toBeNull();
  });

  it('the registry is unavailable: an error with a retry that works', async () => {
    let n = 0;
    const { of } = mount({ [`GET ${BASE}`]: () => (n++ === 0 ? { status: 503, body: { detail: { code: 'twin-unavailable', message: 'The building registry is temporarily unavailable; try again shortly' } } } : { body: linked() }) });
    const box = await screen.findByTestId('inspections-unavailable', undefined, WAIT);
    expect(box).toHaveTextContent('cannot be reached right now');
    await click(screen.getByTestId('inspections-retry'));
    expect(await screen.findByTestId('inspections-empty', undefined, WAIT)).toBeInTheDocument();
    expect(of('GET', BASE)).toHaveLength(2);
  });
});

describe('Inspections & professionals — assigning (M13-H01)', () => {
  const fill = () => {
    type('assign-reference', `  ${CRED.toUpperCase()} `);
    type('assign-scope', 'external walls and roof (TEST)');
    type('assign-until', dayFromNow(10));
  };

  it('nothing is recorded before the confirmation; the summary of the credential is shown first; then the assignment is sent once', async () => {
    let release: (v: unknown) => void = () => {};
    const { of } = mount({
      [`GET ${BASE}/credentials/${CRED}`]: () => ({ body: { property_id: 'p-1', credential_uid: CRED, available: true, development_data: true, development_label: 'Development data',
        credential: { profession: 'structural_engineer', body: 'Engineers Board (TEST FIXTURE)', registration_number: 'TEST/1', expires_on: '2099-01-01', in_force: true, reverify_by: '2098-01-01' } } }),
      [`POST ${BASE}/assignments`]: () => new Promise((r) => { release = r; }) as never,
    });
    await screen.findByTestId('assign-form', undefined, WAIT);
    fill();
    await click(screen.getByTestId('assign-review'));
    const confirm = await screen.findByTestId('assign-confirm', undefined, WAIT);
    expect(of('POST', `${BASE}/assignments`)).toHaveLength(0);
    const summary = within(confirm).getByTestId('assign-credential-summary');
    expect(summary).toHaveAttribute('data-available', 'true');
    expect(summary).toHaveTextContent('structural engineer · Engineers Board (TEST FIXTURE) · registration TEST/1');
    expect(within(confirm).getByTestId('assign-credential-state')).toHaveTextContent('Verified by a designated reviewer and in force');
    expect(within(confirm).getByTestId('assign-credential-development')).toHaveTextContent('Development data');
    expect(within(confirm).getByTestId('assign-confirm-reference')).toHaveTextContent(CRED);
    const button = screen.getByTestId('assign-confirm-button');
    fireEvent.click(button); fireEvent.click(button);                           // a double click
    await waitFor(() => expect(of('POST', `${BASE}/assignments`)).toHaveLength(1));
    expect(button).toBeDisabled();
    const sent = of('POST', `${BASE}/assignments`)[0].body as Record<string, string>;
    expect(sent).toMatchObject({ action: 'assign', credential_uid: CRED, scope: 'external walls and roof (TEST)' });
    expect(sent.valid_until).toBe(endOfDayIso(dayFromNow(10)));
    await act(async () => { release({ status: 201, body: { property_id: 'p-1', requested_action: 'assign', development_data: true, development_label: 'Development data',
      assignment: { assignment_uid: 'a-9', action: 'assign', valid_until: sent.valid_until, credential_uid: CRED, credential_in_force: true } } }); });
    const result = await screen.findByTestId('assignment-result', undefined, WAIT);
    expect(result).toHaveAttribute('data-credential-in-force', 'true');
    expect(result).toHaveTextContent('The professional is assigned until');
    await waitFor(() => expect(of('GET', BASE).length).toBeGreaterThanOrEqual(2));     // the list is read again
  });

  it('the form refuses a malformed reference, a missing scope and a date outside the time box before anything is asked', async () => {
    const { calls } = mount({});
    await screen.findByTestId('assign-form', undefined, WAIT);
    const before = calls.length;
    for (const [ref, scope, until, want] of [
      ['not-a-reference', 'roof', dayFromNow(3), 'exactly as the professional gave it'],
      [CRED, 'x', dayFromNow(3), 'State the scope'],
      [CRED, 'roof (TEST)', '', 'An assignment always ends'],
      [CRED, 'roof (TEST)', dayFromNow(0), 'must be after today'],
      [CRED, 'roof (TEST)', dayFromNow(400), 'at most one year'],
    ] as const) {
      type('assign-reference', ref); type('assign-scope', scope); type('assign-until', until);
      await click(screen.getByTestId('assign-review'));
      expect(screen.getByTestId('assign-error')).toHaveTextContent(want);
      expect(screen.getByTestId('assign-error')).toHaveAttribute('data-source', 'form');
    }
    expect(calls.length).toBe(before);
    expect(screen.queryByTestId('assign-confirm')).toBeNull();
  });

  it('no summary from the registry: said so, nothing guessed; a credential that is not in force is flagged after assigning', async () => {
    mount({
      [`GET ${BASE}/credentials/${CRED}`]: () => ({ body: { property_id: 'p-1', credential_uid: CRED, available: false } }),
      [`POST ${BASE}/assignments`]: () => ({ status: 201, body: { property_id: 'p-1', requested_action: 'assign',
        assignment: { assignment_uid: 'a-9', action: 'assign', valid_until: '2099-01-01T00:00:00Z', credential_uid: CRED, credential_in_force: false } } }),
    });
    await screen.findByTestId('assign-form', undefined, WAIT);
    fill();
    await click(screen.getByTestId('assign-review'));
    const summary = await screen.findByTestId('assign-credential-summary', undefined, WAIT);
    expect(summary).toHaveAttribute('data-available', 'false');
    expect(summary).toHaveTextContent('returned no summary for this reference');
    await click(screen.getByTestId('assign-confirm-button'));
    const result = await screen.findByTestId('assignment-result', undefined, WAIT);
    expect(result).toHaveAttribute('data-credential-in-force', 'false');
    expect(within(result).getByTestId('assignment-result-credential')).toHaveTextContent('NOT in force');
  });

  it('a refused assignment, a rate limit and a session that ended mid-action each say that nothing was recorded; the entries are kept', async () => {
    const replies = [
      { status: 404, body: { detail: { code: 'not_found', message: 'no professional holds this credential reference' } } },
      { status: 429, body: { detail: { code: 'rate_limited', message: 'Too many requests. Wait a minute and try again.' } } },
      { status: 401, body: { detail: 'Could not validate credentials' } },
    ];
    mount({
      [`GET ${BASE}/credentials/${CRED}`]: () => ({ body: { property_id: 'p-1', credential_uid: CRED, available: false } }),
      [`POST ${BASE}/assignments`]: () => replies.shift()!,
    });
    await screen.findByTestId('assign-form', undefined, WAIT);
    fill();
    await click(screen.getByTestId('assign-review'));
    await screen.findByTestId('assign-confirm', undefined, WAIT);
    await click(screen.getByTestId('assign-confirm-button'));
    await waitFor(() => expect(screen.getByTestId('assign-error')).toHaveTextContent('no professional holds this credential reference'));
    expect(screen.getByTestId('assign-error')).toHaveAttribute('data-status', '404');
    await click(screen.getByTestId('assign-confirm-button'));
    await waitFor(() => expect(screen.getByTestId('assign-error')).toHaveTextContent('Nothing was recorded — wait a minute'));
    expect(screen.getByTestId('assign-confirm-reference')).toHaveTextContent(CRED);              // the entries are kept
    expect(screen.queryByTestId('assignment-result')).toBeNull();
    await click(screen.getByTestId('assign-confirm-button'));
    await waitFor(() => expect(screen.queryByTestId('assignment-result')).toBeNull());           // 401: the session ends; nothing claimed
  });

  it('renew records a new time box; withdraw needs a reason, is sent once and says the professional lost access', async () => {
    const { of } = mount({
      [`GET ${BASE}`]: () => ({ body: linked({ assignments: [assignment()] }) }),
      [`POST ${BASE}/assignments`]: (c) => ({ status: 201, body: { property_id: 'p-1', requested_action: (c.body as { action: string }).action,
        assignment: { assignment_uid: 'a-2', action: 'x', valid_until: (c.body as { valid_until?: string }).valid_until ?? null, credential_uid: CRED, credential_in_force: true } } }),
    });
    const item = await screen.findByTestId('assignment-item', undefined, WAIT);
    await click(within(item).getByTestId('assignment-renew'));
    type('assignment-renew-until', dayFromNow(30), within(item));
    await click(within(item).getByTestId('assignment-renew-confirm'));
    await waitFor(() => expect(of('POST', `${BASE}/assignments`)).toHaveLength(1));
    expect(of('POST', `${BASE}/assignments`)[0].body).toEqual({ action: 'renew', credential_uid: CRED, scope: 'external walls and roof (TEST)', valid_until: endOfDayIso(dayFromNow(30)) });
    expect(await screen.findByTestId('assignment-result', undefined, WAIT)).toHaveTextContent('A new time box was recorded');

    const again = (await screen.findAllByTestId('assignment-item', undefined, WAIT))[0];
    await click(within(again).getByTestId('assignment-withdraw'));
    await click(within(again).getByTestId('assignment-withdraw-confirm'));
    expect(within(again).getByTestId('assignment-error')).toHaveTextContent('State why you withdraw');
    expect(of('POST', `${BASE}/assignments`)).toHaveLength(1);                                   // nothing sent without a reason
    type('assignment-withdraw-reason', 'the works are finished (TEST)', within(again));
    const yes = within(again).getByTestId('assignment-withdraw-confirm');
    fireEvent.click(yes); fireEvent.click(yes);
    await waitFor(() => expect(of('POST', `${BASE}/assignments`)).toHaveLength(2));
    expect(of('POST', `${BASE}/assignments`)[1].body).toEqual({ action: 'withdraw', credential_uid: CRED, reason: 'the works are finished (TEST)' });
    await waitFor(() => expect(screen.getByTestId('assignment-result')).toHaveAttribute('data-action', 'withdraw'));
    expect(screen.getByTestId('assignment-result')).toHaveTextContent('can no longer submit inspections');
  });
});

describe('Inspections & professionals — evidence files (M13-H02, H19) and contesting', () => {
  const withInspection = (handlers: Record<string, Handler> = {}) => mount({
    [`GET ${BASE}`]: () => ({ body: linked({ inspections: [inspection()] }) }),
    [`GET ${BASE}/evidence/f-near`]: () => ({ raw: BYTES }),
    [`GET ${BASE}/evidence/f-report`]: () => ({ raw: BYTES }),
    ...handlers,
  });
  const fileItem = async (uid: string) => (await screen.findAllByTestId('inspection-file', undefined, WAIT)).find((el) => el.getAttribute('data-file') === uid)!;

  it('a photo is fetched on the click, re-hashed, previewed from a blob URL; every object URL created is revoked (close, unmount)', async () => {
    const { of, utils } = withInspection();
    const photo = await fileItem('f-near');
    expect(of('GET', `${BASE}/evidence/f-near`)).toHaveLength(0);                                 // nothing before the click
    const open = within(photo).getByTestId('inspection-file-open');
    fireEvent.click(open); fireEvent.click(open);                                                // a double click
    const checked = await within(photo).findByTestId('inspection-file-checked', undefined, WAIT);
    expect(checked).toHaveAttribute('data-match', 'true');
    expect(of('GET', `${BASE}/evidence/f-near`)).toHaveLength(1);
    expect(of('GET', `${BASE}/evidence/f-near`)[0].authorized).toBe(true);
    expect(within(photo).getByTestId('inspection-file-preview')).toHaveAttribute('src', 'blob:http://localhost/1');
    expect(within(photo).getByTestId('inspection-file-save')).toHaveAttribute('download', 'inspection-evidence-f-near.jpg');
    await click(within(photo).getByTestId('inspection-file-close'));
    expect(revoked).toEqual(['blob:http://localhost/1']);
    await click(within(photo).getByTestId('inspection-file-open'));
    await within(photo).findByTestId('inspection-file-preview', undefined, WAIT);
    const pdf = await fileItem('f-report');
    await click(within(pdf).getByTestId('inspection-file-open'));
    expect(await within(pdf).findByTestId('inspection-file-save', undefined, WAIT)).toHaveTextContent('Download');
    expect(within(pdf).queryByTestId('inspection-file-preview')).toBeNull();
    expect(created).toHaveLength(3);
    utils.unmount();
    expect([...revoked].sort()).toEqual([...created].sort());                                    // none leaks
  });

  it('bytes that do not match the recorded SHA-256 are not shown and no object URL is made; a refused read says so', async () => {
    withInspection({
      [`GET ${BASE}/evidence/f-near`]: () => ({ raw: new TextEncoder().encode('tampered') }),
      [`GET ${BASE}/evidence/f-report`]: () => ({ status: 502, body: { detail: { code: 'evidence-integrity', message: 'The evidence file did not match the SHA-256 recorded when it was uploaded; it is not shown' } } }),
    });
    const photo = await fileItem('f-near');
    await click(within(photo).getByTestId('inspection-file-open'));
    const checked = await within(photo).findByTestId('inspection-file-checked', undefined, WAIT);
    expect(checked).toHaveAttribute('data-match', 'false');
    expect(within(photo).queryByTestId('inspection-file-preview')).toBeNull();
    expect(within(photo).queryByTestId('inspection-file-save')).toBeNull();
    const pdf = await fileItem('f-report');
    await click(within(pdf).getByTestId('inspection-file-open'));
    expect(await within(pdf).findByTestId('inspection-file-error', undefined, WAIT)).toHaveTextContent('did not match the SHA-256');
    expect(created).toEqual([]);
  });

  it('the owner contests a verified inspection with a reason; a refusal is shown and nothing is claimed', async () => {
    const replies = [{ status: 422, body: { detail: { code: 'invalid_input', message: 'contested → contested is not a transition of the evidence states (06 §6.2)' } } },
                     { body: { property_id: 'p-1', transition: { state: 'contested' } } }];
    const { of } = withInspection({ [`POST ${BASE}/9a000000-0000-4000-8000-000000000001/contest`]: () => replies.shift()! });
    const item = await screen.findByTestId('inspection-item', undefined, WAIT);
    await click(within(item).getByTestId('inspection-contest'));
    await click(within(item).getByTestId('inspection-contest-confirm'));
    expect(within(item).getByTestId('inspection-contest-error')).toHaveTextContent('State why you contest');
    type('inspection-contest-reason', 'the scope stated is not what was agreed (TEST)', within(item));
    await click(within(item).getByTestId('inspection-contest-confirm'));
    await waitFor(() => expect(within(item).getByTestId('inspection-contest-error')).toHaveTextContent('is not a transition'));
    await click(within(item).getByTestId('inspection-contest-confirm'));
    await waitFor(() => expect(of('POST', `${BASE}/9a000000-0000-4000-8000-000000000001/contest`)).toHaveLength(2));
    expect(of('POST', `${BASE}/9a000000-0000-4000-8000-000000000001/contest`)[1].body).toEqual({ reason: 'the scope stated is not what was agreed (TEST)' });
  });
});
