from __future__ import annotations

import copy
import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/render_issue_dependencies.py"
SPEC = importlib.util.spec_from_file_location("render_issue_dependencies", SCRIPT)
renderer = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(renderer)


class IssueDependencyReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.issues = renderer.load_issues(ROOT / "docs/issues.json")

    def issue_copy(self):
        return copy.deepcopy(self.issues)

    def test_current_graph_renders_all_issues_in_role_step_order(self) -> None:
        report = renderer.render_report(self.issues)
        issue_rows = [
            line for line in report.splitlines() if re.match(r"^\| \d+ \| \[#", line)
        ]
        overview_rows = [
            line
            for line in report.splitlines()
            if re.match(r"^\| (Frontend|Backend|Hardware|Recommendation|Infrastructure) \|", line)
        ]
        self.assertEqual(len(issue_rows), 33)
        self.assertEqual(len(overview_rows), 5)
        self.assertIn("HW-01은 착수·종료 Issue 의존성이 모두 없음", report)
        self.assertIn("| 1 | [#17 `REC-01`", report)
        self.assertLess(report.index("### Frontend"), report.index("### Backend"))
        self.assertLess(report.index("[#1 `FE-01`"), report.index("[#2 `FE-02`"))
        self.assertLess(report.index("[#29 `FE-06`"), report.index("[#4 `FE-04`"))

    def test_missing_dependency_reference_is_rejected(self) -> None:
        issues = self.issue_copy()
        issues[0]["depends_on"] = ["MISSING-01"]
        with self.assertRaisesRegex(renderer.ValidationError, "missing dependency reference"):
            renderer.validate_issues(issues)

    def test_combined_cycle_is_rejected(self) -> None:
        issues = self.issue_copy()
        by_id = {issue["id"]: issue for issue in issues}
        by_id["HW-01"]["depends_on"] = ["FE-01"]
        with self.assertRaisesRegex(renderer.ValidationError, "combined dependency cycle"):
            renderer.validate_issues(issues)

    def test_milestone_backward_dependency_is_rejected(self) -> None:
        issues = self.issue_copy()
        by_id = {issue["id"]: issue for issue in issues}
        by_id["FE-01"]["depends_on"] = ["FE-05"]
        with self.assertRaisesRegex(renderer.ValidationError, "milestone-backward"):
            renderer.validate_issues(issues)

    def test_product_dependency_on_optional_inf07_is_rejected(self) -> None:
        issues = self.issue_copy()
        by_id = {issue["id"]: issue for issue in issues}
        by_id["FE-05"]["integration_after"].append("INF-07")
        with self.assertRaisesRegex(renderer.ValidationError, "must not depend on optional INF-07"):
            renderer.validate_issues(issues)

    def test_check_mode_detects_stale_and_accepts_fresh_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "report.md"
            output.write_text("stale\n", encoding="utf-8")
            stale = subprocess.run(
                [sys.executable, str(SCRIPT), "--output", str(output), "--check"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(stale.returncode, 1)
            self.assertIn("stale report", stale.stderr)

            generated = subprocess.run(
                [sys.executable, str(SCRIPT), "--output", str(output)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)
            fresh = subprocess.run(
                [sys.executable, str(SCRIPT), "--output", str(output), "--check"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(fresh.returncode, 0, fresh.stderr)


if __name__ == "__main__":
    unittest.main()
