// useShopBasket — one shop's basket state and actions (2026-12-20), shared by the storefront page (ShopOrdering) and
// the floating cart's dialog, both of which draw it with BasketPanel. Prices are the server's; the quantity sent builds
// on the server's line; a checkout carries an Idempotency-Key (see BasketPanel).
import { useCallback, useEffect, useRef, useState } from 'react';
import { useToast } from '../../../context/ToastContext';
import { useBasket, useCheckout, useIdempotencyKey, useSetBasketItem } from '../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../api/commerce';
import type { ShopOrder } from '../../../api/shopOperations';

export type SetLine = (listingId: string, variantId: string | null, quantity: number) => void;

/** One shop's basket state and actions — the storefront page and the floating cart share it. */
export function useShopBasket(session: CommerceSession, shopId: string) {
  const { toast } = useToast();
  const basket = useBasket(session, shopId, true);
  const setItem = useSetBasketItem(session, shopId);
  const checkout = useCheckout(session, shopId);
  const idem = useIdempotencyKey();
  const [placed, setPlaced] = useState<{ order: ShopOrder; replayed: boolean } | null>(null);
  const busy = setItem.isPending || checkout.isPending;
  const set: SetLine = (listingId, variantId, quantity) => {
    idem.settle();          // the basket changes: the next checkout is a new action
    checkout.reset();
    setPlaced(null);
    setItem.mutate({ listing_id: listingId, variant_id: variantId, quantity: Math.max(0, quantity) });
  };
  // ONE handler for the life of the page (it calls the latest `set`), so memoised cards stay memoised.
  const latestSet = useRef(set);
  useEffect(() => { latestSet.current = set; });
  const stableSet = useCallback<SetLine>((l, v, q) => latestSet.current(l, v, q), []);
  const onOrdered = (order: ShopOrder, replayed: boolean) => {
    toast.success(replayed ? 'This order was already placed.' : 'Order placed. No payment was taken.');
    setPlaced({ order, replayed });
  };
  const count = basket.data?.lines.reduce((n, l) => n + l.quantity, 0) ?? 0;
  return { basket, setItem, checkout, idem, busy, set, stableSet, placed, setPlaced, onOrdered, count };
}

export type ShopBasketState = ReturnType<typeof useShopBasket>;
