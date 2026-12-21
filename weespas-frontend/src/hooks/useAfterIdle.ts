import { useEffect, useState } from 'react';

/**
 * True once the browser has been idle after the page's first work (requestIdleCallback, with a timeout so it always
 * happens; a plain timer where the callback is missing). For work a page does not need at first paint — the
 * floating cart, the basket quantities of the trade page — so it never competes with the page's own first load.
 */
export function useAfterIdle(timeoutMs = 2500): boolean {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const w = window as Window & {
      requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof w.requestIdleCallback === 'function') {
      const id = w.requestIdleCallback(() => setReady(true), { timeout: timeoutMs });
      return () => w.cancelIdleCallback?.(id);
    }
    const t = window.setTimeout(() => setReady(true), Math.min(1200, timeoutMs));
    return () => window.clearTimeout(t);
  }, [timeoutMs]);
  return ready;
}
