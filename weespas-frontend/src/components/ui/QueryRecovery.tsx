// QueryRecovery — recovery from failed requests without a reload, for every page at once (UX sweep F-03).
//
// Every read of this application is a react-query query. While a query that is ON SCREEN is in error because the
// request got no answer or a 5xx / busy answer (api/errors.ts isRetryable — a refusal is final and is left alone):
//
//   * it is asked again by itself — when the browser comes back online, when the tab is shown / focused again, and
//     on a back-off of 4 s, 8 s, 16 s, 32 s, then every 60 s (never a storm: one sweep of the failed queries per step);
//   * one line says so, with "Try again" (the shared LoadError), wherever the person is — also on the screens whose
//     own error text has no button yet. It goes away as soon as nothing is failing.
//
// Mounted once, inside the QueryClientProvider (main.tsx).
import React, { useEffect, useRef, useState } from 'react';
import { useQueryClient, type Query } from '@tanstack/react-query';
import { isRetryable } from '../../api/errors';
import LoadError from './LoadError';

export const RECOVERY_STEPS_MS = [4000, 8000, 16000, 32000, 60000] as const;
/** How long a failure must last before the line appears (a retry that succeeds at once shows nothing). */
const SHOW_AFTER_MS = 1200;

const failing = (query: Query): boolean =>
  query.state.status === 'error' && query.getObserversCount() > 0 && isRetryable(query.state.error);

const QueryRecovery: React.FC = () => {
  const client = useQueryClient();
  const [count, setCount] = useState(0);
  const [visible, setVisible] = useState(false);
  /** Automatic attempts made since something started failing: the index into the back-off steps. */
  const [attempt, setAttempt] = useState(0);
  const shownTimer = useRef<number | null>(null);

  // how many on-screen queries are failing right now
  useEffect(() => {
    const cache = client.getQueryCache();
    const measure = () => setCount(cache.getAll().filter(failing).length);
    measure();
    return cache.subscribe(measure);
  }, [client]);

  const retry = React.useCallback(() => {
    void client.refetchQueries({ type: 'active', predicate: failing });
  }, [client]);

  const anyFailing = count > 0;

  // the line appears once a failure has lasted; it goes with the last failure
  useEffect(() => {
    if (!anyFailing) {
      setVisible(false);
      setAttempt(0);
      return undefined;
    }
    shownTimer.current = window.setTimeout(() => setVisible(true), SHOW_AFTER_MS);
    return () => { if (shownTimer.current !== null) window.clearTimeout(shownTimer.current); };
  }, [anyFailing]);

  // the back-off: one attempt per step (re-armed by `attempt`), paused while the tab is hidden or offline
  useEffect(() => {
    if (!anyFailing) return undefined;
    const wait = RECOVERY_STEPS_MS[Math.min(attempt, RECOVERY_STEPS_MS.length - 1)];
    const timer = window.setTimeout(() => {
      if (document.visibilityState !== 'hidden' && navigator.onLine !== false) retry();
      setAttempt((n) => n + 1);
    }, wait);
    return () => window.clearTimeout(timer);
  }, [anyFailing, attempt, retry]);

  // at once when the browser is online again or the tab is looked at again
  useEffect(() => {
    if (!anyFailing) return undefined;
    const now = () => { if (document.visibilityState !== 'hidden') retry(); };
    window.addEventListener('online', now);
    window.addEventListener('focus', now);
    document.addEventListener('visibilitychange', now);
    return () => {
      window.removeEventListener('online', now);
      window.removeEventListener('focus', now);
      document.removeEventListener('visibilitychange', now);
    };
  }, [anyFailing, retry]);

  if (!visible || count === 0) return null;
  return (
    <LoadError
      className="query-recovery"
      what="everything on this page"
      action="load everything on this page — we’ll keep trying"
      onRetry={() => { setAttempt(0); retry(); }}
      testId="query-recovery"
    />
  );
};

export default QueryRecovery;
