// M17 closure (2026-12-24; OD-41 decided by the Owner's direction of 2026-12-24) — a listing's text in the viewer's
// language, ORIGINAL FIRST. The original is always one tap away and never altered; an automatic translation is shown
// only when the viewer asks, always labelled "Automatic translation — view original" and never presented as the
// seller's words; the seller's own translation carries its own label. Warranty / legal sentences stay in the seller's
// words (the server keeps them untranslated) and the viewer is told so.
import React, { useEffect, useState } from 'react';
import type { ListingTranslationView } from '../../api/commerce';
import { useI18n } from '../../i18n/I18nProvider';

export interface ListingTranslationProps {
  original: { title: string; description: string | null };
  /** Loads the view for the viewer's locale (getListingTranslation bound to the session); not called for en-KE. */
  load(locale: string): Promise<ListingTranslationView>;
}

export const ListingTranslation: React.FC<ListingTranslationProps> = ({ original, load }) => {
  const { locale, t } = useI18n();
  const [view, setView] = useState<ListingTranslationView | null>(null);
  const [showTranslation, setShowTranslation] = useState(false);

  useEffect(() => {
    let live = true;
    setView(null);
    if (locale === 'en-KE') return undefined;
    load(locale).then((v) => {
      if (!live) return;
      setView(v);
      setShowTranslation(v.translation !== null && v.default_view === 'translation');
    }).catch(() => { if (live) setView(null); });          // any failure: the original, as written
    return () => { live = false; };
  }, [locale, load]);

  const tr = view?.translation ?? null;
  const shown = showTranslation && tr ? tr : null;
  const title = shown ? shown.title : (view?.original.title ?? original.title);
  const description = shown ? shown.description : (view?.original.description ?? original.description);

  return (
    <div data-testid="listing-text" lang={shown ? shown.locale : undefined}>
      <h2 data-testid="listing-title">{title}</h2>
      {description && <p data-testid="listing-description">{description}</p>}
      {tr && (
        <div data-testid="listing-translation-controls">
          {shown && (
            <span data-testid="listing-translation-label">
              {tr.seller_authored ? t('listing.translation.seller') : t('listing.translation.automatic')}
            </span>
          )}
          {shown && tr.kept_in_original.length > 0 && (
            <span data-testid="listing-translation-kept">{t('listing.translation.kept')}</span>
          )}
          <button type="button" data-testid="listing-translation-toggle" onClick={() => setShowTranslation(!shown)}>
            {shown ? t('listing.translation.view_original') : t('listing.translation.show')}
          </button>
        </div>
      )}
    </div>
  );
};

export default ListingTranslation;
