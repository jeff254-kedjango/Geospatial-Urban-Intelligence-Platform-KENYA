// ShopOrdering — the buying half of the ONE storefront page: one shop's published items as a product grid
// (search, category chips with counts, inline add / quantity steppers, variant choice on the card) and the
// caller's basket there as a sticky "Your order" panel with the whole checkout in it. Browsing, filling the
// basket and placing the order happen on this page; nothing navigates away until the customer chooses to
// open the order they placed.
//
// PUBLIC SHAPES ONLY (shop-operations contract §10): GET /shops/{id}/hours, GET /shops/{id}/items and the
// caller's own basket. No member route, so no stock quantity, threshold, SKU, supplier or sales figure can
// reach it — availability is the boolean the service returns.
//
// PRICES ARE THE SERVER'S: every price, offer and total shown is the one in the latest answer; the page sends an
// item and a quantity, never a price or a total. Checkout sends an Idempotency-Key: a retry after a lost answer
// returns the same order instead of placing a second one; a definite refusal, or any change to what is asked
// (basket, method, note), makes the next attempt a new action with a new key. NO PAYMENT IS TAKEN, and the
// panel says so where a person could assume otherwise.
//
// 2026-12-20: the order panel itself (lines, totals, checkout, the placed order), the Price and the Stepper are the
// shared basket/BasketPanel module — the app-wide floating cart opens the very same component.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useCatalogueCategories, usePublicItems } from '../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../api/commerce';
import type { BasketOut, PublicHoursOut, PublicItem } from '../../../api/shopOperations';
import TrustedImage from '../../ui/TrustedImage';
import RadarLoader from '../../ui/RadarLoader';
import { OpsRefusal } from '../ops/OpsRefusal';
import { formatMoney, offerTerms } from '../ops/opsText';
import { useMediaQuery } from '../../../hooks/useMediaQuery';
import BasketPanel, { Price, Stepper } from '../basket/BasketPanel';
import { useShopBasket, type SetLine } from '../basket/useShopBasket';
import ClosedShopNotice from './ClosedShopNotice';

/** Items are loaded page by page until this many are on screen, so search and the category counts cover the
 *  whole of an ordinary shop; a larger catalogue keeps a "Show more" at the end. */
const AUTO_LOAD_LIMIT = 200;
/** Below this width the order panel is a bottom sheet (storefront.css uses the same breakpoint). */
const SHEET_QUERY = '(max-width: 1100px)';

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Memoised: typing in the shop's search, switching a category or opening the order sheet re-renders only the cards
 *  whose own props changed — not the whole catalogue (up to AUTO_LOAD_LIMIT cards). */
const ItemCard = React.memo<{ item: PublicItem; basket: BasketOut | undefined; busy: boolean; onSet: SetLine }>(({ item, basket, busy, onSet }) => {
  const [variantId, setVariantId] = useState('');
  const variant = item.variants.find((v) => v.id === variantId);
  const chosen = item.has_variants ? variant : item;
  const line = basket?.lines.find((l) => l.listing_id === item.id && (l.variant_id ?? '') === (item.has_variants ? variantId : ''));
  const basketable = item.pricing_mode === 'fixed';
  const canAdd = basketable && !!chosen && chosen.in_stock;
  const offer = chosen?.offer ?? (item.has_variants ? null : item.offer);
  const name = `${item.title}${variant ? ` — ${variant.name}` : ''}`;
  // The price a card shows before a variant is chosen: the lowest of its variants, said as "from".
  const from = item.has_variants && !variant && item.variants.length
    ? Math.min(...item.variants.map((v) => v.effective_price_cents)) : null;

  return (
    <li className="st-card" data-testid="shop-item" data-item-id={item.id}>
      <div className="st-card__media">
        <TrustedImage
          src={item.media_urls[0]}
          alt=""
          aria-hidden="true"
          loading="lazy"
          fallback={<span className="st-card__media-fallback" aria-hidden="true">{item.title.slice(0, 1)}</span>}
        />
        {offer && <span className="st-card__badge" data-testid="item-offer">{offerTerms(offer, item.currency)}</span>}
      </div>
      <div className="st-card__body">
        <h3 className="st-card__title">{item.title}</h3>
        {item.description && <p className="st-card__desc">{item.description}</p>}
        {item.has_variants && (
          <div className="st-variants" role="radiogroup" aria-label={`Variant of ${item.title}`} data-testid="item-variants">
            {item.variants.map((v) => (
              <button
                key={v.id}
                type="button"
                role="radio"
                aria-checked={variantId === v.id}
                disabled={!v.in_stock}
                className="st-chip st-chip--sm"
                onClick={() => setVariantId(variantId === v.id ? '' : v.id)}
                data-testid="item-variant"
                data-variant-id={v.id}
                title={v.in_stock ? formatMoney(v.effective_price_cents, item.currency) : 'Unavailable'}
              >
                {v.name}{v.in_stock ? '' : ' · unavailable'}
              </button>
            ))}
          </div>
        )}
        {chosen && !chosen.in_stock && <span className="st-card__note" data-testid="item-unavailable">Not available right now.</span>}
        {!basketable && <span className="st-card__note">Sold by agreeing a price with the shop — ask them in the chat.</span>}
        <div className="st-card__foot">
          {chosen
            ? <Price list={chosen.price_cents} effective={chosen.effective_price_cents} currency={item.currency} />
            : <span className="st-price st-price--from" data-testid="item-price-from">{from !== null ? <>from <strong>{formatMoney(from, item.currency)}</strong></> : 'Choose a variant'}</span>}
          {basketable && (line
            ? <Stepper quantity={line.quantity} busy={busy} name={name} onSet={(q) => onSet(item.id, item.has_variants ? variantId : null, q)} />
            : (
              <button
                type="button"
                className="st-add"
                disabled={busy || !canAdd}
                onClick={() => onSet(item.id, item.has_variants ? variantId : null, 1)}
                data-testid="item-add"
                title={item.has_variants && !variant ? 'Choose a variant first' : undefined}
              >
                <span aria-hidden="true">+</span> Add<span className="st-sr">: {name}</span>
              </button>
            ))}
        </div>
      </div>
    </li>
  );
});
ItemCard.displayName = 'ItemCard';

interface ShopOrderingProps {
  session: CommerceSession;
  shopId: string;
  /** The shop's hours answer, already loaded by the page (it is also how the page knows the shop exists). */
  hours: PublicHoursOut;
  /** A notice shown above the checkout button (e.g. the shop is closed) — passed through to the shared panel. */
  notice?: React.ReactNode;
}

const ShopOrdering: React.FC<ShopOrderingProps> = ({ session, shopId, hours, notice }) => {
  const items = usePublicItems(session, shopId, undefined, true);
  const order = useShopBasket(session, shopId);
  const { basket, setItem, busy, stableSet: setFromCard, count } = order;
  const categories = useCatalogueCategories(session);
  // The category chips WRAP (storefront.css): their rows depend on the names, so the chips and the grid under them are
  // laid out once the names have answered (or failed) — not first with slugs and then again (round 5: the first Add
  // button moved 41 px when the names arrived).
  const toolbarReady = !categories.isLoading;
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<string>('');
  const [sheetOpen, setSheetOpen] = useState(false);
  // On a narrow screen the open sheet is a MODAL dialog: focus moves into it, Tab stays in it, Escape and the scrim close
  // it, the page behind does not scroll, and closing hands focus back to the bar that opened it. On a wide screen the
  // panel is the always-visible order summary and none of this applies.
  const narrow = useMediaQuery(SHEET_QUERY);
  const modal = narrow && sheetOpen;
  const panelRef = useRef<HTMLElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const barRef = useRef<HTMLButtonElement>(null);
  const reopenFocus = useRef(false);
  const closeSheet = useCallback(() => { reopenFocus.current = true; setSheetOpen(false); }, []);
  useEffect(() => {
    if (!modal) return undefined;
    closeRef.current?.focus();
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); closeSheet(); return; }
      if (e.key !== 'Tab' || !panelRef.current) return;
      const els = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.offsetParent !== null || el === document.activeElement);
      if (els.length === 0) return;
      const first = els[0], last = els[els.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, [modal, closeSheet]);
  useEffect(() => {
    if (!sheetOpen && reopenFocus.current) { reopenFocus.current = false; barRef.current?.focus(); }
  }, [sheetOpen]);

  const list = useMemo(() => items.data?.pages.flatMap((p) => p.items) ?? [], [items.data]);
  // Load the rest of an ordinary catalogue so search and the counts are about the whole shop.
  useEffect(() => {
    if (items.hasNextPage && !items.isFetchingNextPage && list.length < AUTO_LOAD_LIMIT) void items.fetchNextPage();
  }, [items, list.length]);

  const labels = useMemo(() => new Map((categories.data?.categories ?? []).map((c) => [c.slug, c.name])), [categories.data]);
  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const it of list) if (it.product_category) m.set(it.product_category, (m.get(it.product_category) ?? 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [list]);
  const q = query.trim().toLowerCase();
  const shown = list.filter((it) => (!category || it.product_category === category)
    && (!q || it.title.toLowerCase().includes(q) || (it.description ?? '').toLowerCase().includes(q)));

  const mine = basket.data;

  return (
    <div className="st-shop" data-testid="shop-ordering">
      <div className="st-shop__catalogue" data-testid="shop-items">
        <div className="st-toolbar">
          <label className="st-search">
            <span className="st-sr">Search this shop</span>
            <span className="st-search__icon" aria-hidden="true">⌕</span>
            <input type="search" placeholder="Search this shop" value={query} onChange={(e) => setQuery(e.target.value)} data-testid="shop-search" />
          </label>
          {toolbarReady && counts.length > 0 && (
            <div className="st-chips" role="group" aria-label="Categories" data-testid="shop-categories">
              <button type="button" className="st-chip" aria-pressed={!category} onClick={() => setCategory('')} data-testid="shop-category">
                All <span className="st-chip__count">{list.length}</span>
              </button>
              {counts.map(([slug, n]) => (
                <button key={slug} type="button" className="st-chip" aria-pressed={category === slug} onClick={() => setCategory(category === slug ? '' : slug)} data-testid="shop-category">
                  {labels.get(slug) ?? slug} <span className="st-chip__count">{n}</span>
                </button>
              ))}
            </div>
          )}
        </div>
        {(items.isLoading || (items.data && !toolbarReady)) && <p className="st-state" role="status"><RadarLoader size="sm" decorative inline />Loading the items…</p>}
        {items.isError && <OpsRefusal error={items.error} lead="Couldn’t load the items." />}
        {items.data && list.length === 0 && <p className="st-state" role="status" data-testid="shop-items-empty">This shop has nothing on offer right now.</p>}
        {list.length > 0 && shown.length === 0 && <p className="st-state" role="status" data-testid="shop-items-none">Nothing here matches “{query}”.</p>}
        {toolbarReady && shown.length > 0 && (
          <ul className="st-grid">
            {/* Nothing can be added until the server's basket is known: the quantity sent builds on its line. */}
            {shown.map((item) => <ItemCard key={item.id} item={item} basket={mine} busy={busy || !mine} onSet={setFromCard} />)}
          </ul>
        )}
        {items.hasNextPage && list.length >= AUTO_LOAD_LIMIT && (
          <button type="button" className="st-btn st-btn--ghost st-more" disabled={items.isFetchingNextPage} onClick={() => void items.fetchNextPage()} data-testid="load-more-items">
            {items.isFetchingNextPage ? 'Loading…' : 'Show more items'}
          </button>
        )}
        {setItem.isError && <OpsRefusal error={setItem.error} lead="The basket was not changed." />}
      </div>

      {modal && <div className="st-sheet-scrim" aria-hidden="true" onClick={closeSheet} data-testid="sheet-scrim" />}
      <aside
        ref={panelRef}
        className={`st-shop__panel${sheetOpen ? ' st-shop__panel--open' : ''}`}
        aria-label="Your order"
        role={modal ? 'dialog' : undefined}
        aria-modal={modal || undefined}
        data-testid="order-panel"
      >
        <button ref={closeRef} type="button" className="st-sheet-close" onClick={closeSheet} aria-label="Close your order"
                data-testid="sheet-close">×</button>
        <BasketPanel session={session} shopId={shopId} fulfilment={hours.fulfilment} state={order} notice={notice ?? (hours.status.state === 'closed' ? <ClosedShopNotice hours={hours} /> : undefined)} />
      </aside>

      {/* Narrow screens: the panel is a sheet, opened from this bar. */}
      {mine && count > 0 && !sheetOpen && (
        <button ref={barRef} type="button" className="st-basket-bar" onClick={() => setSheetOpen(true)} data-testid="basket-bar"
                aria-haspopup="dialog">
          <span className="st-basket-bar__count">{count}</span>
          <span>View your order</span>
          <strong>{formatMoney(mine.total_cents, mine.currency)}</strong>
        </button>
      )}
    </div>
  );
};

export default ShopOrdering;
