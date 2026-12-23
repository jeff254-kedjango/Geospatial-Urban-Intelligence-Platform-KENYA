// What a failed request says to a PERSON (UX sweep F-03, 2026-12-22).
//
// Seen in a real browser with the API answering 500: the home page printed
// `Error: Request failed: 500 Internal Server Error - {"detail":"…"}`, other pages `TypeError: Failed to fetch` and
// `The service refused this (500 unknown)`. The transport's words are for the log, not for the screen. Every
// request helper of this application (api/config.ts fetchJson, api/commerce.ts, api/memos.ts) now throws an
// ApiRequestError whose `message` is one plain sentence; the status, the service's own request id and the raw
// detail stay on the object for the developer tools and for a support reference.
//
// The clients that already speak in the service's refusal CODES (api/governance.ts, api/shopOperations.ts,
// api/shopfloor.ts, api/auth.ts) keep their own error classes — their sentences name the exact refusal.

export type ApiFailureKind =
  /** The request never got an answer (offline, DNS, the service is down, CORS). */
  | 'network'
  /** 5xx: the service had a problem on its side. */
  | 'server'
  /** 429 / 503 with Retry-After: asked too often, or the service is shedding load. */
  | 'busy'
  /** 403 / 404 / other 4xx: the service understood and said no. */
  | 'refused';

export const NETWORK_MESSAGE = 'Couldn’t reach the service. Check your connection and try again.';
export const SERVER_MESSAGE = 'The service had a problem on its side. Please try again in a moment.';
export const BUSY_MESSAGE = 'The service is busy right now. Please wait a moment and try again.';

export class ApiRequestError extends Error {
  constructor(
    message: string,
    readonly kind: ApiFailureKind,
    /** HTTP status; 0 when there was no answer. */
    readonly status: number,
    /** The service's id of this request (X-Request-ID), when it sent one — a reference a person can quote. */
    readonly requestId: string | null = null,
    /** Seconds the service asked the caller to wait (Retry-After), when it said. */
    readonly retryAfter: number | null = null,
    /** The raw answer, for the developer tools only — never rendered. */
    readonly raw: string = '',
  ) {
    super(message);
    this.name = 'ApiRequestError';
  }

  /** Worth asking again without the person doing anything differently. */
  get retryable(): boolean {
    return this.kind !== 'refused';
  }
}

/** A sentence a service wrote for a person: plain text, not a JSON fragment, a stack line or a code word. */
function sentence(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (text.length < 4 || text.length > 300) return null;
  if (/[{}[\]<>]|^\w+Error\b|Traceback|\bat \w+\.|^[a-z0-9_-]+$/i.test(text)) return null;
  if (/^(not found|internal server error|bad request|forbidden|unauthorized|method not allowed)$/i.test(text)) return null;
  return text;
}

/** The service's own sentence in an error body (`{"detail": "…"}`, `{"detail": {"message": "…"}}`,
 *  `{"error": {"message": "…"}}`, `{"message": "…"}`), if it wrote one. */
function serviceSentence(raw: string): string | null {
  let body: unknown;
  try { body = JSON.parse(raw); } catch { return null; }
  if (!body || typeof body !== 'object') return null;
  const o = body as Record<string, unknown>;
  const detail = o.detail;
  const nested = (v: unknown) => (v && typeof v === 'object' && !Array.isArray(v) ? sentence((v as Record<string, unknown>).message) : null);
  return sentence(detail) ?? nested(detail) ?? nested(o.error) ?? sentence(o.message);
}

function refusalMessage(status: number, raw: string): string {
  const said = serviceSentence(raw);
  if (said) return said;
  if (status === 403) return 'You don’t have access to this.';
  if (status === 404) return 'That couldn’t be found. It may have been removed.';
  if (status === 409) return 'That changed while you were looking at it. Refresh and try again.';
  if (status === 413) return 'That is too large to send.';
  if (status === 422 || status === 400) return 'Some of the details were not accepted. Check them and try again.';
  return 'The service could not accept this request.';
}

/** The error for an answer that is not 2xx. Reads the body (once). */
export async function errorFromResponse(response: Response): Promise<ApiRequestError> {
  const raw = await Promise.resolve().then(() => response.text()).catch(() => '');
  // (a hand-made answer in a unit test may carry no Headers object)
  const header = (name: string): string | null => (typeof response.headers?.get === 'function' ? response.headers.get(name) : null);
  const requestId = header('x-request-id');
  const retryHeader = Number(header('retry-after'));
  const retryAfter = Number.isFinite(retryHeader) && retryHeader > 0 ? retryHeader : null;
  const { status } = response;
  if (status === 429 || (status === 503 && retryAfter !== null)) return new ApiRequestError(BUSY_MESSAGE, 'busy', status, requestId, retryAfter, raw);
  if (status >= 500) return new ApiRequestError(SERVER_MESSAGE, 'server', status, requestId, retryAfter, raw);
  return new ApiRequestError(refusalMessage(status, raw), 'refused', status, requestId, retryAfter, raw);
}

/** The error for a request that got no answer (fetch rejected). An abort stays an abort. */
export function errorFromFailure(cause: unknown): unknown {
  if (cause instanceof ApiRequestError) return cause;
  if (cause instanceof DOMException && cause.name === 'AbortError') return cause;
  if (cause instanceof TypeError) return new ApiRequestError(NETWORK_MESSAGE, 'network', 0, null, null, String(cause.message ?? ''));
  return cause;
}

/** `fetch`, with a transport failure turned into the plain network error. */
export async function fetchOrPlainError(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(input, init);
  } catch (cause) {
    throw errorFromFailure(cause);
  }
}

const TECHNICAL = /Request failed|Failed to fetch|NetworkError|Load failed|TypeError|SyntaxError|Unexpected token|[{}]|\b[45]\d\d\b/;

/**
 * The sentence to SHOW for anything a request can throw. An ApiRequestError (and the code-speaking error classes,
 * whose messages are sentences already) passes through; anything that still looks like transport text is replaced
 * by `fallback` — so no `Error:`, `TypeError:` or JSON ever reaches a person, whatever threw it.
 */
export function userMessage(error: unknown, fallback = SERVER_MESSAGE): string {
  if (error instanceof ApiRequestError) return error.message;
  if (error instanceof TypeError) return NETWORK_MESSAGE;
  const message = error instanceof Error ? error.message : typeof error === 'string' ? error : '';
  if (!message || TECHNICAL.test(message)) return /Failed to fetch|NetworkError|Load failed/.test(message) ? NETWORK_MESSAGE : fallback;
  return message;
}

/** The service's reference for a failed request, when there is one to quote. */
export const requestIdOf = (error: unknown): string | null => (error instanceof ApiRequestError ? error.requestId : null);

/** Whether asking again can help (no answer, a 5xx, a busy service) — a refusal is final until something changes.
 *  The code-speaking error classes (GovernanceApiError, ShopOpsError, ShopFloorError, AuthError) carry a `status`. */
export function isRetryable(error: unknown): boolean {
  if (error instanceof ApiRequestError) return error.retryable;
  if (error instanceof TypeError) return true;
  const status = (error as { status?: unknown } | null)?.status;
  if (typeof status === 'number') return status === 0 || status === 429 || status >= 500;
  return !(error instanceof Error) || TECHNICAL.test(error.message);
}
