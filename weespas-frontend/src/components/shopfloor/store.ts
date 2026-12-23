// The customer's shop-floor context: its value type and the hooks that read it. The provider that
// fills it is ShopFloorContext.tsx (kept apart so that file exports a component only).
import { createContext, useContext } from 'react';
import type { SfCall, SfConversation, SfReportReason, SfSender, SfSettings, SfShop } from '../../api/shopfloor';
import type { ShopFloorCall } from '../../hooks/useShopFloorCall';

/** The customer's `me/sync` cadence (UX sweep F-04 — measured: an idle storefront asked once a second, 15 – 19
 *  requests in 20 s for every visitor with a shop page open):
 *    FAST  1 s    the chat window is open or a call is live — a conversation is going on;
 *    SHOP  2.5 s  a shop page is open and nothing else: only a quick prompt can arrive, and a prompt lives 10 s on the
 *                 server (AC-C12-1) and must be on screen within 4 s of being sent (e2e/shop-floor.e2e.cjs) — so this
 *                 cannot be the 15 s of the other pages without losing prompts;
 *    SLOW  15 s   everything else (the unread badge). */
export const FAST_POLL_MS = 1000;
export const SHOP_POLL_MS = 2500;
export const SLOW_POLL_MS = 15000;
/** The longest wait between two polls while the service keeps failing. */
export const MAX_BACKOFF_MS = 60000;

/** The wait before the next poll: the cadence, doubled for every consecutive failure (capped). */
export function pollDelay(baseMs: number, consecutiveFailures: number): number {
  if (consecutiveFailures <= 0) return baseMs;
  return Math.min(MAX_BACKOFF_MS, baseMs * 2 ** Math.min(consecutiveFailures, 10));
}

/** A refusal that polling again cannot change (not signed in / no authority here): the loop stops until the
 *  session or the place changes. */
export const isFinalRefusal = (status: number | undefined): boolean => status === 401 || status === 403;

export type SfWindowState = 'closed' | 'expanded' | 'minimised';

/** A prompt on screen. `hideAt` is on the performance.now() clock. */
export interface SfPromptCard {
  id: string;
  shop: SfShop | null;
  sender: SfSender | null;
  body: string;
  hideAt: number;
}

export interface ShopFloorValue {
  token: string | null;
  conversations: SfConversation[];
  calls: SfCall[];
  settings: SfSettings | null;
  prompts: SfPromptCard[];
  promptNotice: string | null;
  windowState: SfWindowState;
  activeConversationId: string | null;
  unreadTotal: number;
  /** Text for the polite live region (never a message or prompt body). */
  liveText: string;
  call: ShopFloorCall;
  registerShopPage: () => () => void;
  /** Open (or reopen) the chat with a shop the customer is in, and show it. Throws ShopFloorError. */
  startChatWithShop: (shopId: string, launcher?: HTMLElement | null) => Promise<void>;
  openConversation: (conversationId: string) => void;
  showList: () => void;
  expand: () => void;
  minimise: () => void;
  close: () => void;
  /** A conversation document returned by an action: reflected at once. */
  patchConversation: (conversation: SfConversation) => void;
  saveSettings: (patch: Partial<Pick<SfSettings, 'presence_visibility'>>) => Promise<void>;
  openPromptCard: (id: string) => Promise<void>;
  dismissPromptCard: (id: string) => void;
  reportPromptCard: (id: string, reason: SfReportReason) => Promise<void>;
  clearPromptNotice: () => void;
  announce: (text: string) => void;
}

export const ShopFloorContext = createContext<ShopFloorValue | null>(null);

/** The shop floor, or null where the provider is not mounted (isolated component tests). */
export function useShopFloorOptional(): ShopFloorValue | null {
  return useContext(ShopFloorContext);
}

export function useShopFloor(): ShopFloorValue {
  const value = useContext(ShopFloorContext);
  if (!value) throw new Error('useShopFloor must be used inside <ShopFloorProvider>');
  return value;
}
