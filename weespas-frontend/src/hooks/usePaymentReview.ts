// Payments under manual review (staff/admin). Mirrors useFlagReviews: gated on isStaffOrAdmin(user) AND a token,
// so nobody else ever fires a 403 against these staff-only endpoints.
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../context/AuthContext';
import { isStaffOrAdmin } from '../utils/roles';
import {
  closePaymentReview,
  fetchPaymentsUnderReview,
  recheckPayment,
  type PaymentReviewPage,
} from '../api/paymentReview';

const LIST_KEY = ['payment-review', 'list'];

export function usePaymentsUnderReview() {
  const { token, user, isAuthenticated } = useAuth();
  return useQuery<PaymentReviewPage, Error>({
    queryKey: LIST_KEY,
    queryFn: () => fetchPaymentsUnderReview(token!),
    enabled: !!token && isAuthenticated && isStaffOrAdmin(user),
    staleTime: 30_000,
    retry: 1,
  });
}

/** Ask the payment provider again about one payment; the list is refreshed whatever the answer. */
export function useRecheckPayment() {
  const { token } = useAuth();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => recheckPayment(token!, id),
    onSettled: () => { qc.invalidateQueries({ queryKey: LIST_KEY }); },
  });
}

/** Record that no payment was found for it. */
export function useClosePaymentReview() {
  const { token } = useAuth();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => closePaymentReview(token!, id),
    onSettled: () => { qc.invalidateQueries({ queryKey: LIST_KEY }); },
  });
}
