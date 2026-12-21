// AcceptanceStatus — closed-shop acceptance on one order (shop-operations.md §9.7; Owner instruction of
// 2026-12-20): an order placed while the shop was CLOSED waits for the shop to accept it; if it has not by the
// deadline, the system cancels it and the customer is told.
//
// The STATE is the server's (`order.acceptance.state`); this only counts down to the server's deadline. The device
// clock is re-synced to the server's on every answer (`evaluated_at`), and when the countdown reaches zero the
// caller is asked to re-read (`onElapsed`) — the screen never declares an order cancelled by itself.
import React from 'react';
import type { ShopOrderAcceptance } from '../../../api/shopOperations';
import { deadlineClock, formatCountdown, useAcceptanceCountdown, windowWords } from './acceptanceText';
import './acceptance.css';


interface AcceptanceStatusProps {
  acceptance: ShopOrderAcceptance | null | undefined;
  /** Whose screen: the customer's order, or the shop's order panel. */
  viewer: 'customer' | 'shop';
  /** Called once when the countdown reaches zero — re-read the order (the server decides what happened). */
  onElapsed?: () => void;
  /** Inside a card that is already drawn (the shop's queue): no card of its own. */
  bare?: boolean;
}

const AcceptanceStatus: React.FC<AcceptanceStatusProps> = ({ acceptance, viewer, onElapsed, bare }) => {
  const remaining = useAcceptanceCountdown(acceptance, onElapsed);
  if (!acceptance) return null;
  const by = deadlineClock(acceptance.deadline);
  const window = windowWords(acceptance.window_seconds);
  const shop = viewer === 'shop';

  if (acceptance.state === 'awaiting') {
    const up = remaining !== null && remaining <= 0;
    return (
      <div className={bare ? 'acc-bare' : 'acc-card acc-card--awaiting'} role="status" data-testid="acceptance-status" data-state="awaiting">
        <div className="acc-card__head">
          <p className="acc-card__title">{shop ? 'Accept this order before time runs out' : 'Waiting for the shop to accept'}</p>
          <span className="acc-timer" role="timer" aria-live="off" data-testid="acceptance-countdown"
                aria-label={up ? 'Time is up' : `${formatCountdown(remaining ?? 0)} left to accept`}>
            {up ? '0:00' : formatCountdown(remaining ?? 0)}
          </span>
        </div>
        <p className="acc-card__text" data-testid="acceptance-explainer">
          {shop
            ? <>Your shop is closed, so this order needs your acceptance. If nobody accepts it by <strong>{by}</strong>, it is cancelled automatically, its stock is released and the customer is told.</>
            : <>The shop is closed; if it does not accept by <strong>{by}</strong> this order is cancelled automatically and you will be notified.</>}
        </p>
        {up && <p className="acc-card__fine" data-testid="acceptance-checking">Time is up — checking with the service…</p>}
      </div>
    );
  }
  if (acceptance.state === 'expired') {
    return (
      <div className="acc-card acc-card--ended" role="status" data-testid="acceptance-status" data-state="expired">
        <p className="acc-card__title">Cancelled automatically</p>
        <p className="acc-card__text" data-testid="acceptance-explainer">
          {acceptance.reason_if_expired}. {shop
            ? `Nobody accepted it within ${window} while the shop was closed; its stock was released and the customer was told.`
            : 'Its items were released back to the shop.'}
        </p>
      </div>
    );
  }
  const words: Record<string, [string, string]> = {
    accepted: [shop ? 'Accepted in time' : 'The shop accepted your order',
      shop ? 'This order was placed while the shop was closed and was accepted within its window.'
        : 'It was placed while the shop was closed; the shop accepted it in time.'],
    declined: [shop ? 'Declined' : 'The shop declined this order',
      shop ? 'The shop declined it while it waited for acceptance; the customer was told.'
        : 'It was placed while the shop was closed and the shop declined it. The reason is below.'],
    withdrawn: ['Withdrawn by the customer', 'The customer cancelled it while it waited for the shop.'],
  };
  const [title, text] = words[acceptance.state] ?? ['', ''];
  return (
    <div className={`acc-card ${acceptance.state === 'accepted' ? 'acc-card--ok' : 'acc-card--ended'}`} role="status"
         data-testid="acceptance-status" data-state={acceptance.state}>
      <p className="acc-card__title">{title}</p>
      <p className="acc-card__text">{text}</p>
    </div>
  );
};

export default AcceptanceStatus;
