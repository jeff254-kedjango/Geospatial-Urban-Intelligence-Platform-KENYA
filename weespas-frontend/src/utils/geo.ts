// geo — distance between two points on the earth, for "how far is this branch from me" (storefront).
// Everything here runs in the browser: the viewer's position is used to compute a distance on the device
// and is never sent anywhere by these helpers.

export interface LatLng {
  lat: number;
  lng: number;
}

const EARTH_RADIUS_M = 6_371_008.8;      // mean radius (IUGG)

function isCoordinate(p: LatLng | null | undefined): p is LatLng {
  return !!p && Number.isFinite(p.lat) && Number.isFinite(p.lng) && Math.abs(p.lat) <= 90 && Math.abs(p.lng) <= 180;
}

/** Great-circle (haversine) distance in metres; null when either point is missing or not a coordinate. */
export function distanceMeters(a: LatLng | null | undefined, b: LatLng | null | undefined): number | null {
  if (!isCoordinate(a) || !isCoordinate(b)) return null;
  const rad = (d: number) => (d * Math.PI) / 180;
  const dLat = rad(b.lat - a.lat);
  const dLng = rad(b.lng - a.lng);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLng / 2) ** 2;
  return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** "Here", "350 m", "2.4 km", "38 km" — rounded the way a person reads a distance. */
export function formatMeters(meters: number | null | undefined): string {
  if (meters == null || !Number.isFinite(meters) || meters < 0) return '';
  if (meters < 30) return 'Here';
  const rounded = Math.round(meters / 10) * 10;
  if (rounded < 1000) return `${rounded} m`;
  const km = meters / 1000;
  return km < 10 ? `${km.toFixed(1)} km` : `${Math.round(km)} km`;
}
