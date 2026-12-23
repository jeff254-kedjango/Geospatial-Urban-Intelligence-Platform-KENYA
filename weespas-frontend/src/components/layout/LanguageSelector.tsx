// M17-A2 — the LAN selector beside the Weespas logo: flag + display code + language name for every catalogue locale,
// keyboard- and screen-reader-operable (button + listbox: arrows, Home / End, Enter / Space, Escape). A flag marks a
// LOCALE COMBINATION, never a claim that a language belongs to one country. A locale whose protected text is not
// human-reviewed is listed but not selectable in a production build; in development it is labelled.
import React, { useEffect, useId, useRef, useState } from 'react';
import { LOCALES, isReviewed, isSelectable } from '../../i18n/catalogue';
import { useI18n } from '../../i18n/I18nProvider';
import './LanguageSelector.css';

export const LanguageSelector: React.FC = () => {
  const { locale, setLocale, t } = useI18n();
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const current = LOCALES.find((l) => l.locale === locale) ?? LOCALES[0];

  useEffect(() => {
    if (!open) return;
    setActive(Math.max(0, LOCALES.findIndex((l) => l.locale === locale)));
    listRef.current?.focus();
    const close = (e: MouseEvent) => {
      if (!listRef.current?.contains(e.target as Node) && !buttonRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open, locale]);

  const choose = (i: number) => {
    const l = LOCALES[i];
    if (!l || !isSelectable(l.locale)) return;
    setLocale(l.locale);
    setOpen(false);
    buttonRef.current?.focus();
  };

  const onKey = (e: React.KeyboardEvent) => {
    const last = LOCALES.length - 1;
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(last, a + 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(0, a - 1)); }
    else if (e.key === 'Home') { e.preventDefault(); setActive(0); }
    else if (e.key === 'End') { e.preventDefault(); setActive(last); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(active); }
    else if (e.key === 'Escape' || e.key === 'Tab') { setOpen(false); buttonRef.current?.focus(); }
  };

  return (
    <div className="lang-selector">
      <button
        ref={buttonRef}
        type="button"
        className="lang-selector__button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listId}
        aria-label={`${t('lang.selector.label')}: ${current?.language ?? ''}`}
        onClick={() => setOpen((o) => !o)}
        data-testid="lang-selector"
      >
        <span aria-hidden="true" className="lang-selector__flag">{current?.flag}</span>
        <span className="lang-selector__code">{current?.display_code}</span>
      </button>
      {open && (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          tabIndex={-1}
          aria-label={t('lang.selector.label')}
          aria-activedescendant={`${listId}-${active}`}
          className="lang-selector__list"
          onKeyDown={onKey}
        >
          {LOCALES.map((l, i) => {
            const selectable = isSelectable(l.locale);
            const reviewed = isReviewed(l.locale);
            return (
              <li
                key={l.locale}
                id={`${listId}-${i}`}
                role="option"
                lang={l.locale}
                aria-selected={l.locale === locale}
                aria-disabled={!selectable}
                className={`lang-selector__option${i === active ? ' is-active' : ''}${selectable ? '' : ' is-disabled'}`}
                onMouseEnter={() => setActive(i)}
                onClick={() => choose(i)}
                data-locale={l.locale}
              >
                <span aria-hidden="true" className="lang-selector__flag">{l.flag}</span>
                <span className="lang-selector__code">{l.display_code}</span>
                <span className="lang-selector__name">{l.language}</span>
                {!reviewed && (
                  <span className="lang-selector__note">
                    {selectable ? t('lang.selector.devlabel') : t('lang.selector.unreviewed')}
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};
