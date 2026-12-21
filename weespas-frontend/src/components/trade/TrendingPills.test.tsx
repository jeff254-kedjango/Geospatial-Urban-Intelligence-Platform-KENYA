import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

vi.mock('../../hooks/useTrending', () => ({ useTrending: vi.fn() }));

import { useTrending } from '../../hooks/useTrending';
import type { CommerceSession, TrendingProductCard } from '../../api/commerce';
import TrendingPills from './TrendingPills';

const mockTrending = vi.mocked(useTrending);
const SESSION: CommerceSession = { token: 't', commerce_url: 'http://c' };
const card = (i: number): TrendingProductCard => ({
  listing_id: `l${i}`, seller_id: `sel${i}`, title: `Nyama ${i}`, price_cents: 35000, currency: 'KES', category: 'butchery',
  property_uuid: null, distance_m: 300 + i, boost_tier: 'mtaa', image_url: null,
});
const slate = (cards: TrendingProductCard[]) =>
  ({ data: { cards, visible_slots: 6, slot_seconds: 12, poll_seconds: 60, active_count: cards.length } }) as unknown as ReturnType<typeof useTrending>;

afterEach(() => { vi.clearAllMocks(); });

describe('TrendingPills — Trending near you as pills (2026-12-20)', () => {
  it('shows every boosted product of the locality as a pill, labelled Boosted, in a scroller with prev / next', () => {
    mockTrending.mockReturnValue(slate([card(1), card(2), card(3)]));
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={vi.fn()} />);
    const row = screen.getByTestId('trending-pills-row');
    expect(within(row).getAllByTestId('trending-pill')).toHaveLength(3);
    expect(screen.getByText('Boosted')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next trending products' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous trending products' })).toBeInTheDocument();
    expect(within(row).getAllByTestId('trending-pill')[0]).toHaveAccessibleName(/Nyama 1, .*Boosted\. Open the shop\./);
  });

  it('a pill opens the seller’s shop', () => {
    const onSelect = vi.fn();
    mockTrending.mockReturnValue(slate([card(1), card(2)]));
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={onSelect} />);
    fireEvent.click(screen.getAllByTestId('trending-pill')[1]);
    expect(onSelect).toHaveBeenCalledWith('sel2');
  });

  it('a repeat further down starts with other products (offset)', () => {
    mockTrending.mockReturnValue(slate([card(1), card(2), card(3)]));
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={vi.fn()} offset={2} />);
    expect(screen.getAllByTestId('trending-pill')[0]).toHaveTextContent('Nyama 3');
  });

  it('keeps its height with one honest line when no boost reaches the locality (no collapsing strip)', () => {
    mockTrending.mockReturnValue(slate([]));
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={vi.fn()} />);
    expect(screen.getByTestId('trending-pills-quiet')).toHaveTextContent(/no shop is boosting/);
    expect(screen.queryByTestId('trending-pills-row')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Next trending products' })).toBeNull();
  });

  it('while deferred it asks for nothing and holds the row with skeleton pills', () => {
    mockTrending.mockReturnValue({ data: undefined } as unknown as ReturnType<typeof useTrending>);
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={vi.fn()} deferred />);
    expect(mockTrending).toHaveBeenCalledWith(null, 0, 0);
    expect(screen.getByTestId('trending-pills-row').querySelectorAll('.tr-pill--skeleton')).toHaveLength(4);
  });

  it('reserves its row with skeleton pills while loading', () => {
    mockTrending.mockReturnValue({ data: undefined } as unknown as ReturnType<typeof useTrending>);
    render(<TrendingPills session={SESSION} lat={0} lng={0} onSelectSeller={vi.fn()} />);
    expect(screen.getByTestId('trending-pills-row').querySelectorAll('.tr-pill--skeleton')).toHaveLength(4);
  });
});
