// UX sweep F-03: no transport text reaches a person.
import { describe, expect, it } from 'vitest';
import {
  ApiRequestError, BUSY_MESSAGE, NETWORK_MESSAGE, SERVER_MESSAGE, errorFromFailure, errorFromResponse, isRetryable, requestIdOf, userMessage,
} from './errors';

const answer = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(typeof body === 'string' ? body : JSON.stringify(body), { status, headers });

describe('errorFromResponse', () => {
  it('a 5xx is one plain sentence — the status, the request id and the raw body stay on the object', async () => {
    const err = await errorFromResponse(answer(500, { detail: 'sweep: injected failure' }, { 'x-request-id': 'req-123' }));
    expect(err).toBeInstanceOf(ApiRequestError);
    expect(err.message).toBe(SERVER_MESSAGE);
    expect(err.message).not.toMatch(/500|Request failed|\{|detail/);
    expect([err.kind, err.status, err.requestId, err.retryable]).toEqual(['server', 500, 'req-123', true]);
    expect(err.raw).toContain('injected failure');
    expect(requestIdOf(err)).toBe('req-123');
  });

  it('429, and 503 with Retry-After, are "busy" and carry the wait', async () => {
    const limited = await errorFromResponse(answer(429, { detail: { code: 'rate-limited' } }, { 'retry-after': '7' }));
    expect([limited.message, limited.kind, limited.retryAfter]).toEqual([BUSY_MESSAGE, 'busy', 7]);
    const shed = await errorFromResponse(answer(503, '', { 'retry-after': '2' }));
    expect([shed.kind, shed.retryAfter]).toEqual(['busy', 2]);
    expect((await errorFromResponse(answer(503, ''))).kind).toBe('server');
  });

  it('a refusal keeps the service\'s own sentence when it wrote one, and never a code word or JSON', async () => {
    expect((await errorFromResponse(answer(409, { detail: 'This shop is closed right now.' }))).message).toBe('This shop is closed right now.');
    expect((await errorFromResponse(answer(403, { detail: { code: 'x', message: 'Only the Owner can do this.' } }))).message).toBe('Only the Owner can do this.');
    expect((await errorFromResponse(answer(404, { detail: 'Not Found' }))).message).toBe('That couldn’t be found. It may have been removed.');
    expect((await errorFromResponse(answer(403, { detail: { code: 'permission-denied' } }))).message).toBe('You don’t have access to this.');
    expect((await errorFromResponse(answer(422, { detail: [{ loc: ['body', 'x'], msg: 'field required' }] }))).message).toBe('Some of the details were not accepted. Check them and try again.');
    const refused = await errorFromResponse(answer(404, { detail: 'order-not-found' }));
    expect(refused.message).not.toMatch(/order-not-found|\{/);
    expect([refused.kind, refused.retryable]).toEqual(['refused', false]);
  });
});

describe('errorFromFailure / userMessage', () => {
  it('a rejected fetch is the plain network sentence; an abort stays an abort', () => {
    const err = errorFromFailure(new TypeError('Failed to fetch')) as ApiRequestError;
    expect([err.message, err.kind, err.status]).toEqual([NETWORK_MESSAGE, 'network', 0]);
    const abort = new DOMException('aborted', 'AbortError');
    expect(errorFromFailure(abort)).toBe(abort);
  });

  it('userMessage never lets transport text through, whatever was thrown', () => {
    expect(userMessage(new TypeError('Failed to fetch'))).toBe(NETWORK_MESSAGE);
    expect(userMessage(new Error('Request failed: 500 Internal Server Error - {"detail":"x"}'))).toBe(SERVER_MESSAGE);
    expect(userMessage(new Error('Failed to fetch'))).toBe(NETWORK_MESSAGE);
    expect(userMessage(new Error('Unexpected token < in JSON at position 0'), 'Couldn’t load the posts.')).toBe('Couldn’t load the posts.');
    expect(userMessage(new Error('This shop is closed right now.'))).toBe('This shop is closed right now.');
    expect(userMessage(undefined)).toBe(SERVER_MESSAGE);
    for (const shown of [userMessage(new Error('TypeError: x')), userMessage('Error: Request failed: 503')]) expect(shown).not.toMatch(/Error|\d{3}|\{/);
  });

  it('isRetryable: no answer / 5xx / busy yes, a refusal no', async () => {
    expect(isRetryable(errorFromFailure(new TypeError('x')))).toBe(true);
    expect(isRetryable(await errorFromResponse(answer(502, '')))).toBe(true);
    expect(isRetryable(await errorFromResponse(answer(403, '')))).toBe(false);
    expect(isRetryable(new Error('This shop is closed right now.'))).toBe(false);
  });
});
