// ProductShelf — the paged product grid shared by Quick Buys and Flash Sales (2026-12-20). One header, one grid of
// TradeProductCards, one prev / next pager in the storefront's pill style — the two sections differ only in their data
// and their header, so they no longer carry two copies of the grid, the skeleton and the pager.
//
// Layout: `variant="rail"` is the desktop right column (TWO columns × three rows — the WeesStock Markets grid's tile
// scale and gap, directly above it in the same rail — with the pager under the grid); `variant="feed"` is the phone /
// tablet section inside the timeline — a CAROUSEL (Owner, 2026-12-22): one page of six cards (two columns × three rows
// on a phone, three × two on a tablet — ProductShelf.css) with the previous / next arrows on EITHER SIDE of the grid,
// so nobody scrolls to the bottom of the section to page it; a horizontal swipe pages it too.
//
// The arrows are OVERLAID on the grid's left and right edges (round, semi-opaque, 40 px): they take no layout width,
// so the two columns use the whole section (the first version reserved a 36 px gutter on each side and left the
// cards 121 px wide on a 360 px phone — UX sweep F-10). The page count sits in the header row. The page is `pageSize`
// cards; the skeleton reserves exactly one page, so nothing moves when the data lands.
import React, { useMemo, useRef, useState } from 'react';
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
  const carousel = variant === 'feed';
  const prev = () => setPage(Math.max(0, safePage - 1));
  const next = () => setPage(Math.min(pageCount - 1, safePage + 1));
  // Swipe (touch / pen only — a mouse drag stays a click): a mostly-horizontal move of ≥ 40 px pages the carousel.
  const swipe = useRef<{ x: number; y: number } | null>(null);
  const onPointerDown = (e: React.PointerEvent) => { if (e.pointerType !== 'mouse') swipe.current = { x: e.clientX, y: e.clientY }; };
  const onPointerUp = (e: React.PointerEvent) => {
    const start = swipe.current;
    swipe.current = null;
    if (!start || pageCount < 2) return;
    const dx = e.clientX - start.x;
    if (Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(e.clientY - start.y) * 1.5) return;
    if (dx < 0) next(); else prev();
  };
  const arrow = (dir: 'prev' | 'next') => (
    <button type="button" className={carousel ? `tp-shelf__arrow tp-shelf__arrow--${dir}` : `tp-shelf__nav-btn tp-shelf__nav-btn--${dir}`}
            onClick={dir === 'prev' ? prev : next}
            disabled={dir === 'prev' ? safePage === 0 : safePage >= pageCount - 1}
            aria-label={`${dir === 'prev' ? 'Previous' : 'Next'} ${label}`} data-testid={`${testId}-${dir}`}>
      <Icon name={dir === 'prev' ? 'chevronLeft' : 'chevronRight'} size={18} />
    </button>
  );
  const pageLabel = <span className="tp-shelf__page" aria-live="polite" data-testid={`${testId}-page`}>{safePage + 1} / {pageCount}</span>;

  return (
    <section className={`tp-shelf tp-shelf--${variant}${className ? ` ${className}` : ''}`} aria-label={label} data-testid={testId}>
      <header className="tp-shelf__head">{header}{carousel && pageCount > 1 && pageLabel}</header>
      <div className={carousel ? 'tp-shelf__carousel' : 'tp-shelf__body'} data-paged={pageCount > 1 ? 'true' : 'false'}
           onPointerDown={carousel ? onPointerDown : undefined} onPointerUp={carousel ? onPointerUp : undefined}
           onPointerCancel={carousel ? () => { swipe.current = null; } : undefined}>
      {/* Overlaid on the grid's edges (absolutely positioned — ProductShelf.css): no layout width, on one page none. */}
      {carousel && pageCount > 1 && arrow('prev')}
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
      {carousel && pageCount > 1 && arrow('next')}
      </div>
      {!carousel && pageCount > 1 && (
        <nav className="tp-shelf__nav" aria-label={`${label} pages`}>
          {arrow('prev')}
          {pageLabel}
          {arrow('next')}
        </nav>
      )}
    </section>
  );
};

export default ProductShelf;
