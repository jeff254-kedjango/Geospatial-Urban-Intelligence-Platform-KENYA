// M14 — H14 discovery integrity on /trade/discover (AC-14H-1, AC-14H-2, AC-14H-3; 2026-12-20). SYNTHETIC cards; the
// contract client and the Weespas identity question are handed in — COMPONENT evidence, never browser evidence and
// never genuine linked-shop evidence.
//
// The Owner's rule: a shop marker / point and a verified relationship with a physical building are two different
// claims and stay distinct. On this page: a card's point is a placement; "Verified building link" only for a genuine
// identity Weespas confirmed; a development identity is "Development data", never verified; the page explains what
// it shows and its limits.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { CommerceSession } from '../api/commerce';
import { buildingClaim, type BuildingVerdict, type DiscoveryCard, type discoveryApi } from '../api/discovery';
import { Discover, type VerifyBuildings } from './DiscoverPage';

const session: CommerceSession = { token: 't', commerce_url: 'http://commerce.test' };
const GENUINE_W = 'wsp:building:01J0M14TEST0000000000000A1';
const DEV_W = 'wsp:building:01J0M14TEST0000000000000B2';
const card = (id: string, biz: string, wsp: string | null, opts: { dev?: boolean | null; point?: boolean } = {}): DiscoveryCard => ({
  shop_id: id, business_id: biz, trading_name: `Business ${biz}`, name: `Shop ${id}`, shop_category: 'grocery', description: null,
  media: { avatar_url: null, banner_url: null },
  location: opts.point === false ? { status: 'unmapped', lat: null, lng: null, basis: 'shop_published_point' }
    : { status: 'mapped', lat: -1.29, lng: 36.785, basis: 'shop_published_point' },
  building: wsp ? { wsp_id: wsp, floor: null, unit: id.toUpperCase(), shop_number: null, entrance: null, wayfinding: null } : null,
  neighbourhood: null,
  rating: { average: null, count: 0, available: true, basis: 'verified_purchase', scope: 'seller' },
  provenance: { development_data: opts.dev === undefined ? false : opts.dev },
});
/** GENUINE_W: a genuine eligible identity; DEV_W: a development identity (eligible on the development tap). */
const registry: VerifyBuildings = vi.fn(async (ids: string[]) => new Map(ids.map((w) => [w,
  (w === GENUINE_W ? { state: 'eligible', development: false, reason: 'confirmed' }
    : w === DEV_W ? { state: 'eligible', development: true, reason: 'confirmed' }
      : { state: 'ineligible', development: false, reason: 'not-admitted' }) as BuildingVerdict])));

function api(shops: DiscoveryCard[], buildings: Record<string, DiscoveryCard[]> = {}) {
  return {
    neighbourhoods: vi.fn(async () => ({ neighbourhoods: [], neighbourhood_basis: 'rectangle', wards: { available: false, reason: 'none admitted' } })),
    shops: vi.fn(async () => ({ shops, next_cursor: null })),
    products: vi.fn(async () => ({ products: [], next_cursor: null })),
    compare: vi.fn(), shop: vi.fn(), catalogue: vi.fn(), productCompare: vi.fn(),
    buildings: vi.fn(async (_s: CommerceSession, ids: string[]) => ({ buildings: ids.map((w) => ({ wsp_id: w, shops: buildings[w] ?? [] })) })),
  } as unknown as typeof discoveryApi & Record<string, ReturnType<typeof vi.fn>>;
}
const renderIt = (a: typeof discoveryApi, verify: VerifyBuildings = registry) =>
  render(<MemoryRouter><Discover session={session} api={a} categories={async () => ({ categories: [] })} verifyBuildings={verify} /></MemoryRouter>);
const byShop = async () => Object.fromEntries((await screen.findAllByTestId('discover-shop')).map((e) => [e.dataset.shop, e]));

describe('AC-14H-2: a placement and a building link are different claims', () => {
  it('a point without a link is a placement only; a genuine confirmed link is verified; a withheld link says nothing', async () => {
    renderIt(api([card('placed', 'b1', null), card('nopoint', 'b2', null, { point: false }), card('verified', 'b3', GENUINE_W),
      card('withheld', 'b4', 'wsp:building:01J0M14TEST0000000000000C3')]));
    const s = await byShop();
    await waitFor(() => expect(s.verified).toHaveAttribute('data-building', 'verified'));
    expect(s.placed).toHaveAttribute('data-building', 'none');
    expect(s.placed).toHaveAttribute('data-point', 'mapped');
    expect(within(s.placed).getByTestId('discover-where')).toHaveTextContent('Not linked to a building — the shop\'s own published point (a placement only)');
    expect(within(s.placed).queryByTestId('discover-building-open')).toBeNull();
    expect(within(s.nopoint).getByTestId('discover-where')).toHaveTextContent('No published location');
    expect(within(s.verified).getByTestId('discover-where')).toHaveTextContent('Verified building link — in a building of the 3D city');
    expect(s.withheld).toHaveAttribute('data-building', 'ineligible');
    expect(within(s.withheld).getByTestId('discover-where')).toHaveTextContent('Building link withheld');
    expect(within(s.withheld).queryByTestId('discover-building-open')).toBeNull();
    // no card that is not verified says "Verified"
    for (const id of ['placed', 'nopoint', 'withheld']) expect(s[id]).not.toHaveTextContent('Verified building link');
  });

  it('a building with two businesses and three shops lists three separate cards, each its own business', async () => {
    const three = [card('s1', 'biz-a', GENUINE_W), card('s2', 'biz-a', GENUINE_W), card('s3', 'biz-b', GENUINE_W)];
    const a = api([three[0]], { [GENUINE_W]: three });
    renderIt(a);
    const s = await byShop();
    await userEvent.click(await within(s.s1).findByTestId('discover-building-open'));
    const panel = await screen.findByTestId('discover-building');
    await waitFor(() => expect(within(panel).getAllByTestId('discover-shop')).toHaveLength(3));
    expect(within(panel).getByTestId('discover-building-summary')).toHaveTextContent('3 shops of 2 businesses — each listed separately');
    expect(within(panel).getAllByTestId('discover-shop').map((e) => [e.dataset.shop, e.dataset.business])).toEqual(
      [['s1', 'biz-a'], ['s2', 'biz-a'], ['s3', 'biz-b']]);
    expect(within(panel).queryByTestId('discover-building-development')).toBeNull();
  });
});

describe('AC-14H-1: development links and synthetic shops never pass as verified', () => {
  it('a development link is labelled "Development data" and never verified; a GENUINE shop is never linked to a development identity', async () => {
    // M13 AC-13H-17 with M14 (merged 2026-12-21): a link holds only when the card's origin is the identity's own — a
    // development shop in a development building is a DEVELOPMENT link; a genuine shop there is withheld (origin-mismatch)
    renderIt(api([card('g', 'b1', DEV_W, { dev: false }), card('d', 'b2', DEV_W, { dev: true })], { [DEV_W]: [card('g', 'b1', DEV_W), card('d', 'b2', DEV_W, { dev: true })] }));
    const s = await byShop();
    await waitFor(() => expect(s.d).toHaveAttribute('data-building', 'development'));
    expect(within(s.d).getByTestId('discover-where')).toHaveTextContent('Development data — development building link (not a verified building)');
    expect(s.d).not.toHaveTextContent('Verified building link');
    // a development shop: its own label (no second badge for the link)
    expect(within(s.d).getAllByTestId('discover-provenance')[0]).toHaveTextContent('Development data');
    expect(within(s.d).queryByTestId('discover-link-development')).toBeNull();
    // the genuine shop: no building claim at all — withheld, and said why
    expect(s.g).toHaveAttribute('data-building', 'ineligible');
    expect(within(s.g).getByTestId('discover-where')).toHaveTextContent('Building link withheld (its data origin differs from the building identity)');
    expect(s.g).not.toHaveTextContent('Verified building link');
    await userEvent.click(within(s.d).getByTestId('discover-building-open'));
    const panel = await screen.findByTestId('discover-building');
    expect(within(panel).getByTestId('discover-building-development')).toHaveTextContent('Development data');
    expect(panel).not.toHaveTextContent('Verified building link');
  });

  it('buildingClaim: only a genuine eligible verdict is "verified"', () => {
    const c = card('x', 'b', GENUINE_W);
    const v = (state: BuildingVerdict['state'], development: boolean) => new Map([[GENUINE_W, { state, development, reason: '' }]]);
    expect(buildingClaim(c, v('eligible', false))).toBe('verified');
    expect(buildingClaim(card('xd', 'b', GENUINE_W, { dev: true }), v('eligible', true))).toBe('development');
    expect(buildingClaim(c, v('eligible', true))).toBe('ineligible');          // a genuine card, a development identity: origin-mismatch
    expect(buildingClaim(c, v('ineligible', false))).toBe('ineligible');
    expect(buildingClaim(c, v('unverified', false))).toBe('unverified');
    expect(buildingClaim(c, new Map())).toBe('checking');
    expect(buildingClaim(card('y', 'b', null), v('eligible', false))).toBe('none');
  });
});

describe('AC-14H-3: the page explains what it shows and its limits', () => {
  it('provenance, placement, building verification, development data, areas and privacy are explained on the page', async () => {
    renderIt(api([card('a', 'b', null)]));
    await screen.findAllByTestId('discover-shop');
    const limits = screen.getByTestId('discover-limits');
    await userEvent.click(within(limits).getByText('What you are seeing, and its limits'));
    expect(within(limits).getByTestId('discover-limits-scope')).toHaveTextContent('no licensed third-party places dataset has been acquired');
    expect(within(limits).getByTestId('discover-limits-point')).toHaveTextContent('placement on the map, not a statement about any building');
    expect(within(limits).getByTestId('discover-limits-building')).toHaveTextContent('never shown as verified');
    expect(within(limits).getByTestId('discover-limits-development')).toHaveTextContent('Development data');
    expect(within(limits).getByTestId('discover-limits-privacy')).toHaveTextContent('never stock quantities');
  });
});
