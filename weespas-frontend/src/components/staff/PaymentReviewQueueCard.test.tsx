import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Staff user so the staff-gated hooks are enabled.
vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ token: 'tok', isAuthenticated: true, user: { id: 'u-staff', roles: ['staff'] } }),
}));

vi.mock('../../api/paymentReview', () => ({
  fetchPaymentsUnderReview: vi.fn(),
  recheckPayment: vi.fn(),
  closePaymentReview: vi.fn(),
}));

import {
  closePaymentReview,
  fetchPaymentsUnderReview,
  recheckPayment,
  type PaymentUnderReview,
} from '../../api/paymentReview';
import PaymentReviewQueueCard from './PaymentReviewQueueCard';

const mockList = vi.mocked(fetchPaymentsUnderReview);
const mockRecheck = vi.mocked(recheckPayment);
const mockClose = vi.mocked(closePaymentReview);

// Synthetic test fixtures — no real payment, phone or customer.
const WITH_REF: PaymentUnderReview = {
  id: 'p1', user_id: 'u1', tier: 'T3', amount_kes: 100, phone_hint: '…5678',
  merchant_request_id: 'MR-TEST-1', checkout_request_id: 'ws_CO_TEST_1', provider_result_code: 1032,
  status: 'manual_review', created_at: '2026-12-18T09:00:00Z', last_checked_at: '2026-12-21T09:00:00Z',
  can_recheck: true,
};
const NO_REF: PaymentUnderReview = {
  ...WITH_REF, id: 'p2', tier: 'T1', amount_kes: 20, merchant_request_id: null, checkout_request_id: null,
  provider_result_code: null, can_recheck: false,
};

function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <PaymentReviewQueueCard />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mockList.mockResolvedValue({ total: 2, skip: 0, limit: 50, items: [WITH_REF, NO_REF] });
  mockRecheck.mockResolvedValue({ id: 'p1', outcome: 'still_pending', credited: false });
  mockClose.mockResolvedValue({ id: 'p1', status: 'failed' });
});
afterEach(() => { vi.clearAllMocks(); });

describe('PaymentReviewQueueCard', () => {
  it('lists the payments that need a person, with only the last digits of the phone', async () => {
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 100')).toBeTruthy());
    expect(screen.getByText('KES 20')).toBeTruthy();
    expect(screen.getAllByText('phone …5678').length).toBe(2);
    expect(screen.getByText(/credited only when the provider confirms/)).toBeTruthy();
  });

  it('asks the provider again and says plainly that nothing was credited when it does not confirm', async () => {
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 100')).toBeTruthy());
    fireEvent.click(screen.getByText('KES 100'));
    expect(screen.getByText('ws_CO_TEST_1')).toBeTruthy();
    expect(screen.getByText('code 1032 (not paid)')).toBeTruthy();

    fireEvent.click(screen.getByText('Check with provider'));
    await waitFor(() => expect(mockRecheck).toHaveBeenCalledWith('tok', 'p1'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/does not confirm this payment. Nothing was credited/));
  });

  it('says the customer was credited only when the provider confirmed', async () => {
    mockRecheck.mockResolvedValue({ id: 'p1', outcome: 'granted', credited: true });
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 100')).toBeTruthy());
    fireEvent.click(screen.getByText('KES 100'));
    fireEvent.click(screen.getByText('Check with provider'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/provider confirmed the payment/));
  });

  it('offers no provider check for a payment without a provider reference', async () => {
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 20')).toBeTruthy());
    fireEvent.click(screen.getByText('KES 20'));
    expect(screen.getByText(/No provider reference — check the M-Pesa statement/)).toBeTruthy();
    expect(screen.queryByText('Check with provider')).toBeNull();
  });

  it('records "no payment found" only after a confirmation step', async () => {
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 100')).toBeTruthy());
    fireEvent.click(screen.getByText('KES 100'));
    fireEvent.click(screen.getByText('No payment found'));
    expect(mockClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Confirm: no payment found'));
    await waitFor(() => expect(mockClose).toHaveBeenCalledWith('tok', 'p1'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/Recorded as not paid/));
  });

  it('tells the truth when the check itself fails', async () => {
    mockRecheck.mockRejectedValue(new Error('503'));
    renderCard();
    await waitFor(() => expect(screen.getByText('KES 100')).toBeTruthy());
    fireEvent.click(screen.getByText('KES 100'));
    fireEvent.click(screen.getByText('Check with provider'));
    await waitFor(() => expect(screen.getByRole('status').textContent).toMatch(/Nothing was changed/));
  });

  it('shows the empty state when nothing needs a review', async () => {
    mockList.mockResolvedValue({ total: 0, skip: 0, limit: 50, items: [] });
    renderCard();
    await waitFor(() => expect(screen.getByText(/No payments need a review/)).toBeTruthy());
  });
});
