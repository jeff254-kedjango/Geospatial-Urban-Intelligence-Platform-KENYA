// The phone's navigation (2026-12-20): a floating bottom dock — Home · Trade · [Menu] · Saved · Account — whose
// current tab is marked, and a centre button that opens the services as a full-screen sheet (the phone's
// "mega menu"; never a dropdown). The sheet is a modal dialog: focus in, Tab kept in, Escape / scrim / close
// button close it, the page behind does not scroll, focus returns to the button.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import MobileBottomNav from './MobileBottomNav';
import { mockApi, renderWithAuth } from '../../test-utils/authHarness';

vi.mock('../../api/insar', async (orig) => ({ ...(await orig<typeof import('../../api/insar')>()), openInsarRiskMap: vi.fn() }));
import { openInsarRiskMap } from '../../api/insar';

beforeEach(() => {
  localStorage.clear();
  mockApi({});
  // instant close (no exit animation) so the tests need no timers
  const noop = () => undefined;
  window.matchMedia = ((q: string) => ({ matches: q.includes('reduce'), media: q, addEventListener: noop, removeEventListener: noop })) as unknown as typeof window.matchMedia;
});
afterEach(() => { document.body.style.overflow = ''; });

describe('MobileBottomNav — the dock', () => {
  it('Home, Trade, Menu, Saved, Login (anonymous); the current tab is marked as the page', () => {
    renderWithAuth(<MobileBottomNav favoriteCount={3} />, { route: '/' });
    const nav = screen.getByRole('navigation', { name: 'Mobile navigation' });
    expect(within(nav).getAllByRole('link').map((a) => a.textContent)).toEqual(['Home', 'Trade', '3Saved', 'Login']);
    expect(within(nav).getByRole('link', { name: 'Home' })).toHaveAttribute('aria-current', 'page');
    expect(within(nav).getByRole('link', { name: 'Trade' })).not.toHaveAttribute('aria-current');
    expect(within(nav).getByRole('button', { name: 'Open menu' })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Login' })).toHaveAttribute('href', '/login');
  });

  it('the storefront counts as Trade', () => {
    renderWithAuth(<MobileBottomNav />, { route: '/shop/@mama-mboga' });
    expect(screen.getByRole('link', { name: 'Trade' })).toHaveAttribute('aria-current', 'page');
  });
});

describe('MobileBottomNav — the menu sheet (the phone mega menu)', () => {
  it('opens as a modal dialog with every service as a tile, focus inside; Escape closes and returns focus', async () => {
    renderWithAuth(<MobileBottomNav />, { route: '/agents' });
    const fab = screen.getByRole('button', { name: 'Open menu' });
    await userEvent.click(fab);
    const sheet = screen.getByRole('dialog', { name: 'Menu' });
    expect(sheet).toHaveAttribute('aria-modal', 'true');
    expect(within(sheet).getByRole('button', { name: 'Close menu' })).toHaveFocus();
    expect(document.body.style.overflow).toBe('hidden');
    const services = within(sheet).getByRole('navigation', { name: 'Services' });
    expect(Array.from(services.querySelectorAll('.msheet__tile')).map((el) => el.querySelector('strong')?.textContent))
      .toEqual(['InSAR', 'Agents', 'Customer Care', 'Quick Message']);           // anonymous: no trade entries
    expect(within(sheet).getByText('Karibu Weespas')).toBeInTheDocument();
    expect(within(sheet).getByRole('link', { name: 'Sign Up' })).toHaveAttribute('href', '/register');
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Menu' })).not.toBeInTheDocument());
    expect(fab).toHaveFocus();
    expect(document.body.style.overflow).toBe('');
  });

  it('Tab stays inside the sheet', async () => {
    renderWithAuth(<MobileBottomNav />);
    await userEvent.click(screen.getByRole('button', { name: 'Open menu' }));
    const sheet = screen.getByRole('dialog', { name: 'Menu' });
    for (let i = 0; i < 30; i += 1) {
      await userEvent.tab();
      expect(sheet.contains(document.activeElement)).toBe(true);
    }
  });

  it('a tile does what it says: InSAR opens the risk map; the scrim closes the sheet', async () => {
    renderWithAuth(<MobileBottomNav />);
    await userEvent.click(screen.getByRole('button', { name: 'Open menu' }));
    await userEvent.click(screen.getByTestId('mobile-menu-insar'));
    expect(openInsarRiskMap).toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Menu' })).not.toBeInTheDocument());
  });

  it('on the home page the sheet offers the map view of the listings', async () => {
    const onMapToggle = vi.fn();
    renderWithAuth(<MobileBottomNav onMapToggle={onMapToggle} />, { route: '/' });
    await userEvent.click(screen.getByRole('button', { name: 'Open menu' }));
    await userEvent.click(screen.getByTestId('mobile-menu-mapview'));
    expect(onMapToggle).toHaveBeenCalledTimes(1);
  });
});
