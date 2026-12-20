import { describe, expect, it } from 'vitest';
import { distanceMeters, formatMeters } from './geo';

describe('geo', () => {
  it('measures great-circle distance (Nairobi CBD → Westlands ≈ 2.2 km)', () => {
    const d = distanceMeters({ lat: -1.2864, lng: 36.8172 }, { lat: -1.2676, lng: 36.8108 });
    expect(d).toBeGreaterThan(2000);
    expect(d).toBeLessThan(2300);
  });

  it('refuses what is not a coordinate', () => {
    expect(distanceMeters(null, { lat: 0, lng: 0 })).toBeNull();
    expect(distanceMeters({ lat: 91, lng: 0 }, { lat: 0, lng: 0 })).toBeNull();
    expect(distanceMeters({ lat: Number.NaN, lng: 0 }, { lat: 0, lng: 0 })).toBeNull();
  });

  it.each([
    [null, ''],
    [12, 'Here'],
    [347, '350 m'],
    [999, '1.0 km'],
    [2412, '2.4 km'],
    [38_400, '38 km'],
  ])('formats %s m as “%s”', (m, text) => {
    expect(formatMeters(m)).toBe(text);
  });
});
