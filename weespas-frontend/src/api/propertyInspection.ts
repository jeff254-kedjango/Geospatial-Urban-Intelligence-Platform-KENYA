// Inspections and inspecting professionals of a property's building, for its OWNER (M13) — the client of
// weespas/routers/property_inspection.py.
//
// The backend is the only authority: it decides who the owner is and which building the listing is linked to;
// the building registry decides who is assigned, whether a credential is verified and in force, and which
// evidence file may be read (every read is recorded there). This module only carries requests and answers.
// Errors keep their HTTP status and the backend's `{code, message}` (ConditionApiError of ./propertyCondition —
// one error type for the owner's building screens). A 401 goes through the one session-expired path of ./config.
import { API_BASE_URL, handleSessionExpired } from './config';
import { ConditionApiError, errorFromBody } from './propertyCondition';

// ── shapes (twin/api/inspection.py; texts in twin/inspection/contract.py) ────────────────────────────────

export interface InspectionFile {
  file_uid: string;
  category: string;              // site_photo | inspection_report | measurement_record
  data_class: string;            // C3 | C5
  sha256: string;                // recorded by the service when the file arrived
  bytes: number;
  media_type: string;            // image/jpeg | image/png | application/pdf | text/csv
  gps_source?: string;
  gps_distance_m?: number | null;
  location_check: string;
  location_label: string;
  flagged: boolean;
  uploaded_at?: string;
}

export interface InspectionEvent {
  state: string;
  actor_capacity: string;        // inspector | assigned_professional | credential_reviewer | owner
  reason: string;
  at: string;
  location_flags: number;
}

export interface InspectionCredential {
  profession: string;
  body: string;
  registration_number: string;
  expires_on: string;
  verified_at: string;
  verification_method: string;   // document_review | manual_register_lookup — a person's check
  reverify_by: string;
  in_force_now: boolean;
}

export interface Inspection {
  inspection_uid: string;
  credential_uid: string;
  credential: InspectionCredential;
  inspected_on: string;
  method: string;
  findings: string;
  scope: string;
  submitted_at: string;
  state: string;
  state_label: string;
  verified: boolean;
  location_flags: number;
  history: InspectionEvent[] | null;
  files: InspectionFile[] | null;
  development_data: boolean;
  development_label: string | null;
}

/** An assignment as the registry lists it for the owner. `state`, `withdrawn_at` and `credential` are shown when
 *  the registry returns them; without `state` it is derived from `in_force` and `valid_until`. */
export interface Assignment {
  assignment_uid: string;
  credential_uid: string;
  valid_until: string;
  scope: string;
  in_force: boolean;
  credential_in_force: boolean;
  state?: string;                // in_force | expired | withdrawn
  recorded_at?: string | null;
  withdrawn_at?: string | null;
  withdrawal_reason?: string | null;
  credential?: Partial<Pick<InspectionCredential, 'profession' | 'body' | 'registration_number'>> | null;
}

export interface InspectionsLinked {
  property_id: string;
  linked: true;
  link_status: string;
  configured: boolean;
  wsp_id: string;
  capacity: string;
  inspections: Inspection[];
  assignments: Assignment[] | null;
  gps_tolerance_m: number;
  evidence_states?: Record<string, string>;
  disclaimer: string;
  verification_note?: string;
  development_data: boolean;
  development_label: string | null;
  development_note?: string | null;
  max_assignment_days: number;
  audited?: boolean;
}

export interface InspectionsNotLinked {
  property_id: string;
  linked: false;
  link_status: string;
  not_linked: { code: string; message: string };
  configured: boolean;
}

export type InspectionsResponse = InspectionsLinked | InspectionsNotLinked;

export interface CredentialSummary {
  property_id: string;
  credential_uid: string;
  available: boolean;
  credential?: {
    profession?: string; body?: string; registration_number?: string; expires_on?: string; in_force?: boolean;
    verified_at?: string | null; verification_method?: string | null; reverify_by?: string | null; state?: string;
    development_data?: boolean;
  };
  development_data?: boolean | null;
  development_label?: string | null;
}

export type AssignmentRequest =
  | { action: 'assign' | 'renew'; credential_uid: string; scope: string; valid_until: string }
  | { action: 'withdraw'; credential_uid: string; reason: string };

export interface AssignmentResult {
  property_id: string;
  requested_action: 'assign' | 'renew' | 'withdraw';
  wsp_id?: string;
  assignment: { assignment_uid: string; action: string; valid_until: string | null; credential_uid: string; credential_in_force: boolean; development_data?: boolean };
  development_data?: boolean;
  development_label?: string | null;
  disclaimer?: string;
}

// ── transport ────────────────────────────────────────────────────────────────────────────────────────────

const NETWORK = "We couldn't reach Weespas. Check your connection and try again.";

async function send(token: string, path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      credentials: 'include',
      ...init,
      headers: { Authorization: `Bearer ${token}`, ...(init.body ? { 'Content-Type': 'application/json' } : {}) },
    });
  } catch {
    throw new ConditionApiError(0, 'network', NETWORK);
  }
  if (response.status === 401) handleSessionExpired(token);
  return response;
}

async function json<T>(token: string, path: string, init?: RequestInit): Promise<T> {
  const response = await send(token, path, init);
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw errorFromBody(response.status, body);
  return body as T;
}

const base = (propertyId: string) => `/properties/${encodeURIComponent(propertyId)}/inspections`;
const post = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) });

// ── routes ───────────────────────────────────────────────────────────────────────────────────────────────

export const getInspections = (token: string, propertyId: string) =>
  json<InspectionsResponse>(token, base(propertyId));

export const getCredentialSummary = (token: string, propertyId: string, credentialUid: string) =>
  json<CredentialSummary>(token, `${base(propertyId)}/credentials/${encodeURIComponent(credentialUid)}`);

export const postAssignment = (token: string, propertyId: string, request: AssignmentRequest) =>
  json<AssignmentResult>(token, `${base(propertyId)}/assignments`, post(request));

export const contestInspection = (token: string, propertyId: string, inspectionUid: string, reason: string) =>
  json<{ property_id: string; transition: { state: string; state_label?: string } }>(
    token, `${base(propertyId)}/${encodeURIComponent(inspectionUid)}/contest`, post({ reason }));

/** One evidence file's bytes (owner only; the read is recorded at the building registry). Never a URL to share:
 *  the caller checks the bytes against the recorded SHA-256 and shows them from a blob: URL of this page. */
export async function getEvidenceFile(token: string, propertyId: string, fileUid: string): Promise<ArrayBuffer> {
  const response = await send(token, `${base(propertyId)}/evidence/${encodeURIComponent(fileUid)}`);
  if (!response.ok) throw errorFromBody(response.status, await response.json().catch(() => null));
  return response.arrayBuffer();
}

/** A credential reference as the professional's record shows it (a 36-character identifier). */
export const CREDENTIAL_REFERENCE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
