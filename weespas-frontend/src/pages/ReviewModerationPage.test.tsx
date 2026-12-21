// The parties' page (AC-C13-2) — component evidence: each party sees what was decided and why; only the party it went
// against gets the dispute form (and it needs a statement); a recorded outcome is shown with its reason.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../api/reviewModeration', async () => {
  const actual = await vi.importActual<typeof import('../api/reviewModeration')>('../api/reviewModeration');
  return { ...actual, getMyModeration: vi.fn(), openDispute: vi.fn() };
});
const SESSION = { token: 'ctok', commerce_url: 'http://c' };
vi.mock('../hooks/useCommerceSession', () => ({
  useCommerceSession: () => ({ session: SESSION, isLoading: false, error: null }),
}));

import { getMyModeration, openDispute, type MyCase } from '../api/reviewModeration';
import ReviewModerationPage from './ReviewModerationPage';

const review = {
  id: 'rv1', seller_id: 's1', shop_id: 'sh1', shop_name: 'Duka', rating: 1, body: 'Broken kettle',
  created_at: '2026-12-20T10:00:00Z', verified: true, basis: 'verified_purchase' as const,
};
const hidden: MyCase = {
  id: 'c1', my_roles: ['reviewer'], state: 'decided', opened_at: '2026-12-21T08:00:00Z', review,
  review_visible: false, decision: 'hide', decision_reason: 'Names a member of staff', decided_at: '2026-12-21T09:00:00Z',
  dispute: null, can_dispute: true,
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter><ReviewModerationPage /></MemoryRouter></QueryClientProvider>);
}

beforeEach(() => { vi.clearAllMocks(); });

describe('ReviewModerationPage', () => {
  it('the reviewer sees the decision and its reason, and disputes it with a statement', async () => {
    vi.mocked(getMyModeration).mockResolvedValue({ items: [hidden] });
    vi.mocked(openDispute).mockResolvedValue({
      id: 'd1', case_id: 'c1', opened_role: 'reviewer', statement: 'It is true', opened_at: '2026-12-21T10:00:00Z',
      respond_by: '2027-01-20T10:00:00Z', respond_by_basis: 'provisional (06 §7; Q-06 open)', state: 'open',
      outcome: null, outcome_reason: null, resolved_at: null,
    });
    renderPage();
    const card = await screen.findByTestId('my-moderation-case');
    expect(card).toHaveTextContent('You wrote this review');
    expect(within(card).getByTestId('my-moderation-decision-value')).toHaveTextContent('Hidden by a moderator');
    expect(within(card).getByTestId('my-moderation-decision-reason')).toHaveTextContent('Names a member of staff');
    expect(within(card).getByTestId('mod-review-state')).toHaveTextContent('Hidden');
    const submit = within(card).getByTestId('dispute-submit');
    expect(submit).toBeDisabled();
    fireEvent.change(within(card).getByTestId('dispute-statement'), { target: { value: '  It is true ' } });
    fireEvent.click(submit);
    await waitFor(() => expect(openDispute).toHaveBeenCalledWith(SESSION, 'c1', 'It is true'));
  });

  it('a party the decision did not go against gets no dispute form; an outcome is shown with its reason', async () => {
    vi.mocked(getMyModeration).mockResolvedValue({ items: [{
      ...hidden, my_roles: ['shop'], can_dispute: false, review_visible: true,
      dispute: { id: 'd1', case_id: 'c1', opened_role: 'reviewer', statement: 'It is true',
                 opened_at: '2026-12-21T10:00:00Z', respond_by: '2027-01-20T10:00:00Z',
                 respond_by_basis: 'provisional (06 §7; Q-06 open)', state: 'resolved', outcome: 'overturned',
                 outcome_reason: 'The receipt matches', resolved_at: '2026-12-22T10:00:00Z' },
    }] });
    renderPage();
    const card = await screen.findByTestId('my-moderation-case');
    expect(card).toHaveTextContent('A review of your shop');
    expect(within(card).queryByTestId('dispute-form')).toBeNull();
    expect(within(card).getByTestId('my-moderation-outcome-value')).toHaveTextContent('Overturned — the review is shown');
    expect(within(card).getByTestId('my-moderation-outcome-reason')).toHaveTextContent('The receipt matches');
  });

  it('an open case says the review stays visible; nothing in moderation says so', async () => {
    vi.mocked(getMyModeration).mockResolvedValue({ items: [{
      ...hidden, my_roles: ['reporter'], state: 'open', decision: null, decision_reason: null, decided_at: null,
      review_visible: true, can_dispute: false,
    }] });
    renderPage();
    expect(await screen.findByTestId('my-moderation-open')).toHaveTextContent('stays visible');
    vi.mocked(getMyModeration).mockResolvedValue({ items: [] });
  });

  it('empty', async () => {
    vi.mocked(getMyModeration).mockResolvedValue({ items: [] });
    renderPage();
    expect(await screen.findByTestId('my-moderation-empty')).toBeInTheDocument();
  });
});
