/**
 * The owner's BIM model record (GET /v1/assets/{wsp_id}/bim — owner only, audited) and, on an explicit click, its
 * geometry (the audited tile route: tileset.json, shell.glb, interior.glb), drawn by BimModelPreview. Nothing of the
 * geometry is fetched before the click, and it is fetched once: hiding and showing again reuses what was read.
 */
import { useEffect, useRef, useState } from "react";
import { BIM_CONTENT, parseBimGlb, readBimTileset, wireframe, type BimClass, type BimTileset, type BimWire } from "../../lib/condition/bimGlb";
import {
  GEOREFERENCE_TEXT, OUTCOME_TEXT, STAGE_TEXT, firstFailedStage, residualLine, stageReason,
  type BimPipelineFields, type BimStageRecord,
} from "../../lib/condition/bimStages";
import { TwinApiError, twinApi, type BimProduct, type BimView } from "../../lib/twinApi";
import { Chip, ErrorNote, Spinner, when } from "../identity/ui";
import { BimModelPreview } from "./BimModelPreview";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";
const STATUS_TONE: Record<string, "green" | "red" | "amber" | "neutral"> = { accepted: "green", rejected: "red", quarantined: "amber", withdrawn: "neutral" };

function storeys(v: unknown): string {
  return Array.isArray(v) ? String(v.length) : typeof v === "number" ? String(v) : "not stated";
}
const count = (v: unknown) => (typeof v === "number" ? String(v) : "not stated");

type Model = { state: "idle" } | { state: "loading" } | { state: "ready"; wires: BimWire[]; tileset: BimTileset } | { state: "error"; message: string; requestId: string | null };

/** tileset.json, then every GLB it references (shell always; interior when the product has one). */
export async function loadBimModel(wspId: string, listed: readonly string[] | null): Promise<{ wires: BimWire[]; tileset: BimTileset }> {
  const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(await twinApi.bimTile(wspId, "tileset.json"))));
  const tileset = readBimTileset(doc);
  const wanted = (Object.keys(BIM_CONTENT) as BimClass[]).filter((c) => tileset.files[c] && (c === "shell" || !listed || listed.includes(BIM_CONTENT[c])));
  const wires: BimWire[] = [];
  for (const c of wanted) wires.push(wireframe(parseBimGlb(await twinApi.bimTile(wspId, BIM_CONTENT[c]), c)));
  return { wires, tileset };
}

type StagedProduct = BimProduct & BimPipelineFields;
const staged = (p: BimProduct) => p as StagedProduct;
const STAGE_TONE: Record<string, "green" | "red" | "amber" | "neutral"> = { passed: "green", failed: "red", quarantined: "amber", skipped: "neutral", not_run: "neutral" };

/** uploaded ≠ imported ≠ converted: three separate facts, each stated (M15 H15.1). */
function PipelineState({ p }: { p: StagedProduct }) {
  if (p.withdrawn || p.status === "withdrawn") return null;
  const yes = (v: boolean | undefined, y: string, n: string) => (v === undefined ? null : v ? y : n);
  const parts = [yes(p.uploaded, "Uploaded", "Not uploaded"), yes(p.imported, "imported", "not imported"),
    yes(p.converted, "converted to 3D Tiles", "not converted")].filter(Boolean);
  if (!parts.length) return null;
  return <p className={`${small} mt-1`} data-testid="bim-pipeline-state" data-uploaded={String(p.uploaded)} data-imported={String(p.imported)}
    data-converted={String(p.converted)}>{parts.join(" · ")}</p>;
}

/** The georeference as measured — never "correct" or "verified"; residuals are not an accuracy claim. */
function GeoreferenceLine({ p }: { p: StagedProduct }) {
  const g = p.georeference;
  if (!g) return null;
  const residual = residualLine(g);
  return (
    <div className="mt-2" data-testid="bim-georeference" data-status={g.status} data-accuracy-claim={g.accuracy_claim}>
      <p className={small}>{GEOREFERENCE_TEXT[g.status] ?? g.status}{g.crs ? ` · ${g.crs}` : ""}{g.method ? ` · ${g.method.replace(/_/g, " ")}` : ""}</p>
      {residual
        ? <p className={`${small} mt-1`} data-testid="bim-residuals">{residual}</p>
        : <p className={`${small} mt-1`} data-testid="bim-residuals-none">No residuals were measured. No accuracy is claimed.</p>}
    </div>
  );
}

/** Every pipeline stage with its outcome and, where it did not pass, the reason. */
export function StageLedger({ stages, note, intact }: { stages: BimStageRecord[] | null | undefined; note?: string | null; intact?: boolean | null }) {
  if (!stages || stages.length === 0) {
    return <p className={`${small} mt-2`} data-testid="bim-stages-none">{note ?? "No stage record."}</p>;
  }
  const failed = firstFailedStage(stages);
  return (
    <div className="mt-2" data-testid="bim-stages" data-failed-stage={failed?.stage ?? ""}>
      <p className={small}>Processing stages{intact === false ? " — the stored stage record does not match its digest" : ""}:</p>
      <ol className="m-0 mt-1 flex list-none flex-col gap-0.5 p-0">
        {[...stages].sort((a, b) => a.seq - b.seq).map((s) => (
          <li key={s.stage} className="flex flex-wrap items-baseline gap-1 text-[11px]" data-testid="bim-stage" data-stage={s.stage} data-outcome={s.outcome}>
            <span className="text-slate-300">{s.seq}. {STAGE_TEXT[s.stage] ?? s.label ?? s.stage}</span>
            <Chip tone={STAGE_TONE[s.outcome] ?? "neutral"}>{OUTCOME_TEXT[s.outcome] ?? s.outcome}</Chip>
            {(s.outcome === "failed" || s.outcome === "quarantined") && stageReason(s) && (
              <span className="basis-full text-slate-300" data-testid="bim-stage-reason">{stageReason(s)}</span>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}

function ProductFacts({ p }: { p: BimProduct }) {
  const f = p.facts ?? {};
  const prov = p.provenance;
  const present = prov?.present === true && !!prov.source_id;
  const row = (label: string, value: React.ReactNode, testId?: string) => (
    <><dt className="text-slate-400">{label}</dt><dd className="m-0 text-slate-200" data-testid={testId}>{value}</dd></>
  );
  return (
    <>
      <dl className="m-0 mt-2 grid grid-cols-[8.5rem,minmax(0,1fr)] gap-x-2 gap-y-1 text-xs [overflow-wrap:anywhere]" data-testid="bim-facts">
        {row("IFC schema", f.schema ?? "not stated", "bim-schema")}
        {row("Storeys", storeys(f.storeys), "bim-storeys")}
        {row("Exterior elements", count(f.exterior_elements), "bim-exterior")}
        {row("Interior elements", count(f.interior_elements), "bim-interior")}
        {row("Converter", `${p.converter ?? "not stated"} ${p.converter_version ?? ""}`.trim(), "bim-converter")}
        {row("Recorded", when(p.recorded_at))}
        {row("Provenance", present
          ? `${prov!.source_id} · ${prov!.method ?? "method not stated"}`
          : <span className="font-semibold text-signal-red">PROVENANCE MISSING</span>, "bim-provenance")}
      </dl>
      <PipelineState p={staged(p)} />
      <GeoreferenceLine p={staged(p)} />
      <StageLedger stages={staged(p).stages} note={staged(p).ledger_note} intact={staged(p).ledger_intact} />
      {(prov?.limitations ?? []).length > 0 && (
        <div className="mt-2" data-testid="bim-limitations">
          <p className={small}>Limitations of this model ({prov!.limitations!.length}):</p>
          {prov!.limitations!.map((l, i) => <p key={i} className={`${small} mt-1`} data-testid="bim-limitation">{l}</p>)}
        </div>
      )}
    </>
  );
}

export function BimBlock({ wspId, bim }: { wspId: string; bim: BimView }) {
  const [model, setModel] = useState<Model>({ state: "idle" });
  const [shown, setShown] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const current = bim.current;
  const others = bim.products.filter((p) => p.product_uid !== current?.product_uid);
  const dev = bim.development_data || current?.development_data === true;

  const show = () => {
    setShown(true);
    if (model.state === "ready" || model.state === "loading") return;        // read once: every fetch is an audited read
    setModel({ state: "loading" });
    loadBimModel(wspId, bim.tiles?.files ?? null)
      .then((m) => { if (alive.current) setModel({ state: "ready", ...m }); })
      .catch((err) => {
        if (!alive.current) return;
        setModel({ state: "error", requestId: err instanceof TwinApiError ? err.requestId : null,
          message: err instanceof TwinApiError && err.forbidden ? "The model files are available to the verified owner of the building only."
            : err instanceof Error ? err.message : "The model could not be read" });
      });
  };

  return (
    <div className="mt-3 border-t border-wire-800 pt-3" data-testid="bim-block">
      <div className="flex flex-wrap items-center gap-1">
        <h4 className="m-0 mr-1 text-[11px] uppercase tracking-[0.25em] text-slate-400">BIM model</h4>
        <Chip tone="cyan" title={bim.access}>Owner-only · not public</Chip>
        {dev && <span data-testid="bim-development-data"><Chip tone="amber" title={bim.development_note ?? undefined}>Development data</Chip></span>}
      </div>
      {current ? (
        <div data-testid="bim-current" data-product={current.product_uid}>
          <ProductFacts p={current} />
          {bim.tiles ? (
            <div className="mt-2">
              <button type="button" className={button} aria-expanded={shown} data-testid="bim-show-model" onClick={shown ? () => setShown(false) : show}>
                {shown ? "Hide BIM model" : "Show BIM model"}
              </button>
              {!shown && model.state === "idle" && <p className={`${small} mt-1`}>Reading the model files is recorded as an access to your records.</p>}
              {shown && model.state === "loading" && <div className="mt-2"><Spinner label="Reading the model files…" /></div>}
              {shown && model.state === "error" && (
                <div className="mt-2" data-testid="bim-model-error">
                  <ErrorNote title="The BIM model could not be shown" message={model.message} requestId={model.requestId} onRetry={() => { setModel({ state: "idle" }); setShown(false); }} />
                </div>
              )}
              {shown && model.state === "ready" && <BimModelPreview wires={model.wires} tileset={model.tileset} developmentData={dev} />}
            </div>
          ) : null}
        </div>
      ) : (
        <p className="m-0 mt-2 text-xs leading-relaxed text-slate-400" data-testid="bim-none">
          No accepted BIM model is on record for this building.{bim.configured === false ? " BIM ingestion is not configured on this instance." : ""}
        </p>
      )}
      {others.length > 0 && (
        <div className="mt-3" data-testid="bim-products">
          <p className={small}>Other submissions ({others.length}):</p>
          <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0">
            {others.map((p) => (
              <li key={p.product_uid} className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="bim-product" data-status={p.status}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Chip tone={STATUS_TONE[p.status] ?? "neutral"}>{p.status}</Chip>
                  <span className="text-[11px] text-slate-400">{when(p.recorded_at)}</span>
                </div>
                {(p.reasons ?? []).map((r, i) => (
                  <p key={i} className="m-0 mt-1 text-[11px] leading-relaxed text-slate-300" data-testid="bim-product-reason">{r.message ?? r.code ?? "no reason stated"}</p>
                ))}
                {(p.status === "rejected" || p.status === "quarantined") && (p.reasons ?? []).length === 0 && (
                  <p className={`${small} mt-1`}>No reason was recorded.</p>
                )}
                <PipelineState p={staged(p)} />
                {staged(p).stages && <StageLedger stages={staged(p).stages} intact={staged(p).ledger_intact} />}
              </li>
            ))}
          </ul>
        </div>
      )}
      {bim.note && <p className={`${small} mt-2`}>{bim.note}</p>}
    </div>
  );
}
