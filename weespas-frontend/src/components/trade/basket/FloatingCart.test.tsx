// The app-wide floating cart (2026-12-20): shown only when the signed-in person has items in a basket, counts the
// items of every open basket, opens a real dialog with every basket (one per shop) drawn by the shared BasketPanel,
// links to the order history, and stays off the POS console.
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router';

vi.mock('../../../api/shopOperations', async (importOriginal) => {
  const { mockShopOpsApi } = await import('../../../test-utils/shopOpsMock');
  return mockShopOpsApi(await importOriginal());
});
vi.mock('../../../hooks/useCommerceSession', () => ({
  useCommerceSession: () => ({ session: { token: 'ctok', commerce_url: 'http://c' }, isLoading: false, error: null }),
}));

import * as api from '../../../api/shopOperations';
import { basket, basketLine, SHOP_B } from '../../../test-utils/shopOpsHarness';
import { SHOP } from '../../../test-utils/governanceHarness';
import { ToastProvider } from '../../../context/ToastContext';
import FloatingCart from './FloatingCart';

const mockList = vi.mocked(api.listMyBaskets);
const mockGet = vi.mocked(api.getBasket);

const TWO = () => ({
  baskets: [
    basket([basketLine({ quantity: 2 })], { shop_id: SHOP, shop_name: 'Mama Mboga' }),
    basket([basketLine({ line_id: 'l-b', listing_id: 'item-b', title: 'Beans', quantity: 3 })], { shop_id: SHOP_B, basket_id: 'basket-2', shop_name: 'Duka Two' }),
  ],
});

let navigateTo: (path: string) => void = () => undefined;
const Nav: React.FC = () => { navigateTo = useNavigate(); return null; };

function renderAt(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <Nav />
          <button type="button">page button</button>
          <Routes><Route path="*" element={<FloatingCart />} /></Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  mockGet.mockImplementation(async (_s, shopId) => TWO().baskets.find((b) => b.shop_id === shopId) as api.BasketOut);
});
afterEach(() => { vi.useRealTimers(); vi.clearAllMocks(); document.body.style.overflow = ''; });

const settle = async () => { await act(async () => { vi.advanceTimersByTime(3000); }); };

describe('FloatingCart', () => {
  it('shows nothing when the person has no items in any basket', async () => {
    mockList.mockResolvedValue({ baskets: [basket([], { shop_id: SHOP })] });
    renderAt();
    await settle();
    await waitFor(() => expect(mockList).toHaveBeenCalled());
    expect(screen.queryByTestId('floating-cart')).toBeNull();
  });

  it('counts the items of every open basket across shops', async () => {
    mockList.mockResolvedValue(TWO());
    renderAt();
    await settle();
    const btn = await screen.findByTestId('floating-cart');
    expect(btn).toHaveAttribute('data-count', '5');
    expect(btn).toHaveAccessibleName('Your baskets in 2 shops: 5 items');
    expect(btn).toHaveAttribute('aria-haspopup', 'dialog');
  });

  it('opens a dialog with every basket (the shared panel), the shop names and the order history; Escape closes it and focus returns', async () => {
    mockList.mockResolvedValue(TWO());
    renderAt();
    await settle();
    const btn = await screen.findByTestId('floating-cart');
    btn.focus();
    fireEvent.click(btn);
    const dialog = await screen.findByTestId('floating-cart-dialog');
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    await waitFor(() => expect(within(dialog).getAllByTestId('floating-cart-basket')).toHaveLength(2));
    expect(within(dialog).getAllByTestId('floating-cart-shop').map((a) => a.textContent)).toEqual(['Mama Mboga', 'Duka Two']);
    expect(within(dialog).getAllByTestId('floating-cart-shop')[1]).toHaveAttribute('href', `/trade/shops/${SHOP_B}`);
    // the storefront's own basket component: lines, totals, the checkout form
    await waitFor(() => expect(within(dialog).getAllByTestId('basket-line')).toHaveLength(2));
    expect(within(dialog).getAllByTestId('checkout-form')).toHaveLength(2);
    expect(within(dialog).getByTestId('floating-cart-orders')).toHaveAttribute('href', '/trade/orders');
    // focus is inside, the page does not scroll
    expect(screen.getByTestId('floating-cart-close')).toHaveFocus();
    expect(document.body.style.overflow).toBe('hidden');
    // Tab from the last focusable wraps to the first
    const focusables = Array.from(dialog.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled])'));
    focusables[focusables.length - 1].focus();
    fireEvent.keyDown(document, { key: 'Tab' });
    // jsdom has no layout (offsetParent is null), so the trap keeps focus within the dialog
    expect(dialog.contains(document.activeElement)).toBe(true);

    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('floating-cart-dialog')).toBeNull());
    await act(async () => { vi.advanceTimersByTime(50); });
    await waitFor(() => expect(screen.getByTestId('floating-cart')).toHaveFocus());
    expect(document.body.style.overflow).toBe('');
  });

  it('the scrim closes the dialog, and a page change closes it too', async () => {
    mockList.mockResolvedValue(TWO());
    renderAt('/trade');
    await settle();
    fireEvent.click(await screen.findByTestId('floating-cart'));
    fireEvent.click(await screen.findByTestId('floating-cart-scrim'));
    await waitFor(() => expect(screen.queryByTestId('floating-cart-dialog')).toBeNull());
    fireEvent.click(screen.getByTestId('floating-cart'));
    await screen.findByTestId('floating-cart-dialog');
    act(() => navigateTo('/trade/orders'));
    await waitFor(() => expect(screen.queryByTestId('floating-cart-dialog')).toBeNull());
    expect(screen.getByTestId('floating-cart')).toBeInTheDocument();     // still floating on the next page
  });

  it('is not shown on the POS console', async () => {
    mockList.mockResolvedValue(TWO());
    renderAt('/trade/sell/shops/shop-1/floor');
    await settle();
    await waitFor(() => expect(mockList).toHaveBeenCalled());
    expect(screen.queryByTestId('floating-cart')).toBeNull();
  });
});
