// StorefrontHero — the shop's advert space at the top of its storefront.
//
// The Owner publishes up to six slides (images and / or videos, `hero_media` on the shop profile); the hero
// shows them in order and CROSS-FADES between them: every slide is stacked in the same box and only the
// active one is opaque, so an image fading into a video (or back) is one continuous dissolve, never a cut.
//
//   * an image stays IMAGE_MS on screen;
//   * a video plays muted and inline from the start and hands over when it ends (or after VIDEO_MAX_MS,
//     whichever comes first, so a long clip cannot hold the hero);
//   * the NEXT slide is mounted (and a video preloaded) while the current one shows, so the fade never
//     reveals an empty frame;
//   * moving content stops on request (pause button — WCAG 2.2.2), while the pointer is over the hero, when
//     the tab is hidden, and entirely under `prefers-reduced-motion` (the first slide is then shown still).
//
// Media trust: images go through TrustedImage; a video's `src` through trustedMediaUrl — the same origin
// rule as every image, so an Owner cannot make a visitor's browser call a host of their choosing. A slide
// whose URL is refused is dropped. With no usable slide the hero falls back to the shop banner, then to a
// category-tinted band.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import TrustedImage from '../../ui/TrustedImage';
import { trustedMediaUrl } from '../../../utils/media';
import { IMAGE_MS, MAX_SLIDES, VIDEO_MAX_MS, type HeroSlide } from './heroSlides';
import './StorefrontHero.css';

/** The visitor asked the browser to save data (Network Information API, where the browser offers it). */
function savesData(): boolean {
  const c = (typeof navigator !== 'undefined' ? (navigator as Navigator & { connection?: { saveData?: boolean } }).connection : undefined);
  return c?.saveData === true;
}

function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

interface StorefrontHeroProps {
  slides: HeroSlide[];
  /** CSS colour (usually `var(--color-cat-…)`) for the band shown when there is no media. */
  tint: string;
  /** The identity block laid over the media (name, rating, actions). */
  children?: React.ReactNode;
}

const StorefrontHero: React.FC<StorefrontHeroProps> = ({ slides: offered, tint, children }) => {
  // Only slides whose URL passes the media-origin rule are shown at all.
  const slides = useMemo(
    () => offered.filter((s) => !!trustedMediaUrl(s.url)).slice(0, MAX_SLIDES),
    [offered],
  );
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);
  const [hovered, setHovered] = useState(false);
  const [hidden, setHidden] = useState(false);
  const [reduced] = useState(prefersReducedMotion);
  const [saveData] = useState(savesData);
  // Videos that could not be played (decode / network error): shown by their poster, or skipped by the rotation.
  const [failed, setFailed] = useState<ReadonlySet<number>>(() => new Set());
  const videos = useRef<Map<number, HTMLVideoElement>>(new Map());
  const count = slides.length;
  const active = count ? index % count : 0;
  const rotating = count > 1 && !paused && !hovered && !hidden && !reduced;

  const next = useCallback(() => setIndex((i) => (count ? (i + 1) % count : 0)), [count]);

  /** A video slide is shown as its still — no video is loaded — under reduced motion, when the visitor saves data,
   *  or after the video failed. */
  const asStill = (i: number) => slides[i]?.kind === 'video' && (reduced || saveData || failed.has(i));
  const onVideoError = (i: number) => {
    setFailed((prev) => new Set(prev).add(i));
    if (i === active && count > 1 && !slides[i]?.poster) next();       // nothing to show: hand over at once
  };

  const activeStill = asStill(active);

  useEffect(() => {
    const onVisibility = () => setHidden(document.visibilityState === 'hidden');
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
  }, []);

  // Images advance on a timer; a video advances on `ended`, with a ceiling so a long clip hands over too.
  useEffect(() => {
    if (!rotating) return undefined;
    const slide = slides[active];
    const ms = slide?.kind === 'video' && !activeStill ? VIDEO_MAX_MS : IMAGE_MS;
    const t = window.setTimeout(next, ms);
    return () => window.clearTimeout(t);
  }, [rotating, active, slides, next, activeStill]);

  // Play the active video from the start; hold every other one.
  useEffect(() => {
    videos.current.forEach((video, i) => {
      if (i === active && !paused && !hidden && !reduced) {
        try { video.currentTime = 0; } catch { /* not seekable yet */ }
        const p = video.play?.();
        if (p && typeof p.catch === 'function') p.catch(() => { /* autoplay refused: the poster frame stays */ });
      } else {
        video.pause?.();
      }
    });
  }, [active, paused, hidden, reduced]);

  const setVideo = (i: number) => (el: HTMLVideoElement | null) => {
    if (el) videos.current.set(i, el); else videos.current.delete(i);
  };

  // Mounted: the active slide, the one after it (preloading) and the one before it (still fading out).
  const mounted = (i: number) => count <= 3 || i === active || i === (active + 1) % count || i === (active - 1 + count) % count;

  return (
    <section
      className={`st-hero${count ? '' : ' st-hero--plain'}`}
      style={{ ['--st-hero-tint' as string]: tint }}
      aria-roledescription={count > 1 ? 'carousel' : undefined}
      aria-label="Shop showcase"
      onPointerEnter={() => setHovered(true)}
      onPointerLeave={() => setHovered(false)}
      data-testid="storefront-hero"
    >
      <div className="st-hero__stage" aria-live={rotating ? 'off' : 'polite'}>
        {slides.map((slide, i) => (
          <div
            key={`${i}:${slide.url}`}
            className={`st-hero__slide${i === active ? ' st-hero__slide--active' : ''}`}
            aria-hidden={i !== active}
            role={count > 1 ? 'group' : undefined}
            aria-roledescription={count > 1 ? 'slide' : undefined}
            aria-label={count > 1 ? `${i + 1} of ${count}` : undefined}
            data-testid="storefront-hero-slide"
            data-kind={slide.kind}
            data-active={i === active ? 'true' : 'false'}
          >
            {!mounted(i) ? null : slide.kind === 'image' ? (
              <TrustedImage src={slide.url} alt={slide.alt ?? ''} className="st-hero__media" loading={i === 0 ? 'eager' : 'lazy'} />
            ) : asStill(i) ? (
              slide.poster
                ? <TrustedImage src={slide.poster} alt={slide.alt ?? ''} className="st-hero__media" data-testid="storefront-hero-still"
                                loading={i === 0 ? 'eager' : 'lazy'} />
                : <span className="st-hero__media st-hero__media--empty" aria-hidden="true" data-testid="storefront-hero-still" />
            ) : (
              <video
                ref={setVideo(i)}
                className="st-hero__media"
                src={trustedMediaUrl(slide.url)}
                poster={trustedMediaUrl(slide.poster)}
                muted
                playsInline
                // the active and next slide load; the rest wait (their poster is the picture until they play)
                preload={i === active || i === (active + 1) % count ? 'auto' : slide.poster ? 'none' : 'metadata'}
                loop={count === 1}
                onEnded={count > 1 && rotating ? next : undefined}
                onError={() => onVideoError(i)}
                aria-label={slide.alt ?? 'Shop video'}
                data-testid="storefront-hero-video"
              />
            )}
          </div>
        ))}
      </div>
      <div className="st-hero__scrim" aria-hidden="true" />
      {children && <div className="st-hero__content">{children}</div>}
      {count > 1 && (
        <div className="st-hero__controls">
          <div className="st-hero__dots" role="tablist" aria-label="Choose a slide">
            {slides.map((s, i) => (
              <button
                key={`${i}:${s.url}`}
                type="button"
                role="tab"
                aria-selected={i === active}
                aria-label={`Slide ${i + 1}${s.kind === 'video' ? ' (video)' : ''}`}
                className={`st-hero__dot${i === active ? ' st-hero__dot--active' : ''}`}
                style={i === active && rotating ? { ['--st-dot-ms' as string]: `${s.kind === 'video' && !asStill(i) ? VIDEO_MAX_MS : IMAGE_MS}ms` } : undefined}
                onClick={() => setIndex(i)}
                data-testid="storefront-hero-dot"
              />
            ))}
          </div>
          {!reduced && (
            <button
              type="button"
              className="st-hero__pause"
              aria-pressed={paused}
              aria-label={paused ? 'Play the showcase' : 'Pause the showcase'}
              onClick={() => setPaused((p) => !p)}
              data-testid="storefront-hero-pause"
            >
              <span aria-hidden="true">{paused ? '▶' : '❚❚'}</span>
            </button>
          )}
        </div>
      )}
    </section>
  );
};

export default StorefrontHero;
