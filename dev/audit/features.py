"""The Commerce feature acceptance register (M13 / WP-C13, AC-C13-4): "Every feature F-01 … F-55 is PASS in the acceptance
register, or carries an owner-recorded waiver" (15 §11 item 10).

The register is a table in docs/commerce/feature-acceptance-register.md between the markers below. Each row names a
feature of the traceability matrix (15 §12) and the milestone criteria that accept it (``M7:AC-C7-1``, …) — the
"Acceptance test" column of 15 §12, resolved to the criterion that carries the named test file where the matrix names
a file. A row carries NO status: the status of a feature is DERIVED here, now, from the recorded results of its
criteria on the current tree (results.evaluate — the same STALE / HISTORICAL rules as `pe-audit status`):

  PASS                   every criterion is a current PASS
  PASS WITH LIMITATIONS  every criterion is a current pass, at least one with a recorded limitation
  FAIL / BLOCKED         a criterion is recorded so on the current tree
  NOT RUN                a criterion has no result at all
  NOT VERIFIED           a criterion's result is not current (STALE, HISTORICAL, EVIDENCE MISSING, INCOMPLETE) or is
                         itself NOT VERIFIED / NEEDS OWNER DECISION

A feature that is not a pass is accepted only by an OWNER-RECORDED WAIVER: the "Waiver" cell names a record (a
repository path, optionally `#anchor`) that exists, names the feature id and says "waive". Engineering never writes such
a record (CLAUDE.md §5); this tool only checks that one exists.

The check also holds the register to the specification: every F-01 … F-55 of 15 §12 appears exactly once, and every
acceptance criterion id that 15 §12 names for a feature is among that feature's criteria.

    python -m PE.dev.audit features [--json]          (dev/audit/pe-audit features)   exit 0 = every feature accepted
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import model, results

REGISTER = "docs/commerce/feature-acceptance-register.md"
PLAN = "docs/insar-city-digital-twin/15-commerce-development-plan-m7-m13.md"
BEGIN = "<!-- feature-register:begin -->"
END = "<!-- feature-register:end -->"
FEATURES = [f"F-{n:02d}" for n in range(1, 56)]
ORDER = ("FAIL", "BLOCKED", "NOT RUN", "NOT VERIFIED", "PASS WITH LIMITATIONS", "PASS")
_CRIT = re.compile(r"^(M\d{1,2}):([A-Za-z0-9][A-Za-z0-9_.-]*)$")
_AC = re.compile(r"AC-C(\d+)-(\d+)(?:\s*…\s*(\d+))?")


@dataclass
class Row:
    fid: str
    feature: str
    criteria: list[tuple[str, str]]
    decisions: str
    waiver: str


@dataclass
class Outcome:
    row: Row
    status: str
    criteria: list[dict] = field(default_factory=list)
    waiver_ok: bool = False
    waiver_reason: str = ""

    @property
    def accepted(self) -> bool:
        return self.status in model.PASSING or self.waiver_ok


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_register(text: str) -> tuple[list[Row], list[str]]:
    errs: list[str] = []
    if BEGIN not in text or END not in text:
        return [], [f"{REGISTER}: the markers {BEGIN} … {END} are missing"]
    body = text.split(BEGIN, 1)[1].split(END, 1)[0]
    rows: list[Row] = []
    for line in body.splitlines():
        if not line.strip().startswith("| F-"):
            continue
        cells = _cells(line)
        if len(cells) != 5:
            errs.append(f"{REGISTER}: row {cells[0] if cells else '?'} has {len(cells)} cells, expected 5 "
                        "(ID | Feature | Criteria | Open decisions | Waiver)")
            continue
        fid, feature, crits, decisions, waiver = cells
        parsed: list[tuple[str, str]] = []
        for token in [t.strip().strip("`") for t in crits.split(",") if t.strip()]:
            m = _CRIT.match(token)
            if not m:
                errs.append(f"{REGISTER}: {fid}: criterion {token!r} is not `M<N>:<criterion id>`")
                continue
            parsed.append((m.group(1), m.group(2)))
        if not parsed:
            errs.append(f"{REGISTER}: {fid}: names no criterion")
        rows.append(Row(fid, feature, parsed, decisions, waiver.strip().strip("`")))
    return rows, errs


def plan_acceptance(text: str) -> dict[str, set[str]]:
    """F-id → what 15 §12 names in its "Acceptance test" column: AC-C… ids (ranges "AC-C8-1 … 7" expanded) and test
    file names (`test_x.py`)."""
    out: dict[str, set[str]] = {}
    section = text.split("## 12. Feature traceability matrix", 1)[-1].split("\n## 13.", 1)[0]
    for line in section.splitlines():
        cells = _cells(line) if line.startswith("| F-") else []
        if len(cells) < 9 or not re.fullmatch(r"F-\d\d", cells[0]):
            continue
        ids: set[str] = set()
        for m in _AC.finditer(cells[7]):
            wp, first, last = int(m.group(1)), int(m.group(2)), int(m.group(3) or m.group(2))
            ids.update(f"AC-C{wp}-{n}" for n in range(first, last + 1))
        ids.update(re.findall(r"test_\w+\.py", cells[7]))
        out.setdefault(cells[0], set()).update(ids)
    return out


def _status_of(state: results.State) -> str:
    if state.passing:
        return state.effective
    if state.current and state.effective in ("FAIL", "BLOCKED"):
        return state.effective
    if state.result is None and state.effective == "NOT RUN":
        return "NOT RUN"
    return "NOT VERIFIED"


def _waiver(repo: Path, row: Row) -> tuple[bool, str]:
    if not row.waiver or row.waiver in ("—", "-"):
        return False, "no waiver recorded"
    path = repo / row.waiver.split("#", 1)[0]
    if not path.is_file():
        return False, f"the waiver record {row.waiver} does not exist"
    text = path.read_text(encoding="utf-8", errors="replace")
    if row.fid not in text or "waive" not in text.lower():
        return False, f"the waiver record {row.waiver} does not name {row.fid} as waived"
    return True, f"owner-recorded waiver: {row.waiver}"


def evaluate(repo: Path) -> tuple[list[Outcome], list[str]]:
    reg = repo / REGISTER
    if not reg.is_file():
        return [], [f"{REGISTER} does not exist"]
    rows, errs = parse_register(reg.read_text(encoding="utf-8"))
    seen: dict[str, int] = {}
    for r in rows:
        seen[r.fid] = seen.get(r.fid, 0) + 1
    errs += [f"{REGISTER}: {f} is missing (15 §12 lists it)" for f in FEATURES if f not in seen]
    errs += [f"{REGISTER}: {f} appears {n} times" for f, n in seen.items() if n > 1]
    errs += [f"{REGISTER}: {f} is not a feature of 15 §12" for f in seen if f not in FEATURES]
    plan = repo / PLAN
    spec = plan_acceptance(plan.read_text(encoding="utf-8")) if plan.is_file() else {}
    if not spec:
        errs.append(f"{PLAN}: no feature rows found in §12")
    milestones: dict[str, tuple[model.Milestone, dict]] = {}
    outcomes: list[Outcome] = []
    for row in rows:
        named = {cid for _, cid in row.criteria}
        wanted = spec.get(row.fid, set())
        for missing in sorted(w for w in wanted - named if not w.endswith(".py")):
            errs.append(f"{REGISTER}: {row.fid}: 15 §12 names {missing} as its acceptance test; the row omits it")
        out = Outcome(row, "PASS")
        worst = "PASS"
        run_files: set[str] = set()
        for mid, cid in row.criteria:
            if mid not in milestones:
                try:
                    ms = model.load(repo, mid)
                except model.DefinitionError as exc:
                    errs.append(f"{REGISTER}: {row.fid}: {exc}")
                    continue
                milestones[mid] = (ms, results.load(repo, mid))
            ms, data = milestones[mid]
            crit = ms.criterion(cid)
            if crit is None:
                errs.append(f"{REGISTER}: {row.fid}: {mid} has no criterion {cid}")
                continue
            run_files.update(Path(t).name for t in crit.target_files())
            st = results.evaluate(repo, crit, data["criteria"].get(cid))
            status = _status_of(st)
            out.criteria.append({"criterion": f"{mid}:{cid}", "state": st.effective, "recorded": st.recorded,
                                 "current": st.current, "status": status, "reason": st.reason,
                                 "limitations": (st.result or {}).get("limitations", "") if st.passing else "",
                                 "evidence": (st.result or {}).get("evidence", []),
                                 "date": str((st.result or {}).get("date", ""))[:10]})
            if ORDER.index(status) < ORDER.index(worst):
                worst = status
        for test_file in sorted(w for w in wanted if w.endswith(".py") and w not in run_files):
            # the specification names a test that none of the row's criteria runs: the feature is not verified by it
            out.criteria.append({"criterion": f"15 §12:{test_file}", "state": "NOT WIRED", "recorded": "",
                                 "current": False, "status": "NOT VERIFIED", "evidence": [], "date": "",
                                 "limitations": "", "reason": f"15 §12 names {test_file}; no criterion of this row runs it"})
            if ORDER.index("NOT VERIFIED") < ORDER.index(worst):
                worst = "NOT VERIFIED"
        out.status = worst
        out.waiver_ok, out.waiver_reason = _waiver(repo, row)
        outcomes.append(out)
    return outcomes, errs


def report(outcomes: list[Outcome], errs: list[str]) -> tuple[int, list[str]]:
    lines = []
    w = 22
    lines.append(f"{'feature':<6}  {'status':<{w}}  {'accepted':<8}  criteria (state now)")
    for o in outcomes:
        crit = ", ".join(f"{c['criterion']}={c['state']}" for c in o.criteria)
        acc = "yes" if o.accepted else ("waived" if o.waiver_ok else "NO")
        lines.append(f"{o.row.fid:<6}  {o.status:<{w}}  {acc:<8}  {crit}")
    open_ = [o for o in outcomes if not o.accepted]
    counts = {s: sum(1 for o in outcomes if o.status == s) for s in ORDER}
    lines.append("")
    lines.append("counts: " + ", ".join(f"{s} {n}" for s, n in counts.items() if n) + f"; waived {sum(o.waiver_ok for o in outcomes)}")
    for e in errs:
        lines.append(f"REGISTER ERROR: {e}")
    ok = not errs and not open_ and len(outcomes) == len(FEATURES)
    if ok:
        lines.append(f"AC-C13-4: every feature F-01 … F-55 is accepted ({len(outcomes)}/{len(FEATURES)})")
    else:
        lines.append(f"AC-C13-4: NOT MET — {len(outcomes) - len(open_)}/{len(FEATURES)} features accepted; "
                     f"{len(open_)} neither a current pass nor waived; {len(errs)} register error(s)")
        for o in open_:
            need = "; ".join(f"{c['criterion']} {c['state']}" + (f" ({c['reason']})" if c['reason'] and not c['current'] else "")
                             for c in o.criteria if c["status"] not in model.PASSING)
            lines.append(f"  {o.row.fid} {o.status}: needs a current pass of {need or '—'} — or an owner-recorded waiver")
    return (0 if ok else 1), lines


def main(repo: Path, as_json: bool = False) -> int:
    outcomes, errs = evaluate(repo)
    rc, lines = report(outcomes, errs)
    if as_json:
        print(json.dumps({"accepted": rc == 0, "errors": errs, "features": [
            {"id": o.row.fid, "feature": o.row.feature, "status": o.status, "accepted": o.accepted,
             "waiver": o.waiver_reason, "open_decisions": o.row.decisions, "criteria": o.criteria}
            for o in outcomes]}, indent=2, ensure_ascii=False))
    else:
        print("\n".join(lines))
        print("A feature's status is derived from its criteria's recorded results on the current tree; it is an engineering "
              "result, not Owner acceptance. Only the Owner records a waiver.")
    return rc
