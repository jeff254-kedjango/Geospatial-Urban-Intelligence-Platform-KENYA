// M17-A3 — 0 hard-coded user-visible strings on the inventoried screens; no other file may gain one (ratchet).
import fs from 'node:fs';
import path from 'node:path';
import { describe, it, expect } from 'vitest';
import { INVENTORIED, hardcoded } from './hardcoded';

const SRC = path.resolve(__dirname, '..');
const BASELINE = path.resolve(SRC, 'i18n/hardcoded-baseline.json');

function sources(): string[] {
  const out: string[] = [];
  const walk = (d: string) => {
    for (const e of fs.readdirSync(d, { withFileTypes: true })) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) { if (!['test-utils', '__mocks__'].includes(e.name)) walk(p); }
      else if (/\.tsx$/.test(e.name) && !/\.test\.tsx$/.test(e.name)) out.push(path.relative(SRC, p).split(path.sep).join('/'));
    }
  };
  walk(SRC);
  return out.sort();
}

describe('hard-coded user-visible strings (M17-A3)', () => {
  it('the inventoried screens have none', () => {
    for (const f of INVENTORIED) expect([f, hardcoded(fs.readFileSync(path.join(SRC, f), 'utf8'))]).toEqual([f, []]);
  });

  it('no file gains one (ratchet against the recorded baseline)', () => {
    const now: Record<string, number> = {};
    for (const f of sources()) {
      const n = hardcoded(fs.readFileSync(path.join(SRC, f), 'utf8')).length;
      if (n) now[f] = n;
    }
    if (process.env.UPDATE_I18N_BASELINE === '1') {
      fs.writeFileSync(BASELINE, JSON.stringify(now, null, 1) + '\n');
      return;
    }
    // (follow-up 2026-12-23) a missing baseline is a FAILURE with the remedy — never a silent pass
    expect(fs.existsSync(BASELINE), `no baseline at ${BASELINE}: run once with UPDATE_I18N_BASELINE=1 and review it`).toBe(true);
    const base: Record<string, number> = JSON.parse(fs.readFileSync(BASELINE, 'utf8'));
    const grown = Object.entries(now).filter(([f, n]) => n > (base[f] ?? 0)).map(([f, n]) => `${f}: ${base[f] ?? 0} → ${n}`);
    expect(grown).toEqual([]);
    const total = Object.values(now).reduce((a, b) => a + b, 0);
    // recorded for the M17 report: how much of the product still carries literal text
    console.info(`M17-A3 hard-coded user-visible strings: ${total} in ${Object.keys(now).length} files`);
  });
});
