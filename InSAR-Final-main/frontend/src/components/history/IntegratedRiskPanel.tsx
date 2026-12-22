/**
 * "Integrated risk (screening)" of a building (M15-REQ-2; PE/twin/risk through the twin API).
 *
 * Coverage-aware composition: the answer is a STATE with its inputs — never a score, never a colour that reads as
 * "fine", and never "safe" from a missing input (02 §4.4, 04 §7, 06 §6.3, ADR-0009). Every input shows its method,
 * its dates, its coverage state and, when it does not count, why. Read on an explicit action.
 */
import { useState } from "react";
import { TwinApiError } from "../../lib/twinApi";
import { historyApi, type RiskAnswer } from "../../lib/historyApi";
import { Chip, ErrorNote, Section, Spinner, when } from "../identity/ui";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";

type Load = { state: "idle" } | { state: "loading" } | { state: "error"; error: TwinApiError } | { state: "ready"; view: RiskAnswer };

export function IntegratedRiskPanel({ wspId }: { wspId: string }) {
  const [s, set] = useState<Load>({ state: "idle" });
  const load = () => {
    set({ state: "loading" });
    historyApi.integratedRisk(wspId).then((view) => set({ state: "ready", view }))
      .catch((e) => set({ state: "error", error: e instanceof TwinApiError ? e : new TwinApiError(0, "error", "The assessment could not be read") }));
  };
  return (
    <Section title="Integrated risk (screening)">
      <div data-testid="risk-panel" data-wsp={wspId}>
        {s.state === "idle" && (
          <>
            <button type="button" className={button} onClick={load} data-testid="risk-load">Assess with every input</button>
            <p className={`${small} mt-1`}>Combines ground movement, flood, landslide, infrastructure and condition — and says which are missing.</p>
          </>
        )}
        {s.state === "loading" && <Spinner label="Gathering every input…" />}
        {s.state === "error" && <ErrorNote title="The assessment could not be loaded" message={s.error.message} requestId={s.error.requestId} onRetry={load} />}
        {s.state === "ready" && (
          <div data-testid="risk-result" data-composite={s.view.composite_state}>
            <div className="flex flex-wrap items-center gap-1">
              {/* never green: the composite is a statement of what is known, not a verdict */}
              <Chip tone={s.view.composite_state === "screening_complete" ? "cyan" : "amber"}>{s.view.composite_label}</Chip>
              <span className={small} data-testid="risk-count">{s.view.inputs_assessed} of {s.view.inputs_total} inputs assessed</span>
              {s.view.development_data && <Chip tone="amber">Development data</Chip>}
            </div>
            <p className={`${small} mt-1`} data-testid="risk-disclaimer">{s.view.disclaimer}</p>
            <ul className="m-0 mt-2 flex list-none flex-col gap-1 p-0" data-testid="risk-inputs">
              {s.view.inputs.map((i) => (
                <li key={i.input} className="rounded border border-wire-800 px-2 py-1 text-xs" data-testid="risk-input" data-input={i.input} data-assessed={i.assessed ? "true" : "false"}>
                  <div className="flex flex-wrap items-center gap-1">
                    <span className="font-semibold text-slate-200">{i.title}</span>
                    <Chip tone={i.assessed ? "cyan" : "neutral"}>{i.coverage_state.replace(/_/g, " ")}</Chip>
                    <span className={small}>{i.scope}</span>
                  </div>
                  <p className={`${small} mt-0.5`}>{i.method}{i.observed.from ? ` · evaluated ${when(i.observed.from)}${i.observed.to && i.observed.to !== i.observed.from ? ` – ${when(i.observed.to)}` : ""}` : ""}</p>
                  {!i.assessed && <p className="m-0 mt-0.5 text-[11px] text-amber-200" data-testid="risk-missing">Not counted: {i.missing_because}</p>}
                </li>
              ))}
            </ul>
            <p className={`${small} mt-2`}>{s.view.composition_rule}.</p>
          </div>
        )}
      </div>
    </Section>
  );
}
