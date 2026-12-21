// BranchPicker — "which branch am I shopping at?" for a business with several shops (and, for one shop, where
// it is). A disclosure that expands INSIDE the Visit card (in the normal flow — round 5, 2026-12-20: it used to be
// an absolutely positioned overlay that later content could paint over, worked around by raising the whole About
// block while open; in the flow nothing can cover it, whatever overlay or animation comes later) and lists every branch with how far it is from
// the person looking (computed on this device — utils/geo.ts; the position is never sent) and whether it is
// open right now (each branch's own public hours, as the service evaluated them). Each card has "View on
// map", which opens the branches on a map with directions.
//
// Hours of the OTHER branches are asked only once the person shows interest (hover / focus / open), so a
// storefront visit still costs one hours read; the branch on screen shares its cached answer.
import React, { Suspense, lazy, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { CommerceSession } from '../../../api/commerce';
import type { OpeningStatus } from '../../../api/shopOperations';
import { useBranchHours } from '../../../hooks/useShopOperations';
import { useViewerPosition } from '../../../hooks/useViewerPosition';
import { distanceMeters, formatMeters } from '../../../utils/geo';
import { directionsUrl } from '../../../utils/safeUrl';
import Icon from '../../ui/Icon';
import { shortStatus } from './hoursText';

const BranchMap = lazy(() => import('../../map/BranchMap'));

export interface BranchSummary {
  id: string;
  name: string;
  lat: number;
  lng: number;
}

/** A branch with a usable point (a shop the storefront list does not carry has none). */
const hasPoint = (b: BranchSummary) => Number.isFinite(b.lat) && Number.isFinite(b.lng);

interface BranchRow extends BranchSummary {
  meters: number | null;
  status: OpeningStatus | null;
  hoursLoading: boolean;
}

interface BranchPickerProps {
  session: CommerceSession | null;
  branches: BranchSummary[];
  /** The branch being shopped (null while the page is still deciding). */
  currentId: string | null;
  onSelect: (id: string) => void;
}

const StatusText: React.FC<{ row: BranchRow }> = ({ row }) => {
  if (row.status) {
    return (
      <span className={`st-mini-status st-mini-status--${row.status.state}`} data-testid="branch-status" data-state={row.status.state}>
        {shortStatus(row.status)}
      </span>
    );
  }
  if (row.hoursLoading) return <span className="st-mini-status st-mini-status--loading" data-testid="branch-status">Checking hours…</span>;
  return null;
};

const Distance: React.FC<{ meters: number | null }> = ({ meters }) => {
  const text = formatMeters(meters);
  if (!text) return null;
  return (
    <span className="st-distance" data-testid="branch-distance">
      <Icon name="navigation" size={13} />
      {text === 'Here' ? 'You are here' : `${text} away`}
    </span>
  );
};

// ───────────────────────────── the map dialog ─────────────────────────────

interface MapDialogProps {
  rows: BranchRow[];
  focusId: string;
  currentId: string | null;
  onFocus: (id: string) => void;
  onChoose: (id: string) => void;
  onClose: () => void;
}

const FOCUSABLE = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';

export const BranchMapDialog: React.FC<MapDialogProps> = ({ rows, focusId, currentId, onFocus, onChoose, onClose }) => {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const focus = rows.find((r) => r.id === focusId) ?? rows[0];

  // Modal: focus moves in, Tab stays in, Escape closes, the page does not scroll, focus goes back on close.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); return; }
      if (e.key !== 'Tab' || !panelRef.current) return;
      const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.offsetParent !== null || el === document.activeElement);
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
      opener?.focus?.();
    };
  }, [onClose]);

  if (!focus) return null;
  const directions = hasPoint(focus) ? directionsUrl({ latitude: focus.lat, longitude: focus.lng }) : undefined;

  return createPortal(
    <div className="st-mapdlg" data-testid="branch-map-dialog-root">
      <div className="st-mapdlg__scrim" aria-hidden="true" onClick={onClose} />
      <div ref={panelRef} className="st-mapdlg__panel" role="dialog" aria-modal="true" aria-labelledby={titleId} data-testid="branch-map-dialog">
        <header className="st-mapdlg__head">
          <span className="st-mapdlg__pin" aria-hidden="true"><Icon name="mapPin" size={18} /></span>
          <h2 id={titleId} className="st-mapdlg__title">{rows.length > 1 ? 'Branches on the map' : 'On the map'}</h2>
          <button ref={closeRef} type="button" className="st-mapdlg__close" onClick={onClose} aria-label="Close map" data-testid="branch-map-close">
            <Icon name="x" size={20} />
          </button>
        </header>
        <div className="st-mapdlg__body">
          <div className="st-mapdlg__map">
            <Suspense fallback={<div className="branch-map branch-map--loading" role="status">Loading the map…</div>}>
              <BranchMap branches={rows} focusId={focus.id} currentId={currentId} onFocus={onFocus} />
            </Suspense>
          </div>
          <aside className="st-mapdlg__card" aria-label={focus.name} data-testid="branch-map-card" data-branch={focus.id}>
            <p className="st-mapdlg__eyebrow">{focus.id === currentId ? 'You are shopping here' : 'Branch'}</p>
            <h3 className="st-mapdlg__name">{focus.name}</h3>
            <div className="st-mapdlg__facts">
              <Distance meters={focus.meters} />
              <StatusText row={focus} />
            </div>
            <div className="st-mapdlg__actions">
              {directions && (
                <a className="st-btn st-btn--ghost" href={directions} target="_blank" rel="noopener noreferrer" data-testid="branch-directions">
                  <Icon name="navigation" size={16} /> Directions
                </a>
              )}
              {focus.id !== currentId && (
                <button type="button" className="st-btn st-btn--primary" onClick={() => onChoose(focus.id)} data-testid="branch-map-choose">
                  Shop at this branch
                </button>
              )}
            </div>
            {rows.length > 1 && (
              <ul className="st-mapdlg__others" aria-label="All branches">
                {rows.map((r) => (
                  <li key={r.id}>
                    <button type="button" className="st-mapdlg__other" aria-pressed={r.id === focus.id} onClick={() => onFocus(r.id)} data-testid="branch-map-focus">
                      <span className="st-mapdlg__other-name">{r.name}</span>
                      <span className="st-mapdlg__other-meta">{formatMeters(r.meters) || (r.status ? shortStatus(r.status) : '')}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </aside>
        </div>
      </div>
    </div>,
    document.body,
  );
};

// ───────────────────────────── the picker ─────────────────────────────

/** How long the list's closing motion runs before it leaves the flow (storefront.css `st-branch-out`). */
const CLOSE_MS = 180;
const reducedMotion = () => typeof window !== 'undefined' && typeof window.matchMedia === 'function'
  && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const BranchPicker: React.FC<BranchPickerProps> = ({ session, branches, currentId, onSelect }) => {
  const panelId = useId();
  const [open, setOpen] = useState(false);
  // closing: the list stays in the flow for its short fade-out (transform / opacity only), then leaves it
  const [closing, setClosing] = useState(false);
  const [interested, setInterested] = useState(false);
  const [mapFocus, setMapFocus] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const several = branches.length > 1;

  // Opened low on a phone, the list would reach under the bottom dock: bring it into view.
  useEffect(() => {
    if (!open) return undefined;
    const id = window.setTimeout(() => panelRef.current?.scrollIntoView?.({ block: 'nearest', behavior: reducedMotion() ? 'auto' : 'smooth' }), 120);
    return () => window.clearTimeout(id);
  }, [open]);
  useEffect(() => {
    if (!closing) return undefined;
    const id = window.setTimeout(() => setClosing(false), CLOSE_MS);
    return () => window.clearTimeout(id);
  }, [closing]);

  const viewer = useViewerPosition(open || mapFocus != null);
  const ids = useMemo(() => branches.map((b) => b.id), [branches]);
  // The branch on screen is always wanted (its hours are already loaded by the page — same cache); the others
  // once the person shows interest.
  const hours = useBranchHours(session, ids, interested || !several);

  const rows: BranchRow[] = useMemo(() => {
    const list = branches.map((b, i) => ({
      ...b,
      meters: distanceMeters(viewer.position, b),
      status: hours[i]?.data?.status ?? null,
      hoursLoading: !!hours[i]?.isLoading && hours[i]?.fetchStatus !== 'idle',
    }));
    if (list.every((r) => r.meters != null)) list.sort((a, b) => (a.meters ?? 0) - (b.meters ?? 0));
    return list;
  }, [branches, viewer.position, hours]);

  const current = rows.find((r) => r.id === currentId) ?? rows[0];
  const nearestId = rows.length > 1 && rows.every((r) => r.meters != null) ? rows[0].id : null;

  const close = useCallback((returnFocus: boolean) => {
    setOpen(false);
    setClosing(!reducedMotion());
    if (returnFocus) triggerRef.current?.focus();
  }, []);
  const toggle = () => { if (open) close(false); else { setClosing(false); setOpen(true); } };

  // Escape closes it. A press elsewhere does NOT: the list is part of the page, not an overlay to dismiss — and
  // collapsing it under a pointer that is on its way to something below would move that target away.
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && mapFocus == null) close(true); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, close, mapFocus]);

  const choose = (id: string) => {
    setMapFocus(null);
    close(true);
    if (id !== currentId) onSelect(id);
  };

  if (!current) return null;

  const locationHint = !viewer.position && (
    viewer.status === 'locating'
      ? <span className="st-branch-hint" role="status">Finding where you are…</span>
      : viewer.status === 'denied' || viewer.status === 'unavailable'
        ? <span className="st-branch-hint">Distances need your location.</span>
        : <button type="button" className="st-branch-hint st-branch-hint--btn" onClick={viewer.request} data-testid="branch-locate">
            <Icon name="crosshair" size={14} /> How far is it?
          </button>
  );

  const map = mapFocus != null && (
    <BranchMapDialog rows={rows} focusId={mapFocus} currentId={currentId} onFocus={setMapFocus} onChoose={choose}
                     onClose={() => setMapFocus(null)} />
  );

  if (!several) {
    return (
      <div className="st-branch-single" data-testid="storefront-location">
        <span className="st-branch-trigger__icon" aria-hidden="true"><Icon name="store" size={20} /></span>
        <span className="st-branch-single__text">
          <strong>{current.name}</strong>
          <span className="st-branch-single__meta">
            <Distance meters={current.meters} />
            {current.meters == null && locationHint}
          </span>
        </span>
        {hasPoint(current) && (
          <button type="button" className="st-branch-map-btn" onClick={() => setMapFocus(current.id)} data-testid="branch-view-map">
            <Icon name="map" size={16} /> View on map
          </button>
        )}
        {map}
      </div>
    );
  }

  const warm = () => setInterested(true);

  return (
    <div className={`st-branch-picker${open ? ' st-branch-picker--open' : ''}`} ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="st-branch-trigger"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => { warm(); toggle(); }}
        onPointerEnter={warm}
        onFocus={warm}
        data-testid="branch-picker"
      >
        <span className="st-branch-trigger__icon" aria-hidden="true"><Icon name="store" size={20} /></span>
        <span className="st-branch-trigger__text">
          <span className="st-branch-trigger__label">{branches.length} branches · shopping at</span>
          <strong className="st-branch-trigger__name" data-testid="branch-current">{current.name}</strong>
        </span>
        <span className="st-branch-trigger__chevron" aria-hidden="true"><Icon name="chevronDown" size={18} /></span>
      </button>

      <div id={panelId} ref={panelRef} className="st-branch-panel" role="region" aria-label="Branches" data-open={open || undefined}
           data-closing={closing || undefined} hidden={!open && !closing} data-testid="storefront-branches">
        <div className="st-branch-panel__head">
          <span className="st-branch-panel__title">Choose a branch</span>
          {locationHint}
        </div>
        <ul className="st-branch-list">
          {rows.map((r) => (
            <li key={r.id} className={`st-branch-card${r.id === currentId ? ' st-branch-card--current' : ''}`}
                data-testid="storefront-branch" data-branch={r.id}>
              <button type="button" className="st-branch-card__main" aria-pressed={r.id === currentId} onClick={() => choose(r.id)}
                      data-testid="branch-choose">
                <span className="st-branch-card__check" aria-hidden="true">{r.id === currentId ? <Icon name="check" size={14} /> : null}</span>
                <span className="st-branch-card__body">
                  <span className="st-branch-card__top">
                    <span className="st-branch-card__name" data-testid="branch-name">{r.name}</span>
                    {r.id === nearestId && <span className="st-badge st-badge--nearest">Nearest</span>}
                  </span>
                  <span className="st-branch-card__meta">
                    <Distance meters={r.meters} />
                    <StatusText row={r} />
                  </span>
                </span>
              </button>
              {hasPoint(r) && (
                <button type="button" className="st-branch-map-btn" onClick={() => setMapFocus(r.id)} data-testid="branch-view-map"
                        aria-label={`View ${r.name} on the map`}>
                  <Icon name="map" size={16} /> <span aria-hidden="true">View on map</span>
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
      {map}
    </div>
  );
};

export default BranchPicker;
