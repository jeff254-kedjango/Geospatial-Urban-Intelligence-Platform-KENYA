// Owner, 2026-12-22: the logo's face is its own. The wordmark uses --font-logo (Plus Jakarta Sans) and NOTHING else
// does; headings and body use a different family (Nunito), so no title or header can read as the logo.
// vitest runs with `css: false` (an imported stylesheet is an empty stub), so the files are read from disk with the
// repository's helper (test-utils/themeCss.ts — no Node types in this tsconfig); the list of stylesheets is Vite's glob.
import { describe, it, expect } from 'vitest';
import { readText, stripComments } from '../test-utils/themeCss';

const variables = readText('src/styles/variables.css');
const indexHtml = readText('index.html');

const LOGO_CLASSES = ['.navbar__logo', '.footer__logo', '.app-footer__logo', '.login-logo', '.register-logo', '.profile-logo'];
const sheetPaths = Object.keys(import.meta.glob('../**/*.css'))
  .map((k) => (k.startsWith('./') ? `src/styles/${k.slice(2)}` : `src/${k.slice(3)}`));   // keys are relative to src/styles
const token = (css: string, name: string) => (css.match(new RegExp(`${name}:\\s*([^;]+);`)) ?? [])[1]?.trim() ?? '';
const firstFamily = (v: string) => v.split(',')[0].replace(/['"]/g, '').trim();

describe('typography: the logo has its own face', () => {
  it('--font-logo is Plus Jakarta Sans; headings and body are another family', () => {
    expect(firstFamily(token(variables, '--font-logo'))).toBe('Plus Jakarta Sans');
    expect(firstFamily(token(variables, '--font-heading'))).toBe('Nunito');
    expect(firstFamily(token(variables, '--font-body'))).toBe('Nunito');
  });

  it('every brand wordmark uses --font-logo, and no other rule does', () => {
    expect(sheetPaths.length).toBeGreaterThan(20);
    const selectors: string[] = [];
    for (const path of sheetPaths) {
      const css = stripComments(readText(path));
      for (const m of css.matchAll(/([^{}]+)\{[^{}]*font-family:\s*var\(--font-logo\)/g)) selectors.push(m[1].trim());
    }
    for (const cls of LOGO_CLASSES) expect(selectors, `${cls} uses --font-logo`).toContain(cls);
    expect(selectors.filter((s) => !LOGO_CLASSES.includes(s)), 'only the wordmark uses the logo face').toEqual([]);
  });

  it('index.html loads both families', () => {
    expect(indexHtml).toMatch(/family=Nunito:/);
    expect(indexHtml).toMatch(/family=Plus\+Jakarta\+Sans:/);
    expect(indexHtml).toMatch(/display=optional/);
  });
});
