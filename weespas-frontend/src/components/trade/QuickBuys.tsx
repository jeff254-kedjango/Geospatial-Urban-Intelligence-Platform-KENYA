// QuickBuys — the §8 Quick Buys product grid with a price/category/radius filter and a live title search.
//
// Data: useQuickBuys → a composed near/interest MIX (commerce services/quick_buys.py; products only — a plain post
// never appears here; the near lane is proximity-first and business-diverse, services/feed_order.py). The server
// returns the whole bounded slate; the shared ProductShelf pages over it locally (no per-page refetch).
//
// Two placements (2026-12-20): `variant="rail"` — the desktop right column, two columns × three rows per page;
// `variant="feed"` — the phone / tablet timeline section, a carousel of six cards a page (two columns × three rows on
// a phone, three × two on a tablet; Owner 2026-12-22) with the arrows overlaid on either side of the grid. Six a page
// in BOTH placements: the server's slate is kept whole and paged here (its `page_size` no longer decides the rail).
// "Buy" puts the item in its shop's basket (TradeProductCard).
//
// The header carries the title and a filter button (a LOCALIZED popover anchored to this section). Server-side
// filters lift to local state on "Apply" → the hook refetches → paging resets. The title SEARCH narrows the fetched
// slate here (no refetch). The section stays mounted while empty so its column keeps its size; the filter button
// stays visible in the empty state (a wider radius can genuinely surface items).
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Icon from '../ui/Icon';
import QuickBuysFilterModal from './QuickBuysFilterModal';
import ProductShelf from './ProductShelf';
import { fromQuickBuy } from './tradeProduct';
import { useQuickBuys } from '../../hooks/useQuickBuys';
import type { CommerceSession, QuickBuysFilters } from '../../api/commerce';
import './QuickBuys.css';
import LoadError from '../ui/LoadError';

/** One page, in the rail and in the feed (Owner, 2026-12-22): two columns × three rows on a phone and in the desktop
 *  rail, three × two on a tablet. */
const QUICK_BUYS_PAGE = 6;

interface QuickBuysProps {
  session: CommerceSession | null;
  lat: number;
  lng: number;
  onSelectSeller: (sellerId: string) => void;
  variant?: 'rail' | 'feed';
  /** Distinguishes two mounted instances in the page (data-testid suffix). */
  testId?: string;
  /** First page shown (a repeat of the section in the timeline starts further on). */
  startPage?: number;
  /** The page asks for this section's data only after the posts have loaded (2026-12-21: the timeline does not
   *  wait on the shelves). Until then the section shows its skeleton at its real size. */
  deferred?: boolean;
}

const QuickBuys: React.FC<QuickBuysProps> = ({ session, lat, lng, onSelectSeller, variant = 'rail', startPage = 0, testId = 'quick-buys', deferred = false }) => {
  const [filters, setFilters] = useState<QuickBuysFilters>({});
  const [search, setSearch] = useState('');
  const [filterOpen, setFilterOpen] = useState(false);
  const sectionRef = useRef<HTMLDivElement>(null);

  const { data, isLoading, isError } = useQuickBuys({ session: deferred ? null : session, lat, lng, filters });
  const pageSize = QUICK_BUYS_PAGE;

  const products = useMemo(() => {
    const q = search.trim().toLowerCase();
    const raw = data?.items ?? [];
    return (q ? raw.filter((it) => it.title.toLowerCase().includes(q)) : raw).map(fromQuickBuy);
  }, [data, search]);

  const applyFilters = (next: QuickBuysFilters) => setFilters(next);
  const changeSearch = useCallback((value: string) => setSearch(value), []);

  // Localized popover dismissal: outside-click (scoped to this section) + Escape.
  useEffect(() => {
    if (!filterOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (sectionRef.current && !sectionRef.current.contains(e.target as Node)) setFilterOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setFilterOpen(false); };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [filterOpen]);

  const anyFilterActive =
    filters.minPriceCents != null || filters.maxPriceCents != null ||
    (filters.categories?.length ?? 0) > 0 || filters.radiusM != null;
  const anyNarrowingActive = anyFilterActive || search.trim() !== '';

  return (
    <div className="quick-buys" ref={sectionRef}>
      <ProductShelf
        session={session}
        label="Quick Buys"
        variant={variant}
        testId={testId}
        cardTestId="quick-buy-card"
        products={products}
        pageSize={pageSize}
        loading={isLoading || deferred}
        onOpenShop={onSelectSeller}
        startPage={startPage}
        resetKey={`${JSON.stringify(filters)}|${search}`}
        header={(
          <>
            <h3 className="tp-shelf__title"><Icon name="cart" size={15} /> Quick Buys</h3>
            <div className="quick-buys__filter">
              <button
                type="button"
                className={`tp-shelf__icon-btn ${anyNarrowingActive ? 'is-active' : ''}`}
                onClick={() => setFilterOpen((v) => !v)}
                aria-haspopup="dialog"
                aria-expanded={filterOpen}
                aria-label="Filter Quick Buys"
                data-testid="quick-buys-filter-open"
              >
                <Icon name="sliders" size={16} />
              </button>
              <QuickBuysFilterModal
                isOpen={filterOpen}
                onClose={() => setFilterOpen(false)}
                filters={filters}
                onApply={applyFilters}
                search={search}
                onSearchChange={changeSearch}
              />
            </div>
          </>
        )}
        // A FAILURE is not "nothing to grab": with the API failing the section showed its empty state (UX sweep F-03).
        empty={isError && !data
          ? <LoadError what="Quick Buys" testId="quick-buys-error" />
          : anyNarrowingActive
          ? <p className="tp-shelf__empty">No matches — try a different search or widen your filters.</p>
          : <p className="tp-shelf__empty" data-testid="quick-buys-empty">Nothing to grab here yet — check back soon.</p>}
      />
    </div>
  );
};

export default QuickBuys;
