/**
 * "History and time" of a permanent identity (M15; PE/twin/history through the twin API).
 *
 * The 4D twin is the record of real changes, not an animation (02 §7.3). Two times, never conflated (04 §6):
 *   "Facts about"  valid_at — the instant the facts describe
 *   "As known on"  known_at — what the twin believed then (a correction recorded later does not rewrite the past)
 * A comparison of two instants is computed from the stored versions; nothing is interpolated.
 * Every read is asked for on an explicit action. An attribute without a value was not observed — never "low" or "safe".
 */
import { useState } from "react";
import { TwinApiError } from "../../lib/twinApi";
import { historyApi, localToIso, type CompareAnswer, type HistoryAnswer, type StateAnswer } from "../../lib/historyApi";
import { Chip, ErrorNote, Section, Spinner, when } from "../identity/ui";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan disabled:opacity-50";
const input = "w-full rounded border border-wire-700 bg-transparent px-2 py-1 text-xs text-slate-200";
const labelCls = "mt-2 block text-[11px] text-slate-400";

type Load<T> = { state: "idle" } | { state: "loading" } | { state: "error"; error: TwinApiError } | { state: "ready"; view: T };
const asError = (err: unknown, fallback: string) => (err instanceof TwinApiError ? err : new TwinApiError(0, "error", fallback));

function useLoad<T>(): [Load<T>, (p: Promise<T>) => void] {
  const [s, set] = useState<Load<T>>({ state: "idle" });
  return [s, (p) => { set({ state: "loading" }); p.then((view) => set({ state: "ready", view })).catch((e) => set({ state: "error", error: asError(e, "The history could not be read") })); }];
}

export const KIND_LABEL: Record<string, string> = {
  geometry_recorded: "Footprint recorded", geometry_superseded: "Footprint corrected (superseded)",
  assertion_recorded: "Value recorded", assertion_superseded: "Value corrected (superseded)",
  observation_recorded: "Observation recorded",
};
const kindLabel = (k: string) => KIND_LABEL[k] ?? (k.startsWith("lineage_") ? `Identity event: ${k.slice(8).replace(/_/g, " ")}` : k);
const val = (v: unknown, unit?: string | null) => (v === null || v === undefined ? "—" : `${typeof v === "object" ? JSON.stringify(v) : String(v)}${unit && unit !== "1" ? ` ${unit}` : ""}`);
const period = (from: string | null, to: string | null) => `${from ? when(from) : "always"} → ${to ? when(to) : "open"}`;
const IDENTITY_STATE: Record<string, string> = {
  current: "Current identity", ended: "Ended (see lineage)", not_yet_issued: "Not yet issued at that instant",
  not_yet_valid: "Not yet valid at that instant",
};

export function HistoryPanel({ wspId }: { wspId: string }) {
  const [hist, loadHist] = useLoad<HistoryAnswer>();
  const [st, loadState] = useLoad<StateAnswer>();
  const [cmp, loadCmp] = useLoad<CompareAnswer>();
  const [validAt, setValidAt] = useState("");
  const [knownAt, setKnownAt] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");

  return (
    <Section title="History and time (4D)">
      <div data-testid="history-panel" data-wsp={wspId}>
        <p className={small}>The recorded changes of this building, each with the period it describes. Nothing is interpolated; a value that was
          corrected later stays in the history.</p>

        <div className="mt-2" data-testid="history-timeline">
          {hist.state === "idle" && <button type="button" className={button} onClick={() => loadHist(historyApi.history(wspId))} data-testid="history-load">Show history</button>}
          {hist.state === "loading" && <Spinner label="Reading the history…" />}
          {hist.state === "error" && <ErrorNote title="The history could not be loaded" message={hist.error.message} requestId={hist.error.requestId} onRetry={() => loadHist(historyApi.history(wspId))} />}
          {hist.state === "ready" && (
            <>
              <ol className="m-0 flex list-none flex-col gap-1 p-0" data-testid="history-events">
                {hist.view.events.map((e, i) => (
                  <li key={`${e.kind}-${e.ref}-${i}`} className="rounded border border-wire-800 px-2 py-1 text-xs" data-testid="history-event" data-kind={e.kind}>
                    <span className="text-slate-400">{when(e.at)}</span>{" "}
                    <span className="font-semibold text-slate-200">{kindLabel(e.kind)}</span>
                    {e.attribute && <span className="text-slate-300"> · {e.attribute.replace(/_/g, " ")} = {val(e.value, e.unit)}</span>}
                    <span className={`${small} block`}>describes {period(e.valid_from, e.valid_to)}{e.origin_class === "simulated" ? " · simulated (development data)" : ""}</span>
                  </li>
                ))}
              </ol>
              {hist.view.events.length === 0 && <p className={small} data-testid="history-empty">Nothing is recorded about this building that you may see.</p>}
              {hist.view.truncated && <p className={small}>Only the most recent {hist.view.count} changes are shown.</p>}
            </>
          )}
        </div>

        <div className="mt-3 border-t border-wire-800 pt-2" data-testid="history-asof">
          <p className="m-0 text-xs font-semibold text-slate-200">The building at an instant</p>
          <label htmlFor={`h-valid-${wspId}`} className={labelCls}>Facts about (valid at)</label>
          <input id={`h-valid-${wspId}`} type="datetime-local" className={input} value={validAt} onChange={(e) => setValidAt(e.target.value)} data-testid="history-valid-at" />
          <label htmlFor={`h-known-${wspId}`} className={labelCls}>As known on (empty = now)</label>
          <input id={`h-known-${wspId}`} type="datetime-local" className={input} value={knownAt} onChange={(e) => setKnownAt(e.target.value)} data-testid="history-known-at" />
          <button type="button" className={`${button} mt-2`} onClick={() => loadState(historyApi.state(wspId, localToIso(validAt), localToIso(knownAt)))} data-testid="history-state-load">Show the building then</button>
          {st.state === "loading" && <Spinner label="Reading what was known…" />}
          {st.state === "error" && <ErrorNote title="The state could not be read" message={st.error.message} requestId={st.error.requestId} />}
          {st.state === "ready" && (
            <div className="mt-2 text-xs" data-testid="history-state" data-identity={st.view.identity.state}>
              <p className={small}>Facts about {when(st.view.as_of.valid_at)}, as known on {when(st.view.as_of.known_at)}.</p>
              <Chip tone={st.view.identity.state === "current" ? "cyan" : "amber"}>{IDENTITY_STATE[st.view.identity.state] ?? st.view.identity.state}</Chip>
              <p className="m-0 mt-1 text-slate-300" data-testid="history-state-geometry">
                {st.view.geometry ? `Footprint version ${st.view.geometry.version} · ${Math.round(st.view.geometry.area_m2)} m²` : "No footprint was known for that instant."}
              </p>
              <ul className="m-0 mt-1 flex list-none flex-col gap-0.5 p-0">
                {st.view.attributes.map((a) => (
                  <li key={a.attribute} data-testid="history-state-attribute" data-attribute={a.attribute}>
                    {a.attribute.replace(/_/g, " ")}: <span className="text-slate-100">{val(a.value, a.unit)}</span>
                    {a.has_conflict && <span className="text-amber-300"> · other values were recorded too</span>}
                    {a.rests_on_simulation && <span className="text-slate-400"> · simulated</span>}
                  </li>
                ))}
              </ul>
              {st.view.attributes.length === 0 && <p className={small}>No attribute was recorded for that instant — that is not a low or safe value.</p>}
            </div>
          )}
        </div>

        <div className="mt-3 border-t border-wire-800 pt-2" data-testid="history-compare">
          <p className="m-0 text-xs font-semibold text-slate-200">Compare two instants</p>
          <label htmlFor={`h-from-${wspId}`} className={labelCls}>From</label>
          <input id={`h-from-${wspId}`} type="datetime-local" className={input} value={from} onChange={(e) => setFrom(e.target.value)} data-testid="history-compare-from" />
          <label htmlFor={`h-to-${wspId}`} className={labelCls}>To</label>
          <input id={`h-to-${wspId}`} type="datetime-local" className={input} value={to} onChange={(e) => setTo(e.target.value)} data-testid="history-compare-to" />
          <button type="button" className={`${button} mt-2`} disabled={!from || !to}
                  onClick={() => loadCmp(historyApi.compare(wspId, localToIso(from) as string, localToIso(to) as string, localToIso(knownAt)))}
                  data-testid="history-compare-load">Compare</button>
          {cmp.state === "loading" && <Spinner label="Comparing the recorded versions…" />}
          {cmp.state === "error" && <ErrorNote title="The comparison could not be made" message={cmp.error.message} requestId={cmp.error.requestId} />}
          {cmp.state === "ready" && (
            <div className="mt-2 text-xs" data-testid="history-compare-result">
              <p className={small}>{cmp.view.note}.</p>
              <p className="m-0 text-slate-300" data-testid="history-compare-geometry">Footprint: {cmp.view.geometry.change.replace(/_/g, " ")}
                {cmp.view.geometry.area_m2_delta !== undefined ? ` (${cmp.view.geometry.area_m2_delta >= 0 ? "+" : ""}${Math.round(cmp.view.geometry.area_m2_delta)} m²)` : ""}</p>
              <ul className="m-0 mt-1 flex list-none flex-col gap-0.5 p-0">
                {cmp.view.attributes.map((c) => (
                  <li key={c.attribute} data-testid="history-compare-attribute" data-change={c.change}>
                    {c.attribute.replace(/_/g, " ")}: {c.change.replace(/_/g, " ")}
                    {c.change === "changed" && <span className="text-slate-100"> ({val(c.from?.value, c.from?.unit)} → {val(c.to?.value, c.to?.unit)})</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
    </Section>
  );
}
