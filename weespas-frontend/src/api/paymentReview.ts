// Payments the reconciliation sweep could not resolve with the payment provider ("manual review") — staff side.
//
// Mirrors src/api/flagReviews.ts: `fetchJson` + Bearer header; every endpoint is staff/admin-gated server-side
// (weespas/routers/staff.py). Nothing here credits a payment by itself: "re-check" asks the provider again and the
// server settles only on the provider's confirmation; "close" records that no payment was found.
import { fetchJson, API_BASE_URL } from './config';

const authHeaders = (token: string) => ({ Authorization: `Bearer ${token}` });

export interface PaymentUnderReview {
  id: string;
  user_id: string;
  tier: string;
  amount_kes: number;
  phone_hint: string | null;            // the last four digits — enough to find it on the statement
  merchant_request_id: string | null;
  checkout_request_id: string | null;
  provider_result_code: number | null;  // the provider's last answer, when it gave one
  status: string;
  created_at: string | null;
  last_checked_at: string | null;
  can_recheck: boolean;                 // false: the provider's id was never stored — nothing to ask with
}

export interface PaymentReviewPage {
  total: number;
  skip: number;
  limit: number;
  items: PaymentUnderReview[];
}

export type RecheckOutcome =
  | 'granted' | 'still_pending' | 'query_error' | 'duplicate' | 'grant_failed' | 'no_provider_id';

export interface RecheckResult {
  id: string;
  outcome: RecheckOutcome;
  credited: boolean;
}

export async function fetchPaymentsUnderReview(token: string): Promise<PaymentReviewPage> {
  return fetchJson<PaymentReviewPage>(`${API_BASE_URL}/staff/billing/manual-review?limit=50`, {
    headers: authHeaders(token),
  });
}

export async function recheckPayment(token: string, id: string): Promise<RecheckResult> {
  return fetchJson<RecheckResult>(`${API_BASE_URL}/staff/billing/manual-review/${encodeURIComponent(id)}/recheck`, {
    method: 'POST',
    headers: authHeaders(token),
  });
}

export async function closePaymentReview(token: string, id: string): Promise<{ id: string; status: string }> {
  return fetchJson<{ id: string; status: string }>(
    `${API_BASE_URL}/staff/billing/manual-review/${encodeURIComponent(id)}/close`,
    { method: 'POST', headers: authHeaders(token) },
  );
}
