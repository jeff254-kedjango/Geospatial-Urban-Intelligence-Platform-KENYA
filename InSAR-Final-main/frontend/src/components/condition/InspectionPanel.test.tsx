/**
 * COMPONENT tests of the "Inspections & professional verification" panel against a MOCKED client (no server, no
 * browser): nothing is asked on selection, the audited read happens on an explicit action only, the actions offered
 * follow the capacity the service answered with, and a flagged photo is shown as flagged. All payloads are SYNTHETIC.
 * (Browser evidence of the journey: twin/e2e/inspection.e2e.cjs.)
 */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = { inspections: vi.fn(), me: vi.fn(), reviewQueue: vi.fn(), transition: vi.fn(), submit: vi.fn(), recordCredential: vi.fn(), reviewCredential: vi.fn() };
vi.mock("../../lib/inspectionApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/inspectionApi")>();
  return { ...actual, inspectionApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { TwinApiError } from "../../lib/twinApi";
import { INSPECTIONS_FORBIDDEN_NOTE, InspectionPanel } from "./InspectionPanel";

const WSP = "wsp:building:01J00000000000000000000000";
const file = (location: string, flagged: boolean) => ({
  file_uid: `f-${location}`, category: "site_photo", data_class: "C3", sha256: "a".repeat(64), bytes: 10, media_type: "image/jpeg",
  gps_source: "exif", gps_distance_m: flagged ? 790 : 30, location_check: location, location_label: flagged ? "FLAGGED: photo position more than 100 m from the building" : "Photo position within 100 m of the building",
  flagged, uploaded_at: "2026-12-21T00:00:00Z", href: `/v1/evidence/f-${location}` });
const inspection = (state: string) => ({
  inspection_uid: "i-1", wsp_id: WSP, inspector_subject: "pro", credential_uid: "c-1",
  credential: { profession: "structural_engineer", body: "Board (TEST)", registration_number: "TEST/1", expires_on: "2028-01-01", verified_at: "2026-12-20T00:00:00Z",
                verification_method: "document_review", reverify_by: "2027-12-01", in_force_now: true },
  inspected_on: "2026-12-20", method: "visual_external", findings: "Hairline cracking (TEST)", scope: "walls", submitted_at: "2026-12-20T00:00:00Z",
  state, state_label: state, verified: state === "professionally_verified", location_flags: 1, history: [],
  files: [file("within_tolerance", false), file("flagged_beyond_tolerance", true)], development_data: true, development_label: "Development data" });
const view = (capacity: string, state = "submitted") => ({
  contract: "pe-m13-inspection/1", wsp_id: WSP, capacity, inspections: [inspection(state)], gps_tolerance_m: 100,
  disclaimer: "not a structural-safety certification", verification_note: "", development_data: true, development_label: "Development data", audited: true });

describe("Inspections panel (mocked client)", () => {
  beforeEach(() => { Object.values(api).forEach((f) => f.mockReset()); api.me.mockResolvedValue({ credentials: [], verification_note: "" }); });

  it("asks for nothing on selection; a refusal is a neutral note", async () => {
    api.inspections.mockRejectedValue(new TwinApiError(403, "forbidden", "not available"));
    render(<InspectionPanel wspId={WSP} />);
    expect(api.inspections).not.toHaveBeenCalled();
    expect(api.reviewQueue).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("inspections-load"));
    expect(await screen.findByTestId("inspections-forbidden")).toHaveTextContent(INSPECTIONS_FORBIDDEN_NOTE);
    expect(api.inspections).toHaveBeenCalledWith(WSP);
  });

  it("shows the flagged photo and offers the reviewer review actions, never the attestation", async () => {
    api.inspections.mockResolvedValue(view("credential_reviewer"));
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("inspections-load"));
    expect(await screen.findByTestId("inspection-flagged")).toHaveTextContent("1 location flag");
    expect(screen.getByTestId("inspections-development-data")).toHaveTextContent("Development data");
    expect(screen.getByTestId("inspection-under_review")).toBeInTheDocument();
    expect(screen.queryByTestId("inspection-professionally_verified")).toBeNull();
  });

  it("offers the assigned professional the attestation only once the inspection is under review", async () => {
    api.inspections.mockResolvedValue(view("assigned_professional", "under_review"));
    api.transition.mockResolvedValue({ transition: { state: "professionally_verified" } });
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("inspections-load"));
    await userEvent.click(await screen.findByTestId("inspection-professionally_verified"));
    expect(api.transition).toHaveBeenCalledWith("i-1", "professionally_verified", expect.any(String));
    expect(screen.getByTestId("inspection-submit-no-credential")).toBeInTheDocument();      // no verified credential: no form
  });
});
