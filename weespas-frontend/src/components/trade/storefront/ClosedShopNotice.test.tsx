// ClosedShopNotice — before ordering from a CLOSED shop the customer is told it has five minutes (the server's window)
// to accept, or the order is cancelled automatically (closed-shop acceptance, shop-operations.md §9.7). "Closed" is
// the server's evaluation; a shop whose hours are not set is not closed — no notice.
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { openingStatus, publicHours } from '../../../test-utils/shopOpsHarness';
import ClosedShopNotice from './ClosedShopNotice';

const closed = openingStatus({ state: 'closed', open_now: false, next_change_at: '2026-12-08T05:00:00Z', next_change_local: '2026-12-08T08:00:00+03:00' });

describe('ClosedShopNotice', () => {
  it('a closed shop: the five minutes, the automatic cancellation, the notification, and when it opens again', () => {
    render(<ClosedShopNotice hours={publicHours({ status: closed, acceptance_window_seconds: 300 })} />);
    const note = screen.getByRole('note');
    expect(note).toHaveAttribute('data-testid', 'closed-shop-notice');
    expect(note).toHaveTextContent('This shop is closed right now');
    expect(note).toHaveTextContent('the shop has 5 minutes to accept it');
    expect(note).toHaveTextContent('cancelled automatically and you will be notified');
    expect(note).toHaveTextContent('It opens again tomorrow at 08:00');
  });

  it("the window is the server's answer (a shortened test stack says so); an older server: the Owner's five minutes", () => {
    const { rerender } = render(<ClosedShopNotice hours={publicHours({ status: closed, acceptance_window_seconds: 40 })} />);
    expect(screen.getByRole('note')).toHaveTextContent('the shop has 40 seconds to accept it');
    rerender(<ClosedShopNotice hours={publicHours({ status: closed })} />);
    expect(screen.getByRole('note')).toHaveTextContent('5 minutes');
    expect(screen.getByRole('note')).toHaveAttribute('data-window-seconds', '300');
  });

  it.each([
    ['open', openingStatus()],
    ['unknown (hours not set — never "closed")', openingStatus({ state: 'unknown', open_now: null, next_change_at: null, next_change_local: null })],
  ])('%s: nothing is shown', (_name, status) => {
    const { container } = render(<ClosedShopNotice hours={publicHours({ status })} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('no answer yet: nothing is shown', () => {
    const { container } = render(<ClosedShopNotice hours={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('closed with no opening in the next 14 days: no reopening sentence is invented', () => {
    render(<ClosedShopNotice hours={publicHours({ status: { ...closed, next_change_at: null, next_change_local: null } })} />);
    expect(screen.getByRole('note')).not.toHaveTextContent('opens again');
  });
});
