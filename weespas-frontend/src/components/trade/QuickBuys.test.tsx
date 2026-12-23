import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';

// Mock the data hook so we control the slate deterministically (no network / react-query).
vi.mock('../../hooks/useQuickBuys', () => ({ useQuickBuys: vi.fn() }));
// The basket wiring of Buy is TradeProductCard / useTradeBuy's (tested there); here it is inert.
vi.mock('./useTradeBuy', () => ({
  useTradeBuy: () => ({ quantities: new Map(), pendingId: null, onBuy: vi.fn(), onSetQuantity: vi.fn() }),
}));

import { useQuickBuys } from '../../hooks/useQuickBuys';
import type { CommerceSession, QuickBuyItem, QuickBuysResponse } from '../../api/commerce';
import QuickBuys from './QuickBuys';

const mockUseQuickBuys = vi.mocked(useQuickBuys);
const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

function mkItems(n: number): QuickBuyItem[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `l${i}`, shop_id: 'sh1', seller_id: `sel${i}`, shop_name: 'Shop', shop_category: 'general',
    title: `Item ${i}`, price_cents: 1000 + i, currency: 'KES',
    thumbnail_url: '/uploads/trade/images/p.webp', distance_m: 500 + i, pricing_mode: 'fixed',
    bucket: i < 4 ? 'near' : 'interest',
  }));
}

function setSlate(items: QuickBuyItem[], over: Partial<QuickBuysResponse> = {}) {
  mockUseQuickBuys.mockReturnValue({
    data: { items, near_radius_m: 5000, page_size: 9, ...over },
    isLoading: false,
    isError: false,
  });
}

function renderQB(onSelect = vi.fn()) {
  return {
    onSelect,
    ...render(<QuickBuys session={SESSION} lat={-1.29} lng={36.82} onSelectSeller={onSelect} />),
  };
}

beforeEach(() => { vi.clearAllMocks(); });
afterEach(() => { vi.resetAllMocks(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe('QuickBuys', () => {
  it('renders the section header "Quick Buys" and a filter button', () => {
    setSlate(mkItems(9));
    renderQB();
    expect(screen.getByRole('heading', { name: 'Quick Buys' })).toBeInTheDocument();
    expect(screen.getByTestId('quick-buys-filter-open')).toBeInTheDocument();
  });

  // Owner, 2026-12-22 (UX sweep F-10): the desktop rail is two columns × three rows — six a page, like the feed. The
  // server's slate is kept whole and paged here; its `page_size` (9) no longer decides the rail's page.
  it('rail: renders one page of SIX cards at a time, whatever page_size the server names', () => {
    setSlate(mkItems(15)); // 3 pages of 6
    renderQB();
    const grid = screen.getByTestId('quick-buys-grid');
    expect(within(grid).getAllByTestId('quick-buy-card')).toHaveLength(6);
    expect(screen.getByTestId('quick-buys-page')).toHaveTextContent('1 / 3');
    // the rail keeps its pager UNDER the grid (the overlaid arrows are the carousel's)
    expect(screen.getByTestId('quick-buys').querySelector('.tp-shelf__nav')).not.toBeNull();
    expect(screen.getByTestId('quick-buys').querySelector('.tp-shelf__arrow')).toBeNull();
  });

  // Chunk 1 (permanent columns): the section STAYS MOUNTED with an honest empty placeholder when
  // the server confirms zero items and no filter is narrowing. The right column then keeps its
  // width on load instead of collapsing.
  it('stays mounted with a placeholder when there are no items and no active filter', () => {
    setSlate([]);
    renderQB();
    // Header still shows so the column has a stable anchor.
    expect(screen.getByRole('heading', { name: /Quick Buys/i })).toBeInTheDocument();
    // Filter button stays visible — filters are server-side and can genuinely surface items.
    expect(screen.getByTestId('quick-buys-filter-open')).toBeInTheDocument();
    // Honest empty copy is rendered; no real grid.
    expect(screen.getByTestId('quick-buys-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('quick-buys-grid')).toBeNull();
  });

  it('prev is disabled on the first page; next advances the page', () => {
    setSlate(mkItems(15));
    renderQB();
    const prev = screen.getByRole('button', { name: 'Previous Quick Buys' });
    const next = screen.getByRole('button', { name: 'Next Quick Buys' });
    expect(prev).toBeDisabled();
    expect(next).toBeEnabled();
    expect(screen.getByText('1 / 3')).toBeInTheDocument();

    fireEvent.click(next);
    expect(screen.getByText('2 / 3')).toBeInTheDocument();
    fireEvent.click(next);
    expect(screen.getByText('3 / 3')).toBeInTheDocument();
    // On the last page the grid shows the remaining 3 cards and next is disabled.
    expect(within(screen.getByTestId('quick-buys-grid')).getAllByTestId('quick-buy-card')).toHaveLength(3);
    expect(next).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Previous Quick Buys' })).toBeEnabled();
  });

  it('no nav is shown when a single page fits everything', () => {
    setSlate(mkItems(6));
    renderQB();
    expect(screen.queryByRole('button', { name: 'Next Quick Buys' })).not.toBeInTheDocument();
  });

  it('the filter button opens the filter modal', () => {
    setSlate(mkItems(9));
    renderQB();
    expect(screen.queryByTestId('quick-buys-filter-modal')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    expect(screen.getByTestId('quick-buys-filter-modal')).toBeInTheDocument();
  });

  it('applying a filter in the modal closes it (and drives a refetch via the hook key)', () => {
    setSlate(mkItems(9));
    renderQB();
    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    const modal = screen.getByTestId('quick-buys-filter-modal');
    // Pick a category chip + Apply.
    fireEvent.click(within(modal).getByRole('button', { name: 'Butchery' }));
    fireEvent.click(within(modal).getByRole('button', { name: /Apply/ }));
    expect(screen.queryByTestId('quick-buys-filter-modal')).not.toBeInTheDocument();
    // The hook was called again with the categories filter (last call reflects the applied state).
    const calls = mockUseQuickBuys.mock.calls;
    const lastArgs = calls[calls.length - 1][0];
    expect(lastArgs.filters?.categories).toContain('butchery');
  });

  it('shows an empty-state (not null) once a filter is active but yields no items', () => {
    // The slate is empty throughout. With no filter the section shows the AUTHORITATIVE-EMPTY
    // placeholder (see the "stays mounted with a placeholder" test above); after applying a
    // category filter, anyFilterActive flips true, so this branch renders the "no matches — try
    // widening" hint instead. Both branches keep the section mounted.
    setSlate([]);
    // Render with the header visible by seeding one item, then filter to an empty result.
    setSlate(mkItems(1));
    renderQB();
    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    const modal = screen.getByTestId('quick-buys-filter-modal');
    fireEvent.click(within(modal).getByRole('button', { name: 'Butchery' }));
    // Flip the hook to an empty result for the applied-filter render.
    setSlate([]);
    fireEvent.click(within(modal).getByRole('button', { name: /Apply/ }));
    expect(screen.getByText(/No matches/i)).toBeInTheDocument();
  });

  // #4b — the in-popover search filters the ALREADY-FETCHED slate by title, client-side, with NO
  // refetch (the hook is not re-invoked with a new key) and no full-page overlay.
  it('search narrows the grid by title client-side without refetching', () => {
    // Two distinct titles so a query can select one. mkItems gives "Item 0".."Item N".
    setSlate(mkItems(9));
    renderQB();
    const callsBefore = mockUseQuickBuys.mock.calls.length;

    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    const search = screen.getByTestId('quick-buys-search');
    // "Item 3" matches exactly one card.
    fireEvent.change(search, { target: { value: 'Item 3' } });

    const grid = screen.getByTestId('quick-buys-grid');
    expect(within(grid).getAllByTestId('quick-buy-card')).toHaveLength(1);
    // The hook was NOT called with any new filter key — search is purely client-side. (React may
    // re-render, but the LAST hook args must still carry the same empty filters, never a search.)
    const lastArgs = mockUseQuickBuys.mock.calls[mockUseQuickBuys.mock.calls.length - 1][0];
    expect(lastArgs.filters).toEqual({});
    expect(mockUseQuickBuys.mock.calls.length).toBeGreaterThanOrEqual(callsBefore);
  });

  it('a search yielding nothing keeps the section mounted with a no-matches hint', () => {
    setSlate(mkItems(5));
    renderQB();
    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    fireEvent.change(screen.getByTestId('quick-buys-search'), { target: { value: 'zzz-no-such-title' } });
    expect(screen.getByText(/No matches/i)).toBeInTheDocument();
    // Clearing the search restores the full slate.
    fireEvent.change(screen.getByTestId('quick-buys-search'), { target: { value: '' } });
    expect(within(screen.getByTestId('quick-buys-grid')).getAllByTestId('quick-buy-card')).toHaveLength(5);
  });

  it('the filter popover is localized (no full-page overlay element)', () => {
    setSlate(mkItems(9));
    renderQB();
    fireEvent.click(screen.getByTestId('quick-buys-filter-open'));
    const popover = screen.getByTestId('quick-buys-filter-modal');
    // It must be a non-modal dialog (aria-modal="false") — it doesn't trap the whole page.
    expect(popover).toHaveAttribute('aria-modal', 'false');
    // And there is no legacy full-page overlay in the tree.
    expect(document.querySelector('.qb-modal-overlay')).toBeNull();
  });
});

describe('QuickBuys — the phone / tablet placement (2026-12-20)', () => {
  // Owner, 2026-12-22: six a page (two columns × three rows on a phone) — was 12 (two × six).
  it('shows a page of 6 (two columns × three rows on a phone) and pages with prev / next', () => {
    setSlate(mkItems(30));
    render(<QuickBuys session={SESSION} lat={-1.29} lng={36.82} onSelectSeller={vi.fn()} variant="feed" testId="qb" />);
    const grid = screen.getByTestId('qb-grid');
    expect(within(grid).getAllByTestId('quick-buy-card')).toHaveLength(6);
    expect(screen.getByTestId('qb-page')).toHaveTextContent('1 / 5');
    fireEvent.click(screen.getByTestId('qb-next'));
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 5');
    expect(within(screen.getByTestId('qb-grid')).getAllByTestId('quick-buy-card')[0]).toHaveAttribute('data-item-id', 'l6');
    for (let i = 0; i < 3; i += 1) fireEvent.click(screen.getByTestId('qb-next'));
    expect(within(screen.getByTestId('qb-grid')).getAllByTestId('quick-buy-card')).toHaveLength(6);
    expect(screen.getByTestId('qb-next')).toBeDisabled();
  });

  it('a repeat further down the timeline starts on a later page', () => {
    setSlate(mkItems(30));
    render(<QuickBuys session={SESSION} lat={-1.29} lng={36.82} onSelectSeller={vi.fn()} variant="feed" testId="qb" startPage={1} />);
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 5');
  });

  // Owner, 2026-12-22: on a phone / tablet Quick Buys is a carousel of six cards a page with its arrows on EITHER SIDE.
  // (UX sweep F-10) the arrows are OVERLAID on the grid's edges: siblings of the grid inside the carousel box (prev
  // before it, next after it in reading and focus order), not columns beside it — the grid has the whole width.
  it('feed: six cards a page, the arrows flank the grid (prev before it, next after it), never below it', () => {
    setSlate(mkItems(14));
    render(<QuickBuys session={SESSION} lat={-1.29} lng={36.82} onSelectSeller={vi.fn()} variant="feed" testId="qb" />);
    const grid = screen.getByTestId('qb-grid');
    expect(within(grid).getAllByTestId('quick-buy-card')).toHaveLength(6);
    expect(screen.getByTestId('qb-page')).toHaveTextContent('1 / 3');
    const prev = screen.getByTestId('qb-prev');
    const next = screen.getByTestId('qb-next');
    const row = grid.parentElement as HTMLElement;
    expect(row).toHaveClass('tp-shelf__carousel');
    const kids = Array.from(row.children);
    expect(kids.indexOf(prev)).toBe(0);
    expect(kids.indexOf(grid)).toBe(1);
    expect(kids.indexOf(next)).toBe(2);
    expect(prev).toHaveClass('tp-shelf__arrow');
    expect(next).toHaveClass('tp-shelf__arrow');
    expect(row.querySelector('.tp-shelf__side')).toBeNull();                         // no reserved arrow column
    // the page count is in the header row, not a row of its own
    expect(screen.getByTestId('qb-page').parentElement).toHaveClass('tp-shelf__head');
    expect(screen.getByTestId('qb').querySelector('.tp-shelf__nav')).toBeNull();   // no pager row under the grid
    fireEvent.click(next);
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 3');
    fireEvent.click(next);
    expect(within(screen.getByTestId('qb-grid')).getAllByTestId('quick-buy-card')).toHaveLength(2);
    expect(next).toBeDisabled();
  });

  it('feed: a sideways swipe pages the carousel; a vertical move or a mouse drag does not', () => {
    // jsdom has no PointerEvent: a MouseEvent that carries pointerType stands in for it (React reads both from it)
    class FakePointerEvent extends MouseEvent {
      pointerType: string;
      constructor(type: string, init: PointerEventInit = {}) { super(type, init); this.pointerType = init.pointerType ?? 'mouse'; }
    }
    vi.stubGlobal('PointerEvent', FakePointerEvent);
    setSlate(mkItems(14));
    render(<QuickBuys session={SESSION} lat={-1.29} lng={36.82} onSelectSeller={vi.fn()} variant="feed" testId="qb" />);
    const row = screen.getByTestId('qb-grid').parentElement as HTMLElement;
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 300, clientY: 100 });
    fireEvent.pointerUp(row, { pointerType: 'touch', clientX: 200, clientY: 110 });
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 3');
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 200, clientY: 100 });
    fireEvent.pointerUp(row, { pointerType: 'touch', clientX: 150, clientY: 260 });     // mostly vertical: a scroll
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 3');
    fireEvent.pointerDown(row, { pointerType: 'mouse', clientX: 300, clientY: 100 });
    fireEvent.pointerUp(row, { pointerType: 'mouse', clientX: 100, clientY: 100 });     // a mouse drag is not a swipe
    expect(screen.getByTestId('qb-page')).toHaveTextContent('2 / 3');
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 100, clientY: 100 });
    fireEvent.pointerUp(row, { pointerType: 'touch', clientX: 220, clientY: 100 });
    expect(screen.getByTestId('qb-page')).toHaveTextContent('1 / 3');
  });
});
