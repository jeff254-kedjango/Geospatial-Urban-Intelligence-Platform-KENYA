// Review moderation hooks (M13 / WP-C13, AC-C13-2): the reporter's report, a party's cases and dispute, and platform
// moderation's queue / case / decision / outcome. Reads are react-query, keyed by the commerce base; every mutation
// refreshes exactly the reads it changes (the storefront's review list after a report, the queue and the case after a
// decision). UI-agnostic: components say what happened.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { CommerceSession } from '../api/commerce';
import {
  decideModerationCase, getModerationCase, getMyModeration, listModerationCases, openDispute, reportReview,
  resolveDispute,
  type CaseView, type Decision, type ModerationCaseDetail, type Outcome, type ReportReason,
} from '../api/reviewModeration';

const QUEUE = ['commerce', 'review-moderation', 'queue'] as const;
const CASE = ['commerce', 'review-moderation', 'case'] as const;
const MINE = ['commerce', 'review-moderation', 'mine'] as const;

/** The session a request runs on (every hook is disabled without one, so this throws only on a programming error). */
function need(session: CommerceSession | null): CommerceSession {
  if (!session) throw new Error('no Commerce session');
  return session;
}

export function useReportReview(session: CommerceSession | null, sellerId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ reviewId, reason, note }: { reviewId: string; reason: ReportReason; note?: string }) =>
      reportReview(need(session), reviewId, reason, note),
    onSuccess: () => {
      // the review is now marked "under review" in the storefront list
      qc.invalidateQueries({ queryKey: ['commerce', 'reviews', session?.commerce_url, sellerId] });
      qc.invalidateQueries({ queryKey: [...MINE, session?.commerce_url] });
    },
  });
}

export function useMyModeration(session: CommerceSession | null) {
  return useQuery({
    queryKey: [...MINE, session?.commerce_url],
    queryFn: () => getMyModeration(need(session)),
    enabled: !!session,
    staleTime: 15_000,
    retry: 1,
  });
}

export function useOpenDispute(session: CommerceSession | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ caseId, statement }: { caseId: string; statement: string }) =>
      openDispute(need(session), caseId, statement),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...MINE, session?.commerce_url] }),
  });
}

export function useModerationQueue(session: CommerceSession | null, view: CaseView) {
  return useQuery({
    queryKey: [...QUEUE, session?.commerce_url, view],
    queryFn: () => listModerationCases(need(session), view),
    enabled: !!session,
    staleTime: 10_000,
    retry: 1,
  });
}

export function useModerationCase(session: CommerceSession | null, caseId: string | null) {
  return useQuery({
    queryKey: [...CASE, session?.commerce_url, caseId],
    queryFn: () => getModerationCase(need(session), caseId as string),
    enabled: !!session && !!caseId,
    staleTime: 5_000,
    retry: 1,
  });
}

function useCaseWrite<V>(session: CommerceSession | null, write: (v: V) => Promise<ModerationCaseDetail>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: write,
    onSuccess: (detail) => {
      qc.setQueryData([...CASE, session?.commerce_url, detail.id], detail);
      qc.invalidateQueries({ queryKey: [...QUEUE, session?.commerce_url] });
    },
  });
}

export function useDecideCase(session: CommerceSession | null) {
  return useCaseWrite(session, ({ caseId, decision, reason }: { caseId: string; decision: Decision; reason: string }) =>
    decideModerationCase(need(session), caseId, decision, reason));
}

export function useResolveDispute(session: CommerceSession | null) {
  return useCaseWrite(session, ({ disputeId, outcome, reason }: { disputeId: string; outcome: Outcome; reason: string }) =>
    resolveDispute(need(session), disputeId, outcome, reason));
}
