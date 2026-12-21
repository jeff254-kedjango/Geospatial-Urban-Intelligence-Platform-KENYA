// ProductShelf — the paged product grid shared by Quick Buys and Flash Sales (2026-12-20). One header, one grid of
// TradeProductCards, one prev / next pager in the storefront's pill style — the two sections differ only in their data
// and their header, so they no longer carry two copies of the grid, the skeleton and the pager.
//
// Layout: `variant="rail"` is the desktop right column (three columns); `variant="feed"` is the phone / tablet section
// inside the timeline (two columns on a phone, three on a tablet — ProductShelf.css). The page is `pageSize` cards; the
// skeleton reserves exactly one page so nothing below moves when the data lands.
import React, { useMemo, useState } from 'react';
import Icon from '../ui/Icon';
import TradeProductCard from './TradeProductCard';
import type { TradeProduct } from './tradeProduct';
import { useTradeBuy } from './useTradeBuy';
import type { CommerceSession } from '../../api/commerce';
import './ProductShelf.css';

interface ProductShelfProps {
  session: CommerceSession | null;
  /** Accessible name and visible title come from `header`; `label` names the region and the pager buttons. */
  label: string;
  header: React.ReactNode;
  products: TradeProduct[];
  pageSize: number;
  variant: 'rail' | 'feed';
  loading: boolean;
  /** Shown instead of the grid when there is nothing (after loading). */
  empty: React.ReactNode;
  onOpenShop: (sellerId: string) => void;
  /** data-testid of the section, its grid and its cards. */
  testId: string;
  cardTestId: string;
  className?: string;
  /** The page to show resets when this changes (e.g. a new filter). */
  resetKey?: unknown;
  /** The page shown first (wraps): a repeat of the section further down the timeline leads with other products. */
  startPage?: number;
}

const ProductShelf: React.FC<ProductShelfProps> = ({
  session, label, header, products, pageSize, variant, loading, empty, onOpenShop, testId, cardTestId, className, resetKey, startPage = 0,
}) => {
  const [pageState, setPageState] = useState<{ key: unknown; page: number | null }>({ key: resetKey, page: null });
  const setPage = (p: number) => setPageState({ key: resetKey, page: p });
  const buy = useTradeBuy(session);
  const pageCount = Math.max(1, Math.ceil(products.length / pageSize));
  const page = pageState.key === resetKey && pageState.page !== null ? pageState.page : startPage % pageCount;
  const safePage = Math.min(page, pageCount - 1);
  const shown = useMemo(() => products.slice(safePage * pageSize, safePage * pageSize + pageSize), [products, safePage, pageSize]);
  const showSkeleton = loading && products.length === 0;

  return (
    <section className={`tp-shelf tp-shelf--${variant}${className ? ` ${className}` : ''}`} aria-label={label} data-testid={testId}>
      <header className="tp-shelf__head">{header}</header>
      {showSkeleton ? (
        <ul className="tp-shelf__grid tp-shelf__grid--skeleton" aria-hidden="true" data-testid={`${testId}-skeleton`}>
          {/* Each placeholder is a card of the real card's size (square picture + the fixed-height body), so the grid is
              exactly as tall before and after the data lands. */}
          {Array.from({ length: pageSize }).map((_, i) => (
            <li key={i} className="st-card tp-card tp-card--skeleton">
              <span className="st-card__media tp-card__media st-skeleton" />
              <span className="st-card__body tp-card__body"><span className="st-skeleton tp-card__line" /><span className="st-skeleton tp-card__line tp-card__line--short" /></span>
            </li>
          ))}
        </ul>
      ) : products.length === 0 ? empty : (
        <ul className="tp-shelf__grid" data-testid={`${testId}-grid`} data-page={safePage + 1} data-page-count={pageCount}>
          {shown.map((p) => (
            <TradeProductCard
              key={p.id}
              product={p}
              quantity={buy.quantities.get(p.id) ?? 0}
              busy={buy.pendingId === p.id}
              onBuy={buy.onBuy}
              onSetQuantity={buy.onSetQuantity}
              onOpenShop={onOpenShop}
              testId={cardTestId}
            />
          ))}
        </ul>
      )}
      {pageCount > 1 && (
        <nav className="tp-shelf__nav" aria-label={`${label} pages`}>
          <button type="button" className="tp-shelf__nav-btn" onClick={() => setPage(Math.max(0, safePage - 1))}
                  disabled={safePage === 0} aria-label={`Previous ${label}`} data-testid={`${testId}-prev`}>
            <Icon name="chevronLeft" size={18} />
          </button>
          <span className="tp-shelf__page" aria-live="polite" data-testid={`${testId}-page`}>{safePage + 1} / {pageCount}</span>
          <button type="button" className="tp-shelf__nav-btn" onClick={() => setPage(Math.min(pageCount - 1, safePage + 1))}
                  disabled={safePage >= pageCount - 1} aria-label={`Next ${label}`} data-testid={`${testId}-next`}>
            <Icon name="chevronRight" size={18} />
          </button>
        </nav>
      )}
    </section>
  );
};

export default ProductShelf;
