// UX sweep F-03: a failed request is asked again by itself (back-off, online, focus), one line offers "Try again",
// a refusal is left alone, and everything goes away when the service answers.
import React from 'react';
import { act, render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiRequestError, SERVER_MESSAGE } from '../../api/errors';
import QueryRecovery, { RECOVERY_STEPS_MS } from './QueryRecovery';
import LoadError from './LoadError';

let answer: () => Promise<string>;
const calls = () => (answer as unknown as ReturnType<typeof vi.fn>).mock.calls.length;

const Section: React.FC = () => {
  const q = useQuery({ queryKey: ['thing'], queryFn: () => answer(), retry: false });
  if (q.isError) return <LoadError what="the market" error={q.error} testId="section-error" />;
  return <p data-testid="section">{q.data ?? 'loading'}</p>;
};

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } });
  return render(<QueryClientProvider client={client}><Section /><QueryRecovery /></QueryClientProvider>);
}
const settle = async (ms = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

describe('QueryRecovery + LoadError', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('says so in plain words with "Try again", retries on the back-off, and clears when the service answers', async () => {
    answer = vi.fn().mockRejectedValue(new ApiRequestError(SERVER_MESSAGE, 'server', 500, 'req-9'));
    mount();
    await settle();
    const block = screen.getByTestId('section-error');
    expect(block).toHaveTextContent(`Couldn’t load the market. ${SERVER_MESSAGE}`);
    expect(block).toHaveTextContent('Reference req-9');
    expect(block.textContent).not.toMatch(/Error:|TypeError|\{|500/);
    expect(screen.queryByTestId('query-recovery')).toBeNull();             // not for a blip
    await settle(1300);
    expect(screen.getByTestId('query-recovery')).toHaveTextContent('we’ll keep trying');
    expect(calls()).toBe(1);

    await settle(RECOVERY_STEPS_MS[0]);                                    // first automatic attempt
    expect(calls()).toBe(2);
    await settle(RECOVERY_STEPS_MS[1]);                                    // second, after the longer step
    expect(calls()).toBe(3);

    (answer as unknown as ReturnType<typeof vi.fn>).mockResolvedValue('fresh');
    await settle(RECOVERY_STEPS_MS[2]);
    expect(screen.getByTestId('section')).toHaveTextContent('fresh');
    expect(screen.queryByTestId('query-recovery')).toBeNull();
    expect(screen.queryByTestId('section-error')).toBeNull();
    const after = calls();
    await settle(120_000);                                                 // nothing failing: nothing asked
    expect(calls()).toBe(after);
  });

  it('"Try again" asks at once; coming back online asks at once', async () => {
    answer = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    mount();
    await settle();
    expect(screen.getByTestId('section-error')).toHaveTextContent('Couldn’t load the market. Couldn’t reach the service. Check your connection and try again.');
    fireEvent.click(screen.getByTestId('section-error-retry'));
    await settle();
    expect(calls()).toBe(2);
    act(() => { window.dispatchEvent(new Event('online')); });
    await settle();
    expect(calls()).toBe(3);
  });

  it('a refusal is final: no automatic attempt, no line, no button', async () => {
    answer = vi.fn().mockRejectedValue(new ApiRequestError('You don’t have access to this.', 'refused', 403));
    mount();
    await settle(200_000);
    expect(calls()).toBe(1);
    expect(screen.getByTestId('section-error')).toHaveTextContent('You don’t have access to this.');
    expect(screen.queryByTestId('section-error-retry')).toBeNull();
    expect(screen.queryByTestId('query-recovery')).toBeNull();
  });
});
