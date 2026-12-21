"""Tests of the Commerce feature register check (dev/audit/features.py, AC-C13-4). Throwaway directories only; reuses the
throwaway repository of test_audit (milestone M2 with AC-T-1 / AC-T-2)."""
from __future__ import annotations

import unittest

from PE.dev.audit import features

from .test_audit import Case

PLAN_HEAD = "# Plan\n\n## 12. Feature traceability matrix\n\n| ID | F | A | S | E | M | P | Acceptance test | OD |\n|---|---|---|---|---|---|---|---|---|\n"


class FeatureCase(Case):
    def setUp(self):
        super().setUp()
        self.plan_cells: dict[str, str] = {}
        self.rows: dict[str, str] = {f: f"| {f} | feature {f} | `M2:AC-T-1` | — | — |" for f in features.FEATURES}
        self.write()

    def write(self):
        plan = PLAN_HEAD + "".join(f"| {f} | feature | 11.1 | X | e | M2 | — | {self.plan_cells.get(f, 'AC-T-1')} | — |\n"
                                   for f in features.FEATURES) + "\n## 13. Next\n"
        self.repo.write(features.PLAN, plan)
        body = "\n".join(r for r in self.rows.values() if r)
        self.repo.write(features.REGISTER, f"# Register\n\n{features.BEGIN}\n| ID | Feature | Criteria | Open decisions | Waiver |\n"
                        f"|---|---|---|---|---|\n{body}\n{features.END}\n")

    def check(self):
        outcomes, errs = features.evaluate(self.repo.root)
        rc, lines = features.report(outcomes, errs)
        return rc, {o.row.fid: o for o in outcomes}, errs, lines


class TestFeatureRegister(FeatureCase):
    def test_every_feature_a_current_pass_is_accepted(self):
        self.repo.passed("AC-T-1")
        rc, out, errs, _ = self.check()
        self.assertEqual((rc, errs), (0, []))
        self.assertEqual({o.status for o in out.values()}, {"PASS"})

    def test_a_limitation_is_carried_and_still_accepted(self):
        self.repo.passed("AC-T-1", status="PASS WITH LIMITATIONS", limitations="component evidence only")
        rc, out, _, _ = self.check()
        self.assertEqual(rc, 0)
        self.assertEqual(out["F-01"].status, "PASS WITH LIMITATIONS")

    def test_no_result_and_a_stale_result_are_not_accepted(self):
        rc, out, _, _ = self.check()
        self.assertEqual((rc, out["F-01"].status), (1, "NOT RUN"))
        self.repo.passed("AC-T-1")
        self.repo.write("src/thing.py", "x = 2\n")              # under the criterion's paths: the result is STALE now
        rc, out, _, lines = self.check()
        self.assertEqual((rc, out["F-01"].status), (1, "NOT VERIFIED"))
        self.assertTrue(any("F-01 NOT VERIFIED: needs a current pass of M2:AC-T-1 STALE" in line for line in lines))

    def test_a_recorded_fail_is_a_fail(self):
        self.repo.passed("AC-T-1", status="FAIL")
        rc, out, _, _ = self.check()
        self.assertEqual((rc, out["F-07"].status), (1, "FAIL"))

    def test_only_an_existing_record_that_names_the_feature_as_waived_is_a_waiver(self):
        self.repo.passed("AC-T-1")
        self.rows["F-09"] = "| F-09 | feature | `M2:AC-T-2` | OD-30 | docs/owner/waiver.md |"
        self.write()
        rc, out, _, _ = self.check()                                 # the record does not exist
        self.assertEqual((rc, out["F-09"].accepted), (1, False))
        self.repo.write("docs/owner/waiver.md", "# Owner record\n\nF-10 is waived.\n")
        rc, out, _, _ = self.check()                                 # it names another feature
        self.assertEqual((rc, out["F-09"].accepted), (1, False))
        self.repo.write("docs/owner/waiver.md", "# Owner record\n\nThe Owner waives F-09 for this release.\n")
        rc, out, _, _ = self.check()
        self.assertEqual(rc, 0)
        self.assertTrue(out["F-09"].waiver_ok and out["F-09"].status == "NOT RUN")

    def test_the_register_is_held_to_the_specification(self):
        self.repo.passed("AC-T-1")
        self.rows["F-33"] = ""                                       # a feature is missing
        self.plan_cells["F-02"] = "AC-T-1, AC-C7-9"                  # the plan names a criterion the row omits
        self.write()
        rc, _, errs, _ = self.check()
        self.assertEqual(rc, 1)
        self.assertTrue(any("F-33 is missing" in e for e in errs))
        self.assertTrue(any("F-02: 15 §12 names AC-C7-9" in e for e in errs))

    def test_a_named_test_file_that_no_criterion_runs_is_not_verified(self):
        self.repo.passed("AC-T-1")
        self.plan_cells["F-20"] = "`test_offers.py`"
        self.plan_cells["F-05"] = "AC-T-1 / `test_thing.py`"           # run by AC-T-1: fine
        self.write()
        rc, out, errs, _ = self.check()
        self.assertEqual((rc, errs), (1, []))
        self.assertEqual(out["F-20"].status, "NOT VERIFIED")
        self.assertEqual(out["F-05"].status, "PASS")

    def test_plan_ranges_are_expanded(self):
        got = features.plan_acceptance(PLAN_HEAD.replace("| ID |", "| ID |") +
                                       "| F-09 | f | 11.2 | M | — | M8 | F-08 | AC-C8-1 … 3, AC-C10-3 | — |\n")
        self.assertEqual(got["F-09"], {"AC-C8-1", "AC-C8-2", "AC-C8-3", "AC-C10-3"})


if __name__ == "__main__":
    unittest.main()
