// StorefrontHours — a shop's opening hours and ways of receiving an order, as a living card instead of a
// printout: the status with a live dot ("Open now · Closes today at 18:00"), the week as seven day tiles with
// today lit, the days ahead that differ (holidays), and the ways of receiving an order as chips.
//
// Read-only and server-true: every fact is the service's answer (GET /shops/{id}/hours, shop-operations.md
// §4.7) — the open state and the next change are the service's evaluation; nothing is computed from this
// device's clock (hoursText.ts).
import React from 'react';
import type { FulfilmentMethod, PublicHoursOut } from '../../../api/shopOperations';
import Icon from '../../ui/Icon';
import {
  WEEKDAY_SHORT, preparationWords, shopLocalDate, statusWords, upcomingExceptions, weekOf, weekdayOf, zoneLabel,
} from './hoursText';

const WAY_ICON: Record<FulfilmentMethod, 'bag' | 'delivery'> = { collection: 'bag', delivery: 'delivery' };
const WAY_LABEL: Record<FulfilmentMethod, string> = { collection: 'Collection', delivery: 'Delivery' };

export const LiveStatus: React.FC<{ status: PublicHoursOut['status'] }> = ({ status }) => {
  const words = statusWords(status);
  return (
    <div className="st-status" data-state={words.state} data-testid="open-status">
      <span className="st-status__dot" aria-hidden="true" />
      <strong className="st-status__headline">{words.headline}</strong>
      {words.detail && <span className="st-status__detail" data-testid="open-status-next">{words.detail}</span>}
    </div>
  );
};

const StorefrontHours: React.FC<{ hours: PublicHoursOut }> = ({ hours }) => {
  const today = shopLocalDate(hours.status.evaluated_at, hours.status.timezone);
  const todayIdx = today ? weekdayOf(today) : null;
  const days = weekOf(hours.weekly);
  const ahead = upcomingExceptions(hours.exceptions, today);
  const f = hours.fulfilment;
  const ways = ([f.collection_offered && 'collection', f.delivery_offered && 'delivery'].filter(Boolean)) as FulfilmentMethod[];

  return (
    <section className="st-hours" aria-label="Opening hours and ordering" data-testid="shop-hours">
      <LiveStatus status={hours.status} />

      {hours.weekly.length > 0 && (
        <ol className="st-week" aria-label="Opening hours this week" data-testid="shop-weekly">
          {days.map((d) => {
            const isToday = d.weekday === todayIdx;
            return (
              <li key={d.weekday} className={`st-week__day${isToday ? ' st-week__day--today' : ''}${d.ranges.length ? '' : ' st-week__day--closed'}`}
                  aria-current={isToday ? 'date' : undefined} data-testid="shop-weekday" data-weekday={d.weekday}>
                <span className="st-week__name">
                  <span aria-hidden="true">{isToday ? 'Today' : d.short}</span>
                  <span className="st-sr">{d.long}{isToday ? ' (today)' : ''}</span>
                </span>
                {/* opens / closes as separate parts, so a phone can stack them and the week fits without sliding */}
                {d.ranges.length
                  ? d.ranges.map((r) => (
                    <span key={r.opens} className="st-week__time">
                      <span>{r.opens}</span><span className="st-week__dash"> – </span><span>{r.closes}</span>
                      {r.overnight && <span className="st-week__next"> (next day)</span>}
                    </span>
                  ))
                  : <span className="st-week__time st-week__time--closed">Closed</span>}
              </li>
            );
          })}
        </ol>
      )}

      {ahead.length > 0 && (
        <ul className="st-hours__ahead" aria-label="Changed hours in the days ahead" data-testid="shop-exceptions">
          {ahead.map((e) => {
            const wd = weekdayOf(e.date);
            const day = `${wd != null ? `${WEEKDAY_SHORT[wd]} ` : ''}${Number(e.date.slice(8, 10))}/${Number(e.date.slice(5, 7))}`;
            return (
              <li key={e.date} className="st-hours__note">
                <Icon name="calendar" size={14} />
                <span><strong>{day}</strong> · {e.closed ? 'Closed' : `${e.opens ?? '?'} – ${e.closes ?? '?'}`}{e.note ? ` — ${e.note}` : ''}</span>
              </li>
            );
          })}
        </ul>
      )}

      <div className="st-ways" data-testid="shop-fulfilment">
        {ways.length === 0
          ? <p className="st-ways__none">This shop states no way of receiving an order.</p>
          : (
            <ul className="st-ways__list" aria-label="Ways of receiving an order">
              {ways.map((m) => (
                <li key={m} className="st-way" data-way={m}><Icon name={WAY_ICON[m]} size={16} /><span>{WAY_LABEL[m]}</span></li>
              ))}
              {f.preparation_minutes != null && (
                <li className="st-way st-way--time" data-way="preparation">
                  <Icon name="clock" size={16} /><span>Ready in {preparationWords(f.preparation_minutes)}</span>
                </li>
              )}
            </ul>
          )}
      </div>

      {hours.weekly.length > 0 && <p className="st-hours__zone">Times are {zoneLabel(hours.timezone)}</p>}
    </section>
  );
};

/** The hours card's own structure with its text made invisible, held while the hours load: the same status line, the
 *  same seven tiles, a chip and the zone line — so the card is (for a usual week) exactly as tall as the answer and
 *  nothing below it (the tabs, the catalogue) moves when it arrives (round 5, 2026-12-20). */
export const HoursSkeleton: React.FC = () => (
  <section className="st-hours st-hours--skeleton" aria-hidden="true" data-testid="shop-hours-loading">
    <div className="st-status"><span className="st-status__dot" /><strong className="st-status__headline">Open now</strong></div>
    <ol className="st-week">
      {WEEKDAY_SHORT.map((d) => (
        <li key={d} className="st-week__day">
          <span className="st-week__name">{d}</span>
          <span className="st-week__time"><span>08:00</span><span className="st-week__dash"> – </span><span>20:00</span></span>
        </li>
      ))}
    </ol>
    <div className="st-ways"><ul className="st-ways__list"><li className="st-way">Collection</li></ul></div>
    <p className="st-hours__zone">Times are local</p>
  </section>
);

export default StorefrontHours;
