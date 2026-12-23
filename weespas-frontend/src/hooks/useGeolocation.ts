/* ==========================================================================
   useGeolocation Hook — M17-B: the device position ONLY under the person's current "Allow location" (purpose
   `discovery`, location/consent.ts), rounded to ~1 km. requestLocation() (a person's action): the device under a
   grant, the chosen area under a manual choice, otherwise the consent dialog — whose answer comes back as a
   RESULT_EVENT. requestLocation({ passive: true }) (a page's own mount): a grant or a manual area, else NOTHING —
   no prompt and no dialog on page load.
   ========================================================================== */

import { useState, useCallback, useEffect } from 'react';
import {
  RESULT_EVENT, consentedPosition, isGranted, manualPlace, requestLocationConsent, type Place,
} from '../location/consent';

interface GeolocationState {
  latitude: number | null;
  longitude: number | null;
  loading: boolean;
  error: string | null;
}

export function useGeolocation() {
  const [state, setState] = useState<GeolocationState>({
    latitude: null,
    longitude: null,
    loading: false,
    error: null,
  });

  const use = (p: Place) => setState({ latitude: p.lat, longitude: p.lng, loading: false, error: null });

  useEffect(() => {
    const onPlace = (e: Event) => use((e as CustomEvent<Place>).detail);
    window.addEventListener(RESULT_EVENT, onPlace);
    return () => window.removeEventListener(RESULT_EVENT, onPlace);
  }, []);

  const requestLocation = useCallback((opts?: { passive?: boolean } | unknown) => {
    const passive = !!(opts && typeof opts === 'object' && 'passive' in opts && (opts as { passive?: boolean }).passive);
    const manual = manualPlace();
    if (manual) { use(manual); return; }
    if (!isGranted()) {
      if (!passive) requestLocationConsent('discovery');
      return;
    }
    setState((prev) => ({ ...prev, loading: true, error: null }));
    void consentedPosition().then((place) => {
      if (place) use(place);
      else setState((prev) => ({ ...prev, loading: false, error: 'Failed to get location' }));
    });
  }, []);

  return { ...state, requestLocation };
}
