import { useEffect } from 'react';
import { useLocation, useNavigationType } from 'react-router';

/** Where each history entry was left (by the entry's key). Lives as long as the page: a reload starts fresh, and
 *  the browser's own restoration is switched off below so the two never fight. */
const offsets = new Map<string, number>();
/** How long a restored position keeps being re-applied while the returned-to page is still filling in. */
const RESTORE_FOR_MS = 4000;

/** The offset saved for a history entry (exported for the unit test). */
export const savedOffset = (key: string): number | undefined => offsets.get(key);

/**
 * Scroll position across client-side navigation.
 *
 *   * A NEW page (PUSH / REPLACE to another path) starts at its top AT ONCE. The site scrolls smoothly (reset.css),
 *     and a smooth scroll that is still running when the next page lays out stops part-way down it — so the jump is
 *     explicitly instant.
 *   * Back / Forward (POP) returns to the place that was left (UX sweep F-02: the /trade feed was scrolled to
 *     7 000 px, a shop was opened, and Back put the person at the top of the feed again). The offset of every history
 *     entry is remembered while it is on screen; on POP it is applied as soon as the page is tall enough — the
 *     returned-to page may still be loading its lists — and given up the moment the person scrolls or types.
 */
const ScrollToTop: React.FC = () => {
  const { pathname, key } = useLocation();
  const navigationType = useNavigationType();

  useEffect(() => {
    try { window.history.scrollRestoration = 'manual'; } catch { /* not supported: the browser's default stays */ }
  }, []);

  // Remember where this entry is, while it is the one on screen.
  useEffect(() => {
    const save = () => { offsets.set(key, window.scrollY); };
    window.addEventListener('scroll', save, { passive: true });
    return () => window.removeEventListener('scroll', save);
  }, [key]);

  useEffect(() => {
    if (navigationType !== 'POP') {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' as ScrollBehavior });
      return undefined;
    }
    const target = offsets.get(key);
    if (!target) return undefined;                       // first load, a reload, or an entry left at its top
    let stopped = false;
    let frame = 0;
    const started = Date.now();
    const stop = () => { stopped = true; window.cancelAnimationFrame(frame); };
    const apply = () => {
      if (stopped) return;
      const reachable = document.documentElement.scrollHeight - window.innerHeight;
      if (reachable >= target) {
        window.scrollTo({ top: target, left: 0, behavior: 'instant' as ScrollBehavior });
        stop();
        return;
      }
      if (Date.now() - started > RESTORE_FOR_MS) {       // the page never got that tall: as far down as it goes
        window.scrollTo({ top: Math.max(0, reachable), left: 0, behavior: 'instant' as ScrollBehavior });
        stop();
        return;
      }
      frame = window.requestAnimationFrame(apply);
    };
    // the person's own input wins over a restoration that is still waiting for content
    const events: Array<keyof WindowEventMap> = ['wheel', 'touchstart', 'keydown', 'pointerdown'];
    events.forEach((name) => window.addEventListener(name, stop, { passive: true, once: true }));
    apply();
    return () => { stop(); events.forEach((name) => window.removeEventListener(name, stop)); };
    // a path change, or another history entry of the same path (Back within one page's states)
  }, [pathname, key, navigationType]);

  return null;
};

export default ScrollToTop;
