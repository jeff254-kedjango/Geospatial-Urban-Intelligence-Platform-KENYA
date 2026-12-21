// The phone / tablet timeline rhythm (Owner, 2026-12-20) as one pure function, so the page and its tests agree.
//
//   4 posts → Short Videos → 4 posts → Flash Sales → 4 posts → Quick Buys → 4 posts → Trending near you → 4 posts →
//   Short Videos → …
//
// One section after every POSTS_PER_SECTION posts, the four sections cycling in that order. Posts are posts (the feed
// is asked for post_kind=post); products appear only inside the sections. A section with nothing to show is SKIPPED
// in the cycle without leaving a gap — Flash Sales when no flash sale is live (they last an hour at most), Trending
// when no boost reaches the locality — and the next section takes its place. When the posts have run out, every
// section not yet shown follows once, in cycle order, so a short timeline still offers each of them.
export type CycleSection = 'shorts' | 'flash' | 'quick' | 'trending';

export const CYCLE: readonly CycleSection[] = ['shorts', 'flash', 'quick', 'trending'];
export const POSTS_PER_SECTION = 4;

export type TimelineEntry<P> =
  | { kind: 'post'; post: P }
  | { kind: 'section'; section: CycleSection; occurrence: number };

export interface CycleAvailability {
  flash: boolean;
  trending: boolean;
}

export function buildTimeline<P>(posts: readonly P[], available: CycleAvailability, ended: boolean): TimelineEntry<P>[] {
  const usable = CYCLE.filter((s) => (s === 'flash' ? available.flash : s === 'trending' ? available.trending : true));
  const out: TimelineEntry<P>[] = [];
  const seen = new Map<CycleSection, number>();
  let next = 0;
  const push = (section: CycleSection) => {
    const n = seen.get(section) ?? 0;
    seen.set(section, n + 1);
    out.push({ kind: 'section', section, occurrence: n });
  };
  posts.forEach((post, i) => {
    out.push({ kind: 'post', post });
    if ((i + 1) % POSTS_PER_SECTION === 0 && usable.length > 0) {
      push(usable[next % usable.length]);
      next += 1;
    }
  });
  if (ended) for (const s of usable) if (!seen.has(s)) push(s);
  return out;
}
