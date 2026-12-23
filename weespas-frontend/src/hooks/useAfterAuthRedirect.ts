import { useCallback } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { resumeInsarAfterLogin } from '../api/insar';

const TOKEN_KEY = 'weespas_token';

/**
 * Shared post-authentication redirect for the Login and Register pages.
 *
 * Most sign-ins land the user on the home page — or, when the page that sent them to sign in named itself
 * (`?next=trade`, `?next=markets/<id>` …), back on that page (see nextPathAfterAuth). But when they arrived via a "Risk Map" /
 * "View on risk map" click while signed out, the URL carries `?next=insar` (InSAR is free
 * but login-required, see api/insar.ts): in that case we open InSAR deep-linked in a new
 * tab and leave this tab on the home page.
 *
 * The fresh token is read from localStorage, not auth context: persistSession() writes it
 * synchronously during login, whereas the context value is still stale inside the same
 * handler tick (React state updates async).
 */
/** The first path segments a `next` may name: pages of this application a signed-out person is sent to sign in from. */
const NEXT_ROOTS: ReadonlySet<string> = new Set([
  'trade', 'markets', 'shop', 'profile', 'favorites', 'stats', 'properties', 'agents', 'customer-care',
]);

/**
 * The in-application path a `?next=` value names, or null. The pages write it without a leading slash
 * (`next=trade`, `next=trade/sell`, `next=markets/<seller>`); a leading single "/" is accepted too. NEVER an open
 * redirect: the value must be a plain relative path of this application — no scheme, no "//host", no backslash, no
 * control character, no ".." — whose first segment is one of the application's own page roots; anything else
 * (and `insar`, which is handled before this) gives null and the person lands on the home page as before.
 */
export function nextPathAfterAuth(next: string | null | undefined): string | null {
  if (!next || next.length > 512) return null;
  // eslint-disable-next-line no-control-regex
  if (/[\x00-\x1f\\]/.test(next) || next.includes('//') || next.includes('..')) return null;
  const path = next.startsWith('/') ? next.slice(1) : next;
  const [beforeQuery] = path.split(/[?#]/);
  if (beforeQuery.includes(':') || beforeQuery.includes('%')) {
    // an encoded segment is fine (a seller id), an encoded slash / backslash / scheme is not
    let decoded: string;
    try { decoded = decodeURIComponent(beforeQuery); } catch { return null; }
    if (beforeQuery.includes(':') || /[\\:]|\/\/|\.\./.test(decoded)) return null;
  }
  const root = beforeQuery.split('/')[0];
  if (!NEXT_ROOTS.has(root)) return null;
  return `/${path}`;
}

export function useAfterAuthRedirect(): () => Promise<void> {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const next = searchParams.get('next');
  const nextListing = searchParams.get('listing');

  return useCallback(async () => {
    const freshToken = localStorage.getItem(TOKEN_KEY);
    if (freshToken) {
      await resumeInsarAfterLogin(freshToken, next, nextListing);
    }
    // Back to the page that asked for the sign-in (UX sweep F-07: every page's "Sign in" link carried `next`, and the
    // person was always dropped on the home page). `replace`: Back must not return to the sign-in form.
    navigate(nextPathAfterAuth(next) ?? '/', { replace: nextPathAfterAuth(next) !== null });
  }, [navigate, next, nextListing]);
}
