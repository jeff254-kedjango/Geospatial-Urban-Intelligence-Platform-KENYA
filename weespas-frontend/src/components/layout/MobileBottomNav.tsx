/* ==========================================================================
   MOBILE BOTTOM NAV — the floating dock (≤ 768px; 2026-12-20)
   A rounded bar floating above the screen's edge, in the shell colour:
   Home · Trade · [Menu] · Saved · Account. The current tab opens into a soft pill
   with its label and a dot; the centre button rises out of a notch and opens the
   phone's "mega menu" — a full-screen sheet, never a dropdown (MobileMenuSheet).
   ========================================================================== */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { useAuth } from '../../context/AuthContext';
import Icon from '../ui/Icon';
import type { ViewMode } from '../ui/ViewToggle';
import MobileMenuSheet from './MobileMenuSheet';
import './MobileBottomNav.css';

interface MobileBottomNavProps {
  favoriteCount?: number;
  viewMode?: ViewMode;
  /** On the home page: list ⇄ map (offered as a tile in the menu sheet). */
  onMapToggle?: () => void;
}

type IconName = React.ComponentProps<typeof Icon>['name'];

interface Tab {
  key: string;
  to: string;
  icon: IconName;
  label: string;
  active: boolean;
  count?: number;
}

const CLOSE_MS = 220;

const MobileBottomNav: React.FC<MobileBottomNavProps> = ({ favoriteCount = 0, viewMode = 'list', onMapToggle }) => {
  const { pathname } = useLocation();
  const { isAuthenticated } = useAuth();
  const [open, setOpen] = useState(false);
  const [closing, setClosing] = useState(false);
  const fabRef = useRef<HTMLButtonElement>(null);
  const timer = useRef<number | null>(null);

  const close = useCallback(() => {
    setOpen(false);
    const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      fabRef.current?.focus();
      return;
    }
    setClosing(true);
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      setClosing(false);
      fabRef.current?.focus();
    }, CLOSE_MS);
  }, []);

  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);
  // A navigation closes the sheet.
  useEffect(() => { setOpen(false); setClosing(false); }, [pathname]);

  const tabs: Tab[] = [
    { key: 'home', to: '/', icon: 'home', label: 'Home', active: pathname === '/' && viewMode !== 'map' },
    { key: 'trade', to: '/trade', icon: 'store', label: 'Trade', active: /^\/(trade|shop|markets)(\/|$)/.test(pathname) },
    { key: 'saved', to: '/favorites', icon: 'heart', label: 'Saved', active: pathname.startsWith('/favorites'), count: favoriteCount },
    {
      key: 'account',
      to: isAuthenticated ? '/profile' : '/login',
      icon: 'user',
      label: isAuthenticated ? 'Account' : 'Login',
      active: pathname.startsWith('/profile') || pathname.startsWith('/login'),
    },
  ];

  const tab = (t: Tab) => (
    <Link
      key={t.key}
      to={t.to}
      className={`bottom-nav__tab${t.active ? ' bottom-nav__tab--active' : ''}`}
      aria-current={t.active ? 'page' : undefined}
      data-testid={`bottom-nav-${t.key}`}
    >
      <span className="bottom-nav__icon">
        <Icon name={t.icon} size={22} />
        {t.count !== undefined && t.count > 0 && (
          <span className="bottom-nav__badge">{t.count > 9 ? '9+' : t.count}</span>
        )}
      </span>
      <span className="bottom-nav__label">{t.label}</span>
    </Link>
  );

  return (
    <>
      <nav className="bottom-nav" aria-label="Mobile navigation">
        {tabs.slice(0, 2).map(tab)}
        <span className="bottom-nav__fab-slot">
          <button
            ref={fabRef}
            type="button"
            className={`bottom-nav__fab${open ? ' bottom-nav__fab--open' : ''}`}
            onClick={() => (open ? close() : setOpen(true))}
            aria-label="Open menu"
            aria-haspopup="dialog"
            aria-expanded={open}
            data-icon-motion="menu"
            data-testid="bottom-nav-menu"
          >
            <Icon name={open ? 'x' : 'apps'} size={24} />
          </button>
          <span className="bottom-nav__fab-label" aria-hidden="true">Menu</span>
        </span>
        {tabs.slice(2).map(tab)}
      </nav>
      <MobileMenuSheet open={open} closing={closing} onClose={close} onMapToggle={onMapToggle} />
    </>
  );
};

export default MobileBottomNav;
