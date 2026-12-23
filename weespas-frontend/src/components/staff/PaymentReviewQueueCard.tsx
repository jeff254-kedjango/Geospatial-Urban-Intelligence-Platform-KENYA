import React, { useState } from 'react';
import { useClosePaymentReview, usePaymentsUnderReview, useRecheckPayment } from '../../hooks/usePaymentReview';
import { formatDate } from '../../utils/format';
import type { PaymentUnderReview, RecheckOutcome } from '../../api/paymentReview';
import './FlagReviewQueueCard.css';
import RadarLoader from '../ui/RadarLoader';

const OUTCOME_COPY: Record<RecheckOutcome, string> = {
  granted: 'The provider confirmed the payment. The customer has been credited.',
  still_pending: 'The provider does not confirm this payment. Nothing was credited.',
  query_error: 'The provider could not be reached. Nothing was changed — try again later.',
  duplicate: 'This payment was already settled.',
  grant_failed: 'The provider confirmed the payment, but the credit could not be applied yet. Try again shortly.',
  no_provider_id: 'There is no provider reference to ask with. Compare it with the M-Pesa statement.',
};

/**
 * Payments that need a person (staff dashboard). The reconciliation sweep asks the payment provider about a pending
 * M-Pesa payment for up to three days; what it could not resolve — or what has no provider reference to ask with —
 * lands here. A staff member compares it with the M-Pesa statement and either asks the provider again ("Check with
 * provider": the customer is credited ONLY if the provider confirms) or records that no payment was found.
 * Nothing on this card credits a payment by itself.
 */
const PaymentReviewQueueCard: React.FC = () => {
  const { data, isLoading, isError } = usePaymentsUnderReview();
  const recheck = useRecheckPayment();
  const close = useClosePaymentReview();
  const [expanded, setExpanded] = useState<string | null>(null);
  const [confirmClose, setConfirmClose] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ id: string; text: string } | null>(null);

  if (isError) {
    return (
      <section className="chart-card chart-card--error">
        <h3 className="chart-card__title">Payments to review</h3>
        <p>Couldn't load the payments that need a review right now.</p>
      </section>
    );
  }

  const items: PaymentUnderReview[] = data?.items ?? [];
  const busy = recheck.isPending || close.isPending;

  const onRecheck = (p: PaymentUnderReview) => {
    setNotice(null);
    recheck.mutate(p.id, {
      onSuccess: (r) => setNotice({ id: p.id, text: OUTCOME_COPY[r.outcome] ?? 'Checked.' }),
      onError: () => setNotice({ id: p.id, text: "We couldn't check this payment right now. Nothing was changed." }),
    });
  };

  const onClose = (p: PaymentUnderReview) => {
    setNotice(null);
    close.mutate(p.id, {
      onSuccess: () => { setConfirmClose(null); setNotice({ id: p.id, text: 'Recorded as not paid.' }); },
      onError: () => setNotice({ id: p.id, text: "We couldn't record that right now. Nothing was changed." }),
    });
  };

  return (
    <section className="chart-card flagq" aria-label="Payments to review">
      <div className="flagq__head">
        <h3 className="chart-card__title">Payments to review</h3>
      </div>
      <p className="chart-card__sub">
        M-Pesa payments we could not confirm with the provider automatically. Compare each with the M-Pesa
        statement. A customer is credited only when the provider confirms the payment.
      </p>
      {notice && <p className="flagq__note" role="status">{notice.text}</p>}

      {isLoading ? (
        <div className="flagq__empty"><RadarLoader size="sm" decorative inline />Loading…</div>
      ) : items.length === 0 ? (
        <div className="flagq__empty">No payments need a review ✨</div>
      ) : (
        <ul className="flagq__list">
          {items.map((p) => (
            <li key={p.id} className="flagq__item flagq__item--open">
              <button
                type="button"
                className="flagq__row"
                onClick={() => setExpanded(expanded === p.id ? null : p.id)}
                aria-expanded={expanded === p.id}
              >
                <span className="flagq__main">
                  <span className="flagq__badge">KES {p.amount_kes}</span>
                  <span className="flagq__bldg">{p.tier}</span>
                  <span className="flagq__aoi">phone {p.phone_hint ?? 'unknown'}</span>
                </span>
                <span className="flagq__meta">
                  <span className="flagq__time">started {formatDate(p.created_at ?? undefined)}</span>
                </span>
              </button>

              {expanded === p.id && (
                <div className="flagq__detail">
                  <dl className="flagq__facts">
                    <div><dt>Provider reference</dt><dd>{p.checkout_request_id ?? 'never received'}</dd></div>
                    <div><dt>Merchant request</dt><dd>{p.merchant_request_id ?? '—'}</dd></div>
                    <div>
                      <dt>Provider's last answer</dt>
                      <dd>{p.provider_result_code == null ? 'none' : `code ${p.provider_result_code} (not paid)`}</dd>
                    </div>
                    <div><dt>Last checked</dt><dd>{formatDate(p.last_checked_at ?? undefined)}</dd></div>
                  </dl>
                  <div className="flagq__actions">
                    {p.can_recheck ? (
                      <button
                        type="button"
                        className="btn btn-primary flagq__seen-btn"
                        onClick={() => onRecheck(p)}
                        disabled={busy}
                      >
                        {recheck.isPending ? 'Checking…' : 'Check with provider'}
                      </button>
                    ) : (
                      <span className="flagq__seen-tag">No provider reference — check the M-Pesa statement</span>
                    )}
                    {confirmClose === p.id ? (
                      <>
                        <button type="button" className="btn btn-secondary" onClick={() => onClose(p)} disabled={busy}>
                          {close.isPending ? 'Recording…' : 'Confirm: no payment found'}
                        </button>
                        <button type="button" className="btn btn-ghost" onClick={() => setConfirmClose(null)} disabled={busy}>
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button type="button" className="btn btn-ghost" onClick={() => setConfirmClose(p.id)} disabled={busy}>
                        No payment found
                      </button>
                    )}
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
};

export default PaymentReviewQueueCard;
