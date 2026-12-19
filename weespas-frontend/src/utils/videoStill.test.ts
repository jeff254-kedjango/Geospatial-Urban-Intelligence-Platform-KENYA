import { describe, it, expect } from 'vitest';
import { stillSize, stillTime } from './videoStill';

describe('videoStill — where and how big', () => {
  it('takes the frame at 10 % of the duration, at most 1 s, and never past the end', () => {
    expect(stillTime(30)).toBe(1);
    expect(stillTime(5)).toBe(0.5);
    expect(stillTime(0.02)).toBe(0);
    expect(stillTime(NaN)).toBe(0);
    expect(stillTime(Infinity)).toBe(0);
  });

  it('scales the longest edge down to the limit, never up, keeping the ratio', () => {
    expect(stillSize(3840, 2160)).toEqual({ width: 1600, height: 900 });
    expect(stillSize(1080, 1920)).toEqual({ width: 900, height: 1600 });
    expect(stillSize(640, 360)).toEqual({ width: 640, height: 360 });
    expect(stillSize(0, 360)).toEqual({ width: 0, height: 0 });
  });
});
