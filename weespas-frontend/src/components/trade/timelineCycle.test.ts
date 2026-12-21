import { describe, expect, it } from 'vitest';
import { buildTimeline, type TimelineEntry } from './timelineCycle';

const shape = (entries: TimelineEntry<number>[]) =>
  entries.map((e) => (e.kind === 'post' ? 'P' : e.section)).join(' ');

const posts = (n: number) => Array.from({ length: n }, (_, i) => i);

describe('the phone / tablet timeline cycle (Owner, 2026-12-20)', () => {
  it('weaves one section after every four posts, cycling Short Videos → Flash Sales → Quick Buys → Trending', () => {
    const out = buildTimeline(posts(20), { flash: true, trending: true }, false);
    expect(shape(out)).toBe(
      'P P P P shorts P P P P flash P P P P quick P P P P trending P P P P shorts',
    );
  });

  it('skips Flash Sales when none is live, without leaving a gap', () => {
    const out = buildTimeline(posts(16), { flash: false, trending: true }, false);
    expect(shape(out)).toBe('P P P P shorts P P P P quick P P P P trending P P P P shorts');
    expect(out.some((e) => e.kind === 'section' && e.section === 'flash')).toBe(false);
  });

  it('skips Trending when no boost reaches the locality', () => {
    const out = buildTimeline(posts(12), { flash: true, trending: false }, false);
    expect(shape(out)).toBe('P P P P shorts P P P P flash P P P P quick');
  });

  it('numbers each section occurrence (a repeat leads with other products)', () => {
    const out = buildTimeline(posts(20), { flash: true, trending: true }, false);
    const shorts = out.filter((e) => e.kind === 'section' && e.section === 'shorts');
    expect(shorts.map((e) => (e.kind === 'section' ? e.occurrence : -1))).toEqual([0, 1]);
  });

  it('when the posts run out, the sections not yet shown follow once', () => {
    expect(shape(buildTimeline(posts(5), { flash: true, trending: true }, true))).toBe('P P P P shorts P flash quick trending');
    expect(shape(buildTimeline(posts(0), { flash: false, trending: true }, true))).toBe('shorts quick trending');
    // still loading more: nothing is appended
    expect(shape(buildTimeline(posts(5), { flash: true, trending: true }, false))).toBe('P P P P shorts P');
  });

  it('posts are carried through untouched and in order', () => {
    const out = buildTimeline(posts(9), { flash: true, trending: true }, false);
    expect(out.filter((e) => e.kind === 'post').map((e) => (e.kind === 'post' ? e.post : -1))).toEqual(posts(9));
  });
});
