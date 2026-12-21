// The product shape the trade page's product cards draw (2026-12-20), normalised from the Quick Buys and Flash Sales
// answers — one card component (TradeProductCard) for both surfaces.
import type { FlashSaleItem, QuickBuyItem } from '../../api/commerce';

/** The fields a product card needs, normalised from either product surface. */
export interface TradeProduct {
  id: string;
  shopId: string;
  sellerId: string;
  title: string;
  shopName: string | null;
  thumbnail: string | null;
  distanceM: number | null;
  priceCents: number;
  /** The price before the offer (struck through when higher), e.g. a flash sale's reference. */
  listPriceCents: number;
  currency: string;
  pricingMode: 'fixed' | 'bargain';
  hasVariants: boolean;
  /** A short badge over the picture (e.g. "−40%"). */
  badge?: string | null;
}

export function fromQuickBuy(i: QuickBuyItem): TradeProduct {
  return {
    id: i.id, shopId: i.shop_id, sellerId: i.seller_id, title: i.title, shopName: i.shop_name, thumbnail: i.thumbnail_url,
    distanceM: i.distance_m, priceCents: i.price_cents, listPriceCents: i.price_cents, currency: i.currency,
    pricingMode: i.pricing_mode, hasVariants: !!i.has_variants,
  };
}

export function fromFlashSale(i: FlashSaleItem): TradeProduct {
  return {
    id: i.id, shopId: i.shop_id, sellerId: i.seller_id, title: i.title, shopName: i.shop_name, thumbnail: i.thumbnail_url,
    distanceM: i.distance_m, priceCents: i.flash_price_cents,
    listPriceCents: i.reference_cents > i.flash_price_cents ? i.reference_cents : i.flash_price_cents,
    currency: i.currency, pricingMode: i.pricing_mode, hasVariants: !!i.has_variants,
    badge: i.discount_percent > 0 ? `−${i.discount_percent}%` : null,
  };
}
