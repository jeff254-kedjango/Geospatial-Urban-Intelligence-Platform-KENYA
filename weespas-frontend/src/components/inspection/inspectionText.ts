// Words of the owner's "Inspections & professionals" screen. The registry's own texts (disclaimer, state labels,
// location labels) are shown as it sends them; these are the fallbacks and the screen's own sentences.
import { ConditionApiError } from '../../api/propertyCondition';
import type { Assignment } from '../../api/propertyInspection';

export const FALLBACK_DISCLAIMER =
  'An inspection records what a credential-verified professional observed, within the stated scope and method. '
  + 'It is not a structural-safety certification by this platform, not a regulatory determination and not a safety '
  + 'guarantee. Absence of an inspection is not evidence of good condition.';

/** M13-H23: what "professionally verified" can and cannot be said of. */
export const WORDING_NOTE =
  'An inspection can be attested “professionally verified” by the assigned professional who made it. A condition '
  + 'statement you record yourself cannot. Each is a record of what was observed or stated, not a structural-safety certification.';

export const NO_DIRECTORY_NOTE =
  'There is no directory of professionals. Ask the professional for their credential reference — they find it in '
  + '“My professional record” of the Twin workbench — and enter it here.';

export const CAPACITY: Record<string, string> = {
  inspector: 'the inspecting professional',
  assigned_professional: 'an assigned professional',
  credential_reviewer: 'a designated reviewer',
  owner: 'the building owner (you)',
};

export const words = (s: string | null | undefined) => (s ?? '').replace(/_/g, ' ');

export function when(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
}

export const formatBytes = (n: number) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`);

export type AssignmentState = 'in_force' | 'expired' | 'withdrawn';

/** The state of an assignment NOW: what the registry says, else derived from its answer (never from a guess). */
export function assignmentState(a: Assignment, now: number = Date.now()): AssignmentState {
  if (a.state === 'withdrawn' || a.state === 'expired' || a.state === 'in_force') {
    return a.state === 'in_force' && new Date(a.valid_until).getTime() <= now ? 'expired' : a.state;
  }
  return a.in_force && new Date(a.valid_until).getTime() > now ? 'in_force' : 'expired';
}

/** What a failed ACTION means to the owner. In every case nothing was recorded. */
export function explainActionError(err: unknown, fallback: string): { text: string; status: number; code: string | null } {
  if (!(err instanceof ConditionApiError)) return { text: fallback, status: 0, code: null };
  const text = err.status === 401 ? 'Your session ended before this was recorded. Nothing was saved — sign in again and repeat it.'
    : err.status === 0 ? 'Weespas could not be reached, so nothing was recorded. Your entries are kept — try again.'
    : err.status === 429 ? 'Too many requests. Nothing was recorded — wait a minute and try again.'
    : err.status === 403 ? 'Only the owner of this listing can do this. Nothing was recorded.'
    : err.status === 503 || err.status === 504 ? `${err.message} Nothing was recorded — try again.`
    : err.message;
  return { text, status: err.status, code: err.code };
}

const pad = (n: number) => String(n).padStart(2, '0');
/** A local calendar day `days` from now as YYYY-MM-DD (for a date input's min / max / default). */
export function dayFromNow(days: number, now: Date = new Date()): string {
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() + days);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
/** The END of a local calendar day as an ISO instant with its zone (what "valid until <date>" means to a person). */
export function endOfDayIso(day: string): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  if (!m) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}
