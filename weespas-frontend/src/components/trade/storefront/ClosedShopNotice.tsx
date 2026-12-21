// ClosedShopNotice — told BEFORE the order is placed (closed-shop acceptance, shop-operations.md §9.7; Owner
// instruction of 2026-12-20): when the SERVER says this shop is closed right now, an order placed now waits for the
// shop to accept it within its window (five minutes) — otherwise it is cancelled automatically and the customer is
// told. Nothing here decides "closed": it reads the shop's public hours answer (`GET /shops/{id}/hours`) as given.
// A shop whose hours are not set ("unknown") is NOT closed (§4.7) — no notice.
import React from 'react';
import type { PublicHoursOut } from '../../../api/shopOperations';
import { windowWords } from '../ops/acceptanceText';
import { localParts, relativeDay, shopLocalDate } from './hoursText';
import '../ops/acceptance.css';

const OWNER_WINDOW_SECONDS = 300;           // the Owner's five minutes — the server's answer wins when it sends one

interface ClosedShopNoticeProps {
  /** The shop's public hours answer, as the page already holds it; nothing is shown while it is absent. */
  hours: PublicHoursOut | null | undefined;
  className?: string;
}

const ClosedShopNotice: React.FC<ClosedShopNoticeProps> = ({ hours, className }) => {
  if (!hours || hours.status.state !== 'closed') return null;
  const seconds = hours.acceptance_window_seconds ?? OWNER_WINDOW_SECONDS;
  const next = localParts(hours.status.next_change_local);
  const today = shopLocalDate(hours.status.evaluated_at, hours.status.timezone);
  const reopens = next ? `It opens again ${relativeDay(next.date, today)} at ${next.time}.` : null;
  return (
    <div className={`acc-notice${className ? ` ${className}` : ''}`} role="note" data-testid="closed-shop-notice"
         data-window-seconds={seconds}>
      <p className="acc-notice__title">This shop is closed right now</p>
      <p className="acc-notice__text">
        You can still place your order: the shop has {windowWords(seconds)} to accept it. If it does not, the order is
        cancelled automatically and you will be notified. {reopens}
      </p>
    </div>
  );
};

export default ClosedShopNotice;
