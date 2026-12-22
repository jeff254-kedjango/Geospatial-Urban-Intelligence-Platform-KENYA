# ADR-0004: Provenance, confidence and bi-temporal assertions

- **Decision ID:** ADR-0004
- **Status:** Agreed — validated as implemented (OD-57, DECIDED 2026-12-22, derived under the Owner's direction of that
  day; [register](../m5-2/owner-decision-register.md#update-2026-12-22-decisions-derived-by-engineering)). The P-03
  history-view performance stays a separate measurement on the reference environment. *(Was: Recommended — awaiting
  validation.)*
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Material attributes and analytical outputs must be traceable. InSAR has generation manifests (`scripts/datasets.py`) but records no source versions for Open Buildings, SoilGrids, CHIRPS or GRACE.

## Decision
Every geometry version, attribute assertion, observation and result references a `provenance` record. Attributes are stored as bi-temporal assertions. A missing record surfaces as `PROVENANCE MISSING`, never as verified. Existing InSAR manifests map into `processing_run`.

## Alternatives considered
(a) Columns on the asset table (current InSAR style). (b) A free-text source note.

## Reasons for selection
Columns cannot hold conflicting or historical values. Free text is not queryable.

## Trade-offs
Storage and query complexity: the 'current value' views must be fast.

## Dependencies
ADR-0001, ADR-0003.

## Risks
Performance of the history views (P-03).

## Evidence
`InSAR-Final-main/backend/scripts/datasets.py`, `provenance.py`.

## Reconciliation of 2026-12-22 — validated as implemented; M15 builds the history reads on it

*Dated addition; nothing above is rewritten.* OD-57 is decided as option (a): the model of this record — provenance on
every geometry version, assertion, observation and result; bi-temporal assertions; `PROVENANCE MISSING` surfaced; unknown
confidence never 1.0 — is the validated model, as implemented since M5.2 (04 §5 – §7). M12-D4 is answered with it: an
owner's unverified declaration ranks below measured remote sensing (tier 4). Twin migration 0030 (M15) adds the reads the
record implies — "what did we believe at `known_at` about `valid_at`" for assertions, geometry versions and coverage —
and defines the current value as that belief at (now, now), so the two can never diverge. Tests:
`twin/tests/test_m15_bitemporal.py`. The named risk — P-03 on the history views — is measured on the development host for
information only (the reads are inlined SQL and use the asset index); the P-03 claim needs the reference environment.
