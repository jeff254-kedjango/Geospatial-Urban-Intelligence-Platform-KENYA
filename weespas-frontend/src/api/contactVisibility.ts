// Contact visibility (Owner direction of 2026-12-22) — client of Commerce's routes/contact_visibility.py and of the
// one Weespas route that blocks a shop.
//
//   * Subscribing to a shop lets that shop see the subscriber's FULL phone number. A subscription is therefore made
//     only with the version of the notice the person CONFIRMED (PhoneNoticeDialog); the server refuses anything else.
//   * A shop the person only bought from sees the name and a PARTLY HIDDEN number, masked by the server — the full
//     number is never sent to the shop's browser for a transaction.
//   * Unsubscribing or blocking the shop withdraws it at once.
//
// Nothing here is cached by this module, logged, or written to storage. The hooks (hooks/useContactVisibility.ts)
// keep the subscribers list out of the persistent query cache (gcTime 0) so a withdrawn number is not kept around.
import { API_BASE_URL, handleSessionExpired } from './config';
import { apiBase, commerceFetch, type CommerceSession } from './commerce';
import { GovernanceApiError } from './governance';

export type PhoneVisibility = 'visible' | 'pending-notification' | 'needs-notice';

export interface PhoneNotice {
  version: string;
  title: string;
  body: string[];
  confirm_label: string;
  cancel_label: string;
  existing: { title: string; body: string[]; keep_label: string; unfollow_label: string };
  manage_path: string;
}

/** The answer of a follow / unfollow. `phone_visibility` is null when not following. */
export interface FollowState {
  shop_id: string;
  following: boolean;
  follower_count: number;
  phone_visibility: PhoneVisibility | null;
}

export interface VisibilityShop {
  shop_id: string;
  name: string;
  handle: string | null;
  avatar_url: string | null;
  /** true: development / seed data; null: provenance unknown (never shown as genuine). */
  development_data: boolean | null;
  subscribed_at: string | null;
  notice_version: string | null;
  notice_accepted_at: string | null;
  confirmed_at: string | null;
}

export interface MyPhoneVisibility {
  notice: PhoneNotice;
  /** false: Weespas could not be asked — the lists are Commerce's own record. */
  verified: boolean;
  /** The shops that can see the caller's number NOW. */
  visible: VisibilityShop[];
  /** Notice accepted, not yet confirmed where the number lives: nothing is visible. */
  pending: VisibilityShop[];
  /** Followed before the rule: nothing is visible until the caller decides. */
  undecided: VisibilityShop[];
}

export interface Subscriber {
  subscription_id: string;
  name: string;
  phone: string;
  subscribed_at: string | null;
  notice_accepted_at: string | null;
}

export interface SubscribersPage {
  shop_id: string;
  items: Subscriber[];
  next_cursor: string | null;
  subscriber_count: number;
  sharing_count: number;
  source_available: boolean;
}

/** A refusal of a contact-visibility route: `code` is the server's word (`phone-notice-required`, `shop-blocked`,
 *  `permission-denied`, `not-found`, …). */
export class ContactVisibilityError extends GovernanceApiError {
  constructor(status: number, code: string, permission: string | null = null, readonly notice: PhoneNotice | null = null) {
    super(status, code, permission, null);
    this.name = 'ContactVisibilityError';
  }
}

async function refusal(response: Response): Promise<ContactVisibilityError> {
  let detail: unknown;
  try {
    detail = ((await response.json()) as { detail?: unknown })?.detail;
  } catch {
    detail = undefined;
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const d = detail as { code?: unknown; permission?: unknown; notice?: unknown };
    if (typeof d.code === 'string' && d.code) {
      return new ContactVisibilityError(
        response.status, d.code, typeof d.permission === 'string' ? d.permission : null,
        d.notice && typeof d.notice === 'object' ? (d.notice as PhoneNotice) : null,
      );
    }
  }
  return new ContactVisibilityError(response.status, response.status === 404 ? 'not-found' : 'request-failed');
}

async function commerce<T>(session: CommerceSession, path: string, init: RequestInit = {}): Promise<T> {
  const response = await commerceFetch(
    `${apiBase(session.commerce_url)}${path}`,
    { cache: 'no-store', ...init, headers: { Authorization: `Bearer ${session.token}`, ...(init.headers as Record<string, string> | undefined) } },
    'omit',
  );
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as T;
}

const enc = encodeURIComponent;
const JSON_HEADERS = { 'Content-Type': 'application/json' };

/** The notice a person confirms before a subscription takes effect. */
export const getPhoneNotice = (session: CommerceSession) => commerce<PhoneNotice>(session, '/phone-visibility/notice');

/** Subscribe WITH the confirmed notice. `source: 'existing'`: the acceptance comes from the one-time prompt of a
 *  subscription that predates the rule. */
export const followShop = (session: CommerceSession, shopId: string, noticeVersion: string, source: 'subscribe' | 'existing' = 'subscribe') =>
  commerce<FollowState>(session, `/shops/${enc(shopId)}/follow`, {
    method: 'POST', headers: JSON_HEADERS,
    body: JSON.stringify({ follow: true, phone_notice_version: noticeVersion, source }),
  });

/** Unsubscribe: from the server's next read on, the shop no longer sees the number. Idempotent. */
export const unfollowShop = (session: CommerceSession, shopId: string) =>
  commerce<FollowState>(session, `/shops/${enc(shopId)}/follow`, { method: 'DELETE' });

/** Who can see the caller's number now, and the subscriptions that wait for a decision. */
export const getMyPhoneVisibility = (session: CommerceSession) => commerce<MyPhoneVisibility>(session, '/me/phone-visibility');

/** The shop's subscribers who share their number (members with `customers.phone.read`). */
export const getShopSubscribers = (session: CommerceSession, shopId: string, cursor?: string | null) =>
  commerce<SubscribersPage>(session, `/shops/${enc(shopId)}/subscribers${cursor ? `?cursor=${enc(cursor)}` : ''}`);

/** Block a shop (Weespas — where the number lives): the shop's view of the number ends at once, it can no longer
 *  message or prompt the caller, and it cannot be followed again until it is unblocked. */
export async function blockShop(weespasToken: string, shopId: string): Promise<void> {
  await weespas(weespasToken, `/me/blocks/${enc(shopId)}`, { method: 'PUT' });
}

export interface BlockedShop {
  shop_id: string;
  /** 'block' — the shop cannot see the number, message or prompt the caller; 'mute' — prompts only. */
  kind: 'block' | 'mute';
  since: string | null;
}

async function weespas(token: string, path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(`${API_BASE_URL}/shopfloor${path}`, {
    credentials: 'include', cache: 'no-store', ...init, headers: { Authorization: `Bearer ${token}` },
  });
  if (response.status === 401) handleSessionExpired(token);
  if (!response.ok) throw await refusal(response);
  return response;
}

/** The shops the caller blocked (Weespas). */
export async function getBlockedShops(weespasToken: string): Promise<BlockedShop[]> {
  const body = (await (await weespas(weespasToken, '/me/blocks')).json()) as { blocks?: BlockedShop[] };
  return (body.blocks ?? []).filter((b) => b.kind === 'block');
}

/** Unblock a shop. It does NOT make the number visible again: that needs a new subscription and its notice. */
export async function unblockShop(weespasToken: string, shopId: string): Promise<void> {
  await weespas(weespasToken, `/me/blocks/${enc(shopId)}`, { method: 'DELETE' });
}

/** What to tell the person when a follow / unfollow / block was refused. */
export function contactVisibilityErrorText(err: unknown): string {
  const code = err instanceof ContactVisibilityError ? err.code : '';
  switch (code) {
    case 'shop-blocked': return 'You have blocked this shop. Unblock it first if you want to subscribe to it again.';
    case 'phone-notice-required': return 'The notice has changed. Please read it again and confirm.';
    case 'rate-limited': return 'Too many blocks in a short time. Please try again later.';
    case 'not-found': return 'This shop could not be found.';
    default: return 'That did not work. Nothing was changed — please try again.';
  }
}
