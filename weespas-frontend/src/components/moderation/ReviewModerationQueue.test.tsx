// The moderators' queue (AC-C13-2) — component evidence (mocked API), never browser evidence: the open case with its
// reports; a decision cannot be sent without a decision AND a reason; the answer's audit trail is shown; the moderator
// who decided is told another must record the dispute outcome; an outcome needs its reason too.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('../../api/reviewModeration', async () => {
  const actual = await vi.importActual<typeof import('../../api/reviewModeration')>('../../api/reviewModeration');
  return {
    ...actual, listModerationCases: vi.fn(), getModerationCase: vi.fn(), decideModerationCase: vi.fn(),
    resolveDispute: vi.fn(),
  };
});
const SESSION = { token: 'ctok', commerce_url: 'http://c' };
vi.mock('../../hooks/useCommerceSession', () => ({
  useCommerceSession: () => ({ session: SESSION, isLoading: false, error: null }),
}));

import {
  decideModerationCase, getModerationCase, listModerationCases, resolveDispute,
  type ModerationCase, type ModerationCaseDetail,
} from '../../api/reviewModeration';
import ReviewModerationQueue from './ReviewModerationQueue';

const review = {
  id: 'rv1', seller_id: 's1', shop_id: 'sh1', shop_name: 'Mama Njeri Grocers', rating: 1, body: 'Rude and slow',
  created_at: '2026-12-20T10:00:00Z', verified: true, basis: 'verified_purchase' as const,
};
const openCase: ModerationCase = {
  id: 'c1', state: 'open', opened_at: '2026-12-21T08:00:00Z', report_count: 2,
  report_reasons: { abusive: 1, spam: 1 }, review, review_visible: true, decision: null, decision_reason: null,
  decided_at: null, dispute: null,
};
const openDetail: ModerationCaseDetail = {
  ...openCase, decided_by_me: false, audit: [],
  reports: [{ reason: 'abusive', note: 'Insults staff', created_at: '2026-12-21T08:00:00Z' },
            { reason: 'spam', note: null, created_at: '2026-12-21T08:05:00Z' }],
};
const decidedDetail: ModerationCaseDetail = {
  ...openDetail, state: 'decided', decision: 'hide', decision_reason: 'Personal attack', review_visible: false,
  decided_at: '2026-12-21T09:00:00Z',
  audit: [{ id: 'e1', event: 'review_moderation_decided', actor: 'mod-1', actor_kind: 'platform',
            created_at: '2026-12-21T09:00:00Z',
            detail: { decision: 'hide', reason: 'Personal attack', review_visible: false } }],
};
const dispute = {
  id: 'd1', case_id: 'c1', opened_role: 'reviewer' as const, statement: 'It was true', opened_at: '2026-12-21T10:00:00Z',
  respond_by: '2027-01-20T10:00:00Z', respond_by_basis: 'provisional (06 §7; Q-06 open)', state: 'open' as const,
  outcome: null, outcome_reason: null, resolved_at: null,
};

function renderQueue() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={qc}><ReviewModerationQueue /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listModerationCases).mockImplementation(async (_s, view) => ({
    view, items: view === 'open' ? [openCase] : view === 'decided' ? [{ ...openCase, state: 'decided' }] : [],
  }));
  vi.mocked(getModerationCase).mockResolvedValue(openDetail);
  vi.mocked(decideModerationCase).mockResolvedValue(decidedDetail);
});

describe('ReviewModerationQueue', () => {
  it('lists the open case and shows its review (verified, under review) and every report — no reporter named', async () => {
    renderQueue();
    expect(await screen.findByTestId('modq-item')).toHaveTextContent('Mama Njeri Grocers');
    const detail = await screen.findByTestId('modq-detail');
    expect(within(detail).getByTestId('mod-review-state')).toHaveTextContent('Under review');
    expect(detail).toHaveTextContent('✓ Verified purchase');
    expect(within(detail).getAllByTestId('modq-report').map((r) => r.textContent)).toEqual([
      expect.stringContaining('Abusive or a personal attack — “Insults staff”'),
      expect.stringContaining('Spam or advertising'),
    ]);
    expect(within(detail).getByTestId('modq-audit-empty')).toBeInTheDocument();
  });

  it('a decision needs both a choice and a reason; the reason is sent trimmed and the audit row is shown', async () => {
    renderQueue();
    await screen.findByTestId('modq-decision-form');
    const submit = screen.getByTestId('modq-decision-submit');
    expect(submit).toBeDisabled();
    fireEvent.click(screen.getByTestId('modq-decision-hide'));
    expect(submit).toBeDisabled();                                         // no reason yet
    fireEvent.change(screen.getByTestId('modq-decision-reason'), { target: { value: '   ' } });
    expect(submit).toBeDisabled();                                         // blank is no reason
    fireEvent.change(screen.getByTestId('modq-decision-reason'), { target: { value: '  Personal attack  ' } });
    expect(submit).toBeEnabled();
    vi.mocked(getModerationCase).mockResolvedValue(decidedDetail);
    fireEvent.click(submit);
    await waitFor(() => expect(decideModerationCase).toHaveBeenCalledWith(SESSION, 'c1', 'hide', 'Personal attack'));
    const row = await screen.findByTestId('modq-audit-row');
    expect(row).toHaveAttribute('data-event', 'review_moderation_decided');
    expect(row).toHaveTextContent('Decision: hide');
    expect(within(row).getByTestId('modq-audit-reason')).toHaveTextContent('Personal attack');
    expect(screen.getByTestId('modq-view-decided')).toHaveAttribute('aria-selected', 'true');   // followed the case
  });

  it('the moderator who decided is told another moderator records the dispute outcome', async () => {
    vi.mocked(listModerationCases).mockImplementation(async (_s, view) => ({ view, items: [openCase] }));
    vi.mocked(getModerationCase).mockResolvedValue({ ...decidedDetail, dispute, decided_by_me: true });
    renderQueue();
    expect(await screen.findByTestId('modq-outcome-not-mine')).toBeInTheDocument();
    expect(screen.queryByTestId('modq-outcome-form')).toBeNull();
    expect(screen.getByTestId('modq-dispute')).toHaveTextContent('provisional');
  });

  it('another moderator records an outcome — with its reason', async () => {
    vi.mocked(listModerationCases).mockImplementation(async (_s, view) => ({ view, items: [openCase] }));
    vi.mocked(getModerationCase).mockResolvedValue({ ...decidedDetail, dispute, decided_by_me: false });
    vi.mocked(resolveDispute).mockResolvedValue({
      ...decidedDetail, review_visible: true,
      dispute: { ...dispute, state: 'resolved', outcome: 'overturned', outcome_reason: 'Receipt matches' },
    });
    renderQueue();
    await screen.findByTestId('modq-outcome-form');
    const submit = screen.getByTestId('modq-outcome-submit');
    fireEvent.click(screen.getByTestId('modq-outcome-overturned'));
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByTestId('modq-outcome-reason'), { target: { value: 'Receipt matches' } });
    fireEvent.click(submit);
    await waitFor(() => expect(resolveDispute).toHaveBeenCalledWith(SESSION, 'd1', 'overturned', 'Receipt matches'));
  });

  it('an empty view says so', async () => {
    vi.mocked(listModerationCases).mockResolvedValue({ view: 'open', items: [] });
    renderQueue();
    expect(await screen.findByTestId('modq-empty')).toBeInTheDocument();
  });
});
