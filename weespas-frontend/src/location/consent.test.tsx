// M17-B — the browser geolocation API is called ONLY after "Allow location"; a page's own mount never prompts;
// positions leave rounded to ~1 km; the dialog records each choice with the server.
import { render, screen, fireEvent, waitFor, renderHook, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { useGeolocation } from '../hooks/useGeolocation';
import { NOTICE_VERSION, OPEN_EVENT, coarsen, isGranted, readChoice } from './consent';
import { LocationConsentDialog } from '../components/location/LocationConsentDialog';
import { I18nProvider } from '../i18n/I18nProvider';

vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ token: null }) }));

let getCurrentPosition: ReturnType<typeof vi.fn>;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  window.localStorage.clear();
  getCurrentPosition = vi.fn((ok: PositionCallback) => ok({ coords: { latitude: -1.292066, longitude: 36.821946 } } as GeolocationPosition));
  Object.defineProperty(navigator, 'geolocation', { configurable: true, value: { getCurrentPosition } });
  fetchMock = vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }));
  vi.stubGlobal('fetch', fetchMock);
});

describe('location consent (M17-B)', () => {
  it('a page mount (passive) never calls the geolocation API nor opens the dialog without a choice', () => {
    const opened = vi.fn();
    window.addEventListener(OPEN_EVENT, opened);
    const { result } = renderHook(() => useGeolocation());
    act(() => result.current.requestLocation({ passive: true }));
    expect(getCurrentPosition).not.toHaveBeenCalled();
    expect(opened).not.toHaveBeenCalled();
    window.removeEventListener(OPEN_EVENT, opened);
  });

  it('a person\'s request without a choice opens the dialog and still calls nothing', () => {
    const opened = vi.fn();
    window.addEventListener(OPEN_EVENT, opened);
    const { result } = renderHook(() => useGeolocation());
    act(() => result.current.requestLocation());
    expect(opened).toHaveBeenCalledTimes(1);
    expect(getCurrentPosition).not.toHaveBeenCalled();
    window.removeEventListener(OPEN_EVENT, opened);
  });

  const dialog = () => render(
    <MemoryRouter><I18nProvider><LocationConsentDialog /></I18nProvider></MemoryRouter>,
  );

  it('"Allow location" records the choice with the server, then reads the device ONCE, rounded', async () => {
    dialog();
    act(() => { window.dispatchEvent(new CustomEvent(OPEN_EVENT)); });
    expect(screen.getByRole('dialog')).toHaveTextContent('Your VPN connection remains on');
    expect(screen.getByRole('dialog')).toHaveTextContent('A VPN does not hide a location you explicitly choose to share');
    expect(getCurrentPosition).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('location-allow'));
    await waitFor(() => expect(getCurrentPosition).toHaveBeenCalledTimes(1));
    expect(isGranted()).toBe(true);
    const consentCall = fetchMock.mock.calls.find((c) => String(c[0]).endsWith('/sessions/location-consent'));
    expect(JSON.parse(consentCall![1].body)).toEqual({ purpose: 'discovery', decision: 'granted', notice_version: NOTICE_VERSION, area: null });
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => String(c[0]).endsWith('/sessions/geo'))).toBe(true));
    const geo = fetchMock.mock.calls.find((c) => String(c[0]).endsWith('/sessions/geo'));
    expect(JSON.parse(geo![1].body)).toEqual({ lat: -1.29, lng: 36.82 });
  });

  it('"Not now" records the choice and never calls the geolocation API', async () => {
    dialog();
    act(() => { window.dispatchEvent(new CustomEvent(OPEN_EVENT)); });
    fireEvent.click(screen.getByTestId('location-not-now'));
    await waitFor(() => expect(readChoice()?.decision).toBe('declined'));
    expect(getCurrentPosition).not.toHaveBeenCalled();
  });

  it('"Choose location manually" records the area name only, and calls nothing', async () => {
    dialog();
    act(() => { window.dispatchEvent(new CustomEvent(OPEN_EVENT)); });
    fireEvent.click(screen.getByTestId('location-manual'));
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Kisumu' } });
    fireEvent.click(screen.getByText('Use this area'));
    await waitFor(() => expect(readChoice()).toMatchObject({ decision: 'manual', area: 'Kisumu' }));
    expect(getCurrentPosition).not.toHaveBeenCalled();
  });

  it('rounds to two decimals', () => {
    expect([coarsen(-1.292066), coarsen(36.825), coarsen(0.004)]).toEqual([-1.29, 36.83, 0]);
  });
});
