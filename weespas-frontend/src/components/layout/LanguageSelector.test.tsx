// M17-A1 / A2 — the LAN selector: exactly the catalogue's locales (Owner's five + the pseudo-locale outside
// production), keyboard-operable listbox, the choice persisted on the device and set on <html lang>.
import { render, screen, fireEvent, act } from '@testing-library/react';
import { describe, it, expect, beforeEach } from 'vitest';
import { I18nProvider, DEVICE_KEY } from '../../i18n/I18nProvider';
import { LanguageSelector } from './LanguageSelector';
import { LOCALES, translate } from '../../i18n/catalogue';

const renderIt = () => render(<I18nProvider><LanguageSelector /></I18nProvider>);

describe('LanguageSelector (M17-A2)', () => {
  beforeEach(() => { window.localStorage.clear(); document.documentElement.lang = ''; });

  it('lists the Owner\'s five locales in order, with flag, display code and language name (Amharic, never "Ethiopian")', () => {
    renderIt();
    fireEvent.click(screen.getByTestId('lang-selector'));
    const options = screen.getAllByRole('option');
    const real = options.filter((o) => o.getAttribute('data-locale') !== 'en-XA');
    expect(real.map((o) => o.getAttribute('data-locale'))).toEqual(['en-KE', 'sw-TZ', 'fr-CD', 'so-SO', 'am-ET']);
    expect(real.map((o) => o.textContent)).toEqual([
      expect.stringContaining('🇰🇪ENG-KEEnglish'), expect.stringContaining('🇹🇿SWA-TZKiswahili'),
      expect.stringContaining('🇨🇩FR-CDFrançais'), expect.stringContaining('🇸🇴SOM-SOSoomaali'),
      expect.stringContaining('🇪🇹AMH-ETAmharic — አማርኛ')]);
    expect(document.body.textContent).not.toMatch(/Ethiopian|Amhara\b/);
    // outside production the four unreviewed locales say so
    expect(real[1].textContent).toContain('Development translation — not yet reviewed');
    expect(LOCALES.some((l) => l.locale === 'en-XA' && l.pseudo)).toBe(true);
  });

  it('is operable by keyboard: arrows, Enter selects, Escape closes; the choice persists and sets <html lang>', () => {
    renderIt();
    const button = screen.getByTestId('lang-selector');
    expect(button).toHaveAttribute('aria-haspopup', 'listbox');
    fireEvent.click(button);
    const list = screen.getByRole('listbox');
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    fireEvent.keyDown(list, { key: 'Enter' });
    expect(window.localStorage.getItem(DEVICE_KEY)).toBe('sw-TZ');
    expect(document.documentElement.lang).toBe('sw-TZ');
    expect(screen.getByTestId('lang-selector')).toHaveAccessibleName('Lugha: Kiswahili');
    fireEvent.click(screen.getByTestId('lang-selector'));
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('remembers the device choice on the next load; an unknown stored value falls back to en-KE (never inferred)', () => {
    window.localStorage.setItem(DEVICE_KEY, 'am-ET');
    const { unmount } = renderIt();
    expect(document.documentElement.lang).toBe('am-ET');
    unmount();
    window.localStorage.setItem(DEVICE_KEY, 'de-DE');
    act(() => { renderIt(); });
    expect(document.documentElement.lang).toBe('en-KE');
  });

  it('formats plurals with the browser\'s CLDR rules', () => {
    expect(translate('search.results.count', 'fr-CD', { count: 0 })).toBe('0 résultat');
    expect(translate('search.results.count', 'am-ET', { count: 4 })).toBe('4 ውጤቶች');
    expect(translate('search.results.count', 'en-KE', { count: 1 })).toBe('1 result');
  });
});
