// useViewerPosition — where the person looking at a storefront is, for "how far is each branch".
//
// The browser is asked only when it may answer without a new prompt (the permission is already granted), or
// when `enabled` turns true because the person opened something that shows distances. A refusal is kept and
// not asked again for this mount. The position never leaves the device through this hook: distances are
// computed on the device (utils/geo.ts).
import { useCallback, useEffect, useRef, useState } from 'react';
import type { LatLng } from '../utils/geo';

export type ViewerPositionState =
  | { status: 'idle' | 'locating'; position: null }
  | { status: 'ready'; position: LatLng }
  | { status: 'denied' | 'unavailable'; position: null };

const OPTIONS: PositionOptions = { enableHighAccuracy: false, timeout: 8_000, maximumAge: 5 * 60_000 };

export function useViewerPosition(enabled: boolean): ViewerPositionState & { request: () => void } {
  const [state, setState] = useState<ViewerPositionState>({ status: 'idle', position: null });
  const asked = useRef(false);

  const request = useCallback(() => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      setState({ status: 'unavailable', position: null });
      return;
    }
    asked.current = true;
    setState((s) => (s.status === 'ready' ? s : { status: 'locating', position: null }));
    navigator.geolocation.getCurrentPosition(
      (p) => setState({ status: 'ready', position: { lat: p.coords.latitude, lng: p.coords.longitude } }),
      (err) => setState({ status: err.code === 1 ? 'denied' : 'unavailable', position: null }),
      OPTIONS,
    );
  }, []);

  // Already granted: answer at once, with no prompt.
  useEffect(() => {
    let cancelled = false;
    const perms = typeof navigator !== 'undefined' ? navigator.permissions : undefined;
    if (!perms?.query) return undefined;
    perms.query({ name: 'geolocation' as PermissionName }).then((p) => {
      if (!cancelled && p.state === 'granted' && !asked.current) request();
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [request]);

  // Asked for by the person (a dropdown or a map opened).
  useEffect(() => {
    if (enabled && !asked.current) request();
  }, [enabled, request]);

  return { ...state, request };
}
