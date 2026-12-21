// The call panel — the same for the customer and for the member who answered. It shows the state
// in words, who answered, the elapsed time, mute and end, and the fixed line that the call is
// not recorded. The other side is played through a hidden <audio autoplay>.
//
// Two layouts of the same panel (2026-12-20 redesign):
//   stage  full-bleed over its container (the chat window's body, the console's call area): the
//          other party large in the middle, a floating control pill at the bottom — microphone,
//          back to the conversation (when offered), and the red end button carrying the time;
//   bar    a compact strip (the window minimised or the conversation shown): the same controls,
//          smaller. Both carry the same test ids, words and controls.
import React from 'react';
import { SF_LIVE_CALL_STATES, type SfCallState } from '../../api/shopfloor';
import type { ShopFloorCall } from '../../hooks/useShopFloorCall';
import Icon from '../ui/Icon';
import { formatElapsed, useNow } from './format';
import { SfAvatar } from './ui';

const STATE_TEXT: Record<SfCallState, string> = {
  ringing: 'Ringing…',
  accepted: 'Connecting…',
  connected: 'Connected',
  ended: 'Call ended',
  missed: 'No answer',
  declined: 'Call declined',
  failed: 'The call could not connect',
};

export interface CallPanelProps {
  call: ShopFloorCall;
  withName: string;
  avatar?: string | null;
  variant?: 'stage' | 'bar';
  /** Offered in the customer's window: switch between the full call view and the conversation. */
  onToggleView?: () => void;
}

export const ShopFloorCallPanel: React.FC<CallPanelProps> = ({ call, withName, avatar = null, variant = 'bar', onToggleView }) => {
  const doc = call.call;
  const now = useNow(!!doc && call.connectedAt !== null);
  if (!doc) {
    return call.error ? (
      <p className="sf-call__error" role="alert" data-testid="sf-call-error">{call.error}</p>
    ) : null;
  }
  const live = SF_LIVE_CALL_STATES.includes(doc.state);
  const elapsed = call.connectedAt !== null ? formatElapsed(now - call.connectedAt) : null;
  const stage = variant === 'stage';

  return (
    <div
      className={`sf-call sf-call--${variant}`}
      data-testid="sf-call-panel"
      data-state={doc.state}
      data-variant={variant}
      role="group"
      aria-label={`Voice call with ${withName}`}
    >
      <div className="sf-call__who-row">
        <span className={`sf-call__face${live ? ' sf-call__face--live' : ''}`}>
          <SfAvatar src={avatar} name={withName} size={stage ? 88 : 40} />
        </span>
        <p className="sf-call__state" role="status">
          <strong className="sf-call__name">Voice call with {withName}</strong>
          <span className="sf-call__line">
            <span data-testid="sf-call-state">{STATE_TEXT[doc.state] ?? doc.state}</span>
            {elapsed !== null && <span className="sf-call__elapsed" data-testid="sf-call-elapsed">{elapsed}</span>}
          </span>
        </p>
      </div>
      {doc.answered_by && (
        <p className="sf-call__who" data-testid="sf-call-answered-by">
          Answered by {doc.answered_by.name || 'shop staff'}
          {doc.answered_by.role_title ? ` · ${doc.answered_by.role_title}` : ''}
        </p>
      )}
      <p className="sf-call__note" data-testid="sf-call-not-recorded">
        <Icon name="lock" size={13} />
        This call is not recorded.
      </p>
      {call.error && <p className="sf-call__error" role="alert" data-testid="sf-call-error">{call.error}</p>}
      <div className="sf-call__pill">
        {live ? (
          <>
            <button type="button" className={`sf-call__ctl${call.muted ? ' sf-call__ctl--on' : ''}`} data-testid="sf-call-mute"
              aria-pressed={call.muted} aria-label={call.muted ? 'Unmute microphone' : 'Mute microphone'} onClick={call.toggleMute}>
              <Icon name={call.muted ? 'micOff' : 'mic'} size={20} />
            </button>
            {onToggleView && (
              <button type="button" className="sf-call__ctl" data-testid="sf-call-view"
                aria-label={stage ? 'Show the conversation' : 'Show the call'} onClick={onToggleView}>
                <Icon name={stage ? 'chat' : 'expand'} size={20} />
              </button>
            )}
            <button type="button" className="sf-call__end" data-testid="sf-call-end" aria-label="End call" onClick={() => void call.end()}>
              <Icon name="phoneOff" size={20} />
              <span aria-hidden="true">{elapsed ?? 'End'}</span>
            </button>
          </>
        ) : (
          <button type="button" className="sf-btn sf-btn--small" data-testid="sf-call-dismiss" onClick={call.dismiss}>
            Close
          </button>
        )}
      </div>
      {/* the other side's voice; nothing is recorded */}
      <audio ref={call.remoteAudioRef} autoPlay hidden data-testid="sf-call-audio" />
    </div>
  );
};
