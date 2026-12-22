/**
 * M15 (H15-BIM, AC-15H-1 / 3 / 4) COMPONENT tests of the owner's BIM block against a MOCKED twin API — no server, no
 * browser, no real building; every payload is SYNTHETIC. They show what the block renders for the staged pipeline's
 * answer: the stage ledger (each stage, its outcome, a reason), uploaded vs imported, the georeference status with the
 * residuals "not an accuracy claim" — and that no rendered text asserts structural safety.
 */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("../../lib/twinApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/twinApi")>();
  return { ...actual, twinApi: { bimTile: vi.fn() } };
});

import type { BimProduct } from "../../lib/twinApi";
import { safetyClaims, type BimPipelineFields, type BimStageRecord } from "../../lib/condition/bimStages";
import { DISCLAIMER, INSAR_RULE, WSP, bimProduct, bimView } from "../../test-utils/conditionFixtures";
import { BimBlock } from "./BimBlock";

const NAMES = ["intake", "profiling", "format_detection", "parsing", "geometry", "georeferencing", "product", "persistence"];

function ledger(failAt: string | null = null, outcome: "failed" | "quarantined" = "failed", message = "synthetic reason"): BimStageRecord[] {
  let stopped = false;
  return NAMES.map((stage, i) => {
    let o: string = stopped ? "not_run" : "passed";
    let reasons: BimStageRecord["reasons"] = [];
    if (!stopped && stage === failAt) { o = outcome; reasons = [{ code: "bim.synthetic", message }]; stopped = true; }
    return { stage, seq: i + 1, outcome: o, reasons, facts: {}, started_at: null, duration_ms: 1, input_sha256: null, output_sha256: null };
  });
}

const RESIDUALS = {
  centroid_offset_m: 0.42, hausdorff_m: 1.1, crs: "EPSG:32737", label: "measured against the registered footprint — not an accuracy claim",
};

function staged(over: Partial<BimProduct & BimPipelineFields> = {}): BimProduct {
  return bimProduct({
    uploaded: true, imported: true, converted: true, stages: ledger(), ledger_intact: true,
    georeference: { status: "residuals_measured", accuracy_claim: "none", method: "map_conversion", crs: "EPSG:32737", residuals: RESIDUALS },
    ...over,
  } as Partial<BimProduct>);
}

describe("BIM block — the staged pipeline (mocked twin API, synthetic payloads)", () => {
  it("shows every stage with its outcome, uploaded vs imported, and the residuals as not an accuracy claim", () => {
    render(<BimBlock wspId={WSP} bim={bimView({ current: staged(), products: [staged()] })} />);
    const stages = screen.getAllByTestId("bim-stage");
    expect(stages.map((s) => s.getAttribute("data-stage"))).toEqual(NAMES);
    expect(stages.every((s) => s.getAttribute("data-outcome") === "passed")).toBe(true);
    expect(stages[0]).toHaveTextContent("1. Upload received");
    expect(stages[6]).toHaveTextContent("3D Tiles built");
    const state = screen.getByTestId("bim-pipeline-state");
    expect(state).toHaveTextContent("Uploaded · imported · converted to 3D Tiles");
    const geo = screen.getByTestId("bim-georeference");
    expect(geo).toHaveAttribute("data-status", "residuals_measured");
    expect(geo).toHaveAttribute("data-accuracy-claim", "none");
    expect(screen.getByTestId("bim-residuals")).toHaveTextContent(
      "Centroid offset 0.42 m · Hausdorff distance 1.10 m (EPSG:32737) — measured against the registered footprint — not an accuracy claim");
    for (const word of ["correct", "verified", "accurate"]) expect(geo.textContent!.toLowerCase()).not.toMatch(new RegExp(`\\b${word}\\b`));
  });

  it("names the failed stage of a rejected upload with its reason; later stages are 'not run'; uploaded is not imported", () => {
    const rejected = staged({
      product_uid: "22222222-2222-4222-8222-222222222222", status: "rejected", current: false, published: false, imported: false,
      converted: false, reasons: [{ code: "bim.crs_unsupported", message: "the target CRS is 'EPSG:21037'" }],
      stages: ledger("georeferencing", "failed", "the target CRS is 'EPSG:21037'"),
      georeference: { status: "not_georeferenced", accuracy_claim: "none", residuals: null },
    });
    render(<BimBlock wspId={WSP} bim={bimView({ current: null, current_product_uid: null, tiles: null, products: [rejected] })} />);
    const item = screen.getByTestId("bim-product");
    const ledgerEl = within(item).getByTestId("bim-stages");
    expect(ledgerEl).toHaveAttribute("data-failed-stage", "georeferencing");
    const geo = within(item).getAllByTestId("bim-stage").find((s) => s.getAttribute("data-stage") === "georeferencing")!;
    expect(geo).toHaveAttribute("data-outcome", "failed");
    expect(within(geo).getByTestId("bim-stage-reason")).toHaveTextContent("EPSG:21037");
    const after = within(item).getAllByTestId("bim-stage").filter((s) => ["product", "persistence"].includes(s.getAttribute("data-stage")!));
    expect(after.every((s) => s.getAttribute("data-outcome") === "not_run" && /not run/.test(s.textContent!))).toBe(true);
    const state = within(item).getByTestId("bim-pipeline-state");
    expect(state).toHaveAttribute("data-uploaded", "true");
    expect(state).toHaveAttribute("data-imported", "false");
    expect(state).toHaveTextContent("Uploaded · not imported · not converted");
  });

  it("a quarantined stage (a resource limit) is shown with its reason", () => {
    const q = staged({
      product_uid: "33333333-3333-4333-8333-333333333333", status: "quarantined", current: false, imported: false, converted: false,
      reasons: [{ code: "bim.time_limit", message: "the parsing stage did not finish within its time limit of 30.4 s" }],
      stages: ledger("parsing", "quarantined", "the parsing stage did not finish within its time limit of 30.4 s"),
    });
    render(<BimBlock wspId={WSP} bim={bimView({ current: null, current_product_uid: null, tiles: null, products: [q] })} />);
    const parsing = screen.getAllByTestId("bim-stage").find((s) => s.getAttribute("data-stage") === "parsing")!;
    expect(parsing).toHaveAttribute("data-outcome", "quarantined");
    expect(within(parsing).getByTestId("bim-stage-reason")).toHaveTextContent("time limit of 30.4 s");
  });

  it("a record made before the staged pipeline says it has no stage record (nothing is invented)", () => {
    render(<BimBlock wspId={WSP} bim={bimView({ current: bimProduct({ ledger_note: "no stage record: recorded before the M15 staged pipeline" } as Partial<BimProduct>) })} />);
    expect(screen.getByTestId("bim-stages-none")).toHaveTextContent("recorded before the M15 staged pipeline");
    expect(screen.queryByTestId("bim-stage")).toBeNull();
  });

  it("no rendered text asserts structural safety (only the negated disclaimer phrases may carry the words)", () => {
    const rejected = staged({ product_uid: "44444444-4444-4444-8444-444444444444", status: "rejected", current: false, imported: false,
      converted: false, stages: ledger("geometry") });
    const { container } = render(<BimBlock wspId={WSP} bim={bimView({ current: staged(), products: [staged(), rejected], note: DISCLAIMER })} />);
    const text = container.textContent ?? "";
    expect(text.length).toBeGreaterThan(200);
    expect(safetyClaims(text)).toEqual([]);
    // the check itself: it finds a claim, and it lets the existing negated disclaimers through
    expect(safetyClaims("This building is structurally sound.")).toEqual(["sound", "structurally"]);
    expect(safetyClaims("Certified safe")).toEqual(["safe", "certified"]);
    expect(safetyClaims(`${DISCLAIMER} ${INSAR_RULE}`)).toEqual([]);
  });
});
