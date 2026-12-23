// TrendingPills — "Trending near you" on phones and tablets (2026-12-20): the SAME boosted-products queue as the
// desktop TrendingRail (useTrending → GET /trending, one React Query cache), drawn as compact PILLS in a horizontal
// scroller instead of a board of cards, to save vertical space in the timeline.
//
// What stays the same: boosted PRODUCTS reaching the buyer's locality, each labelled "Boosted", the product's own
// photo (or its category glyph on the category colour), title, price and distance, and a tap opens the seller's
// shop. What differs by design: the rail's per-slot decay exists because the rail is a fixed-height board that cannot
// show the whole queue; a scroller shows the whole bounded queue, reachable with the prev / next buttons (a visible
// affordance) or a swipe, so nothing needs to rotate under the reader's thumb.
//
// `offset` rotates the starting pill, so a repeat of this section further down the timeline leads with other
// products. When the locality has no boosts the section keeps its height and says so in one line (2026-12-21: a
// strip that appears and then collapses moved everything below it); the timeline skips its later repeats.
import React, { useMemo, useRef } from 'react';
import { useTrending } from '../../hooks/useTrending';
import { categoryColor, categoryLabel } from '../../utils/categories';
import { formatDistance, formatPrice, type CommerceSession } from '../../api/commerce';
import CategoryIcon from './CategoryIcon';
import Icon from '../ui/Icon';
import TrustedImage from '../ui/TrustedImage';
import './TrendingPills.css';
import LoadError from '../ui/LoadError';

interface TrendingPillsProps {
  session: CommerceSession | null;
  lat: number;
  lng: number;
  onSelectSeller: (sellerId: string) => void;
  offset?: number;
  testId?: string;
  /** Data is asked for only after the posts have loaded; until then the skeleton row holds the space. */
  deferred?: boolean;
}

const TrendingPills: React.FC<TrendingPillsProps> = ({ session, lat, lng, onSelectSeller, offset = 0, testId = 'trending-pills', deferred = false }) => {
  const { data, isError, error } = useTrending(deferred ? null : session, lat, lng);
  const scroller = useRef<HTMLUListElement>(null);
  const cards = useMemo(() => {
    const q = data?.cards ?? [];
    if (q.length === 0) return q;
    const k = offset % q.length;
    return [...q.slice(k), ...q.slice(0, k)];
  }, [data, offset]);
  const loading = !!session && (deferred || data === undefined);

  if (!session) return null;

  const step = (dir: 1 | -1) => {
    const el = scroller.current;
    if (!el) return;
    const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollBy({ left: dir * Math.max(160, el.clientWidth * 0.8), behavior: reduced ? 'auto' : 'smooth' });
  };

  return (
    <section className="tr-pills" aria-label="Trending near you — boosted products" data-testid={testId}>
      <header className="tr-pills__head">
        <h3 className="tr-pills__title">Trending near you <span className="tr-pills__boosted">Boosted</span></h3>
        {(loading || cards.length > 0) && <div className="tr-pills__nav">
          <button type="button" className="tr-pills__nav-btn" onClick={() => step(-1)} aria-label="Previous trending products" data-testid={`${testId}-prev`}>
            <Icon name="chevronLeft" size={16} />
          </button>
          <button type="button" className="tr-pills__nav-btn" onClick={() => step(1)} aria-label="Next trending products" data-testid={`${testId}-next`}>
            <Icon name="chevronRight" size={16} />
          </button>
        </div>}
      </header>
      {isError && cards.length === 0 ? (
        // a failure is a failure: not the skeleton for ever, and not "quiet near you" (UX sweep F-03)
        <LoadError what="what’s trending" error={error} testId={`${testId}-error`} />
      ) : !loading && cards.length === 0 ? (
        <p className="tr-pills__quiet" data-testid={`${testId}-quiet`}>Quiet near you — no shop is boosting right now.</p>
      ) : (
      <ul ref={scroller} className="tr-pills__row" data-testid={`${testId}-row`}>
        {loading
          ? Array.from({ length: 4 }).map((_, i) => <li key={i} className="st-skeleton tr-pill tr-pill--skeleton" aria-hidden="true" />)
          : cards.map((card) => {
            const price = formatPrice(card.price_cents, card.currency);
            const label = categoryLabel(card.category);
            return (
              <li key={card.listing_id} className="tr-pills__item">
                <button
                  type="button"
                  className="tr-pill"
                  style={{ ['--cat-color' as string]: categoryColor(card.category) }}
                  onClick={() => onSelectSeller(card.seller_id)}
                  aria-label={`${card.title}, ${price}${label ? `, ${label}` : ''}, ${formatDistance(card.distance_m)}. Boosted. Open the shop.`}
                  data-testid="trending-pill"
                >
                  <span className="tr-pill__icon" aria-hidden="true">
                    <TrustedImage src={card.image_url} alt="" loading="lazy" fallback={<CategoryIcon category={card.category} size={16} />} />
                  </span>
                  <span className="tr-pill__title">{card.title}</span>
                  <strong className="tr-pill__price">{price}</strong>
                </button>
              </li>
            );
          })}
      </ul>
      )}
    </section>
  );
};

export default TrendingPills;
