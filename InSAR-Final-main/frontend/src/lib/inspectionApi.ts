/**
 * M13 — professional credentials and inspection evidence in the twin API (PE/twin/api/inspection.py; texts in
 * PE/twin/inspection/contract.py). The DATABASE decides who may do what; a 403 here is the answer everyone outside the
 * access matrix gets, not a fault.
 */
import { twinCall, twinFetch, twinUrl } from "./twinApi";

export interface InspectionFile {
  file_uid: string; category: string; data_class: string; sha256: string; bytes: number; media_type: string;
  gps_source: string; gps_distance_m: number | null; location_check: string; location_label: string; flagged: boolean;
  uploaded_at: string; href: string;
}
export interface InspectionEvent { state: string; actor_capacity: string; reason: string; at: string; location_flags: number }
export interface InspectionRecord {
  inspection_uid: string; wsp_id: string;
  /** null for an inspection that is not the caller's own when the caller is an assigned professional (twin 0031). */
  inspector_subject: string | null;
  /** Whether the signed-in account made this inspection (twin 0031; absent on an older service). */
  inspector_is_caller?: boolean;
  credential_uid: string;
  credential: { profession: string; body: string; registration_number: string; expires_on: string; verified_at: string;
                verification_method: string; reverify_by: string; in_force_now: boolean };
  inspected_on: string; method: string; findings: string; scope: string; submitted_at: string;
  state: string; state_label: string; verified: boolean; location_flags: number;
  history: InspectionEvent[] | null;
  files: InspectionFile[]; development_data: boolean; development_label: string | null;
}
export interface InspectionsView {
  contract: string; wsp_id: string; capacity: "owner" | "assigned_professional" | "credential_reviewer";
  inspections: InspectionRecord[]; gps_tolerance_m: number; disclaimer: string; verification_note: string;
  development_data: boolean; development_label: string | null; audited: boolean;
  /** state → the label the service words it with (contract.py EVIDENCE_STATE_LABELS). */
  evidence_states?: Record<string, string>;
}
export interface CredentialSummary {
  credential_uid: string; subject: string; profession: string; body: string; registration_number: string; expires_on: string;
  in_force: boolean; development_data: boolean; recorded_at?: string;
  latest_review: { decision: string; method: string; reason: string; reverify_by: string | null; at: string; review_uid?: string } | null;
  documents: { file_uid: string; sha256: string; bytes: number; media_type: string }[] | null;
}
/** An assignment of the signed-in professional. The service lists those IN FORCE; `state` / `withdrawn_at` are shown
 *  when a later service version also returns ended ones. */
export interface MyAssignment {
  assignment_uid: string; wsp_id: string; valid_until: string; scope: string; credential_uid: string;
  valid_from?: string | null; state?: "in_force" | "expired" | "withdrawn" | string; withdrawn_at?: string | null;
}
export interface MyInspection { inspection_uid: string; wsp_id: string; state: string; state_label: string; inspected_on?: string; submitted_at?: string }
export interface ProfessionalView {
  credentials: CredentialSummary[]; disclaimer: string; verification_note: string;
  assignments?: MyAssignment[];
  inspections?: MyInspection[];
  professions?: string[]; methods?: string[]; decisions?: string[];
}
export interface UploadFile { category: string; content_base64: string; sha256?: string }

const post = async <T,>(path: string, body: unknown) => (await twinCall<T>("POST", path, { body })).data;
const get = async <T,>(path: string, headers?: Record<string, string>) => (await twinCall<T>("GET", path, { headers })).data;

export const inspectionApi = {
  /** [owner | assigned professional | designated reviewer] — an AUDITED read: asked for on an explicit action only. */
  inspections: (wspId: string) => get<InspectionsView>(`/v1/assets/${encodeURIComponent(wspId)}/inspections`),
  me: () => get<ProfessionalView>("/v1/professional/me"),
  reviewQueue: () => get<ProfessionalView>("/v1/professional/review-queue"),
  recordCredential: (input: { profession: string; body: string; registration_number: string; expires_on: string; document: { content_base64: string } }) =>
    post<{ credential: { credential_uid: string; status: string } }>("/v1/professional/credentials", input),
  /** `if_latest_review`: the decision this one was taken on — a stale one answers 409 (another reviewer decided meanwhile). */
  reviewCredential: (uid: string, input: { decision: string; method: string; reason: string; reverify_by?: string; if_latest_review?: string }) =>
    post<{ review: { decision: string; in_force: boolean } }>(`/v1/professional/credentials/${encodeURIComponent(uid)}/reviews`, input),
  submit: (input: { wsp_id: string; credential_uid: string; inspected_on: string; method: string; findings: string; scope: string;
                    idempotency_key: string; files: UploadFile[] }) =>
    post<{ inspection: { inspection_uid: string; files?: InspectionFile[]; replay?: boolean } }>("/v1/inspections", input),   // a replay is the SAME inspection: success
  transition: (uid: string, to: string, reason: string) =>
    post<{ transition: { state: string; state_label: string } }>(`/v1/inspections/${encodeURIComponent(uid)}/transitions`, { to, reason }),
  /** One evidence file's bytes (audited; checked by the API against the SHA-256 recorded at upload). `breakGlass`: a
   *  credential reviewer's read of a C3 photo — the database requires the stated reason and records the read with it. */
  file: async (href: string, opts?: { breakGlass?: boolean; reason?: string }): Promise<Blob> => {
    const reason = headerText(opts?.reason);
    return (await twinFetch(twinUrl(`${href}${opts?.breakGlass ? "?break_glass=true" : ""}`), undefined,
                            reason ? { "X-Access-Reason": reason } : undefined)).blob();
  },
};

/** A value for an HTTP header: one line of printable Latin-1 (fetch refuses anything else), at most 280 characters. */
export function headerText(value: string | undefined): string {
  return (value ?? "").replace(/[^\x20-\x7e\xa0-\xff]/g, " ").replace(/\s+/g, " ").trim().slice(0, 280);
}

/** A File as base64 (the API reads the media type from the bytes and computes the SHA-256 itself). */
export function fileToBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(r.error ?? new Error("the file could not be read"));
    r.onload = () => {
      const s = String(r.result ?? "");
      resolve(s.slice(s.indexOf(",") + 1));
    };
    r.readAsDataURL(file);
  });
}
