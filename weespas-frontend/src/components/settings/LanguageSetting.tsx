// M17-A2 — the account's language (profile → Settings). The same choice as the LAN selector beside the logo; signed
// in, it is stored on the account (PUT /api/v1/me/locale via I18nProvider) so SMS / notifications use it too.
import React from 'react';
import { LOCALES, isReviewed, isSelectable } from '../../i18n/catalogue';
import { useI18n } from '../../i18n/I18nProvider';

export const LanguageSetting: React.FC = () => {
  const { locale, setLocale, t } = useI18n();
  return (
    <div className="profile-menu-item" data-testid="language-setting">
      <label htmlFor="profile-language">{t('settings.language.title')}</label>
      <select id="profile-language" value={locale} onChange={(e) => setLocale(e.target.value)}
        aria-describedby="profile-language-help">
        {LOCALES.map((l) => (
          <option key={l.locale} value={l.locale} disabled={!isSelectable(l.locale)} lang={l.locale}>
            {`${l.flag} ${l.display_code} — ${l.language}${isReviewed(l.locale) ? '' : ` (${t('lang.selector.unreviewed')})`}`}
          </option>
        ))}
      </select>
      <p id="profile-language-help" className="profile-section__hint">{t('settings.language.help')}</p>
    </div>
  );
};
