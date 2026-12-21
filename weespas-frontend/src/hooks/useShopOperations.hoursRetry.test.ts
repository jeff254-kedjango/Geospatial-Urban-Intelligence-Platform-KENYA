// The public-hours retry rule (round 5, 2026-12-20: "failed opening-hours requests could trigger an endless request
// loop"): a server fault or no answer is retried once; an answer (4xx) or a refused token never.
import { describe, it, expect } from 'vitest';
import { DownstreamAuthError } from '../api/config';
import { ShopOpsError } from '../api/shopOperations';
import { hoursRetry } from './useShopOperations';

describe('hoursRetry', () => {
  it.each([500, 502, 503])('a %s is retried once, never twice', (status) => {
    const err = new ShopOpsError(status, 'unavailable');
    expect(hoursRetry(0, err)).toBe(true);
    expect(hoursRetry(1, err)).toBe(false);
  });

  it.each([400, 401, 403, 404, 422])('a %s is an answer: not retried', (status) => {
    expect(hoursRetry(0, new ShopOpsError(status, 'x'))).toBe(false);
  });

  it('a refused Commerce token (already renewed once by commerceFetch) is not retried', () => {
    expect(hoursRetry(0, new DownstreamAuthError('commerce', 'tok'))).toBe(false);
  });

  it('no answer at all (network) is retried once', () => {
    expect(hoursRetry(0, new TypeError('Failed to fetch'))).toBe(true);
    expect(hoursRetry(1, new TypeError('Failed to fetch'))).toBe(false);
  });
});
