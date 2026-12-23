// SubscribersPanel (Owner direction of 2026-12-22): the customers who subscribed to the shop and share their phone
// number. Offered only where the service allows `customers.phone.read`; nothing is requested otherwise; the service's
// refusal is shown in place; the list is never kept — it is asked again on a timer, so a subscriber who withdrew
// leaves the screen without a reload.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor, within } from '@testing-library/react';

vi.mock('../../../../api/contactVisibility', async () => {
  const actual = await vi.importActual<typeof import('../../../../api/contactVisibility')>('../../../../api/contactVisibility');
  return { ...actual, getShopSubscribers: vi.fn() };
});

import { ContactVisibilityError, getShopSubscribers } from '../../../../api/contactVisibility';
import { OPS_PERMISSION } from '../../../../api/shopOperations';
import { SUBSCRIBERS_POLL_MS } from '../../../../hooks/useContactVisibility';
import { subscribersPage } from '../../../../test-utils/contactVisibilityHarness';
import { SESSION, SHOP, renderTeam } from '../../../../test-utils/governanceHarness';
import { opsPermissions } from '../../../../test-utils/shopOpsHarness';
import SubscribersPanel from './SubscribersPanel';

const mockSubscribers = vi.mocked(getShopSubscribers);
const PHONE = '+254798641357';

const renderPanel = (mine = opsPermissions('manager')) => renderTeam(<SubscribersPanel session={SESSION} shopId={SHOP} mine={mine} />);

beforeEach(() => {
  vi.resetAllMocks();
  mockSubscribers.mockResolvedValue(subscribersPage());
});
afterEach(() => { vi.useRealTimers(); });

describe('SubscribersPanel', () => {
  it('an Owner / Manager: the subscribers who share their number, with the number, and the counts', async () => {
    renderPanel(opsPermissions('owner'));
    const row = await screen.findByTestId('subscriber-row');
    expect(mockSubscribers).toHaveBeenCalledWith(SESSION, SHOP, null);
    expect(within(row).getByTestId('subscriber-name')).toHaveTextContent('Francis Nganga Ojwando');
    const phone = within(row).getByTestId('subscriber-phone');
    expect(phone).toHaveTextContent(PHONE);
    expect(within(phone).getByRole('link')).toHaveAttribute('href', `tel:${PHONE}`);
    const counts = screen.getByTestId('subscribers-counts');
    expect(counts).toHaveTextContent('3 subscribers · 1 shares a phone number · 2 do not');
    expect(screen.getByTestId('subscribers-rule')).toHaveTextContent('withdraw it at any time by unsubscribing or blocking the shop');
    expect(screen.getByRole('table', { name: /Subscribers of this shop who share their phone number/ })).toBeInTheDocument();
  });

  it('Staff (the service does not allow customers.phone.read): said plainly, nothing is requested', async () => {
    renderPanel(opsPermissions('staff'));
    const refusal = screen.getByTestId('ops-not-allowed');
    expect(refusal).toHaveAttribute('data-permission', OPS_PERMISSION.phoneRead);
    expect(refusal).toHaveTextContent('does not include reading the subscribers’ phone numbers');
    await act(async () => { await Promise.resolve(); });
    expect(mockSubscribers).not.toHaveBeenCalled();
    expect(screen.queryByTestId('subscribers-table')).toBeNull();
  });

  it('the service refuses (the permission changed meanwhile): the refusal is shown, no number', async () => {
    mockSubscribers.mockRejectedValue(new ContactVisibilityError(403, 'permission-denied', 'customers.phone.read'));
    renderPanel();
    const refusal = await screen.findByTestId('ops-refusal');
    expect(refusal).toHaveAttribute('data-code', 'permission-denied');
    expect(screen.queryByTestId('subscribers-table')).toBeNull();
    expect(document.body.textContent).not.toContain('254798641357');
  });

  it('nobody shares a number: the empty state, with the count of those who do not', async () => {
    mockSubscribers.mockResolvedValue(subscribersPage({ items: [], subscriber_count: 2, sharing_count: 0 }));
    renderPanel();
    expect(await screen.findByTestId('subscribers-empty')).toHaveTextContent('No subscriber shares a phone number');
    expect(screen.getByTestId('subscribers-counts')).toHaveTextContent('2 subscribers · 0 share a phone number · 2 do not');
  });

  it('the source of the numbers is unavailable: said, and nothing stale is shown instead', async () => {
    mockSubscribers.mockResolvedValue(subscribersPage({ items: [], source_available: false, sharing_count: 0 }));
    renderPanel();
    expect(await screen.findByTestId('subscribers-source-unavailable')).toHaveTextContent('cannot be shown right now');
    expect(screen.queryByTestId('subscribers-empty')).toBeNull();
    expect(screen.queryByTestId('subscribers-table')).toBeNull();
  });

  it('a subscriber who withdrew leaves the screen on the next poll — no reload', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderPanel();
    expect(await screen.findByTestId('subscriber-phone')).toHaveTextContent(PHONE);
    mockSubscribers.mockResolvedValue(subscribersPage({ items: [], subscriber_count: 2, sharing_count: 0 }));
    await act(async () => { await vi.advanceTimersByTimeAsync(SUBSCRIBERS_POLL_MS + 50); });
    await waitFor(() => expect(screen.queryByTestId('subscriber-row')).toBeNull());
    expect(document.body.textContent).not.toContain('254798641357');
    expect(mockSubscribers.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('older subscribers are asked for with the server’s cursor', async () => {
    mockSubscribers.mockResolvedValueOnce(subscribersPage({ next_cursor: 'c1' }))
      .mockResolvedValueOnce(subscribersPage({ items: [{ subscription_id: 'sub-2', name: 'Grace Kariuki', phone: '+254711222333',
        subscribed_at: null, notice_accepted_at: null }] }));
    renderPanel();
    (await screen.findByTestId('ops-load-more')).click();
    await waitFor(() => expect(screen.getAllByTestId('subscriber-row')).toHaveLength(2));
    expect(mockSubscribers).toHaveBeenLastCalledWith(SESSION, SHOP, 'c1');
  });
});
