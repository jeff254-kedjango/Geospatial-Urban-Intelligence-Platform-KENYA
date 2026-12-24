// M17-A3 — 0 hard-coded user-visible strings on the inventoried screens; no other file may gain one (ratchet).
// (M17 closure 2026-12-24) the sources and the baseline are read through Vite (import.meta.glob) — the earlier version
// imported node:fs / node:path, which the production type check (`tsc`, first step of `npm run build`) cannot resolve
// without @types/node: the build failed. Behaviour is unchanged, including UPDATE_I18N_BASELINE=1.
import { describe, it, expect } from 'vitest';
import { INVENTORIED, hardcoded } from './hardcoded';

const RAW = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const BASELINE_FILE = import.meta.glob('./hardcoded-baseline.json', { import: 'default', eager: true }) as
  Record<string, Record<string, number>>;
const BASELINE_PATH = 'src/i18n/hardcoded-baseline.json';

/** src-relative path → source text, for every non-test .tsx outside test-utils / __mocks__. */
function sources(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, text] of Object.entries(RAW)) {
    const rel = key.replace(/^\.\.\//, '');
    if (/\.test\.tsx$/.test(rel) || /(^|\/)(test-utils|__mocks__)\//.test(rel)) continue;
    out[rel] = text;
  }
  return out;
}

const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env ?? {};

describe('hard-coded user-visible strings (M17-A3)', () => {
  it('the inventoried screens have none', () => {
    const all = sources();
    for (const f of INVENTORIED) {
      expect(all[f], `inventoried screen ${f} not found`).toBeDefined();
      expect([f, hardcoded(all[f])]).toEqual([f, []]);
    }
  });

  it('no file gains one (ratchet against the recorded baseline)', async () => {
    const now: Record<string, number> = {};
    for (const [f, text] of Object.entries(sources()).sort(([a], [b]) => a.localeCompare(b))) {
      const n = hardcoded(text).length;
      if (n) now[f] = n;
    }
    if (env.UPDATE_I18N_BASELINE === '1') {
      const mod = 'node:fs';                                  // loaded only on the explicit update path
      const fs = (await import(/* @vite-ignore */ mod)) as { writeFileSync(p: string, d: string): void };
      fs.writeFileSync(BASELINE_PATH, JSON.stringify(now, null, 1) + '\n');
      return;
    }
    // (follow-up 2026-12-23) a missing baseline is a FAILURE with the remedy — never a silent pass
    const base = Object.values(BASELINE_FILE)[0];
    expect(base, `no baseline at ${BASELINE_PATH}: run once with UPDATE_I18N_BASELINE=1 and review it`).toBeDefined();
    const grown = Object.entries(now).filter(([f, n]) => n > (base[f] ?? 0)).map(([f, n]) => `${f}: ${base[f] ?? 0} → ${n}`);
    expect(grown).toEqual([]);
    const total = Object.values(now).reduce((a, b) => a + b, 0);
    // recorded for the M17 report: how much of the product still carries literal text
    console.info(`M17-A3 hard-coded user-visible strings: ${total} in ${Object.keys(now).length} files`);
  });
});
