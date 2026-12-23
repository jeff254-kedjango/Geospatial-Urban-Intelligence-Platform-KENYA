// FlashSales — the §8 nationwide "crazy offer" grid. Every flash sale is a ≤ 1-hour window, so the header carries
// "expires in less than an hour".
//
// Data: useFlashSales → the whole nationwide slate ranked by craziness (commerce services/flash_sales.py). Not
// personal, not location-scoped; lat/lng only add a display-only distance. The shared ProductShelf pages over the
// bounded slate locally — six per page, prev / next when there are more than six. "Buy" puts the item in its shop's
// basket at the live flash price (the basket recalculates it — services/pricing.py).
//
// Two placements (2026-12-20): `variant="rail"` — the desktop right column (three columns, always mounted so the
// column keeps its width; an honest "none right now" placeholder when empty); `variant="feed"` — the phone / tablet
// timeline section (two columns on a phone): a flash sale lasts an hour at most, so when there is none the section is
// NOT rendered at all (the timeline skips it in its cycle — MobileTradeTimeline).
import React, { useMemo } from 'react';
import Icon from '../ui/Icon';
import ProductShelf from './ProductShelf';
import { fromFlashSale } from './tradeProduct';
import { useFlashSales } from '../../hooks/useFlashSales';
import type { CommerceSession } from '../../api/commerce';
import LoadError from '../ui/LoadError';

/** Deals per page in every placement; the pager appears when there are more. */
const FLASH_SALES_PAGE = 6;

interface FlashSalesProps {
  session: CommerceSession | null;
  lat: number;
  lng: number;
  onSelectSeller: (sellerId: string) => void;
  variant?: 'rail' | 'feed';
  testId?: string;
  /** First page shown (a repeat of the section in the timeline starts further on). */
  startPage?: number;
  /** The page asks for this section's data only after the posts have loaded (2026-12-21: the timeline does not
   *  wait on the shelves). Until then the section shows its skeleton at its real size. */
  deferred?: boolean;
}

const FlashSales: React.FC<FlashSalesProps> = ({ session, lat, lng, onSelectSeller, variant = 'rail', startPage = 0, testId = 'flash-sales', deferred = false }) => {
  const { data, isLoading: fetching, isError } = useFlashSales({ session: deferred ? null : session, lat, lng });
  const isLoading = fetching || deferred;
  const products = useMemo(() => (data?.items ?? []).map(fromFlashSale), [data]);

  if (variant === 'feed' && products.length === 0) return null;

  return (
    <ProductShelf
      session={session}
      label="Flash Sales"
      variant={variant}
      testId={testId}
      cardTestId="flash-sale-card"
      className="flash-sales"
      products={products}
      pageSize={FLASH_SALES_PAGE}
      loading={isLoading}
      onOpenShop={onSelectSeller}
      startPage={startPage}
      header={(
        <>
          <h3 className="tp-shelf__title tp-shelf__title--flash"><Icon name="bolt" size={15} /> Flash Sales</h3>
          <p className="tp-shelf__sub">
            {products.length > 0 ? 'expires in less than an hour' : isLoading ? 'Loading…' : isError && !data ? 'Not loaded' : 'None right now'}
          </p>
        </>
      )}
      // a failure is not "none right now" (UX sweep F-03)
      empty={isError && !data ? <LoadError what="Flash Sales" testId="flash-sales-error" /> : <p className="tp-shelf__empty" data-testid="flash-sales-empty">No flash sales in the pipeline — new ones appear here as they light up.</p>}
    />
  );
};

export default FlashSales;
