// UX sweep F-02: Back / Forward return to the place that was left; a new page starts at its top.
import React from 'react';
import { act, render } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ScrollToTop from './ScrollToTop';

let go: ReturnType<typeof useNavigate>;
const Grab: React.FC = () => { go = useNavigate(); return null; };

function mount() {
  return render(
    <MemoryRouter initialEntries={['/trade']}>
      <ScrollToTop />
      <Grab />
      <Routes><Route path="*" element={<div />} /></Routes>
    </MemoryRouter>,
  );
}

/** jsdom has no layout: give the document a height and make scrollTo move scrollY (and fire `scroll`). */
function fakeScrolling(height: number) {
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, get: () => height });
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 });
  const scrollTo = vi.fn((options: ScrollToOptions | number) => {
    const top = typeof options === 'number' ? options : options.top ?? 0;
    Object.defineProperty(window, 'scrollY', { configurable: true, value: top });
    window.dispatchEvent(new Event('scroll'));
  });
  window.scrollTo = scrollTo as unknown as typeof window.scrollTo;
  return scrollTo;
}

describe('ScrollToTop', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'Date'] }); });
  afterEach(() => { vi.useRealTimers(); });

  it('a new page starts at the top, instantly; Back returns to the saved offset', () => {
    const scrollTo = fakeScrolling(20_000);
    mount();
    act(() => { window.scrollTo({ top: 7000 }); });                       // the person scrolls the feed
    scrollTo.mockClear();

    act(() => { go('/shop/abc'); });                                      // PUSH: a new page
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 0, left: 0, behavior: 'instant' });
    expect(window.scrollY).toBe(0);

    act(() => { go(-1); });                                               // POP: back to the feed
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 7000, left: 0, behavior: 'instant' });
    expect(window.scrollY).toBe(7000);

    act(() => { go(1); });                                                // Forward: the shop was left at its top
    expect(window.scrollY).toBe(7000);                                    // nothing saved for it (offset 0): untouched
  });

  it('waits for the returned-to page to be tall enough, and gives up when the person scrolls', () => {
    const scrollTo = fakeScrolling(20_000);
    mount();
    act(() => { window.scrollTo({ top: 5000 }); });
    act(() => { go('/shop/abc'); });
    fakeScrolling(900);                                                   // the feed has not loaded its posts yet
    const later = window.scrollTo as unknown as ReturnType<typeof vi.fn>;
    act(() => { go(-1); });
    expect(later).not.toHaveBeenCalled();                                 // 100 px reachable < 5000: not yet
    Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, get: () => 9000 });
    act(() => { vi.advanceTimersToNextFrame(); });
    expect(later).toHaveBeenLastCalledWith({ top: 5000, left: 0, behavior: 'instant' });
    expect(scrollTo).toBeDefined();

    // again, but the person scrolls before the content arrives: the restoration stops
    act(() => { go('/shop/abc'); });
    fakeScrolling(900);
    const third = window.scrollTo as unknown as ReturnType<typeof vi.fn>;
    act(() => { go(-1); });
    act(() => { window.dispatchEvent(new Event('wheel')); });
    Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, get: () => 9000 });
    act(() => { vi.advanceTimersToNextFrame(); });
    expect(third).not.toHaveBeenCalled();
  });
});
