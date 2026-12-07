"""Synthetic public-entry checks, distinct from independent skill calibration."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import unittest

from . import test_core as core


class ReviewQualityChecks(unittest.TestCase):
    def setUp(self):
        self.h = core.CoreAcceptance()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.project = self.h.project("review-quality")
        self.data = self.project.requirements("medium")
        self.proof = self.project.write("review-proof.md", b"Synthetic witness: valid input; reject invalid input; preserve recovery and compatibility.\n")
        self.plan = {"schema": "requirements-review-1", "stage": "requirements", "checks": [], "exclusions": {},
                     "assignments": [{"reviewer": "critic-a", "focus": "source and failure", "check_ids": ["C1", "C2"]},
                                     {"reviewer": "critic-b", "focus": "recovery and preservation", "check_ids": ["C3", "C4"]}]}
        for index, kind in enumerate(("valid", "invalid", "transition", "compatibility"), 1):
            self.plan["checks"].append({"id": f"C{index}", "contract": "Preserve the independently defined fixture result",
                "kind": kind, "priority": "high" if index in (2, 3) else "normal", "item_ids": ["I1", "I2"],
                "ac_ids": [core.AC], "expected": "The fixture's contract holds for this condition",
                "basis": [{"file": ref["path"], "sha256": ref["sha256"], "locator": "frozen source"}
                          for ref in self.data["sources"].values()]})
        self.attach_plan()

    def attach_plan(self):
        self.data["review_plan"] = self.project.write("review-plan.json", core.encoded(self.plan))

    def requirements(self, request_id):
        return self.h.success(self.h.cli(self.h.record(self.project, "requirements", request_id, self.data)))

    def state(self):
        return self.h.status(self.project)["current"][0]["requirements_review"]

    def report(self, subject, who, round_number, label, *, result=None, conclusion="passed", method=None, **quality_changes):
        assigned = next(a["check_ids"] for a in self.plan["assignments"] if a["reviewer"] == who)
        quality = {"plan_sha256": self.data["review_plan"]["sha256"], "limitations": "Synthetic mechanical witness, not an actual semantic review.",
                   "exclusions_confirmed": [], "scope_change_confirmed": True, "checks": []}
        for cid in assigned:
            quality["checks"].append({"case_id": cid, "method": (method or {}).get(cid, "independent"),
                "result": (result or {}).get(cid, "supported"), "reason": "Synthetic fixture comparison against frozen source.",
                "evidence": [{"file": self.proof["path"], "sha256": self.proof["sha256"], "locator": "fixture witness"}], "finding_ids": []})
        quality.update(quality_changes)
        return self.h.review_request(self.project, subject, "requirements", [self.data["prd"]], who, round_number,
                                     label=label, conclusion=conclusion, quality=quality, findings=[])

    def test_partial_coverage_revision_and_budget_are_public_facts(self):
        first = self.requirements("requirements-v1")
        self.assertEqual(self.state()["state"], "planned")
        self.assertEqual(self.state()["coverage"], {"numerator": 0, "denominator": 4})
        missing = self.h.review_request(self.project, first, "requirements", [self.data["prd"]], "critic-a", 1, label="missing-quality")
        self.h.rejected(self.h.mcp(missing))
        self.h.success(self.h.cli(self.report(first, "critic-a", 1, "first-a")))
        self.assertEqual(self.state()["state"], "in_progress")
        self.assertEqual(self.state()["coverage"]["numerator"], 2)
        self.h.success(self.h.mcp(self.report(first, "critic-b", 1, "partial-b", result={"C4": "not_checked"}, conclusion="needs_revision")))
        self.assertEqual(self.state()["state"], "needs_revision")
        self.assertEqual(self.state()["coverage"]["numerator"], 3)
        old_plan = self.data["review_plan"]["sha256"]
        self.plan["checks"][3]["priority"] = "high"
        self.attach_plan()
        rejected = self.h.record(self.project, "requirements", "silent-scope-change", self.data)
        failed = self.h.cli(rejected)
        self.h.rejected(failed)
        self.assertEqual(failed, self.h.mcp(rejected))
        self.assertEqual(self.state()["requirements"], first["id"])
        self.plan["revision"] = {"reason": "The compatibility behavior also needs independent scrutiny", "impact": "C4 becomes high; no input removed",
                                  "basis": self.plan["checks"][3]["basis"]}
        self.attach_plan()
        second = self.requirements("requirements-v2")
        state = self.state()
        self.assertEqual(state["coverage"]["numerator"], 0)
        self.assertEqual(state["previous_plan_sha256"], old_plan)
        self.assertEqual(state["scope_changes"][0]["case_id"], "C4")
        self.h.success(self.h.mcp(self.report(second, "critic-a", 2, "second-a")))
        self.h.success(self.h.cli(self.report(second, "critic-b", 2, "second-b")))
        self.assertEqual(self.state()["state"], "passed")
        downgraded = deepcopy(self.data)
        del downgraded["review_plan"]
        self.h.rejected(self.h.cli(self.h.record(self.project, "requirements", "remove-plan", downgraded)))
        third = self.requirements("requirements-v3")
        self.h.rejected(self.h.mcp(self.report(third, "critic-a", 3, "third-review")), "budget")

    def test_high_evidence_and_safe_report_output(self):
        subject = self.requirements("requirements")
        replay = self.report(subject, "critic-a", 1, "high-replay", method={"C2": "author_replay"})
        self.h.rejected(self.h.cli(replay))
        self.h.success(self.h.mcp(self.report(subject, "critic-a", 1, "good-a")))
        self.h.success(self.h.cli(self.report(subject, "critic-b", 1, "good-b")))
        database = self.h.store / "workbench.sqlite3"
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        command = [core.sys.executable, "-B", "-m", "standalone_workbench.review_quality", "--store", str(self.h.store),
                   "--project", self.project.name, "--spec", core.SPEC, "--output"]
        for target in (database, self.h.store / "inside.md", self.project.root / "prd.md"):
            done = subprocess.run([*command, str(target)], cwd=core.WORKSPACE, env=self.h.env, capture_output=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before)
        output = self.h.scratch / "coverage.md"
        done = subprocess.run([*command, str(output)], cwd=core.WORKSPACE, env=self.h.env, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        rendered = output.read_text(encoding="utf-8")
        self.assertIn(subject["version"], rendered)
        self.assertIn("coverage: 4/4", rendered)
        self.assertIn("critic-a", rendered)
        self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
