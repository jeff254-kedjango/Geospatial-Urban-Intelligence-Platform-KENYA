// The storefront hero's slides as data: their shape, the rotation timings and the defensive reader of a profile
// answer. Kept apart from StorefrontHero.tsx so that file exports only its component (fast refresh).

export interface HeroSlide {
  kind: 'image' | 'video';
  url: string;
  alt?: string | null;
  /** A video's still (an image): the poster frame, and the picture shown when the video is not played. */
  poster?: string | null;
}

export const IMAGE_MS = 6000;
export const VIDEO_MAX_MS = 30000;
export const MAX_SLIDES = 6;

/** The slides of a profile answer, defensively: an older Commerce has no `hero_media`; a malformed entry
 *  is dropped; the banner is the single slide when there is nothing else. */
export function heroSlidesOf(profile: unknown, bannerUrl?: string | null): HeroSlide[] {
  const raw = (profile as { hero_media?: unknown } | null | undefined)?.hero_media;
  const out: HeroSlide[] = [];
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (!entry || typeof entry !== 'object') continue;
      const { kind, url, alt, poster } = entry as Record<string, unknown>;
      if ((kind === 'image' || kind === 'video') && typeof url === 'string' && url) {
        out.push({
          kind, url, alt: typeof alt === 'string' ? alt : null,
          ...(kind === 'video' && typeof poster === 'string' && poster ? { poster } : {}),
        });
      }
      if (out.length === MAX_SLIDES) break;
    }
  }
  if (out.length === 0 && bannerUrl) out.push({ kind: 'image', url: bannerUrl, alt: null });
  return out;
}
