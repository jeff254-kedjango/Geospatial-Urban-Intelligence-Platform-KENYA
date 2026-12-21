// Small shared pieces of the shop-floor UI: the focus-trapped dialog used for every consent and
// confirmation, the microphone indicator, avatars and the development-data badge.
// (Formatting and timings live in ./format so this file exports components only.)
import React, { useEffect, useId, useRef, useState } from 'react';
import TrustedImage from '../ui/TrustedImage';
import { formatElapsed, useNow } from './format';
import { useMicState } from './mic';

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

interface DialogProps {
  testId: string;
  title: string;
  onCancel: () => void;
  children: React.ReactNode;
  /** A short icon / illustration above the title (decorative). */
  badge?: React.ReactNode;
}

/**
 * A modal dialog: role="dialog", aria-modal, labelled by its title; focus moves in, Tab cycles
 * inside, Escape cancels, and focus returns to whatever had it before.
 */
export const SfDialog: React.FC<DialogProps> = ({ testId, title, onCancel, children, badge }) => {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const node = ref.current;
    const first = node?.querySelector<HTMLElement>(FOCUSABLE);
    (first ?? node)?.focus();
    return () => {
      if (previous && typeof previous.focus === 'function' && document.contains(previous)) previous.focus();
    };
  }, []);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      cancelRef.current();
      return;
    }
    if (e.key !== 'Tab') return;
    const items = Array.from(ref.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []);
    if (items.length === 0) {
      e.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !ref.current?.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !ref.current?.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  };

  return (
    <div className="sf-dialog__backdrop">
      <div
        ref={ref}
        className="sf-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid={testId}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        {badge && <span className="sf-dialog__badge" aria-hidden="true">{badge}</span>}
        <h2 id={titleId} className="sf-dialog__title">{title}</h2>
        {children}
      </div>
    </div>
  );
};

let indicatorOwner: symbol | null = null;

/**
 * The microphone indicator: a red dot, the words, and the elapsed time — shown for as long as any
 * microphone track is live (a voice note being recorded, or a call), and removed only when the
 * tracks have been stopped. Several surfaces mount one; only the first shows it, so there is
 * exactly one on the page.
 */
export const MicIndicator: React.FC<{ className?: string }> = ({ className }) => {
  const mic = useMicState();
  const me = useRef(Symbol('mic-indicator'));
  const [owner, setOwner] = useState(false);
  const now = useNow(mic.live > 0);

  useEffect(() => {
    const id = me.current;
    if (indicatorOwner === null) {
      indicatorOwner = id;
      setOwner(true);
    }
    return () => {
      if (indicatorOwner === id) indicatorOwner = null;
    };
  }, []);

  const visible = owner && mic.live > 0;
  return (
    <div className={`sf-mic-live${className ? ` ${className}` : ''}`} aria-live="polite">
      {visible && (
        <span className="sf-mic-indicator" data-testid="sf-mic-indicator">
          <span className="sf-mic-indicator__dot" aria-hidden="true" />
          Microphone on · {formatElapsed(now - (mic.since ?? now))}
        </span>
      )}
    </div>
  );
};

/**
 * A round avatar: the image when there is one the app may load, otherwise the initial on a tinted
 * disc. Decorative (the name is beside it). `present` adds the green "in the shop now" dot — only
 * where the server says so (a member's view of a customer); a shop has no online state to show.
 */
export const SfAvatar: React.FC<{ src?: string | null; name?: string | null; size?: number; present?: boolean }> = ({
  src, name, size = 28, present = false,
}) => {
  const style = { width: size, height: size, fontSize: Math.max(11, Math.round(size * 0.4)) };
  const initial = (
    <span className="sf-avatar sf-avatar--initial" style={style} aria-hidden="true">
      {(name ?? '?').trim().charAt(0).toUpperCase() || '?'}
    </span>
  );
  const face = src ? <TrustedImage className="sf-avatar" src={src} alt="" style={style} fallback={initial} /> : initial;
  if (!present) return face;
  return (
    <span className="sf-avatar-wrap" aria-hidden="true">
      {face}
      <span className="sf-avatar__dot" />
    </span>
  );
};

/** "Development data" / "Provenance unknown" — nothing for a real shop. */
export const DevBadge: React.FC<{ development: boolean | null | undefined }> = ({ development }) => {
  if (development === false) return null;
  return (
    <span className="sf-dev-badge" data-testid="sf-dev-badge">
      {development === true ? 'Development data' : 'Provenance unknown'}
    </span>
  );
};
