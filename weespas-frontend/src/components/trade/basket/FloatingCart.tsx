// FloatingCart — the app-wide basket button (Owner, 2026-12-20). Whenever the signed-in person has items in any
// shop basket, a round cart floats at the bottom-left of EVERY page with the number of items; it opens a dialog with
// every open basket (one per shop — M9 baskets are per shop), each drawn by the SAME BasketPanel the storefront
// uses, and a link to the order history (/trade/orders).
//
// Data: GET /me/baskets (SELF — the caller's own active baskets only; services/baskets.py my_baskets), one request
// shared through React Query with the trade page's Buy buttons (every basket change invalidates it). App.tsx mounts
// this component only once the page is idle, so neither its code nor its request competes with a page's first load.
//
// Placement (FloatingCart.css): above the phone's bottom dock, clear of the storefront's basket bar (it rises above
// the bar when the bar is shown), on the opposite side from the chat column (bottom-right) and the memos (top-right).
// It is not shown on the POS console (the shop-floor till is left alone).
//
// This component is lazy-loaded by App.tsx for signed-in people only; the dialog (and the storefront styles it
// needs) is a second lazy chunk, fetched when the cart is first hovered, focused or opened.
import React, { Suspense, lazy, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { useCommerceSession } from '../../../hooks/useCommerceSession';
import { basketItemCount, useMyBaskets } from '../../../hooks/useShopOperations';
import Icon from '../../ui/Icon';
import './FloatingCart.css';

const loadDialog = () => import('./FloatingCartDialog');
const FloatingCartDialog = lazy(loadDialog);

/** The POS console — the till is left alone (Owner direction: "leave the POS alone"). */
const HIDDEN_ON = /^\/trade\/sell\/shops\/[^/]+\/floor/;

const FloatingCart: React.FC = () => {
  const { session } = useCommerceSession();
  const baskets = useMyBaskets(session);
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const count = basketItemCount(baskets.data?.baskets);
  const shopCount = (baskets.data?.baskets ?? []).filter((b) => b.lines.length > 0).length;
  // A link inside the dialog (a shop, an order, the history) navigates: the dialog closes with the page change.
  const [openedOn, setOpenedOn] = useState(pathname);
  if (open && openedOn !== pathname) { setOpen(false); }
  if (!open && openedOn !== pathname) { setOpenedOn(pathname); }

  if (!session || HIDDEN_ON.test(pathname) || (count === 0 && !open)) return null;

  const close = () => {
    setOpen(false);
    // Focus goes back to the cart button when it is still there (it leaves when the last basket was ordered).
    window.requestAnimationFrame(() => buttonRef.current?.focus());
  };

  return (
    <>
      {count > 0 && (
        <button
          ref={buttonRef}
          type="button"
          className="fc-btn"
          onClick={() => { setOpenedOn(pathname); setOpen(true); }}
          onPointerEnter={() => { void loadDialog(); }}
          onFocus={() => { void loadDialog(); }}
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-label={`Your basket${shopCount > 1 ? `s in ${shopCount} shops` : ''}: ${count} item${count === 1 ? '' : 's'}`}
          data-testid="floating-cart"
          data-count={count}
        >
          <Icon name="cart" size={22} />
          <span key={count} className="fc-btn__count" aria-hidden="true" data-testid="floating-cart-count">{count > 99 ? '99+' : count}</span>
        </button>
      )}
      {open && (
        <Suspense fallback={null}>
          <FloatingCartDialog session={session} baskets={baskets.data?.baskets ?? []} onClose={close} />
        </Suspense>
      )}
    </>
  );
};

export default FloatingCart;
