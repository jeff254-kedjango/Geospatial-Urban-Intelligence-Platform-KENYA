// FloorPlanChip — the "Floor plan" label on a listing card.
//
//   pointer (hover: hover)   pointing at the label opens a small pop-up beside it; moving away closes it. Keyboard:
//                            focus opens, Escape or leaving closes.
//   touch                    a tap opens the plan as a bottom sheet (close button, tap outside, Escape); a second tap
//                            on the label closes it.
//
// Nothing is fetched until the visitor shows interest (useFloorPlan). What is shown is what the SERVER lets this
// visitor open — the owner decides who sees a floor plan (PRIV-PROP-02); when there is none for them, the pop-up says
// so. The pop-up is portalled to <body> and placed with fixed coordinates, so a card's own clipping, transform or
// stacking never hides it.
import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useFloorPlan, type FloorPlanState } from '../../hooks/useFloorPlan';
import Icon from '../ui/Icon';
import TrustedImage from '../ui/TrustedImage';
import './FloorPlanChip.css';

const OPEN_DELAY_MS = 120;      // intent: a pointer passing over the label on its way elsewhere opens nothing
const CLOSE_DELAY_MS = 140;     // grace to move from the label into the pop-up
const POP_WIDTH = 320;
const GAP = 10;

const canHover = () => typeof window !== 'undefined' && typeof window.matchMedia === 'function'
  && window.matchMedia('(hover: hover) and (pointer: fine)').matches;

/** An object URL for `blob`, revoked when it changes or the component goes. */
function useObjectUrl(blob: Blob | null): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!blob || typeof URL.createObjectURL !== 'function') { setUrl(null); return undefined; }
    const next = URL.createObjectURL(blob);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [blob]);
  return url;
}

/** How long the new tab's own object URL lives (the tab has loaded the PDF long before). */
const TAB_URL_MS = 60_000;

/** Open the plan (a Blob) in a new tab. A plain `<a target="_blank" rel="noopener">` to a blob: URL opens an EMPTY tab
 *  in Chromium — a noopener tab is a separate browsing context that cannot resolve this page's object URLs (found by
 *  e2e/floor-plan-privacy.e2e.cjs FP-5, round 5). So: open the tab, cut its link back to this page (`opener = null`,
 *  the same protection noopener gives), then point it at an object URL of its own — one the pop-up closing (which
 *  revokes the pop-up's URL) cannot pull from under it. */
function openInNewTab(e: React.MouseEvent<HTMLAnchorElement>, file: Blob): void {
  e.stopPropagation();
  if (typeof window.open !== 'function' || typeof URL.createObjectURL !== 'function') return;   // the link's default
  e.preventDefault();
  const tab = window.open('', '_blank');
  if (!tab) return;
  tab.opener = null;
  const tabUrl = URL.createObjectURL(file);
  tab.location.href = tabUrl;
  window.setTimeout(() => URL.revokeObjectURL(tabUrl), TAB_URL_MS);
}

const PlanBody: React.FC<{ state: FloorPlanState; title: string }> = ({ state, title }) => {
  const file = state.status === 'ready' ? state.plan.file : null;
  const url = useObjectUrl(file);
  if (state.status === 'idle' || state.status === 'loading') {
    return <div className="fplan__skeleton" role="status" aria-label="Loading the floor plan" data-testid="floor-plan-loading" />;
  }
  if (state.status === 'error') {
    return <p className="fplan__note" role="status" data-testid="floor-plan-error">The floor plan could not be loaded. Try again in a moment.</p>;
  }
  if (state.status === 'none') {
    return (
      <p className="fplan__note" role="status" data-testid="floor-plan-none">
        <Icon name="info" size={16} /> No floor plan is shared for this listing yet.
      </p>
    );
  }
  const { plan } = state;
  if (plan.isImage) {
    return (
      <figure className="fplan__figure" data-testid="floor-plan-image">
        {url && <TrustedImage localPreview src={url} alt={`Floor plan — ${plan.doc.title || title}`} decoding="async" />}
        {plan.doc.title && <figcaption>{plan.doc.title}</figcaption>}
      </figure>
    );
  }
  // A PDF: offered as a file — opened only on the visitor's own click, in a NEW tab (this page stays).
  return (
    <div className="fplan__file" data-testid="floor-plan-file">
      <Icon name="map" size={22} />
      <span>{plan.doc.title || 'Floor plan'} <em>(PDF)</em></span>
      {url && <a className="fplan__open" href={url} target="_blank" rel="noopener noreferrer" onClick={(e) => openInNewTab(e, plan.file)}>Open</a>}
    </div>
  );
};

/** Anchored by the edge NEAREST the label (bottom when above it, top when below), so the pop-up stays beside the
 *  label whatever its height becomes when the plan arrives. */
interface Placement { left: number; top?: number; bottom?: number; above: boolean }
const POP_MAX_HEIGHT = 330;     // header + the tallest plan the pop-up draws (FloorPlanChip.css)

const FloorPlanChip: React.FC<{ propertyId: string; title: string }> = ({ propertyId, title }) => {
  const [open, setOpen] = useState(false);
  const [asked, setAsked] = useState(false);
  const [sheet, setSheet] = useState(false);            // touch: shown as a bottom sheet
  const [place, setPlace] = useState<Placement | null>(null);
  const chipRef = useRef<HTMLButtonElement>(null);
  const timer = useRef<number | null>(null);
  const quiet = useRef(false);                          // a focus we gave back ourselves must not reopen the pop-up
  const popId = useId();
  const state = useFloorPlan(propertyId, asked);

  const clear = () => { if (timer.current) { window.clearTimeout(timer.current); timer.current = null; } };
  const show = useCallback((asSheet: boolean) => { setAsked(true); setSheet(asSheet); setOpen(true); }, []);
  const hide = useCallback(() => { clear(); setOpen(false); }, []);
  const later = (fn: () => void, ms: number) => { clear(); timer.current = window.setTimeout(fn, ms); };
  useEffect(() => clear, []);

  // Where the pop-up goes: above the label when there is room, else below; kept inside the viewport sideways.
  useLayoutEffect(() => {
    if (!open || sheet || !chipRef.current) return;
    const r = chipRef.current.getBoundingClientRect();
    const above = r.top - GAP - POP_MAX_HEIGHT > 8;
    const left = Math.min(Math.max(8, r.left + r.width / 2 - POP_WIDTH / 2), Math.max(8, window.innerWidth - POP_WIDTH - 8));
    setPlace(above ? { left, bottom: window.innerHeight - r.top + GAP, above } : { left, top: r.bottom + GAP, above });
  }, [open, sheet]);

  // While open: Escape closes; a scroll or resize closes the anchored pop-up (it would drift from its label);
  // a press outside closes the sheet.
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.stopPropagation();
      hide();
      // the sheet took the focus: hand it back to the label (without that counting as "focus opens the pop-up")
      if (sheet) { quiet.current = true; chipRef.current?.focus(); quiet.current = false; }
    };
    const onMove = () => { if (!sheet) hide(); };
    document.addEventListener('keydown', onKey);
    window.addEventListener('scroll', onMove, { passive: true });
    window.addEventListener('resize', onMove);
    return () => {
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('scroll', onMove);
      window.removeEventListener('resize', onMove);
    };
  }, [open, sheet, hide]);

  const stop = (e: React.SyntheticEvent) => e.stopPropagation();      // the card itself is a button: never open it from here

  const pop = open && createPortal(
    sheet ? (
      <div className="fplan-sheet" data-testid="floor-plan-sheet" onClick={stop}>
        <div className="fplan-sheet__scrim" aria-hidden="true" onClick={hide} />
        <div id={popId} className="fplan fplan--sheet" role="dialog" aria-modal="true" aria-label={`Floor plan of ${title}`} data-testid="floor-plan-pop">
          <header className="fplan__head">
            <span className="fplan__title"><Icon name="map" size={16} /> Floor plan</span>
            <button type="button" className="fplan__close" onClick={hide} aria-label="Close the floor plan" autoFocus><Icon name="x" size={18} /></button>
          </header>
          <PlanBody state={state} title={title} />
        </div>
      </div>
    ) : (
      <div
        id={popId}
        className={`fplan fplan--pop${place ? ' fplan--placed' : ''}${place?.above === false ? ' fplan--below' : ''}`}
        role="tooltip"
        style={place ? { left: place.left, top: place.top ?? 'auto', bottom: place.bottom ?? 'auto' } : undefined}
        onPointerEnter={clear}
        onPointerLeave={() => later(hide, CLOSE_DELAY_MS)}
        onClick={stop}
        data-testid="floor-plan-pop"
      >
        <header className="fplan__head"><span className="fplan__title"><Icon name="map" size={16} /> Floor plan</span></header>
        <PlanBody state={state} title={title} />
      </div>
    ),
    document.body,
  );

  return (
    <>
      <button
        ref={chipRef}
        type="button"
        className={`fplan-chip${open ? ' fplan-chip--open' : ''}`}
        aria-expanded={open}
        aria-describedby={open && !sheet ? popId : undefined}
        aria-haspopup={canHover() ? undefined : 'dialog'}
        onPointerEnter={(e) => { if (e.pointerType !== 'touch') later(() => show(false), OPEN_DELAY_MS); }}
        onPointerLeave={(e) => { if (e.pointerType !== 'touch') later(hide, CLOSE_DELAY_MS); }}
        onFocus={(e) => { if (!quiet.current && canHover() && e.target.matches(':focus-visible')) show(false); }}
        onBlur={() => { if (!sheet) hide(); }}
        onClick={(e) => {
          stop(e);
          // touch (or a pointer that cannot hover): the label toggles the sheet; with a mouse the hover already shows it
          if (!canHover()) { if (open) hide(); else show(true); }
        }}
        onKeyDown={stop}
        data-testid="floor-plan-chip"
      >
        <Icon name="map" size={13} />
        <span>Floor plan</span>
      </button>
      {pop}
    </>
  );
};

export default FloorPlanChip;
