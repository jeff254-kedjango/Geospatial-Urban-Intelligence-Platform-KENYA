// Contact visibility hooks (Owner direction of 2026-12-22) — see api/contactVisibility.ts.
//
// CACHING. Who can see a phone number changes the moment a person unsubscribes or blocks, so:
//   * the shop's subscribers list (it carries phone numbers) is never kept: gcTime 0, staleTime 0, refetched on
//     mount / focus / reconnect and every 20 s while the screen is open — a withdrawn number leaves the screen on
//     the next poll without a reload, and is not left behind in the query cache when the screen closes;
//   * the person's own list is refetched after every follow / unfollow / block here.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../context/AuthContext';
import {
  blockShop, followShop, getBlockedShops, getMyPhoneVisibility, getPhoneNotice, getShopSubscribers, unblockShop,
  unfollowShop,
  type BlockedShop, type FollowState, type MyPhoneVisibility, type PhoneNotice, type SubscribersPage,
} from '../api/contactVisibility';
import type { CommerceSession, ShopProfile } from '../api/commerce';

export const SUBSCRIBERS_POLL_MS = 20_000;

const profileKey = (session: CommerceSession | null, shopId: string) =>
  ['commerce', 'shopProfile', session?.commerce_url, shopId] as const;
export const myVisibilityKey = (session: CommerceSession | null) =>
  ['commerce', 'phone-visibility', 'mine', session?.commerce_url] as const;
const subscribersKey = (session: CommerceSession | null, shopId: string) =>
  ['commerce', 'phone-visibility', 'subscribers', session?.commerce_url, shopId] as const;

/** The notice text (versioned by the server). Fetched when a dialog needs it. */
export function usePhoneNotice(session: CommerceSession | null, enabled: boolean) {
  return useQuery<PhoneNotice, Error>({
    queryKey: ['commerce', 'phone-visibility', 'notice', session?.commerce_url],
    queryFn: () => getPhoneNotice(session!),
    enabled: !!session && enabled,
    staleTime: 5 * 60_000,
    retry: 1,
  });
}

export function useMyPhoneVisibility(session: CommerceSession | null, enabled = true) {
  return useQuery<MyPhoneVisibility, Error>({
    queryKey: myVisibilityKey(session),
    queryFn: () => getMyPhoneVisibility(session!),
    enabled: !!session && enabled,
    staleTime: 0,
    retry: 1,
  });
}

/** Subscribe (with the confirmed notice) / unsubscribe. NOT optimistic: the button shows "Following" only after
 *  the server recorded the subscription with its notice. The server's answer is written into the cached profile. */
export function useSetShopFollow(session: CommerceSession | null) {
  const qc = useQueryClient();
  return useMutation<FollowState, Error, { shopId: string; follow: boolean; noticeVersion?: string; source?: 'subscribe' | 'existing' }>({
    mutationFn: ({ shopId, follow, noticeVersion, source }) =>
      follow ? followShop(session!, shopId, noticeVersion ?? '', source) : unfollowShop(session!, shopId),
    onSuccess: (result) => {
      qc.setQueryData<ShopProfile>(profileKey(session, result.shop_id), (prev) =>
        prev ? { ...prev, following: result.following, follower_count: result.follower_count, phone_visibility: result.phone_visibility } : prev);
      void qc.invalidateQueries({ queryKey: myVisibilityKey(session) });
      // a subscription files an inbox notification ("… can now see your phone number"): the bell shows it at once,
      // not at its next minute poll (hooks/useNotifications.ts keys)
      if (result.following) void qc.invalidateQueries({ queryKey: ['notifications'] });
    },
    onError: (_err, { shopId }) => {
      void qc.invalidateQueries({ queryKey: profileKey(session, shopId) });
    },
  });
}

/** Block a shop: Weespas first (the number stops being served at once), then the subscription is removed. */
export function useBlockShop(session: CommerceSession | null) {
  const qc = useQueryClient();
  const { token } = useAuth();
  return useMutation<void, Error, { shopId: string }>({
    mutationFn: async ({ shopId }) => {
      await blockShop(token!, shopId);
      // the block already withdrew the number; removing the subscription is the tidy-up (the server also does it
      // the next time this person's list is read)
      await unfollowShop(session!, shopId).catch(() => undefined);
    },
    onSettled: (_r, _e, { shopId }) => {
      void qc.invalidateQueries({ queryKey: myVisibilityKey(session) });
      void qc.invalidateQueries({ queryKey: profileKey(session, shopId) });
      void qc.invalidateQueries({ queryKey: ['weespas', 'shop-blocks'] });
    },
  });
}

const blockedKey = (userId: string | undefined) => ['weespas', 'shop-blocks', userId ?? 'anon'] as const;

/** The shops the signed-in person blocked. */
export function useBlockedShops(enabled = true) {
  const { token, user } = useAuth();
  return useQuery<BlockedShop[], Error>({
    queryKey: blockedKey(user?.id),
    queryFn: () => getBlockedShops(token!),
    enabled: !!token && enabled,
    staleTime: 0,
    retry: 1,
  });
}

export function useUnblockShop() {
  const qc = useQueryClient();
  const { token, user } = useAuth();
  return useMutation<void, Error, { shopId: string }>({
    mutationFn: ({ shopId }) => unblockShop(token!, shopId),
    onSettled: () => { void qc.invalidateQueries({ queryKey: blockedKey(user?.id) }); },
  });
}

/** The shop's subscribers who share their number — never kept in the cache (see the header). */
export function useShopSubscribers(session: CommerceSession | null, shopId: string, enabled: boolean) {
  return useInfiniteQuery<SubscribersPage, Error>({
    queryKey: subscribersKey(session, shopId),
    queryFn: ({ pageParam }) => getShopSubscribers(session!, shopId, pageParam as string | null),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: !!session && !!shopId && enabled,
    staleTime: 0,
    gcTime: 0,
    refetchInterval: SUBSCRIBERS_POLL_MS,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
    retry: false,
  });
}
