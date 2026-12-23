// M17-B2 — the person's location choice, per purpose (24 §3.1): the browser geolocation API is called ONLY after
// "Allow location" under the CURRENT notice. Stored on the device (before sign-in) and recorded by the server for the
// session / account (POST /api/v1/sessions/location-consent), which also refuses a location without it. Positions
// leave the device rounded to 2 decimals (~1.1 km). "Choose location manually" uses an area's public centre — never
// the device. Revoking stops collection and deletes the stored positions (server).
import { API_BASE_URL } from '../api/config';

export const NOTICE_VERSION = '2026-12-23';            // = weespas/services/location_consent.py NOTICE_VERSION
export type Purpose = 'discovery' | 'shop_insights';
export type Decision = 'granted' | 'declined' | 'manual' | 'revoked';
export interface Choice { decision: Decision; notice_version: string; area?: string; at: string }
export interface Place { lat: number; lng: number; source: 'device' | 'manual'; area?: string }

export const OPEN_EVENT = 'pe:location-consent-open';
export const RESULT_EVENT = 'pe:location-result';
const key = (p: Purpose) => `pe.location.${p}`;

/** Public centres of areas (places, not people), 2 decimals — the manual alternative needs no device coordinates. */
export const AREAS: { name: string; lat: number; lng: number }[] = [
  { name: 'Nairobi CBD', lat: -1.29, lng: 36.82 }, { name: 'Westlands, Nairobi', lat: -1.27, lng: 36.81 },
  { name: 'Kilimani, Nairobi', lat: -1.29, lng: 36.78 }, { name: 'Karen, Nairobi', lat: -1.32, lng: 36.71 },
  { name: 'Eastleigh, Nairobi', lat: -1.28, lng: 36.85 }, { name: 'Thika', lat: -1.03, lng: 37.07 },
  { name: 'Mombasa', lat: -4.04, lng: 39.67 }, { name: 'Kisumu', lat: -0.09, lng: 34.77 },
  { name: 'Nakuru', lat: -0.30, lng: 36.07 }, { name: 'Eldoret', lat: 0.51, lng: 35.27 },
  { name: 'Dar es Salaam', lat: -6.79, lng: 39.21 }, { name: 'Arusha', lat: -3.37, lng: 36.68 },
  { name: 'Kinshasa', lat: -4.32, lng: 15.31 }, { name: 'Lubumbashi', lat: -11.66, lng: 27.48 },
  { name: 'Mogadishu', lat: 2.05, lng: 45.32 }, { name: 'Hargeisa', lat: 9.56, lng: 44.06 },
  { name: 'Addis Ababa', lat: 9.03, lng: 38.74 }, { name: 'Bahir Dar', lat: 11.59, lng: 37.39 },
];

export const coarsen = (x: number): number => Math.round(x * 100) / 100;

export function readChoice(p: Purpose = 'discovery'): Choice | null {
  try {
    const raw = window.localStorage.getItem(key(p));
    return raw ? (JSON.parse(raw) as Choice) : null;
  } catch {
    return null;
  }
}

export function isGranted(p: Purpose = 'discovery'): boolean {
  const c = readChoice(p);
  return !!c && c.decision === 'granted' && c.notice_version === NOTICE_VERSION;
}

export function manualPlace(p: Purpose = 'discovery'): Place | null {
  const c = readChoice(p);
  if (!c || c.decision !== 'manual' || !c.area) return null;
  const a = AREAS.find((x) => x.name === c.area);
  return a ? { lat: a.lat, lng: a.lng, source: 'manual', area: a.name } : null;
}

/** Record a choice on the device AND with the server (the server is the authority that refuses a location without
 *  it). Resolves with the server's answer, or null when it could not be reached (the device choice still holds). */
export async function recordChoice(decision: Decision, opts: { purpose?: Purpose; area?: string; token?: string | null } = {}) {
  const purpose = opts.purpose ?? 'discovery';
  const choice: Choice = { decision, notice_version: NOTICE_VERSION, area: opts.area, at: new Date().toISOString() };
  try { window.localStorage.setItem(key(purpose), JSON.stringify(choice)); } catch { /* private mode */ }
  try {
    const r = await fetch(`${API_BASE_URL}/sessions/location-consent`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', ...(opts.token ? { Authorization: `Bearer ${opts.token}` } : {}) },
      body: JSON.stringify({ purpose, decision, notice_version: NOTICE_VERSION, area: opts.area ?? null }),
    });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

/** Ask the person (opens the consent dialog) for ONE purpose. Never calls the geolocation API itself. Every
 *  location-consuming capability names its purpose here; a decision for one purpose never answers another. */
export function requestLocationConsent(purpose: Purpose = 'discovery'): void {
  window.dispatchEvent(new CustomEvent<{ purpose: Purpose }>(OPEN_EVENT, { detail: { purpose } }));
}

/** The device position — ONLY under a current grant for `purpose`; otherwise null and nothing is called. Rounded. */
export function consentedPosition(p: Purpose = 'discovery', timeoutMs = 10_000): Promise<Place | null> {
  if (!isGranted(p) || typeof navigator === 'undefined' || !navigator.geolocation) return Promise.resolve(null);
  return new Promise((resolve) => {
    navigator.geolocation.getCurrentPosition(
      (pos) => resolve({ lat: coarsen(pos.coords.latitude), lng: coarsen(pos.coords.longitude), source: 'device' }),
      () => resolve(null),
      { enableHighAccuracy: false, timeout: timeoutMs, maximumAge: 5 * 60_000 },
    );
  });
}

export function announce(place: Place): void {
  window.dispatchEvent(new CustomEvent<Place>(RESULT_EVENT, { detail: place }));
}
