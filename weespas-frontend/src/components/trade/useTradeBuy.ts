// useTradeBuy — "Buy" on the trade page's product surfaces (2026-12-20): add the item to its SHOP's basket (M9),
// change the quantity once it is there, and say plainly when the shop refuses (e.g. the caller owns the business).
// The callbacks are stable for the life of the surface, so the memoised cards do not re-render on every change.
// 2026-12-21: the baskets read waits until the page is idle and the shop-operations client loads on first use
// (basket/tradeBasket.ts) — nothing of it is on the trade page's first-paint path.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useToast } from '../../context/ToastContext';
import { useAfterIdle } from '../../hooks/useAfterIdle';
import { useTradeBasket } from './basket/tradeBasket';
import type { CommerceSession } from '../../api/commerce';
import type { TradeProduct } from './tradeProduct';

export function useTradeBuy(session: CommerceSession | null) {
  const { toast } = useToast();
  const idle = useAfterIdle();
  // The baskets read starts when the page is idle — or at the first Buy, whichever comes first.
  const [touched, setTouched] = useState(false);
  const basket = useTradeBasket(session, idle || touched);
  const latest = useRef(basket);
  useEffect(() => { latest.current = basket; });

  const fail = useCallback((error: unknown) => {
    void import('./ops/opsText').then(({ opsRefusalMessage }) => {
      toast.error(`Not added to your basket. ${opsRefusalMessage(error)}`);
    });
  }, [toast]);
  const onBuy = useCallback((p: TradeProduct) => {
    setTouched(true);
    latest.current.add(p.shopId, p.id)
      .then(() => toast.success(`${p.title} is in your basket.`))
      .catch(fail);
  }, [fail, toast]);
  const onSetQuantity = useCallback((p: TradeProduct, quantity: number) => {
    latest.current.set(p.shopId, p.id, quantity).catch(fail);
  }, [fail]);

  return { quantities: basket.quantities, pendingId: basket.pendingListingId, onBuy, onSetQuantity };
}
