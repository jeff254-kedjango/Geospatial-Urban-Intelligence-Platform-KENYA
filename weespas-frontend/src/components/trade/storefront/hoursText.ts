// Words for a shop's hours on the storefront — "Closes today at 18:00", "Opens tomorrow at 10:00", the week.
//
// Everything is read from the SERVER's answer (shop-operations.md §4.7): whether the shop is open and when that
// changes are the service's evaluation; "today" is the shop-local date of the moment the service evaluated
// (`evaluated_at` in the shop's `timezone`), never this device's clock or time zone. Times are shown as the
// shop's own clock reads them (`next_change_local` is taken as text, not converted).
import type { HoursException, OpeningStatus, WeeklyInterval } from '../../../api/shopOperations';

export const WEEKDAY_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
export const WEEKDAY_LONG = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** A YYYY-MM-DD date as a day count (UTC arithmetic on a calendar date: no time zone involved). */
function dayNumber(date: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  if (!m) return null;
  return Math.round(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])) / 86_400_000);
}

/** 0 = Monday … 6 = Sunday, of a calendar date. */
export function weekdayOf(date: string): number | null {
  const n = dayNumber(date);
  if (n == null) return null;
  return (((n + 3) % 7) + 7) % 7;          // 1970-01-01 (day 0) was a Thursday
}

/** The shop-local calendar date of an instant, in the shop's IANA zone (falls back to UTC for an unknown zone). */
export function shopLocalDate(instant: string, timeZone: string): string | null {
  const when = new Date(instant);
  if (Number.isNaN(when.getTime())) return null;
  const fmt = (zone: string) => new Intl.DateTimeFormat('en-CA', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(when);
  try {
    return fmt(timeZone);
  } catch {
    return fmt('UTC');
  }
}

/** "2026-12-20T10:00:00+03:00" → { date: "2026-12-20", time: "10:00" } — as the shop's clock reads it. */
export function localParts(local: string | null | undefined): { date: string; time: string } | null {
  const m = local ? /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(local) : null;
  return m ? { date: m[1], time: m[2] } : null;
}

/** "today", "tomorrow", "on Saturday" (within the week), "on Sat 27 Dec" (further). */
export function relativeDay(date: string, today: string | null): string {
  const d = dayNumber(date);
  const t = today ? dayNumber(today) : null;
  const wd = weekdayOf(date);
  if (d != null && t != null) {
    if (d === t) return 'today';
    if (d === t + 1) return 'tomorrow';
    if (d > t && d - t < 7 && wd != null) return `on ${WEEKDAY_LONG[wd]}`;
  }
  const [, mm, dd] = date.split('-');
  return `on ${wd != null ? `${WEEKDAY_SHORT[wd]} ` : ''}${Number(dd)} ${MONTHS[Number(mm) - 1] ?? mm}`;
}

export interface StatusWords {
  state: OpeningStatus['state'];
  headline: string;
  /** "Closes today at 18:00" — null when there is nothing more to say. */
  detail: string | null;
}

/** The status in words, exactly as the service evaluated it ("unknown" is "Hours not set", never "Closed"). */
export function statusWords(status: OpeningStatus): StatusWords {
  if (status.state === 'unknown') return { state: 'unknown', headline: 'Hours not set', detail: null };
  const open = status.state === 'open';
  const headline = open ? 'Open now' : 'Closed now';
  const next = localParts(status.next_change_local);
  if (!next) {
    return { state: status.state, headline, detail: open ? 'No closing time in the next 14 days' : 'Not opening in the next 14 days' };
  }
  const today = shopLocalDate(status.evaluated_at, status.timezone);
  return { state: status.state, headline, detail: `${open ? 'Closes' : 'Opens'} ${relativeDay(next.date, today)} at ${next.time}` };
}

/** A short status for a branch card: "Open · closes 18:00", "Closed · opens tomorrow 10:00". */
export function shortStatus(status: OpeningStatus): string {
  const w = statusWords(status);
  if (w.state === 'unknown') return w.headline;
  const next = localParts(status.next_change_local);
  if (!next) return w.state === 'open' ? 'Open' : 'Closed';
  const today = shopLocalDate(status.evaluated_at, status.timezone);
  const day = relativeDay(next.date, today);
  const when = day === 'today' ? next.time : `${day.replace(/^on /, '')} ${next.time}`;
  return w.state === 'open' ? `Open · closes ${when}` : `Closed · opens ${when}`;
}

export interface DayRange {
  opens: string;
  closes: string;
  overnight: boolean;
}

export interface DayHours {
  weekday: number;
  short: string;
  long: string;
  ranges: DayRange[];
}

/** One range as the service stated it: "08:00 – 18:00", "20:00 – 02:00 (next day)". */
export function formatRange(interval: WeeklyInterval): string {
  return `${interval.opens} – ${interval.closes}${interval.overnight ? ' (next day)' : ''}`;
}

/** The seven days, Monday first, each with its ranges in order ([] = closed that day). */
export function weekOf(weekly: WeeklyInterval[]): DayHours[] {
  return WEEKDAY_SHORT.map((short, weekday) => ({
    weekday,
    short,
    long: WEEKDAY_LONG[weekday],
    ranges: weekly.filter((w) => w.weekday === weekday).sort((a, b) => a.opens.localeCompare(b.opens))
      .map(({ opens, closes, overnight }) => ({ opens, closes, overnight })),
  }));
}

/** The exceptions (holidays, special hours) that fall within the next seven shop-local days, nearest first. */
export function upcomingExceptions(exceptions: HoursException[], today: string | null, days = 7): HoursException[] {
  const t = today ? dayNumber(today) : null;
  if (t == null) return [];
  return exceptions
    .filter((e) => {
      const d = dayNumber(e.date);
      return d != null && d >= t && d < t + days;
    })
    .sort((a, b) => a.date.localeCompare(b.date));
}

/** "Africa/Nairobi" → "Nairobi time". */
export function zoneLabel(timeZone: string): string {
  const city = timeZone.split('/').pop()?.replace(/_/g, ' ');
  return city ? `${city} time` : timeZone;
}

/** "about 15 min", "about 1 h 30 min". */
export function preparationWords(minutes: number): string {
  if (minutes < 60) return `about ${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return `about ${h} h${m ? ` ${m} min` : ''}`;
}
