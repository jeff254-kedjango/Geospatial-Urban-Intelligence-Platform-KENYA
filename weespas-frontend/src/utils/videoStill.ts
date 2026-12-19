// videoStill — a JPEG still taken from a video file the user has just picked, in this browser.
//
// Used for a storefront hero video's poster (ShopHeroEditor): the frame is drawn from a `blob:` URL of the local
// file onto a canvas, so nothing leaves the device until the still is uploaded through the normal image upload.
// There is no server-side transcoder (the trade upload stores videos as they are), so this is the poster path.
//
// Best effort, never blocking: a file this browser cannot decode, a canvas that cannot encode, or a decoder that
// takes longer than `timeoutMs` gives `null` — the caller keeps the video and asks the owner for a cover image.

export interface StillOptions {
  /** Where to take the frame: this fraction of the duration, capped at `maxSeconds`. */
  fraction?: number;
  maxSeconds?: number;
  /** Longest edge of the still, in pixels (the hero is at most ~1400 px wide; 2x is not needed for a poster). */
  maxEdge?: number;
  quality?: number;
  timeoutMs?: number;
}

export function stillTime(duration: number, fraction = 0.1, maxSeconds = 1): number {
  if (!Number.isFinite(duration) || duration <= 0) return 0;
  return Math.min(duration * fraction, maxSeconds, Math.max(0, duration - 0.05));
}

export function stillSize(width: number, height: number, maxEdge = 1600): { width: number; height: number } {
  if (width <= 0 || height <= 0) return { width: 0, height: 0 };
  const scale = Math.min(1, maxEdge / Math.max(width, height));
  return { width: Math.round(width * scale), height: Math.round(height * scale) };
}

export function captureVideoStill(file: Blob, opts: StillOptions = {}): Promise<Blob | null> {
  const { fraction = 0.1, maxSeconds = 1, maxEdge = 1600, quality = 0.85, timeoutMs = 8000 } = opts;
  if (typeof document === 'undefined' || typeof URL.createObjectURL !== 'function') return Promise.resolve(null);
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const video = document.createElement('video');
    let done = false;
    const finish = (value: Blob | null) => {
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      video.removeAttribute('src');
      video.load?.();
      URL.revokeObjectURL(url);
      resolve(value);
    };
    const timer = window.setTimeout(() => finish(null), timeoutMs);
    video.muted = true;
    video.playsInline = true;
    video.preload = 'auto';
    video.onerror = () => finish(null);
    video.onloadedmetadata = () => {
      try { video.currentTime = stillTime(video.duration, fraction, maxSeconds); } catch { finish(null); }
    };
    video.onseeked = () => {
      const { width, height } = stillSize(video.videoWidth, video.videoHeight, maxEdge);
      if (!width || !height) { finish(null); return; }
      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext('2d');
      if (!ctx) { finish(null); return; }
      try {
        ctx.drawImage(video, 0, 0, width, height);
        canvas.toBlob((blob) => finish(blob && blob.size > 0 ? blob : null), 'image/jpeg', quality);
      } catch {
        finish(null);
      }
    };
    video.src = url;
  });
}
