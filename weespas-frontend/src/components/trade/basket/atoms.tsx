// The basket's shared atoms (2026-12-21): Price (the effective price, the list price struck through) and Stepper
// (− n + over the SERVER's quantity). One copy for the storefront cards, the basket lines (BasketPanel re-exports
// them) and the trade page's product cards — kept in a module of their own so the trade page can draw them without
// loading the shop-operations client before its first paint.
import React from 'react';
import { formatMoney } from '../ops/money';
import '../storefront/storefront.css';

export const Price: React.FC<{ list: number; effective: number; currency: string }> = ({ list, effective, currency }) => (
  <span className="st-price" data-testid="item-price">
    <strong>{formatMoney(effective, currency)}</strong>
    {effective !== list && <> <s>{formatMoney(list, currency)}</s></>}
  </span>
);

/** − n + for a quantity the SERVER's basket holds. "+" sends n + 1, "−" sends n − 1 (0 removes the line). */
export const Stepper: React.FC<{ quantity: number; busy: boolean; name: string; onSet: (q: number) => void; size?: 'sm' }> = ({ quantity, busy, name, onSet, size }) => (
  <span className={`st-stepper${size ? ` st-stepper--${size}` : ''}`} data-testid="stepper">
    <button type="button" disabled={busy} onClick={() => onSet(quantity - 1)} aria-label={`One less ${name}`} data-testid="stepper-less">−</button>
    <output aria-live="polite" aria-label={`Quantity of ${name}`} data-testid="stepper-quantity">{quantity}</output>
    <button type="button" disabled={busy} onClick={() => onSet(quantity + 1)} aria-label={`One more ${name}`} data-testid="stepper-more">+</button>
  </span>
);
