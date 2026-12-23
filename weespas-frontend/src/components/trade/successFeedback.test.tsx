// Success feedback in the trade UI plays ONLY after the server has confirmed the action
// (data-feedback="success" — styles/interactions.css). Each test holds the request in flight and
// checks three moments: while pending (busy, no feedback), after it resolves (feedback), and after
// it fails (never any feedback).
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../api/commerce')>('../../api/commerce');
  return {
    ...actual,
    toggleSave: vi.fn(),
    getPublicStorefront: vi.fn(),
    getPublicStorefrontByHandle: vi.fn(),
    getShopProfile: vi.fn(),
    getSellerReviews: vi.fn(),
  };
});
// Following a shop (2026-12-22): the notice, then the subscription made WITH it — api/contactVisibility.ts.
vi.mock('../../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../../api/contactVisibility')>('../../api/contactVisibility');
  return { ...actual, getPhoneNotice: vi.fn(), followShop: vi.fn(), unfollowShop: vi.fn() };
});

import {
  toggleSave, getPublicStorefront, getShopProfile, getSellerReviews,
  type CommerceSession, type FeedItem,
} from '../../api/commerce';
import ProductCard from './ProductCard';
import Storefront from './Storefront';
import { followShop, getPhoneNotice, type FollowState } from '../../api/contactVisibility';
import { NOTICE, followState } from '../../test-utils/contactVisibilityHarness';

const mockToggleSave = vi.mocked(toggleSave);
const mockStorefront = vi.mocked(getPublicStorefront);
const mockProfile = vi.mocked(getShopProfile);
const mockNotice = vi.mocked(getPhoneNotice);
const mockFollow = vi.mocked(followShop);
const mockReviews = vi.mocked(getSellerReviews);

const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

function held<T>() {
  let resolve: (value: T) => void = () => undefined;
  let reject: (reason: unknown) => void = () => undefined;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const feedItem: FeedItem = {
  id: 'l1', shop_id: 's1', seller_id: 'sel1', shop_name: 'Mama Njeri', shop_avatar_url: null, shop_category: null, property_uuid: null,
  title: 'Sukuma 1 bunch', description: null, price_cents: 2000, currency: 'KES', media_urls: [],
  distance_m: 320, score: 0.5, save_count: 0, saved_by_me: false, comment_count: 0, is_short_video: false, post_kind: 'product',
  seller_rating: null, seller_review_count: 0,
  is_promoted: false, is_sponsored: false, boost_tier: null,
  created_at: '2026-06-29T10:00:00Z',
};

const withQuery = (ui: React.ReactElement) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<MemoryRouter><QueryClientProvider client={client}>{ui}</QueryClientProvider></MemoryRouter>);
};

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(() => {
  vi.resetAllMocks();
});

// 2026-12-20: QuickBuyCard and FlashSaleCard are gone — their Buy now adds to the shop basket (TradeProductCard,
// tested in TradeProductCard.test.tsx); the success feedback for Buy is the floating cart's arrival and count.

describe('trade Save heart', () => {
  it('pops only once the server confirms the save, and exposes its state', async () => {
    const request = held<{ saved: boolean; save_count: number }>();
    mockToggleSave.mockReturnValue(request.promise as ReturnType<typeof toggleSave>);
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    const button = screen.getByTestId('save-btn');
    expect(button).toHaveAttribute('aria-pressed', 'false');
    expect(button).toHaveAttribute('data-feedback-kind', 'heart');

    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    // In flight: no pop on the gesture, state not flipped.
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button.querySelector('.animate-heart')).toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'false');

    await act(async () => {
      request.resolve({ saved: true, save_count: 1 });
    });
    await waitFor(() => expect(button).toHaveAttribute('data-feedback', 'success'));
    expect(button.querySelector('.animate-heart')).not.toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(button).not.toHaveAttribute('aria-busy');
  });

  it('does not pop when the save fails', async () => {
    const request = held<{ saved: boolean; save_count: number }>();
    mockToggleSave.mockReturnValue(request.promise as ReturnType<typeof toggleSave>);
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    const button = screen.getByTestId('save-btn');
    fireEvent.click(button);
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    await act(async () => {
      request.reject(new Error('offline'));
    });
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'));
    expect(button).not.toHaveAttribute('data-feedback');
    expect(button.querySelector('.animate-heart')).toBeNull();
    expect(button).toHaveAttribute('aria-pressed', 'false');
  });

  it('the share control carries the share motion hook', () => {
    withQuery(<ProductCard item={feedItem} confirmed={false} session={SESSION} onSelect={vi.fn()} />);
    expect(screen.getByTestId('share-btn')).toHaveAttribute('data-icon-motion', 'share');
  });
});

describe('storefront Follow', () => {
  beforeEach(() => {
    mockStorefront.mockResolvedValue({
      seller_id: 'sel1', display_name: 'Njeri', rating: 4.5, review_count: 12,
      shops: [{
        shop: { id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', handle: null, property_uuid: null, lat: -1.29, lng: 36.82, created_at: '2026-06-29T00:00:00Z' },
        listings: [],
      }],
    });
    mockProfile.mockResolvedValue({
      shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', avatar_url: null, banner_url: null, hero_media: [],
      description: null, contact: null, category: 'greengrocer', property_uuid: null,
      follower_count: 4, following: false, rating: 4.5, review_count: 12,
    });
    mockReviews.mockResolvedValue({ summary: { average: 4.5, count: 12 }, items: [], next_cursor: null });
  });

  // 2026-12-22: Follow opens the phone-number notice; the subscription is sent by its confirmation.
  const confirmNotice = async () => {
    fireEvent.click(await screen.findByTestId('storefront-follow'));
    await screen.findByTestId('phone-notice-body');
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
  };

  it('confirms with feedback only after the follow request resolves', async () => {
    mockNotice.mockResolvedValue(NOTICE);
    const request = held<FollowState>();
    mockFollow.mockReturnValue(request.promise);
    withQuery(<Storefront session={SESSION} entry={{ sellerId: 'sel1' }} />);
    const button = await screen.findByTestId('storefront-follow');
    expect(button).not.toHaveAttribute('data-feedback');

    await confirmNotice();
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    expect(button).not.toHaveAttribute('data-feedback');

    await act(async () => {
      request.resolve(followState());
    });
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveAttribute('data-feedback', 'success'));
    expect(screen.getByTestId('storefront-follow')).toHaveAttribute('aria-pressed', 'true');
  });

  it('gives no feedback when the follow request fails', async () => {
    mockNotice.mockResolvedValue(NOTICE);
    const request = held<FollowState>();
    mockFollow.mockReturnValue(request.promise);
    withQuery(<Storefront session={SESSION} entry={{ sellerId: 'sel1' }} />);
    const button = await screen.findByTestId('storefront-follow');
    await confirmNotice();
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'));
    await act(async () => {
      request.reject(new Error('offline'));
    });
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).not.toHaveAttribute('aria-busy'));
    expect(screen.getByTestId('storefront-follow')).not.toHaveAttribute('data-feedback');
    expect(screen.getByTestId('storefront-follow')).toHaveAttribute('aria-pressed', 'false');
  });
});
