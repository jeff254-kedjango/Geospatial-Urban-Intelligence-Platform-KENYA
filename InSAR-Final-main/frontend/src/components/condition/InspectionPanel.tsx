/**
 * "Inspections & professional verification" of a selected permanent identity (M13; PE/twin/api/inspection.py).
 *
 *   Inspections         read ONLY on an explicit action: an AUDITED read that the building owner, a professional
 *                       assigned to the building and a designated credential reviewer may make; everyone else gets a
 *                       neutral note. Each inspection shows its evidence state, the credential and verification it rests
 *                       on, and every file with its SHA-256 and the location check (a photo more than 100 m from the
 *                       building is FLAGGED). The actions offered follow the capacity the service answered with — the
 *                       database decides; a refusal is shown as such.
 *   Submit              an assigned professional with a verified credential submits an inspection with its files.
 *   My professional record / Record a credential
 *                       any signed-in account records its own credential claim with its document; it stays pending
 *                       until a designated reviewer verifies it (never automatic: no professional register is queried).
 *   Credential review   a designated reviewer verifies, rejects or suspends credentials (never their own).
 *
 * Nothing here is a structural-safety certification. Development records carry "Development data".
 */
import { useState } from "react";
import { fileToBase64, inspectionApi, type CredentialSummary, type InspectionRecord, type InspectionsView, type ProfessionalView } from "../../lib/inspectionApi";
import { TwinApiError } from "../../lib/twinApi";
import { Chip, ErrorNote, Section, Spinner, when } from "../identity/ui";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan disabled:opacity-50";
const input = "w-full rounded border border-wire-700 bg-transparent px-2 py-1 text-xs text-slate-200";
const labelCls = "mt-2 block text-[11px] text-slate-400";
export const INSPECTIONS_FORBIDDEN_NOTE = "Inspections are shown to the building owner, to professionals assigned to the building and to designated credential reviewers only.";

const asError = (err: unknown, fallback: string) => (err instanceof TwinApiError ? err : new TwinApiError(0, "error", fallback));
const today = () => new Date().toISOString().slice(0, 10);
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);
const newKey = () => `insp-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

type Load<T> = { state: "idle" } | { state: "loading" } | { state: "forbidden" } | { state: "error"; error: TwinApiError } | { state: "ready"; view: T };

function credentialState(c: CredentialSummary): string {
  if (c.in_force) return `Verified (${c.latest_review?.method === "manual_register_lookup" ? "register looked up by hand" : "document reviewed"}) — re-verify by ${c.latest_review?.reverify_by}`;
  if (!c.latest_review) return "Pending verification by a designated reviewer";
  return `Not in force: ${c.latest_review.decision}`;
}

/** The last recorded decision on a credential — who decided is never shown; the reason and the time are (the record is append-only). */
function LatestReview({ c }: { c: CredentialSummary }) {
  const r = c.latest_review;
  if (!r) return null;
  return (
    <p className={`${small} mt-1`} data-testid="credential-latest-review" data-decision={r.decision}>
      Last decision: {r.decision} by a designated reviewer ({r.method === "manual_register_lookup" ? "register looked up by hand" : "document reviewed"} — a person's check, not an automatic register query) on {when(r.at)}. Reason: {r.reason}
    </p>
  );
}

const hex = (buf: ArrayBuffer) => Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, "0")).join("");

/** One supporting document of a credential: fetched on an explicit action (an AUDITED read), re-hashed in the browser and
 *  compared with the SHA-256 the service recorded at upload, then offered as a download. Nothing is fetched before the click. */
function CredentialDocument({ d }: { d: NonNullable<CredentialSummary["documents"]>[number] }) {
  const [state, setState] = useState<{ s: "idle" } | { s: "busy" } | { s: "ok"; url: string; bytes: number; match: boolean } | { s: "error"; error: TwinApiError }>({ s: "idle" });
  const open = () => {
    setState({ s: "busy" });
    inspectionApi.file(`/v1/evidence/${encodeURIComponent(d.file_uid)}`)
      .then(async (blob) => {
        const digest = hex(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()));
        setState({ s: "ok", url: URL.createObjectURL(blob), bytes: blob.size, match: digest === d.sha256 });
      })
      .catch((err) => setState({ s: "error", error: asError(err, "The document could not be read") }));
  };
  return (
    <li className="flex flex-wrap items-center gap-1" data-testid="review-document" data-file={d.file_uid}>
      <span className="text-slate-300">Supporting document ({d.media_type}, {d.bytes} bytes)</span>
      <code className="text-[10px] text-slate-400" title={d.sha256}>sha256 {d.sha256.slice(0, 12)}…</code>
      {state.s !== "ok" && <button type="button" className={button} disabled={state.s === "busy"} onClick={open} data-testid="review-document-open">{state.s === "busy" ? "Reading…" : "Open document (recorded)"}</button>}
      {state.s === "ok" && (
        <span data-testid="review-document-checked" data-match={state.match ? "true" : "false"}>
          <Chip tone={state.match ? "green" : "red"}>{state.match ? "matches the SHA-256 recorded at upload" : "DOES NOT match the recorded SHA-256"}</Chip>{" "}
          <a className="text-signal-cyan underline" href={state.url} download={`credential-document-${d.file_uid}`}>Save ({state.bytes} bytes)</a>
        </span>
      )}
      {state.s === "error" && <span className="text-signal-red" role="alert" data-testid="review-document-error">{state.error.message}</span>}
    </li>
  );
}

function Reason({ id, value, onChange }: { id: string; value: string; onChange: (v: string) => void }) {
  return (
    <>
      <label htmlFor={id} className={labelCls}>Reason (recorded)</label>
      <input id={id} className={input} value={value} onChange={(e) => onChange(e.target.value)} data-testid={id} />
    </>
  );
}

function InspectionItem({ ins, capacity, onChanged }: { ins: InspectionRecord; capacity: InspectionsView["capacity"]; onChanged: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<TwinApiError | null>(null);
  const act = (to: string) => {
    setBusy(true); setError(null);
    inspectionApi.transition(ins.inspection_uid, to, reason.trim() || "recorded in the twin workbench")
      .then(() => { setReason(""); onChanged(); })
      .catch((err) => setError(asError(err, "The change was not recorded")))
      .finally(() => setBusy(false));
  };
  const offers: { to: string; label: string }[] = [];
  if (capacity === "credential_reviewer" && (ins.state === "submitted" || ins.state === "contested")) offers.push({ to: "under_review", label: "Take under review" });
  if (capacity === "credential_reviewer" && (ins.state === "submitted" || ins.state === "under_review")) offers.push({ to: "rejected", label: "Reject" });
  if (capacity === "assigned_professional" && ins.state === "under_review") offers.push({ to: "professionally_verified", label: "Attest: professionally verified" });
  if (capacity === "owner" && ins.state === "professionally_verified") offers.push({ to: "contested", label: "Contest" });
  return (
    <li className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="inspection-item" data-state={ins.state} data-uid={ins.inspection_uid}>
      <div className="flex flex-wrap items-center gap-1">
        <Chip tone={ins.verified ? "green" : ins.state === "rejected" ? "red" : "amber"}>{ins.state_label}</Chip>
        {ins.development_data && <Chip tone="amber">{ins.development_label ?? "Development data"}</Chip>}
        {ins.location_flags > 0 && <span data-testid="inspection-flagged"><Chip tone="red">{ins.location_flags} location flag{ins.location_flags > 1 ? "s" : ""}</Chip></span>}
      </div>
      <p className="m-0 mt-1 text-slate-300">{ins.method.replace(/_/g, " ")} on {ins.inspected_on} · scope: {ins.scope}</p>
      <p className="m-0 mt-1 leading-relaxed text-slate-200" data-testid="inspection-findings">{ins.findings}</p>
      <p className={`${small} mt-1`} data-testid="inspection-credential">
        {ins.credential.profession.replace(/_/g, " ")} · {ins.credential.body} · reg. {ins.credential.registration_number} · verified {when(ins.credential.verified_at)} by {ins.credential.verification_method.replace(/_/g, " ")}
        {ins.credential.in_force_now ? "" : " · credential NOT in force now"}
      </p>
      <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="inspection-files">
        {ins.files.map((f) => (
          <li key={f.file_uid} className="flex flex-wrap items-center gap-1" data-testid="inspection-file" data-category={f.category} data-location={f.location_check}>
            <span className="text-slate-300">{f.category.replace(/_/g, " ")} ({f.data_class})</span>
            <code className="text-[10px] text-slate-400" title={f.sha256}>sha256 {f.sha256.slice(0, 12)}…</code>
            {f.flagged ? <Chip tone="red">{f.location_label}</Chip> : <span className={small}>{f.location_label}</span>}
          </li>
        ))}
      </ul>
      {offers.length > 0 && (
        <div className="mt-2">
          <Reason id={`inspection-reason-${ins.inspection_uid}`} value={reason} onChange={setReason} />
          <div className="mt-1 flex flex-wrap gap-1">
            {offers.map((o) => (
              <button key={o.to} type="button" className={button} disabled={busy} onClick={() => act(o.to)} data-testid={`inspection-${o.to}`}>{o.label}</button>
            ))}
          </div>
        </div>
      )}
      {error && <p className="m-0 mt-1 text-signal-red" role="alert" data-testid="inspection-action-error">{error.message}</p>}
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<TwinApiError | null>(null);
  const [key] = useState(newKey);
  if (usable.length === 0) return <p className={small} data-testid="inspection-submit-no-credential">You need a verified credential in force to submit an inspection.</p>;
  const submit = async () => {
    setBusy(true); setError(null);
    try {
      const files = [
        ...(await Promise.all(photos.map(async (f) => ({ category: "site_photo", content_base64: await fileToBase64(f) })))),
        ...(report ? [{ category: "inspection_report", content_base64: await fileToBase64(report) }] : []),
      ];
      await inspectionApi.submit({ wsp_id: wspId, credential_uid: cred, inspected_on: date, method, findings, scope, idempotency_key: key, files });
      onDone();
    } catch (err) {
      setError(asError(err, "The inspection was not recorded"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="mt-2 rounded border border-wire-800 px-2 py-1.5" data-testid="inspection-submit" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <p className="m-0 text-xs font-semibold text-slate-200">Submit an inspection</p>
      <label htmlFor="insp-cred" className={labelCls}>Credential</label>
      <select id="insp-cred" className={input} value={cred} onChange={(e) => setCred(e.target.value)}>
        {usable.map((c) => <option key={c.credential_uid} value={c.credential_uid}>{c.body} · {c.registration_number}</option>)}
      </select>
      <label htmlFor="insp-method" className={labelCls}>Method</label>
      <select id="insp-method" className={input} value={method} onChange={(e) => setMethod(e.target.value)} data-testid="inspection-method">
        {["visual_external", "visual_internal", "non_destructive_testing", "measured_survey", "document_review"].map((m) => <option key={m} value={m}>{m.replace(/_/g, " ")}</option>)}
      </select>
      <label htmlFor="insp-date" className={labelCls}>Date of inspection</label>
      <input id="insp-date" type="date" className={input} value={date} max={today()} onChange={(e) => setDate(e.target.value)} />
      <label htmlFor="insp-findings" className={labelCls}>Findings (what you observed)</label>
      <textarea id="insp-findings" className={input} rows={3} value={findings} onChange={(e) => setFindings(e.target.value)} data-testid="inspection-findings-input" />
      <label htmlFor="insp-scope" className={labelCls}>Scope</label>
      <input id="insp-scope" className={input} value={scope} onChange={(e) => setScope(e.target.value)} data-testid="inspection-scope-input" />
      <label htmlFor="insp-photos" className={labelCls}>Site photos (JPEG / PNG; the position is read from the photo)</label>
      <input id="insp-photos" type="file" multiple accept="image/jpeg,image/png" className="text-xs text-slate-300" onChange={(e) => setPhotos(Array.from(e.target.files ?? []))} data-testid="inspection-photos" />
      <label htmlFor="insp-report" className={labelCls}>Inspection report (PDF)</label>
      <input id="insp-report" type="file" accept="application/pdf" className="text-xs text-slate-300" onChange={(e) => setReport(e.target.files?.[0] ?? null)} data-testid="inspection-report" />
      <p className={`${small} mt-1`}>Every file is hashed (SHA-256) by the service when it arrives.</p>
      <button type="submit" className={`${button} mt-2`} disabled={busy || (photos.length === 0 && !report)} data-testid="inspection-submit-button">{busy ? "Submitting…" : "Submit inspection"}</button>
      {error && <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="inspection-submit-error">{error.message}</p>}
    </form>
  );
}

function CredentialForm({ onDone }: { onDone: () => void }) {
  const [profession, setProfession] = useState("structural_engineer");
  const [body, setBody] = useState("");
  const [number, setNumber] = useState("");
  const [expires, setExpires] = useState(inDays(365));
  const [doc, setDoc] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<TwinApiError | null>(null);
  const submit = async () => {
    if (!doc) return;
    setBusy(true); setError(null);
    try {
      await inspectionApi.recordCredential({ profession, body, registration_number: number, expires_on: expires, document: { content_base64: await fileToBase64(doc) } });
      onDone();
    } catch (err) {
      setError(asError(err, "The credential was not recorded"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="mt-2 rounded border border-wire-800 px-2 py-1.5" data-testid="credential-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      <p className="m-0 text-xs font-semibold text-slate-200">Record a credential</p>
      <label htmlFor="cred-prof" className={labelCls}>Profession</label>
      <select id="cred-prof" className={input} value={profession} onChange={(e) => setProfession(e.target.value)}>
        {["civil_engineer", "structural_engineer", "geotechnical_engineer", "architect", "quantity_surveyor", "building_surveyor", "other"].map((p) => <option key={p} value={p}>{p.replace(/_/g, " ")}</option>)}
      </select>
      <label htmlFor="cred-body" className={labelCls}>Professional body</label>
      <input id="cred-body" className={input} value={body} onChange={(e) => setBody(e.target.value)} data-testid="credential-body" />
      <label htmlFor="cred-number" className={labelCls}>Registration number</label>
      <input id="cred-number" className={input} value={number} onChange={(e) => setNumber(e.target.value)} data-testid="credential-number" />
      <label htmlFor="cred-expires" className={labelCls}>Expires on</label>
      <input id="cred-expires" type="date" className={input} value={expires} min={today()} onChange={(e) => setExpires(e.target.value)} />
      <label htmlFor="cred-doc" className={labelCls}>Registration document (PDF / image)</label>
      <input id="cred-doc" type="file" accept="application/pdf,image/jpeg,image/png" className="text-xs text-slate-300" onChange={(e) => setDoc(e.target.files?.[0] ?? null)} data-testid="credential-document" />
      <button type="submit" className={`${button} mt-2`} disabled={busy || !doc} data-testid="credential-submit">{busy ? "Recording…" : "Record credential"}</button>
      {error && <p className="m-0 mt-1 text-xs text-signal-red" role="alert" data-testid="credential-error">{error.message}</p>}
    </form>
  );
}

function ReviewItem({ c, onDone }: { c: CredentialSummary; onDone: () => void }) {
  const [method, setMethod] = useState("document_review");
  const [reverify, setReverify] = useState(c.expires_on < inDays(365) ? c.expires_on : inDays(365));
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<TwinApiError | null>(null);
  const decide = (decision: string) => {
    setBusy(true); setError(null);
    inspectionApi.reviewCredential(c.credential_uid, { decision, method, reason: reason.trim() || `${decision} in the twin workbench`, ...(decision === "verified" ? { reverify_by: reverify } : {}) })
      .then(onDone).catch((err) => setError(asError(err, "The decision was not recorded"))).finally(() => setBusy(false));
  };
  return (
    <li className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="review-item" data-uid={c.credential_uid}>
      <div className="flex flex-wrap items-center gap-1">
        <span className="font-semibold text-slate-200">{c.profession.replace(/_/g, " ")}</span>
        <span className="text-slate-300">{c.body} · reg. {c.registration_number} · expires {c.expires_on}</span>
        {c.development_data && <Chip tone="amber">Development data</Chip>}
      </div>
      <p className={`${small} mt-1`} data-testid="review-state">{credentialState(c)}</p>
      <LatestReview c={c} />
      {c.documents && c.documents.length > 0 && (
        <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="review-documents">
          {c.documents.map((d) => <CredentialDocument key={d.file_uid} d={d} />)}
        </ul>
      )}
      {c.documents && c.documents.length === 0 && <p className={`${small} mt-1`} data-testid="review-no-document">No supporting document is recorded with this credential.</p>}
      <label htmlFor={`rv-method-${c.credential_uid}`} className={labelCls}>How you checked it</label>
      <select id={`rv-method-${c.credential_uid}`} className={input} value={method} onChange={(e) => setMethod(e.target.value)}>
        <option value="document_review">I reviewed the registration document</option>
        <option value="manual_register_lookup">I looked the registration up in the public register by hand</option>
      </select>
      <label htmlFor={`rv-reverify-${c.credential_uid}`} className={labelCls}>Re-verify by</label>
      <input id={`rv-reverify-${c.credential_uid}`} type="date" className={input} value={reverify} max={c.expires_on} onChange={(e) => setReverify(e.target.value)} />
      <Reason id={`review-reason-${c.credential_uid}`} value={reason} onChange={setReason} />
      <div className="mt-1 flex flex-wrap gap-1">
        <button type="button" className={button} disabled={busy} onClick={() => decide("verified")} data-testid="review-verify">Verify</button>
        <button type="button" className={button} disabled={busy} onClick={() => decide("rejected")} data-testid="review-reject">Reject</button>
        {c.in_force && <button type="button" className={button} disabled={busy} onClick={() => decide("suspended")} data-testid="review-suspend">Suspend</button>}
      </div>
      {error && <p className="m-0 mt-1 text-signal-red" role="alert" data-testid="review-error">{error.message}</p>}
    </li>
  );
}

function useLoad<T>(fetcher: () => Promise<T>): [Load<T>, () => void] {
  const [s, set] = useState<Load<T>>({ state: "idle" });
  const load = () => {
    set({ state: "loading" });
    fetcher().then((view) => set({ state: "ready", view }))
      .catch((err) => { const e = asError(err, "The records could not be read"); set(e.forbidden ? { state: "forbidden" } : { state: "error", error: e }); });
  };
  return [s, load];
}

function Panel({ wspId }: { wspId: string }) {
  const [ins, loadIns] = useLoad<InspectionsView>(() => inspectionApi.inspections(wspId));
  const [me, loadMe] = useLoad<ProfessionalView>(() => inspectionApi.me());
  const [queue, loadQueue] = useLoad<ProfessionalView>(() => inspectionApi.reviewQueue());
  const [showCredentialForm, setShowCredentialForm] = useState(false);
  const openInspections = () => { loadIns(); loadMe(); };
  return (
    <div data-testid="inspection-panel" data-wsp={wspId}>
      <div data-testid="inspections" data-capacity={ins.state === "ready" ? ins.view.capacity : ""}>
        {ins.state === "idle" && (
          <>
            <button type="button" className={button} onClick={openInspections} data-testid="inspections-load">Show inspections</button>
            <p className={`${small} mt-1`}>For the owner, assigned professionals and designated reviewers. Each request is recorded.</p>
          </>
        )}
        {ins.state === "loading" && <Spinner label="Asking for the inspections…" />}
        {ins.state === "forbidden" && <p className="m-0 rounded border border-wire-600 px-2 py-1.5 text-xs leading-relaxed text-slate-300" data-testid="inspections-forbidden">{INSPECTIONS_FORBIDDEN_NOTE}</p>}
        {ins.state === "error" && <ErrorNote title="The inspections could not be loaded" message={ins.error.message} requestId={ins.error.requestId} onRetry={openInspections} />}
        {ins.state === "ready" && (
          <div>
            <div className="flex flex-wrap items-center gap-1">
              <Chip tone="cyan">{ins.view.capacity.replace(/_/g, " ")}</Chip>
              {ins.view.development_data && <span data-testid="inspections-development-data"><Chip tone="amber">{ins.view.development_label ?? "Development data"}</Chip></span>}
            </div>
            <p className={`${small} mt-1`} data-testid="inspections-disclaimer">{ins.view.disclaimer}</p>
            <p className={`${small} mt-1`}>Audited read — this view was recorded. Photos more than {ins.view.gps_tolerance_m} m from the building are flagged.</p>
            <ul className="m-0 mt-2 flex list-none flex-col gap-1.5 p-0" data-testid="inspection-list">
              {ins.view.inspections.map((i) => <InspectionItem key={i.inspection_uid} ins={i} capacity={ins.view.capacity} onChanged={openInspections} />)}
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
        {me.state === "error" && <ErrorNote title="Your professional record could not be loaded" message={me.error.message} requestId={me.error.requestId} onRetry={loadMe} />}
        {me.state === "ready" && (
          <div>
            <p className="m-0 text-xs font-semibold text-slate-200">My credentials</p>
            <ul className="m-0 mt-1 flex list-none flex-col gap-1 p-0" data-testid="my-credentials">
              {me.view.credentials.map((c) => (
                <li key={c.credential_uid} className="text-xs text-slate-300" data-testid="my-credential" data-in-force={c.in_force ? "true" : "false"}>
                  {c.body} · reg. {c.registration_number} — {credentialState(c)}
                  {c.development_data && <> <Chip tone="amber">Development data</Chip></>}
                  <LatestReview c={c} />
                </li>
              ))}
            </ul>
            {me.view.credentials.length === 0 && <p className={small}>No credential recorded.</p>}
            <p className={`${small} mt-1`}>{me.view.verification_note}</p>
            {!showCredentialForm && <button type="button" className={`${button} mt-2`} onClick={() => setShowCredentialForm(true)} data-testid="credential-open">Record a credential</button>}
            {showCredentialForm && <CredentialForm onDone={() => { setShowCredentialForm(false); loadMe(); }} />}
          </div>
        )}
      </div>

      <div className="mt-3 border-t border-wire-800 pt-3" data-testid="credential-review">
        {queue.state === "idle" && <button type="button" className={button} onClick={loadQueue} data-testid="review-load">Credential review queue</button>}
        {queue.state === "loading" && <Spinner label="Reading the review queue…" />}
        {queue.state === "forbidden" && <p className={small} data-testid="review-forbidden">The credential review queue is for designated credential reviewers only.</p>}
        {queue.state === "error" && <ErrorNote title="The review queue could not be loaded" message={queue.error.message} requestId={queue.error.requestId} onRetry={loadQueue} />}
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
