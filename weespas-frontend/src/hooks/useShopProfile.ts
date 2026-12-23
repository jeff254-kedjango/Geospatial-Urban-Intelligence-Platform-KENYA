// Shop profile hovercard hooks (§8) — a shop's published business card (and this viewer's follow state).
//
// useShopProfile is LAZY: it only fetches when `enabled` (the card is open) so a feed of N posts
// never fires N profile requests on render — the request goes out the first time a buyer opens a
// shop's hovercard, then is cached per (commerce base, shopId).
import { useQuery } from '@tanstack/react-query';
import { getShopProfile, type CommerceSession, type ShopProfile } from '../api/commerce';

function profileKey(session: CommerceSession | null, shopId: string) {
  return ['commerce', 'shopProfile', session?.commerce_url, shopId] as const;
}

export function useShopProfile(session: CommerceSession | null, shopId: string, enabled: boolean) {
  return useQuery<ShopProfile, Error>({
    queryKey: profileKey(session, shopId),
    queryFn: () => getShopProfile(session!, shopId),
    enabled: !!session && !!shopId && enabled,
    staleTime: 60_000,
    retry: 1,
  });
}

// (Following a shop: hooks/useContactVisibility.ts useSetShopFollow + components/trade/follow/useFollowWithNotice —
// since 2026-12-22 a subscription is made with the confirmed phone-number notice, and is no longer optimistic.)
