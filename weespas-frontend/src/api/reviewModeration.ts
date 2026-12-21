// Review moderation and disputes (M13 / WP-C13, AC-C13-2) — the Commerce routes of commerce/routers/review_moderation.py.
//
// OD-38 / Q-06 are OPEN Owner decisions; the server implements their safe default (docs/commerce/review-moderation.md):
// a report hides nothing (the review stays shown, marked "under review"); a platform moderator decides hide / keep
// with a REQUIRED reason, which the server appends to the business's audit log; the party a decision went against may
// dispute it once; another moderator records the outcome. No response names who reported, who reviewed or who
// moderated — except the moderators' own audit trail.
import { apiBase, commerceFetch, type CommerceSession } from './commerce';

export type ReportReason = 'abusive' | 'false_or_misleading' | 'personal_information' | 'spam' | 'other';
export type Decision = 'hide' | 'keep';
export type Outcome = 'upheld' | 'overturned';
export type CaseView = 'open' | 'disputed' | 'decided';

export const REPORT_REASONS: { value: ReportReason; label: string }[] = [
  { value: 'abusive', label: 'Abusive or a personal attack' },
  { value: 'false_or_misleading', label: 'False or misleading' },
  { value: 'personal_information', label: 'Shares personal information' },
  { value: 'spam', label: 'Spam or advertising' },
  { value: 'other', label: 'Something else' },
];

export interface ReportOut {
  id: string;
  review_id: string;
  case_id: string;
  reason: ReportReason;
  created_at: string;
  review_state: 'under_review';
}

export interface ModeratedReview {
  id: string;
  seller_id: string;
  shop_id: string;
  shop_name: string | null;
  rating: number;
  body: string | null;
  created_at: string;
  verified: boolean;
  basis: 'verified_purchase' | null;
}

export interface DisputeOut {
  id: string;
  case_id: string;
  opened_role: 'reviewer' | 'shop';
  statement: string;
  opened_at: string;
  respond_by: string;
  respond_by_basis: string;
  state: 'open' | 'resolved';
  outcome: Outcome | null;
  outcome_reason: string | null;
  resolved_at: string | null;
}

export interface AuditEntry {
  id: string;
  event: 'review_moderation_decided' | 'review_dispute_resolved' | string;
  actor: string;
  actor_kind: string;
  created_at: string;
  detail: Record<string, unknown>;
}

export interface ModerationCase {
  id: string;
  state: 'open' | 'decided';
  opened_at: string;
  report_count: number;
  report_reasons: Partial<Record<ReportReason, number>>;
  review: ModeratedReview;
  review_visible: boolean;
  decision: Decision | null;
  decision_reason: string | null;
  decided_at: string | null;
  dispute: DisputeOut | null;
}

export interface ModerationCaseDetail extends ModerationCase {
  reports: { reason: ReportReason; note: string | null; created_at: string }[];
  audit: AuditEntry[];
  decided_by_me: boolean;
}

export interface MyCase {
  id: string;
  my_roles: ('reviewer' | 'shop' | 'reporter')[];
  state: 'open' | 'decided';
  opened_at: string;
  review: ModeratedReview;
  review_visible: boolean;
  decision: Decision | null;
  decision_reason: string | null;
  decided_at: string | null;
  dispute: DisputeOut | null;
  can_dispute: boolean;
}

/** A refused moderation request: the HTTP status and the server's fixed code (e.g. ``already-reported``). */
export class ModerationRequestError extends Error {
  constructor(public status: number, public code: string) {
    super(`${status} ${code}`);
    this.name = 'ModerationRequestError';
  }
}

async function call<T>(session: CommerceSession, path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const response = await commerceFetch(`${apiBase(session.commerce_url)}${path}`, {
    method: init?.method ?? 'GET',
    headers: {
      Authorization: `Bearer ${session.token}`,
      ...(init?.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
  }, 'omit');
  if (!response.ok) {
    let code = response.statusText || 'error';
    try {
      const body = await response.json();
      const detail = body?.detail;
      if (typeof detail === 'string') code = detail;
      else if (detail && typeof detail === 'object' && typeof detail.code === 'string') code = detail.code;
      else if (Array.isArray(detail)) code = 'invalid';
    } catch { /* not JSON: keep the status text */ }
    throw new ModerationRequestError(response.status, code);
  }
  return response.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const reportReview = (session: CommerceSession, reviewId: string, reason: ReportReason, note?: string) =>
  call<ReportOut>(session, `/reviews/${enc(reviewId)}/reports`, {
    method: 'POST', body: note && note.trim() ? { reason, note } : { reason },
  });

export const getMyModeration = (session: CommerceSession) =>
  call<{ items: MyCase[] }>(session, '/me/review-moderation');

export const openDispute = (session: CommerceSession, caseId: string, statement: string) =>
  call<DisputeOut>(session, `/me/review-moderation/${enc(caseId)}/dispute`, { method: 'POST', body: { statement } });

export const listModerationCases = (session: CommerceSession, view: CaseView) =>
  call<{ view: CaseView; items: ModerationCase[] }>(session, `/moderation/review-cases?view=${enc(view)}`);

export const getModerationCase = (session: CommerceSession, caseId: string) =>
  call<ModerationCaseDetail>(session, `/moderation/review-cases/${enc(caseId)}`);

export const decideModerationCase = (session: CommerceSession, caseId: string, decision: Decision, reason: string) =>
  call<ModerationCaseDetail>(session, `/moderation/review-cases/${enc(caseId)}/decision`, {
    method: 'POST', body: { decision, reason },
  });

export const resolveDispute = (session: CommerceSession, disputeId: string, outcome: Outcome, reason: string) =>
  call<ModerationCaseDetail>(session, `/moderation/review-disputes/${enc(disputeId)}/outcome`, {
    method: 'POST', body: { outcome, reason },
  });

/** What a refusal means to the person who caused it — a fixed code is never shown raw. */
export function moderationErrorText(error: unknown): string {
  const code = error instanceof ModerationRequestError ? error.code : '';
  switch (code) {
    case 'own-review': return 'You cannot report your own review.';
    case 'already-reported': return 'You have already reported this review. A moderator will look at it.';
    case 'already-decided': return 'Another moderator has already decided this case.';
    case 'already-disputed': return 'This decision has already been disputed.';
    case 'already-resolved': return 'This dispute already has a recorded outcome.';
    case 'not-decided': return 'Nothing has been decided yet.';
    case 'decision-not-against-you': return 'Only the person a decision went against can dispute it.';
    case 'decider-cannot-adjudicate': return 'You made this decision, so another moderator must record the outcome of its dispute.';
    case 'party-cannot-adjudicate': return 'You opened this dispute, so you cannot record its outcome.';
    case 'not-found': return 'This review or case is no longer available.';
    default: return 'Something went wrong. Please try again.';
  }
}
