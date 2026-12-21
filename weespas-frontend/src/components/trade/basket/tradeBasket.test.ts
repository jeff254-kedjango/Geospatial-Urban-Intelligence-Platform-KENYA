// The trade page's basket hook shares its cache with hooks/useShopOperations (the floating cart, the storefront):
// the key shapes must be identical, or a Buy would not refresh the floating cart (2026-12-21).
import { describe, expect, it } from 'vitest';
import { OPS_KEY } from '../../../hooks/useShopOperations';
import { opsKey, quantitiesOf } from './tradeBasket';
import { basket, basketLine } from '../../../test-utils/shopOpsHarness';

describe('tradeBasket', () => {
  it('uses the shop-operations cache key: OPS_KEY + the Commerce base + the parts', () => {
    const session = { token: 't', commerce_url: 'http://c' };
    expect(opsKey(session, 'me', 'baskets')).toEqual([...OPS_KEY, 'http://c', 'me', 'baskets']);
    expect(opsKey(session, 'me', 'basket', 'shop-1')).toEqual([...OPS_KEY, 'http://c', 'me', 'basket', 'shop-1']);
  });

  it('counts the quantity of each plain item across baskets; variant lines are the shop’s to show', () => {
    const q = quantitiesOf([
      basket([basketLine({ listing_id: 'a', variant_id: null, quantity: 2 }), basketLine({ line_id: 'v', listing_id: 'b', variant_id: 'var', quantity: 5 })]),
      basket([basketLine({ line_id: 'x', listing_id: 'a', variant_id: null, quantity: 1 })], { shop_id: 'shop-2' }),
    ]);
    expect(q.get('a')).toBe(3);
    expect(q.has('b')).toBe(false);
  });
});
