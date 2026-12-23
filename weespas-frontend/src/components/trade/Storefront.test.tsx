// Storefront — THE shop page: entry resolution, the hero (advert slides / banner fallback) with the identity
// over it, follow (optimistic + rollback), the branch picker (dropdown, distances, open / closed, map), the hours
// card, the Shop tab (ShopOrdering, mounted only
// once the shop's public hours have answered) and the lazily-read Reviews tab. The buying behaviour itself is
// covered by storefront/ShopOrdering.test.tsx.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../api/commerce')>('../../api/commerce');
  return {
    ...actual,
    getPublicStorefront: vi.fn(),
    getPublicStorefrontByHandle: vi.fn(),
    getShopProfile: vi.fn(),
    getSellerReviews: vi.fn(),
    postShopHeartbeat: vi.fn(),
  };
});
// Following a shop (2026-12-22): the notice, then the subscription made WITH it — api/contactVisibility.ts.
vi.mock('../../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../../api/contactVisibility')>('../../api/contactVisibility');
  return { ...actual, getPhoneNotice: vi.fn(), followShop: vi.fn(), unfollowShop: vi.fn() };
});
// The Leaflet map itself is covered by map/BranchMap (real Leaflet); here it is a marker of what it was given.
vi.mock('../map/BranchMap', () => ({
  default: (p: { focusId: string; currentId: string | null; branches: Array<{ id: string }> }) => (
    <div data-testid="branch-map" data-focus={p.focusId} data-current={p.currentId ?? ''} data-branches={p.branches.map((b) => b.id).join(',')} />
  ),
}));
vi.mock('../../api/shopOperations', async (importOriginal) => {
  const { mockShopOpsApi } = await import('../../test-utils/shopOpsMock');
  return mockShopOpsApi(await importOriginal<typeof import('../../api/shopOperations')>());
});
// M13 / WP-C13 (AC-C13-2): the report request (the dialog itself: moderation/ReviewReportDialog.test.tsx)
vi.mock('../../api/reviewModeration', async () => {
  const actual = await vi.importActual<typeof import('../../api/reviewModeration')>('../../api/reviewModeration');
  return { ...actual, reportReview: vi.fn() };
});
const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() };
vi.mock('../../context/ToastContext', () => ({ useToast: () => ({ toast }) }));

import {
  getPublicStorefront, getPublicStorefrontByHandle, getShopProfile,
  getSellerReviews, postShopHeartbeat,
  type CommerceSession, type PublicStorefront, type ShopProfile,
  type SellerReviewsPage,
} from '../../api/commerce';
import * as ops from '../../api/shopOperations';
import { basket, openingStatus, opsRefusal, page, publicHours, publicItem } from '../../test-utils/shopOpsHarness';
import Storefront from './Storefront';
import { reportReview } from '../../api/reviewModeration';
import { followShop, getPhoneNotice, unfollowShop, type FollowState } from '../../api/contactVisibility';
import { NOTICE, followState } from '../../test-utils/contactVisibilityHarness';

const mockStorefront = vi.mocked(getPublicStorefront);
const mockStorefrontByHandle = vi.mocked(getPublicStorefrontByHandle);
const mockProfile = vi.mocked(getShopProfile);
const mockNotice = vi.mocked(getPhoneNotice);
const mockFollow = vi.mocked(followShop);
const mockUnfollow = vi.mocked(unfollowShop);
const mockReviews = vi.mocked(getSellerReviews);
const mockHours = vi.mocked(ops.getPublicHours);
const mockItems = vi.mocked(ops.listPublicItems);
const mockBasket = vi.mocked(ops.getBasket);

const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

type ShopEntry = PublicStorefront['shops'][number];

function shopEntry(id: string, name: string, lat = -1.29, lng = 36.82): ShopEntry {
  return {
    shop: {
      id, seller_id: 'sel1', name, handle: null,
      property_uuid: null, lat, lng, created_at: '2026-06-29T00:00:00Z',
    },
    listings: [],
  };
}

function storefront(over: Partial<PublicStorefront> = {}): PublicStorefront {
  return {
    seller_id: 'sel1',
    display_name: 'Njeri',
    rating: 4.5,
    review_count: 12,
    shops: [shopEntry('shop1', 'Mama Njeri Groceries')],
    ...over,
  };
}

function profile(over: Partial<ShopProfile> = {}): ShopProfile {
  return {
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries',
    avatar_url: null, banner_url: null, hero_media: [], description: null, contact: null,
    category: 'greengrocer', property_uuid: null,
    follower_count: 4, following: false, rating: 4.5, review_count: 12,
    ...over,
  };
}

function reviewsPage(over: Partial<SellerReviewsPage> = {}): SellerReviewsPage {
  return {
    summary: { average: 4.5, count: 12 },
    items: [
      { id: 'r1', order_id: 'o1', seller_id: 'sel1', listing_id: 'l1',
        reviewer_uuid: 'u1', rating: 5, body: 'Great produce', created_at: '2026-06-28T00:00:00Z',
        verified: true, basis: 'verified_purchase' },
      { id: 'r2', order_id: 'o2', seller_id: 'sel1', listing_id: 'l2',
        reviewer_uuid: 'u2', rating: 4, body: null, created_at: '2026-06-27T00:00:00Z' },
    ],
    next_cursor: null,
    ...over,
  };
}

function renderIt(props: Partial<React.ComponentProps<typeof Storefront>> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <Storefront
          session={SESSION}
          entry={{ sellerId: 'sel1' }}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockStorefront.mockResolvedValue(storefront());
  mockStorefrontByHandle.mockResolvedValue(storefront());
  mockProfile.mockResolvedValue(profile());
  mockReviews.mockResolvedValue(reviewsPage());
  vi.mocked(postShopHeartbeat).mockResolvedValue(undefined as never);
  mockHours.mockImplementation(async (_s, shopId) => publicHours({ shop_id: shopId }));
  mockItems.mockImplementation(async (_s, shopId) => ({ shop_id: shopId, ...page('items', [publicItem({ shop_id: shopId })]) }));
  mockBasket.mockImplementation(async (_s, shopId) => basket([], { shop_id: shopId }));
  vi.mocked(ops.getCatalogueCategories).mockResolvedValue({ categories: [] });
});

describe('Storefront — resolution & entry', () => {
  it('by-sellerId entry: calls getPublicStorefront (not the handle variant)', async () => {
    renderIt({ entry: { sellerId: 'sel1' } });
    await waitFor(() => expect(mockStorefront).toHaveBeenCalledWith(SESSION, 'sel1'));
    expect(mockStorefrontByHandle).not.toHaveBeenCalled();
  });

  it('by-handle entry: calls getPublicStorefrontByHandle with a lowercased handle', async () => {
    renderIt({ entry: { handle: 'Mama-Njeri' } });
    // The hook lowers the key so mixed-case URLs share cache; the query fn receives the same.
    await waitFor(() => expect(mockStorefrontByHandle).toHaveBeenCalledWith(SESSION, 'mama-njeri'));
    expect(mockStorefront).not.toHaveBeenCalled();
  });

  it('renders the loading skeleton before data resolves', () => {
    // A promise that never resolves so we can inspect the pending state.
    mockStorefront.mockReturnValue(new Promise(() => {}));
    renderIt();
    expect(screen.getByTestId('storefront-loading')).toBeInTheDocument();
  });

  it('no session YET (the sign-in is being restored / the Commerce token minted): the skeleton — never the error or the sign-in invitation', () => {
    renderIt({ session: null, sessionPending: true });
    expect(screen.getByTestId('storefront-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('storefront-error')).not.toBeInTheDocument();
    expect(screen.queryByTestId('storefront-signin-gate')).not.toBeInTheDocument();
    expect(mockStorefront).not.toHaveBeenCalled();
  });

  it('no session and none coming (not signed in): the sign-in invitation, not “couldn’t load”', () => {
    renderIt({ session: null, sessionPending: false });
    const gate = screen.getByTestId('storefront-signin-gate');
    expect(within(gate).getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login?next=trade');
    expect(screen.queryByTestId('storefront-error')).not.toBeInTheDocument();
  });

  it('renders an error state when the fetch fails', async () => {
    // useStorefront sets retry: 1 (hook-level, wins over the client default), so a persistent
    // failure needs both attempts to reject before React Query surfaces `isError`.
    mockStorefront.mockRejectedValue(new Error('boom'));
    renderIt();
    await waitFor(
      () => expect(screen.getByTestId('storefront-error')).toBeInTheDocument(),
      { timeout: 3000 },
    );
    expect(mockStorefront).toHaveBeenCalledTimes(2);
  });
});

describe('Storefront — identity header', () => {
  it('shows the shop name, category badge, rating and follower count once profile lands', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries'));
    // Rating aggregate from the storefront DTO.
    expect(screen.getByTestId('storefront-rating').textContent).toMatch(/4\.5.*12 reviews/);
    // Category + followers wait on the lazy profile fetch.
    await waitFor(() => expect(screen.getByTestId('storefront-category')).toHaveTextContent(/greengrocer/i));
    await waitFor(() => expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/));
    // The identity is laid over the hero.
    expect(within(screen.getByTestId('storefront-hero')).getByTestId('storefront-header')).toBeInTheDocument();
  });

  it('shows "No ratings yet" when the seller is unrated', async () => {
    mockStorefront.mockResolvedValue(storefront({ rating: null, review_count: 0 }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-rating')).toHaveTextContent(/No ratings yet/));
  });

  it('one review / one follower: singular labels', async () => {
    mockStorefront.mockResolvedValue(storefront({ rating: 5, review_count: 1 }));
    mockProfile.mockResolvedValue(profile({ follower_count: 1 }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-rating')).toHaveTextContent(/5\.0 · 1 review$/));
    await waitFor(() => expect(screen.getByTestId('storefront-followers')).toHaveTextContent(/^1 follower$/));
  });

  it('the open-now pill is the public hours’ answer', async () => {
    renderIt();
    expect(await screen.findByTestId('storefront-open')).toHaveTextContent('Open now');
  });

  it('the profile description is shown when published', async () => {
    mockProfile.mockResolvedValue(profile({ description: 'Fresh from Kiambu every morning.' }));
    renderIt();
    expect(await screen.findByTestId('storefront-description')).toHaveTextContent('Fresh from Kiambu every morning.');
  });
});

describe('Storefront — hero', () => {
  it('no hero media and no banner: a plain tinted band', async () => {
    renderIt();
    await screen.findByTestId('storefront-category');
    const hero = screen.getByTestId('storefront-hero');
    expect(hero).toHaveClass('st-hero--plain');
    expect(within(hero).queryAllByTestId('storefront-hero-slide')).toHaveLength(0);
  });

  it('no hero media: the banner is the single slide', async () => {
    mockProfile.mockResolvedValue(profile({ banner_url: '/uploads/trade/images/banner.jpg', hero_media: [] }));
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(1));
    const slide = screen.getByTestId('storefront-hero-slide');
    expect(slide).toHaveAttribute('data-kind', 'image');
    expect(slide.querySelector('img')?.getAttribute('src')).toContain('/uploads/trade/images/banner.jpg');
    expect(screen.queryByTestId('storefront-hero-pause')).not.toBeInTheDocument();
  });

  it('an older profile answer without hero_media still falls back to the banner', async () => {
    const old = profile({ banner_url: '/uploads/trade/images/banner.jpg' }) as Partial<ShopProfile>;
    delete old.hero_media;
    mockProfile.mockResolvedValue(old as ShopProfile);
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(1));
    expect(screen.getByTestId('storefront-hero-slide').querySelector('img')?.getAttribute('src')).toContain('banner.jpg');
  });

  it('hero_media slides (an image and a video) replace the banner, in order, with carousel controls', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve());
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    mockProfile.mockResolvedValue(profile({
      banner_url: '/uploads/trade/images/banner.jpg',
      hero_media: [
        { kind: 'image', url: '/uploads/trade/images/mangoes.jpg', alt: 'Mangoes' },
        { kind: 'video', url: '/uploads/trade/videos/stall.mp4', alt: 'The stall' },
      ],
    }));
    renderIt();
    await waitFor(() => expect(screen.getAllByTestId('storefront-hero-slide')).toHaveLength(2));
    const slides = screen.getAllByTestId('storefront-hero-slide');
    expect(slides.map((s) => s.getAttribute('data-kind'))).toEqual(['image', 'video']);
    expect(slides[0]).toHaveAttribute('data-active', 'true');
    expect(slides[1].querySelector('video')?.getAttribute('src')).toContain('/uploads/trade/videos/stall.mp4');
    expect(document.body.innerHTML).not.toContain('banner.jpg');
    expect(screen.getAllByTestId('storefront-hero-dot')).toHaveLength(2);
    expect(screen.getByTestId('storefront-hero-pause')).toBeInTheDocument();
    vi.restoreAllMocks();
  });
});

describe('Storefront — follow toggle', () => {
  it('renders the Follow button once profile loads (with a session)', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Follow/));
    // Not yet "Following".
    expect(screen.getByTestId('storefront-follow').getAttribute('aria-pressed')).toBe('false');
  });

  it('does NOT render the Follow button when there is no session (anonymous view)', async () => {
    renderIt({ session: null });
    // Storefront fetch is gated on session too — without it nothing is asked. Verify no follow button leaked.
    expect(screen.queryByTestId('storefront-follow')).toBeNull();
    expect(mockStorefront).not.toHaveBeenCalled();
    expect(mockHours).not.toHaveBeenCalled();
  });

  // Owner direction of 2026-12-22 (until then: "optimistically flips to Following + bumps count before the server
  // responds" and "rolls back the optimistic flip on server error"). Subscribing lets the shop see the subscriber's
  // phone number, so: Follow opens the notice; nothing is sent, and nothing flips, until it is confirmed AND the
  // server recorded the subscription.
  it('Follow opens the phone-number notice; the button and the count change only after the server answered', async () => {
    mockNotice.mockResolvedValue(NOTICE);
    let resolveFollow!: (v: FollowState) => void;
    mockFollow.mockReturnValue(new Promise((r) => { resolveFollow = r; }));

    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toBeInTheDocument());
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);
    expect(screen.queryByTestId('storefront-phone-visibility')).toBeNull();

    fireEvent.click(screen.getByTestId('storefront-follow'));
    const dialog = await screen.findByTestId('phone-notice-dialog');
    expect(dialog).toHaveAccessibleName('This shop will see your phone number');
    expect(await screen.findByTestId('phone-notice-body')).toHaveTextContent('can see your full phone number');
    expect(mockFollow).not.toHaveBeenCalled();
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/^Follow$/);

    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    await waitFor(() => expect(mockFollow).toHaveBeenCalledWith(SESSION, 'shop1', '2026-12-22', undefined));
    // while the request is in flight: NOT optimistic — still "Follow", still 4
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/^Follow$/);
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);
    expect(screen.getByTestId('phone-notice-confirm')).toBeDisabled();

    resolveFollow(followState({ follower_count: 6 }));
    await waitFor(() => expect(screen.getByTestId('storefront-followers').textContent).toMatch(/6 followers/));
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Following/);
    expect(screen.queryByTestId('phone-notice-dialog')).toBeNull();
    const hint = screen.getByTestId('storefront-phone-visibility');
    expect(hint).toHaveTextContent('This shop can see your phone number.');
    expect(within(hint).getByRole('link', { name: 'Who can see my number' })).toHaveAttribute('href', '/account/phone-visibility');
  });

  it('cancelling the notice subscribes to nothing', async () => {
    mockNotice.mockResolvedValue(NOTICE);
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-follow'));
    await screen.findByTestId('phone-notice-body');
    fireEvent.keyDown(screen.getByTestId('phone-notice-dialog'), { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('phone-notice-dialog')).toBeNull());
    expect(mockFollow).not.toHaveBeenCalled();
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/^Follow$/);
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);
  });

  it('a server refusal leaves Follow as it was and says so in the notice', async () => {
    mockNotice.mockResolvedValue(NOTICE);
    mockFollow.mockRejectedValue(new Error('nope'));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-follow'));
    await screen.findByTestId('phone-notice-body');
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    expect(await screen.findByTestId('phone-notice-error')).toHaveTextContent('Nothing was changed');
    expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/^Follow$/);
    expect(screen.getByTestId('storefront-followers').textContent).toMatch(/4 followers/);
  });

  it('Following → the button unsubscribes at once (no dialog), and the phone line goes', async () => {
    mockProfile.mockResolvedValue(profile({ following: true, follower_count: 5, phone_visibility: 'visible' }));
    mockUnfollow.mockResolvedValue(followState({ following: false, follower_count: 4, phone_visibility: null }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/Following/));
    expect(screen.getByTestId('storefront-phone-visibility')).toHaveAttribute('data-state', 'visible');
    fireEvent.click(screen.getByTestId('storefront-follow'));
    await waitFor(() => expect(mockUnfollow).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.queryByTestId('phone-notice-dialog')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('storefront-follow')).toHaveTextContent(/^Follow$/));
    expect(screen.queryByTestId('storefront-phone-visibility')).toBeNull();
  });

  it('a subscription that predates the rule says the shop cannot see the number yet', async () => {
    mockProfile.mockResolvedValue(profile({ following: true, phone_visibility: 'needs-notice' }));
    renderIt();
    const hint = await screen.findByTestId('storefront-phone-visibility');
    expect(hint).toHaveAttribute('data-state', 'needs-notice');
    expect(hint).toHaveTextContent('cannot see your phone number');
  });
});

describe('Storefront — the Shop tab', () => {
  it('the shop’s items and basket are not asked for until its public hours have answered', async () => {
    mockHours.mockReturnValue(new Promise(() => undefined));
    renderIt();
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    // Round 5: the tabs and the catalogue are laid out only once the hours (and the profile) have answered, so nothing
    // below the Visit card moves when they arrive; until then a status says the shop is loading. (This test used to
    // find the "Loading the shop…" text inside an already rendered tab panel.)
    expect(screen.getByTestId('storefront-settling')).toHaveTextContent('Loading the shop…');
    expect(screen.queryByRole('tabpanel')).not.toBeInTheDocument();
    expect(screen.queryByTestId('shop-ordering')).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it('no layout shift (round 5): About + Visit appear together once the profile answers; the tabs once the profile and the hours have', async () => {
    let answerProfile: (p: ShopProfile) => void = () => undefined;
    mockProfile.mockReturnValue(new Promise<ShopProfile>((r) => { answerProfile = r; }));
    renderIt();
    expect(await screen.findByTestId('storefront-about-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('storefront-location')).not.toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    // the Follow button's place is held while the profile (follow state) is on its way
    expect(screen.getByTestId('storefront-follow-reserve')).toHaveAttribute('aria-hidden', 'true');
    await act(async () => { answerProfile(profile({ description: 'Fresh every morning.' })); });
    expect(await screen.findByTestId('storefront-description')).toBeInTheDocument();
    expect(screen.getByTestId('storefront-location')).toBeInTheDocument();
    expect(await screen.findByRole('tablist')).toBeInTheDocument();
    expect(screen.queryByTestId('storefront-about-loading')).not.toBeInTheDocument();
    expect(screen.queryByTestId('storefront-follow-reserve')).not.toBeInTheDocument();
  });

  it('no layout shift (round 5): the wrapping category chips and the grid wait for the category NAMES (not slugs first, names later)', async () => {
    let answerCategories: (v: { categories: ops.ProductCategory[] }) => void = () => undefined;
    vi.mocked(ops.getCatalogueCategories).mockReturnValue(new Promise((r) => { answerCategories = r as typeof answerCategories; }) as never);
    mockItems.mockImplementation(async (_s, shopId) => ({ shop_id: shopId, ...page('items', [publicItem({ shop_id: shopId, product_category: 'fresh-produce' })]) }));
    renderIt();
    await screen.findByTestId('shop-ordering');
    await waitFor(() => expect(mockItems).toHaveBeenCalled());
    expect(screen.queryByTestId('shop-categories')).not.toBeInTheDocument();
    expect(screen.queryByTestId('shop-item')).not.toBeInTheDocument();
    expect(screen.getByTestId('shop-items')).toHaveTextContent('Loading the items…');
    await act(async () => { answerCategories({ categories: [{ slug: 'fresh-produce', name: 'Fresh produce', kind: 'product' }] }); });
    expect(await screen.findByTestId('shop-item')).toBeInTheDocument();
    expect(screen.getByTestId('shop-categories')).toHaveTextContent('Fresh produce');
    expect(screen.getByTestId('shop-categories')).not.toHaveTextContent('fresh-produce');
  });

  it('then: the shop’s facts, its items and the “Your order” panel of THAT shop', async () => {
    renderIt();
    expect(await screen.findByTestId('shop-ordering')).toBeInTheDocument();
    expect(screen.getByTestId('shop-hours')).toBeInTheDocument();
    expect(await screen.findByTestId('shop-item')).toHaveTextContent('T-shirt');
    expect(await screen.findByTestId('basket-empty')).toBeInTheDocument();
    expect(mockItems).toHaveBeenCalledWith(SESSION, 'shop1', { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop1');
    expect(screen.getByTestId('storefront-tab-shop')).toHaveAttribute('aria-selected', 'true');
  });

  it('an unknown shop (404 not-found on the hours): the refusal in place — neither the items nor a basket are asked for', async () => {
    mockHours.mockRejectedValue(opsRefusal(404, 'not-found'));
    renderIt();
    const alert = await screen.findByTestId('ops-refusal');
    expect(alert).toHaveAttribute('data-code', 'not-found');
    expect(alert).toHaveTextContent('This shop’s items cannot be shown.');
    expect(alert).toHaveTextContent('Nothing to show here.');
    expect(screen.queryByTestId('shop-hours')).not.toBeInTheDocument();
    expect(screen.queryByTestId('shop-items')).not.toBeInTheDocument();
    expect(screen.queryByTestId('basket')).not.toBeInTheDocument();
    expect(mockItems).not.toHaveBeenCalled();
    expect(mockBasket).not.toHaveBeenCalled();
  });

  it('a business with no shop open to customers says so, and asks for nothing of a shop', async () => {
    mockStorefront.mockResolvedValue(storefront({ shops: [] }));
    renderIt();
    expect(await screen.findByTestId('storefront-catalogue-empty')).toHaveTextContent('This business has no shop open to customers.');
    expect(screen.getByTestId('storefront-name')).toHaveTextContent('Njeri');
    expect(mockProfile).not.toHaveBeenCalled();
    expect(mockHours).not.toHaveBeenCalled();
    expect(mockItems).not.toHaveBeenCalled();
  });

  it('§8.4: no likes, comments or shares on the storefront', async () => {
    renderIt();
    await screen.findByTestId('shop-item');
    expect(screen.queryByRole('button', { name: /like|comment|share/i })).toBeNull();
  });
});

describe('Storefront — branches (the branch picker)', () => {
  // CBD and Westlands, ≈ 2.2 km apart
  const twoShops = () => storefront({ shops: [shopEntry('shop1', 'Mama Njeri Groceries', -1.2864, 36.8172), shopEntry('shop2', 'Mama Njeri Westlands', -1.2676, 36.8108)] });
  const names = (panel: HTMLElement) => within(panel).getAllByTestId('storefront-branch').map((c) => within(c).getByTestId('branch-name').textContent);
  const pressed = (panel: HTMLElement) => within(panel).getAllByTestId('branch-choose').map((b) => b.getAttribute('aria-pressed'));

  /** The browser already allows location, and the viewer stands in Westlands. */
  function grantLocation(lat = -1.2680, lng = 36.8110) {
    const query = vi.fn().mockResolvedValue({ state: 'granted' });
    const getCurrentPosition = vi.fn((ok: PositionCallback) => ok({ coords: { latitude: lat, longitude: lng } } as GeolocationPosition));
    Object.defineProperty(navigator, 'permissions', { value: { query }, configurable: true });
    Object.defineProperty(navigator, 'geolocation', { value: { getCurrentPosition }, configurable: true });
    return { query, getCurrentPosition };
  }
  afterEach(() => {
    Object.defineProperty(navigator, 'permissions', { value: undefined, configurable: true });
    Object.defineProperty(navigator, 'geolocation', { value: undefined, configurable: true });
  });

  it('one shop: no dropdown — the shop’s location with “View on map”', async () => {
    renderIt();
    await screen.findByTestId('shop-ordering');
    expect(screen.queryByTestId('storefront-branches')).not.toBeInTheDocument();
    const location = screen.getByTestId('storefront-location');
    expect(location).toHaveTextContent('Mama Njeri Groceries');
    expect(within(location).getByTestId('branch-view-map')).toBeInTheDocument();
  });

  it('several shops: a closed dropdown names the branch being shopped; opened, it lists every branch with its own open / closed; a choice asks the page to change branch', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    mockHours.mockImplementation(async (_s, shopId) => publicHours({
      shop_id: shopId,
      status: shopId === 'shop2' ? openingStatus({ state: 'closed', open_now: false, next_change_local: '2026-12-08T08:00:00+03:00' }) : openingStatus(),
    }));
    const onBranchChange = vi.fn();
    renderIt({ onBranchChange });
    const trigger = await screen.findByTestId('branch-picker');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(within(trigger).getByTestId('branch-current')).toHaveTextContent('Mama Njeri Groceries');
    const panel = screen.getByTestId('storefront-branches');
    expect(panel).not.toHaveAttribute('data-open');
    // one hours read for the visit: the other branch is not asked until the person shows interest
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'shop2');

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(panel).toHaveAttribute('data-open', 'true');
    expect(names(panel)).toEqual(['Mama Njeri Groceries', 'Mama Njeri Westlands']);
    expect(pressed(panel)).toEqual(['true', 'false']);
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop2'));
    const cards = within(panel).getAllByTestId('storefront-branch');
    await waitFor(() => expect(within(cards[1]).getByTestId('branch-status')).toHaveAttribute('data-state', 'closed'));
    expect(within(cards[1]).getByTestId('branch-status')).toHaveTextContent('Closed · opens tomorrow 08:00');
    expect(within(cards[0]).getByTestId('branch-status')).toHaveTextContent('Open · closes 18:00');
    expect(within(cards[1]).getByRole('button', { name: 'View Mama Njeri Westlands on the map' })).toBeInTheDocument();

    fireEvent.click(within(cards[1]).getByTestId('branch-choose'));
    expect(onBranchChange).toHaveBeenCalledWith('shop2');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();
  });

  // Round 5 (2026-12-20): the list is a disclosure IN the Visit card (normal flow), not an overlay. Escape and the
  // trigger close it; a press elsewhere deliberately does not (it would collapse the list under a pointer that is on
  // its way to something below it and move that target). Previously this test asserted the outside press closed it.
  it('Escape and the trigger close the list; a press elsewhere leaves it open (it is part of the page)', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    renderIt();
    const trigger = await screen.findByTestId('branch-picker');
    fireEvent.click(trigger);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    fireEvent.mouseDown(document.body);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('the list is in the flow of the Visit card: hidden (out of the flow) when closed, no raised ancestor, a short close motion then gone', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    const { container } = renderIt();
    const trigger = await screen.findByTestId('branch-picker');
    const panel = screen.getByTestId('storefront-branches');
    expect(panel).toHaveAttribute('hidden');
    expect(panel.closest('.st-visit')).not.toBeNull();
    fireEvent.click(trigger);
    expect(panel).not.toHaveAttribute('hidden');
    expect(panel).toHaveAttribute('data-open', 'true');
    // nothing raises the About block (the former z-index work-around) — open or closed
    expect(container.querySelector('.st-about--raised')).toBeNull();
    expect(container.querySelector('.st-about')?.getAttribute('style')).toBeNull();
    fireEvent.keyDown(document, { key: 'Escape' });
    // closing: still in the flow for its fade-out, then hidden
    expect(panel).toHaveAttribute('data-closing', 'true');
    expect(panel).not.toHaveAttribute('hidden');
    await waitFor(() => expect(panel).toHaveAttribute('hidden'));
    expect(panel).not.toHaveAttribute('data-closing');
  });

  it('reduced motion: the list closes at once (no closing phase)', async () => {
    const original = window.matchMedia;
    window.matchMedia = ((q: string) => ({ matches: q.includes('reduce'), media: q, addEventListener: () => undefined, removeEventListener: () => undefined, addListener: () => undefined, removeListener: () => undefined })) as unknown as typeof window.matchMedia;
    try {
      mockStorefront.mockResolvedValue(twoShops());
      renderIt();
      const trigger = await screen.findByTestId('branch-picker');
      fireEvent.click(trigger);
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(screen.getByTestId('storefront-branches')).toHaveAttribute('hidden');
    } finally {
      window.matchMedia = original;
    }
  });

  it('failing hours (500) with several branches: each branch asked at most twice (one retry), the picker does not re-ask a failed one, and the Visit card says so with “Try again”', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    mockHours.mockRejectedValue(opsRefusal(500, 'unavailable'));
    renderIt();
    const err = await screen.findByTestId('shop-hours-error', {}, { timeout: 5000 });
    expect(err).toHaveAttribute('role', 'alert');
    expect(err).toHaveTextContent('The opening hours could not be loaded.');
    const trigger = screen.getByTestId('branch-picker');
    fireEvent.pointerEnter(trigger);
    fireEvent.click(trigger);
    await act(async () => { await new Promise((r) => setTimeout(r, 2500)); });
    const per = (id: string) => mockHours.mock.calls.filter((c) => c[1] === id).length;
    expect(per('shop1')).toBe(2);
    expect(per('shop2')).toBeLessThanOrEqual(2);
    const before = mockHours.mock.calls.length;
    mockHours.mockImplementation(async (_s, shopId) => publicHours({ shop_id: shopId }));
    fireEvent.click(within(err).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByTestId('shop-hours')).toBeInTheDocument();
    expect(mockHours.mock.calls.length - before).toBe(1);
  }, 15000);

  it('failing hours with an ANSWER (404 / 401-refused): asked once, no retry', async () => {
    mockHours.mockRejectedValue(opsRefusal(404, 'not_found'));
    renderIt();
    await screen.findByTestId('shop-hours-error');
    await act(async () => { await new Promise((r) => setTimeout(r, 1500)); });
    expect(mockHours).toHaveBeenCalledTimes(1);
  });

  it('with location allowed: each branch says how far it is from the viewer, nearest first and flagged', async () => {
    const geo = grantLocation();
    mockStorefront.mockResolvedValue(twoShops());
    renderIt();
    fireEvent.click(await screen.findByTestId('branch-picker'));
    const panel = screen.getByTestId('storefront-branches');
    await waitFor(() => expect(names(panel)).toEqual(['Mama Njeri Westlands', 'Mama Njeri Groceries']));
    const cards = within(panel).getAllByTestId('storefront-branch');
    expect(within(cards[0]).getByTestId('branch-distance')).toHaveTextContent('50 m away');
    expect(within(cards[0]).getByText('Nearest')).toBeInTheDocument();
    expect(within(cards[1]).getByTestId('branch-distance')).toHaveTextContent('2.2 km away');
    expect(geo.getCurrentPosition).toHaveBeenCalled();
    // the shop being shopped stays the page's choice, whatever the order
    expect(within(cards[1]).getByTestId('branch-choose')).toHaveAttribute('aria-pressed', 'true');
  });

  it('location not granted yet: opening the dropdown asks the browser for it, and the distances follow', async () => {
    const getCurrentPosition = vi.fn((ok: PositionCallback) => ok({ coords: { latitude: -1.2680, longitude: 36.8110 } } as GeolocationPosition));
    Object.defineProperty(navigator, 'permissions', { value: { query: vi.fn().mockResolvedValue({ state: 'prompt' }) }, configurable: true });
    Object.defineProperty(navigator, 'geolocation', { value: { getCurrentPosition }, configurable: true });
    mockStorefront.mockResolvedValue(twoShops());
    renderIt();
    await screen.findByTestId('shop-ordering');
    const before = getCurrentPosition.mock.calls.length;          // the shop heartbeat asks once on its own (useShopHeartbeat)
    const panel = screen.getByTestId('storefront-branches');
    expect(within(panel).queryAllByTestId('branch-distance')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('branch-picker'));
    await waitFor(() => expect(getCurrentPosition.mock.calls.length).toBe(before + 1));
    await waitFor(() => expect(within(panel).getAllByTestId('branch-distance')).toHaveLength(2));
  });

  it('“View on map”: a map dialog of every branch, focused on the one pressed, with directions and “Shop at this branch”', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    const onBranchChange = vi.fn();
    renderIt({ onBranchChange });
    fireEvent.click(await screen.findByTestId('branch-picker'));
    const cards = within(screen.getByTestId('storefront-branches')).getAllByTestId('storefront-branch');
    const opener = within(cards[1]).getByTestId('branch-view-map');
    opener.focus();
    fireEvent.click(opener);
    const dialog = await screen.findByRole('dialog', { name: 'Branches on the map' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(within(dialog).getByRole('button', { name: 'Close map' })).toHaveFocus();
    const map = await within(dialog).findByTestId('branch-map');
    expect(map).toHaveAttribute('data-focus', 'shop2');
    expect(map).toHaveAttribute('data-current', 'shop1');
    expect(map).toHaveAttribute('data-branches', 'shop1,shop2');
    const card = within(dialog).getByTestId('branch-map-card');
    expect(card).toHaveTextContent('Mama Njeri Westlands');
    expect(within(card).getByTestId('branch-directions')).toHaveAttribute('href', 'https://www.google.com/maps/dir/?api=1&destination=-1.2676,36.8108');
    expect(within(card).getByTestId('branch-directions')).toHaveAttribute('rel', 'noopener noreferrer');
    // another branch can be focused from the list
    fireEvent.click(within(dialog).getAllByTestId('branch-map-focus')[0]);
    expect(within(dialog).getByTestId('branch-map')).toHaveAttribute('data-focus', 'shop1');
    expect(within(dialog).queryByTestId('branch-map-choose')).not.toBeInTheDocument();   // already shopping there
    fireEvent.click(within(dialog).getAllByTestId('branch-map-focus')[1]);
    fireEvent.click(within(dialog).getByTestId('branch-map-choose'));
    expect(onBranchChange).toHaveBeenCalledWith('shop2');
    expect(screen.queryByRole('dialog', { name: 'Branches on the map' })).not.toBeInTheDocument();
  });

  it('the map dialog closes on Escape and gives focus back', async () => {
    renderIt();
    const location = await screen.findByTestId('storefront-location');
    const opener = within(location).getByTestId('branch-view-map');
    opener.focus();
    fireEvent.click(opener);
    expect(await screen.findByRole('dialog', { name: 'On the map' })).toBeInTheDocument();
    expect(document.body.style.overflow).toBe('hidden');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect(document.body.style.overflow).toBe('');
  });

  it('branchId selects that shop: its name, its profile, its hours, its items and basket', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    renderIt({ branchId: 'shop2' });
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Westlands'));
    // (round 5: the Visit card appears once the profile has answered)
    expect(await screen.findByTestId('branch-current')).toHaveTextContent('Mama Njeri Westlands');
    expect(pressed(screen.getByTestId('storefront-branches'))).toEqual(['false', 'true']);
    await screen.findByTestId('shop-item');
    expect(mockProfile).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockItems).toHaveBeenCalledWith(SESSION, 'shop2', { category: undefined, limit: 50, cursor: undefined });
    expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop2');
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'shop1');
    expect(mockBasket).not.toHaveBeenCalledWith(SESSION, 'shop1');
  });

  it('the default branch is stable: the OLDEST shop, whatever order the service lists them in (round 5)', async () => {
    const older = { ...shopEntry('shopZ', 'Mama Njeri Old Town'), shop: { ...shopEntry('shopZ', 'Mama Njeri Old Town').shop, created_at: '2026-01-01T00:00:00Z' } };
    mockStorefront.mockResolvedValue(storefront({ shops: [shopEntry('shop1', 'Mama Njeri Groceries'), older] }));
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Old Town'));
    expect(await screen.findByTestId('branch-current')).toHaveTextContent('Mama Njeri Old Town');
  });

  it('an unknown branchId falls back to the first shop', async () => {
    mockStorefront.mockResolvedValue(twoShops());
    mockProfile.mockImplementation(async (_s, id) => {
      if (id === 'no-such-shop') throw new Error('404 Shop not found');
      return profile({ shop_id: id });
    });
    renderIt({ branchId: 'no-such-shop' });
    // The unknown shop's profile is asked once more (useShopProfile retries once) before the page falls back.
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries'), { timeout: 5000 });
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(pressed(screen.getByTestId('storefront-branches'))).toEqual(['true', 'false']);
  });
});

describe('Storefront — a branch the storefront answer does not list (nothing on sale yet)', () => {
  it("this seller's shop with an empty catalogue is still the page's shop: its hours, items and basket", async () => {
    mockStorefront.mockResolvedValue(storefront());                       // lists shop1 only
    mockProfile.mockImplementation(async (_s, id) => profile({ shop_id: id, seller_id: 'sel1', name: id === 'shop9' ? 'Mama Njeri Kilimani' : 'Mama Njeri Groceries' }));
    renderIt({ branchId: 'shop9' });
    await waitFor(() => expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Kilimani'));
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop9'));
    await waitFor(() => expect(mockBasket).toHaveBeenCalledWith(SESSION, 'shop9'));
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'shop1');
  });

  it("another seller's shop named in ?branch= is never shown under this storefront: the first shop is", async () => {
    mockStorefront.mockResolvedValue(storefront());
    mockProfile.mockImplementation(async (_s, id) => profile({ shop_id: id, seller_id: id === 'foreign' ? 'someone-else' : 'sel1', name: id === 'foreign' ? 'Not This Seller' : 'Mama Njeri Groceries' }));
    renderIt({ branchId: 'foreign' });
    await waitFor(() => expect(mockHours).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.getByTestId('storefront-name')).toHaveTextContent('Mama Njeri Groceries');
    expect(mockHours).not.toHaveBeenCalledWith(SESSION, 'foreign');
    expect(mockBasket).not.toHaveBeenCalledWith(SESSION, 'foreign');
    expect(document.body.textContent).not.toContain('Not This Seller');
  });
});

describe('Storefront — reviews tab', () => {
  it('does NOT fetch reviews until the buyer switches to the reviews tab', async () => {
    renderIt();
    await screen.findByTestId('shop-item');
    expect(mockReviews).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(mockReviews).toHaveBeenCalledTimes(1));
    expect(mockReviews.mock.calls[0][1]).toBe('sel1'); // keyed by seller_id, not shop_id
    expect(screen.getByTestId('storefront-tab-reviews')).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByTestId('shop-ordering')).not.toBeInTheDocument();
  });

  it('the Reviews tab carries the review count', async () => {
    renderIt();
    expect(await screen.findByTestId('storefront-tab-reviews')).toHaveTextContent(/^Reviews12$/);
  });

  it('renders review rows with stars + body', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews')).toBeInTheDocument());
    const rows = screen.getAllByTestId('storefront-review');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toMatch(/Great produce/);
    // Star row is filled to the rating; screen-reader label carries the numeric.
    expect(rows[0].querySelector('.st-review__stars')?.getAttribute('aria-label')).toMatch(/5 out of 5/);
    // Second review has no body — rendered as stars-only.
    expect(rows[1].querySelector('.st-review__stars')?.getAttribute('aria-label')).toMatch(/4 out of 5/);
    expect(rows[1].querySelector('.st-review__body')).toBeNull();
  });

  it('AC-C13-1: every review row says whether it is a verified purchase — never silently', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews')).toBeInTheDocument());
    const basis = screen.getAllByTestId('review-basis');
    expect(basis).toHaveLength(2);
    expect(basis[0]).toHaveTextContent('Verified purchase');
    expect(basis[0]).toHaveClass('st-review__basis--verified');
    // a review the API does not mark verified (the second fixture carries no flag) is labelled as NOT verified
    expect(basis[1]).toHaveTextContent('Not a verified purchase');
    expect(basis[1]).not.toHaveClass('st-review__basis--verified');
  });

  it('shows the empty state when the seller has no reviews', async () => {
    mockReviews.mockResolvedValue({
      summary: { average: null, count: 0 }, items: [], next_cursor: null,
    });
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews-empty')).toBeInTheDocument());
  });
});

describe('Storefront — page-only', () => {
  // The Storefront always renders as a page, and there is no in-component close button — navigation is
  // handled by the parent (ShopPage's breadcrumb back to /trade, or the browser back button).
  it('does NOT render an in-component close button', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront')).toBeInTheDocument());
    expect(screen.queryByLabelText('Close')).toBeNull();
  });
});

describe('Storefront — review moderation (AC-C13-2)', () => {
  async function openReviews() {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront-tab-reviews')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('storefront-tab-reviews'));
    await waitFor(() => expect(screen.getByTestId('storefront-reviews')).toBeInTheDocument());
  }

  it('a reported review stays in the list, marked "Under review" — nothing is hidden by a report', async () => {
    mockReviews.mockResolvedValue(reviewsPage({
      items: [{ ...reviewsPage().items[0], under_review: true }, reviewsPage().items[1]],
    }));
    await openReviews();
    const rows = screen.getAllByTestId('storefront-review');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTestId('review-under-review')).toHaveTextContent('Under review');
    expect(within(rows[1]).queryByTestId('review-under-review')).toBeNull();
  });

  it('Report opens the dialog; sending it reports THAT review and refreshes the list', async () => {
    vi.mocked(reportReview).mockResolvedValue({
      id: 'rep1', review_id: 'r2', case_id: 'c1', reason: 'spam', created_at: '2026-12-21T00:00:00Z',
      review_state: 'under_review',
    });
    await openReviews();
    const rows = screen.getAllByTestId('storefront-review');
    fireEvent.click(within(rows[1]).getByTestId('review-report'));
    const dialog = await screen.findByTestId('review-report-dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    fireEvent.click(within(dialog).getByTestId('review-report-reason-spam'));
    fireEvent.change(within(dialog).getByTestId('review-report-note'), { target: { value: 'An advert' } });
    fireEvent.click(within(dialog).getByTestId('review-report-submit'));
    await waitFor(() => expect(reportReview).toHaveBeenCalledWith(SESSION, 'r2', 'spam', 'An advert'));
    expect(await screen.findByTestId('review-report-done')).toBeInTheDocument();
    await waitFor(() => expect(mockReviews.mock.calls.length).toBeGreaterThanOrEqual(2));    // the list re-read
  });

  it('no Report button without a Commerce session', async () => {
    renderIt();
    await waitFor(() => expect(screen.getByTestId('storefront')).toBeInTheDocument());
    expect(screen.queryByTestId('review-report')).toBeNull();
  });
});
