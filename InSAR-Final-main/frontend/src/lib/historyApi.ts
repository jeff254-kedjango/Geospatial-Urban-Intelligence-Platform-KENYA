/**
 * M15 — the 4D twin and integrated risk in the twin API (PE/twin/api/app.py; PE/twin/history; PE/twin/risk).
 * Two times, never conflated: `valid_at` — the instant the facts describe; `known_at` — the instant of belief.
 */
import { twinCall } from "./twinApi";

export interface HistoryEvent {
  at: string; kind: string; ref: string; attribute: string | null; value: unknown; unit: string | null;
  valid_from: string | null; valid_to: string | null; provenance_uid: string | null; origin_class: string | null;
  evidence_state: string | null;
}
export interface HistoryAnswer { wsp_id: string; contract: string; events: HistoryEvent[]; count: number; truncated: boolean; note: string; limits: string[] }
export interface StateAttribute {
  attribute: string; value: unknown; unit: string; precedence_tier: number; has_conflict: boolean; live_assertions: number;
  evidence_state: string; origin_class: string; valid_from: string | null; valid_to: string | null; recorded_at: string;
  confidence: number | "UNKNOWN"; assertion_uid: string; rests_on_simulation: boolean | null;
}
export interface StateAnswer {
  wsp_id: string; contract: string; as_of: { valid_at: string; known_at: string };
  identity: { wsp_id: string; kind: string; state: string; issued_at: string; ended_by: { event_type: string } | null };
  geometry: { version: number; area_m2: number; geometry_sha256: string; valid_from: string | null; recorded_at: string } | null;
  attributes: StateAttribute[]; note: string; limits: string[];
}
export interface CompareAnswer {
  wsp_id: string; known_at: string; from_valid_at: string; to_valid_at: string;
  identity: { from: string; to: string };
  geometry: { change: string; from_version?: number; to_version?: number; area_m2_delta?: number };
  attributes: { attribute: string; change: string; from: { value: unknown; unit: string } | null; to: { value: unknown; unit: string } | null }[];
  note: string;
}
export interface RiskInput {
  input: string; title: string; source_milestone: string; scope: string; coverage_state: string; value_status: string;
  assessed: boolean; method: string; detail: string; observed: { from: string | null; to: string | null };
  development_data: boolean; dependency: string | null; missing_because: string | null;
}
export interface RiskAnswer {
  wsp_id: string; contract: string; model_version: string; composite_state: "not_assessable" | "incomplete" | "screening_complete";
  composite_label: string; inputs_assessed: number; inputs_total: number; inputs: RiskInput[];
  county: { code: string; name: string } | null; disclaimer: string; composition_rule: string; development_data: boolean;
}

const enc = encodeURIComponent;
const get = async <T,>(path: string, query?: Record<string, string>) => (await twinCall<T>("GET", path, { query })).data;
const opt = (o: Record<string, string | null | undefined>) =>
  Object.fromEntries(Object.entries(o).filter(([, v]) => v)) as Record<string, string>;

export const historyApi = {
  history: (wspId: string) => get<HistoryAnswer>(`/v1/assets/${enc(wspId)}/history`),
  state: (wspId: string, validAt?: string | null, knownAt?: string | null) =>
    get<StateAnswer>(`/v1/assets/${enc(wspId)}/state`, opt({ valid_at: validAt, known_at: knownAt })),
  compare: (wspId: string, from: string, to: string, knownAt?: string | null) =>
    get<CompareAnswer>(`/v1/assets/${enc(wspId)}/compare`, opt({ from_valid_at: from, to_valid_at: to, known_at: knownAt })),
  integratedRisk: (wspId: string) => get<RiskAnswer>(`/v1/assets/${enc(wspId)}/integrated-risk`),
};

/** A datetime-local value ("2024-03-01T12:00") as an ISO instant in UTC, or null when empty. */
export function localToIso(v: string): string | null {
  if (!v) return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}
