// M17-A2 — the chosen language: device choice (localStorage) before sign-in, the ACCOUNT's choice after (PUT
// /api/v1/me/locale), the default en-KE otherwise. Sets <html lang dir>. Never reads navigator.language, IP or location.
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { API_BASE_URL } from '../api/config';
import { CATALOGUES, SOURCE_LOCALE, isSelectable, translate } from './catalogue';

export const DEVICE_KEY = 'pe.locale';

interface I18nValue {
  locale: string;
  setLocale: (locale: string) => void;
  t: (key: string, vars?: Record<string, string | number>) => string;
}

const I18nContext = createContext<I18nValue>({
  locale: SOURCE_LOCALE,
  setLocale: () => undefined,
  t: (key, vars) => translate(key, SOURCE_LOCALE, vars),
});

function deviceChoice(): string | null {
  try {
    const v = window.localStorage.getItem(DEVICE_KEY);
    return v && isSelectable(v) ? v : null;
  } catch {
    return null;
  }
}

export const I18nProvider: React.FC<{ children: React.ReactNode; token?: string | null }> = ({ children, token }) => {
  const [locale, setLocaleState] = useState<string>(() => deviceChoice() ?? SOURCE_LOCALE);

  // After sign-in: the account's stored choice wins when it exists (it follows the person across devices).
  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    fetch(`${API_BASE_URL}/me/locale`, { headers: { Authorization: `Bearer ${token}` }, credentials: 'include' })
      .then((r) => (r.ok ? r.json() : null))
      .then((body: { locale: string | null } | null) => {
        if (cancelled || !body) return;
        if (body.locale && isSelectable(body.locale)) setLocaleState(body.locale);
        else if (!body.locale && locale !== SOURCE_LOCALE) {
          // the person chose on this device before signing in: keep it on the account too
          void fetch(`${API_BASE_URL}/me/locale`, {
            method: 'PUT', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
            credentials: 'include', body: JSON.stringify({ locale }),
          }).catch(() => undefined);
        }
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    const meta = CATALOGUES[locale]?.meta;
    document.documentElement.lang = locale;
    document.documentElement.dir = meta?.dir ?? 'ltr';
  }, [locale]);

  const setLocale = useCallback((next: string) => {
    if (!isSelectable(next)) return;
    setLocaleState(next);
    try { window.localStorage.setItem(DEVICE_KEY, next); } catch { /* private mode: this page view only */ }
    if (token) {
      void fetch(`${API_BASE_URL}/me/locale`, {
        method: 'PUT', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        credentials: 'include', body: JSON.stringify({ locale: next }),
      }).catch(() => undefined);
    }
  }, [token]);

  const value = useMemo<I18nValue>(() => ({
    locale, setLocale, t: (key, vars) => translate(key, locale, vars),
  }), [locale, setLocale]);

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
};

export function useI18n(): I18nValue {
  return useContext(I18nContext);
}
