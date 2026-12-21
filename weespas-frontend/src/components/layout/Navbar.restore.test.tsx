// The navbar while a returning visitor's stored sign-in is being restored (round 5, 2026-12-20: "the navbar could
// shift when a returning customer's login was restored"). Until /auth/me answers, the bar keeps the SIGNED-IN shape
// with invisible, inert placeholders — no Login / Sign Up flash — so nothing moves when the answer arrives. The browser
// measurement is e2e/storefront-defects.e2e.cjs D6.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import Navbar from './Navbar';
import { mockApi, renderWithAuth, VERIFIED_USER } from '../../test-utils/authHarness';

let release: () => void = () => undefined;

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('Navbar — restoring a stored sign-in', () => {
  it('holds the signed-in shape (placeholders, no Login / Sign Up) until the server answers, then shows the account', async () => {
    localStorage.setItem('weespas_token', 'stored-token');
    const answered = new Promise<void>((r) => { release = r; });
    mockApi({
      'GET /auth/me': async () => { await answered; return { body: VERIFIED_USER }; },
      'GET /favorites/me': () => ({ body: [] }),
      'GET /notifications': () => ({ body: { items: [], unread: 0, next_cursor: null } }),
      'GET /notifications/unread-count': () => ({ body: { unread: 0 } }),
    });
    const { container } = renderWithAuth(<Navbar />);
    expect(screen.queryByRole('link', { name: 'Login' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Sign Up' })).not.toBeInTheDocument();
    const reserved = container.querySelectorAll('.navbar__reserve');
    expect(reserved.length).toBeGreaterThanOrEqual(3);          // saved, bell, Trade + account
    reserved.forEach((el) => {
      expect(el).toHaveAttribute('aria-hidden', 'true');
      expect(el.querySelector('a, button, [tabindex]')).toBeNull();      // inert: nothing to tab to
    });
    release();
    await waitFor(() => expect(screen.getByTestId('navbar-trade')).toBeInTheDocument());
    expect(container.querySelectorAll('.navbar__reserve')).toHaveLength(0);
  });

  it('a visitor without a stored sign-in gets the signed-out bar at once (nothing reserved)', () => {
    mockApi({});
    const { container } = renderWithAuth(<Navbar />);
    expect(screen.getAllByRole('link', { name: 'Login' }).length).toBeGreaterThan(0);
    expect(container.querySelectorAll('.navbar__reserve')).toHaveLength(0);
  });

  it('a stored sign-in the server refuses ends in the signed-out bar', async () => {
    localStorage.setItem('weespas_token', 'dead-token');
    mockApi({ 'GET /auth/me': () => ({ status: 401, body: { detail: 'Invalid token' } }) });
    const { container } = renderWithAuth(<Navbar />);
    await waitFor(() => expect(screen.getAllByRole('link', { name: 'Login' }).length).toBeGreaterThan(0));
    expect(container.querySelectorAll('.navbar__reserve')).toHaveLength(0);
  });
});
