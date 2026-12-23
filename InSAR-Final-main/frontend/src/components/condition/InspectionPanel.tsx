/**
 * "Inspections & professional verification" of a selected permanent identity (M13; PE/twin/api/inspection.py).
 *
 *   Inspections         read ONLY on an explicit action: an AUDITED read that the building owner, a professional
 *                       assigned to the building and a designated credential reviewer may make; everyone else gets a
 *                       neutral note. Each inspection shows its evidence state, the credential and verification it rests
 *                       on, its HISTORY (state, who acted in which capacity, the reason, the time) and every file with
 *                       its SHA-256 and the location check (a photo more than 100 m from the building is FLAGGED). Every
 *                       file can be OPENED by those the service allows (InspectionPanelEvidence.tsx) — by the reviewer
 *                       at the point of decision; a C3 photo only as a break-glass read with a stated reason. The
 *                       actions offered follow the capacity the service answered with — the database decides; a refusal
 *                       is shown as such.
 *   Submit              an assigned professional with a verified credential submits an inspection with its files.
 *   My professional record / Record a credential
 *                       any signed-in account records its own credential claim with its document; it stays pending
 *                       until a designated reviewer verifies it (never automatic: no professional register is queried).
 *                       The record shows each credential's validity NOW (in force / pending / expired / re-verification
 *                       overdue / suspended / revoked / rejected, with dates), the CREDENTIAL REFERENCE the professional
 *                       gives a building owner to be assigned, the assignments (building, scope, validity) and the
 *                       inspections with their outcomes.
 *   Credential review   a designated reviewer verifies, rejects or suspends credentials (never their own). A decision
 *                       by "document review" needs the document OPENED in this session and its SHA-256 re-checked; a
 *                       decision by "manual register lookup" needs the register consulted and the date. Both are written
 *                       into the recorded reason.
 *
 * WORDING. An INSPECTION can be attested "professionally verified" by the assigned professional who made it. A condition
 * statement cannot. Neither is a structural-safety certification. Development records carry "Development data".
 *
 * Every action button is inert while its request is in flight (a second click sends nothing).
 */
import { useRef, useState } from "react";
import { fileToBase64, inspectionApi, type CredentialSummary, type InspectionEvent, type InspectionRecord, type InspectionsView, type MyAssignment, type MyInspection, type ProfessionalView } from "../../lib/inspectionApi";
import { TwinApiError } from "../../lib/twinApi";
import { Chip, ErrorNote, Section, Spinner, when } from "../identity/ui";
import { EvidenceFile, type EvidenceOpened } from "./InspectionPanelEvidence";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const focus = "focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";
const button = `rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan ${focus} disabled:opacity-50`;
const input = `w-full rounded border border-wire-700 bg-transparent px-2 py-1 text-xs text-slate-200 ${focus}`;
const labelCls = "mt-2 block text-[11px] text-slate-400";
export const INSPECTIONS_FORBIDDEN_NOTE = "Inspections are shown to the building owner, to professionals assigned to the building and to designated credential reviewers only.";
export const WORDING_NOTE = "An inspection can be attested “professionally verified” by the assigned professional who made it; a condition statement cannot. Each is a record of what was observed or stated, not a structural-safety certification.";

// the limits of PE/twin/inspection/contract.py — checked here first so a refusal costs no upload
export const MAX_FILE_BYTES = 5 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 8 * 1024 * 1024;
export const MAX_FILES = 10;

const asError = (err: unknown, fallback: string) => (err instanceof TwinApiError ? err : new TwinApiError(0, "error", fallback));
const today = () => new Date().toISOString().slice(0, 10);
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);
const newKey = () => `insp-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const words = (s: string | null | undefined) => (s ?? "").replace(/_/g, " ");

/** What a failed ACTION means to the person who pressed the button. Nothing was recorded in any of these cases. */
export function explainActionError(err: TwinApiError): string {
  if (err.status === 401) return "Your session ended before this was recorded. Nothing was saved — sign in again and repeat it.";
  if (err.status === 0) return "The service could not be reached, so nothing was recorded. Your entries are kept — try again.";
  if (err.status === 429) return "Too many requests. Nothing was recorded — wait a minute and try again.";
  if (err.status === 413) return "The files are too large for one inspection. Nothing was recorded.";
  if (err.status === 422 && (err.details as { reason?: string } | null)?.reason === "malformed_file")
    return "One of the files is not a readable file of its type (it may be damaged or cut off). Nothing was recorded — choose the file again and retry.";
  if (err.status === 503 && err.code === "evidence_store_unavailable")
    return "The evidence store is not available right now, so nothing was recorded. Your entries are kept — try again in a moment.";
  if (err.status === 503 && err.code === "rate_limit_unavailable")
    return "The service cannot check its request limits right now, so it accepted nothing. Your entries are kept — try again in a moment.";
  if (err.status === 503) return "The service is temporarily unavailable, so nothing was recorded. Your entries are kept — try again in a moment.";
  return err.message;
}

/** One request at a time per control: the guard is a ref, so two clicks in the same tick send one request. */
function useAction(): [boolean, (work: () => Promise<unknown>) => void] {
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const run = (work: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    void work().finally(() => { inFlight.current = false; setBusy(false); });
  };
  return [busy, run];
}

type Load<T> = { state: "idle" } | { state: "loading" } | { state: "forbidden" } | { state: "error"; error: TwinApiError } | { state: "ready"; view: T };

const methodWords = (m: string | undefined) => (m === "manual_register_lookup" ? "register looked up by hand" : "document reviewed");

function credentialState(c: CredentialSummary): string {
  if (c.in_force) return `Verified (${methodWords(c.latest_review?.method)}) — re-verify by ${c.latest_review?.reverify_by}`;
  if (!c.latest_review) return "Pending verification by a designated reviewer";
  if (c.latest_review.decision === "verified") {
    // verified once, not in force now: the credential expired, or its re-verification date passed
    if (c.expires_on < today()) return `Not in force: expired on ${c.expires_on}`;
    return `Not in force: re-verification was due by ${c.latest_review.reverify_by}`;
  }
  return `Not in force: ${c.latest_review.decision} on ${when(c.latest_review.at)}`;
}

export type CredentialStatus = "in_force" | "pending" | "expired" | "reverification_overdue" | "suspended" | "revoked" | "rejected";

/** The validity of a credential NOW — never to be confused with what it once was. */
export function credentialStatus(c: CredentialSummary): { key: CredentialStatus; label: string; tone: "green" | "amber" | "red" } {
  if (c.in_force) return { key: "in_force", label: "In force", tone: "green" };
  if (c.expires_on < today()) return { key: "expired", label: "Expired", tone: "red" };
  if (!c.latest_review) return { key: "pending", label: "Pending verification", tone: "amber" };
  switch (c.latest_review.decision) {
    case "verified": return { key: "reverification_overdue", label: "Re-verification overdue", tone: "red" };
    case "suspended": return { key: "suspended", label: "Suspended", tone: "red" };
    case "revoked": return { key: "revoked", label: "Revoked", tone: "red" };
    default: return { key: "rejected", label: "Rejected", tone: "red" };
  }
}

function CredentialValidity({ c }: { c: CredentialSummary }) {
  const st = credentialStatus(c);
  return (
    <span data-testid="credential-status" data-status={st.key}>
      <Chip tone={st.tone}>{st.label}</Chip>{" "}
      <span className="text-[11px] text-slate-400">
        {st.key === "in_force" ? `verified ${when(c.latest_review?.at)} · re-verify by ${c.latest_review?.reverify_by} · expires ${c.expires_on}`
          : st.key === "pending" ? `recorded${c.recorded_at ? ` ${when(c.recorded_at)}` : ""} · expires ${c.expires_on} · not usable until a reviewer verifies it`
          : st.key === "expired" ? `expired on ${c.expires_on} — a historical record, not usable`
          : st.key === "reverification_overdue" ? `was verified ${when(c.latest_review?.at)}; re-verification was due by ${c.latest_review?.reverify_by} — not usable`
          : `${st.label.toLowerCase()} on ${when(c.latest_review?.at)} — a historical record, not usable`}
      </span>
    </span>
  );
}

/** The last recorded decision on a credential — who decided is never shown; the reason and the time are (the record is append-only). */
function LatestReview({ c }: { c: CredentialSummary }) {
  const r = c.latest_review;
  if (!r) return null;
  return (
    <p className={`${small} mt-1`} data-testid="credential-latest-review" data-decision={r.decision}>
      Last decision: {r.decision} by a designated reviewer ({methodWords(r.method)} — a person's check, not an automatic register query) on {when(r.at)}. Reason: {r.reason}
    </p>
  );
}

function Reason({ id, value, onChange, label = "Reason (recorded)" }: { id: string; value: string; onChange: (v: string) => void; label?: string }) {
  return (
    <>
      <label htmlFor={id} className={labelCls}>{label}</label>
      <input id={id} className={input} value={value} maxLength={300} onChange={(e) => onChange(e.target.value)} data-testid={id} />
    </>
  );
}

const CAPACITY: Record<string, string> = {
  inspector: "the inspecting professional", assigned_professional: "an assigned professional",
  credential_reviewer: "a designated reviewer", owner: "the building owner",
};

/** The evidence-state history of one inspection: every event, oldest first — nothing is ever edited (twin 0029). */
function History({ events, labels }: { events: InspectionEvent[]; labels: Record<string, string> }) {
  return (
    <details className="mt-1" data-testid="inspection-history">
      <summary className={`cursor-pointer text-[11px] text-slate-300 ${focus}`}>History ({events.length} recorded event{events.length === 1 ? "" : "s"})</summary>
      <ol className="m-0 mt-1 flex list-none flex-col gap-1 border-l border-wire-700 p-0 pl-2">
        {events.map((e, i) => (
          <li key={`${e.at}-${i}`} className="text-[11px] leading-relaxed text-slate-300" data-testid="inspection-history-event" data-state={e.state} data-capacity={e.actor_capacity}>
            <span className="font-semibold text-slate-200">{labels[e.state] ?? words(e.state)}</span> — by {CAPACITY[e.actor_capacity] ?? words(e.actor_capacity)}, {when(e.at)}
            {e.location_flags > 0 ? ` · ${e.location_flags} location flag${e.location_flags > 1 ? "s" : ""} at that time` : ""}
            <br />Reason: {e.reason}
          </li>
        ))}
      </ol>
    </details>
  );
}

function InspectionItem({ ins, capacity, labels, onChanged }: { ins: InspectionRecord; capacity: InspectionsView["capacity"]; labels: Record<string, string>; onChanged: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, run] = useAction();
  const [error, setError] = useState<TwinApiError | null>(null);
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  const act = (to: string) => run(() => {
    setError(null);
    return inspectionApi.transition(ins.inspection_uid, to, reason.trim() || "recorded in the twin workbench")
      .then(() => { setReason(""); onChanged(); })
      .catch((err) => setError(asError(err, "The change was not recorded")));
  });
  const offers: { to: string; label: string }[] = [];
  if (capacity === "credential_reviewer" && (ins.state === "submitted" || ins.state === "contested")) offers.push({ to: "under_review", label: "Take under review" });
  if (capacity === "credential_reviewer" && (ins.state === "submitted" || ins.state === "under_review")) offers.push({ to: "rejected", label: "Reject" });
  if (capacity === "assigned_professional" && ins.state === "under_review") offers.push({ to: "professionally_verified", label: "Attest: professionally verified" });
  if (capacity === "owner" && ins.state === "professionally_verified") offers.push({ to: "contested", label: "Contest" });
  const files = ins.files ?? [];
  const history = ins.history ?? [];
  const seen = files.filter((f) => opened[f.file_uid]).length;
  return (
    <li className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="inspection-item" data-state={ins.state} data-uid={ins.inspection_uid}>
      <div className="flex flex-wrap items-center gap-1">
        <Chip tone={ins.verified ? "green" : ins.state === "rejected" ? "red" : "amber"}>{ins.state_label}</Chip>
        {ins.development_data && <Chip tone="amber">{ins.development_label ?? "Development data"}</Chip>}
        {ins.inspector_is_caller === true && <span data-testid="inspection-mine"><Chip tone="cyan">Your inspection</Chip></span>}
        {ins.location_flags > 0 && <span data-testid="inspection-flagged"><Chip tone="red">{ins.location_flags} location flag{ins.location_flags > 1 ? "s" : ""}</Chip></span>}
      </div>
      <p className="m-0 mt-1 text-slate-300">{words(ins.method)} on {ins.inspected_on} · scope: {ins.scope}</p>
      <p className="m-0 mt-1 leading-relaxed text-slate-200" data-testid="inspection-findings">{ins.findings}</p>
      <p className={`${small} mt-1`} data-testid="inspection-credential">
        {words(ins.credential.profession)} · {ins.credential.body} · reg. {ins.credential.registration_number} · verified {when(ins.credential.verified_at)} by {words(ins.credential.verification_method)}
        {ins.credential.in_force_now ? "" : " · credential NOT in force now"}
      </p>
      {ins.verified && (
        <p className={`${small} mt-1`} data-testid="inspection-verified-meaning">
          “Professionally verified” is the professional's own attestation of these observations within the stated scope — not a structural-safety certification.
        </p>
      )}
      <p className={`${small} mt-1`} data-testid="inspection-evidence-note">
        Evidence ({files.length} file{files.length === 1 ? "" : "s"}): each opens on request, is re-checked against its recorded SHA-256, and the read is recorded.
        {capacity === "credential_reviewer" ? ` Opened in this session: ${seen} of ${files.length}.` : ""}
      </p>
      <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0" data-testid="inspection-files">
        {files.map((f) => (
          <EvidenceFile key={f.file_uid} file={f} label={`${words(f.category)} (${f.data_class})`} testid="inspection-file"
                        breakGlass={capacity === "credential_reviewer" && f.data_class === "C3"}
                        attrs={{ "data-category": f.category, "data-location": f.location_check, "data-class": f.data_class }}
                        onOpened={(o: EvidenceOpened) => { if (o.match) setOpened((cur) => ({ ...cur, [o.fileUid]: true })); }}>
            {/* a long sentence: it wraps inside the panel (a Chip never wraps, and was cut off at the panel's edge) */}
            {f.flagged ? <span className="rounded border border-signal-red/60 px-1.5 py-0.5 text-[11px] leading-snug text-signal-red" data-testid="inspection-file-flag">{f.location_label}</span> : <span className={small} data-testid="inspection-file-location">{f.location_label}</span>}
          </EvidenceFile>
        ))}
      </ul>
      {history.length > 0 && <History events={history} labels={labels} />}
      {offers.length > 0 && (
        <div className="mt-2">
          <Reason id={`inspection-reason-${ins.inspection_uid}`} value={reason} onChange={setReason} />
          <div className="mt-1 flex flex-wrap gap-1">
            {offers.map((o) => (
              <button key={o.to} type="button" className={button} disabled={busy} aria-busy={busy} onClick={() => act(o.to)} data-testid={`inspection-${o.to}`}>{o.label}</button>
            ))}
          </div>
        </div>
      )}
      {error && (
        <p className="m-0 mt-1 text-signal-red" role="alert" data-testid="inspection-action-error" data-status={error.status}>
          {explainActionError(error)}{" "}
          {(error.status === 403 || error.status === 409 || error.status === 422) && <button type="button" className={button} onClick={onChanged} data-testid="inspection-action-reload">Reload the record</button>}
        </p>
      )}
    </li>
  );
}

function SubmitForm({ wspId, credentials, onDone }: { wspId: string; credentials: CredentialSummary[]; onDone: () => void }) {
  const usable = credentials.filter((c) => c.in_force);
  const [cred, setCred] = useState(usable[0]?.credential_uid ?? "");
  const [method, setMethod] = useState("visual_external");
  const [date, setDate] = useState(today());
  const [findings, setFindings] = useState("");
  const [scope, setScope] = useState("");
  const [photos, setPhotos] = useState<File[]>([]);
  const [report, setReport] = useState<File | null>(null);
  const [busy, run] = useAction();
  const [error, setError] = useState<string | null>(null);
  const [key] = useState(newKey);                              // one key per form: a retry is the SAME submission
  if (usable.length === 0) return <p className={small} data-testid="inspection-submit-no-credential">You need a verified credential in force to submit an inspection.</p>;
  const chosen = [...photos, ...(report ? [report] : [])];
  const tooMany = chosen.length > MAX_FILES;
  const tooLarge = chosen.find((f) => f.size > MAX_FILE_BYTES);
  const total = chosen.reduce((n, f) => n + f.size, 0);
  const sizeProblem = tooMany ? `An inspection carries at most ${MAX_FILES} files.`
    : tooLarge ? `“${tooLarge.name}” is larger than ${MAX_FILE_BYTES / 1024 / 1024} MB.`
    : total > MAX_TOTAL_BYTES ? `The files of one inspection total at most ${MAX_TOTAL_BYTES / 1024 / 1024} MB.` : null;
  const submit = () => run(async () => {
    setError(null);
    try {
      const files = [
        ...(await Promise.all(photos.map(async (f) => ({ category: "site_photo", content_base64: await fileToBase64(f) })))),
        ...(report ? [{ category: "inspection_report", content_base64: await fileToBase64(report) }] : []),
      ];
      await inspectionApi.submit({ wsp_id: wspId, credential_uid: cred, inspected_on: date, method, findings, scope, idempotency_key: key, files });
      onDone();
    } catch (err) {
      setError(err instanceof TwinApiError ? explainActionError(err) : "A file could not be read from this device, so nothing was sent. Choose the files again and retry.");
    }
  });
  return (
    <form className="mt-2 rounded border border-wire-800 px-2 py-1.5" data-testid="inspection-submit" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <p className="m-0 text-xs font-semibold text-slate-200">Submit an inspection</p>
      <label htmlFor="insp-cred" className={labelCls}>Credential</label>
      <select id="insp-cred" className={input} value={cred} onChange={(e) => setCred(e.target.value)}>
        {usable.map((c) => <option key={c.credential_uid} value={c.credential_uid}>{c.body} · {c.registration_number}</option>)}
      </select>
      <label htmlFor="insp-method" className={labelCls}>Method</label>
      <select id="insp-method" className={input} value={method} onChange={(e) => setMethod(e.target.value)} data-testid="inspection-method">
        {["visual_external", "visual_internal", "non_destructive_testing", "measured_survey", "document_review"].map((m) => <option key={m} value={m}>{words(m)}</option>)}
      </select>
      <label htmlFor="insp-date" className={labelCls}>Date of inspection</label>
      <input id="insp-date" type="date" className={input} value={date} max={today()} onChange={(e) => setDate(e.target.value)} />
      <label htmlFor="insp-findings" className={labelCls}>Findings (what you observed)</label>
      <textarea id="insp-findings" className={input} rows={3} value={findings} maxLength={5000} onChange={(e) => setFindings(e.target.value)} data-testid="inspection-findings-input" />
      <label htmlFor="insp-scope" className={labelCls}>Scope</label>
      <input id="insp-scope" className={input} value={scope} maxLength={500} onChange={(e) => setScope(e.target.value)} data-testid="inspection-scope-input" />
      <label htmlFor="insp-photos" className={labelCls}>Site photos (JPEG / PNG; the position is read from the photo)</label>
      <input id="insp-photos" type="file" multiple accept="image/jpeg,image/png" className={`text-xs text-slate-300 ${focus}`} onChange={(e) => setPhotos(Array.from(e.target.files ?? []))} data-testid="inspection-photos" />
      <label htmlFor="insp-report" className={labelCls}>Inspection report (PDF)</label>
      <input id="insp-report" type="file" accept="application/pdf" className={`text-xs text-slate-300 ${focus}`} onChange={(e) => setReport(e.target.files?.[0] ?? null)} data-testid="inspection-report" />
      <p className={`${small} mt-1`}>Every file is hashed (SHA-256) by the service when it arrives. An inspection is all-or-nothing: if any file fails, none is recorded.</p>
      {sizeProblem && <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="inspection-submit-size">{sizeProblem}</p>}
      <button type="submit" className={`${button} mt-2`} disabled={busy || chosen.length === 0 || sizeProblem !== null} aria-busy={busy} data-testid="inspection-submit-button">{busy ? "Submitting…" : "Submit inspection"}</button>
      {error && (
        <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="inspection-submit-error">
          {error} Submitting again is safe: the same inspection is never recorded twice.
        </p>
      )}
    </form>
  );
}

function CredentialForm({ onDone }: { onDone: () => void }) {
  const [profession, setProfession] = useState("structural_engineer");
  const [body, setBody] = useState("");
  const [number, setNumber] = useState("");
  const [expires, setExpires] = useState(inDays(365));
  const [doc, setDoc] = useState<File | null>(null);
  const [busy, run] = useAction();
  const [error, setError] = useState<string | null>(null);
  const tooLarge = doc !== null && doc.size > MAX_FILE_BYTES;
  const submit = () => run(async () => {
    if (!doc) return;
    setError(null);
    try {
      await inspectionApi.recordCredential({ profession, body, registration_number: number, expires_on: expires, document: { content_base64: await fileToBase64(doc) } });
      onDone();
    } catch (err) {
      setError(err instanceof TwinApiError ? explainActionError(err) : "The document could not be read from this device, so nothing was sent.");
    }
  });
  return (
    <form className="mt-2 rounded border border-wire-800 px-2 py-1.5" data-testid="credential-form" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <p className="m-0 text-xs font-semibold text-slate-200">Record a credential</p>
      <label htmlFor="cred-prof" className={labelCls}>Profession</label>
      <select id="cred-prof" className={input} value={profession} onChange={(e) => setProfession(e.target.value)}>
        {["civil_engineer", "structural_engineer", "geotechnical_engineer", "architect", "quantity_surveyor", "building_surveyor", "other"].map((p) => <option key={p} value={p}>{words(p)}</option>)}
      </select>
      <label htmlFor="cred-body" className={labelCls}>Professional body</label>
      <input id="cred-body" className={input} value={body} maxLength={200} onChange={(e) => setBody(e.target.value)} data-testid="credential-body" />
      <label htmlFor="cred-number" className={labelCls}>Registration number</label>
      <input id="cred-number" className={input} value={number} maxLength={60} onChange={(e) => setNumber(e.target.value)} data-testid="credential-number" />
      <label htmlFor="cred-expires" className={labelCls}>Expires on</label>
      <input id="cred-expires" type="date" className={input} value={expires} min={today()} onChange={(e) => setExpires(e.target.value)} />
      <label htmlFor="cred-doc" className={labelCls}>Registration document (PDF / image)</label>
      <input id="cred-doc" type="file" accept="application/pdf,image/jpeg,image/png" className={`text-xs text-slate-300 ${focus}`} onChange={(e) => setDoc(e.target.files?.[0] ?? null)} data-testid="credential-document" />
      {tooLarge && <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="credential-size">The document is larger than {MAX_FILE_BYTES / 1024 / 1024} MB.</p>}
      <button type="submit" className={`${button} mt-2`} disabled={busy || !doc || tooLarge} aria-busy={busy} data-testid="credential-submit">{busy ? "Recording…" : "Record credential"}</button>
      {error && <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="credential-error">{error}</p>}
    </form>
  );
}

/** A reviewer's decision on one credential. The evidence rule (M13-H14; 06 §6.1 "verification method"):
 *    document_review          the credential's document was OPENED in this session and matched its recorded SHA-256;
 *    manual_register_lookup   the reviewer states WHICH register was consulted and WHEN.
 *  Either is written into the recorded reason, so the decision record says what it rests on. */
function ReviewItem({ c, onDone }: { c: CredentialSummary; onDone: () => void }) {
  const [method, setMethod] = useState("document_review");
  const [reverify, setReverify] = useState(c.expires_on < inDays(365) ? c.expires_on : inDays(365));
  const [reason, setReason] = useState("");
  const [register, setRegister] = useState("");
  const [consulted, setConsulted] = useState(today());
  const [checked, setChecked] = useState<Record<string, EvidenceOpened>>({});
  const [docsEpoch, setDocsEpoch] = useState(0);
  const [busy, run] = useAction();
  const [error, setError] = useState<TwinApiError | null>(null);
  // the DATABASE also requires this reviewer's own recorded read of the document, at most an hour old, before a
  // verification by document review (twin 0031): a refusal on that ground asks for the document to be opened again
  const needsReread = error?.status === 409 && /open the credential document/i.test(error.message);
  const reopen = () => { setChecked({}); setDocsEpoch((n) => n + 1); setError(null); };
  const docs = c.documents ?? [];
  const matched = Object.values(checked).filter((o) => o.match);
  const reasonOk = reason.trim().length >= 3;
  const gate = method === "document_review"
    ? (docs.length === 0 ? "No document is recorded with this credential: a decision by document review is not possible. Use the manual register lookup."
      : matched.length === 0 ? "Open the registration document first: a decision by document review is recorded only after the document was opened and re-checked in this session."
      : null)
    : (register.trim().length < 3 ? "Name the register you consulted."
      : !consulted || consulted > today() ? "State the date you consulted the register (not in the future)."
      : null);
  const blocked = gate ?? (reasonOk ? null : "State the reason for the decision (it is recorded).");
  const basis = method === "document_review"
    ? `[document opened and re-checked in this session: sha256 ${matched.map((o) => o.sha256.slice(0, 16)).join(", ")}]`
    : `[register consulted: ${register.trim().slice(0, 120)} on ${consulted}]`;
  const decide = (decision: string) => run(() => {
    if (blocked) return Promise.resolve();
    setError(null);
    return inspectionApi.reviewCredential(c.credential_uid, { decision, method, reason: `${reason.trim().slice(0, 300)} ${basis}`, ...(decision === "verified" ? { reverify_by: reverify } : {}),
                                                            // the decision this one is taken on: if another reviewer decided meanwhile, the service refuses (409)
                                                            ...(c.latest_review?.review_uid ? { if_latest_review: c.latest_review.review_uid } : {}) })
      .then(onDone).catch((err) => setError(asError(err, "The decision was not recorded")));
  });
  return (
    <li className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="review-item" data-uid={c.credential_uid}>
      <div className="flex flex-wrap items-center gap-1">
        <span className="font-semibold text-slate-200">{words(c.profession)}</span>
        <span className="text-slate-300">{c.body} · reg. {c.registration_number} · expires {c.expires_on}</span>
        {c.development_data && <Chip tone="amber">Development data</Chip>}
      </div>
      <p className={`${small} mt-1`} data-testid="review-state">{credentialState(c)}</p>
      <LatestReview c={c} />
      {docs.length > 0 && (
        <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="review-documents">
          {docs.map((d) => (
            <EvidenceFile key={`${d.file_uid}-${docsEpoch}`} file={d} label="Supporting document" testid="review-document"
                          onOpened={(o) => setChecked((cur) => ({ ...cur, [o.fileUid]: o }))} />
          ))}
        </ul>
      )}
      {c.documents && docs.length === 0 && <p className={`${small} mt-1`} data-testid="review-no-document">No supporting document is recorded with this credential.</p>}
      <label htmlFor={`rv-method-${c.credential_uid}`} className={labelCls}>How you checked it</label>
      <select id={`rv-method-${c.credential_uid}`} className={input} value={method} onChange={(e) => setMethod(e.target.value)} data-testid="review-method">
        <option value="document_review">I reviewed the registration document</option>
        <option value="manual_register_lookup">I looked the registration up in the public register by hand</option>
      </select>
      {method === "manual_register_lookup" && (
        <>
          <label htmlFor={`rv-register-${c.credential_uid}`} className={labelCls}>Register consulted (recorded)</label>
          <input id={`rv-register-${c.credential_uid}`} className={input} value={register} maxLength={120} onChange={(e) => setRegister(e.target.value)} data-testid="review-register" />
          <label htmlFor={`rv-consulted-${c.credential_uid}`} className={labelCls}>Date consulted (recorded)</label>
          <input id={`rv-consulted-${c.credential_uid}`} type="date" className={input} value={consulted} max={today()} onChange={(e) => setConsulted(e.target.value)} data-testid="review-consulted" />
        </>
      )}
      <label htmlFor={`rv-reverify-${c.credential_uid}`} className={labelCls}>Re-verify by</label>
      <input id={`rv-reverify-${c.credential_uid}`} type="date" className={input} value={reverify} max={c.expires_on} onChange={(e) => setReverify(e.target.value)} />
      <Reason id={`review-reason-${c.credential_uid}`} value={reason} onChange={setReason} />
      {blocked && <p className={`${small} mt-1`} role="status" data-testid="review-gate">{blocked}</p>}
      <div className="mt-1 flex flex-wrap gap-1">
        <button type="button" className={button} disabled={busy || blocked !== null} aria-busy={busy} onClick={() => decide("verified")} data-testid="review-verify">Verify</button>
        <button type="button" className={button} disabled={busy || blocked !== null} aria-busy={busy} onClick={() => decide("rejected")} data-testid="review-reject">Reject</button>
        {c.in_force && <button type="button" className={button} disabled={busy || blocked !== null} aria-busy={busy} onClick={() => decide("suspended")} data-testid="review-suspend">Suspend</button>}
      </div>
      {error && (
        <p className="m-0 mt-1 text-signal-red" role="alert" data-testid="review-error" data-status={error.status}>
          {explainActionError(error)}{" "}
          {needsReread && <button type="button" className={button} onClick={reopen} data-testid="review-reopen-document">Open the document again</button>}
          {!needsReread && error.status === 409 && <span data-testid="review-conflict">Nothing was recorded by this click: the credential's record changed — reload to see the decision that stands. </span>}
          {!needsReread && (error.status === 403 || error.status === 409) && <button type="button" className={button} onClick={onDone} data-testid="review-reload">Reload the queue</button>}
        </p>
      )}
    </li>
  );
}

function CopyReference({ value }: { value: string }) {
  const [copied, setCopied] = useState<"" | "copied" | "select">("");
  const copy = () => {
    const done = () => setCopied("copied");
    if (navigator.clipboard?.writeText) navigator.clipboard.writeText(value).then(done, () => setCopied("select"));
    else setCopied("select");
  };
  return (
    <span className="flex flex-wrap items-center gap-1">
      <span className="text-[11px] text-slate-400">Credential reference</span>
      <code className="select-all break-all text-[11px] text-slate-200" data-testid="credential-reference">{value}</code>
      <button type="button" className={button} onClick={copy} data-testid="credential-reference-copy" aria-label="Copy the credential reference">Copy</button>
      <span role="status" className="text-[11px] text-slate-400">{copied === "copied" ? "Copied." : copied === "select" ? "Select the reference and copy it." : ""}</span>
    </span>
  );
}

function assignmentState(a: MyAssignment): { key: string; label: string; tone: "green" | "amber" | "red" } {
  const ended = new Date(a.valid_until).getTime() <= Date.now();
  const key = a.state ?? (ended ? "expired" : "in_force");
  if (key === "withdrawn") return { key, label: `Withdrawn by the owner${a.withdrawn_at ? ` on ${when(a.withdrawn_at)}` : ""}`, tone: "red" };
  if (key === "expired" || ended) return { key: "expired", label: `Expired on ${when(a.valid_until)}`, tone: "red" };
  return { key: "in_force", label: `In force until ${when(a.valid_until)}`, tone: "green" };
}

function MyRecord({ view, onReload }: { view: ProfessionalView; onReload: () => void }) {
  const [showCredentialForm, setShowCredentialForm] = useState(false);
  const assignments = view.assignments ?? [];
  const inspections: MyInspection[] = view.inspections ?? [];
  return (
    <div>
      <p className="m-0 text-xs font-semibold text-slate-200">My credentials</p>
      <ul className="m-0 mt-1 flex list-none flex-col gap-2 p-0" data-testid="my-credentials">
        {view.credentials.map((c) => (
          <li key={c.credential_uid} className="text-xs text-slate-300" data-testid="my-credential" data-in-force={c.in_force ? "true" : "false"}>
            <CredentialValidity c={c} />
            <div className="mt-0.5">{words(c.profession)} · {c.body} · reg. {c.registration_number} — {credentialState(c)}
              {c.development_data && <> <Chip tone="amber">Development data</Chip></>}</div>
            <LatestReview c={c} />
            <CopyReference value={c.credential_uid} />
          </li>
        ))}
      </ul>
      {view.credentials.length === 0 && <p className={small} data-testid="my-credentials-empty">No credential recorded.</p>}
      {view.credentials.length > 0 && (
        <p className={`${small} mt-1`} data-testid="credential-reference-note">
          To be assigned to a building, give its owner the reference of a credential that is in force. The owner enters it in the Weespas property owner area; there is no directory of professionals.
        </p>
      )}
      <p className={`${small} mt-1`}>{view.verification_note}</p>
      {!showCredentialForm && <button type="button" className={`${button} mt-2`} onClick={() => setShowCredentialForm(true)} data-testid="credential-open">Record a credential</button>}
      {showCredentialForm && <CredentialForm onDone={() => { setShowCredentialForm(false); onReload(); }} />}

      <p className="m-0 mt-3 text-xs font-semibold text-slate-200">My assignments</p>
      <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="my-assignments">
        {assignments.map((a) => {
          const st = assignmentState(a);
          return (
            <li key={a.assignment_uid} className="text-xs text-slate-300" data-testid="my-assignment" data-state={st.key} data-wsp={a.wsp_id}>
              <Chip tone={st.tone}>{st.label}</Chip> <code className="break-all text-[11px] text-slate-200">{a.wsp_id}</code>
              <br />Scope: {a.scope}
            </li>
          );
        })}
      </ul>
      {assignments.length === 0 && <p className={small} data-testid="my-assignments-empty">No assignment is in force. A building owner assigns you for a limited time; an assignment that was withdrawn or has expired no longer lets you submit.</p>}

      <p className="m-0 mt-3 text-xs font-semibold text-slate-200">My inspections</p>
      <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="my-inspections">
        {inspections.map((i) => (
          <li key={i.inspection_uid} className="text-xs text-slate-300" data-testid="my-inspection" data-state={i.state}>
            <Chip tone={i.state === "professionally_verified" ? "green" : i.state === "rejected" ? "red" : "amber"}>{i.state_label ?? words(i.state)}</Chip>{" "}
            <code className="break-all text-[11px] text-slate-200">{i.wsp_id}</code>
            {i.inspected_on ? ` · inspected ${i.inspected_on}` : ""}{i.submitted_at ? ` · submitted ${when(i.submitted_at)}` : ""}
          </li>
        ))}
      </ul>
      {inspections.length === 0 && <p className={small} data-testid="my-inspections-empty">You have submitted no inspection.</p>}
    </div>
  );
}

function useLoad<T>(fetcher: () => Promise<T>): [Load<T>, () => void] {
  const [s, set] = useState<Load<T>>({ state: "idle" });
  const inFlight = useRef(false);
  const load = () => {
    if (inFlight.current) return;                           // a second click while reading sends nothing
    inFlight.current = true;
    set({ state: "loading" });
    fetcher().then((view) => set({ state: "ready", view }))
      .catch((err) => { const e = asError(err, "The records could not be read"); set(e.forbidden ? { state: "forbidden" } : { state: "error", error: e }); })
      .finally(() => { inFlight.current = false; });
  };
  return [s, load];
}

function Panel({ wspId }: { wspId: string }) {
  const [ins, loadIns] = useLoad<InspectionsView>(() => inspectionApi.inspections(wspId));
  const [me, loadMe] = useLoad<ProfessionalView>(() => inspectionApi.me());
  const [queue, loadQueue] = useLoad<ProfessionalView>(() => inspectionApi.reviewQueue());
  const openInspections = () => { loadIns(); loadMe(); };
  return (
    <div data-testid="inspection-panel" data-wsp={wspId}>
      <p className={`${small} mb-2`} data-testid="inspection-wording">{WORDING_NOTE}</p>
      <div data-testid="inspections" data-capacity={ins.state === "ready" ? ins.view.capacity : ""}>
        {ins.state === "idle" && (
          <>
            <button type="button" className={button} onClick={openInspections} data-testid="inspections-load">Show inspections</button>
            <p className={`${small} mt-1`}>For the owner, assigned professionals and designated reviewers. Each request is recorded.</p>
          </>
        )}
        {ins.state === "loading" && <Spinner label="Asking for the inspections…" />}
        {ins.state === "forbidden" && <p className="m-0 rounded border border-wire-600 px-2 py-1.5 text-xs leading-relaxed text-slate-300" data-testid="inspections-forbidden">{INSPECTIONS_FORBIDDEN_NOTE}</p>}
        {ins.state === "error" && <ErrorNote title="The inspections could not be loaded" message={ins.error.status === 401 ? "Your session ended. Sign in again." : ins.error.message} requestId={ins.error.requestId} onRetry={openInspections} />}
        {ins.state === "ready" && (
          <div>
            <div className="flex flex-wrap items-center gap-1">
              <Chip tone="cyan">{words(ins.view.capacity)}</Chip>
              {ins.view.development_data && <span data-testid="inspections-development-data"><Chip tone="amber">{ins.view.development_label ?? "Development data"}</Chip></span>}
            </div>
            <p className={`${small} mt-1`} data-testid="inspections-disclaimer">{ins.view.disclaimer}</p>
            <p className={`${small} mt-1`}>Audited read — this view was recorded. Photos more than {ins.view.gps_tolerance_m} m from the building are flagged.</p>
            <ul className="m-0 mt-2 flex list-none flex-col gap-1.5 p-0" data-testid="inspection-list">
              {ins.view.inspections.map((i) => <InspectionItem key={i.inspection_uid} ins={i} capacity={ins.view.capacity} labels={ins.view.evidence_states ?? {}} onChanged={openInspections} />)}
            </ul>
            {ins.view.inspections.length === 0 && <p className={`${small} mt-1`} data-testid="inspections-empty">No inspection is recorded. That is the absence of a record — not evidence of good condition.</p>}
            {ins.view.capacity === "assigned_professional" && me.state === "ready" && (
              <SubmitForm wspId={wspId} credentials={me.view.credentials} onDone={openInspections} />
            )}
          </div>
        )}
      </div>

      <div className="mt-3 border-t border-wire-800 pt-3" data-testid="professional-record">
        {me.state === "idle" && <button type="button" className={button} onClick={loadMe} data-testid="professional-load">My professional record</button>}
        {me.state === "loading" && <Spinner label="Reading your professional record…" />}
        {(me.state === "error" || me.state === "forbidden") && (
          <ErrorNote title="Your professional record could not be loaded"
                     message={me.state === "forbidden" ? "The service refused this read." : me.error.status === 401 ? "Your session ended. Sign in again." : me.error.message}
                     requestId={me.state === "error" ? me.error.requestId : null} onRetry={loadMe} />
        )}
        {me.state === "ready" && <MyRecord view={me.view} onReload={loadMe} />}
      </div>

      <div className="mt-3 border-t border-wire-800 pt-3" data-testid="credential-review">
        {queue.state === "idle" && <button type="button" className={button} onClick={loadQueue} data-testid="review-load">Credential review queue</button>}
        {queue.state === "loading" && <Spinner label="Reading the review queue…" />}
        {queue.state === "forbidden" && <p className={small} data-testid="review-forbidden">The credential review queue is for designated credential reviewers only.</p>}
        {queue.state === "error" && <ErrorNote title="The review queue could not be loaded" message={queue.error.status === 401 ? "Your session ended. Sign in again." : queue.error.message} requestId={queue.error.requestId} onRetry={loadQueue} />}
        {queue.state === "ready" && (
          <div>
            <p className={small}>{queue.view.verification_note}</p>
            <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0" data-testid="review-list">
              {queue.view.credentials.map((c) => <ReviewItem key={c.credential_uid} c={c} onDone={loadQueue} />)}
            </ul>
            {queue.view.credentials.length === 0 && <p className={small} data-testid="review-empty">Nothing to review.</p>}
          </div>
        )}
      </div>
    </div>
  );
}

/** The section the workspace mounts for a selected building with a permanent identity. */
export function InspectionPanel({ wspId }: { wspId: string }) {
  return (
    <Section title="Inspections & professional verification">
      <Panel key={wspId} wspId={wspId} />
    </Section>
  );
}
