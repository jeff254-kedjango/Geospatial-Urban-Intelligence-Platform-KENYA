// M17 closure (OD-41, AC-17A-6) — original first: the original is shown and one tap away; an automatic translation is
// labelled and never the seller's words; the seller's own translation has its own label; legal sentences are flagged.
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { I18nProvider, DEVICE_KEY } from '../../i18n/I18nProvider';
import { ListingTranslation } from './ListingTranslation';
import type { ListingTranslationView } from '../../api/commerce';
import { translate } from '../../i18n/catalogue';

const ORIGINAL = { title: 'Unga 2kg — SKU-UN2K', description: 'Maize flour 2kg, KES 230. 1-year warranty.' };
const view = (over: Partial<ListingTranslationView['translation']> & object, def: 'original' | 'translation'):
  ListingTranslationView => ({
  listing_id: 'l1', original: { ...ORIGINAL, digest: 'd' }, default_view: def, stale_seller_translation: false,
  translation: { locale: 'sw-TZ', title: '«sw-tz» Unga 2kg — SKU-UN2K', description: '«sw-tz» Unga 2kg, KES 230. 1-year warranty.',
                 origin: 'machine', label: 'Automatic translation — view original', seller_authored: false, version: null,
                 kept_in_original: ['1-year warranty.'], development_data: true, ...over },
});

const renderIt = (load: (l: string) => Promise<ListingTranslationView>) =>
  render(<I18nProvider><ListingTranslation original={{ ...ORIGINAL }} load={load} /></I18nProvider>);

describe('ListingTranslation (M17 closure, OD-41)', () => {
  beforeEach(() => { window.localStorage.clear(); });

  it('in the source language asks for nothing and shows the original', () => {
    const load = vi.fn();
    renderIt(load);
    expect(load).not.toHaveBeenCalled();
    expect(screen.getByTestId('listing-title')).toHaveTextContent(ORIGINAL.title);
  });

  it('an automatic translation: original by default, labelled when shown, original one tap away', async () => {
    window.localStorage.setItem(DEVICE_KEY, 'sw-TZ');
    renderIt(() => Promise.resolve(view({}, 'original')));
    await waitFor(() => expect(screen.getByTestId('listing-translation-toggle')).toBeInTheDocument());
    expect(screen.getByTestId('listing-title')).toHaveTextContent(ORIGINAL.title);            // original first
    fireEvent.click(screen.getByTestId('listing-translation-toggle'));
    expect(screen.getByTestId('listing-title')).toHaveTextContent('«sw-tz»');
    expect(screen.getByTestId('listing-translation-label')).toHaveTextContent(
      translate('listing.translation.automatic', 'sw-TZ'));
    expect(screen.getByTestId('listing-translation-kept')).toBeInTheDocument();
    expect(screen.getByTestId('listing-translation-toggle')).toHaveTextContent(
      translate('listing.translation.view_original', 'sw-TZ'));
    fireEvent.click(screen.getByTestId('listing-translation-toggle'));
    expect(screen.getByTestId('listing-title')).toHaveTextContent(ORIGINAL.title);
  });

  it("the seller's own translation is shown by default with the seller's label", async () => {
    window.localStorage.setItem(DEVICE_KEY, 'sw-TZ');
    renderIt(() => Promise.resolve(view({ origin: 'seller', seller_authored: true, version: 2, kept_in_original: [],
                                          title: 'Unga wa muuzaji 2kg — SKU-UN2K' }, 'translation')));
    await waitFor(() => expect(screen.getByTestId('listing-title')).toHaveTextContent('Unga wa muuzaji'));
    expect(screen.getByTestId('listing-translation-label')).toHaveTextContent(
      translate('listing.translation.seller', 'sw-TZ'));
  });

  it('a failed load leaves the original as written', async () => {
    window.localStorage.setItem(DEVICE_KEY, 'sw-TZ');
    renderIt(() => Promise.reject(new Error('offline')));
    await waitFor(() => expect(screen.getByTestId('listing-title')).toHaveTextContent(ORIGINAL.title));
    expect(screen.queryByTestId('listing-translation-toggle')).toBeNull();
  });
});
