// Fixtures of the contact-visibility tests (Owner direction of 2026-12-22): the notice as Commerce serves it
// (commerce/services/contact_visibility.py NOTICE) and the documents of the routes. Synthetic people only.
import type { FollowState, MyPhoneVisibility, PhoneNotice, SubscribersPage, VisibilityShop } from '../api/contactVisibility';

export const NOTICE: PhoneNotice = {
  version: '2026-12-22',
  title: 'This shop will see your phone number',
  body: [
    'When you subscribe to a shop, the people who run it can see your full phone number, together with your name.',
    'You can withdraw this at any time: unsubscribe from the shop, or block it, and it can no longer see your number.',
    'Shops you only buy from never see your full number — only your name and a partly hidden number on the order.',
  ],
  confirm_label: 'Subscribe and share my number',
  cancel_label: 'Cancel',
  existing: {
    title: 'Shops you follow and your phone number',
    body: [
      'Subscribing to a shop now lets that shop see your full phone number, together with your name.',
      'You followed these shops before this change, so none of them can see your number. Choose for each one: keep following and let it see your number, or unfollow.',
      'You can unsubscribe from a shop or block it at any time to withdraw this.',
    ],
    keep_label: 'Keep following — they can see my number',
    unfollow_label: 'Unfollow',
  },
  manage_path: '/account/phone-visibility',
};

export const followState = (over: Partial<FollowState> = {}): FollowState => ({
  shop_id: 'shop1', following: true, follower_count: 5, phone_visibility: 'visible', ...over,
});

export const visibilityShop = (over: Partial<VisibilityShop> = {}): VisibilityShop => ({
  shop_id: 'shop1', name: 'Mama Njeri Groceries', handle: null, avatar_url: null, development_data: true,
  subscribed_at: '2026-12-20T09:00:00Z', notice_version: '2026-12-22', notice_accepted_at: '2026-12-22T09:00:00Z',
  confirmed_at: '2026-12-22T09:00:01Z', ...over,
});

export const myVisibility = (over: Partial<MyPhoneVisibility> = {}): MyPhoneVisibility => ({
  notice: NOTICE, verified: true, visible: [], pending: [], undecided: [], ...over,
});

export const subscribersPage = (over: Partial<SubscribersPage> = {}): SubscribersPage => ({
  shop_id: 'shop1', next_cursor: null, subscriber_count: 3, sharing_count: 1, source_available: true,
  items: [{ subscription_id: 'sub-1', name: 'Francis Nganga Ojwando', phone: '+254798641357',
    subscribed_at: '2026-12-22T09:00:00Z', notice_accepted_at: '2026-12-22T09:00:00Z' }],
  ...over,
});
