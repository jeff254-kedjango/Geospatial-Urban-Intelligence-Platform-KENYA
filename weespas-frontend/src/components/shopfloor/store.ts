// The customer's shop-floor context: its value type and the hooks that read it. The provider that
// fills it is ShopFloorContext.tsx (kept apart so that file exports a component only).
import { createContext, useContext } from 'react';
import type { SfCall, SfConversation, SfReportReason, SfSender, SfSettings, SfShop } from '../../api/shopfloor';
import type { ShopFloorCall } from '../../hooks/useShopFloorCall';

export const FAST_POLL_MS = 1000;
export const SLOW_POLL_MS = 15000;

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
  saveSettings: (patch: Partial<Pick<SfSettings, 'presence_visibility' | 'share_phone_with_shops'>>) => Promise<void>;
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
