// FloatingCartDialog — every open basket of the signed-in person, one per shop, each drawn by the SAME BasketPanel the
// storefront uses (lines, steppers, totals, the whole checkout, the placed order), plus a link to the order history.
//
// A real modal dialog: focus moves into it (the close button), Tab stays inside, Escape and the scrim close it, the
// page behind does not scroll, and closing hands focus back to the cart button (FloatingCart). A shop stays in the
// dialog while it is open even after its basket was ordered, so the "Order placed" confirmation is not torn away
// when the list of open baskets refreshes.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import type { CommerceSession } from '../../../api/commerce';
import type { BasketOut } from '../../../api/shopOperations';
import { MY_ORDERS_PATH } from '../ops/opsPaths';
import BasketPanel from './BasketPanel';
import { useShopBasket } from './useShopBasket';
import { usePublicHours } from '../../../hooks/useShopOperations';
import ClosedShopNotice from '../storefront/ClosedShopNotice';
import './FloatingCart.css';

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const ShopBasket: React.FC<{ session: CommerceSession; basket: BasketOut; name: string }> = ({ session, basket, name }) => {
  const state = useShopBasket(session, basket.shop_id);
  // the same cached answer the storefront reads: a closed shop's basket says so before checkout (§9.7)
  const hours = usePublicHours(session, basket.shop_id);
  return (
    <article className="fc-basket" data-testid="floating-cart-basket" data-shop-id={basket.shop_id}>
      <BasketPanel
        session={session}
        shopId={basket.shop_id}
        fulfilment={basket.fulfilment}
        state={state}
        title={<Link to={`/trade/shops/${encodeURIComponent(basket.shop_id)}`} className="fc-basket__shop" data-testid="floating-cart-shop">{name}</Link>}
        emptyHint="Add items from this shop to start an order."
        noteId={`checkout-note-${basket.shop_id}`}
        headingId={`fc-order-${basket.shop_id}`}
        notice={hours.data?.status.state === 'closed' ? <ClosedShopNotice hours={hours.data} /> : undefined}
      />
    </article>
  );
};

interface Props {
  session: CommerceSession;
  baskets: BasketOut[];
  onClose: () => void;
}

const FloatingCartDialog: React.FC<Props> = ({ session, baskets, onClose }) => {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  // Shops shown since the dialog opened (kept after their basket is ordered — see the header).
  const [kept, setKept] = useState<Map<string, BasketOut>>(() => new Map(baskets.filter((b) => b.lines.length > 0).map((b) => [b.shop_id, b])));
  useEffect(() => {
    setKept((prev) => {
      let changed = false;
      const next = new Map(prev);
      for (const b of baskets) {
        if (b.lines.length > 0 && next.get(b.shop_id) !== b) { next.set(b.shop_id, b); changed = true; }
      }
      return changed ? next : prev;
    });
  }, [baskets]);
  const shown = useMemo(() => [...kept.values()], [kept]);

  const latestClose = useRef(onClose);
  useEffect(() => { latestClose.current = onClose; });
  useEffect(() => {
    closeRef.current?.focus();
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); latestClose.current(); return; }
      if (e.key !== 'Tab' || !panelRef.current) return;
      const els = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE))
        .filter((el) => el.offsetParent !== null || el === document.activeElement);
      if (els.length === 0) return;
      const first = els[0], last = els[els.length - 1];
      if (!panelRef.current.contains(document.activeElement)) { e.preventDefault(); first.focus(); return; }
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, []);

  return (
    <div className="fc-layer">
      <div className="fc-scrim" aria-hidden="true" onClick={onClose} data-testid="floating-cart-scrim" />
      <div ref={panelRef} className="fc-dialog" role="dialog" aria-modal="true" aria-labelledby="fc-title" data-testid="floating-cart-dialog">
        <header className="fc-dialog__head">
          <h2 id="fc-title" className="fc-dialog__title">
            Your basket{shown.length === 1 ? '' : 's'}
            {shown.length > 1 && <span className="fc-dialog__shops">{shown.length} shops</span>}
          </h2>
          <button ref={closeRef} type="button" className="fc-dialog__close" onClick={onClose} aria-label="Close your baskets" data-testid="floating-cart-close">×</button>
        </header>
        <div className="fc-dialog__body">
          {shown.length === 0 && <p className="fc-dialog__empty" role="status">Your baskets are empty.</p>}
          {shown.map((b) => <ShopBasket key={b.shop_id} session={session} basket={b} name={b.shop_name || 'This shop'} />)}
        </div>
        <footer className="fc-dialog__foot">
          <Link to={MY_ORDERS_PATH} className="st-btn st-btn--ghost fc-dialog__orders" onClick={onClose} data-testid="floating-cart-orders">
            Order history
          </Link>
        </footer>
      </div>
    </div>
  );
};

export default FloatingCartDialog;
