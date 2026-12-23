/**
 * COMPONENT tests of the "Inspections & professional verification" panel against a MOCKED client (no server, no
 * browser): nothing is asked on selection, the audited read happens on an explicit action only, the actions offered
 * follow the capacity the service answered with, a flagged photo is shown as flagged, evidence files open on request
 * with their SHA-256 re-checked and their object URLs revoked, a credential decision needs its evidence, and every
 * state a person can meet (loading, empty, refused, failed + retry, double click, refused decision, a session that
 * ends mid-action, an upload that fails) has a defined screen. All payloads are SYNTHETIC.
 * (Browser evidence of the journey — real services: twin/e2e/inspection.e2e.cjs. These tests are NOT that.)
 */
import { webcrypto } from "node:crypto";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = { inspections: vi.fn(), me: vi.fn(), reviewQueue: vi.fn(), transition: vi.fn(), submit: vi.fn(), recordCredential: vi.fn(), reviewCredential: vi.fn(), file: vi.fn() };
vi.mock("../../lib/inspectionApi", async (orig) => {
  const actual = await orig<typeof import("../../lib/inspectionApi")>();
  return { ...actual, inspectionApi: new Proxy({}, { get: (_t, k: string) => (...a: unknown[]) => (api as Record<string, (...x: unknown[]) => unknown>)[k](...a) }) };
});

import { headerText } from "../../lib/inspectionApi";
import { TwinApiError } from "../../lib/twinApi";
import { INSPECTIONS_FORBIDDEN_NOTE, InspectionPanel, WORDING_NOTE, credentialStatus } from "./InspectionPanel";

const WSP = "wsp:building:01J00000000000000000000000";
const BYTES = new TextEncoder().encode("SYNTHETIC TEST FIXTURE - not a photograph");
const sha = async (b: Uint8Array) => Array.from(new Uint8Array(await webcrypto.subtle.digest("SHA-256", b))).map((x) => x.toString(16).padStart(2, "0")).join("");
let SHA = "";
const blob = (b: Uint8Array = BYTES) => ({ arrayBuffer: async () => b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) });

const file = (location: string, flagged: boolean, over: Record<string, unknown> = {}) => ({
  file_uid: `f-${location}`, category: "site_photo", data_class: "C3", sha256: SHA, bytes: BYTES.length, media_type: "image/jpeg",
  gps_source: "exif", gps_distance_m: flagged ? 790 : 30, location_check: location, location_label: flagged ? "FLAGGED: photo position more than 100 m from the building" : "Photo position within 100 m of the building",
  flagged, uploaded_at: "2026-12-21T00:00:00Z", href: `/v1/evidence/f-${location}`, ...over });
const report = () => file("not_applicable", false, { file_uid: "f-report", category: "inspection_report", data_class: "C5", media_type: "application/pdf", location_label: "Not an inspection photo" });
const inspection = (state: string) => ({
  inspection_uid: "i-1", wsp_id: WSP, inspector_subject: "pro", credential_uid: "c-1",
  credential: { profession: "structural_engineer", body: "Board (TEST)", registration_number: "TEST/1", expires_on: "2028-01-01", verified_at: "2026-12-20T00:00:00Z",
                verification_method: "document_review", reverify_by: "2027-12-01", in_force_now: true },
  inspected_on: "2026-12-20", method: "visual_external", findings: "Hairline cracking (TEST)", scope: "walls", submitted_at: "2026-12-20T00:00:00Z",
  state, state_label: state, verified: state === "professionally_verified", location_flags: 1,
  history: [{ state: "submitted", actor_capacity: "inspector", reason: "submitted by the assigned professional", at: "2026-12-20T08:00:00Z", location_flags: 0 },
            { state: "under_review", actor_capacity: "credential_reviewer", reason: "completeness checked (TEST)", at: "2026-12-20T09:00:00Z", location_flags: 1 }],
  files: [file("within_tolerance", false), file("flagged_beyond_tolerance", true), report()], development_data: true, development_label: "Development data" });
const view = (capacity: string, state = "submitted", inspections?: unknown[]) => ({
  contract: "pe-m13-inspection/1", wsp_id: WSP, capacity, inspections: inspections ?? [inspection(state)], gps_tolerance_m: 100,
  disclaimer: "not a structural-safety certification", verification_note: "", development_data: true, development_label: "Development data", audited: true,
  evidence_states: { submitted: "Submitted — not verified", under_review: "Under review — not verified" } });
const credential = (over: Record<string, unknown> = {}) => ({
  credential_uid: "11111111-2222-4333-8444-555555555555", subject: "pro", profession: "structural_engineer", body: "Board (TEST)", registration_number: "TEST/1",
  expires_on: "2099-01-01", in_force: false, development_data: true, latest_review: null,
  documents: [{ file_uid: "d-1", sha256: SHA, bytes: BYTES.length, media_type: "application/pdf" }], ...over });
const verified = { decision: "verified", method: "document_review", reason: "checked (TEST)", reverify_by: "2098-01-01", at: "2026-12-20T00:00:00Z" };

const created: string[] = [];
const revoked: string[] = [];

describe("Inspections panel (mocked client)", () => {
  beforeEach(async () => {
    SHA = await sha(BYTES);
    Object.values(api).forEach((f) => f.mockReset());
    api.me.mockResolvedValue({ credentials: [], verification_note: "" });
    api.file.mockResolvedValue(blob());
    vi.stubGlobal("crypto", webcrypto);
    created.length = 0; revoked.length = 0;
    URL.createObjectURL = vi.fn(() => { const u = `blob:test/${created.length + 1}`; created.push(u); return u; });
    URL.revokeObjectURL = vi.fn((u: string) => { revoked.push(u); });
  });
  afterEach(() => vi.unstubAllGlobals());

  const openInspections = async (v: unknown) => {
    api.inspections.mockResolvedValue(v);
    const utils = render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("inspections-load"));
    await screen.findByTestId("inspection-list");
    return utils;
  };
  const fileItem = (uid: string) => screen.getAllByTestId("inspection-file").find((el) => el.getAttribute("data-file") === uid)!;

  it("asks for nothing on selection; a refusal is a neutral note", async () => {
    api.inspections.mockRejectedValue(new TwinApiError(403, "forbidden", "not available"));
    render(<InspectionPanel wspId={WSP} />);
    expect(api.inspections).not.toHaveBeenCalled();
    expect(api.reviewQueue).not.toHaveBeenCalled();
    expect(api.file).not.toHaveBeenCalled();
    expect(screen.getByTestId("inspection-wording")).toHaveTextContent(WORDING_NOTE);
    await userEvent.click(screen.getByTestId("inspections-load"));
    expect(await screen.findByTestId("inspections-forbidden")).toHaveTextContent(INSPECTIONS_FORBIDDEN_NOTE);
    expect(api.inspections).toHaveBeenCalledWith(WSP);
  });

  it("shows the flagged photo and offers the reviewer review actions, never the attestation", async () => {
    await openInspections(view("credential_reviewer"));
    expect(await screen.findByTestId("inspection-flagged")).toHaveTextContent("1 location flag");
    expect(screen.getByTestId("inspections-development-data")).toHaveTextContent("Development data");
    expect(screen.getByTestId("inspection-under_review")).toBeInTheDocument();
    expect(screen.queryByTestId("inspection-professionally_verified")).toBeNull();
    // the location flag sits beside the photo it is about
    expect(within(fileItem("f-flagged_beyond_tolerance")).getByTestId("inspection-file-flag")).toHaveTextContent("FLAGGED");
    expect(within(fileItem("f-within_tolerance")).getByTestId("inspection-file-location")).toHaveTextContent("within 100 m");
  });

  it("offers the assigned professional the attestation only once the inspection is under review", async () => {
    api.transition.mockResolvedValue({ transition: { state: "professionally_verified" } });
    await openInspections(view("assigned_professional", "under_review"));
    await userEvent.click(await screen.findByTestId("inspection-professionally_verified"));
    expect(api.transition).toHaveBeenCalledWith("i-1", "professionally_verified", expect.any(String));
    expect(screen.getByTestId("inspection-submit-no-credential")).toBeInTheDocument();      // no verified credential: no form
  });

  // ---- M13-H02 / H03 / H19: evidence files ---------------------------------------------------------------------------
  it("H02/H19 an owner opens a photo: fetched on the click, re-hashed, previewed from a blob URL that is revoked on close and on unmount", async () => {
    const { unmount } = await openInspections(view("owner", "professionally_verified"));
    expect(api.file).not.toHaveBeenCalled();                                   // nothing before the click
    const item = fileItem("f-within_tolerance");
    await userEvent.click(within(item).getByTestId("inspection-file-open"));
    const checked = await within(item).findByTestId("inspection-file-checked");
    expect(checked).toHaveAttribute("data-match", "true");
    expect(api.file).toHaveBeenCalledWith("/v1/evidence/f-within_tolerance", undefined);       // an owner: no break-glass
    expect(within(item).getByTestId("inspection-file-preview")).toHaveAttribute("src", "blob:test/1");
    expect(within(item).getByTestId("inspection-file-save")).toHaveAttribute("download", "evidence-f-within_tolerance.jpg");
    expect(created).toEqual(["blob:test/1"]);
    expect(revoked).toEqual([]);
    await userEvent.click(within(item).getByTestId("inspection-file-close"));
    expect(revoked).toEqual(["blob:test/1"]);                                    // closed: revoked
    await userEvent.click(within(item).getByTestId("inspection-file-open"));     // opened again: a new URL
    await within(item).findByTestId("inspection-file-preview");
    const pdf = fileItem("f-report");
    await userEvent.click(within(pdf).getByTestId("inspection-file-open"));
    expect(await within(pdf).findByTestId("inspection-file-save")).toHaveTextContent("Download");
    expect(within(pdf).queryByTestId("inspection-file-preview")).toBeNull();     // a PDF is a download, never rendered here
    expect(created).toHaveLength(3);
    unmount();
    expect(revoked.sort()).toEqual([...created].sort());                         // every URL created was revoked: none leaks
  });

  it("H02 bytes that do not match the recorded SHA-256 are never previewed or offered, and no object URL is made", async () => {
    api.file.mockResolvedValue(blob(new TextEncoder().encode("tampered")));
    await openInspections(view("owner", "professionally_verified"));
    const item = fileItem("f-within_tolerance");
    await userEvent.click(within(item).getByTestId("inspection-file-open"));
    const checked = await within(item).findByTestId("inspection-file-checked");
    expect(checked).toHaveAttribute("data-match", "false");
    expect(checked).toHaveTextContent("DOES NOT match");
    expect(within(item).queryByTestId("inspection-file-preview")).toBeNull();
    expect(within(item).queryByTestId("inspection-file-save")).toBeNull();
    expect(created).toEqual([]);
  });

  it("H03 a reviewer opens a C3 photo only as a break-glass read with a stated reason, and is told the read is recorded; a report needs none", async () => {
    await openInspections(view("credential_reviewer", "submitted"));
    const photo = fileItem("f-within_tolerance");
    expect(within(photo).getByTestId("inspection-file-break-glass-note")).toHaveTextContent("the read is recorded with your reason");
    const open = within(photo).getByTestId("inspection-file-open");
    expect(open).toBeDisabled();
    await userEvent.type(within(photo).getByTestId("inspection-file-reason"), "too short");
    expect(open).toBeDisabled();
    await userEvent.clear(within(photo).getByTestId("inspection-file-reason"));
    await userEvent.type(within(photo).getByTestId("inspection-file-reason"), "comparing the photo with the stated findings");
    await userEvent.click(open);
    await within(photo).findByTestId("inspection-file-preview");
    expect(api.file).toHaveBeenLastCalledWith("/v1/evidence/f-within_tolerance", { breakGlass: true, reason: "comparing the photo with the stated findings" });
    const pdf = fileItem("f-report");
    expect(within(pdf).queryByTestId("inspection-file-reason")).toBeNull();
    await userEvent.click(within(pdf).getByTestId("inspection-file-open"));
    await within(pdf).findByTestId("inspection-file-save");
    expect(api.file).toHaveBeenLastCalledWith("/v1/evidence/f-report", undefined);
    expect(screen.getByTestId("inspection-evidence-note")).toHaveTextContent("Opened in this session: 2 of 3");   // at the point of decision
    expect(screen.getByTestId("inspection-under_review")).toBeInTheDocument();
  });

  it("H20 a second click on Open while the read is in flight sends nothing; a refused or failed read says so and can be retried", async () => {
    let release: (b: unknown) => void = () => {};
    api.file.mockImplementationOnce(() => new Promise((r) => { release = r; }));
    await openInspections(view("owner", "professionally_verified"));
    const item = fileItem("f-within_tolerance");
    const open = within(item).getByTestId("inspection-file-open");
    await userEvent.dblClick(open);
    expect(api.file).toHaveBeenCalledTimes(1);
    expect(open).toBeDisabled();
    await act(async () => { release(blob()); });
    await within(item).findByTestId("inspection-file-preview");
    const pdf = fileItem("f-report");
    api.file.mockRejectedValueOnce(new TwinApiError(403, "forbidden", "this file is not available to this account"));
    await userEvent.click(within(pdf).getByTestId("inspection-file-open"));
    expect(await within(pdf).findByTestId("inspection-file-error")).toHaveTextContent("not available to this account");
    api.file.mockRejectedValueOnce(new TwinApiError(401, "unauthenticated", "x"));
    await userEvent.click(within(pdf).getByTestId("inspection-file-open"));
    await waitFor(() => expect(within(pdf).getByTestId("inspection-file-error")).toHaveTextContent("Your session ended"));
    await userEvent.click(within(pdf).getByTestId("inspection-file-open"));      // "Try again"
    await within(pdf).findByTestId("inspection-file-save");
  });

  // ---- M13-H04: history ------------------------------------------------------------------------------------------------
  it("H04 shows the inspection's history: state, the capacity of who acted, the reason and the time, oldest first", async () => {
    await openInspections(view("owner", "under_review"));
    const events = screen.getAllByTestId("inspection-history-event");
    expect(events.map((e) => e.getAttribute("data-state"))).toEqual(["submitted", "under_review"]);
    expect(events[0]).toHaveTextContent("Submitted — not verified");
    expect(events[0]).toHaveTextContent("by the inspecting professional");
    expect(events[1]).toHaveTextContent("by a designated reviewer");
    expect(events[1]).toHaveTextContent("Reason: completeness checked (TEST)");
    expect(events[1]).toHaveTextContent("1 location flag at that time");
    expect(screen.getByTestId("inspection-history")).toHaveTextContent("History (2 recorded events)");
  });

  // ---- M13-H05 / H06: my professional record -----------------------------------------------------------------------------
  it("H05/H06 my record: the reference to give an owner, each credential's validity NOW with dates, assignments and inspections", async () => {
    api.me.mockResolvedValue({
      verification_note: "note",
      credentials: [credential({ in_force: true, latest_review: verified }),
                    credential({ credential_uid: "c-pending", registration_number: "TEST/2" }),
                    credential({ credential_uid: "c-expired", registration_number: "TEST/3", expires_on: "2020-01-01", latest_review: verified }),
                    credential({ credential_uid: "c-overdue", registration_number: "TEST/4", latest_review: { ...verified, reverify_by: "2020-01-01" } }),
                    credential({ credential_uid: "c-susp", registration_number: "TEST/5", latest_review: { ...verified, decision: "suspended" } }),
                    credential({ credential_uid: "c-rev", registration_number: "TEST/6", latest_review: { ...verified, decision: "revoked" } }),
                    credential({ credential_uid: "c-rej", registration_number: "TEST/7", latest_review: { ...verified, decision: "rejected" } })],
      assignments: [{ assignment_uid: "a-1", wsp_id: WSP, valid_until: "2099-01-01T00:00:00Z", scope: "external walls (TEST)", credential_uid: "c" },
                    { assignment_uid: "a-2", wsp_id: WSP, valid_until: "2099-01-01T00:00:00Z", scope: "roof (TEST)", credential_uid: "c", state: "withdrawn", withdrawn_at: "2026-12-21T00:00:00Z" },
                    { assignment_uid: "a-3", wsp_id: WSP, valid_until: "2020-01-01T00:00:00Z", scope: "old (TEST)", credential_uid: "c" }],
      inspections: [{ inspection_uid: "i-1", wsp_id: WSP, state: "professionally_verified", state_label: "Professionally verified", inspected_on: "2026-12-20", submitted_at: "2026-12-20T00:00:00Z" },
                    { inspection_uid: "i-2", wsp_id: WSP, state: "rejected", state_label: "Rejected", inspected_on: "2026-12-19" }],
    });
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("professional-load"));
    const creds = await screen.findAllByTestId("my-credential");
    expect(creds.map((c) => within(c).getByTestId("credential-status").getAttribute("data-status")))
      .toEqual(["in_force", "pending", "expired", "reverification_overdue", "suspended", "revoked", "rejected"]);
    expect(creds[0]).toHaveTextContent("In force");
    expect(creds[0]).toHaveTextContent("re-verify by 2098-01-01 · expires 2099-01-01");
    expect(creds[2]).toHaveTextContent("expired on 2020-01-01 — a historical record, not usable");
    expect(creds[3]).toHaveTextContent("re-verification was due by 2020-01-01");
    expect(creds[4]).toHaveTextContent("Not in force: suspended on");
    expect(creds.filter((c) => c.getAttribute("data-in-force") === "true")).toHaveLength(1);
    expect(within(creds[0]).getByTestId("credential-reference")).toHaveTextContent("11111111-2222-4333-8444-555555555555");
    expect(screen.getByTestId("credential-reference-note")).toHaveTextContent("there is no directory of professionals");
    const asg = screen.getAllByTestId("my-assignment");
    expect(asg.map((a) => a.getAttribute("data-state"))).toEqual(["in_force", "withdrawn", "expired"]);
    expect(asg[0]).toHaveTextContent("Scope: external walls (TEST)");
    expect(asg[1]).toHaveTextContent("Withdrawn by the owner");
    const mine = screen.getAllByTestId("my-inspection");
    expect(mine.map((i) => i.getAttribute("data-state"))).toEqual(["professionally_verified", "rejected"]);
    expect(mine[0]).toHaveTextContent("Professionally verified");
    expect(mine[0]).toHaveTextContent("inspected 2026-12-20");
  });

  it("H05 an empty record says what is absent, in words", async () => {
    api.me.mockResolvedValue({ credentials: [], verification_note: "", assignments: [], inspections: [] });
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("professional-load"));
    expect(await screen.findByTestId("my-credentials-empty")).toHaveTextContent("No credential recorded");
    expect(screen.getByTestId("my-assignments-empty")).toHaveTextContent("No assignment is in force");
    expect(screen.getByTestId("my-inspections-empty")).toHaveTextContent("no inspection");
  });

  it("H06 the validity of a credential is decided from what the service says now", () => {
    expect(credentialStatus(credential({ in_force: true, latest_review: verified }) as never).key).toBe("in_force");
    expect(credentialStatus(credential() as never).key).toBe("pending");
    expect(credentialStatus(credential({ expires_on: "2020-01-01" }) as never).key).toBe("expired");
  });

  // ---- M13-H14: a credential decision needs its evidence --------------------------------------------------------------------
  const openQueue = async (c: unknown) => {
    api.reviewQueue.mockResolvedValue({ credentials: [c], verification_note: "" });
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("review-load"));
    return screen.findByTestId("review-item");
  };

  it("H14 no decision by document review until the document was opened and matched in this session; the reason records it", async () => {
    api.reviewCredential.mockResolvedValue({ review: { decision: "verified", in_force: true } });
    const item = await openQueue(credential());
    for (const id of ["review-verify", "review-reject"]) expect(within(item).getByTestId(id)).toBeDisabled();
    expect(within(item).getByTestId("review-gate")).toHaveTextContent("Open the registration document first");
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "registration document checked (TEST)");
    expect(within(item).getByTestId("review-verify")).toBeDisabled();            // a reason alone is not the evidence
    await userEvent.click(within(item).getByTestId("review-document-open"));
    expect(await within(item).findByTestId("review-document-checked")).toHaveAttribute("data-match", "true");
    expect(within(item).queryByTestId("review-gate")).toBeNull();
    await userEvent.click(within(item).getByTestId("review-verify"));
    expect(api.reviewCredential).toHaveBeenCalledTimes(1);
    const [uid, sent] = api.reviewCredential.mock.calls[0];
    expect(uid).toBe("11111111-2222-4333-8444-555555555555");
    expect(sent).toMatchObject({ decision: "verified", method: "document_review" });
    expect(sent.reason).toBe(`registration document checked (TEST) [document opened and re-checked in this session: sha256 ${SHA.slice(0, 16)}]`);
    expect(api.file.mock.invocationCallOrder[0]).toBeLessThan(api.reviewCredential.mock.invocationCallOrder[0]);   // the read precedes the decision
  });

  it("H14 a document that does not match its recorded hash does not unlock a decision", async () => {
    api.file.mockResolvedValue(blob(new TextEncoder().encode("tampered")));
    const item = await openQueue(credential());
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "looks fine (TEST)");
    await userEvent.click(within(item).getByTestId("review-document-open"));
    expect(await within(item).findByTestId("review-document-checked")).toHaveAttribute("data-match", "false");
    expect(within(item).getByTestId("review-verify")).toBeDisabled();
    expect(within(item).getByTestId("review-reject")).toBeDisabled();
  });

  it("H14 a decision by manual register lookup needs the register consulted and the date, and records both", async () => {
    api.reviewCredential.mockResolvedValue({ review: { decision: "rejected", in_force: false } });
    const item = await openQueue(credential({ documents: [] }));
    expect(within(item).getByTestId("review-gate")).toHaveTextContent("a decision by document review is not possible");
    await userEvent.selectOptions(within(item).getByTestId("review-method"), "manual_register_lookup");
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "not on the register (TEST)");
    expect(within(item).getByTestId("review-gate")).toHaveTextContent("Name the register you consulted");
    expect(within(item).getByTestId("review-reject")).toBeDisabled();
    await userEvent.type(within(item).getByTestId("review-register"), "EBK public register (TEST)");
    expect(within(item).queryByTestId("review-gate")).toBeNull();
    await userEvent.click(within(item).getByTestId("review-reject"));
    const [, sent] = api.reviewCredential.mock.calls[0];
    expect(sent.method).toBe("manual_register_lookup");
    expect(sent.reason).toMatch(/^not on the register \(TEST\) \[register consulted: EBK public register \(TEST\) on \d{4}-\d{2}-\d{2}\]$/);
    expect(sent.reverify_by).toBeUndefined();
    expect(api.file).not.toHaveBeenCalled();
  });

  // ---- contract of twin 0031 / the hardened API (2026-12-23) -----------------------------------------------------------------
  it("0031: the database's own refusal (the reviewer's read is missing or over an hour old) is shown plainly, with 'open the document again'", async () => {
    api.reviewCredential.mockRejectedValueOnce(new TwinApiError(409, "conflict", "open the credential document before verifying it by document review"));
    api.reviewCredential.mockResolvedValueOnce({ review: { decision: "verified", in_force: true } });
    const item = await openQueue(credential());
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "registration document checked (TEST)");
    await userEvent.click(within(item).getByTestId("review-document-open"));
    await within(item).findByTestId("review-document-checked");
    await userEvent.click(within(item).getByTestId("review-verify"));
    const err = await within(item).findByTestId("review-error");
    expect(err).toHaveTextContent("open the credential document before verifying it by document review");
    expect(within(item).queryByTestId("review-reload")).toBeNull();
    await userEvent.click(within(err).getByTestId("review-reopen-document"));
    expect(within(item).getByTestId("review-verify")).toBeDisabled();           // the gate is back: the document must be read again
    expect(within(item).getByTestId("review-gate")).toHaveTextContent("Open the registration document first");
    await userEvent.click(within(item).getByTestId("review-document-open"));    // a NEW read through the API, never a cached one
    await within(item).findByTestId("review-document-checked");
    expect(api.file).toHaveBeenCalledTimes(2);
    await userEvent.click(within(item).getByTestId("review-verify"));
    await waitFor(() => expect(api.reviewCredential).toHaveBeenCalledTimes(2));
  });

  it("0031: the decision names the review it was taken on; a stale one is a clear conflict with a reload, never a silent second decision", async () => {
    api.reviewCredential.mockRejectedValueOnce(new TwinApiError(409, "conflict", "another decision was recorded on this credential since this screen was loaded"));
    const item = await openQueue(credential({ in_force: true, latest_review: { ...verified, review_uid: "rv-1" } }));
    await userEvent.selectOptions(within(item).getByTestId("review-method"), "manual_register_lookup");
    await userEvent.type(within(item).getByTestId("review-register"), "EBK public register (TEST)");
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "complaint received (TEST)");
    await userEvent.click(within(item).getByTestId("review-suspend"));
    expect(api.reviewCredential.mock.calls[0][1]).toMatchObject({ decision: "suspended", if_latest_review: "rv-1" });
    const err = await within(item).findByTestId("review-error");
    expect(err).toHaveTextContent("another decision was recorded");
    expect(within(err).getByTestId("review-conflict")).toHaveTextContent("Nothing was recorded by this click");
    expect(within(err).getByTestId("review-reload")).toBeInTheDocument();
    expect(within(err).queryByTestId("review-reopen-document")).toBeNull();
  });

  it("0031: a pending credential has no earlier decision to name: none is sent", async () => {
    api.reviewCredential.mockResolvedValue({ review: { decision: "rejected", in_force: false } });
    const item = await openQueue(credential({ documents: [] }));
    await userEvent.selectOptions(within(item).getByTestId("review-method"), "manual_register_lookup");
    await userEvent.type(within(item).getByTestId("review-register"), "EBK public register (TEST)");
    await userEvent.type(within(item).getByRole("textbox", { name: "Reason (recorded)" }), "not on the register (TEST)");
    await userEvent.click(within(item).getByTestId("review-reject"));
    expect(api.reviewCredential.mock.calls[0][1]).not.toHaveProperty("if_latest_review");
  });

  it("0031: inspector_subject may be null — nothing renders 'null'; 'Your inspection' follows inspector_is_caller only", async () => {
    await openInspections(view("assigned_professional", "submitted", [
      { ...inspection("submitted"), inspection_uid: "i-other", inspector_subject: null, inspector_is_caller: false },
      { ...inspection("submitted"), inspection_uid: "i-mine", inspector_is_caller: true }]));
    const items = screen.getAllByTestId("inspection-item");
    expect(within(items[0]).queryByTestId("inspection-mine")).toBeNull();
    expect(within(items[1]).getByTestId("inspection-mine")).toHaveTextContent("Your inspection");
    expect(screen.getByTestId("inspection-panel").textContent).not.toMatch(/\bnull\b|undefined/);
  });

  it("API: a replayed submission is a success; a malformed file and the two 503 codes each have their own plain message, entries kept", async () => {
    api.me.mockResolvedValue({ credentials: [credential({ in_force: true, latest_review: verified })], verification_note: "" });
    api.submit.mockRejectedValueOnce(new TwinApiError(422, "invalid_input", "x", null, { reason: "malformed_file" }));
    api.submit.mockRejectedValueOnce(new TwinApiError(503, "evidence_store_unavailable", "x"));
    api.submit.mockRejectedValueOnce(new TwinApiError(503, "rate_limit_unavailable", "x"));
    api.submit.mockResolvedValueOnce({ inspection: { inspection_uid: "i-9", replay: true, files: [] } });
    await openInspections(view("assigned_professional", "submitted", []));
    const form = await screen.findByTestId("inspection-submit");
    await userEvent.type(within(form).getByTestId("inspection-findings-input"), "Hairline cracking (TEST FIXTURE)");
    await userEvent.type(within(form).getByTestId("inspection-scope-input"), "walls (TEST)");
    await userEvent.upload(within(form).getByTestId("inspection-report"), new File([BYTES], "report.pdf", { type: "application/pdf" }));
    for (const want of ["not a readable file of its type", "The evidence store is not available right now", "cannot check its request limits right now"]) {
      await userEvent.click(within(form).getByTestId("inspection-submit-button"));
      await waitFor(() => expect(within(form).getByTestId("inspection-submit-error")).toHaveTextContent(want));
      expect(within(form).getByTestId("inspection-findings-input")).toHaveValue("Hairline cracking (TEST FIXTURE)");
      expect(within(form).getByTestId("inspection-submit-button")).toBeEnabled();     // the same button is the retry
    }
    api.inspections.mockResolvedValue(view("assigned_professional", "submitted"));
    await userEvent.click(within(form).getByTestId("inspection-submit-button"));     // answered as a replay: the inspection is on record
    await waitFor(() => expect(api.inspections).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("inspection-item")).toBeInTheDocument();
    expect(screen.queryByTestId("inspection-submit-error")).toBeNull();
  });

  // ---- M13-H20: states -----------------------------------------------------------------------------------------------------
  it("H20 loading, then an empty list said in words; a failed read offers a retry that works", async () => {
    let release: (v: unknown) => void = () => {};
    api.inspections.mockImplementationOnce(() => new Promise((r) => { release = r; }));
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("inspections-load"));
    expect(screen.getByText("Asking for the inspections…")).toBeInTheDocument();
    await act(async () => { release(view("owner", "submitted", [])); });
    expect(await screen.findByTestId("inspections-empty")).toHaveTextContent("not evidence of good condition");
  });

  it("H20 a failed read shows the error with a retry; the retry reads again", async () => {
    api.inspections.mockRejectedValueOnce(new TwinApiError(503, "database_unavailable", "The service is temporarily unavailable", "req-1"));
    render(<InspectionPanel wspId={WSP} />);
    await userEvent.click(screen.getByTestId("inspections-load"));
    expect(await screen.findByText("The inspections could not be loaded")).toBeInTheDocument();
    api.inspections.mockResolvedValue(view("owner"));
    await userEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    expect(await screen.findByTestId("inspection-list")).toBeInTheDocument();
    expect(api.inspections).toHaveBeenCalledTimes(2);
  });

  it("H20 a double click on a decision sends ONE request; the button is disabled while it is in flight", async () => {
    let release: (v: unknown) => void = () => {};
    api.transition.mockImplementation(() => new Promise((r) => { release = r; }));
    await openInspections(view("credential_reviewer", "submitted"));
    const take = screen.getByTestId("inspection-under_review");
    await userEvent.dblClick(take);
    expect(api.transition).toHaveBeenCalledTimes(1);
    expect(take).toBeDisabled();
    expect(screen.getByTestId("inspection-rejected")).toBeDisabled();            // nor a competing decision meanwhile
    await act(async () => { release({ transition: { state: "under_review" } }); });
  });

  it("H20 a decision the server refuses is shown as refused, with a reload; a session that ended mid-action says nothing was saved", async () => {
    api.transition.mockRejectedValueOnce(new TwinApiError(422, "invalid_input", "under_review → under_review is not a transition of the evidence states (06 §6.2)"));
    await openInspections(view("credential_reviewer", "submitted"));
    await userEvent.click(screen.getByTestId("inspection-under_review"));
    const err = await screen.findByTestId("inspection-action-error");
    expect(err).toHaveTextContent("is not a transition of the evidence states");
    expect(within(err).getByTestId("inspection-action-reload")).toBeInTheDocument();
    api.transition.mockRejectedValueOnce(new TwinApiError(401, "unauthenticated", "x"));
    await userEvent.click(screen.getByTestId("inspection-under_review"));
    await waitFor(() => expect(screen.getByTestId("inspection-action-error")).toHaveTextContent("Your session ended before this was recorded. Nothing was saved"));
    expect(screen.getByTestId("inspection-action-error")).toHaveAttribute("data-status", "401");
  });

  it("H20 an upload that fails keeps the entries, says nothing was recorded, and the retry is the SAME submission (one idempotency key)", async () => {
    api.me.mockResolvedValue({ credentials: [credential({ in_force: true, latest_review: verified })], verification_note: "" });
    api.submit.mockRejectedValueOnce(new TwinApiError(0, "network_error", "The identity service could not be reached"));
    api.submit.mockResolvedValueOnce({ inspection: { inspection_uid: "i-9", files: [] } });
    await openInspections(view("assigned_professional", "submitted", []));
    const form = await screen.findByTestId("inspection-submit");
    await userEvent.type(within(form).getByTestId("inspection-findings-input"), "Hairline cracking (TEST FIXTURE)");
    await userEvent.type(within(form).getByTestId("inspection-scope-input"), "walls (TEST)");
    await userEvent.upload(within(form).getByTestId("inspection-report"), new File([BYTES], "report.pdf", { type: "application/pdf" }));
    await userEvent.click(within(form).getByTestId("inspection-submit-button"));
    const err = await within(form).findByTestId("inspection-submit-error");
    expect(err).toHaveTextContent("nothing was recorded");
    expect(err).toHaveTextContent("the same inspection is never recorded twice");
    expect(within(form).getByTestId("inspection-findings-input")).toHaveValue("Hairline cracking (TEST FIXTURE)");
    await userEvent.click(within(form).getByTestId("inspection-submit-button"));
    await waitFor(() => expect(api.submit).toHaveBeenCalledTimes(2));
    expect(api.submit.mock.calls[1][0].idempotency_key).toBe(api.submit.mock.calls[0][0].idempotency_key);
  });

  it("H20 files over the service's limits are refused before anything is sent", async () => {
    api.me.mockResolvedValue({ credentials: [credential({ in_force: true, latest_review: verified })], verification_note: "" });
    await openInspections(view("assigned_professional", "submitted", []));
    const form = await screen.findByTestId("inspection-submit");
    const big = new File([new Uint8Array(5 * 1024 * 1024 + 1)], "big.pdf", { type: "application/pdf" });
    await userEvent.upload(within(form).getByTestId("inspection-report"), big);
    expect(await within(form).findByTestId("inspection-submit-size")).toHaveTextContent("larger than 5 MB");
    expect(within(form).getByTestId("inspection-submit-button")).toBeDisabled();
    expect(api.submit).not.toHaveBeenCalled();
  });

  it("a reason sent as a header is one line of Latin-1 at most 280 characters", () => {
    expect(headerText("  why\nI need — it ✓ ")).toBe("why I need it");
    expect(headerText("x".repeat(400))).toHaveLength(280);
    expect(headerText(undefined)).toBe("");
  });
});
