import json
import unittest
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from support_matrix import Cell, Evidence, EvidenceKind, Support, Task, Verification, evaluate

DAY = date(2026, 11, 8)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "placeholder.json"


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.cells = [Cell(**(row | {"task": Task(row["task"])})) for row in self.fixture["cells"]]
        self.cpu = self.cells[0]
        self.proof = Evidence(self.cpu, EvidenceKind.CODE, Support.SUPPORTED,
                              "artifact:synthetic-case", DAY, DAY)

    def decide(self, evidence, cell=None, **options):
        return evaluate(cell or self.cpu, evidence, as_of=DAY,
                        placeholder=options.pop("placeholder", self.fixture["placeholder"]), **options)

    def test_placeholder_and_task_isolation(self):
        self.assertEqual({row.task for row in self.cells}, set(Task))
        result = self.decide([self.proof])
        self.assertEqual(result.support, Support.SUPPORTED)
        self.assertEqual(result.verification, Verification.NOT_TESTED)
        self.assertFalse(result.recommendable)
        for task in (Task.LORA, Task.QLORA):
            self.assertEqual(self.decide([self.proof], replace(self.cpu, task=task)).support, Support.UNKNOWN)

    def test_metadata_required(self):
        for field in ("revision", "license", "backend", "backend_version"):
            cell = replace(self.cpu, **{field: None})
            result = self.decide([replace(self.proof, cell=cell)], cell, placeholder=False)
            self.assertEqual(result.reason, "missing_metadata")
            self.assertFalse(result.recommendable)

    def test_conflict_and_validity_window(self):
        negative = replace(self.proof, claim=Support.UNSUPPORTED)
        self.assertEqual(self.decide([negative, self.proof]).reason, "conflicting_evidence")
        for day in (DAY - timedelta(days=1), DAY + timedelta(days=1)):
            stale = replace(self.proof, collected=day, expires=day)
            self.assertEqual(self.decide([stale]).reason, "no_current_evidence")

    def test_eligibility_and_execution(self):
        for support in Support:
            result = self.decide([replace(self.proof, claim=support)], placeholder=False)
            self.assertEqual(result.support, support)
            self.assertEqual(result.recommendable, support == Support.SUPPORTED)
        with self.assertRaises(ValueError):
            self.decide([], verification=Verification.PASSED, verification_task=Task.INFERENCE)
        result = self.decide([self.proof], placeholder=False, verification=Verification.FAILED,
                             verification_task=Task.INFERENCE, run_artifact="artifact:failed-run")
        self.assertEqual(result.verification, Verification.FAILED)
        self.assertFalse(result.recommendable)

    def test_hw_execution_is_task_specific(self):
        self.assertEqual({s.value for s in Verification}, {"PASSED", "FAILED", "NOT_TESTED"})
        for cell in self.cells:
            options = dict(placeholder=False, verification="PASSED", run_artifact="artifact:run")
            result = self.decide([], cell, verification_task=cell.task, **options)
            self.assertEqual(result.verification, Verification.PASSED)
            for other in ("device_access", None, *(task for task in Task if task != cell.task)):
                with self.subTest(task=cell.task, other=other), self.assertRaises(ValueError):
                    self.decide([], cell, verification_task=other, **options)

    def test_measured_result_requires_artifact(self):
        for status in (Verification.PASSED, Verification.FAILED):
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.decide([], placeholder=False, verification=status, verification_task=self.cpu.task)

    def test_backend_name_isolates_equal_versions(self):
        alternative = replace(self.cpu, backend="pytorch")
        self.assertEqual(self.decide([self.proof]).support, Support.SUPPORTED)
        self.assertEqual(self.decide([self.proof], alternative).reason, "no_current_evidence")
