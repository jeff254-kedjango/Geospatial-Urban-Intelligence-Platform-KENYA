// ShopHeroEditor — the "Storefront hero" of a branch: up to HERO_MEDIA_MAX slides, each an image OR a video,
// shown to customers in this order. Part of the published profile: saved through the SAME route and permission as
// the other profile fields (PATCH …/branch/profile, shop_profile.profile.update) — the whole list is sent, in order.
//
// Files go through the existing Weespas trade-media upload (uploadTradeMedia — the two-token exception: the WEESPAS
// session token, images ≤10 MB, one video ≤250 MB per request) and the /uploads URL it returns becomes the slide.
// Every preview is loaded only through the media policy (TrustedImage / trustedMediaUrl); a slide whose URL the
// policy refuses shows a placeholder here, and the commerce service refuses to store it anyway.
//
// A video slide gets a POSTER (the still customers see before it plays, if it cannot play, under reduced motion and
// when they save data): taken from the picked file in this browser (utils/videoStill) and uploaded as an image. If
// the browser cannot decode the file, the slide is still added and the owner is asked for a cover image; the cover
// can be replaced or removed at any time.
import React, { useRef, useState } from 'react';
import { HERO_MEDIA_MAX, uploadTradeMedia, type HeroMedia } from '../../../../api/commerce';
import { trustedMediaUrl } from '../../../../utils/media';
import { captureVideoStill } from '../../../../utils/videoStill';
import TrustedImage from '../../../ui/TrustedImage';
import '../ShopImagePicker.css';

const IMAGE_ACCEPT = 'image/jpeg,image/png,image/webp,image/avif';
const VIDEO_ACCEPT = 'video/mp4,video/webm,video/quicktime';
const ALT_MAX = 140;

interface ShopHeroEditorProps {
  /** The slides as the server holds them (the form follows them while untouched). */
  slides: HeroMedia[];
  onChange: (slides: HeroMedia[]) => void;
  /** Save the list (the parent sends it through the profile-update mutation). */
  onSave: () => void;
  /** True when the list differs from what the server holds. */
  dirty: boolean;
  busy: boolean;
  /** The Weespas session token — the upload pipeline's credential. null ⇒ uploads are not offered. */
  weespasToken: string | null;
  /** The refusal of the last save, if it was this form's. */
  refusal?: React.ReactNode;
}

const ShopHeroEditor: React.FC<ShopHeroEditorProps> = ({ slides, onChange, onSave, dirty, busy, weespasToken, refusal }) => {
  const imageInput = useRef<HTMLInputElement>(null);
  const videoInput = useRef<HTMLInputElement>(null);
  const posterInput = useRef<HTMLInputElement>(null);
  const [posterFor, setPosterFor] = useState<number | null>(null);
  const [uploading, setUploading] = useState<'image' | 'video' | 'poster' | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const full = slides.length >= HERO_MEDIA_MAX;
  const locked = busy || uploading !== null;

  const move = (from: number, to: number) => {
    const next = slides.slice();
    const [moved] = next.splice(from, 1);
    next.splice(to, 0, moved);
    onChange(next);
  };

  const upload = async (kind: 'image' | 'video', file: File | undefined) => {
    if (!file || !weespasToken || full) return;
    setUploading(kind);
    setUploadError(null);
    setNotice(null);
    try {
      const up = await uploadTradeMedia(weespasToken, kind === 'image' ? { images: [file] } : { images: [], video: file });
      const url = kind === 'image' ? up.images[0]?.url : up.video?.url;
      if (!url) throw new Error('no url');
      let poster: string | null = null;
      if (kind === 'video') {
        // Best effort: a still from the file itself. Failing here never loses the uploaded video.
        try {
          const still = await captureVideoStill(file);
          if (still) {
            const name = `${file.name.replace(/\.[^.]+$/, '') || 'video'}-cover.jpg`;
            const img = await uploadTradeMedia(weespasToken, { images: [new File([still], name, { type: 'image/jpeg' })] });
            poster = img.images[0]?.url ?? null;
          }
        } catch { poster = null; }
        if (!poster) setNotice('The video was added, but no cover image could be made from it. Add one so customers see a picture before it plays.');
      }
      onChange([...slides, { kind, url, alt: null, ...(poster ? { poster } : {}) }]);
    } catch {
      setUploadError(`The ${kind} could not be uploaded. Nothing was added.`);
    } finally {
      setUploading(null);
      if (imageInput.current) imageInput.current.value = '';
      if (videoInput.current) videoInput.current.value = '';
    }
  };

  /** Set (or replace) the cover image of video slide `index` from an image file. */
  const uploadPoster = async (index: number | null, file: File | undefined) => {
    if (index === null || !file || !weespasToken || slides[index]?.kind !== 'video') return;
    setUploading('poster');
    setUploadError(null);
    setNotice(null);
    try {
      const up = await uploadTradeMedia(weespasToken, { images: [file] });
      const poster = up.images[0]?.url;
      if (!poster) throw new Error('no url');
      onChange(slides.map((s, j) => (j === index ? { ...s, poster } : s)));
    } catch {
      setUploadError('The cover image could not be uploaded. The slide is unchanged.');
    } finally {
      setUploading(null);
      setPosterFor(null);
      if (posterInput.current) posterInput.current.value = '';
    }
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (dirty) onSave();
  };

  return (
    <form className="ops__form" onSubmit={submit} aria-labelledby="ops-hero-h" data-testid="branch-hero-form">
      <h3 id="ops-hero-h">Storefront hero</h3>
      <p className="team__note">
        Up to {HERO_MEDIA_MAX} slides — photos or short videos — shown to customers at the top of your storefront, in
        this order. Videos play muted.
      </p>
      {slides.length === 0
        ? <p className="team__note" data-testid="hero-empty">No slides yet.</p>
        : (
          <ol className="ops__items" data-testid="hero-slides">
            {slides.map((slide, i) => {
              const label = `Slide ${i + 1}`;
              const src = slide.kind === 'video' ? trustedMediaUrl(slide.url) : undefined;
              return (
                <li key={`${i}-${slide.url}`} className="ops__item" data-testid="hero-slide" data-kind={slide.kind}
                    aria-label={`${label}: ${slide.kind}`}>
                  <div className="shop-image__row">
                    <div className="shop-image__preview shop-image__preview--wide" aria-hidden="true">
                      {slide.kind === 'image'
                        ? <TrustedImage src={slide.url} alt="" fallback={<span className="shop-image__placeholder">▧</span>} />
                        : slide.poster
                          ? <TrustedImage src={slide.poster} alt="" data-testid="hero-poster-preview"
                                          fallback={<span className="shop-image__placeholder">▶</span>} />
                        : src
                          ? <video src={src} muted playsInline preload="metadata" data-testid="hero-video-preview"
                                   style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
                          : <span className="shop-image__placeholder">▶</span>}
                    </div>
                    <span className="ops__badge">{slide.kind === 'image' ? 'Image' : 'Video'}</span>
                    {slide.kind === 'video' && (
                      <span className="ops__inline" data-testid="hero-poster-controls">
                        <span className="team__note" data-testid="hero-poster-state">{slide.poster ? 'Cover image set' : 'No cover image'}</span>
                        <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || !weespasToken}
                                aria-label={`${slide.poster ? 'Change' : 'Add'} the cover image of ${label.toLowerCase()}`}
                                data-testid="hero-poster-set"
                                onClick={() => { setPosterFor(i); posterInput.current?.click(); }}>
                          {uploading === 'poster' && posterFor === i ? 'Uploading…' : slide.poster ? 'Change cover' : 'Add cover'}
                        </button>
                        {slide.poster && (
                          <button type="button" className="seller-btn seller-btn--ghost" disabled={locked}
                                  aria-label={`Remove the cover image of ${label.toLowerCase()}`} data-testid="hero-poster-remove"
                                  onClick={() => onChange(slides.map((s, j) => {
                                    if (j !== i) return s;
                                    const { poster: _removed, ...rest } = s;            // eslint-disable-line @typescript-eslint/no-unused-vars
                                    return rest;
                                  }))}>
                            Remove cover
                          </button>
                        )}
                      </span>
                    )}
                    <span className="ops__inline">
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || i === 0}
                              aria-label={`Move ${label.toLowerCase()} up`} onClick={() => move(i, i - 1)}>↑</button>
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || i === slides.length - 1}
                              aria-label={`Move ${label.toLowerCase()} down`} onClick={() => move(i, i + 1)}>↓</button>
                      <button type="button" className="seller-btn seller-btn--ghost" disabled={locked}
                              aria-label={`Remove ${label.toLowerCase()}`}
                              onClick={() => onChange(slides.filter((_, j) => j !== i))}>Remove</button>
                    </span>
                  </div>
                  <div className="seller-field">
                    <label htmlFor={`hero-alt-${i}`}>Description <span className="seller-field__hint">(optional, for screen readers)</span></label>
                    <input id={`hero-alt-${i}`} type="text" maxLength={ALT_MAX} value={slide.alt ?? ''} disabled={locked}
                           onChange={(e) => onChange(slides.map((s, j) => (j === i ? { ...s, alt: e.target.value } : s)))} />
                  </div>
                </li>
              );
            })}
          </ol>
        )}

      <input ref={imageInput} type="file" accept={IMAGE_ACCEPT} className="shop-image__input" tabIndex={-1}
             aria-label="Image file for a new slide" data-testid="hero-image-input" disabled={locked || full || !weespasToken}
             onChange={(e) => void upload('image', e.target.files?.[0])} />
      <input ref={videoInput} type="file" accept={VIDEO_ACCEPT} className="shop-image__input" tabIndex={-1}
             aria-label="Video file for a new slide" data-testid="hero-video-input" disabled={locked || full || !weespasToken}
             onChange={(e) => void upload('video', e.target.files?.[0])} />
      <input ref={posterInput} type="file" accept={IMAGE_ACCEPT} className="shop-image__input" tabIndex={-1}
             aria-label="Cover image file for a video slide" data-testid="hero-poster-input" disabled={locked || !weespasToken}
             onChange={(e) => void uploadPoster(posterFor, e.target.files?.[0])} />
      <div className="ops__actions">
        <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || full || !weespasToken}
                onClick={() => imageInput.current?.click()}>
          {uploading === 'image' ? 'Uploading image…' : 'Add image'}
        </button>
        <button type="button" className="seller-btn seller-btn--ghost" disabled={locked || full || !weespasToken}
                onClick={() => videoInput.current?.click()}>
          {uploading === 'video' ? 'Uploading video…' : 'Add video'}
        </button>
        <button type="submit" className="seller-btn seller-btn--primary" disabled={locked || !dirty} data-testid="branch-hero-save">
          Save storefront hero
        </button>
      </div>
      {full && <p className="team__note">{HERO_MEDIA_MAX} slides is the most a storefront shows — remove one to add another.</p>}
      {!weespasToken && <p className="team__note">Sign in again to upload new media.</p>}
      {uploadError && <p className="team__note" role="alert" data-testid="hero-upload-error">{uploadError}</p>}
      {notice && <p className="team__note" role="status" data-testid="hero-poster-notice">{notice}</p>}
      {refusal}
    </form>
  );
};

export default ShopHeroEditor;
