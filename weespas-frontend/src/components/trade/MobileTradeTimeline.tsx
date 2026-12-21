// MobileTradeTimeline — the phone / tablet timeline of /trade (Owner, 2026-12-20).
//
// POSTS ARE NOT PRODUCTS: the timeline asks the proximity feed for post_kind=post only (plain posts of people and
// shops — the server orders them by the distance band of each post's own shop, then rank, then business diversity:
// commerce services/feed_order.py). Products appear only in the sections woven in by timelineCycle.ts:
// one section after every four posts, cycling Short Videos → Flash Sales → Quick Buys → Trending near you; Flash
// Sales is skipped when no flash sale is live, Trending when no boost reaches the locality. Later sections are
// below the fold, so they mount (and fetch) only when they come near the viewport (LazySection), with their space
// reserved; posts are memoised cards. The next page of posts loads when the end of the list comes into view.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useCommerceFeed } from '../../hooks/useCommerceFeed';
import { useConfirmedListings } from '../../hooks/useConfirmedListings';
import { useFlashSales } from '../../hooks/useFlashSales';
import { useTrending } from '../../hooks/useTrending';
import ProductCard from './ProductCard';
import QuickBuys from './QuickBuys';
import FlashSales from './FlashSales';
import TrendingPills from './TrendingPills';
import ShopVideoStrip from './ShopVideoStrip';
import RadarLoader from '../ui/RadarLoader';
import { widenNoteText } from './widenNote';
import { buildTimeline, type CycleSection } from './timelineCycle';
import type { CommerceSession, FeedItem } from '../../api/commerce';
import type { PropertyShort } from '../../api/shorts';
import './MobileTradeTimeline.css';

const MemoCard = React.memo(ProductCard);

/** Mounts its children when it comes within `margin` of the viewport; until then holds `minHeight` of space. */
const LazySection: React.FC<{ minHeight: number; children: React.ReactNode; testId: string; section: CycleSection }> = ({ minHeight, children, testId, section }) => {
  const ref = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(typeof IntersectionObserver === 'undefined');
  useEffect(() => {
    if (near || !ref.current) return undefined;
    const io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) setNear(true); }, { rootMargin: '600px 0px' });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [near]);
  return (
    <div ref={ref} className="tp-cycle" data-testid={testId} data-section={section} style={near ? undefined : { minHeight }}>
      {near ? children : null}
    </div>
  );
};

interface Props {
  session: CommerceSession;
  lat: number;
  lng: number;
  onSelectSeller: (sellerId: string) => void;
  shorts: PropertyShort[];
  shortsLoading: boolean;
  priceLabelFor: (short: PropertyShort) => string;
  onOpenVideo: (id: string) => void;
  /** The shelves (and the availability checks of the cycle) load only once this is true — after the first page of
   *  posts (2026-12-21: the posts do not wait on the shelves). */
  shelvesReady: boolean;
  /** Called once the first page of posts has settled. */
  onFirstPage?: () => void;
}

/** Space each section reserves before it mounts (phone heights; close enough on a tablet not to jump). */
const RESERVE: Record<CycleSection, number> = { shorts: 300, flash: 760, quick: 1500, trending: 96 };

const MobileTradeTimeline: React.FC<Props> = ({ session, lat, lng, onSelectSeller, shorts, shortsLoading, priceLabelFor, onOpenVideo, shelvesReady, onFirstPage }) => {
  const feed = useCommerceFeed({ session, lat, lng, kind: 'listings', postKind: 'post' });
  const flash = useFlashSales({ session: shelvesReady ? session : null, lat, lng });
  const trending = useTrending(shelvesReady ? session : null, lat, lng);
  const settled = !feed.isLoading;
  useEffect(() => { if (settled) onFirstPage?.(); }, [settled, onFirstPage]);
  const ids = useMemo(() => feed.items.map((i) => i.id), [feed.items]);
  const confirmed = useConfirmedListings(ids);
  const widenNote = widenNoteText(feed.widened, feed.nearestDistanceM, feed.immediateCount);

  const onSelectCard = useCallback((it: FeedItem) => onSelectSeller(it.seller_id), [onSelectSeller]);
  const ended = !feed.isLoading && !feed.hasNextPage;
  const entries = useMemo(
    () => buildTimeline<FeedItem>(feed.items, { flash: (flash.data?.items.length ?? 0) > 0, trending: (trending.data?.cards.length ?? 0) > 0 }, ended),
    [feed.items, flash.data, trending.data, ended],
  );

  // Infinite scroll: the next page when the end of the list comes near (the button stays as the fallback).
  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = feed;
  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasNextPage || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver((e) => { if (e.some((x) => x.isIntersecting) && !isFetchingNextPage) void fetchNextPage(); }, { rootMargin: '800px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const renderSection = (section: CycleSection, occurrence: number) => {
    const key = `${section}-${occurrence}`;
    const testId = `cycle-${section}`;
    switch (section) {
      case 'shorts':
        return (
          <LazySection key={key} minHeight={RESERVE.shorts} testId={testId} section={section}>
            <section className="tp-cycle-card" aria-label="Short Videos">
              <h3 className="tp-cycle-card__title">Short Videos</h3>
              <ShopVideoStrip shorts={shorts} priceLabelFor={priceLabelFor} onOpenVideo={onOpenVideo} isLoading={shortsLoading} />
            </section>
          </LazySection>
        );
      case 'flash':
        return (
          <LazySection key={key} minHeight={RESERVE.flash} testId={testId} section={section}>
            <FlashSales session={session} lat={lat} lng={lng} onSelectSeller={onSelectSeller} variant="feed" startPage={occurrence} testId={`flash-sales-${occurrence}`} />
          </LazySection>
        );
      case 'quick':
        return (
          <LazySection key={key} minHeight={RESERVE.quick} testId={testId} section={section}>
            <QuickBuys session={session} lat={lat} lng={lng} onSelectSeller={onSelectSeller} variant="feed" startPage={occurrence + 1} testId={`quick-buys-cycle-${occurrence}`} />
          </LazySection>
        );
      default:
        return (
          <LazySection key={key} minHeight={RESERVE.trending} testId={testId} section={section}>
            <div className="tp-cycle-card"><TrendingPills session={session} lat={lat} lng={lng} onSelectSeller={onSelectSeller} offset={(occurrence + 1) * 4} testId={`trending-pills-${occurrence + 1}`} /></div>
          </LazySection>
        );
    }
  };

  return (
    <div className="tp-timeline" data-testid="mobile-timeline">
      <h2 className="tp-timeline__title">Posts near you</h2>
      {widenNote && <p className="product-feed__widen-note" role="status">{widenNote}</p>}
      {feed.isLoading && <div className="product-feed__state" role="status"><RadarLoader size="md" decorative className="radar-loader--flush" />Finding posts near you…</div>}
      {feed.isError && <div className="product-feed__state product-feed__state--error" role="alert"><p>Couldn’t load the posts. {feed.error?.message ?? ''}</p></div>}
      {!feed.isLoading && !feed.isError && feed.items.length === 0 && (
        <p className="product-feed__state" role="status" data-testid="timeline-no-posts">No posts near you yet — be the first to write one.</p>
      )}
      <div className="tp-timeline__list">
        {entries.map((e) => (e.kind === 'post'
          ? (
            <div key={`post-${e.post.id}:${e.post.is_sponsored ? 'sp' : 'org'}`} className="tp-timeline__post" data-testid="timeline-post" data-post-kind={e.post.post_kind}>
              <MemoCard item={e.post} confirmed={confirmed.has(e.post.id)} session={session} onSelect={onSelectCard} />
            </div>
          )
          : renderSection(e.section, e.occurrence)))}
      </div>
      <div ref={sentinel} aria-hidden="true" />
      {feed.hasNextPage && (
        <div className="tp-timeline__more">
          <button type="button" className="st-btn st-btn--ghost" onClick={() => void feed.fetchNextPage()} disabled={feed.isFetchingNextPage} data-testid="timeline-more">
            {feed.isFetchingNextPage ? 'Loading…' : 'Show more posts'}
          </button>
        </div>
      )}
    </div>
  );
};

export default MobileTradeTimeline;
