import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../../api/commerce')>('../../api/commerce');
  return { ...actual, getShopProfile: vi.fn() };
});
// Following a shop (2026-12-22): the notice, then the subscription made WITH it — api/contactVisibility.ts.
vi.mock('../../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../../api/contactVisibility')>('../../api/contactVisibility');
  return { ...actual, getPhoneNotice: vi.fn(), followShop: vi.fn(), unfollowShop: vi.fn() };
});

import { getShopProfile, type CommerceSession, type ShopProfile } from '../../api/commerce';
import { ContactVisibilityError, followShop, getPhoneNotice, unfollowShop } from '../../api/contactVisibility';
import { NOTICE, followState } from '../../test-utils/contactVisibilityHarness';
import ShopHoverCard from './ShopHoverCard';

const mockGetProfile = vi.mocked(getShopProfile);
const mockNotice = vi.mocked(getPhoneNotice);
const mockFollow = vi.mocked(followShop);
const mockUnfollow = vi.mocked(unfollowShop);

const SESSION: CommerceSession = { token: 'tok', commerce_url: 'http://c' };

function profile(over: Partial<ShopProfile> = {}): ShopProfile {
  return {
    shop_id: 'shop1', seller_id: 'sel1', name: 'Mama Njeri Groceries', avatar_url: null, banner_url: null, hero_media: [],
    description: 'Fresh produce daily, picked this morning.', contact: '0712 000 000',
    category: null,
    property_uuid: null, follower_count: 4, following: false, rating: 4.5, review_count: 12,
    ...over,
  };
}

// jsdom defaults to pointer:fine (not coarse) → desktop hover path.
function renderCard(onOpenProfile = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const utils = render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ShopHoverCard session={SESSION} shopId="shop1" onOpenProfile={onOpenProfile}>
          <span>MN</span>
        </ShopHoverCard>
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { ...utils, onOpenProfile };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGetProfile.mockResolvedValue(profile());
  mockNotice.mockResolvedValue(NOTICE);
});

async function openCard() {
  fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
  await waitFor(() => expect(screen.getByTestId('shop-hovercard-notify')).toBeInTheDocument());
}

describe('ShopHoverCard', () => {
  it('does not fetch until opened (no N+1 across the feed)', () => {
    renderCard();
    expect(mockGetProfile).not.toHaveBeenCalled();
    expect(screen.queryByTestId('shop-hovercard')).toBeNull();
  });

  it('opens on hover and shows the published card', async () => {
    renderCard();
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-name').textContent).toBe('Mama Njeri Groceries'));
    expect(screen.getByTestId('shop-hovercard-contact').textContent).toContain('0712 000 000');
    expect(screen.getByTestId('shop-hovercard-desc').textContent).toContain('Fresh produce');
  });

  // Owner direction of 2026-12-22 (until then: "toggles follow via the Notify button" — one click subscribed).
  // Subscribing lets the shop see the subscriber's phone number: Notify opens the notice, and only its confirmation
  // subscribes — with the version of the notice that was on the screen.
  it('Notify opens the phone-number notice; nothing is sent until it is confirmed', async () => {
    mockFollow.mockResolvedValue(followState());
    renderCard();
    await openCard();
    expect(screen.getByTestId('shop-hovercard-notify').textContent).toContain('Notify');
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));

    const dialog = await screen.findByTestId('phone-notice-dialog');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleName('This shop will see your phone number');
    expect(screen.getByTestId('phone-notice-shop')).toHaveTextContent('Mama Njeri Groceries');
    const body = await screen.findByTestId('phone-notice-body');
    expect(body).toHaveTextContent('can see your full phone number');
    expect(body).toHaveTextContent('unsubscribe from the shop, or block it');
    expect(screen.getByTestId('phone-notice-manage')).toHaveAttribute('href', '/account/phone-visibility');
    // focus moved into the dialog — onto Cancel, so Enter never subscribes by accident
    expect(screen.getByTestId('phone-notice-cancel')).toHaveFocus();
    expect(mockFollow).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    await waitFor(() => expect(mockFollow).toHaveBeenCalledWith(SESSION, 'shop1', '2026-12-22', undefined));
    await waitFor(() => expect(screen.queryByTestId('phone-notice-dialog')).toBeNull());
    // The card says "Following" only now — from the server's answer — and what it means for the number.
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-notify').textContent).toContain('Following'));
    expect(screen.getByTestId('shop-hovercard-phone-visibility')).toHaveTextContent('This shop can see your phone number.');
  });

  it('the Confirm button waits for the notice text; a notice that cannot be loaded confirms nothing', async () => {
    let deliver!: (n: typeof NOTICE) => void;
    mockNotice.mockReturnValue(new Promise((r) => { deliver = r; }));
    renderCard();
    await openCard();
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await screen.findByTestId('phone-notice-loading');
    expect(screen.getByTestId('phone-notice-confirm')).toBeDisabled();
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    expect(mockFollow).not.toHaveBeenCalled();
    deliver(NOTICE);
    await screen.findByTestId('phone-notice-body');
    expect(screen.getByTestId('phone-notice-confirm')).toBeEnabled();
  });

  it.each([
    ['Cancel', () => fireEvent.click(screen.getByTestId('phone-notice-cancel'))],
    ['Escape', () => fireEvent.keyDown(screen.getByTestId('phone-notice-dialog'), { key: 'Escape' })],
  ])('%s closes the notice and subscribes to nothing', async (_name, dismiss) => {
    renderCard();
    await openCard();
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await screen.findByTestId('phone-notice-body');
    dismiss();
    await waitFor(() => expect(screen.queryByTestId('phone-notice-dialog')).toBeNull());
    expect(mockFollow).not.toHaveBeenCalled();
    expect(mockUnfollow).not.toHaveBeenCalled();
  });

  it('Tab stays inside the notice (focus trap)', async () => {
    renderCard();
    await openCard();
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await screen.findByTestId('phone-notice-body');
    const dialog = screen.getByTestId('phone-notice-dialog');
    const confirm = screen.getByTestId('phone-notice-confirm');
    confirm.focus();
    fireEvent.keyDown(dialog, { key: 'Tab' });                       // past the last control → the first one
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).not.toBe(confirm);
    (dialog.querySelector('a, button') as HTMLElement).focus();
    fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true });       // before the first → the last
    expect(document.activeElement).toBe(confirm);
  });

  it('a refusal is shown in the notice and nothing flips (a blocked shop cannot be subscribed to)', async () => {
    mockFollow.mockRejectedValue(new ContactVisibilityError(409, 'shop-blocked'));
    renderCard();
    await openCard();
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await screen.findByTestId('phone-notice-body');
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    expect(await screen.findByTestId('phone-notice-error')).toHaveTextContent('You have blocked this shop');
    expect(screen.getByTestId('phone-notice-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('shop-hovercard-notify').textContent).toContain('Notify');
  });

  it('the notice changed while it was open: the new text is shown and must be confirmed again', async () => {
    const newer = { ...NOTICE, version: '2027-01-05', body: ['The newer text of the notice.'] };
    mockFollow.mockRejectedValueOnce(new ContactVisibilityError(409, 'phone-notice-required', null, newer))
      .mockResolvedValueOnce(followState());
    renderCard();
    await openCard();
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await screen.findByTestId('phone-notice-body');
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    await waitFor(() => expect(screen.getByTestId('phone-notice-body')).toHaveTextContent('The newer text of the notice.'));
    expect(screen.getByTestId('phone-notice-error')).toHaveTextContent('The notice has changed');
    fireEvent.click(screen.getByTestId('phone-notice-confirm'));
    await waitFor(() => expect(mockFollow).toHaveBeenLastCalledWith(SESSION, 'shop1', '2027-01-05', undefined));
  });

  it('while following, the button unsubscribes at once — withdrawal needs no dialog', async () => {
    mockGetProfile.mockResolvedValue(profile({ following: true, follower_count: 5, phone_visibility: 'visible' }));
    mockUnfollow.mockResolvedValue(followState({ following: false, follower_count: 4, phone_visibility: null }));
    renderCard();
    await openCard();
    expect(screen.getByTestId('shop-hovercard-phone-visibility')).toHaveTextContent('can see your phone number');
    fireEvent.click(screen.getByTestId('shop-hovercard-notify'));
    await waitFor(() => expect(mockUnfollow).toHaveBeenCalledWith(SESSION, 'shop1'));
    expect(screen.queryByTestId('phone-notice-dialog')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-notify').textContent).toContain('Notify'));
    expect(screen.queryByTestId('shop-hovercard-phone-visibility')).toBeNull();
    expect(mockFollow).not.toHaveBeenCalled();
  });

  it('a subscription that predates the rule says the shop cannot see the number', async () => {
    mockGetProfile.mockResolvedValue(profile({ following: true, phone_visibility: 'needs-notice' }));
    renderCard();
    await openCard();
    expect(screen.getByTestId('shop-hovercard-phone-visibility')).toHaveTextContent('This shop cannot see your phone number.');
  });

  it('opens the storefront from the "Store Front" button', async () => {
    const { onOpenProfile } = renderCard();
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-profile')).toBeInTheDocument());
    // #5a — the label reads "Store Front" (not "Profile").
    expect(screen.getByTestId('shop-hovercard-profile').textContent).toContain('Store Front');
    fireEvent.click(screen.getByTestId('shop-hovercard-profile'));
    expect(onOpenProfile).toHaveBeenCalledOnce();
  });

  // #5b — the cover strip is ALWAYS rendered (avatar sits on top of it), even with no banner
  // uploaded (the gradient fallback), so the avatar always has a backdrop to overlap.
  it('always renders the cover backdrop, even without a banner image', async () => {
    mockGetProfile.mockResolvedValue(profile({ banner_url: null }));
    renderCard();
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-banner')).toBeInTheDocument());
    // No <img> when there's no banner, but the cover container (with the avatar) is present.
    expect(screen.getByTestId('shop-hovercard-banner').querySelector('img')).toBeNull();
    expect(screen.getByTestId('shop-avatar-initial')).toBeInTheDocument();
  });

  it('omits the contact and description rows when the shop has none', async () => {
    mockGetProfile.mockResolvedValue(profile({ contact: null, description: null }));
    renderCard();
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard-name')).toBeInTheDocument());
    expect(screen.queryByTestId('shop-hovercard-contact')).toBeNull();
    expect(screen.queryByTestId('shop-hovercard-desc')).toBeNull();
  });

  it('closes on Escape', async () => {
    renderCard();
    fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
    await waitFor(() => expect(screen.getByTestId('shop-hovercard')).toBeInTheDocument());
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('shop-hovercard')).toBeNull());
  });

  // Touch path: on a coarse pointer the card must open on TAP (not hover) and be dismissable —
  // this is the mobile behaviour the desktop-hover tests above never exercise. isCoarsePointer()
  // is read once at mount, so stub matchMedia BEFORE render.
  describe('coarse pointer (touch)', () => {
    beforeEach(() => {
      vi.stubGlobal('matchMedia', (q: string) => ({
        matches: q.includes('coarse'),
        media: q, onchange: null,
        addEventListener: vi.fn(), removeEventListener: vi.fn(),
        addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn(),
      }));
    });
    afterEach(() => { vi.unstubAllGlobals(); });

    it('opens on tap and does NOT open on hover', async () => {
      renderCard();
      // Hover must be inert on touch.
      fireEvent.mouseEnter(screen.getByTestId('shop-avatar-trigger').parentElement!);
      expect(screen.queryByTestId('shop-hovercard')).toBeNull();
      // Tapping the trigger opens it.
      fireEvent.click(screen.getByTestId('shop-avatar-trigger'));
      await waitFor(() => expect(screen.getByTestId('shop-hovercard-name').textContent).toBe('Mama Njeri Groceries'));
    });

    it('dismisses on an outside tap', async () => {
      renderCard();
      fireEvent.click(screen.getByTestId('shop-avatar-trigger'));
      await waitFor(() => expect(screen.getByTestId('shop-hovercard')).toBeInTheDocument());
      fireEvent.pointerDown(document.body);
      await waitFor(() => expect(screen.queryByTestId('shop-hovercard')).toBeNull());
    });
  });
});
