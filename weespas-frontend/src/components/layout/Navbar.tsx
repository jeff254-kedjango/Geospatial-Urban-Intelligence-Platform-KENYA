/* ==========================================================================
   NAVBAR — the floating dock (2026-12-20 navigation refresh)
   Desktop: one rounded, floating bar — logo, the unified search, a dock of icon
   buttons whose active item opens into a labelled pill, the Services trigger
   (the desktop MEGA MENU drops from it, unchanged in role), the theme switch,
   then the primary action (Trade) and the account. Mobile: a slim top bar —
   logo, search and notifications; everything else lives in the bottom dock and
   its full-screen services sheet (MobileBottomNav / MobileMenuSheet). The bar
   hides on mobile scroll-down.
   ========================================================================== */

import React, { useState, useEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router';
import { useAuth } from '../../context/AuthContext';
import { useFavorites } from '../../hooks/useFavorites';
import { useRoleApplicationBadge } from '../../hooks/useRoleApplicationBadge';
import Icon from '../ui/Icon';
import { LanguageSelector } from './LanguageSelector';
import { useI18n } from '../../i18n/I18nProvider';
import MegaMenu from './MegaMenu';
import NavbarSearch from './NavbarSearch';
import NotificationBell from './NotificationBell';
import ProfileMenu from './ProfileMenu';
import ThemeSwitch from '../ui/ThemeSwitch';
import './Navbar.css';

const Navbar: React.FC = () => {
  const { isAuthenticated, user, token, isRestoring } = useAuth();
  const { t } = useI18n();   // M17-A3: the shared shell's labels come from the catalogue
  // A returning visitor's stored sign-in is being confirmed: the bar keeps the SIGNED-IN shape (invisible, inert
  // placeholders of the same size), so nothing moves when the answer arrives (round 5, 2026-12-20). A visitor
  // without a stored sign-in is never "restoring" and gets the signed-out bar at once.
  const restoring = isRestoring && !isAuthenticated;
  const { favoriteCount } = useFavorites();
  // Pending-application badge for admins. The hook is internally gated
  // to admin users only — for everyone else this is a no-op subscription
  // that fires zero network requests.
  const { data: appBadge } = useRoleApplicationBadge();
  const adminPendingTotal = (appBadge?.agent_pending ?? 0) + (appBadge?.staff_pending ?? 0);
  const location = useLocation();
  const path = location.pathname;
  const isHome = path === '/';
  const onSaved = path.startsWith('/favorites');
  const onTrade = /^\/(trade|shop|markets)(\/|$)/.test(path);
  const [hidden, setHidden] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const helpWrapRef = useRef<HTMLDivElement>(null);
  const megaAnchorRef = useRef<HTMLDivElement>(null);
  const closeTimer = useRef<number | null>(null);

  /* Hide the bar on mobile scroll-down; lift the dock (stronger shadow) once the page has scrolled.
     Scrolling must stay cheap: the last position lives in a ref (not state), the work is done at most once
     per frame, and React re-renders the bar only when one of the two booleans actually flips — not on
     every scroll event, as it did before 2026-12-20. */
  useEffect(() => {
    let lastY = window.scrollY;
    let queued = false;
    const apply = () => {
      queued = false;
      const y = window.scrollY;
      const hide = window.innerWidth <= 768 && y > lastY && y > 120;
      const lifted = y > 8;
      lastY = y;
      setHidden((was) => (was === hide ? was : hide));
      setScrolled((was) => (was === lifted ? was : lifted));
    };
    const onScroll = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(apply);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  /* Close the mega menu on Escape */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setHelpOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  /* Close the mega menu on an outside click */
  useEffect(() => {
    if (!helpOpen) return;
    const onClick = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        !helpWrapRef.current?.contains(target) &&
        !megaAnchorRef.current?.contains(target)
      ) {
        setHelpOpen(false);
      }
    };
    document.addEventListener('mousedown', onClick);
    return () => document.removeEventListener('mousedown', onClick);
  }, [helpOpen]);

  /* Close the mega menu when the route changes */
  useEffect(() => { setHelpOpen(false); }, [path]);

  const openHelp = () => {
    if (closeTimer.current) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
    setHelpOpen(true);
  };

  const scheduleCloseHelp = () => {
    if (closeTimer.current) window.clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setHelpOpen(false), 120);
  };

  const navClasses = [
    'navbar',
    hidden ? 'navbar--hidden' : '',
    scrolled ? 'navbar--scrolled' : '',
  ].filter(Boolean).join(' ');

  return (
    <>
      <nav className={navClasses} aria-label={t('nav.main')}>
        <div className="navbar__inner container">
          {/* Logo. The crosshair closes the wordmark, so it must read as one unit: the <span> is
              aria-hidden via Icon and sized in `em` by .brand-mark, and the accessible name stays
              plain "weespas" (screen readers must not announce a decorative glyph). */}
          <Link to="/" className="navbar__logo" aria-label={t('nav.home_link')}>
            weespas
            <span className="brand-mark">
              <Icon name="crosshair" />
            </span>
          </Link>
          {/* M17-A2: the LAN selector beside the logo (its own box: the logo's artwork and size are unchanged) */}
          <LanguageSelector />

          <div className="navbar__links">
            {/* Inline unified search box (Properties + Trade). Results drop as a list under the box;
                the Shops & Products section is gated on a signed-in commerce session inside. */}
            <div className="navbar__desktop-only navbar__search-slot">
              <NavbarSearch isAuthenticated={isAuthenticated} variant="inline" />
            </div>

            {/* Mobile: the search box does not fit the bar — the magnifier opens it under the bar. */}
            <button
              type="button"
              className="navbar__mobile-search"
              onClick={() => setSearchOpen(true)}
              aria-label={t('nav.search')}
              data-icon-motion="search"
            >
              <Icon name="search" size={22} />
            </button>

            {/* The dock: icon buttons; the one for the current page opens into a labelled pill. */}
            <div className="navbar__dock">
              <Link
                to="/"
                className={`navbar__icon-btn navbar__desktop-only${isHome ? ' navbar__icon-btn--active' : ''}`}
                aria-label={t('nav.homes')}
                title={t('nav.homes')}
                aria-current={isHome ? 'page' : undefined}
              >
                <Icon name="grid" size={20} />
                <span className="navbar__icon-label" aria-hidden="true">{t('nav.homes')}</span>
              </Link>

              {restoring && <span className="navbar__icon-btn navbar__desktop-only navbar__reserve" aria-hidden="true" data-testid="navbar-reserve" />}
              {isAuthenticated && (
                <Link
                  to="/favorites"
                  className={`navbar__icon-btn navbar__desktop-only${onSaved ? ' navbar__icon-btn--active' : ''}`}
                  aria-label={t('nav.favorites')}
                  title={t('nav.favorites')}
                  aria-current={onSaved ? 'page' : undefined}
                >
                  <Icon name="heart" size={20} />
                  <span className="navbar__icon-label" aria-hidden="true">{t('nav.saved')}</span>
                  {favoriteCount > 0 && (
                    <span className="navbar__badge">{favoriteCount > 9 ? '9+' : favoriteCount}</span>
                  )}
                </Link>
              )}

              {/* One bell for both layouts (it stays in the mobile top bar). */}
              {isAuthenticated && <NotificationBell />}
              {restoring && <span className="notif navbar__reserve" aria-hidden="true"><span className="navbar__icon-btn" /></span>}

              {/* Services — the desktop mega menu (below) drops from here. */}
              <div
                className="navbar__help-wrap navbar__desktop-only"
                ref={helpWrapRef}
                onMouseEnter={openHelp}
                onMouseLeave={scheduleCloseHelp}
              >
                <button
                  type="button"
                  className={`navbar__icon-btn navbar__help-trigger${helpOpen ? ' is-open' : ''}`}
                  aria-haspopup="true"
                  aria-expanded={helpOpen}
                  aria-label={t('nav.services')}
                  title={t('nav.services')}
                  onClick={() => setHelpOpen((v) => !v)}
                  onFocus={openHelp}
                >
                  <Icon name="services" size={26} />
                </button>
              </div>

              {/* Theme: Light / Sunset (Dark). Here, not in the profile menu, so anonymous visitors
                  (including on /login and /register) can reach it. */}
              <span className="navbar__desktop-only navbar__theme-slot">
                <ThemeSwitch variant="menu" triggerClassName="navbar__icon-btn" />
              </span>
            </div>

            <span className="navbar__divider navbar__desktop-only" aria-hidden="true" />

            {restoring ? (
              <>
                <span className="navbar__cta navbar__desktop-only navbar__reserve" aria-hidden="true">
                  <span className="navbar__cta-icon"><Icon name="store" size={16} /></span>
                  {t('nav.trade')}
                </span>
                <span className="navbar__desktop-only navbar__reserve" aria-hidden="true">
                  <span className="profile-menu"><span className="profile-menu__trigger"><span className="navbar__avatar" /></span></span>
                </span>
              </>
            ) : isAuthenticated ? (
              <>
                {/* The primary action: the marketplace. */}
                <Link to="/trade" className={`navbar__cta navbar__desktop-only${onTrade ? ' navbar__cta--active' : ''}`}
                      aria-current={onTrade ? 'page' : undefined} data-testid="navbar-trade">
                  <span className="navbar__cta-icon" aria-hidden="true"><Icon name="store" size={16} /></span>
                  {t('nav.trade')}
                </Link>
                <span className="navbar__desktop-only">
                  <ProfileMenu user={user} pendingBadge={adminPendingTotal} />
                </span>
              </>
            ) : (
              <>
                <Link to="/login" className="navbar__link navbar__desktop-only">{t('nav.login')}</Link>
                <Link to="/register" className="navbar__link navbar__link--cta navbar__desktop-only">{t('nav.signup')}</Link>
              </>
            )}

            {/* Mega menu — anchored to the right edge of .navbar__links (under the account) */}
            <div
              className="navbar__mega-anchor"
              ref={megaAnchorRef}
              onMouseEnter={openHelp}
              onMouseLeave={scheduleCloseHelp}
            >
              <MegaMenu
                open={helpOpen}
                onClose={() => setHelpOpen(false)}
                token={token}
                isAuthenticated={isAuthenticated}
              />
            </div>
          </div>
        </div>
      </nav>

      {/* Mobile unified search — the navbar row is too tight for an inline box, so the magnifier
          expands this full-width bar under the navbar. Same component, overlay variant; the Shops &
          Products section is gated on a signed-in session inside. */}
      {searchOpen && (
        <NavbarSearch
          isAuthenticated={isAuthenticated}
          variant="overlay"
          onClose={() => setSearchOpen(false)}
        />
      )}
    </>
  );
};

export default Navbar;
