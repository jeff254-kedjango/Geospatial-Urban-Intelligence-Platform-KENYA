// ShopFloorConsolePage (/trade/sell/shops/:shopId/floor) — a shop's digital shop floor for its
// authorised members (WP-C12): who is in the shop now, a 10-second prompt to one of them, the
// shop's conversations, and incoming voice calls.
//
// Everything shown comes from GET /shopfloor/shops/{shopId}/sync (polled every second while the
// page is open and visible), which opens only what the member's Commerce permissions open: a
// section is rendered only when `capabilities` allows it, and a person who is not a member (or
// holds neither read permission) gets one refusal and nothing else.
//
// A member cannot START a call — there is no control for it; calls are started by the customer.
// A prompt's text is cleared from this page the moment it is sent; afterwards only its outcome
// (pending / opened / expired / dismissed) is shown — the text is not kept anywhere.
//
// 2026-12-20 redesign: calls and the floor side by side at the top; below, the conversations as a
// three-pane workspace on a wide screen — the list (search, All / Unread / In the shop), the
// thread, and a details panel (the customer as permitted, the images, voice notes and locations
// shared in the conversation). On a phone: the list, then the thread with a back button; the
// details open from the thread header.
import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router';
import { useAuth } from '../context/AuthContext';
import {
  conversationBase, declineCall, fetchConversationCustomer, fetchShopSync, sendPrompt, sfMessageOf, ShopFloorError,
  SF_LIVE_CALL_STATES,
  type SfAttachment, type SfCall, type SfConversation, type SfCustomerProfile, type SfMessage, type SfPresenceEntry, type SfPrompt,
  type SfShopSync,
} from '../api/shopfloor';
import { useShopFloorCall } from '../hooks/useShopFloorCall';
import { ShopFloorCallPanel } from '../components/shopfloor/ShopFloorCallPanel';
import { AttachmentImage } from '../components/shopfloor/ShopFloorMessage';
import { ShopFloorThread } from '../components/shopfloor/ShopFloorThread';
import { useMicConsent } from '../components/shopfloor/MicConsent';
import { resetMicConsent } from '../components/shopfloor/mic';
import { pollDelay } from '../components/shopfloor/store';
import { CONSOLE_IDLE_POLL_MS, CONSOLE_POLL_MS, formatElapsed, formatListTime, formatTime, reconcileById, sameJson } from '../components/shopfloor/format';
import { DevBadge, MicIndicator, SfAvatar } from '../components/shopfloor/ui';
import Icon from '../components/ui/Icon';
import { shopOpsPath } from '../components/trade/ops/opsPaths';
import '../components/shopfloor/shopfloor.css';

const PROMPT_MAX = 280;

type ListFilter = 'all' | 'unread' | 'present';

function promptErrorText(err: unknown): string {
  if (err instanceof ShopFloorError) {
    if (err.code === 'rate-limited') {
      const wait = err.retryAfter;
      return wait ? `Too many prompts. Try again in ${Math.max(1, Math.ceil(wait))} s.` : 'Too many prompts. Try again shortly.';
    }
    if (err.code === 'customer-not-present') return 'This customer has left the shop, so the prompt was not sent.';
    if (err.code === 'customer-not-accepting-prompts') return 'This customer is not accepting prompts from this shop.';
  }
  return sfMessageOf(err);
}

const PromptStatus: React.FC<{ prompt: SfPrompt; serverTime: string; onOpenConversation: (id: string) => void }> = ({
  prompt, serverTime, onOpenConversation,
}) => {
  let text: React.ReactNode;
  if (prompt.state === 'pending') {
    const left = Math.max(0, Math.ceil((Date.parse(prompt.expires_at ?? '') - Date.parse(serverTime)) / 1000));
    text = `Prompt on the customer's screen — ${Number.isFinite(left) ? left : 0} s left`;
  } else if (prompt.state === 'opened') {
    text = (
      <>
        Prompt opened.{' '}
        {prompt.conversation_id && (
          <button type="button" className="sf-link" data-testid="sfc-prompt-conversation" onClick={() => onOpenConversation(prompt.conversation_id as string)}>
            Go to the conversation
          </button>
        )}
      </>
    );
  } else if (prompt.state === 'dismissed') {
    text = 'Prompt dismissed by the customer.';
  } else {
    text = 'Prompt expired unopened — it was not kept.';
  }
  return <p className="sfc-prompt-status" data-testid="sfc-prompt-status" data-state={prompt.state} role="status">{text}</p>;
};

const PresenceEntry: React.FC<{
  token: string;
  shopId: string;
  entry: SfPresenceEntry;
  latestPrompt: SfPrompt | undefined;
  serverTime: string;
  canOpenConversations: boolean;
  onOpenConversation: (id: string) => void;
  /** The prompt was accepted by the service: the console reads its state at once. */
  onSent?: () => void;
}> = ({ token, shopId, entry, latestPrompt, serverTime, canOpenConversations, onOpenConversation, onSent }) => {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputId = `sfc-prompt-${entry.presence_ref}`;

  const send = async () => {
    const body = text.trim();
    if (!body || busy) return;
    setBusy(true);
    setError(null);
    setText('');                    // the text does not stay on this page
    try {
      await sendPrompt(token, shopId, entry.presence_ref, body);
      onSent?.();
    } catch (err) {
      setError(promptErrorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="sfc-presence__entry" data-testid="sfc-presence-entry" data-ref={entry.presence_ref}>
      <div className="sfc-presence__who">
        <SfAvatar src={entry.avatar} name={entry.label} size={40} present />
        <span className="sfc-presence__name">
          <strong data-testid="sfc-presence-label">{entry.label}</strong>
          <span className="sfc-muted">{entry.named ? 'In the shop now' : '(name hidden by the customer)'}</span>
        </span>
        {entry.conversation_id && canOpenConversations && (
          <button type="button" className="sf-link" data-testid="sfc-presence-conversation" onClick={() => onOpenConversation(entry.conversation_id as string)}>
            Has a conversation — open it
          </button>
        )}
      </div>
      <form className="sfc-prompt" onSubmit={(e) => { e.preventDefault(); void send(); }}>
        <label htmlFor={inputId} className="sf-visually-hidden">Quick prompt to {entry.label}</label>
        <div className="sfc-prompt__row">
          <input id={inputId} type="text" data-testid="sfc-prompt-input" maxLength={PROMPT_MAX} value={text} autoComplete="off"
            placeholder="Quick prompt — e.g. Karibu! Can I help?" aria-describedby={`${inputId}-note`} onChange={(e) => setText(e.target.value)} />
          <button type="submit" className="sf-send sf-send--labelled" data-testid="sfc-prompt-send" disabled={busy || !text.trim()}>
            <Icon name="send" size={16} />
            <span>Send prompt</span>
          </button>
        </div>
        <p id={`${inputId}-note`} className="sfc-muted sfc-prompt__note" data-testid="sfc-prompt-note">
          Shown to the customer for 10 seconds; not kept if unopened
        </p>
      </form>
      {error && <p className="sfc-error" role="alert" data-testid="sfc-prompt-error">{error}</p>}
      {!error && latestPrompt && <PromptStatus prompt={latestPrompt} serverTime={serverTime} onOpenConversation={onOpenConversation} />}
    </li>
  );
};

const CustomerCard: React.FC<{ token: string; shopId: string; conversationId: string; present: boolean }> = ({
  token, shopId, conversationId, present,
}) => {
  const [profile, setProfile] = useState<SfCustomerProfile | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    setProfile(null);
    setFailed(false);
    fetchConversationCustomer(token, shopId, conversationId)
      .then((p) => { if (alive) setProfile(p); })
      .catch(() => { if (alive) setFailed(true); });
    return () => { alive = false; };
  }, [token, shopId, conversationId]);
  if (failed) return null;
  if (!profile) return <p className="sfc-muted">Loading customer…</p>;
  return (
    <div className="sfc-customer" data-testid="sfc-customer-card">
      <SfAvatar src={profile.avatar} name={profile.label} size={64} present={present} />
      <strong className="sfc-customer__name" data-testid="sfc-customer-label">{profile.label}</strong>
      <span className="sfc-customer__line">{present ? 'In the shop now' : 'Not in the shop'}</span>
      <span className="sfc-customer__phone" data-testid="sfc-customer-phone">
        <Icon name="phone" size={14} />
        Phone numbers are not shown in chats
      </span>
    </div>
  );
};

/** One row of the conversation list; memoised so a poll that changed nothing about it skips it. */
const ConversationRow: React.FC<{ c: SfConversation; current: boolean; onOpen: (id: string) => void }> = memo(({ c, current, onOpen }) => {
  const present = !!c.customer?.present;
  const state = c.blocked ? 'Blocked' : c.state === 'ended' ? 'Ended' : present ? 'In the shop' : 'Open';
  return (
    <li>
      <button type="button" className={`sf-list__item${c.unread > 0 ? ' sf-list__item--unread' : ''}`} data-testid="sfc-conversation"
        data-conversation-id={c.id} aria-current={current ? 'true' : undefined} onClick={() => onOpen(c.id)}>
        <SfAvatar src={c.customer?.avatar} name={c.customer?.label} size={44} present={present && !c.blocked} />
        <span className="sf-list__main">
          <span className="sf-list__top">
            <span className="sf-list__name">{c.customer?.label || 'Customer'}</span>
            {c.last_message_at && <time className="sf-list__time" dateTime={c.last_message_at}>{formatListTime(c.last_message_at)}</time>}
          </span>
          <span className="sf-list__bottom">
            <span className={`sf-list__state sf-list__state--${state.toLowerCase().replace(/\s+/g, '-')}`} data-testid="sfc-conversation-state">{state}</span>
            {c.unread > 0 && (
              <span className="sf-unread" data-testid="sfc-conversation-unread" aria-label={`${c.unread} unread`}>{c.unread}</span>
            )}
          </span>
        </span>
      </button>
    </li>
  );
});
ConversationRow.displayName = 'ConversationRow';

/** What was shared in the open conversation: images, voice notes and locations (newest first). */
const SharedItems: React.FC<{ token: string; base: string; messages: SfMessage[] }> = ({ token, base, messages }) => {
  const images = messages
    .filter((m): m is SfMessage & { attachment: SfAttachment } => !!m.attachment?.available && m.attachment.kind === 'image')
    .reverse();
  const voices = messages.filter((m) => m.attachment?.available && (m.attachment.kind === 'audio' || m.kind === 'voice_note')).reverse();
  const places = messages.filter((m) => m.kind === 'location' && m.location).reverse();
  return (
    <>
      <section className="sfc-info__block" aria-label="Images" data-testid="sfc-info-images">
        <h4>Images <span className="sfc-info__count">{images.length}</span></h4>
        {images.length === 0 ? <p className="sfc-muted">No images yet.</p> : (
          <ul className="sfc-info__grid">
            {images.slice(0, 9).map((m) => (
              <li key={m.id}>
                <AttachmentImage token={token} base={base} attachment={m.attachment} className="sfc-info__thumb" testId="sfc-info-image"
                  alt={`Image shared ${formatTime(m.created_at)}`} />
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="sfc-info__block" aria-label="Voice notes" data-testid="sfc-info-voice">
        <h4>Voice notes <span className="sfc-info__count">{voices.length}</span></h4>
        {voices.length === 0 ? <p className="sfc-muted">No voice notes yet.</p> : (
          <ul className="sfc-info__files">
            {voices.slice(0, 6).map((m) => (
              <li key={m.id} className="sfc-info__file">
                <span className="sfc-info__file-icon" aria-hidden="true"><Icon name="mic" size={16} /></span>
                <span className="sfc-info__file-text">
                  <strong>Voice note{m.attachment?.duration_ms != null ? ` · ${formatElapsed(m.attachment.duration_ms)}` : ''}</strong>
                  <span>{m.mine ? 'Sent' : 'Received'} {formatListTime(m.created_at)}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="sfc-info__block" aria-label="Locations" data-testid="sfc-info-locations">
        <h4>Locations <span className="sfc-info__count">{places.length}</span></h4>
        {places.length === 0 ? <p className="sfc-muted">No locations shared.</p> : (
          <ul className="sfc-info__files">
            {places.slice(0, 6).map((m) => (
              <li key={m.id} className="sfc-info__file">
                <span className="sfc-info__file-icon" aria-hidden="true"><Icon name="mapPin" size={16} /></span>
                <span className="sfc-info__file-text">
                  <strong>{Number(m.location?.lat).toFixed(4)}, {Number(m.location?.lng).toFixed(4)}</strong>
                  <span>{formatListTime(m.created_at)}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
};

export const ShopFloorConsole: React.FC<{ token: string; shopId: string }> = ({ token, shopId }) => {
  const [sync, setSync] = useState<SfShopSync | null>(null);
  const [denied, setDenied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [patched, setPatched] = useState<SfConversation | null>(null);
  const [liveText, setLiveText] = useState('');
  const [callNotice, setCallNotice] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<ListFilter>('all');
  const [infoOpen, setInfoOpen] = useState(false);
  const [threadMessages, setThreadMessages] = useState<SfMessage[]>([]);
  const call = useShopFloorCall({ token, side: 'shop', shopId });
  const mic = useMicConsent('a customer of this shop');
  const seen = useRef<{ ringing: Set<string>; unread: Map<string, number> } | null>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  // The console's sync cadence (UX sweep F-04): every second only while a conversation is open in the thread pane;
  // otherwise every 2.5 s (presence, a ringing call and prompt states still arrive well inside their windows).
  // Failures back off (doubling, 60 s at most), and a REFUSAL — 403 / 404: no authority in this shop — ends the loop:
  // a Staff member's console used to ask once a second for an answer that was 403 every time.
  const threadOpen = useRef(false);
  threadOpen.current = activeId !== null;
  /** A prompt of this shop is still counting down: its state must be followed second by second. */
  const promptLive = useRef(false);
  /** Ask again NOW (after an action of this page — a prompt was sent). */
  const syncNow = useRef<() => void>(() => {});
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let failures = 0;
    setSync(null);
    setDenied(false);
    setError(null);
    seen.current = null;
    const tick = async () => {
      timer = null;
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        try {
          const doc = await fetchShopSync(token, shopId);
          failures = 0;
          if (stopped) return;
          // keep the identity of what did not change, so the memoised rows and panels skip their render
          setSync((prev) => (prev ? {
            ...doc,
            conversations: reconcileById(prev.conversations, doc.conversations),
            calls: reconcileById(prev.calls, doc.calls),
            prompts: reconcileById(prev.prompts, doc.prompts),
          } : doc));
          setPatched(null);
          setDenied(false);
          setError(null);
          promptLive.current = doc.prompts.some((p) => p.state === 'pending');
          const ringing = new Set(doc.calls.filter((c) => c.state === 'ringing').map((c) => c.id));
          const unread = new Map(doc.conversations.map((c) => [c.id, c.unread] as const));
          if (seen.current) {
            const newCall = doc.calls.find((c) => c.state === 'ringing' && !seen.current?.ringing.has(c.id));
            const newMessage = doc.conversations.find((c) => c.unread > (seen.current?.unread.get(c.id) ?? 0));
            if (newCall) setLiveText(`Incoming voice call from ${newCall.customer_label || 'a customer'}`);
            else if (newMessage) setLiveText(`New message from ${newMessage.customer?.label || 'a customer'}`);
          }
          seen.current = { ringing, unread };
        } catch (err) {
          if (stopped) return;
          if (err instanceof ShopFloorError && (err.status === 401 || err.status === 403 || err.status === 404)) {
            setDenied(true);
            setSync(null);
            return;                                   // refused: asking again cannot change it (until the shop / session does)
          }
          failures += 1;
          setError(sfMessageOf(err));
        }
      }
      if (!stopped) timer = setTimeout(tick, pollDelay(threadOpen.current || promptLive.current ? CONSOLE_POLL_MS : CONSOLE_IDLE_POLL_MS, failures));
    };
    syncNow.current = () => {
      if (stopped || timer === null) return;          // a request is already in flight (or the loop has ended)
      clearTimeout(timer);
      void tick();
    };
    void tick();
    return () => {
      stopped = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [token, shopId]);

  // leaving the console forgets the microphone consent of this session
  useEffect(() => () => resetMicConsent(), []);

  const openConversation = useCallback((id: string) => {
    setActiveId(id);
    setThreadMessages([]);
    setTimeout(() => threadRef.current?.focus(), 0);
  }, []);
  const backToList = useCallback(() => {
    setActiveId(null);
    setInfoOpen(false);
    setTimeout(() => listRef.current?.querySelector<HTMLElement>('[aria-current="true"], [data-testid="sfc-conversation"]')?.focus(), 0);
  }, []);
  // the details slide over the thread on narrower screens: focus moves into them, and back to the toggle on close
  const toggleInfo = useCallback((open: boolean) => {
    setInfoOpen(open);
    setTimeout(() => {
      const target = open ? '[data-testid="sfc-info-close"]' : '[data-testid="sfc-info-toggle"]';
      const el = document.querySelector<HTMLElement>(target);
      if (el && el.offsetParent !== null) el.focus();
    }, 0);
  }, []);
  // the thread reports its conversation every poll; an unchanged document must not re-render the page
  const onPatched = useCallback((c: SfConversation) => setPatched((prev) => (prev && sameJson(prev, c) ? prev : c)), []);

  const conversationsAll = sync?.conversations;
  const conversations = useMemo(
    () => (conversationsAll ?? []).map((c) => (patched && patched.id === c.id && !sameJson(patched, c) ? patched : c)),
    [conversationsAll, patched],
  );
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return conversations.filter((c) => (filter === 'all' || (filter === 'unread' ? c.unread > 0 : !!c.customer?.present))
      && (!q || (c.customer?.label || 'Customer').toLowerCase().includes(q)));
  }, [conversations, query, filter]);

  if (denied) {
    return (
      <div className="sfc" data-testid="sfc-root">
        <p className="sfc-denied" role="alert" data-testid="sfc-denied">You do not have access to this shop's floor</p>
        <Link to="/trade/sell" className="sf-link">Back to the seller console</Link>
      </div>
    );
  }
  if (!sync) {
    return (
      <div className="sfc" data-testid="sfc-root">
        {error
          ? <p className="sfc-error" role="alert" data-testid="sfc-error">{error}</p>
          : <p role="status" data-testid="sfc-loading" className="sfc-loading">Opening the shop floor…</p>}
      </div>
    );
  }

  const { capabilities } = sync;
  const active = conversations.find((c) => c.id === activeId) ?? null;
  const ownCallId = call.call?.id ?? null;
  const callLive = !!call.call && SF_LIVE_CALL_STATES.includes(call.call.state);
  const ringing = sync.calls.filter((c) => c.state === 'ringing' && c.id !== ownCallId);
  const latestPromptOf = (ref: string) => sync.prompts.find((p) => p.presence_ref === ref);   // newest first
  const unreadCount = conversations.filter((c) => c.unread > 0).length;
  const presentCount = conversations.filter((c) => c.customer?.present).length;
  const activeBase = active ? conversationBase('shop', active.id, shopId) : '';

  const accept = async (incoming: SfCall) => {
    setCallNotice(null);
    if (!(await mic.request('call'))) return;
    await call.accept(incoming);
    setActiveId(incoming.conversation_id);
  };
  const decline = async (incoming: SfCall) => {
    setCallNotice(null);
    try {
      await declineCall(token, shopId, incoming.id);
      setSync((doc) => (doc ? { ...doc, calls: doc.calls.filter((c) => c.id !== incoming.id) } : doc));
    } catch (err) {
      setCallNotice(sfMessageOf(err));
    }
  };

  return (
    <div className="sfc" data-testid="sfc-root">
      <div className="sf-visually-hidden" aria-live="polite" role="status" data-testid="sfc-live">{liveText}</div>
      <header className="sfc__header">
        <span className="sfc__mark" aria-hidden="true"><Icon name="store" size={24} /></span>
        <div className="sfc__heading">
          <h1 data-testid="sfc-title">Shop floor — {sync.shop.name}</h1>
          <p className="sfc-muted">
            {sync.role_title ? <span data-testid="sfc-role">Your title here: {sync.role_title}. </span> : null}
            Customers see your name, this title and your photo on everything you send.
          </p>
        </div>
        <div className="sfc__header-end">
          <DevBadge development={sync.shop.development_data} />
          <Link to={shopOpsPath(shopId)} className="sf-btn sf-btn--small" data-testid="sfc-back">Run the shop</Link>
        </div>
      </header>
      <MicIndicator className="sfc__mic" />
      {error && <p className="sfc-error" role="alert" data-testid="sfc-error">{error}</p>}

      {(capabilities.conversations || capabilities.presence) && (
        <div className="sfc-top">
          {capabilities.conversations && (
            <section className="sfc-section sfc-calls" aria-labelledby="sfc-calls-h" data-testid="sfc-calls">
              <h2 id="sfc-calls-h" className="sfc-section__title"><Icon name="phone" size={18} /> Calls</h2>
              {ringing.map((c) => (
                <div key={c.id} className="sfc-call-incoming" data-testid="sfc-call-incoming" data-call-id={c.id} role="group"
                  aria-label={`Incoming voice call from ${c.customer_label || 'a customer'}`}>
                  <span className="sfc-call-incoming__face"><SfAvatar name={c.customer_label || 'Customer'} size={48} /></span>
                  <span className="sfc-call-incoming__text">
                    <strong>Incoming voice call</strong>
                    <span>{c.customer_label || 'A customer'} is calling the shop.</span>
                  </span>
                  <span className="sfc-call-incoming__actions">
                    <button type="button" className="sf-btn sfc-answer" data-testid="sfc-call-accept" disabled={callLive || call.busy}
                      onClick={() => void accept(c)}>
                      <Icon name="phone" size={16} /> Answer
                    </button>
                    <button type="button" className="sf-btn sf-btn--danger" data-testid="sfc-call-decline" onClick={() => void decline(c)}>
                      <Icon name="phoneOff" size={16} /> Decline
                    </button>
                  </span>
                </div>
              ))}
              {(call.call || call.error) && (
                <ShopFloorCallPanel call={call} withName={call.call?.customer_label || 'the customer'} variant={callLive ? 'stage' : 'bar'} />
              )}
              {callNotice && <p className="sfc-error" role="alert" data-testid="sfc-call-notice">{callNotice}</p>}
              {ringing.length === 0 && !call.call && (
                <p className="sfc-empty"><Icon name="phone" size={20} /> No incoming calls.</p>
              )}
              <p className="sfc-muted sfc-fine" data-testid="sfc-call-note">
                Calls are started by the customer (staff-initiated calls are not enabled). Calls are not recorded.
              </p>
            </section>
          )}

          {capabilities.presence && (
            <section className="sfc-section sfc-floor" aria-labelledby="sfc-presence-h" data-testid="sfc-presence">
              <h2 id="sfc-presence-h" className="sfc-section__title">
                <Icon name="user" size={18} /> On the floor now
                <span className="sfc-count" aria-hidden="true">{sync.presence.length}</span>
              </h2>
              {sync.presence.length === 0 ? (
                <p className="sfc-empty" data-testid="sfc-presence-empty"><Icon name="store" size={20} /> Nobody is in the shop right now.</p>
              ) : (
                <ul className="sfc-presence">
                  {sync.presence.map((entry) => (
                    <PresenceEntry key={entry.presence_ref} token={token} shopId={shopId} entry={entry}
                      latestPrompt={latestPromptOf(entry.presence_ref)} serverTime={sync.server_time}
                      canOpenConversations={capabilities.conversations} onOpenConversation={openConversation}
                      onSent={() => syncNow.current()} />
                  ))}
                </ul>
              )}
            </section>
          )}
        </div>
      )}

      {capabilities.conversations && (
        <section className="sfc-section sfc-chat" aria-labelledby="sfc-conversations-h" data-testid="sfc-conversations"
          data-view={active ? 'thread' : 'list'} data-info={infoOpen ? 'open' : 'closed'}>
          <div className="sfc-chat__list" ref={listRef}>
            <div className="sfc-chat__list-head">
              <h2 id="sfc-conversations-h" className="sfc-section__title">
                <Icon name="chat" size={18} /> Conversations
                <span className="sfc-count" aria-hidden="true">{conversations.length}</span>
              </h2>
              <label className="sf-search__field">
                <Icon name="search" size={16} />
                <span className="sf-visually-hidden">Search conversations</span>
                <input type="search" data-testid="sfc-search" placeholder="Search customers" value={query}
                  onChange={(e) => setQuery(e.target.value)} />
              </label>
              <div className="sf-filter" role="group" aria-label="Show">
                <button type="button" className="sf-chip" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>All</button>
                <button type="button" className="sf-chip" data-testid="sfc-filter-unread" aria-pressed={filter === 'unread'} onClick={() => setFilter('unread')}>
                  Unread{unreadCount ? ` · ${unreadCount}` : ''}
                </button>
                <button type="button" className="sf-chip" data-testid="sfc-filter-present" aria-pressed={filter === 'present'} onClick={() => setFilter('present')}>
                  In the shop{presentCount ? ` · ${presentCount}` : ''}
                </button>
              </div>
            </div>
            {conversations.length === 0 ? (
              <p className="sfc-empty" data-testid="sfc-conversations-empty"><Icon name="chat" size={20} /> No conversations yet.</p>
            ) : shown.length === 0 ? (
              <p className="sfc-empty" role="status">No conversation matches.</p>
            ) : (
              <ul className="sfc-conversations__list sf-list">
                {shown.map((c) => <ConversationRow key={c.id} c={c} current={c.id === activeId} onOpen={openConversation} />)}
              </ul>
            )}
          </div>
          <div className="sfc-thread" data-testid="sfc-thread" ref={threadRef} tabIndex={-1}>
            {active ? (
              <ShopFloorThread
                key={active.id}
                token={token}
                side="shop"
                base={activeBase}
                conversation={active}
                onConversation={onPatched}
                onMessages={setThreadMessages}
                announce={setLiveText}
                micBusy={callLive}
                headingLevel={3}
                leading={(
                  <button type="button" className="sf-round-btn sfc-only-narrow" data-testid="sfc-back-to-list" aria-label="All conversations" onClick={backToList}>
                    <Icon name="arrowLeft" size={20} />
                  </button>
                )}
                toolbar={(
                  <button type="button" className="sf-round-btn sfc-info-toggle" data-testid="sfc-info-toggle" aria-label="Customer and shared items"
                    aria-expanded={infoOpen} aria-controls="sfc-info" onClick={() => toggleInfo(!infoOpen)}>
                    <Icon name="info" size={20} />
                  </button>
                )}
              />
            ) : (
              <div className="sfc-thread__empty">
                <span className="sfc-thread__empty-mark" aria-hidden="true"><Icon name="chat" size={30} /></span>
                <p>Choose a conversation to read and reply.</p>
              </div>
            )}
          </div>
          <aside className="sfc-info" id="sfc-info" aria-label="About this conversation" data-testid="sfc-info">
            {active ? (
              <>
                <div className="sfc-info__head">
                  <h3>Details</h3>
                  <button type="button" className="sf-round-btn sfc-info-close" data-testid="sfc-info-close" aria-label="Close details" onClick={() => toggleInfo(false)}>
                    <Icon name="x" size={18} />
                  </button>
                </div>
                {capabilities.profile
                  ? <CustomerCard token={token} shopId={shopId} conversationId={active.id} present={!!active.customer?.present} />
                  : (
                    <div className="sfc-customer" data-testid="sfc-customer-label-only">
                      <SfAvatar src={active.customer?.avatar} name={active.customer?.label} size={64} present={!!active.customer?.present} />
                      <strong className="sfc-customer__name">{active.customer?.label || 'Customer'}</strong>
                      <span className="sfc-customer__line">Your role does not open the customer's profile.</span>
                    </div>
                  )}
                <SharedItems token={token} base={activeBase} messages={threadMessages} />
              </>
            ) : (
              <p className="sfc-muted sfc-info__idle">The customer and what was shared appear here.</p>
            )}
          </aside>
        </section>
      )}

      <footer className="sfc-interim" data-testid="sfc-interim">
        <h2>Interim rules</h2>
        <ul>
          {Object.entries(sync.interim ?? {}).map(([key, value]) => (
            <li key={key}><strong>{key.replace(/_/g, ' ')}:</strong> {value}</li>
          ))}
        </ul>
      </footer>
      {mic.dialog}
    </div>
  );
};

const ShopFloorConsolePage: React.FC = () => {
  const { shopId = '' } = useParams<{ shopId: string }>();
  const { token } = useAuth();
  if (!token || !shopId) {
    return (
      <div className="sfc" data-testid="sfc-root">
        <h1>Shop floor</h1>
        <p>Sign in to open your shop's floor.</p>
        <Link to="/login?next=trade/sell" className="sf-btn sf-btn--primary">Sign in</Link>
      </div>
    );
  }
  return <ShopFloorConsole token={token} shopId={shopId} />;
};

export default ShopFloorConsolePage;
