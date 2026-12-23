// Who bought — as a shop's members see it for a transaction (Owner direction of 2026-12-22): the buyer's NAME and a
// PARTLY HIDDEN phone number. The number is masked by the server (Weespas, where it lives); the full number is never
// sent to this screen for an order, so there is nothing here to reveal, copy or call.
import React from 'react';
import type { ShopOrder } from '../../../api/shopOperations';
import '../follow/follow.css';

interface Props {
  order: Pick<ShopOrder, 'buyer_contact' | 'buyer_name'>;
  /** What to say when no name is known. */
  fallback?: string;
  /** In a table cell: the number on its own line under the name (the column stays narrow). */
  stacked?: boolean;
}

const BuyerContact: React.FC<Props> = ({ order, fallback = 'A customer', stacked = false }) => {
  const name = order.buyer_contact?.name || order.buyer_name || fallback;
  const phone = order.buyer_contact?.phone_masked ?? null;
  return (
    <span className={`ops__buyer${stacked ? ' ops__buyer--stacked' : ''}`} data-testid="buyer-contact">
      <span data-testid="buyer-name">{name}</span>
      {phone ? (
        <>
          <span className="ops__buyer-sep" aria-hidden="true">{' · '}</span>
          <span className="team__sr">, phone number partly hidden: </span>
          <span className="ops__buyer-phone" data-testid="buyer-phone-masked" title="Partly hidden phone number">{phone}</span>
        </>
      ) : null}
    </span>
  );
};

export default BuyerContact;
