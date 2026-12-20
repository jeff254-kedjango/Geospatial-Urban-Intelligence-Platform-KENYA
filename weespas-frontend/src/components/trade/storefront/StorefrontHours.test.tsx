// StorefrontHours — the storefront's hours card. What it says is the service's evaluation (shop-operations.md
// §4.7), in words a person reads: the open state and the next change on the shop's own clock, "today" being
// the shop-local date the service evaluated at (never this device's clock), the week with today lit, the days
// ahead that differ, and the ways of receiving an order.
import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { openingStatus, publicHours } from '../../../test-utils/shopOpsHarness';
import StorefrontHours from './StorefrontHours';
import { relativeDay, shortStatus, statusWords, weekdayOf } from './hoursText';

describe('StorefrontHours — the status, as the service evaluated it', () => {
  it.each([
    // evaluated 2026-12-07 12:30 in Nairobi (a Monday)
    ['open, closing the same shop-local day', openingStatus(), 'open', 'Open now', 'Closes today at 18:00'],
    ['closed, opening the next morning', openingStatus({ state: 'closed', open_now: false, next_change_at: '2026-12-08T05:00:00Z', next_change_local: '2026-12-08T08:00:00+03:00' }),
      'closed', 'Closed now', 'Opens tomorrow at 08:00'],
    ['closed, opening later in the week', openingStatus({ state: 'closed', open_now: false, next_change_local: '2026-12-10T10:00:00+03:00' }),
      'closed', 'Closed now', 'Opens on Thursday at 10:00'],
    ['closed, opening more than a week out', openingStatus({ state: 'closed', open_now: false, next_change_local: '2026-12-19T10:00:00+03:00' }),
      'closed', 'Closed now', 'Opens on Sat 19 Dec at 10:00'],
  ] as const)('%s', (_name, status, state, headline, detail) => {
    render(<StorefrontHours hours={publicHours({ status })} />);
    const shown = screen.getByTestId('open-status');
    expect(shown).toHaveAttribute('data-state', state);
    expect(shown).toHaveTextContent(headline);
    expect(screen.getByTestId('open-status-next')).toHaveTextContent(detail);
  });

  it('"today" is the SHOP-local date of the evaluation: 23:30 UTC on the 7th is already the 8th in Nairobi', () => {
    // 2026-12-07T23:30Z = 2026-12-08 02:30 in Nairobi; the next opening at 08:00 that same Nairobi day is "today"
    const status = openingStatus({ state: 'closed', open_now: false, evaluated_at: '2026-12-07T23:30:00Z', next_change_local: '2026-12-08T08:00:00+03:00' });
    render(<StorefrontHours hours={publicHours({ status })} />);
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('Opens today at 08:00');
    // …and the lit tile is Tuesday (the 8th), not Monday
    expect(screen.getByRole('listitem', { current: 'date' })).toHaveAttribute('data-weekday', '1');
  });

  it('unknown: "Hours not set" — never "closed"; no week', () => {
    render(<StorefrontHours hours={publicHours({ weekly: [], status: openingStatus({ state: 'unknown', open_now: null, next_change_at: null, next_change_local: null }) })} />);
    const shown = screen.getByTestId('open-status');
    expect(shown).toHaveAttribute('data-state', 'unknown');
    expect(shown).toHaveTextContent('Hours not set');
    expect(shown).not.toHaveTextContent(/closed/i);
    expect(screen.queryByTestId('open-status-next')).not.toBeInTheDocument();
    expect(screen.queryByTestId('shop-weekly')).not.toBeInTheDocument();
  });

  it('no change in the 14 days the service searched: said so', () => {
    render(<StorefrontHours hours={publicHours({ status: openingStatus({ next_change_at: null, next_change_local: null }) })} />);
    expect(screen.getByTestId('open-status-next')).toHaveTextContent('No closing time in the next 14 days');
  });
});

describe('StorefrontHours — the week, the days ahead, the ways', () => {
  it('seven day tiles, Monday first, each with its ranges as returned; a day without one is "Closed"; today is lit', () => {
    render(<StorefrontHours hours={publicHours({
      weekly: [
        { weekday: 0, opens: '08:00', closes: '18:00', overnight: false },
        { weekday: 4, opens: '20:00', closes: '02:00', overnight: true },
        { weekday: 4, opens: '07:00', closes: '11:00', overnight: false },
      ],
    })} />);
    const week = screen.getByTestId('shop-weekly');
    const days = within(week).getAllByTestId('shop-weekday');
    expect(days).toHaveLength(7);
    expect(days[0]).toHaveTextContent('Monday (today)08:00 – 18:00');
    expect(days[0]).toHaveAttribute('aria-current', 'date');
    expect(days[1]).toHaveTextContent('TuesdayClosed');
    expect(days[4]).toHaveTextContent('Friday07:00 – 11:0020:00 – 02:00 (next day)');
    expect(screen.getByText('Times are Nairobi time')).toBeInTheDocument();
  });

  it('a day ahead that differs (a holiday) is shown, within the next seven days only', () => {
    render(<StorefrontHours hours={publicHours({
      exceptions: [
        { date: '2026-12-09', closed: true, opens: null, closes: null, note: 'Stocktake' },
        { date: '2026-12-25', closed: true, opens: null, closes: null, note: 'Christmas' },
      ],
    })} />);
    const ahead = screen.getByTestId('shop-exceptions');
    expect(ahead).toHaveTextContent('Wed 9/12 · Closed — Stocktake');
    expect(ahead).not.toHaveTextContent('Christmas');
  });

  it('the ways of receiving an order and the preparation time, as chips', () => {
    render(<StorefrontHours hours={publicHours({ fulfilment: { collection_offered: true, delivery_offered: true, preparation_minutes: 75 } })} />);
    const ways = screen.getByTestId('shop-fulfilment');
    expect(within(ways).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['Collection', 'Delivery', 'Ready in about 1 h 15 min']);
  });

  it('no way of receiving an order: said', () => {
    render(<StorefrontHours hours={publicHours({ fulfilment: { collection_offered: false, delivery_offered: false, preparation_minutes: null } })} />);
    expect(screen.getByTestId('shop-fulfilment')).toHaveTextContent(/^This shop states no way of receiving an order\.$/);
  });
});

describe('hoursText', () => {
  it('weekdays of calendar dates (0 = Monday)', () => {
    expect(weekdayOf('2026-12-07')).toBe(0);
    expect(weekdayOf('2026-12-20')).toBe(6);
    expect(weekdayOf('not-a-date')).toBeNull();
  });

  it('relative days', () => {
    expect(relativeDay('2026-12-07', '2026-12-07')).toBe('today');
    expect(relativeDay('2026-12-08', '2026-12-07')).toBe('tomorrow');
    expect(relativeDay('2026-12-12', '2026-12-07')).toBe('on Saturday');
    expect(relativeDay('2027-01-02', '2026-12-07')).toBe('on Sat 2 Jan');
  });

  it('short status for a branch card', () => {
    expect(shortStatus(openingStatus())).toBe('Open · closes 18:00');
    expect(shortStatus(openingStatus({ state: 'closed', open_now: false, next_change_local: '2026-12-08T08:00:00+03:00' }))).toBe('Closed · opens tomorrow 08:00');
    expect(statusWords(openingStatus({ state: 'unknown', open_now: null, next_change_local: null })).headline).toBe('Hours not set');
  });
});
