// Shared, non-component pieces of the shop-floor UI: timings, formatting and the clock hook.
// (Kept out of the component files so Fast Refresh can treat those as pure component modules.)
import { useEffect, useState } from 'react';
import type { SfMessage } from '../../api/shopfloor';

export const MESSAGE_POLL_MS = 1000;
/** Every Nth poll re-reads the latest page, so the status of sent messages (delivered / read) moves. */
export const STATUS_REFRESH_EVERY = 3;
export const VOICE_NOTE_MAX_MS = 120_000;
export const CONSOLE_POLL_MS = 1000;
/** … and while no conversation is open in the console (presence, calls, prompt states): UX sweep F-04. */
export const CONSOLE_IDLE_POLL_MS = 2500;
/** Messages of one sender closer together than this are drawn as one group. */
export const GROUP_GAP_MS = 5 * 60_000;

export const SF_EMOJI: readonly string[] = [
  '😀', '😂', '😊', '😍', '🥰', '😉', '😎', '🤔',
  '😢', '😅', '🙏', '👍', '👎', '👏', '🙌', '👋',
  '❤️', '🔥', '✨', '🎉', '✅', '❌', '🛒', '📦',
];

/** m:ss */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatTime(iso: string | null | undefined): string {
  const d = parse(iso);
  return d ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
}

/** A local calendar-day key ("2026-12-20"), or '' without a date. */
export function dayKey(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return '';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** "Today", "Yesterday", or the date — the label of a day separator in a thread. */
export function formatDay(iso: string | null | undefined, now: Date = new Date()): string {
  const d = parse(iso);
  if (!d) return '';
  const start = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((start(now) - start(d)) / 86_400_000);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return d.toLocaleDateString([], { weekday: days < 7 ? 'long' : undefined, day: 'numeric', month: 'short',
    year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' });
}

/** The time of a conversation's last message in a list: the time today, else "Yesterday" or the date. */
export function formatListTime(iso: string | null | undefined, now: Date = new Date()): string {
  const day = formatDay(iso, now);
  return day === 'Today' ? formatTime(iso) : day;
}

/** Why the SENDER's attachment did not reach the other side (the recipient never gets such a message). */
export function attachmentFailureText(message: Pick<SfMessage, 'failure'>): string {
  return message.failure === 'attachment-unsafe'
    ? 'Not delivered — failed the safety scan'
    : 'Not delivered — could not be scanned';
}

/** Re-renders every `everyMs` while `active`; returns Date.now(). */
export function useNow(active: boolean, everyMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(id);
  }, [active, everyMs]);
  return now;
}

/**
 * The previous list when nothing in it changed, otherwise a new list that keeps every unchanged
 * item's identity — so memoised rows skip their render on a poll that brought nothing new.
 */
export function reconcileById<T extends { id: string }>(prev: readonly T[], next: readonly T[]): T[] {
  const old = new Map(prev.map((item) => [item.id, item] as const));
  let changed = prev.length !== next.length;
  const out = next.map((item, i) => {
    const before = old.get(item.id);
    if (before && sameJson(before, item)) {
      if (prev[i] !== before) changed = true;
      return before;
    }
    changed = true;
    return item;
  });
  return changed ? out : (prev as T[]);
}

export function sameJson(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}
