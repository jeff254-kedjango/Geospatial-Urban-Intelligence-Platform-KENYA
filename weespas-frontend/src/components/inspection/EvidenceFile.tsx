// ONE evidence file of an inspection, opened by the building OWNER on an explicit action (the read is recorded at
// the building registry). The Weespas counterpart of the Twin workbench's evidence component
// (InSAR-Final-main/frontend/src/components/condition/InspectionPanelEvidence.tsx) — the same rules:
//   * nothing is fetched before the click; the bytes never get a public URL — a photo is previewed from a blob: URL
//     of this page (through TrustedImage, the application's only <img>), a PDF / CSV is offered as a download;
//   * the SHA-256 of the bytes received is recomputed here and compared with the recorded one; bytes that do not
//     match are never previewed or offered;
//   * the object URL is revoked when it is replaced, when the preview is closed and when the component unmounts;
//   * the button is inert while its request is in flight.
import React, { useEffect, useRef, useState } from 'react';
import { getEvidenceFile, type InspectionFile } from '../../api/propertyInspection';
import TrustedImage from '../ui/TrustedImage';
import { ConditionApiError } from '../../api/propertyCondition';
import { formatBytes, words } from './inspectionText';

const EXT: Record<string, string> = { 'image/jpeg': 'jpg', 'image/png': 'png', 'application/pdf': 'pdf', 'text/csv': 'csv' };
const KIND: Record<string, string> = { 'image/jpeg': 'JPEG photo', 'image/png': 'PNG photo', 'application/pdf': 'PDF', 'text/csv': 'CSV' };
const PREVIEWABLE = new Set(['image/jpeg', 'image/png']);

const hex = (buf: ArrayBuffer) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');

/** SHA-256 as lower-case hex, or null where the browser offers no Web Crypto (an insecure origin). */
export async function sha256Hex(data: ArrayBuffer): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  return hex(await subtle.digest('SHA-256', data));
}

type State = { s: 'idle' } | { s: 'busy' } | { s: 'mismatch' } | { s: 'unverifiable' }
  | { s: 'ok'; url: string; bytes: number } | { s: 'error'; text: string; status: number };

const EvidenceFile: React.FC<{ token: string; propertyId: string; file: InspectionFile }> = ({ token, propertyId, file }) => {
  const [state, setState] = useState<State>({ s: 'idle' });
  const inFlight = useRef(false);
  const alive = useRef(true);
  const url = state.s === 'ok' ? state.url : null;
  useEffect(() => (url ? () => URL.revokeObjectURL(url) : undefined), [url]);     // replace · close · unmount
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const open = () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setState({ s: 'busy' });
    getEvidenceFile(token, propertyId, file.file_uid)
      .then(async (bytes) => {
        const digest = await sha256Hex(bytes);
        if (!alive.current) return;
        if (digest === null) { setState({ s: 'unverifiable' }); return; }
        if (digest !== file.sha256) { setState({ s: 'mismatch' }); return; }
        // typed from the RECORDED media type (one of four the registry accepts) — never from the response
        const type = EXT[file.media_type] ? file.media_type : 'application/octet-stream';
        setState({ s: 'ok', url: URL.createObjectURL(new Blob([bytes], { type })), bytes: bytes.byteLength });
      })
      .catch((err) => {
        if (!alive.current) return;
        const status = err instanceof ConditionApiError ? err.status : 0;
        const text = !(err instanceof ConditionApiError) ? 'The file could not be read.'
          : status === 401 ? 'Your session ended before the file was read. Sign in again.'
          : status === 0 ? 'Weespas could not be reached, so the file was not read. Try again.'
          : status === 403 ? 'Only the owner of this listing can open its inspection evidence.'
          : status === 429 ? 'Too many files were opened in a short time. Wait a minute and try again.'
          : err.message;
        setState({ s: 'error', text, status });
      })
      .finally(() => { inFlight.current = false; });
  };

  const name = `inspection-evidence-${file.file_uid}.${EXT[file.media_type] ?? 'bin'}`;
  const label = `${words(file.category)}`;
  return (
    <li className="insp-file" data-testid="inspection-file" data-file={file.file_uid} data-category={file.category}
        data-location={file.location_check} data-state={state.s}>
      <div className="insp-file__head">
        <span className="insp-file__name">{label.charAt(0).toUpperCase() + label.slice(1)}</span>
        <span className="cond-hint">{KIND[file.media_type] ?? file.media_type} · {formatBytes(file.bytes)} · <code title={file.sha256}>sha256 {file.sha256.slice(0, 12)}…</code></span>
        {file.flagged
          ? <span className="cond-tag insp-tag--flag" data-testid="inspection-file-flag">{file.location_label}</span>
          : <span className="cond-hint" data-testid="inspection-file-location">{file.location_label}</span>}
      </div>
      {state.s !== 'ok' && (
        <button type="button" className="btn btn-secondary cond-btn" data-testid="inspection-file-open" disabled={state.s === 'busy'}
                aria-busy={state.s === 'busy'} onClick={open}>
          {state.s === 'busy' ? 'Opening…' : state.s === 'idle' ? `Open ${label} (recorded)` : 'Try again'}
        </button>
      )}
      {state.s === 'ok' && (
        <div data-testid="inspection-file-checked" data-match="true">
          <p className="cond-alert cond-alert--ok insp-file__ok" role="status">Matches the SHA-256 recorded when it was uploaded.</p>
          {PREVIEWABLE.has(file.media_type) && (
            <TrustedImage src={state.url} localPreview alt={`${label} — preview of the recorded file`} className="insp-file__preview"
                          data-testid="inspection-file-preview" />
          )}
          <div className="cond-actions">
            <a className="btn btn-secondary cond-btn" href={state.url} download={name} data-testid="inspection-file-save">
              {PREVIEWABLE.has(file.media_type) ? 'Save' : 'Download'} ({formatBytes(state.bytes)})
            </a>
            <button type="button" className="btn btn-ghost cond-btn" data-testid="inspection-file-close" onClick={() => setState({ s: 'idle' })}>Close</button>
          </div>
        </div>
      )}
      {state.s === 'mismatch' && (
        <p className="cond-alert cond-alert--error" role="alert" data-testid="inspection-file-checked" data-match="false">
          This file DOES NOT match the SHA-256 recorded when it was uploaded. It is not shown.
        </p>
      )}
      {state.s === 'unverifiable' && (
        <p className="cond-alert cond-alert--error" role="alert" data-testid="inspection-file-unverifiable">
          This browser cannot check the file against its recorded SHA-256 here, so it is not shown.
        </p>
      )}
      {state.s === 'error' && (
        <p className="cond-alert cond-alert--error" role="alert" data-testid="inspection-file-error" data-status={state.status}>{state.text}</p>
      )}
    </li>
  );
};

export default EvidenceFile;
