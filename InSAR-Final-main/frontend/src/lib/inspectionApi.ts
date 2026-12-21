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
export interface InspectionRecord {
  inspection_uid: string; wsp_id: string; inspector_subject: string; credential_uid: string;
  credential: { profession: string; body: string; registration_number: string; expires_on: string; verified_at: string;
                verification_method: string; reverify_by: string; in_force_now: boolean };
  inspected_on: string; method: string; findings: string; scope: string; submitted_at: string;
  state: string; state_label: string; verified: boolean; location_flags: number;
  history: { state: string; actor_capacity: string; reason: string; at: string; location_flags: number }[];
  files: InspectionFile[]; development_data: boolean; development_label: string | null;
}
export interface InspectionsView {
  contract: string; wsp_id: string; capacity: "owner" | "assigned_professional" | "credential_reviewer";
  inspections: InspectionRecord[]; gps_tolerance_m: number; disclaimer: string; verification_note: string;
  development_data: boolean; development_label: string | null; audited: boolean;
}
export interface CredentialSummary {
  credential_uid: string; subject: string; profession: string; body: string; registration_number: string; expires_on: string;
  in_force: boolean; development_data: boolean;
  latest_review: { decision: string; method: string; reason: string; reverify_by: string | null; at: string } | null;
  documents: { file_uid: string; sha256: string; bytes: number; media_type: string }[] | null;
}
export interface ProfessionalView {
  credentials: CredentialSummary[]; disclaimer: string; verification_note: string;
  assignments?: { assignment_uid: string; wsp_id: string; valid_until: string; scope: string; credential_uid: string }[];
  inspections?: { inspection_uid: string; wsp_id: string; state: string; state_label: string }[];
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
  reviewCredential: (uid: string, input: { decision: string; method: string; reason: string; reverify_by?: string }) =>
    post<{ review: { decision: string; in_force: boolean } }>(`/v1/professional/credentials/${encodeURIComponent(uid)}/reviews`, input),
  submit: (input: { wsp_id: string; credential_uid: string; inspected_on: string; method: string; findings: string; scope: string;
                    idempotency_key: string; files: UploadFile[] }) =>
    post<{ inspection: { inspection_uid: string; files: InspectionFile[] } }>("/v1/inspections", input),
  transition: (uid: string, to: string, reason: string) =>
    post<{ transition: { state: string; state_label: string } }>(`/v1/inspections/${encodeURIComponent(uid)}/transitions`, { to, reason }),
  /** One evidence file's bytes (audited; checked by the API against the SHA-256 recorded at upload). */
  file: async (href: string): Promise<Blob> => (await twinFetch(twinUrl(href))).blob(),
};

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
