/* ==========================================================================
   MOBILE MENU SHEET — the phone's "mega menu" (2026-12-20)
   Not a dropdown: a full-height sheet that rises from the bottom dock's centre
   button. A greeting, every service as a colourful tile (the same entries as the
   desktop mega menu, plus the trade shortcuts), the theme, the account and the
   contact line. A modal dialog: focus moves in and stays in, Escape / the scrim /
   the close button close it, the page behind does not scroll, and focus returns
   to the button that opened it.
   ========================================================================== */

import React, { useEffect, useRef } from 'react';
import { Link, useLocation, useNavigate } from 'react-router';
import { useAuth } from '../../context/AuthContext';
import { openInsarRiskMap } from '../../api/insar';
import { useRoleApplicationBadge } from '../../hooks/useRoleApplicationBadge';
import Icon from '../ui/Icon';
import ThemeSwitch from '../ui/ThemeSwitch';
import './MobileMenuSheet.css';

type Hue = 'blue' | 'amber' | 'lime' | 'teal' | 'violet' | 'emerald' | 'rose';
type IconName = React.ComponentProps<typeof Icon>['name'];

interface Tile {
  key: string;
  icon: IconName;
  title: string;
  copy: string;
  hue: Hue;
  to?: string;
  onSelect?: () => void;
}

interface MobileMenuSheetProps {
  open: boolean;
  closing: boolean;
  onClose: () => void;
  /** On the home page: switch the listings between list and map. */
  onMapToggle?: () => void;
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';

function firstName(name: string | null | undefined): string | null {
  const first = name?.trim().split(/\s+/)[0];
  return first ? first : null;
}

const MobileMenuSheet: React.FC<MobileMenuSheetProps> = ({ open, closing, onClose, onMapToggle }) => {
  const { isAuthenticated, user, token } = useAuth();
  const { data: appBadge } = useRoleApplicationBadge();
  const pending = (appBadge?.agent_pending ?? 0) + (appBadge?.staff_pending ?? 0);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); return; }
      if (e.key !== 'Tab' || !panelRef.current) return;
      const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = prev;
    };
  }, [open, onClose]);

  if (!open && !closing) return null;

  const quickMessage = () => {
    onClose();
    const go = () => document.getElementById('contact-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    if (document.getElementById('contact-form')) {
      window.setTimeout(go, 50);
    } else {
      navigate('/#contact-form');
      window.setTimeout(go, 120);
    }
  };

  const tiles: Tile[] = [
    { key: 'insar', icon: 'map', title: 'InSAR', copy: 'Is your building sinking?', hue: 'blue',
      onSelect: () => { onClose(); void openInsarRiskMap(token, navigate); } },
    ...(isAuthenticated ? [
      { key: 'trade', icon: 'store' as IconName, title: 'Trade', copy: 'What’s selling near you', hue: 'amber' as Hue, to: '/trade' },
      { key: 'sell', icon: 'plus' as IconName, title: 'Sell on Weespas', copy: 'Open a shop, list your stock', hue: 'lime' as Hue, to: '/trade/sell' },
      { key: 'orders', icon: 'bag' as IconName, title: 'My orders', copy: 'Follow what you ordered', hue: 'rose' as Hue, to: '/trade/orders' },
    ] : []),
    ...(pathname === '/' && onMapToggle ? [
      { key: 'mapview', icon: 'compass' as IconName, title: 'Map view', copy: 'See homes on the map', hue: 'teal' as Hue,
        onSelect: () => { onClose(); onMapToggle(); } },
    ] : []),
    { key: 'agents', icon: 'user', title: 'Agents', copy: 'Verified property experts', hue: 'emerald', to: '/agents' },
    { key: 'care', icon: 'supportAgent', title: 'Customer Care', copy: '24-hour help and reports', hue: 'violet', to: '/customer-care' },
    { key: 'message', icon: 'edit', title: 'Quick Message', copy: 'We reply within 24 hours', hue: 'teal', onSelect: quickMessage },
  ];

  const name = isAuthenticated ? firstName(user?.name) : null;

  return (
    <div className={`msheet${closing ? ' msheet--closing' : ''}`}>
      <div className="msheet__scrim" aria-hidden="true" onClick={onClose} />
      <div ref={panelRef} className="msheet__panel" role="dialog" aria-modal="true" aria-labelledby="msheet-title"
           data-testid="mobile-menu">
        <span className="msheet__handle" aria-hidden="true" />
        <header className="msheet__head">
          <div>
            <p className="msheet__hello">{name ? `Habari, ${name}` : 'Karibu Weespas'}</p>
            <h2 id="msheet-title" className="msheet__title">Menu</h2>
          </div>
          <button ref={closeRef} type="button" className="msheet__close" onClick={onClose} aria-label="Close menu"
                  data-icon-motion="close">
            <Icon name="x" size={22} />
          </button>
        </header>

        <nav className="msheet__tiles" aria-label="Services">
          {tiles.map((t, i) => {
            const body = (
              <>
                <span className="msheet__tile-icon" aria-hidden="true"><Icon name={t.icon} size={22} /></span>
                <span className="msheet__tile-text">
                  <strong>{t.title}</strong>
                  <em>{t.copy}</em>
                </span>
              </>
            );
            const style = { ['--msheet-i' as string]: i } as React.CSSProperties;
            return t.to ? (
              <Link key={t.key} to={t.to} className={`msheet__tile msheet__tile--${t.hue}`} style={style} onClick={onClose}
                    data-testid={`mobile-menu-${t.key}`}>{body}</Link>
            ) : (
              <button key={t.key} type="button" className={`msheet__tile msheet__tile--${t.hue}`} style={style} onClick={t.onSelect}
                      data-testid={`mobile-menu-${t.key}`}>{body}</button>
            );
          })}
        </nav>

        <section className="msheet__row" aria-label="Theme">
          <span className="msheet__row-label">Theme</span>
          <ThemeSwitch variant="inline" />
        </section>

        <section className="msheet__account" aria-label="Account">
          {isAuthenticated ? (
            <Link to="/profile" className="msheet__account-link" onClick={onClose}>
              <Icon name="user" size={20} />
              <span>Profile</span>
              {pending > 0 && <span className="msheet__badge" aria-label={`${pending} pending applications`}>{pending > 9 ? '9+' : pending}</span>}
              <Icon name="chevronRight" size={18} className="msheet__chev" />
            </Link>
          ) : (
            <div className="msheet__auth">
              <Link to="/login" className="msheet__btn" onClick={onClose}>Login</Link>
              <Link to="/register" className="msheet__btn msheet__btn--cta" onClick={onClose}>Sign Up</Link>
            </div>
          )}
        </section>

        <footer className="msheet__foot">
          <a href="tel:+254713083378">+254 713 083 378</a>
          <span aria-hidden="true">·</span>
          <a href="mailto:hello@weespas.com">hello@weespas.com</a>
        </footer>
      </div>
    </div>
  );
};

export default MobileMenuSheet;
