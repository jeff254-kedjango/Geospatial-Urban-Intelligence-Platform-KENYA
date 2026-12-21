// "Report this review" (M13 / WP-C13, AC-C13-2). A modal: focus moves in, Tab stays in, Escape closes, focus returns to
// the button that opened it. Reporting hides nothing — the dialog says so: the review stays shown, marked under review,
// until a platform moderator decides (OD-38 open; its safe default).
import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router';
import { REPORT_REASONS, moderationErrorText, type ReportReason } from '../../api/reviewModeration';
import Icon from '../ui/Icon';
import '../trade/storefront/storefront.css';
import './moderation.css';

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
const NOTE_MAX = 500;

interface Props {
  onSubmit: (reason: ReportReason, note: string) => Promise<unknown>;
  onClose: () => void;
}

const ReviewReportDialog: React.FC<Props> = ({ onSubmit, onClose }) => {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const firstRef = useRef<HTMLInputElement>(null);
  const [reason, setReason] = useState<ReportReason | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    firstRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); return; }
      if (e.key !== 'Tab' || !panelRef.current) return;
      const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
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

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reason || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(reason, note.trim());
      setDone(true);
    } catch (err) {
      setError(moderationErrorText(err));
    } finally {
      setBusy(false);
    }
  };

  return createPortal(
    <div className="mod-dlg" data-testid="review-report-dialog-root">
      <div className="mod-dlg__scrim" aria-hidden="true" onClick={onClose} />
      <div ref={panelRef} className="mod-dlg__panel" role="dialog" aria-modal="true" aria-labelledby={titleId}
           data-testid="review-report-dialog">
        <div className="mod-dlg__head">
          <h2 id={titleId} className="mod-dlg__title">{done ? 'Thank you' : 'Report this review'}</h2>
          <button type="button" className="mod-dlg__close" onClick={onClose} aria-label="Close" data-testid="review-report-close">
            <Icon name="x" size={20} />
          </button>
        </div>
        {done ? (
          <>
            <p className="mod-msg mod-msg--ok" role="status" data-testid="review-report-done">
              Your report was sent to the moderators.
            </p>
            <p className="mod-dlg__lead">
              The review stays visible, marked “Under review”, until a moderator decides. Nothing is removed
              automatically. You can follow the decision under{' '}
              <Link to="/trade/reviews/moderation" data-testid="review-report-follow">Review moderation</Link>.
            </p>
            <div className="mod-dlg__actions">
              <button type="button" className="st-btn st-btn--primary" onClick={onClose} data-testid="review-report-finish">Done</button>
            </div>
          </>
        ) : (
          <form onSubmit={submit} className="mod-section" noValidate>
            <p className="mod-dlg__lead">
              A moderator reads every report. Reporting does not hide the review: it stays visible, marked
              “Under review”, until a moderator decides.
            </p>
            <fieldset className="mod-choices">
              <legend>What is wrong with it?</legend>
              {REPORT_REASONS.map((r, i) => (
                <label key={r.value} className={`mod-choice${reason === r.value ? ' mod-choice--on' : ''}`}>
                  <input ref={i === 0 ? firstRef : undefined} type="radio" name="report-reason" value={r.value}
                         checked={reason === r.value} onChange={() => setReason(r.value)}
                         data-testid={`review-report-reason-${r.value}`} />
                  {r.label}
                </label>
              ))}
            </fieldset>
            <label className="st-field">
              <span>Anything the moderator should know? <em>(optional)</em></span>
              <textarea value={note} maxLength={NOTE_MAX} rows={3} onChange={(e) => setNote(e.target.value)}
                        data-testid="review-report-note" />
            </label>
            {error ? <p className="mod-msg mod-msg--error" role="alert" data-testid="review-report-error">{error}</p> : null}
            <div className="mod-dlg__actions">
              <button type="button" className="st-btn st-btn--ghost" onClick={onClose}>Cancel</button>
              <button type="submit" className="st-btn st-btn--primary" disabled={!reason || busy} data-testid="review-report-submit">
                {busy ? 'Sending…' : 'Send report'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>,
    document.body,
  );
};

export default ReviewReportDialog;
