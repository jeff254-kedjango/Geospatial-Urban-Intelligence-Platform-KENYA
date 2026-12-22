// M15 (H15-BIM, AC-15H-1 / 3 / 4) — COMPONENT tests of the BIM section with a STUBBED API (jsdom; `fetch`
// replaced by stubApi): the stage ledger (each stage, its outcome, a reason), uploaded vs imported shown distinctly,
// the georeference status with the residuals "not an accuracy claim", and that no rendered text asserts structural
// safety. They do not exercise the backend or a real browser; every payload is SYNTHETIC.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, screen, within } from '@testing-library/react';
import PropertyConditionPage from '../../pages/PropertyConditionPage';
import { renderWithAuth, type FakeReply } from '../../test-utils/authHarness';
import { fakeToken, profileRoute, seedSession, stubApi, userWithRoles } from '../../test-utils/protectedPageHarness';
import ProtectedPage from '../../test-utils/ProtectedPage';
import { BIM, BIM_PROFILE, CONDITION, DISCLAIMER, bimProfile, linkedBim, linkedCondition, product } from '../../test-utils/conditionFixtures';
import { safetyClaims, type BimStageRecord } from './bimStages';

const AGENT = userWithRoles('agent');
const TOKEN = fakeToken('sess-owner');
const WAIT = { timeout: 10_000 };
vi.setConfig({ testTimeout: 30_000 });

type Handlers = Record<string, (c: never) => FakeReply | Promise<FakeReply>>;

beforeEach(() => { localStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); });

function mount(handlers: Handlers) {
  seedSession(TOKEN, AGENT);
  const api = stubApi({
    'GET /auth/me': () => ({ body: AGENT }),
    [`GET ${CONDITION}`]: () => ({ body: linkedCondition() }),
    [`GET ${BIM}`]: () => ({ body: linkedBim() }),
    [`GET ${BIM_PROFILE}`]: () => ({ body: bimProfile() }),
    ...handlers,
  });
  renderWithAuth(<ProtectedPage errors={[]}><PropertyConditionPage /></ProtectedPage>, {
    route: '/properties/p-1/condition', path: '/properties/:propertyId/condition', extraRoutes: profileRoute,
  });
  return api;
}

const NAMES = ['intake', 'profiling', 'format_detection', 'parsing', 'geometry', 'georeferencing', 'product', 'persistence'];

function ledger(failAt: string | null = null, outcome: 'failed' | 'quarantined' = 'failed', message = 'synthetic reason'): BimStageRecord[] {
  let stopped = false;
  return NAMES.map((stage, i) => {
    let o = stopped ? 'not_run' : 'passed';
    let reasons: BimStageRecord['reasons'] = [];
    if (!stopped && stage === failAt) { o = outcome; reasons = [{ code: 'bim.synthetic', message }]; stopped = true; }
    if (stage === 'persistence' && failAt) o = 'passed';
    return { stage, seq: i + 1, outcome: o, reasons, facts: {}, started_at: null, duration_ms: 1, input_sha256: null, output_sha256: null };
  });
}

const RESIDUALS = { centroid_offset_m: 0.42, hausdorff_m: 1.1, crs: 'EPSG:32737', label: 'measured against the registered footprint — not an accuracy claim' };
const MEASURED = { status: 'residuals_measured', accuracy_claim: 'none', method: 'map_conversion', crs: 'EPSG:32737', residuals: RESIDUALS };

const staged = (over: Record<string, unknown> = {}) => product({
  uploaded: true, imported: true, converted: true, stages: ledger(), ledger_intact: true, georeference: MEASURED, ...over,
} as never);

const ifc = (name = 'house.ifc', size = 64) => new File(['I'.repeat(size)], name, { type: 'application/x-step' });
async function upload(file: File) {
  fireEvent.change(await screen.findByTestId('bim-upload-input', undefined, WAIT), { target: { files: [file] } });
  await act(async () => { fireEvent.click(screen.getByTestId('bim-upload-submit')); });
}

describe('BIM section — the staged pipeline (M15)', () => {
  it('the current model shows every stage, uploaded / imported / converted, and the residuals as not an accuracy claim', async () => {
    const current = staged();
    mount({ [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current] }) }) });
    const card = await screen.findByTestId('bim-current-product', undefined, WAIT);
    const stages = within(card).getAllByTestId('bim-stage');
    expect(stages.map((s) => s.getAttribute('data-stage'))).toEqual(NAMES);
    expect(stages.every((s) => s.getAttribute('data-outcome') === 'passed')).toBe(true);
    expect(stages[0]).toHaveTextContent('Upload received Passed');
    expect(within(card).getByTestId('bim-pipeline-state')).toHaveTextContent('Uploaded · imported · converted to 3D Tiles');
    const geo = within(card).getByTestId('bim-georeference');
    expect(geo).toHaveAttribute('data-status', 'residuals_measured');
    expect(geo).toHaveAttribute('data-accuracy-claim', 'none');
    expect(within(card).getByTestId('bim-residuals')).toHaveTextContent(
      'Centroid offset 0.42 m · Hausdorff distance 1.10 m (EPSG:32737) — measured against the registered footprint — not an accuracy claim');
    for (const word of ['correct', 'accurate']) expect(geo.textContent!.toLowerCase()).not.toContain(word);
    expect(geo.textContent!.toLowerCase().replace('not verified', '')).not.toContain('verified');
  });

  it('a rejected upload (422) shows its failed stage with the reason, later stages not run, and uploaded but not imported', async () => {
    mount({
      [`POST ${BIM}`]: () => ({
        status: 422,
        body: {
          property_id: 'p-1', product_uid: 'bim-3', status: 'rejected', replay: false, published: false, original_retained: false,
          reasons: [{ code: 'bim.crs_unsupported', message: "the target CRS is 'EPSG:21037'" }], facts: {}, disclaimer: DISCLAIMER,
          uploaded: true, imported: false, converted: false, ledger_intact: true,
          stages: ledger('georeferencing', 'failed', "the target CRS is 'EPSG:21037'"),
          georeference: { status: 'not_georeferenced', accuracy_claim: 'none', residuals: null },
        },
      }),
    });
    await upload(ifc());
    const box = await screen.findByTestId('bim-outcome', undefined, WAIT);
    const ledgerEl = within(box).getByTestId('bim-stages');
    expect(ledgerEl).toHaveAttribute('data-failed-stage', 'georeferencing');
    const geo = within(box).getAllByTestId('bim-stage').find((s) => s.getAttribute('data-stage') === 'georeferencing')!;
    expect(geo).toHaveAttribute('data-outcome', 'failed');
    expect(within(geo).getByTestId('bim-stage-reason')).toHaveTextContent('EPSG:21037');
    const product_ = within(box).getAllByTestId('bim-stage').find((s) => s.getAttribute('data-stage') === 'product')!;
    expect(product_).toHaveAttribute('data-outcome', 'not_run');
    expect(product_).toHaveTextContent('Not run');
    const state = within(box).getByTestId('bim-pipeline-state');
    expect(state).toHaveAttribute('data-uploaded', 'true');
    expect(state).toHaveAttribute('data-imported', 'false');
    expect(state).toHaveTextContent('Uploaded · not imported · not converted');
    expect(within(box).getByTestId('bim-residuals-none')).toHaveTextContent('No residuals were measured. No accuracy is claimed.');
  });

  it('every submission in the list carries its own stage ledger; a record without one says so', async () => {
    const current = staged();
    const quarantined = staged({ product_uid: 'bim-q', status: 'quarantined', current: false, published: false, imported: false,
      converted: false, reasons: [{ code: 'bim.time_limit', message: 'the parsing stage did not finish within its time limit of 45.7 s' }],
      stages: ledger('parsing', 'quarantined', 'the parsing stage did not finish within its time limit of 45.7 s') });
    const old = product({ product_uid: 'bim-old', status: 'rejected', current: false, published: false, ledger_note: 'no stage record: recorded before the M15 staged pipeline' } as never);
    mount({ [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current, quarantined, old] }) }) });
    const item = await screen.findByTestId('bim-product-bim-q', undefined, WAIT);
    const parsing = within(item).getAllByTestId('bim-stage').find((s) => s.getAttribute('data-stage') === 'parsing')!;
    expect(parsing).toHaveAttribute('data-outcome', 'quarantined');
    expect(within(parsing).getByTestId('bim-stage-reason')).toHaveTextContent('time limit of 45.7 s');
    expect(within(item).getByTestId('bim-pipeline-state')).toHaveTextContent('Uploaded · not imported · not converted');
    expect(within(screen.getByTestId('bim-product-bim-old')).queryByTestId('bim-stages')).toBeNull();
  });

  it('no rendered text of the section asserts structural safety (only the negated disclaimers may carry the words)', async () => {
    const current = staged();
    const rejected = staged({ product_uid: 'bim-r', status: 'rejected', current: false, published: false, imported: false,
      converted: false, stages: ledger('geometry') });
    mount({ [`GET ${BIM}`]: () => ({ body: linkedBim({ current_product_uid: 'bim-1', current, products: [current, rejected] }) }) });
    const section = await screen.findByTestId('bim-section', undefined, WAIT);
    await screen.findByTestId('bim-current-product', undefined, WAIT);
    const text = section.textContent ?? '';
    expect(text.length).toBeGreaterThan(300);
    expect(safetyClaims(text)).toEqual([]);
    expect(safetyClaims(document.body.textContent ?? '')).toEqual([]);              // the whole page, disclaimers included
    // the check finds a claim, and lets the existing negated disclaimer through
    expect(safetyClaims('The building is structurally sound and certified safe.')).toEqual(['safe', 'sound', 'certified', 'structurally']);
    expect(safetyClaims(DISCLAIMER)).toEqual([]);
  });
});
