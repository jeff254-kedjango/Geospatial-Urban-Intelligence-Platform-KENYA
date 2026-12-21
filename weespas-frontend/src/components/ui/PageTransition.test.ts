// Entrance animations on ancestors of fixed / overlay content animate opacity ONLY (round 5, 2026-12-20). A transform
// — even while it runs — makes the element the containing block of every `position: fixed` descendant (the phone
// basket bar, the order sheet, scrims) and a stacking context; the browser proof is e2e/storefront-defects.e2e.cjs D3.
import { describe, it, expect } from 'vitest';
import { readText } from '../../test-utils/themeCss';

const css = (rel: string) => readText(`src/components/ui/${rel}`);

/** The body of `@keyframes name { … }` (one nesting level). */
function keyframes(source: string, name: string): string {
  const start = source.indexOf(`@keyframes ${name}`);
  expect(start, `@keyframes ${name} exists`).toBeGreaterThanOrEqual(0);
  let depth = 0;
  for (let i = source.indexOf('{', start); i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    if (source[i] === '}') { depth -= 1; if (depth === 0) return source.slice(start, i + 1); }
  }
  return source.slice(start);
}

/** The declarations of the first rule whose selector is exactly `selector`. */
function rule(source: string, selector: string): string {
  const re = new RegExp(`(^|\\n)${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`);
  const m = re.exec(source);
  expect(m, `${selector} rule exists`).not.toBeNull();
  return m ? m[2] : '';
}

describe('entrance animations of containers animate opacity only', () => {
  it('the route wrapper (.page-transition, the ancestor of every page) fades, it does not move', () => {
    const source = css('./PageTransition.css');
    expect(rule(source, '.page-transition')).toMatch(/animation:\s*pageEnter/);
    const frames = keyframes(source, 'pageEnter');
    expect(frames).toMatch(/opacity/);
    expect(frames).not.toMatch(/transform|translate|scale|filter|perspective/);
  });

  it('the storefront About / Visit cards (ancestors of the branch list) fade in, they do not move', () => {
    const source = css('../trade/storefront/storefront.css');
    const decl = rule(source, '.st-info');
    const name = /animation:\s*([\w-]+)/.exec(decl)?.[1];
    expect(name).toBe('st-appear');
    expect(keyframes(source, 'st-appear')).not.toMatch(/transform|translate|scale|filter/);
  });

  it('no z-index work-around raises the About block while the branch list is open', () => {
    expect(css('../trade/storefront/storefront.css')).not.toMatch(/st-about--raised/);
  });

  it('the branch list opens and closes with transform / opacity only, and not at all under reduced motion', () => {
    const source = css('../trade/storefront/storefront.css');
    for (const name of ['st-branch-in', 'st-branch-out']) {
      const props = Array.from(keyframes(source, name).matchAll(/([a-z-]+)\s*:/g)).map((m) => m[1]);
      expect(props.every((p) => p === 'opacity' || p === 'transform'), `${name}: ${props}`).toBe(true);
    }
    const reduced = source.slice(source.indexOf('@media (prefers-reduced-motion: reduce)'));
    expect(reduced).toMatch(/\.st-branch-panel\[data-open\], \.st-branch-panel\[data-closing\] \{ animation: none; \}/);
  });
});
