// Closed-shop acceptance (shop-operations.md §9.7): the countdown hook and the words of AcceptanceStatus - kept
// out of the component file so that file exports components only. Nothing here decides a state: the server does.
import { useEffect, useRef, useState } from 'react';
import type { ShopOrderAcceptance } from '../../../api/shopOperations';

/** Milliseconds left until `acceptance.deadline`, by the SERVER's clock (offset taken from `evaluated_at` when the
 *  answer arrived). Ticks once a second only while the order awaits acceptance and time is left. */
export function useAcceptanceCountdown(acceptance: ShopOrderAcceptance | null | undefined, onElapsed?: () => void): number | null {
  const awaiting = acceptance?.state === 'awaiting';
  const deadline = acceptance ? Date.parse(acceptance.deadline) : NaN;
  const evaluated = acceptance ? Date.parse(acceptance.evaluated_at) : NaN;
  // server − device, fixed when this answer arrived (a new answer re-syncs it)
  const offset = useRef(0);
  const synced = useRef<string | null>(null);
  if (acceptance && synced.current !== acceptance.evaluated_at) {
    synced.current = acceptance.evaluated_at;
    offset.current = Number.isFinite(evaluated) ? evaluated - Date.now() : 0;
  }
  const left = () => (Number.isFinite(deadline) ? Math.max(0, deadline - (Date.now() + offset.current)) : 0);
  const [remaining, setRemaining] = useState<number>(() => left());
  const elapsedFor = useRef<string | null>(null);
  const onElapsedRef = useRef(onElapsed);
  onElapsedRef.current = onElapsed;

  useEffect(() => {
    if (!awaiting) return undefined;
    const tick = () => {
      const ms = left();
      setRemaining(ms);
      if (ms <= 0 && acceptance && elapsedFor.current !== acceptance.evaluated_at) {
        elapsedFor.current = acceptance.evaluated_at;          // once per server answer
        onElapsedRef.current?.();
      }
      return ms;
    };
    if (tick() <= 0) return undefined;
    const id = window.setInterval(() => { if (tick() <= 0) window.clearInterval(id); }, 1000);
    return () => window.clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- re-armed by each server answer (evaluated_at / deadline)
  }, [awaiting, acceptance?.deadline, acceptance?.evaluated_at]);

  return awaiting ? remaining : null;
}

/** `m:ss` of a duration in milliseconds (rounded up: "0:01" until the very end). */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

/** The deadline as this device's clock reads it, e.g. "14:05". */
export function deadlineClock(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** "5 minutes" / "40 seconds" — the window the server reports. */
export function windowWords(seconds: number): string {
  if (seconds >= 60 && seconds % 60 === 0) {
    const m = seconds / 60;
    return `${m} minute${m === 1 ? '' : 's'}`;
  }
  return `${seconds} second${seconds === 1 ? '' : 's'}`;
}

/** A short state word for a list row: only while the acceptance decides the row (awaiting / expired), else null. */
export function acceptanceLabel(order: { acceptance?: ShopOrderAcceptance | null; fulfilment_status: string },
  viewer: 'customer' | 'shop' = 'customer'): string | null {
  const state = order.acceptance?.state;
  if (state === 'awaiting') {
    const until = deadlineClock(order.acceptance?.deadline ?? '');
    return viewer === 'shop' ? `Needs your acceptance by ${until}` : `Waiting for the shop to accept (until ${until})`;
  }
  if (state === 'expired') return 'Cancelled automatically';
  if (state === 'declined' && order.fulfilment_status === 'cancelled') return 'Declined by the shop';
  return null;
}
