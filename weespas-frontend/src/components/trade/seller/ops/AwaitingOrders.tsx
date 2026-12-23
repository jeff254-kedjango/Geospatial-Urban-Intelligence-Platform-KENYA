// AwaitingOrders — the orders waiting for THIS shop's acceptance (closed-shop acceptance, shop-operations.md §9.7;
// Owner instruction of 2026-12-20), shown first in the Orders section, each with its countdown and the two things
// the shop can do: Accept (the existing fulfilment move placed → accepted, `sales.fulfilment.update`) or Decline
// (the existing cancellation with a reason, `sales.order.cancel`). The list is re-asked every 15 s and on focus;
// whatever the server answers — a refusal after the deadline included — is what is shown.
import React, { useState } from 'react';
import { useToast } from '../../../../context/ToastContext';
import { useAwaitingShopOrders, useShopOrderAction } from '../../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { CANCEL_REASON_MAX, CANCEL_REASON_MIN, OPS_PERMISSION, type ShopOrder } from '../../../../api/shopOperations';
import BuyerContact from '../../ops/BuyerContact';
import AcceptanceStatus from '../../ops/AcceptanceStatus';
import { OpsRefusal } from '../../ops/OpsRefusal';
import { formatMoney, methodLabel, permits } from '../../ops/opsText';
import { formatWhen } from '../team/teamText';
import '../../ops/acceptance.css';

interface Props {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
  onOpen: (orderId: string) => void;
}

const AwaitingCard: React.FC<Props & { order: ShopOrder; onElapsed: () => void }> = ({ session, shopId, mine, order, onOpen, onElapsed }) => {
  const { toast } = useToast();
  const action = useShopOrderAction(session, shopId, order.id);
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState('');
  const canFulfil = permits(mine, OPS_PERMISSION.fulfilmentUpdate) && order.allowed_transitions.includes('accepted');
  const canCancel = permits(mine, OPS_PERMISSION.orderCancel) && order.allowed_transitions.includes('cancelled');
  const busy = action.isPending;
  const trimmed = reason.trim();
  const reasonId = `acc-decline-${order.id}`;

  return (
    <li className="acc-card acc-card--awaiting" data-testid="awaiting-order" data-order-id={order.id}>
      <AcceptanceStatus acceptance={order.acceptance} viewer="shop" onElapsed={onElapsed} bare />
      <p className="acc-queue__meta">
        <strong><BuyerContact order={order} /></strong>{' · '}{order.line_count} line{order.line_count === 1 ? '' : 's'}
        {' · '}{formatMoney(order.total_cents, order.currency)}{' · '}{methodLabel(order.fulfilment_method)}
        {' · '}placed {formatWhen(order.created_at)}
      </p>
      <div className="acc-actions">
        {canFulfil && (
          <button type="button" className="acc-btn acc-btn--primary" disabled={busy} data-testid="awaiting-accept"
                  onClick={() => action.mutate({ kind: 'move', to: 'accepted' },
                    { onSuccess: () => toast.success('Order accepted. It continues as a normal order.') })}>
            {busy && !declining ? 'Accepting…' : 'Accept the order'}
          </button>
        )}
        {canCancel && !declining && (
          <button type="button" className="acc-btn acc-btn--danger" disabled={busy}
                  data-testid="awaiting-decline-open" onClick={() => setDeclining(true)}>
            Decline…
          </button>
        )}
        <button type="button" className="acc-btn acc-btn--ghost" onClick={() => onOpen(order.id)} data-testid="awaiting-open">
          See the order
        </button>
      </div>
      {!canFulfil && !canCancel && (
        <p className="acc-card__fine">Your role here does not include accepting or declining orders — ask a manager.</p>
      )}
      {canCancel && declining && (
        <form className="acc-form" aria-label="Decline the order" data-testid="awaiting-decline-form"
              onSubmit={(e) => {
                e.preventDefault();
                action.mutate({ kind: 'cancel', reason: trimmed },
                  { onSuccess: () => { toast.success('Order declined. The customer has been told.'); setDeclining(false); setReason(''); } });
              }}>
          <label htmlFor={reasonId}>
            Reason <span className="acc-card__fine">(required, {CANCEL_REASON_MIN}–{CANCEL_REASON_MAX} characters — shown to the customer)</span>
          </label>
          <textarea id={reasonId} required minLength={CANCEL_REASON_MIN} maxLength={CANCEL_REASON_MAX} value={reason}
                    disabled={busy} autoFocus onChange={(e) => setReason(e.target.value)} data-testid="awaiting-decline-reason" />
          <div className="acc-actions">
            <button type="submit" className="acc-btn acc-btn--danger" disabled={busy || trimmed.length < CANCEL_REASON_MIN}
                    data-testid="awaiting-decline-confirm">
              {busy ? 'Declining…' : 'Decline the order'}
            </button>
            <button type="button" className="acc-btn acc-btn--ghost" disabled={busy} onClick={() => setDeclining(false)}>Keep it</button>
          </div>
        </form>
      )}
      {action.isError && <OpsRefusal error={action.error} lead="Nothing was changed." />}
    </li>
  );
};

const AwaitingOrders: React.FC<Props> = (props) => {
  const awaiting = useAwaitingShopOrders(props.session, props.shopId);
  // the server filters (?awaiting=true); the screen shows only what the server itself calls "awaiting"
  const rows = (awaiting.data?.items ?? []).filter((o) => o.acceptance?.state === 'awaiting');
  // a refusal of the same route is shown once, by the full list below ("Couldn’t load the orders.")
  if (awaiting.isError || rows.length === 0) return null;
  return (
    <section className="acc-queue" aria-labelledby="acc-queue-h" data-testid="awaiting-orders">
      <h3 id="acc-queue-h" className="acc-queue__title">
        Waiting for your acceptance ({rows.length})
      </h3>
      <p className="acc-queue__lead">
        These were placed while your shop is closed. Accept each one before its timer runs out — otherwise it is
        cancelled automatically, its stock is released and the customer is told.
      </p>
      <ul className="acc-queue__list">
        {rows.map((o) => (
          <AwaitingCard key={o.id} {...props} order={o} onElapsed={() => { void awaiting.refetch(); }} />
        ))}
      </ul>
    </section>
  );
};

export default AwaitingOrders;
