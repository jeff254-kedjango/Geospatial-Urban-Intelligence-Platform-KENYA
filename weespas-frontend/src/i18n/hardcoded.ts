// M17-A3 — user-visible strings written into components instead of the catalogue. Counted per file: JSX text that
// contains letters, and the user-facing attributes aria-label / title / placeholder / alt given a literal.
// INVENTORIED screens must have 0 (AC-17A-3); every other file is RATCHETED: it may not gain any (baseline in
// i18n/hardcoded-baseline.json — regenerate deliberately with UPDATE_I18N_BASELINE=1 when a file is converted).
export const INVENTORIED = [
  'components/layout/LanguageSelector.tsx',
  'components/location/LocationConsentDialog.tsx',
  'pages/PrivacyNoticePage.tsx',
  'components/settings/LanguageSetting.tsx',
];

const JSX_TEXT = />\s*([^<>{}\n]*[A-Za-z]{2,}[^<>{}\n]*)\s*</g;
const ATTR = /\b(aria-label|title|placeholder|alt)="([^"]*[A-Za-z][^"]*)"/g;

export function hardcoded(source: string): string[] {
  // comments and type-only lines out
  const code = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
  const out: string[] = [];
  for (const m of code.matchAll(JSX_TEXT)) {
    const text = m[1].trim();
    if (text && !/^[\s&;:.,!?·—–\-()0-9]*$/.test(text) && !/=>|&&|\|\||;$/.test(text)) out.push(text);
  }
  for (const m of code.matchAll(ATTR)) out.push(`${m[1]}="${m[2]}"`);
  return out;
}
