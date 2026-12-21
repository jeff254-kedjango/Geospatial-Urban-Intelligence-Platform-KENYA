// One message of a shop-floor conversation, and its attachment.
//
// Attachments are fetched WITH the bearer into a Blob and shown through an object URL — there is
// no public URL for one. The object URL is shared by every view of the same attachment (the
// bubble and the console's shared-media panel) and revoked when the last of them leaves.
//
// 2026-12-20 redesign: bubbles grouped by sender (the name over the first of a group), the time
// and the delivery state in words inside the bubble, voice notes with a progress waveform and a
// playback speed, location and reference cards, system lines as centred pills.
import React, { memo, useEffect, useRef, useState } from 'react';
import { fetchAttachmentBlob, type SfAttachment, type SfMessage } from '../../api/shopfloor';
import Icon from '../ui/Icon';
import TrustedImage from '../ui/TrustedImage';
import { attachmentFailureText, formatElapsed, formatTime } from './format';
import { SfAvatar } from './ui';

export type SfBubbleStatus = 'sending' | 'sent' | 'delivered' | 'read' | 'failed' | 'received';

const STATUS_TEXT: Record<SfBubbleStatus, string> = {
  sending: 'Sending…',
  sent: 'Sent',
  delivered: 'Delivered',
  read: 'Read',
  failed: 'Not delivered',
  received: '',
};

// ---- the shared object-URL cache: one fetch per attachment while anything shows it ----
interface CacheEntry { url: string | null; promise: Promise<string | null> | null; refs: number }
const blobUrls = new Map<string, CacheEntry>();

function retain(key: string): CacheEntry {
  let entry = blobUrls.get(key);
  if (!entry) {
    entry = { url: null, promise: null, refs: 0 };
    blobUrls.set(key, entry);
  }
  entry.refs += 1;
  return entry;
}

function release(key: string): void {
  const entry = blobUrls.get(key);
  if (!entry) return;
  entry.refs -= 1;
  if (entry.refs > 0) return;
  blobUrls.delete(key);
  if (entry.url) URL.revokeObjectURL(entry.url);
}

function useAttachmentUrl(token: string, base: string, attachment: SfAttachment, eager: boolean) {
  const key = `${base}|${attachment.id}`;
  const [url, setUrl] = useState<string | null>(() => blobUrls.get(key)?.url ?? null);
  const [failed, setFailed] = useState(false);
  const alive = useRef(true);
  const entryRef = useRef<CacheEntry | null>(null);

  const load = (): Promise<string | null> => {
    const entry = entryRef.current;
    if (!entry) return Promise.resolve(null);
    if (entry.url) {
      setUrl(entry.url);
      return Promise.resolve(entry.url);
    }
    if (!entry.promise) {
      entry.promise = fetchAttachmentBlob(token, base, attachment.id)
        .then((blob) => {
          if (blobUrls.get(key) !== entry) return null;     // every viewer left meanwhile
          entry.url = URL.createObjectURL(blob);
          return entry.url;
        })
        .catch(() => {
          entry.promise = null;
          return null;
        });
    }
    return entry.promise.then((made) => {
      if (!alive.current || entryRef.current !== entry) return made;
      if (made) setUrl(made);
      else setFailed(true);
      return made;
    });
  };

  useEffect(() => {
    alive.current = true;
    entryRef.current = retain(key);
    if (entryRef.current.url) setUrl(entryRef.current.url);
    else if (eager) void load();
    return () => {
      alive.current = false;
      entryRef.current = null;
      release(key);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, eager]);

  return { url, failed, load };
}

/** A clean image, shown from a blob: URL of bytes fetched with the bearer. Space is reserved while it loads. */
export const AttachmentImage: React.FC<{
  token: string; base: string; attachment: SfAttachment; className?: string; testId?: string; alt?: string;
}> = ({ token, base, attachment, className = 'sf-msg__image', testId = 'sf-image', alt = 'Image sent in this conversation' }) => {
  const { url, failed } = useAttachmentUrl(token, base, attachment, true);
  if (failed) return <span className="sf-msg__note">This image is not available.</span>;
  if (!url) return <span className={`${className} sf-msg__media-ph`} role="img" aria-label="Loading image…" />;
  // a blob: URL of bytes fetched with the bearer — the only kind of URL this image can have
  return (
    <TrustedImage className={className} src={url} localPreview alt={alt} data-testid={testId}
      fallback={<span className="sf-msg__note">This image is not available.</span>} />
  );
};

const BARS = 28;
const SPEEDS = [1, 1.5, 2] as const;

/** Decorative bar heights, stable per attachment (the bars show playback progress, not the sound). */
function barHeights(seed: string): number[] {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i += 1) h = Math.imul(h ^ seed.charCodeAt(i), 16777619);
  return Array.from({ length: BARS }, (_, i) => {
    h = Math.imul(h ^ (i + 1), 2654435761);
    return 30 + ((h >>> 0) % 70);
  });
}

const VoiceAttachment: React.FC<{ token: string; base: string; attachment: SfAttachment }> = ({ token, base, attachment }) => {
  const { url, failed, load } = useAttachmentUrl(token, base, attachment, false);
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [progress, setProgress] = useState(0);
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(1);
  const duration = attachment.duration_ms != null ? formatElapsed(attachment.duration_ms) : null;
  const heights = useRef(barHeights(attachment.id)).current;
  const wantPlay = useRef(false);

  // the element's source is the object URL (set by React once the bytes have arrived)
  useEffect(() => {
    if (!url || !wantPlay.current) return;
    wantPlay.current = false;
    const played = audio.current?.play();
    if (played && typeof played.catch === 'function') played.catch(() => undefined);
  }, [url]);

  useEffect(() => {
    if (audio.current) audio.current.playbackRate = speed;
  }, [speed, url]);

  const toggle = async () => {
    const el = audio.current;
    if (!el) return;
    if (playing) {
      el.pause();
      return;
    }
    if (url) {
      try {
        await el.play();
      } catch {
        /* playback refused by the browser */
      }
      return;
    }
    wantPlay.current = true;
    await load();
  };

  const onTime = () => {
    const el = audio.current;
    if (!el) return;
    const total = Number.isFinite(el.duration) && el.duration > 0 ? el.duration : (attachment.duration_ms ?? 0) / 1000;
    setProgress(total > 0 ? Math.min(1, el.currentTime / total) : 0);
  };
  const lit = Math.round(progress * BARS);

  return (
    <span className="sf-voicemsg">
      <button
        type="button"
        className="sf-voicemsg__play"
        data-testid="sf-voice-play"
        aria-label={playing ? 'Pause voice note' : `Play voice note${duration ? `, ${duration}` : ''}`}
        onClick={toggle}
      >
        <Icon name={playing ? 'pause' : 'play'} size={18} />
      </button>
      <span className="sf-voicemsg__body">
        <span className="sf-voicemsg__wave" aria-hidden="true">
          {heights.map((height, i) => (
            <span key={i} className={i < lit ? 'is-lit' : undefined} style={{ height: `${height}%` }} />
          ))}
        </span>
        <span className="sf-voicemsg__label">Voice note{duration ? ` · ${duration}` : ''}</span>
      </span>
      <button type="button" className="sf-voicemsg__speed" data-testid="sf-voice-speed"
        aria-label={`Playback speed ${speed}×. Change speed`}
        onClick={() => setSpeed((s) => SPEEDS[(SPEEDS.indexOf(s) + 1) % SPEEDS.length])}>
        {speed}×
      </button>
      {failed && <span className="sf-msg__note">This voice note is not available.</span>}
      <audio
        ref={audio}
        src={url ?? undefined}
        preload="none"
        data-testid="sf-voice-audio"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => { setPlaying(false); setProgress(0); }}
        onTimeUpdate={onTime}
      />
    </span>
  );
};

/** A location: the coordinates and a link to OpenStreetMap — no embedded third-party map. */
export const LocationCard: React.FC<{ location: NonNullable<SfMessage['location']> }> = ({ location }) => {
  const lat = Number(location.lat).toFixed(5);
  const lng = Number(location.lng).toFixed(5);
  return (
    <span className="sf-msg__location" data-testid="sf-location-card">
      <span className="sf-msg__location-pin" aria-hidden="true"><Icon name="mapPin" size={20} /></span>
      <span className="sf-msg__location-text">
        <strong>Location shared</strong>
        <span>
          {lat}, {lng}
          {location.accuracy_m != null ? ` (within about ${Math.round(location.accuracy_m)} m)` : ''}
        </span>
        <a
          href={`https://www.openstreetmap.org/?mlat=${lat}&mlon=${lng}#map=17/${lat}/${lng}`}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="sf-location-link"
        >
          Open in OpenStreetMap
        </a>
      </span>
    </span>
  );
};

export interface BubbleProps {
  token: string;
  base: string;
  message: SfMessage;
  /** Overrides the server's status (a message still being sent, or one whose send failed). */
  status?: SfBubbleStatus;
  error?: string | null;
  onRetry?: () => void;
  onDiscard?: () => void;
  /** First / last message of a run by the same sender (the name is shown over the first). */
  groupStart?: boolean;
  groupEnd?: boolean;
}

const StatusMark: React.FC<{ shown: SfBubbleStatus }> = ({ shown }) => {
  if (!STATUS_TEXT[shown]) return null;
  const icon = shown === 'read' ? 'checkDouble' : shown === 'delivered' ? 'checkDouble' : shown === 'sent' ? 'check' : shown === 'sending' ? 'clock' : 'alertTriangle';
  return (
    <span className={`sf-msg__status sf-msg__status--${shown}`} data-testid="sf-message-status">
      <Icon name={icon} size={12} />
      {STATUS_TEXT[shown]}
    </span>
  );
};

const ShopFloorMessageRow: React.FC<BubbleProps> = ({
  token, base, message, status, error, onRetry, onDiscard, groupStart = true, groupEnd = true,
}) => {
  const shown: SfBubbleStatus = status ?? (message.mine ? (message.status ?? 'sent') : 'received');
  const attachment = message.attachment;
  const system = message.from === 'system';
  const who = system ? 'system' : message.mine ? 'mine' : 'theirs';

  let content: React.ReactNode;
  let media = false;
  if (message.kind === 'location' && message.location) {
    content = <LocationCard location={message.location} />;
  } else if (attachment && message.id && !status) {
    if (!attachment.available) {
      content = (
        <span className="sf-msg__failure" data-testid="sf-attachment-failure">
          <Icon name="shield" size={16} />
          {attachmentFailureText(message)}
        </span>
      );
    } else if (attachment.kind === 'audio' || message.kind === 'voice_note') {
      content = <VoiceAttachment token={token} base={base} attachment={attachment} />;
    } else {
      media = true;
      content = <AttachmentImage token={token} base={base} attachment={attachment} />;
    }
  } else if (message.kind === 'image') {
    content = <span className="sf-msg__note"><Icon name="image" size={16} /> Image</span>;
  } else if (message.kind === 'voice_note') {
    content = <span className="sf-msg__note"><Icon name="mic" size={16} /> Voice note</span>;
  } else if (message.kind === 'reference' && message.reference) {
    content = (
      <span className="sf-msg__ref" data-testid="sf-reference">
        <span className="sf-msg__ref-icon" aria-hidden="true"><Icon name="bag" size={18} /></span>
        <span>Shared {message.reference.kind}</span>
      </span>
    );
  } else if (system) {
    content = (
      <span className="sf-msg__text">
        {message.kind === 'call' && <Icon name="phone" size={13} />}
        {message.body}
      </span>
    );
  } else {
    content = <span className="sf-msg__text">{message.body}</span>;
  }

  const showSender = message.from === 'shop' && !!message.sender;
  const senderVisible = showSender && groupStart && !message.mine;

  return (
    <li
      className={`sf-msg sf-msg--${who}${groupStart ? ' sf-msg--start' : ''}${groupEnd ? ' sf-msg--end' : ''}`}
      data-testid="sf-message"
      data-from={message.from}
      data-kind={message.kind}
      data-status={shown}
      data-seq={message.seq || undefined}
    >
      {showSender && message.sender && (senderVisible ? (
        <span className="sf-msg__sender" data-testid="sf-message-sender">
          <SfAvatar src={message.sender.avatar} name={message.sender.name} size={20} />
          <span className="sf-msg__sender-name">{message.sender.name || 'Shop staff'}</span>
          {message.sender.role_title && <span className="sf-msg__sender-role">{message.sender.role_title}</span>}
          {message.sender.shop_name && <span className="sf-msg__sender-shop">{message.sender.shop_name}</span>}
        </span>
      ) : (
        // later bubbles of a run: the name is still read out (and in the text), as one plain string
        <span className="sf-visually-hidden" data-testid="sf-message-sender">
          {[message.sender.name || 'Shop staff', message.sender.role_title, message.sender.shop_name].filter(Boolean).join(' · ')}
        </span>
      ))}
      <span className={`sf-msg__bubble${media ? ' sf-msg__bubble--media' : ''}`}>
        {content}
        {!system && (
          <span className="sf-msg__meta">
            {message.created_at && <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>}
            {message.mine && <StatusMark shown={shown} />}
          </span>
        )}
      </span>
      {shown === 'failed' && (error || onRetry) && (
        <span className="sf-msg__failed" role="alert">
          {error && <span data-testid="sf-message-error">{error}</span>}
          {onRetry && (
            <button type="button" className="sf-btn sf-btn--small" data-testid="sf-retry" onClick={onRetry}>Retry</button>
          )}
          {onDiscard && (
            <button type="button" className="sf-btn sf-btn--small" data-testid="sf-discard" onClick={onDiscard}>Discard</button>
          )}
        </span>
      )}
    </li>
  );
};

/** Memoised: a poll that brings nothing new re-renders no message. */
export const ShopFloorMessage = memo(ShopFloorMessageRow);
