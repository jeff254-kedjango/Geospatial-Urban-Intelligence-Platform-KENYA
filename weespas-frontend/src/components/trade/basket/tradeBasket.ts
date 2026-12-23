// The basket actions of a surface that shows items of MANY shops — the trade page's product cards (2026-12-20,
// slimmed 2026-12-21). The shop-operations client is loaded only when it is used (the first basket read after the
// page is idle, or a press of Buy), so the trade page's first paint carries none of it.
//
// The cache keys are the SAME as hooks/useShopOperations' (OPS_KEY + the Commerce base + the parts): the floating
// cart, the storefront and these cards read and refresh one copy of "my baskets" (tradeBasket.test.ts checks the
// key shape against useShopOperations).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { CommerceSession } from '../../../api/commerce';
import type { BasketOut } from '../../../api/shopOperations';

export const opsKey = (session: CommerceSession | null, ...rest: unknown[]) => ['commerce', 'ops', session?.commerce_url, ...rest] as const;

const loadOps = () => import('../../../api/shopOperations');

function need(session: CommerceSession | null): CommerceSession {
  if (!session) throw new Error('Basket request made before the Commerce session was ready.');
  return session;
}

/** The read of "my baskets" shed by a busy server (503 + Retry-After) is asked again a moment later, up to three
 *  times — the rule of hooks/useShopOperations `opsRetry`, spelled structurally here because this file must not
 *  load the shop-operations client at first paint. Any other failure is not retried. */
export const busyRetry = (failureCount: number, error: Error): boolean =>
  (error as { status?: number }).status === 503 && failureCount < 3;
export const busyRetryDelay = (attempt: number): number =>
  (import.meta.env.MODE === 'test' ? 1 : Math.min(4000, 700 * 2 ** attempt) + Math.floor(Math.random() * 250));

/** Quantity of every item (without variants) already in one of the caller's open baskets, from GET /me/baskets. */
export function quantitiesOf(baskets: readonly BasketOut[] | undefined): Map<string, number> {
  const out = new Map<string, number>();
  for (const b of baskets ?? []) {
    for (const l of b.lines) if (!l.variant_id) out.set(l.listing_id, (out.get(l.listing_id) ?? 0) + l.quantity);
  }
  return out;
}

/** "Add one" and "set the quantity" for an item of any shop; the quantities shown come from the caller's baskets.
 *  `enabled` gates the baskets read (the page passes true once it is idle). "Add one" re-reads the shop basket
 *  first, so the quantity sent always builds on the SERVER's line. */
export function useTradeBasket(session: CommerceSession | null, enabled: boolean) {
  const qc = useQueryClient();
  const baskets = useQuery<{ baskets: BasketOut[] }, Error>({
    queryKey: opsKey(session, 'me', 'baskets'),
    queryFn: async () => (await loadOps()).listMyBaskets(need(session)),
    enabled: !!session && enabled,
    staleTime: 15_000,
    retry: busyRetry,
    retryDelay: busyRetryDelay,
  });
  const mutation = useMutation<BasketOut, Error, { shopId: string; listingId: string; quantity: number | 'add' }>({
    mutationFn: async ({ shopId, listingId, quantity }) => {
      const s = need(session);
      const api = await loadOps();
      let q = quantity;
      if (q === 'add') {
        const current = await api.getBasket(s, shopId);
        const line = current.lines.find((l) => l.listing_id === listingId && !l.variant_id);
        q = (line?.quantity ?? 0) + 1;
      }
      return api.setBasketItem(s, shopId, { listing_id: listingId, variant_id: null, quantity: Math.max(0, q) });
    },
    onSuccess: (answer, { shopId }) => { qc.setQueryData(opsKey(session, 'me', 'basket', shopId), answer); },
    onSettled: (_d, _e, { shopId }) => {
      void qc.invalidateQueries({ queryKey: opsKey(session, 'me', 'basket', shopId) });
      void qc.invalidateQueries({ queryKey: opsKey(session, 'me', 'baskets') });
    },
  });
  return {
    quantities: quantitiesOf(baskets.data?.baskets),
    add: (shopId: string, listingId: string) => mutation.mutateAsync({ shopId, listingId, quantity: 'add' }),
    set: (shopId: string, listingId: string, quantity: number) => mutation.mutateAsync({ shopId, listingId, quantity }),
    pendingListingId: mutation.isPending ? mutation.variables?.listingId ?? null : null,
  };
}
