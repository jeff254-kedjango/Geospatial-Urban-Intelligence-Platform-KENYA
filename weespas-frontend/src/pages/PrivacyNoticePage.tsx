// M17-B6 — the Privacy Notice page (the registration page and the location dialog link here; /privacy did not exist).
// Today it states the LOCATION part, from the same catalogue messages as the dialog; the complete Privacy Notice is
// counsel's (OD-22) and the page says so. Nothing here promises more than m17-location-data-flow.md records.
import React from 'react';
import { useI18n } from '../i18n/I18nProvider';
import { requestLocationConsent } from '../location/consent';

const PrivacyNoticePage: React.FC = () => {
  const { t } = useI18n();
  return (
    <main className="container" style={{ maxWidth: '46rem', padding: '6rem 1rem 3rem', lineHeight: 1.6 }}>
      <h1>{t('privacy.title')}</h1>
      <p><em>{t('privacy.pending_full')}</em></p>
      <h2>{t('privacy.location.heading')}</h2>
      <p>{t('location.notice.body')}</p>
      <p>{t('location.notice.vpn')} {t('location.notice.vpn_reveal')}</p>
      <p>{t('location.notice.use')}</p>
      <p>{t('privacy.location.retention')}</p>
      <p>{t('location.notice.maps')}</p>
      <p>{t('security.never_ask')}</p>
      <button type="button" className="st-btn st-btn--ghost" onClick={() => requestLocationConsent('discovery')}
        data-testid="privacy-location-discovery">
        {t('location.settings.title')}: {t('location.settings.change')}
      </button>{' '}
      <button type="button" className="st-btn st-btn--ghost" onClick={() => requestLocationConsent('shop_insights')}
        data-testid="privacy-location-shop-insights">
        {t('location.purpose.shop_insights.title')}: {t('location.settings.change')}
      </button>
    </main>
  );
};

export default PrivacyNoticePage;
