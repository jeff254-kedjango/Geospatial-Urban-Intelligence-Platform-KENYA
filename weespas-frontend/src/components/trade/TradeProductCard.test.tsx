import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import TradeProductCard from './TradeProductCard';
import { fromFlashSale, fromQuickBuy, type TradeProduct } from './tradeProduct';
import type { FlashSaleItem, QuickBuyItem } from '../../api/commerce';

const quick = (over: Partial<QuickBuyItem> = {}): QuickBuyItem => ({
  id: 'l1', shop_id: 'sh1', seller_id: 'sel1', shop_name: 'Mama Mboga', shop_category: 'general', title: 'Sukuma',
  price_cents: 5000, currency: 'KES', thumbnail_url: null, distance_m: 420, pricing_mode: 'fixed', bucket: 'near', ...over,
});
const flash = (over: Partial<FlashSaleItem> = {}): FlashSaleItem => ({
  id: 'l2', shop_id: 'sh2', seller_id: 'sel2', shop_name: 'Sneaker Hub', shop_category: 'shoes', title: 'Air Jordan',
  flash_price_cents: 10000, reference_cents: 100000, discount_percent: 90, currency: 'KES', thumbnail_url: null,
  expires_at: '2026-12-20T13:00:00Z', distance_m: 9000, pricing_mode: 'fixed', ...over,
});

function setup(product: TradeProduct, quantity = 0) {
  const handlers = { onBuy: vi.fn(), onSetQuantity: vi.fn(), onOpenShop: vi.fn() };
  render(<ul><TradeProductCard product={product} quantity={quantity} busy={false} testId="card" {...handlers} /></ul>);
  return handlers;
}

describe('TradeProductCard — one card for Quick Buys and Flash Sales (2026-12-20)', () => {
  it('Buy on a fixed-price item puts it in the shop basket (no legacy order)', () => {
    const h = setup(fromQuickBuy(quick()));
    fireEvent.click(screen.getByTestId('trade-buy'));
    expect(h.onBuy).toHaveBeenCalledWith(expect.objectContaining({ id: 'l1', shopId: 'sh1' }));
    expect(h.onOpenShop).not.toHaveBeenCalled();
  });

  it('once in the basket it shows the storefront stepper, which sets the quantity', () => {
    const h = setup(fromQuickBuy(quick()), 2);
    expect(screen.queryByTestId('trade-buy')).toBeNull();
    expect(screen.getByTestId('stepper-quantity')).toHaveTextContent('2');
    fireEvent.click(screen.getByTestId('stepper-more'));
    expect(h.onSetQuantity).toHaveBeenCalledWith(expect.objectContaining({ id: 'l1' }), 3);
    fireEvent.click(screen.getByTestId('stepper-less'));
    expect(h.onSetQuantity).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'l1' }), 1);
  });

  it('an item sold in variants opens the shop to choose one', () => {
    const h = setup(fromQuickBuy(quick({ has_variants: true })));
    const btn = screen.getByTestId('trade-buy');
    expect(btn).toHaveTextContent('Choose');
    fireEvent.click(btn);
    expect(h.onOpenShop).toHaveBeenCalledWith('sel1');
    expect(h.onBuy).not.toHaveBeenCalled();
  });

  it('a bargain item opens the shop to negotiate', () => {
    const h = setup(fromQuickBuy(quick({ pricing_mode: 'bargain' })));
    fireEvent.click(screen.getByRole('button', { name: /Bargain for Sukuma/ }));
    expect(h.onOpenShop).toHaveBeenCalledWith('sel1');
    expect(h.onBuy).not.toHaveBeenCalled();
  });

  it('a flash deal shows the flash price, the reference struck through and the discount', () => {
    setup(fromFlashSale(flash()));
    const price = screen.getByTestId('item-price');
    expect(price.querySelector('strong')).toHaveTextContent(/100/);
    expect(price.querySelector('s')).toHaveTextContent(/1,000/);
    expect(screen.getByTestId('card')).toHaveTextContent('−90%');
  });

  it('names the shop and the distance; the picture opens the shop', () => {
    const h = setup(fromQuickBuy(quick()));
    const card = screen.getByTestId('card');
    expect(card).toHaveTextContent('Mama Mboga · 420 m');
    fireEvent.click(within(card).getByRole('button', { name: /Sukuma — open Mama Mboga/ }));
    expect(h.onOpenShop).toHaveBeenCalledWith('sel1');
  });
});
