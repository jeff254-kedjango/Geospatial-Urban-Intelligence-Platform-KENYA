// M17-B3 — the location notice and choice (24 §3.1): Allow location · Not now · Choose location manually · Privacy
// Notice, and — whenever it is opened again — the current state with "Turn off device location". The geolocation API
// is called only after "Allow location". Every sentence is a catalogue message (translated; protected class privacy)
// and maps to a row of docs/insar-city-digital-twin/m17/m17-location-data-flow.md.
import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../../context/AuthContext';
import { useI18n } from '../../i18n/I18nProvider';
import {
  AREAS, OPEN_EVENT, announce, consentedPosition, readChoice, recordChoice, isGranted,
} from '../../location/consent';
import { reportSessionGeo } from '../../api/analytics';
import './LocationConsentDialog.css';

export const LocationConsentDialog: React.FC = () => {
  const { t } = useI18n();
  const { token } = useAuth();
  const [open, setOpen] = useState(false);
  const [manual, setManual] = useState(false);
  const [area, setArea] = useState(AREAS[0].name);
  const [status, setStatus] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onOpen = () => { setManual(false); setStatus(null); setOpen(true); };
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_EVENT, onOpen);
  }, []);
  useEffect(() => { if (open) dialogRef.current?.focus(); }, [open]);
  if (!open) return null;

  const choice = readChoice();
  const close = () => setOpen(false);

  const allow = async () => {
    await recordChoice('granted', { token });
    const place = await consentedPosition();
    if (!place) { setStatus(t('location.browser_blocked')); setManual(true); return; }
    void reportSessionGeo(place.lat, place.lng).catch(() => undefined);   // already rounded; the server rounds too
    announce(place);
    close();
  };
  const notNow = async () => { await recordChoice('declined', { token }); close(); };
  const useArea = async () => {
    const a = AREAS.find((x) => x.name === area)!;
    await recordChoice('manual', { token, area: a.name });
    announce({ lat: a.lat, lng: a.lng, source: 'manual', area: a.name });
    close();
  };
  const revoke = async () => { await recordChoice('revoked', { token }); setStatus(t('location.revoked')); };

  return (
    <div className="loc-consent__backdrop" role="presentation" onClick={close}>
      <div
        ref={dialogRef}
        className="loc-consent"
        role="dialog"
        aria-modal="true"
        aria-labelledby="loc-consent-title"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => { if (e.key === 'Escape') close(); }}
        data-testid="location-consent"
      >
        <h2 id="loc-consent-title">{t('location.notice.title')}</h2>
        <p>{t('location.notice.body')}</p>
        <p><strong>{t('location.notice.vpn')}</strong></p>
        <p>{t('location.notice.vpn_reveal')}</p>
        <p>{t('location.notice.use')}</p>
        <p className="loc-consent__small">{t('location.notice.maps')}</p>
        {choice && (
          <p className="loc-consent__state" data-testid="location-state">
            {isGranted() ? t('location.settings.granted')
              : choice.decision === 'manual' && choice.area ? t('location.settings.manual', { area: choice.area })
                : t('location.settings.off')}
          </p>
        )}
        {status && <p role="status" className="loc-consent__status">{status}</p>}
        {manual ? (
          <div className="loc-consent__manual">
            <label htmlFor="loc-consent-area">{t('location.manual.title')}</label>
            <select id="loc-consent-area" value={area} onChange={(e) => setArea(e.target.value)}>
              {AREAS.map((a) => <option key={a.name} value={a.name}>{a.name}</option>)}
            </select>
            <button type="button" className="st-btn st-btn--primary" onClick={useArea}>{t('location.manual.apply')}</button>
          </div>
        ) : (
          <div className="loc-consent__actions">
            <button type="button" className="st-btn st-btn--primary" onClick={allow} data-testid="location-allow">
              {t('location.action.allow')}
            </button>
            <button type="button" className="st-btn st-btn--ghost" onClick={notNow} data-testid="location-not-now">
              {t('location.action.not_now')}
            </button>
            <button type="button" className="st-btn st-btn--ghost" onClick={() => setManual(true)} data-testid="location-manual">
              {t('location.action.manual')}
            </button>
          </div>
        )}
        <div className="loc-consent__footer">
          <Link to="/privacy" onClick={close}>{t('location.action.privacy_notice')}</Link>
          {isGranted() && (
            <button type="button" className="st-link" onClick={revoke} data-testid="location-revoke">
              {t('location.settings.revoke')}
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
