// ShopFloorChatWindow — the customer's floating chat, mounted ONCE (App.tsx) so it stays usable
// while browsing the rest of the app.
//
//   expanded   a non-modal dialog, bottom-right (on a phone a sheet between the top bar and the
//              bottom dock — never under the dock)
//   minimised  a round chat button with the unread count — never covers the page
//   closed     nothing but incoming prompts and (during a call) the call panel
//
// Always present while signed in: the quick prompts on screen (each removed at its server-counted
// expiry — see ShopFloorContext), the polite live region, and the microphone indicator.
//
// 2026-12-20 redesign: a conversation list with avatars, last-activity time, unread badges, a
// search field and an All / Unread filter; the thread with its own header (back, the shop, the
// round call button, options, minimise, close); a full-bleed call stage with a floating control
// pill (and a "back to the conversation" bar); the privacy line as the window's footer.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  callBase, callEnd, conversationBase, sfMessageOf, SF_LIVE_CALL_STATES, SF_REPORT_REASONS,
  type SfConversation, type SfReportReason, type SfSettings, type SfVisibility,
} from '../../api/shopfloor';
import Icon from '../ui/Icon';
import { formatListTime } from './format';
import { useShopFloorOptional, type SfPromptCard, type ShopFloorValue } from './store';
import { ShopFloorCallPanel } from './ShopFloorCallPanel';
import { ShopFloorThread } from './ShopFloorThread';
import { useMicConsent } from './MicConsent';
import { DevBadge, MicIndicator, SfAvatar, SfDialog } from './ui';
import './shopfloor.css';

const VISIBILITY_TEXT: Record<SfVisibility, string> = {
  pseudonymous: 'a visitor (your name and photo are hidden)',
  named: 'your name and photo',
  hidden: 'hidden — shops cannot see you',
};

const VISIBILITY_CHOICE: Record<SfVisibility, string> = {
  pseudonymous: 'A visitor — shops see that someone is there, not your name or photo',
  named: 'Your name and photo',
  hidden: 'Hidden — shops cannot see you on their floor',
};

/** How shops see the customer right now — always visible at the foot of the window. */
const PrivacyIndicator: React.FC<{ settings: SfSettings | null; onChange: () => void }> = ({ settings, onChange }) => (
  <div className="sf-privacy">
    <span className="sf-privacy__icon" aria-hidden="true"><Icon name="lock" size={14} /></span>
    <p className="sf-privacy__text" data-testid="sf-privacy-indicator">
      {settings ? (
        <>
          <span data-testid="sf-privacy-visibility">Shown to shops as: {VISIBILITY_TEXT[settings.presence_visibility] ?? VISIBILITY_TEXT.pseudonymous}</span>
          <span data-testid="sf-privacy-phone">
            Phone number: not shown in chats. Shops you subscribe to can see it.
          </span>
        </>
      ) : (
        <span>Checking how shops see you…</span>
      )}
    </p>
    <button type="button" className="sf-privacy__change" data-testid="sf-privacy-settings" aria-label="Privacy settings: how shops see you"
      onClick={onChange}>
      Change
    </button>
  </div>
);

const PromptCard: React.FC<{
  prompt: SfPromptCard;
  onOpen: () => void;
  onDismiss: () => void;
  onReport: () => void;
}> = ({ prompt, onOpen, onDismiss, onReport }) => {
  const [, setTick] = useState(0);
  // the bar runs ONCE from what is left at mount to zero (transform only; still under reduced motion)
  const barMs = useRef(Math.max(0, prompt.hideAt - performance.now())).current;
  useEffect(() => {
    const id = setInterval(() => setTick((n) => n + 1), 250);
    return () => clearInterval(id);
  }, []);
  const left = Math.max(0, Math.ceil((prompt.hideAt - performance.now()) / 1000));
  return (
    <div className="sf-prompt" data-testid="sf-prompt" data-prompt-id={prompt.id} role="group"
      aria-label={`Message from ${prompt.sender?.name || 'shop staff'} at ${prompt.shop?.name || 'a shop'}`}>
      <div className="sf-prompt__sender" data-testid="sf-prompt-sender">
        <SfAvatar src={prompt.sender?.avatar} name={prompt.sender?.name} size={40} />
        <span className="sf-prompt__who">
          <strong>{prompt.sender?.name || 'Shop staff'}</strong>
          {prompt.sender?.role_title ? <span className="sf-prompt__role"> · {prompt.sender.role_title}</span> : null}
          <span className="sf-prompt__shop">{prompt.shop?.name || 'A shop'}</span>
        </span>
        <DevBadge development={prompt.shop ? prompt.shop.development_data : null} />
      </div>
      <p className="sf-prompt__body" data-testid="sf-prompt-body">{prompt.body}</p>
      <div className="sf-prompt__timer" aria-hidden="true">
        <span className="sf-prompt__bar" style={{ animationDuration: `${barMs}ms` }} />
      </div>
      <p className="sf-prompt__countdown">
        Disappears in <span data-testid="sf-prompt-countdown">{left}</span> s unless you open it
      </p>
      <div className="sf-prompt__actions">
        <button type="button" className="sf-btn sf-btn--small sf-btn--primary" data-testid="sf-prompt-open" onClick={onOpen}>Open chat</button>
        <button type="button" className="sf-btn sf-btn--small" data-testid="sf-prompt-dismiss" onClick={onDismiss}>Dismiss</button>
        <button type="button" className="sf-btn sf-btn--small sf-btn--quiet" data-testid="sf-prompt-report" onClick={onReport}>Report</button>
      </div>
    </div>
  );
};

const PrivacySettings: React.FC<{ floor: ShopFloorValue; onClose: () => void }> = ({ floor, onClose }) => {
  const settings = floor.settings;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async (patch: Parameters<ShopFloorValue['saveSettings']>[0]) => {
    setBusy(true);
    setError(null);
    try {
      await floor.saveSettings(patch);
    } catch (err) {
      setError(sfMessageOf(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <SfDialog testId="sf-privacy-popover" title="How shops see you" onCancel={onClose} badge={<Icon name="lock" size={24} />}>
      <fieldset className="sf-fieldset" disabled={busy || !settings}>
        <legend>On a shop's floor you are shown as</legend>
        {(['pseudonymous', 'named', 'hidden'] as const).map((v) => (
          <label key={v} className="sf-check">
            <input type="radio" name="sf-visibility" value={v} data-testid={`sf-privacy-visibility-${v}`}
              checked={settings?.presence_visibility === v} onChange={() => void save({ presence_visibility: v })} />
            <span>{VISIBILITY_CHOICE[v]}</span>
          </label>
        ))}
      </fieldset>
      <p className="sf-dialog__text" data-testid="sf-privacy-phone-rule">
        Your phone number is never shown in a chat. A shop you <strong>subscribe to</strong> can see it — you are told
        before you subscribe, and unsubscribing or blocking the shop withdraws it at once. A shop you only buy from
        sees your name and a partly hidden number on the order.{' '}
        <a href="/account/phone-visibility" data-testid="sf-privacy-phone-manage">Who can see my number</a>
      </p>
      <p className="sf-dialog__text" data-testid="sf-privacy-interim">
        The default — a visitor without a name — is interim, until the owner of Weespas decides otherwise. Your choice
        here applies from now on.
      </p>
      {error && <p role="alert" className="sf-dialog__error">{error}</p>}
      <div className="sf-dialog__actions">
        <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-privacy-close" onClick={onClose}>Done</button>
      </div>
    </SfDialog>
  );
};

const ConversationItem: React.FC<{ c: SfConversation; onOpen: (id: string) => void }> = React.memo(({ c, onOpen }) => {
  const state = c.blocked ? 'Blocked' : c.state === 'ended' ? 'Ended' : c.muted ? 'Muted' : null;
  return (
    <li>
      <button type="button" className={`sf-list__item${c.unread > 0 ? ' sf-list__item--unread' : ''}`} data-testid="sf-conversation-item"
        data-conversation-id={c.id} onClick={() => onOpen(c.id)}>
        <SfAvatar src={c.shop?.avatar_url} name={c.shop?.name} size={44} />
        <span className="sf-list__main">
          <span className="sf-list__top">
            <span className="sf-list__name">{c.shop?.name || 'Shop'}</span>
            {c.last_message_at && <time className="sf-list__time" dateTime={c.last_message_at}>{formatListTime(c.last_message_at)}</time>}
          </span>
          <span className="sf-list__bottom">
            <span className="sf-list__preview">
              {state ? <span className="sf-list__state">{state}</span> : (c.unread > 0 ? 'New messages' : 'Shop chat')}
            </span>
            <DevBadge development={c.shop?.development_data} />
            {c.unread > 0 && (
              <span className="sf-unread" data-testid="sf-conversation-unread" aria-label={`${c.unread} unread`}>{c.unread}</span>
            )}
          </span>
        </span>
      </button>
    </li>
  );
});
ConversationItem.displayName = 'ConversationItem';

export const ShopFloorChatWindow: React.FC = () => {
  const floor = useShopFloorOptional();
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const [reporting, setReporting] = useState<{ id: string; who: string } | null>(null);
  const [reportReason, setReportReason] = useState<SfReportReason>('spam');
  const [query, setQuery] = useState('');
  const [onlyUnread, setOnlyUnread] = useState(false);
  const [callView, setCallView] = useState<'stage' | 'bar'>('stage');
  const windowRef = useRef<HTMLDivElement>(null);
  const previousState = useRef(floor?.windowState ?? 'closed');
  const active: SfConversation | null = floor
    ? (floor.conversations.find((c) => c.id === floor.activeConversationId)
      ?? (!floor.activeConversationId && floor.conversations.length === 1 ? floor.conversations[0] : null))
    : null;
  const mic = useMicConsent(active?.shop?.name || 'this shop');
  const windowState = floor?.windowState ?? 'closed';
  const callId = floor?.call.call?.id ?? null;
  const conversations = floor?.conversations;

  useEffect(() => {
    if (previousState.current !== 'expanded' && windowState === 'expanded') windowRef.current?.focus();
    previousState.current = windowState;
  }, [windowState]);

  // every new call opens on the full call view
  useEffect(() => { if (callId) setCallView('stage'); }, [callId]);

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (conversations ?? []).filter((c) => (!onlyUnread || c.unread > 0)
      && (!q || (c.shop?.name || 'Shop').toLowerCase().includes(q)));
  }, [conversations, query, onlyUnread]);

  if (!floor) return null;
  const { token, call } = floor;
  if (!token) return <div className="sf-root"><MicIndicator /></div>;

  const ownCallId = call.call?.id ?? null;
  const callConversation = call.call ? floor.conversations.find((c) => c.id === call.call?.conversation_id) : null;
  const callLive = !!call.call && SF_LIVE_CALL_STATES.includes(call.call.state);
  const orphanCalls = floor.calls.filter((c) => c.id !== ownCallId && SF_LIVE_CALL_STATES.includes(c.state));
  const title = active ? `Chat with ${active.shop?.name || 'this shop'}` : 'Your shop chats';
  const showBack = !!active && floor.conversations.length > 1;
  const callShop = callConversation?.shop ?? active?.shop ?? null;
  const stage = windowState === 'expanded' && callLive && callView === 'stage';

  const startCall = async () => {
    if (!active || callLive || call.busy) return;
    if (!(await mic.request('call'))) return;
    await call.start(active.id);
  };

  const callPanel = (variant: 'stage' | 'bar', toggle: boolean) => ((call.call || call.error) ? (
    <ShopFloorCallPanel call={call} withName={callShop?.name || 'the shop'} avatar={callShop?.avatar_url}
      variant={variant} onToggleView={toggle ? () => setCallView((v) => (v === 'stage' ? 'bar' : 'stage')) : undefined} />
  ) : null);

  const onWindowKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape' && !e.defaultPrevented) {
      e.preventDefault();
      floor.minimise();
    }
  };

  const windowControls = (
    <>
      <button type="button" className="sf-round-btn" data-testid="sf-window-minimise" aria-label="Minimise chat" onClick={floor.minimise}>
        <Icon name="minus" size={20} />
      </button>
      <button type="button" className="sf-round-btn" data-testid="sf-window-close" aria-label="Close chat" onClick={floor.close}>
        <Icon name="x" size={20} />
      </button>
    </>
  );
  const unreadCount = floor.conversations.filter((c) => c.unread > 0).length;

  return (
    <div className="sf-root" data-testid="sf-root" data-window={windowState}>
      <div className="sf-visually-hidden" aria-live="polite" role="status" data-testid="sf-live">{floor.liveText}</div>
      <MicIndicator className="sf-root__mic" />

      <div className="sf-prompts" data-testid="sf-prompts">
        {floor.promptNotice && (
          <p className="sf-prompt-notice" role="status" data-testid="sf-prompt-notice">
            <span>{floor.promptNotice}</span>
            <button type="button" className="sf-link" aria-label="Dismiss this notice" onClick={floor.clearPromptNotice}>Dismiss</button>
          </p>
        )}
        {floor.prompts.map((p) => (
          <PromptCard
            key={p.id}
            prompt={p}
            onOpen={() => void floor.openPromptCard(p.id)}
            onDismiss={() => floor.dismissPromptCard(p.id)}
            onReport={() => setReporting({ id: p.id, who: `${p.sender?.name || 'shop staff'} at ${p.shop?.name || 'a shop'}` })}
          />
        ))}
      </div>

      {orphanCalls.map((c) => (
        <div key={c.id} className="sf-call sf-call--bar sf-call--orphan" data-testid="sf-call-orphan" role="group" aria-label="Voice call in progress elsewhere">
          <p>You have a voice call in progress in another tab or window.</p>
          <button type="button" className="sf-btn sf-btn--small sf-btn--danger" data-testid="sf-call-orphan-end"
            onClick={() => void callEnd(token, callBase('customer', c.id)).catch(() => undefined)}>
            End that call
          </button>
        </div>
      ))}

      {windowState !== 'expanded' && callPanel('bar', false)}

      {windowState === 'minimised' && (
        <div className="sf-window sf-window--minimised" data-testid="sf-window" data-state="minimised">
          <button type="button" className="sf-bubble" data-testid="sf-window-expand" onClick={floor.expand}
            aria-label={`Open your shop chats${floor.unreadTotal ? `, ${floor.unreadTotal} unread` : ''}`}>
            <Icon name="chat" size={22} />
            <span className="sf-bubble__label">Chat</span>
            {floor.unreadTotal > 0 && <span className="sf-unread" data-testid="sf-unread">{floor.unreadTotal}</span>}
          </button>
        </div>
      )}

      {windowState === 'expanded' && (
        <div
          ref={windowRef}
          className="sf-window sf-window--expanded"
          data-testid="sf-window"
          data-state="expanded"
          role="dialog"
          aria-modal="false"
          aria-label={title}
          tabIndex={-1}
          onKeyDown={onWindowKeyDown}
        >
          {(stage || !active) && (
            <header className="sf-window__header">
              <div className="sf-window__title">
                <span className="sf-window__mark" aria-hidden="true"><Icon name={stage ? 'phone' : 'chat'} size={18} /></span>
                <h2 data-testid="sf-window-title">{stage ? 'Voice call' : 'Your shop chats'}</h2>
              </div>
              {windowControls}
            </header>
          )}

          {stage ? callPanel('stage', !!active) : callPanel('bar', callLive && !!active)}

          {active ? (
            <div className="sf-window__thread" hidden={stage}>
              <ShopFloorThread
                key={active.id}
                token={token}
                side="customer"
                base={conversationBase('customer', active.id)}
                conversation={active}
                onConversation={floor.patchConversation}
                announce={floor.announce}
                micBusy={callLive}
                leading={showBack ? (
                  <button type="button" className="sf-round-btn" data-testid="sf-back" aria-label="All conversations" onClick={floor.showList}>
                    <Icon name="arrowLeft" size={20} />
                  </button>
                ) : null}
                toolbar={(
                  <button type="button" className="sf-round-btn sf-round-btn--call" data-testid="sf-call-start" aria-label="Call this shop"
                    disabled={callLive || call.busy || active.blocked} onClick={() => void startCall()}>
                    <Icon name="phone" size={18} />
                  </button>
                )}
                trailing={stage ? null : windowControls}
              />
            </div>
          ) : floor.activeConversationId ? (
            <p className="sf-window__empty" role="status">Opening the conversation…</p>
          ) : floor.conversations.length === 0 ? (
            <div className="sf-window__empty" data-testid="sf-empty">
              <span className="sf-window__empty-mark" aria-hidden="true"><Icon name="chat" size={28} /></span>
              <p>You have no shop chats yet. Open a shop and choose “Chat with this shop”.</p>
            </div>
          ) : (
            <div className="sf-window__list">
              {floor.conversations.length > 1 && (
                <div className="sf-search">
                  <label className="sf-search__field">
                    <Icon name="search" size={16} />
                    <span className="sf-visually-hidden">Search your shop chats</span>
                    <input type="search" data-testid="sf-conversation-search" placeholder="Search shops" value={query}
                      onChange={(e) => setQuery(e.target.value)} />
                  </label>
                  <div className="sf-filter" role="group" aria-label="Show">
                    <button type="button" className="sf-chip" aria-pressed={!onlyUnread} onClick={() => setOnlyUnread(false)}>All</button>
                    <button type="button" className="sf-chip" data-testid="sf-filter-unread" aria-pressed={onlyUnread} onClick={() => setOnlyUnread(true)}>
                      Unread{unreadCount ? ` · ${unreadCount}` : ''}
                    </button>
                  </div>
                </div>
              )}
              {shown.length === 0 ? (
                <p className="sf-window__empty" role="status">{onlyUnread ? 'Nothing unread.' : 'No shop matches your search.'}</p>
              ) : (
                <ul className="sf-list" data-testid="sf-conversation-list" aria-label="Your shop chats">
                  {shown.map((c) => <ConversationItem key={c.id} c={c} onOpen={floor.openConversation} />)}
                </ul>
              )}
            </div>
          )}
          <PrivacyIndicator settings={floor.settings} onChange={() => setPrivacyOpen(true)} />
        </div>
      )}

      {privacyOpen && <PrivacySettings floor={floor} onClose={() => setPrivacyOpen(false)} />}
      {mic.dialog}
      {reporting && (
        <SfDialog testId="sf-prompt-report-dialog" title={`Report ${reporting.who}`} onCancel={() => setReporting(null)}>
          <p className="sf-dialog__text">
            The shop is reported to Weespas and blocked. The text of the prompt is not kept, so it is not part of the report.
          </p>
          <label className="sf-field">
            <span>Reason</span>
            <select data-testid="sf-prompt-report-reason" value={reportReason} onChange={(e) => setReportReason(e.target.value as SfReportReason)}>
              {SF_REPORT_REASONS.map((reason) => (
                <option key={reason} value={reason}>{reason.charAt(0).toUpperCase() + reason.slice(1)}</option>
              ))}
            </select>
          </label>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" data-testid="sf-prompt-report-cancel" onClick={() => setReporting(null)}>Cancel</button>
            <button type="button" className="sf-btn sf-btn--primary" data-testid="sf-prompt-report-submit"
              onClick={() => { const id = reporting.id; setReporting(null); void floor.reportPromptCard(id, reportReason); }}>
              Report and block
            </button>
          </div>
        </SfDialog>
      )}
    </div>
  );
};

export default ShopFloorChatWindow;
