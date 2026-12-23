// SkipLink + RouteAnnouncer — keyboard and screen-reader basics for every page (UX sweep F-14, 2026-12-22).
//
//   * "Skip to main content": the first focusable element of the application, visible only when focused. It moves
//     focus to the route's <main> (components/ui/PageTransition.tsx) — past the navbar's dozen controls.
//   * The route announcer: a polite live region that says the new page's title after a client-side navigation
//     (nothing announced a route change; focus is left where the person put it — an autofocused field keeps it).
import React, { useEffect, useState } from 'react';
import { useLocation } from 'react-router';
import { MAIN_CONTENT_ID } from '../ui/PageTransition';
import './SkipLink.css';

export const SkipLink: React.FC = () => (
  <a
    className="skip-link"
    href={`#${MAIN_CONTENT_ID}`}
    onClick={(event) => {
      const main = document.getElementById(MAIN_CONTENT_ID);
      if (!main) return;
      event.preventDefault();                 // no "#main-content" in the address, no history entry
      main.focus({ preventScroll: true });
      main.scrollIntoView({ block: 'start', behavior: 'instant' as ScrollBehavior });
    }}
  >
    Skip to main content
  </a>
);

export const RouteAnnouncer: React.FC = () => {
  const { pathname } = useLocation();
  const [message, setMessage] = useState('');
  const first = React.useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return undefined; }      // the first page is announced by the browser
    // the page sets its title in an effect of its own (PageMeta): read it once that has run
    const timer = window.setTimeout(() => {
      const title = document.title.replace(/\s*[|·—-]\s*Weespas\s*$/i, '').trim();
      setMessage(title ? `${title} page` : 'New page');
    }, 150);
    return () => window.clearTimeout(timer);
  }, [pathname]);
  return <div className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="route-announcer">{message}</div>;
};
