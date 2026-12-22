/**
 * COMPONENT tests of the M15 panels against a MOCKED client (no server, no browser): nothing is asked on selection;
 * the history lists record times with the periods they describe; the state at an instant and a comparison are shown
 * as the API answered; the integrated-risk panel shows a STATE with every input and why it does not count — never a
 * score, never "safe" from a missing input. All payloads are SYNTHETIC. (Browser evidence: twin/e2e/history.e2e.cjs.)
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const api = { history: vi.fn(), state: vi.fn(), compare: vi.fn(), integratedRisk: vi.fn() };
vi.mock("../../lib/historyApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/historyApi")>();
  return { ...actual, historyApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { HistoryPanel } from "./HistoryPanel";
import { IntegratedRiskPanel } from "./IntegratedRiskPanel";

const WSP = "wsp:building:01J00000000000000000000000";
const ev = (kind: string, at: string, extra = {}) => ({ at, kind, ref: "r", attribute: null, value: null, unit: null, valid_from: null,
  valid_to: null, provenance_uid: null, origin_class: null, evidence_state: null, ...extra });
const input = (key: string, state: string, assessed = false) => ({
  input: key, title: key, source_milestone: "M8", scope: "county KE-30", coverage_state: state, value_status: assessed ? "served" : "withheld",
  assessed, method: "screening layer", detail: "d", observed: { from: "2024-01-01T00:00:00Z", to: "2024-01-01T00:00:00Z" },
  development_data: true, dependency: null, missing_because: assessed ? null : `coverage state '${state}': no validated value exists for this location` });

describe("History and time (mocked client)", () => {
  beforeEach(() => Object.values(api).forEach((f) => f.mockReset()));

  it("asks for nothing on selection; the history shows each change with the period it describes", async () => {
    api.history.mockResolvedValue({ wsp_id: WSP, contract: "pe-twin-history/1", count: 3, truncated: false, note: "", limits: [], events: [
      ev("geometry_recorded", "2024-01-01T00:00:00Z", { valid_from: "2020-01-01T00:00:00Z" }),
      ev("assertion_recorded", "2024-02-01T00:00:00Z", { attribute: "m15_storeys", value: 9, unit: "1", valid_from: "2020-01-01T00:00:00Z" }),
      ev("assertion_superseded", "2024-06-01T00:00:00Z", { attribute: "m15_storeys", value: 7, unit: "1", origin_class: "simulated" }),
    ] });
    render(<HistoryPanel wspId={WSP} />);
    expect(api.history).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("history-load"));
    const items = await screen.findAllByTestId("history-event");
    expect(items.map((i) => i.dataset.kind)).toEqual(["geometry_recorded", "assertion_recorded", "assertion_superseded"]);
    expect(items[1]).toHaveTextContent("m15 storeys = 9");
    expect(items[2]).toHaveTextContent("Value corrected (superseded)");
    expect(items[2]).toHaveTextContent("simulated (development data)");
  });

  it("asks for the state at the two instants given, and an empty record is never 'low' or 'safe'", async () => {
    api.state.mockResolvedValue({ wsp_id: WSP, contract: "pe-twin-history/1", as_of: { valid_at: "2015-06-01T00:00:00Z", known_at: "2024-03-01T00:00:00Z" },
      identity: { wsp_id: WSP, kind: "building", state: "current", issued_at: "2024-01-01T00:00:00Z", ended_by: null }, geometry: null, attributes: [], note: "", limits: [] });
    render(<HistoryPanel wspId={WSP} />);
    fireEvent.change(screen.getByTestId("history-valid-at"), { target: { value: "2015-06-01T00:00" } });   // jsdom: no typing into datetime-local
    await userEvent.click(screen.getByTestId("history-state-load"));
    const state = await screen.findByTestId("history-state");
    expect(api.state).toHaveBeenCalledWith(WSP, new Date("2015-06-01T00:00").toISOString(), null);   // local time → the UTC instant
    expect(state).toHaveTextContent("No footprint was known for that instant.");
    expect(state).toHaveTextContent("that is not a low or safe value");
  });

  it("compares two instants from the recorded versions", async () => {
    api.compare.mockResolvedValue({ wsp_id: WSP, known_at: "", from_valid_at: "", to_valid_at: "", identity: { from: "current", to: "current" },
      geometry: { change: "unchanged", from_version: 1, to_version: 1, area_m2_delta: 0 }, note: "computed from the stored versions at the two instants; nothing is interpolated",
      attributes: [{ attribute: "m15_storeys", change: "changed", from: { value: 7, unit: "1" }, to: { value: 9, unit: "1" } }] });
    render(<HistoryPanel wspId={WSP} />);
    expect(screen.getByTestId("history-compare-load")).toBeDisabled();
    fireEvent.change(screen.getByTestId("history-compare-from"), { target: { value: "2015-01-01T00:00" } });
    fireEvent.change(screen.getByTestId("history-compare-to"), { target: { value: "2022-01-01T00:00" } });
    await userEvent.click(screen.getByTestId("history-compare-load"));
    const row = await screen.findByTestId("history-compare-attribute");
    expect(row).toHaveAttribute("data-change", "changed");
    expect(row).toHaveTextContent("(7 → 9)");
    expect(screen.getByTestId("history-compare-result")).toHaveTextContent("nothing is interpolated");
  });
});

describe("Integrated risk (mocked client)", () => {
  beforeEach(() => Object.values(api).forEach((f) => f.mockReset()));

  it("shows a state and every input with why it does not count — no score, no 'safe'", async () => {
    api.integratedRisk.mockResolvedValue({ wsp_id: WSP, contract: "pe-twin-integrated-risk/1", model_version: "m15-coverage-composition/1",
      composite_state: "not_assessable", composite_label: "Not assessable — no input is validated for this building", inputs_assessed: 0, inputs_total: 3,
      inputs: [input("ground_movement", "unavailable"), input("flood:x", "acquired"), input("building_condition", "not_acquired")],
      county: { code: "KE-30", name: "Nairobi" }, development_data: true, composition_rule: "coverage-aware",
      disclaimer: "Screening indicator — not a safety certification. … NOT evidence of low hazard, stability or safety." });
    render(<IntegratedRiskPanel wspId={WSP} />);
    expect(api.integratedRisk).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("risk-load"));
    const result = await screen.findByTestId("risk-result");
    expect(result).toHaveAttribute("data-composite", "not_assessable");
    expect(screen.getByTestId("risk-count")).toHaveTextContent("0 of 3 inputs assessed");
    expect(screen.getAllByTestId("risk-input")).toHaveLength(3);
    expect(screen.getAllByTestId("risk-missing")).toHaveLength(3);
    expect(within(result).getByTestId("risk-disclaimer")).toHaveTextContent("not a safety certification");
    const text = result.textContent ?? "";
    expect(text).not.toMatch(/\bscore\b/i);
    for (const claim of [/\bis safe\b/i, /\blow risk\b/i, /\bno risk\b/i, /\bstable\b(?! —)/]) {
      expect(text.replace(/NOT evidence of low hazard, stability or safety/, "")).not.toMatch(claim);
    }
    expect(result.querySelector("[class*='green']")).toBeNull();          // nothing is coloured as "fine"
  });
});
