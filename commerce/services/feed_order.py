"""Proximity-first ordering and business diversity for the buyer surfaces (Owner, 2026-12-20).

The Owner's rule: "goods from the neighbourhood are seen first … visibility is judged by proximity, not by
association", and the feed must not run several items of the same shop / business back to back. Two pure,
deterministic functions implement it, shared by the proximity feed (services/feed.py) and the Quick Buys near
bucket (services/quick_buys.py), so the surfaces cannot drift:

* ``band_of`` — the distance BAND of an item, measured from the viewer to the item's OWN shop location (a
  listing's point is its shop's point — services/catalog.py and services/businesses.py keep them equal). Never the
  business's nearest branch: a business with a near branch and a far branch has two shops, and each shop's items
  carry that shop's own distance. Items are ordered by band first and by the organic score only inside a band, so
  no freshness / intent / promotion / media nudge can lift an item over one in a nearer band.

* ``diversify`` — a greedy, bounded re-ordering of an already band-ordered list. At each position it takes the
  FIRST remaining item (in proximity order) whose business is not among the businesses of the previous
  ``window - 1`` placed items; failing that, the first whose business differs from the item just placed; failing
  that (every candidate belongs to the business just placed) the next item in order. The search per position is
  bounded by ``lookahead`` items AND to the current band and the next one: diversity may pull an item of another
  business forward by at most one band, never a far item into the neighbourhood. Consequently two consecutive items
  of the same business appear only when every remaining item in the current and the next band (within the
  lookahead) belongs to that business.

Both are pure functions of their input order, so a feed built from the same candidates is the same list on every
request — the id-anchored keyset cursor in services/feed.py stays exact (no duplicates, no gaps).
"""
from __future__ import annotations

from bisect import bisect_left
from typing import Callable, Hashable, Sequence, TypeVar

T = TypeVar("T")


def band_of(distance_m: float, edges: Sequence[float]) -> int:
    """Index of the distance band: 0 for ``distance_m <= edges[0]``, … ``len(edges)`` beyond the last edge."""
    return bisect_left(list(edges), float(distance_m))


def diversify(
    items: Sequence[T],
    *,
    business: Callable[[T], Hashable],
    band: Callable[[T], int],
    window: int,
    lookahead: int,
) -> list[T]:
    """Re-order ``items`` (already sorted by band, then rank) so the same business does not repeat within
    ``window`` consecutive positions where the rule above allows it. ``window <= 1`` returns the input order."""
    if window <= 1 or len(items) < 2:
        return list(items)
    remaining = list(items)
    out: list[T] = []
    look = max(1, lookahead)
    while remaining:
        head_band = band(remaining[0])
        recent = [business(x) for x in out[-(window - 1):]]
        last = recent[-1] if recent else None
        limit = min(len(remaining), look)
        pick = None
        for i in range(limit):                      # 1) not seen within the window
            c = remaining[i]
            if band(c) > head_band + 1:
                break
            if business(c) not in recent:
                pick = i
                break
        if pick is None and last is not None:       # 2) at least not the item just placed
            for i in range(limit):
                c = remaining[i]
                if band(c) > head_band + 1:
                    break
                if business(c) != last:
                    pick = i
                    break
        out.append(remaining.pop(pick if pick is not None else 0))  # 3) unavoidable: one business left
    return out


def max_run(seq: Sequence[Hashable]) -> int:
    """Longest run of equal consecutive keys (0 for an empty sequence) — used by the tests and the e2e check."""
    best = run = 0
    prev = object()
    for k in seq:
        run = run + 1 if k == prev else 1
        prev = k
        best = max(best, run)
    return best
