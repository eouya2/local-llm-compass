"""Exercise REC decisions against the actual BE-01 models and its HW-01 schema."""
import json
import runpy
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pydantic import ValidationError
from support_matrix import Cell, Task, Verification, evaluate

ROOT = Path(__file__).resolve().parents[2]
BE_REVISION = "1452c2ccba7905bdc83f47afc082139e37023f81"


def contract_file(path):
    checkout = ROOT / ".contracts" / "backend"
    if checkout.exists():
        return (checkout / path).read_bytes()
    return subprocess.check_output(
        ["git", "show", f"{BE_REVISION}:backend/{path}"], cwd=ROOT
    )


class WireContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "models.py"
            path.write_bytes(contract_file("models.py"))
            cls.dto = runpy.run_path(str(path))
        cls.examples = json.loads(contract_file("examples/api.json"))
        schema = json.loads(contract_file("vendor/hw01/schema.json"))
        cls.hw_status = schema["$defs"]["execution"]["properties"]["status"]["enum"]

    def test_hw_execution_status_round_trips_through_be(self):
        fixture = json.loads((ROOT / "recommendation/fixtures/placeholder.json").read_text())
        row = fixture["cells"][0]
        cell = Cell(**(row | {"task": Task(row["task"])}))
        self.assertEqual(set(self.hw_status), {status.value for status in Verification})
        for status in self.hw_status:
            measured = status != "NOT_TESTED"
            result = evaluate(cell, [], as_of=date(2026, 11, 9), placeholder=False,
                              verification=Verification(status), verification_task=cell.task,
                              run_artifact="artifact:synthetic-run" if measured else None)
            for name in ("Candidate", "JobResult"):
                with self.subTest(status=status, dto=name):
                    payload = self.examples[name] | {"execution_validation": result.verification.value}
                    model = self.dto[name].model_validate_json(json.dumps(payload))
                    self.assertEqual(model.model_dump(mode="json")["execution_validation"], status)
                    with self.assertRaises(ValidationError):
                        self.dto[name].model_validate(payload | {"execution_validation": "succeeded"})