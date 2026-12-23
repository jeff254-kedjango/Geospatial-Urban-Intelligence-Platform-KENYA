// The one-time prompt for subscriptions that predate the rule (Owner direction of 2026-12-22): nothing is visible to
// those shops until the person decides, shop by shop. Closing it changes nothing; it returns once per session.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor, within } from '@testing-library/react';

vi.mock('../../../hooks/useCommerceSession', () => ({
  useCommerceSession: vi.fn(() => ({ session: { token: 'ctok', commerce_url: 'http://c' }, isLoading: false, error: null })),
}));
vi.mock('../../../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../../../api/contactVisibility')>('../../../api/contactVisibility');
  return { ...actual, getMyPhoneVisibility: vi.fn(), followShop: vi.fn(), unfollowShop: vi.fn() };
});

import { followShop, getMyPhoneVisibility, unfollowShop } from '../../../api/contactVisibility';
import { useCommerceSession } from '../../../hooks/useCommerceSession';
import { followState, myVisibility, visibilityShop } from '../../../test-utils/contactVisibilityHarness';
import { renderTeam } from '../../../test-utils/governanceHarness';
import PhoneVisibilityPrompt from './PhoneVisibilityPrompt';

const SESSION = { token: 'ctok', commerce_url: 'http://c' };
const mockMine = vi.mocked(getMyPhoneVisibility);
const mockFollow = vi.mocked(followShop);
const mockUnfollow = vi.mocked(unfollowShop);
const old = (id: string, name: string) => visibilityShop({ shop_id: id, name, notice_version: null, notice_accepted_at: null, confirmed_at: null });
const ONE = old('shop-1', 'Old Favourite');
const TWO = old('shop-2', 'Corner Kiosk');

const renderPrompt = () => renderTeam(<PhoneVisibilityPrompt />, '/trade');

beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  vi.mocked(useCommerceSession).mockReturnValue({ session: SESSION, isLoading: false, error: null });
  mockMine.mockResolvedValue(myVisibility({ undecided: [ONE, TWO] }));
  mockFollow.mockResolvedValue(followState());
  mockUnfollow.mockResolvedValue(followState({ following: false, phone_visibility: null }));
});

describe('PhoneVisibilityPrompt', () => {
  it('nothing to decide: nothing is rendered', async () => {
    mockMine.mockResolvedValue(myVisibility({ visible: [visibilityShop()] }));
    renderPrompt();
    await waitFor(() => expect(mockMine).toHaveBeenCalled());
    expect(screen.queryByTestId('phone-visibility-prompt')).toBeNull();
  });

  it('lists the shops followed before the rule in a modal that says none of them sees the number yet', async () => {
    renderPrompt();
    const dialog = await screen.findByTestId('phone-visibility-prompt');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleName('Shops you follow and your phone number');
    expect(dialog).toHaveTextContent('none of them can see your number');
    expect(dialog).toHaveTextContent('Until you choose, none of these shops can see your number.');
    const shops = screen.getAllByTestId('pv-prompt-shop');
    expect(shops.map((s) => s.getAttribute('data-shop-id'))).toEqual(['shop-1', 'shop-2']);
    expect(within(shops[0]).getByRole('button', { name: 'Keep following — they can see my number: Old Favourite' })).toBeEnabled();
    expect(within(shops[0]).getByRole('button', { name: 'Unfollow Old Favourite' })).toBeEnabled();
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(mockFollow).not.toHaveBeenCalled();
  });

  it('“Keep following” accepts the notice for that shop (its version, source "existing"); “Unfollow” unsubscribes', async () => {
    renderPrompt();
    const [first] = await screen.findAllByTestId('pv-prompt-shop');
    mockMine.mockResolvedValue(myVisibility({ undecided: [TWO], visible: [{ ...ONE, notice_version: '2026-12-22' }] }));
    fireEvent.click(within(first).getByTestId('pv-prompt-keep'));
    await waitFor(() => expect(mockFollow).toHaveBeenCalledWith(SESSION, 'shop-1', '2026-12-22', 'existing'));
    await waitFor(() => expect(screen.getAllByTestId('pv-prompt-shop')).toHaveLength(1));
    mockMine.mockResolvedValue(myVisibility({ visible: [{ ...ONE, notice_version: '2026-12-22' }] }));
    fireEvent.click(screen.getByTestId('pv-prompt-unfollow'));
    await waitFor(() => expect(mockUnfollow).toHaveBeenCalledWith(SESSION, 'shop-2'));
    // every shop decided: the prompt closes by itself
    await waitFor(() => expect(screen.queryByTestId('phone-visibility-prompt')).toBeNull());
  });

  it.each([
    ['Decide later', () => fireEvent.click(screen.getByTestId('pv-prompt-later'))],
    ['Escape', () => fireEvent.keyDown(screen.getByTestId('phone-visibility-prompt'), { key: 'Escape' })],
  ])('%s changes nothing and does not come back in this session', async (_name, dismiss) => {
    const first = renderPrompt();
    await screen.findByTestId('phone-visibility-prompt');
    dismiss();
    expect(screen.queryByTestId('phone-visibility-prompt')).toBeNull();
    expect(mockFollow).not.toHaveBeenCalled();
    expect(mockUnfollow).not.toHaveBeenCalled();
    first.unmount();
    mockMine.mockClear();
    renderPrompt();                                   // the next page of the same session
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('phone-visibility-prompt')).toBeNull();
    expect(mockMine).not.toHaveBeenCalled();
  });

  it('a refused decision is said and the shop stays in the list', async () => {
    mockFollow.mockRejectedValue(new Error('offline'));
    renderPrompt();
    const [first] = await screen.findAllByTestId('pv-prompt-shop');
    fireEvent.click(within(first).getByTestId('pv-prompt-keep'));
    expect(await screen.findByTestId('pv-prompt-error')).toHaveTextContent('Nothing was changed');
    expect(screen.getAllByTestId('pv-prompt-shop')).toHaveLength(2);
  });

  it('no commerce session: nothing is asked and nothing is shown', async () => {
    vi.mocked(useCommerceSession).mockReturnValue({ session: null, isLoading: false, error: null });
    renderPrompt();
    await new Promise((r) => setTimeout(r, 20));
    expect(mockMine).not.toHaveBeenCalled();
    expect(screen.queryByTestId('phone-visibility-prompt')).toBeNull();
  });
});
