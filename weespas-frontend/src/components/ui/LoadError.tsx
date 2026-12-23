// LoadError — the ONE way this application says "this could not be loaded" (UX sweep F-03, 2026-12-22).
//
// Seen in a real browser with the API failing: twelve routes, no "try again" anywhere, raw transport text on the
// screen, Quick Buys showing its EMPTY state for a failure, and no page recovering when the service came back.
// This component is the error branch of a section or a page: one plain sentence (`what` + the request's own
// message, api/errors.ts — never "Error:", "TypeError:" or JSON), a "Try again" button, and the service's reference
// for the failed request when it sent one. Recovery without the person: components/ui/QueryRecovery.tsx.
import React from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { isRetryable, requestIdOf, userMessage } from '../../api/errors';
import './LoadError.css';

interface LoadErrorProps {
  /** What could not be loaded, as the sentence's object: "the market", "your orders", "this shop". */
  what: string;
  /** The verb for a failure that is not a load ("start a trade session"): replaces "load {what}". */
  action?: string;
  error?: unknown;
  /** Asks again. Default: every failed request that is on screen is asked again (the query cache). */
  onRetry?: () => void;
  /** A short block inside a card (default) or a page-level block. */
  variant?: 'section' | 'page';
  className?: string;
  testId?: string;
}

/** Ask again for every query that is on screen and failed. */
export function useRetryFailed(): (() => void) | null {
  // read from the context directly: a screen rendered without a query client (a unit test of one component) simply
  // has no default "ask again" — it does not throw
  const client = React.useContext(QueryClientContext);
  return React.useMemo(() => (client
    ? () => { void client.refetchQueries({ type: 'active', predicate: (query) => query.state.status === 'error' }); }
    : null), [client]);
}

const LoadError: React.FC<LoadErrorProps> = ({ what, action, error, onRetry, variant = 'section', className, testId = 'load-error' }) => {
  const retryFailed = useRetryFailed();
  const said = error === undefined || error === null ? '' : userMessage(error, '');
  const reference = requestIdOf(error);
  // A refusal (403 / 404 …) is not something asking again changes; a missing answer or a 5xx is.
  const retry = onRetry ?? retryFailed;
  const canRetry = retry !== null && (error === undefined || error === null || isRetryable(error));
  return (
    <div className={`load-error load-error--${variant}${className ? ` ${className}` : ''}`} role="alert" data-testid={testId}>
      <p className="load-error__text">
        Couldn’t {action ?? `load ${what}`}.{said ? ` ${said}` : ''}
      </p>
      {canRetry && (
        <button type="button" className="load-error__retry" onClick={retry ?? undefined} data-testid={`${testId}-retry`}>
          Try again
        </button>
      )}
      {reference && <p className="load-error__ref">Reference {reference}</p>}
    </div>
  );
};

export default LoadError;
