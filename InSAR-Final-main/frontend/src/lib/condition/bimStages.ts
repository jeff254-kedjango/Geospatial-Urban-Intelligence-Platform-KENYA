/**
 * M15 (H15-BIM): the BIM pipeline's stage ledger and georeference vocabulary, as the twin API returns them
 * (GET /v1/assets/{wsp_id}/bim — owner only; twin/bim/stages.py, twin/api/condition.py).
 *
 * The words are fixed by the API: an upload is not an import (`uploaded` vs `imported`), a conversion is not a correct
 * georeference (`georeference.status` is never "correct", "verified" or "accurate"; `accuracy_claim` is always
 * "none"). Residuals are MEASURED against the registered footprint and reported — not an accuracy claim.
 */
export type BimStageOutcome = "passed" | "failed" | "quarantined" | "skipped" | "not_run";

export interface BimStageReason { code?: string; message?: string; entity?: string; stage?: string }

export interface BimStageRecord {
  stage: string; seq: number; label?: string; outcome: BimStageOutcome | string; reasons?: BimStageReason[] | null;
  facts?: Record<string, unknown> | null; started_at?: string | null; duration_ms?: number | null;
  input_sha256?: string | null; output_sha256?: string | null;
}

export interface BimResiduals {
  centroid_offset_m?: number; hausdorff_m?: number; crs?: string; against?: string; model_outline?: string;
  method?: string; label?: string; registered_area_m2?: number; model_outline_area_m2?: number; overlap_area_m2?: number | null;
}

export interface BimGeoreference {
  status: "not_georeferenced" | "declared_unverified" | "residuals_measured" | string;
  accuracy_claim: "none" | string; method?: string | null; crs?: string | null; height_reference?: string | null;
  registered_footprint_check?: { distance_m?: number; tolerance_m?: number; within_tolerance?: boolean; registered_footprint?: boolean } | null;
  residuals?: BimResiduals | null; label?: string;
}

/** The M15 fields of a BIM product / upload answer (absent on records made before the staged pipeline). */
export interface BimPipelineFields {
  uploaded?: boolean; imported?: boolean; converted?: boolean; withdrawn?: boolean;
  stages?: BimStageRecord[] | null; ledger_intact?: boolean | null; ledger_note?: string | null;
  georeference?: BimGeoreference | null;
}

export const STAGE_TEXT: Record<string, string> = {
  intake: "Upload received",
  profiling: "File classified",
  format_detection: "Format detected",
  parsing: "Parsed and normalised",
  geometry: "Geometry validated",
  georeferencing: "Georeferenced",
  product: "3D Tiles built",
  persistence: "Recorded",
};

export const OUTCOME_TEXT: Record<string, string> = {
  passed: "passed", failed: "failed", quarantined: "quarantined", skipped: "skipped", not_run: "not run",
};

export const GEOREFERENCE_TEXT: Record<string, string> = {
  not_georeferenced: "Not georeferenced",
  declared_unverified: "Georeference declared by the file — not verified",
  residuals_measured: "Residuals measured against the registered footprint",
};

export const NOT_AN_ACCURACY_CLAIM = "not an accuracy claim";

const metres = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(2)} m` : "not measured");

/** "Centroid offset 0.42 m · Hausdorff distance 1.10 m (EPSG:32737) — measured against the registered footprint — not an accuracy claim" */
export function residualLine(g: BimGeoreference | null | undefined): string | null {
  const r = g?.residuals;
  if (!r) return null;
  return `Centroid offset ${metres(r.centroid_offset_m)} · Hausdorff distance ${metres(r.hausdorff_m)}`
    + `${r.crs ? ` (${r.crs})` : ""} — measured against the registered footprint — ${NOT_AN_ACCURACY_CLAIM}`;
}

export function firstFailedStage(stages: BimStageRecord[] | null | undefined): BimStageRecord | null {
  return (stages ?? []).find((s) => s.outcome === "failed" || s.outcome === "quarantined") ?? null;
}

export function stageReason(s: BimStageRecord): string | null {
  const r = (s.reasons ?? [])[0];
  return r ? (r.message ?? r.code ?? null) : null;
}

/** For the no-safety-claim checks: the negated disclaimer phrases that may contain the words, removed before scanning. */
export const NEGATED_DISCLAIMERS = [
  "not a safety guarantee",
  "not a safety certification, and never proof by itself that a building is structurally safe or unsafe",
  "not a safety certification",
  "never proof that a building is safe or unsafe",
  "never 'stable' or 'safe'",
  'never "safe" from the absence of a report',
  "never 'good' or 'safe'",
  "never good, stable or safe",
  "not a structural-safety certification",
];
export const SAFETY_WORDS = ["safe", "sound", "certified", "structurally"];

/** The safety words a text still contains once the allowed negated disclaimer phrases are removed. */
export function safetyClaims(text: string): string[] {
  let t = text.toLowerCase().replace(/[‘’]/g, "'");
  for (const phrase of NEGATED_DISCLAIMERS) t = t.split(phrase).join(" ");
  return SAFETY_WORDS.filter((w) => t.includes(w));
}
