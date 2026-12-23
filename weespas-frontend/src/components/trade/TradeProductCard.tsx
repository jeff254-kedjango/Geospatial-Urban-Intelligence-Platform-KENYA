// TradeProductCard — the ONE product card of the trade page's product surfaces (Quick Buys and Flash Sales),
// 2026-12-20. It replaces QuickBuyCard and FlashSaleCard (two cards doing the same job) and is drawn in the
// storefront's visual language (storefront.css `.st-card`, `.st-price`, `.st-add`, the shared Stepper), so /trade and
// /shop/<id> read as one commerce.
//
// "Buy" puts the item in the SHOP's basket (M9) — the same basket the storefront and the floating cart show:
//   * a fixed-price item without variants → one tap adds one (the quantity builds on the server's line); once it is
//     in a basket the button becomes the storefront's − n + stepper;
//   * an item sold in variants → "Choose" opens the shop (a variant must be chosen there — the card cannot);
//   * a bargain item → "Bargain" opens the shop to negotiate (a bargain needs an opening offer; no basket line).
// The legacy single-listing order (openOrder) is no longer used from these cards. Prices shown are the server's;
// the basket recalculates them (a live flash price included — services/pricing.py) and nothing is paid.
import React from 'react';
import TrustedImage from '../ui/TrustedImage';
import Icon from '../ui/Icon';
import { formatDistance } from '../../api/commerce';
import type { TradeProduct } from './tradeProduct';
import { Price, Stepper } from './basket/atoms';

interface TradeProductCardProps {
  product: TradeProduct;
  /** How many of it are in the caller's basket now (0 ⇒ the Buy button). */
  quantity: number;
  busy: boolean;
  onBuy: (p: TradeProduct) => void;
  onSetQuantity: (p: TradeProduct, quantity: number) => void;
  onOpenShop: (sellerId: string) => void;
  /** data-testid of the card (kept per surface so the browser specs can tell them apart). */
  testId: string;
}

const TradeProductCard: React.FC<TradeProductCardProps> = ({ product: p, quantity, busy, onBuy, onSetQuantity, onOpenShop, testId }) => {
  const basketable = p.pricingMode === 'fixed' && !p.hasVariants;
  const meta = [p.shopName, p.distanceM != null ? formatDistance(p.distanceM).replace(' away', '') : null].filter(Boolean).join(' · ');
  return (
    <li className="st-card tp-card" data-testid={testId} data-item-id={p.id} data-shop-id={p.shopId}>
      <button type="button" className="tp-card__open" onClick={() => onOpenShop(p.sellerId)}
              aria-label={`${p.title}${p.shopName ? ` — open ${p.shopName}` : ' — open the shop'}`}>
        <span className="st-card__media tp-card__media">
          <TrustedImage src={p.thumbnail} alt="" aria-hidden="true" loading="lazy"
                        fallback={<span className="st-card__media-fallback" aria-hidden="true">{p.title.slice(0, 1).toUpperCase()}</span>} />
          {p.badge && <span className="st-card__badge tp-card__badge"><Icon name="bolt" size={11} /> {p.badge}</span>}
        </span>
      </button>
      <div className="st-card__body tp-card__body">
        <h3 className="st-card__title tp-card__title" title={p.title}>{p.title}</h3>
        {meta && <p className="tp-card__meta" title={meta}>{meta}</p>}
        <div className="st-card__foot tp-card__foot">
          <Price list={p.listPriceCents} effective={p.priceCents} currency={p.currency} />
          {basketable && quantity > 0
            ? <Stepper size="sm" quantity={quantity} busy={busy} name={p.title} onSet={(q) => onSetQuantity(p, q)} />
            : (
              <button
                type="button"
                className="st-add tp-card__buy"
                disabled={busy}
                onClick={() => (basketable ? onBuy(p) : onOpenShop(p.sellerId))}
                aria-label={basketable ? `Buy ${p.title} — add to your basket` : p.hasVariants ? `Choose a variant of ${p.title} in the shop` : `Bargain for ${p.title} in the shop`}
                aria-busy={busy || undefined}
                data-testid="trade-buy"
              >
                {basketable ? <><Icon name="cart" size={13} /> Buy</> : p.hasVariants ? 'Choose' : 'Bargain'}
              </button>
            )}
        </div>
      </div>
    </li>
  );
};

const TradeProductCardMemo = React.memo(TradeProductCard);
export default TradeProductCardMemo;
