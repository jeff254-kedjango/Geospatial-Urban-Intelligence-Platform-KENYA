// BasketPanel — the ONE basket / "Your order" panel of Commerce (2026-12-20, extracted from the storefront's
// ShopOrdering). The storefront's order panel and the app-wide floating cart's dialog render this same component,
// driven by the same hook (useShopBasket), so a basket looks and behaves the same wherever it is opened.
//
// PRICES ARE THE SERVER'S: every price, offer and total shown is the one in the latest answer; the panel sends an
// item and a quantity, never a price or a total. Checkout sends an Idempotency-Key: a retry after a lost answer
// returns the same order instead of placing a second one; a definite refusal, or any change to what is asked
// (basket, method, note), makes the next attempt a new action with a new key. NO PAYMENT IS TAKEN, and the panel
// says so where a person could assume otherwise.
//
// The shared atoms live here too — Price (the effective price with the list price struck through) and Stepper
// (− n + over the SERVER's quantity) — so the storefront cards, the trade page cards and the basket lines never
// carry a second copy.
import React, { useState } from 'react';
import { Link } from 'react-router';
import { useAbandonBasket } from '../../../hooks/useShopOperations';
import type { CommerceSession } from '../../../api/commerce';
import {
  problemLines, type BasketLine, type FulfilmentMethod, type FulfilmentOffer, type ShopOrder,
} from '../../../api/shopOperations';
import TrustedImage from '../../ui/TrustedImage';
import RadarLoader from '../../ui/RadarLoader';
import { OpsRefusal } from '../ops/OpsRefusal';
import { MY_ORDERS_PATH, myOrderPath } from '../ops/opsPaths';
import { basketProblemLabel, formatMoney, methodLabel, offerTerms } from '../ops/opsText';
import { Price, Stepper } from './atoms';

import type { ShopBasketState } from './useShopBasket';

export { Price, Stepper };

const BasketLineRow: React.FC<{ line: BasketLine; currency: string; busy: boolean; onSet: (line: BasketLine, quantity: number) => void }> = ({ line, currency, busy, onSet }) => {
  const name = `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}`;
  return (
    <li className="st-line" data-testid="basket-line" data-line-id={line.line_id} data-problem={line.problem ?? ''}>
      <div className="st-line__thumb">
        <TrustedImage src={line.media_url} alt="" aria-hidden="true" fallback={<span aria-hidden="true">{line.title.slice(0, 1)}</span>} />
      </div>
      <div className="st-line__main">
        <p className="st-line__name">{line.title}</p>
        {line.variant_name && <p className="st-line__sub">{line.variant_name}</p>}
        {line.offer && <p className="st-line__offer" data-testid="basket-line-offer">{offerTerms(line.offer, currency)}</p>}
        {line.assisted && <p className="st-line__sub">Set by the shop for you</p>}
        {line.problem && <p className="st-line__problem" role="alert" data-testid="basket-line-problem">{basketProblemLabel(line.problem)}</p>}
        <div className="st-line__row">
          <Stepper size="sm" quantity={line.quantity} busy={busy} name={name} onSet={(q) => onSet(line, q)} />
          <span className="st-line__total" data-testid="basket-line-total">{formatMoney(line.line_total_cents, currency)}</span>
        </div>
        <span className="st-line__unit" data-testid="basket-line-unit">
          <Price list={line.list_price_cents} effective={line.unit_price_cents} currency={currency} /> each
        </span>
      </div>
      <button type="button" className="st-line__remove" disabled={busy} onClick={() => onSet(line, 0)} data-testid="basket-line-remove" aria-label={`Remove ${name}`}>
        ×
      </button>
    </li>
  );
};

/** The placed order, kept in the panel: the customer stays where they are and opens the order when they want. */
export const OrderPlaced: React.FC<{ order: ShopOrder; replayed: boolean; onDone: () => void }> = ({ order, replayed, onDone }) => (
  <div className="st-placed" role="status" data-testid="order-placed">
    <span className="st-placed__mark" aria-hidden="true">✓</span>
    <h3>{replayed ? 'This order was already placed' : 'Order placed'}</h3>
    <p>The shop has your order. No payment was taken — Weespas does not collect money for shop orders yet.</p>
    <div className="st-placed__actions">
      <Link to={myOrderPath(order.id)} className="st-btn st-btn--primary" data-testid="order-placed-open">Track this order</Link>
      <button type="button" className="st-btn st-btn--ghost" onClick={onDone}>Keep shopping</button>
    </div>
  </div>
);

interface BasketPanelProps {
  session: CommerceSession;
  shopId: string;
  /** The shop's stated ways of receiving an order, used until the basket answer (which carries them) arrives. */
  fulfilment?: FulfilmentOffer;
  state: ShopBasketState;
  /** Heading of the panel ("Your order" on the storefront; the shop's name in the floating cart). */
  title?: React.ReactNode;
  /** A notice shown above the checkout button (e.g. the shop is closed) — the slot other surfaces fill. */
  notice?: React.ReactNode;
  /** What the empty state invites the customer to do. */
  emptyHint?: string;
  /** id of the note field (unique per page: the floating cart shows several panels). */
  noteId?: string;
  /** id of the panel heading (the storefront's is `st-order-h`; the floating cart gives each panel its own). */
  headingId?: string;
}

/** The basket's lines, totals and the whole checkout (or the placed order once it is placed). */
export const BasketPanel: React.FC<BasketPanelProps> = ({ session, shopId, fulfilment, state, title = 'Your order', notice, emptyHint, noteId = 'checkout-note', headingId = 'st-order-h' }) => {
  if (state.placed) {
    return <OrderPlaced order={state.placed.order} replayed={state.placed.replayed} onDone={() => state.setPlaced(null)} />;
  }
  return <OrderForm session={session} shopId={shopId} fulfilment={fulfilment} state={state} title={title} notice={notice}
                    emptyHint={emptyHint} noteId={noteId} headingId={headingId} />;
};

const OrderForm: React.FC<BasketPanelProps & { headingId: string; noteId: string }> = ({ session, shopId, fulfilment: fallback, state, title, notice, emptyHint, noteId, headingId }) => {
  const { basket, busy, set, onOrdered, checkout, idem } = state;
  const abandon = useAbandonBasket(session, shopId);
  const [method, setMethod] = useState<FulfilmentMethod | ''>('');
  const [note, setNote] = useState('');
  const mine = basket.data;
  const fulfilment = mine?.fulfilment ?? fallback;
  const offered: FulfilmentMethod[] = [];
  if (fulfilment?.collection_offered) offered.push('collection');
  if (fulfilment?.delivery_offered) offered.push('delivery');
  const chosenMethod = method && offered.includes(method) ? method : offered.length === 1 ? offered[0] : '';
  const working = busy || abandon.isPending;
  const blocked = problemLines(checkout.error);
  const lines = mine?.lines ?? [];
  const count = lines.reduce((n, l) => n + l.quantity, 0);
  const radioName = `fulfilment-method-${headingId}`;

  const place = (e: React.FormEvent) => {
    e.preventDefault();
    if (!chosenMethod) return;
    checkout.mutate(
      { body: { fulfilment_method: chosenMethod, ...(note.trim() ? { customer_note: note.trim() } : {}) }, idempotencyKey: idem.current() },
      {
        onSuccess: (answer) => { idem.settle(); setNote(''); onOrdered(answer.result, !!answer.replayed); },
        onError: (error) => idem.settle(error),
      },
    );
  };

  return (
    <section className="st-order" aria-labelledby={headingId} data-testid="basket" data-shop-id={shopId}>
      <header className="st-order__head">
        <h2 id={headingId}>{title}</h2>
        {lines.length > 0 && (
          <button type="button" className="st-link" disabled={working} data-testid="basket-clear"
                  onClick={() => { idem.settle(); checkout.reset(); abandon.mutate(); }}>
            Clear
          </button>
        )}
      </header>
      {basket.isLoading && <p className="st-order__state" role="status"><RadarLoader size="sm" decorative inline />Loading your basket…</p>}
      {basket.isError && <OpsRefusal error={basket.error} lead="Couldn’t load your basket." />}
      {abandon.isError && <OpsRefusal error={abandon.error} lead="The basket was not emptied." />}
      {mine && lines.length === 0 && (
        <div className="st-order__empty" role="status" data-testid="basket-empty">
          <span className="st-order__empty-mark" aria-hidden="true">+</span>
          <p>Your basket here is empty.</p>
          <p className="st-muted">{emptyHint ?? 'Add items from the menu to start an order.'}</p>
        </div>
      )}
      {mine && lines.length > 0 && (
        <>
          <ul className="st-order__lines" data-testid="basket-lines">
            {lines.map((l) => (
              <BasketLineRow key={`${l.line_id}:${l.quantity}`} line={l} currency={mine.currency} busy={working}
                             onSet={(line, quantity) => set(line.listing_id, line.variant_id, quantity)} />
            ))}
          </ul>
          <dl className="st-order__totals" data-testid="basket-totals">
            <div><dt>Subtotal · {count} item{count === 1 ? '' : 's'}</dt><dd data-testid="basket-subtotal">{formatMoney(mine.subtotal_cents, mine.currency)}</dd></div>
            <div><dt>Offers</dt><dd data-testid="basket-discount">{mine.discount_cents ? formatMoney(-mine.discount_cents, mine.currency) : '—'}</dd></div>
            <div className="st-order__total"><dt>Total</dt><dd data-testid="basket-total">{formatMoney(mine.total_cents, mine.currency)}</dd></div>
          </dl>

          <form className="st-order__form" onSubmit={place} aria-label="Place the order" data-testid="checkout-form">
            <fieldset className="st-segment">
              <legend>How will you receive it?</legend>
              {offered.length === 0 && <span className="st-muted">This shop states no way of receiving an order.</span>}
              <div className="st-segment__options">
                {offered.map((m) => (
                  <label key={m} className={`st-segment__option${chosenMethod === m ? ' st-segment__option--on' : ''}`}>
                    <input type="radio" name={radioName} value={m} checked={chosenMethod === m} disabled={working}
                           onChange={() => { idem.settle(); setMethod(m); }} />
                    {methodLabel(m)}
                  </label>
                ))}
              </div>
            </fieldset>
            <label className="st-field">
              <span>Note to the shop <em>(optional)</em></span>
              <textarea id={noteId} maxLength={500} rows={2} value={note} disabled={working}
                        onChange={(e) => { idem.settle(); setNote(e.target.value); }} />
            </label>
            {notice && <div className="st-order__notice" data-testid="basket-notice">{notice}</div>}
            <button type="submit" className="st-btn st-btn--primary st-btn--block" disabled={working || !chosenMethod} data-testid="basket-checkout">
              {checkout.isPending ? 'Placing the order…' : <>Place the order <span className="st-btn__amount">{formatMoney(mine.total_cents, mine.currency)}</span></>}
            </button>
            <p className="st-order__fine" role="note" data-testid="checkout-payment-note">
              Placing the order takes no payment: Weespas does not collect or record money for shop orders yet.
              Prices and totals are the shop’s, recalculated now and fixed when the order is placed. A basket reserves nothing.
            </p>
            {checkout.isError && <OpsRefusal error={checkout.error} lead="No order was placed." />}
            {blocked.length > 0 && (
              <ul className="st-order__blocked" data-testid="checkout-problem-lines">
                {blocked.map((p) => {
                  const line = lines.find((l) => l.line_id === p.line_id);
                  return <li key={p.line_id}>{line ? `${line.title}${line.variant_name ? ` — ${line.variant_name}` : ''}` : 'A line'}: {basketProblemLabel(p.problem)}</li>;
                })}
              </ul>
            )}
          </form>
        </>
      )}
      <Link to={MY_ORDERS_PATH} className="st-order__orders" data-testid="nav-my-orders">My orders</Link>
    </section>
  );
};

export default BasketPanel;
