/**
 * ONE evidence file of the professional path (M13) — a credential document, a site photo, an inspection report or a
 * measurement record — opened on an explicit action by someone the service allows (PE/twin/api/inspection.py
 * GET /v1/evidence/{file_uid}: an AUDITED read; the database decides).
 *
 *   * nothing is fetched before the click; the bytes never get a public URL — an image is previewed from a blob: URL of
 *     this page, a PDF / CSV is offered as a download from one;
 *   * the SHA-256 of the bytes received is recomputed HERE and compared with the one recorded at upload: bytes that do
 *     not match are never previewed or offered;
 *   * every object URL is revoked when it is replaced, when the preview is closed and when the component unmounts;
 *   * a C3 photo is read by a credential reviewer only as a break-glass read: the reviewer states the reason first, and
 *     is told the read is recorded with it;
 *   * the button is inert while its request is in flight (a second click sends nothing).
 *
 * Used for every evidence file of the panel (InspectionPanel.tsx): there is no second copy of this logic.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import { inspectionApi } from "../../lib/inspectionApi";
import { TwinApiError } from "../../lib/twinApi";
import { Chip } from "../identity/ui";

const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan disabled:opacity-50";
const input = "w-full rounded border border-wire-700 bg-transparent px-2 py-1 text-xs text-slate-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";

export const BREAK_GLASS_MIN_REASON = 10;      // the database's own rule (twin 0029 twin_evidence_file_access)
const EXT: Record<string, string> = { "image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf", "text/csv": "csv" };
const PREVIEWABLE = new Set(["image/jpeg", "image/png"]);

export interface EvidenceRef { file_uid: string; sha256: string; bytes: number; media_type: string }
export interface EvidenceOpened { fileUid: string; sha256: string; match: boolean }

const hex = (buf: ArrayBuffer) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");

/** SHA-256 of bytes as lower-case hex — null where the browser offers no Web Crypto (an insecure origin). */
export async function sha256Hex(data: ArrayBuffer): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  return hex(await subtle.digest("SHA-256", data));
}

/** What a failed read means to the person who asked (the service's own message otherwise). */
export function explainReadError(err: unknown): string {
  if (err instanceof TwinApiError) {
    if (err.status === 401) return "Your session ended before the file was read. Sign in again.";
    if (err.status === 403) return "This file is not available to this account.";
    if (err.status === 0) return "The file could not be reached. Check the connection and try again.";
    if (err.status === 422) return "The service did not accept this read: state a reason of at least 10 characters.";
    if (err.status === 503 && err.code === "evidence_store_unavailable") return "The evidence store is not available right now. The file was not read — try again in a moment.";
    if (err.status === 503 && err.code === "rate_limit_unavailable") return "The service cannot check its request limits right now, so the file was not read. Try again in a moment.";
    if (err.status === 503) return "The service is temporarily unavailable. The file was not read — try again in a moment.";
    return err.message;
  }
  return "The file could not be read.";
}

type State = { s: "idle" } | { s: "busy" } | { s: "mismatch"; bytes: number } | { s: "unverifiable" }
  | { s: "ok"; url: string; bytes: number } | { s: "error"; message: string };

export function EvidenceFile({ file, label, breakGlass = false, testid = "evidence-file", onOpened, attrs, children }: {
  file: EvidenceRef; label: string;
  /** A reviewer's read of a C3 photo: a stated reason is required and the read is recorded as break-glass. */
  breakGlass?: boolean; testid?: string; onOpened?: (o: EvidenceOpened) => void;
  /** Extra data-* attributes of the list item (what the file is, where a photo was taken). */
  attrs?: Record<`data-${string}`, string>; children?: ReactNode;
}) {
  const [state, setState] = useState<State>({ s: "idle" });
  const [reason, setReason] = useState("");
  const inFlight = useRef(false);
  const alive = useRef(true);
  const url = state.s === "ok" ? state.url : null;
  // the object URL lives exactly as long as it is shown: revoked on replace, on close and on unmount
  useEffect(() => (url ? () => URL.revokeObjectURL(url) : undefined), [url]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const reasonOk = !breakGlass || reason.trim().length >= BREAK_GLASS_MIN_REASON;
  const open = () => {
    if (inFlight.current || !reasonOk) return;
    inFlight.current = true;
    setState({ s: "busy" });
    inspectionApi.file(`/v1/evidence/${encodeURIComponent(file.file_uid)}`, breakGlass ? { breakGlass: true, reason: reason.trim() } : undefined)
      .then(async (blob) => {
        const bytes = await blob.arrayBuffer();
        const digest = await sha256Hex(bytes);
        if (!alive.current) return;
        if (digest === null) { setState({ s: "unverifiable" }); return; }
        const match = digest === file.sha256;
        onOpened?.({ fileUid: file.file_uid, sha256: file.sha256, match });
        if (!match) { setState({ s: "mismatch", bytes: bytes.byteLength }); return; }
        // typed from the RECORDED media type (one of four the service accepts) — never from what the response claims
        setState({ s: "ok", url: URL.createObjectURL(new Blob([bytes], { type: EXT[file.media_type] ? file.media_type : "application/octet-stream" })), bytes: bytes.byteLength });
      })
      .catch((err) => { if (alive.current) setState({ s: "error", message: explainReadError(err) }); })
      .finally(() => { inFlight.current = false; });
  };
  const reasonId = `${testid}-reason-${file.file_uid}`;
  const name = `evidence-${file.file_uid}.${EXT[file.media_type] ?? "bin"}`;
  return (
    <li className="flex flex-col gap-1" data-testid={testid} data-file={file.file_uid} data-state={state.s} data-media={file.media_type} {...attrs}>
      <div className="flex flex-wrap items-center gap-1">
        <span className="text-slate-300">{label} ({file.media_type}, {file.bytes} bytes)</span>
        <code className="text-[10px] text-slate-400" title={file.sha256}>sha256 {file.sha256.slice(0, 12)}…</code>
        {children}
      </div>
      {state.s !== "ok" && (
        <div className="flex flex-wrap items-end gap-1">
          {breakGlass && (
            <div className="min-w-[12rem] flex-1">
              <label htmlFor={reasonId} className="block text-[11px] text-slate-400">Why you need to open this photo (recorded — at least {BREAK_GLASS_MIN_REASON} characters)</label>
              <input id={reasonId} className={input} value={reason} maxLength={200} onChange={(e) => setReason(e.target.value)} data-testid={`${testid}-reason`} />
            </div>
          )}
          <button type="button" className={button} disabled={state.s === "busy" || !reasonOk} aria-busy={state.s === "busy"} onClick={open} data-testid={`${testid}-open`}>
            {state.s === "busy" ? "Reading…" : breakGlass ? "Open photo (break-glass, recorded)" : state.s === "idle" ? "Open (recorded)" : "Try again"}
          </button>
        </div>
      )}
      {breakGlass && state.s !== "ok" && (
        <p className="m-0 text-[11px] leading-relaxed text-slate-400" data-testid={`${testid}-break-glass-note`}>
          Site photos are restricted. A reviewer opens one only when the review needs it: the read is recorded with your reason.
        </p>
      )}
      {state.s === "ok" && (
        <div data-testid={`${testid}-checked`} data-match="true">
          <div className="flex flex-wrap items-center gap-1">
            <Chip tone="green">matches the SHA-256 recorded at upload</Chip>
            <a className="text-signal-cyan underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan" href={state.url} download={name} data-testid={`${testid}-save`}>
              {PREVIEWABLE.has(file.media_type) ? "Save" : "Download"} ({state.bytes} bytes)
            </a>
            <button type="button" className={button} onClick={() => setState({ s: "idle" })} data-testid={`${testid}-close`}>Close</button>
          </div>
          {PREVIEWABLE.has(file.media_type) && (
            <img src={state.url} alt={`${label} — preview of the recorded file`} className="mt-1 max-h-64 max-w-full rounded border border-wire-700 object-contain" data-testid={`${testid}-preview`} />
          )}
        </div>
      )}
      {state.s === "mismatch" && (
        <p className="m-0 text-signal-red" role="alert" data-testid={`${testid}-checked`} data-match="false">
          DOES NOT match the SHA-256 recorded at upload ({state.bytes} bytes received). The file is not shown.
        </p>
      )}
      {state.s === "unverifiable" && (
        <p className="m-0 text-signal-red" role="alert" data-testid={`${testid}-unverifiable`}>
          This browser cannot check the file against its recorded SHA-256 here, so it is not shown.
        </p>
      )}
      {state.s === "error" && <p className="m-0 text-signal-red" role="alert" data-testid={`${testid}-error`}>{state.message}</p>}
    </li>
  );
}
