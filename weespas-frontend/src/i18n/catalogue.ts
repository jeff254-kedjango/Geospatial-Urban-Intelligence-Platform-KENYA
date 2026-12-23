// M17-A1 — the shared message catalogues (PE/i18n/catalogues/*.json — the SAME files the Python services read).
// THE LOCALES ARE THE FILES: a new catalogue file is a new locale (AC-17A-8), with no code change here.
// Negotiation reads ONLY the person's explicit choice: device choice → account choice → the default en-KE. Never the
// browser language, IP address, device location or nationality (AC-17A-2).
import shippedFile from '../../../i18n/shipped.json';

export type MessageClass = 'general' | 'security' | 'privacy' | 'financial' | 'legal' | 'contractual';
export interface Message { text: string; class: MessageClass; status: 'source' | 'machine' | 'reviewed'; reviewer?: string; reviewed_at?: string; note?: string }
export interface LocaleMeta { locale: string; display_code: string; language: string; english_name: string; flag: string; dir: 'ltr' | 'rtl'; order: number; pseudo: boolean }
interface Catalogue { meta: LocaleMeta; messages: Record<string, Message> }

export const SOURCE_LOCALE = 'en-KE';
export const PROTECTED: MessageClass[] = ['security', 'privacy', 'financial', 'legal', 'contractual'];
const PRODUCTION = import.meta.env.PROD && import.meta.env.MODE !== 'test';

const files = import.meta.glob('../../../i18n/catalogues/*.json', { eager: true, import: 'default' }) as Record<string, Catalogue>;
export const CATALOGUES: Record<string, Catalogue> = Object.fromEntries(
  Object.values(files).map((c) => [c.meta.locale, c]),
);
const SHIPPED: string[] = (shippedFile as { shipped: string[] }).shipped;

/** A locale may be SELECTED in this build: production — shipped (every protected message human-reviewed) and never the
 *  pseudo-locale; development — every catalogue (labelled as development translations). */
export function isSelectable(locale: string): boolean {
  const c = CATALOGUES[locale];
  if (!c) return false;
  if (!PRODUCTION) return true;
  return SHIPPED.includes(locale) && !c.meta.pseudo;
}
export function isReviewed(locale: string): boolean {
  return locale === SOURCE_LOCALE || SHIPPED.includes(locale);
}

/** Every locale, in the Owner's order (the pseudo-locale only outside production). */
export const LOCALES: LocaleMeta[] = Object.values(CATALOGUES)
  .map((c) => c.meta)
  .filter((m) => !(PRODUCTION && m.pseudo))
  .sort((a, b) => a.order - b.order);

const plurals = new Map<string, Intl.PluralRules>();
function pluralCategory(locale: string, n: number): string {
  if (!plurals.has(locale)) {
    let rules: Intl.PluralRules;
    try { rules = new Intl.PluralRules(locale); } catch { rules = new Intl.PluralRules(SOURCE_LOCALE); }
    plurals.set(locale, rules);
  }
  return plurals.get(locale)!.select(n);
}

const PLURAL = /\{(\w+),\s*plural,\s*((?:[a-z=0-9]+\s*\{[^{}]*\}\s*)+)\}/g;
const BRANCH = /([a-z=0-9]+)\s*\{([^{}]*)\}/g;

export function format(text: string, locale: string, vars: Record<string, string | number> = {}): string {
  const out = text.replace(PLURAL, (_m, name: string, body: string) => {
    const n = Number(vars[name] ?? 0);
    const branches: Record<string, string> = {};
    for (const b of body.matchAll(BRANCH)) branches[b[1]] = b[2];
    const chosen = branches[`=${n}`] ?? branches[pluralCategory(locale, n)] ?? branches.other ?? '';
    return chosen.replace(/#/g, new Intl.NumberFormat(locale).format(n));
  });
  return out.replace(/\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g, (m, k: string) => (k in vars ? String(vars[k]) : m));
}

/** The message `key` in `locale`. Production never shows an unreviewed PROTECTED translation (the source text is
 *  shown instead); a key missing from a catalogue falls back to the source (the completeness check refuses that
 *  catalogue before it ships). */
export function translate(key: string, locale: string, vars?: Record<string, string | number>): string {
  const cat = CATALOGUES[locale] ?? CATALOGUES[SOURCE_LOCALE];
  let msg = cat?.messages[key];
  let loc = cat?.meta.locale ?? SOURCE_LOCALE;
  const src = CATALOGUES[SOURCE_LOCALE]?.messages[key];
  if (!msg || (PRODUCTION && loc !== SOURCE_LOCALE && PROTECTED.includes(msg.class) && msg.status !== 'reviewed')) {
    msg = src;
    loc = SOURCE_LOCALE;
  }
  if (!msg) return key;
  return format(msg.text, loc, vars);
}

/** Locale-aware formatting (AC-17A-5): numbers, currency, dates — one place, never a per-call locale literal. */
export function formatNumber(locale: string, n: number, opts?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(locale, opts).format(n);
}
export function formatCurrency(locale: string, amount: number, currency = 'KES'): string {
  return new Intl.NumberFormat(locale, { style: 'currency', currency }).format(amount);
}
export function formatDate(locale: string, d: Date | string | number, opts?: Intl.DateTimeFormatOptions): string {
  return new Intl.DateTimeFormat(locale, opts ?? { dateStyle: 'medium' }).format(new Date(d));
}
