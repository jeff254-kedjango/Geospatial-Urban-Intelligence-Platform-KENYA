// A seller's shops in a STABLE order — oldest branch first (then id). The storefront service returns a seller's shops
// in no particular order (round 5, 2026-12-20: the same visitor's default branch changed between visits — a shop row
// the database had rewritten came back last), and the first one is the page's default branch and the crumb's name.
import type { PublicStorefront } from '../../../api/commerce';

export function orderedShops(storefront: PublicStorefront | undefined | null): PublicStorefront['shops'] {
  return [...(storefront?.shops ?? [])].sort((a, b) =>
    (a.shop.created_at ?? '').localeCompare(b.shop.created_at ?? '') || a.shop.id.localeCompare(b.shop.id));
}
