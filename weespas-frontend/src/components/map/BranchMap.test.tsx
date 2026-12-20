// BranchMap on REAL Leaflet: one dot per branch, the focused one labelled, a press on a dot focuses that
// branch — and a branch name is seller text, so it must reach the map as text only, never parsed as HTML.
import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, fireEvent, render } from '@testing-library/react';
import BranchMap from './BranchMap';
import { XSS_PAYLOADS, expectInert } from '../../test-utils/xssPayloads';

const BRANCHES = [
  { id: 'a', name: 'Mama Njeri CBD', lat: -1.2864, lng: 36.8172 },
  { id: 'b', name: 'Mama Njeri Westlands', lat: -1.2676, lng: 36.8108 },
];

afterEach(() => {
  cleanup();
  delete (globalThis as { __xss?: unknown }).__xss;
});

describe('BranchMap', () => {
  it('draws one dot per branch and labels the focused one; a press on another dot focuses it', () => {
    const onFocus = vi.fn();
    const view = render(<BranchMap branches={BRANCHES} focusId="b" currentId="a" onFocus={onFocus} />);
    const dots = view.container.querySelectorAll('.leaflet-marker-icon.branch-dot');
    expect(dots).toHaveLength(2);
    const labels = Array.from(view.container.querySelectorAll('.branch-map__tooltip')).map((t) => t.textContent);
    expect(labels).toEqual(['Mama Njeri Westlands']);                     // only the focused branch is permanently labelled
    expect(dots[1]).toHaveClass('branch-dot--focus');
    expect(dots[0]).toHaveClass('branch-dot--current');
    expect(dots[0]).toHaveAttribute('title', 'Mama Njeri CBD');
    fireEvent.click(dots[0]);
    expect(onFocus).toHaveBeenCalledWith('a');
  });

  it('skips a branch without a usable point', () => {
    const view = render(<BranchMap branches={[...BRANCHES, { id: 'c', name: 'Unplaced', lat: Number.NaN, lng: Number.NaN }]} focusId="a" currentId="a" />);
    expect(view.container.querySelectorAll('.leaflet-marker-icon.branch-dot')).toHaveLength(2);
  });

  it.each(XSS_PAYLOADS)('a hostile branch name (%s) is shown as text, never parsed', (_label, payload) => {
    const view = render(<BranchMap branches={[{ id: 'x', name: payload, lat: -1.29, lng: 36.8 }]} focusId="x" currentId={null} />);
    const tooltip = view.container.querySelector('.branch-map__tooltip');
    if (!tooltip) throw new Error('the focused branch is not labelled');
    expect(tooltip.textContent).toBe(payload);
    // what we handed Leaflet: one span whose only content is the name, as text (the tooltip box is Leaflet's own)
    const label = tooltip.querySelector('.branch-map__label');
    if (!label) throw new Error('no label element');
    expectInert(label, { allowedTags: ['span'], allowedAttributes: ['class'] });
    expect(tooltip.querySelectorAll('*')).toHaveLength(1);
    expect(view.container.querySelector('.branch-dot')).toHaveAttribute('title', payload);
    expect((globalThis as { __xss?: unknown }).__xss).toBeUndefined();
  });
});
