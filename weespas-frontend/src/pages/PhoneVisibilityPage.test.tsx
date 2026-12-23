// PhoneVisibilityPage (/account/phone-visibility) — "Who can see my number" (Owner direction of 2026-12-22): exactly
// the shops that can see the signed-in person's number now, each withdrawable (unsubscribe / block); the
// subscriptions that predate the rule (nothing visible until decided); the blocked shops. Nothing is optimistic.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';

vi.mock('../context/AuthContext', () => ({
  useAuth: vi.fn(() => ({ isAuthenticated: true, token: 't', user: { id: 'u-1' } })),
}));
vi.mock('../hooks/useCommerceSession', () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: 'ctok', commerce_url: 'http://c' }, isLoading: false, error: null })),
}));
vi.mock('../api/commerce', async () => {
  const actual = await vi.importActual<typeof import('../api/commerce')>('../api/commerce');
  return { ...actual, getShopProfile: vi.fn() };
});
vi.mock('../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../api/contactVisibility')>('../api/contactVisibility');
  return {
    ...actual, getMyPhoneVisibility: vi.fn(), followShop: vi.fn(), unfollowShop: vi.fn(), blockShop: vi.fn(),
    getBlockedShops: vi.fn(), unblockShop: vi.fn(),
  };
});

import { getShopProfile } from '../api/commerce';
import {
  ContactVisibilityError, blockShop, followShop, getBlockedShops, getMyPhoneVisibility, unblockShop, unfollowShop,
} from '../api/contactVisibility';
import { useAuth } from '../context/AuthContext';
import { followState, myVisibility, visibilityShop } from '../test-utils/contactVisibilityHarness';
import { renderTeam } from '../test-utils/governanceHarness';
import PhoneVisibilityPage from './PhoneVisibilityPage';

const SESSION = { token: 'ctok', commerce_url: 'http://c' };
const mockMine = vi.mocked(getMyPhoneVisibility);
const mockFollow = vi.mocked(followShop);
const mockUnfollow = vi.mocked(unfollowShop);
const mockBlock = vi.mocked(blockShop);
const mockBlocked = vi.mocked(getBlockedShops);
const mockUnblock = vi.mocked(unblockShop);
const mockProfile = vi.mocked(getShopProfile);

const A = visibilityShop({ shop_id: 'shop-a', name: 'Mama Njeri Groceries' });
const B = visibilityShop({ shop_id: 'shop-b', name: 'Duka la Baraka', development_data: false });
const OLD = visibilityShop({ shop_id: 'shop-old', name: 'Old Favourite', notice_version: null, notice_accepted_at: null, confirmed_at: null });

const renderPage = () => renderTeam(<PhoneVisibilityPage />, '/account/phone-visibility');

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(useAuth).mockReturnValue({ isAuthenticated: true, token: 't', user: { id: 'u-1' } } as unknown as ReturnType<typeof useAuth>);
  mockMine.mockResolvedValue(myVisibility({ visible: [A, B] }));
  mockBlocked.mockResolvedValue([]);
  mockUnfollow.mockResolvedValue(followState({ following: false, phone_visibility: null }));
  mockFollow.mockResolvedValue(followState());
  mockBlock.mockResolvedValue(undefined);
  mockUnblock.mockResolvedValue(undefined);
});

describe('PhoneVisibilityPage', () => {
  it('lists exactly the shops that can see the number now, says the rule, and marks development data', async () => {
    renderPage();
    const rows = await screen.findAllByTestId('pv-visible');
    expect(rows.map((r) => r.getAttribute('data-shop-id'))).toEqual(['shop-a', 'shop-b']);
    expect(screen.getByRole('heading', { level: 1, name: 'Who can see my number' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Can see your phone number now (2)' })).toBeInTheDocument();
    expect(screen.getByTestId('pv-lead')).toHaveTextContent('unsubscribe from it, or block it');
    expect(within(rows[0]).getByTestId('sf-dev-badge')).toHaveTextContent('Development data');
    expect(within(rows[1]).queryByTestId('sf-dev-badge')).toBeNull();                 // a real shop has no badge
    expect(within(rows[0]).getByRole('button', { name: 'Unsubscribe from Mama Njeri Groceries' })).toBeEnabled();
    expect(within(rows[0]).getByRole('button', { name: 'Block Mama Njeri Groceries' })).toBeEnabled();
    expect(screen.getByTestId('pv-orders-note')).toHaveTextContent('partly hidden phone number');
    expect(screen.queryByTestId('pv-undecided-section')).toBeNull();
    expect(screen.queryByTestId('pv-blocked-section')).toBeNull();
  });

  it('nobody can see it: said plainly', async () => {
    mockMine.mockResolvedValue(myVisibility());
    renderPage();
    expect(await screen.findByTestId('pv-visible-empty')).toHaveTextContent('No shop can see your full phone number.');
  });

  it('Unsubscribe withdraws: the server is asked, the list is read again, and the result is announced', async () => {
    renderPage();
    const row = (await screen.findAllByTestId('pv-visible'))[0];
    mockMine.mockResolvedValue(myVisibility({ visible: [B] }));
    fireEvent.click(within(row).getByTestId('pv-unsubscribe'));
    await waitFor(() => expect(mockUnfollow).toHaveBeenCalledWith(SESSION, 'shop-a'));
    await waitFor(() => expect(screen.getAllByTestId('pv-visible')).toHaveLength(1));
    const message = screen.getByTestId('pv-message');
    expect(message).toHaveAttribute('role', 'status');
    expect(message).toHaveTextContent('You unsubscribed from Mama Njeri Groceries. It can no longer see your phone number.');
  });

  it('a failed withdrawal says so and leaves the row (nothing is optimistic)', async () => {
    mockUnfollow.mockRejectedValue(new Error('offline'));
    renderPage();
    const row = (await screen.findAllByTestId('pv-visible'))[0];
    fireEvent.click(within(row).getByTestId('pv-unsubscribe'));
    const message = await screen.findByTestId('pv-message');
    expect(message).toHaveAttribute('role', 'alert');
    expect(message).toHaveTextContent('Nothing was changed');
    expect(screen.getAllByTestId('pv-visible')).toHaveLength(2);
  });

  it('Block asks first (a dialog; Escape / Cancel block nothing), then blocks in Weespas and unsubscribes', async () => {
    renderPage();
    const row = (await screen.findAllByTestId('pv-visible'))[0];
    fireEvent.click(within(row).getByTestId('pv-block'));
    const dialog = screen.getByTestId('pv-block-dialog');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAccessibleName('Block Mama Njeri Groceries?');
    expect(screen.getByTestId('pv-block-cancel')).toHaveFocus();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByTestId('pv-block-dialog')).toBeNull();
    expect(mockBlock).not.toHaveBeenCalled();

    fireEvent.click(within(row).getByTestId('pv-block'));
    mockMine.mockResolvedValue(myVisibility({ visible: [B] }));
    mockBlocked.mockResolvedValue([{ shop_id: 'shop-a', kind: 'block', since: '2026-12-22T10:00:00Z' }]);
    mockProfile.mockResolvedValue({ name: 'Mama Njeri Groceries' } as unknown as Awaited<ReturnType<typeof getShopProfile>>);
    fireEvent.click(screen.getByTestId('pv-block-confirm'));
    await waitFor(() => expect(mockBlock).toHaveBeenCalledWith('t', 'shop-a'));
    await waitFor(() => expect(mockUnfollow).toHaveBeenCalledWith(SESSION, 'shop-a'));
    // the block is made where the number lives BEFORE the subscription is tidied up
    expect(mockBlock.mock.invocationCallOrder[0]).toBeLessThan(mockUnfollow.mock.invocationCallOrder[0]);
    expect(await screen.findByTestId('pv-message')).toHaveTextContent('You blocked Mama Njeri Groceries');
    const blocked = await screen.findByTestId('pv-blocked');
    expect(blocked).toHaveTextContent('Mama Njeri Groceries');
    expect(blocked).toHaveTextContent('cannot see your number');
    await waitFor(() => expect(screen.getAllByTestId('pv-visible')).toHaveLength(1));
  });

  it('Unblock says the number stays hidden until a new subscription', async () => {
    mockMine.mockResolvedValue(myVisibility());
    mockBlocked.mockResolvedValue([{ shop_id: 'shop-a', kind: 'block', since: null }]);
    mockProfile.mockResolvedValue({ name: 'Mama Njeri Groceries' } as unknown as Awaited<ReturnType<typeof getShopProfile>>);
    renderPage();
    const blocked = await screen.findByTestId('pv-blocked');
    mockBlocked.mockResolvedValue([]);
    fireEvent.click(within(blocked).getByTestId('pv-unblock'));
    await waitFor(() => expect(mockUnblock).toHaveBeenCalledWith('t', 'shop-a'));
    expect(await screen.findByTestId('pv-message')).toHaveTextContent('still cannot see your phone number unless you subscribe to it again');
    await waitFor(() => expect(screen.queryByTestId('pv-blocked')).toBeNull());
    expect(mockFollow).not.toHaveBeenCalled();
  });

  it('subscriptions that predate the rule: nothing visible; keep (with the notice version, source "existing") or unfollow', async () => {
    mockMine.mockResolvedValue(myVisibility({ undecided: [OLD] }));
    renderPage();
    const row = await screen.findByTestId('pv-undecided');
    expect(screen.getByTestId('pv-visible-empty')).toBeInTheDocument();
    expect(row).toHaveTextContent('cannot see your number');
    expect(screen.getByTestId('pv-undecided-section')).toHaveTextContent('You followed these shops before this change');
    mockMine.mockResolvedValue(myVisibility({ visible: [{ ...OLD, notice_version: '2026-12-22' }] }));
    fireEvent.click(within(row).getByTestId('pv-keep'));
    await waitFor(() => expect(mockFollow).toHaveBeenCalledWith(SESSION, 'shop-old', '2026-12-22', 'existing'));
    expect(await screen.findByTestId('pv-message')).toHaveTextContent('You keep following Old Favourite. It can now see your phone number.');
    await waitFor(() => expect(screen.queryByTestId('pv-undecided')).toBeNull());
    expect(screen.getAllByTestId('pv-visible')).toHaveLength(1);
  });

  it('a blocked shop cannot be kept: the refusal is said', async () => {
    mockMine.mockResolvedValue(myVisibility({ undecided: [OLD] }));
    mockFollow.mockRejectedValue(new ContactVisibilityError(409, 'shop-blocked'));
    renderPage();
    fireEvent.click(within(await screen.findByTestId('pv-undecided')).getByTestId('pv-keep'));
    expect(await screen.findByTestId('pv-message')).toHaveTextContent('You have blocked this shop');
  });

  it('pending confirmations are listed as NOT visible; an unverified list says so', async () => {
    mockMine.mockResolvedValue(myVisibility({ verified: false, pending: [A] }));
    renderPage();
    const row = await screen.findByTestId('pv-pending');
    expect(row).toHaveTextContent('Cannot see your number yet');
    expect(screen.getByTestId('pv-unverified')).toHaveAttribute('role', 'alert');
    expect(screen.getByTestId('pv-visible-empty')).toBeInTheDocument();
  });

  it('the list cannot be loaded: an error, and no claim about who can see the number', async () => {
    mockMine.mockRejectedValue(new Error('down'));
    renderPage();
    expect(await screen.findByTestId('pv-load-error', {}, { timeout: 4000 })).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('pv-visible-section')).toBeNull();
  });

  it('signed out: the sign-in gate, and nothing is requested', async () => {
    vi.mocked(useAuth).mockReturnValue({ isAuthenticated: false, token: null, user: null } as unknown as ReturnType<typeof useAuth>);
    renderPage();
    expect(screen.getByText('Sign in to see which shops can see your phone number.')).toBeInTheDocument();
    expect(mockMine).not.toHaveBeenCalled();
  });
});
