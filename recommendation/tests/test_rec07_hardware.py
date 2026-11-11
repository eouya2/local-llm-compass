import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from rec07_contract import Request, Response


ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return json.loads((ROOT / "fixtures/rec07" / (name + ".json")).read_text(encoding="utf-8"))


class HardwareContractTests(unittest.TestCase):
    def assert_contract(self, kind, value, expected):
        schema = json.loads((ROOT / "schemas" / (kind + ".json")).read_text())
        Draft202012Validator.check_schema(schema)
        self.assertEqual(Draft202012Validator(schema).is_valid(value), expected)
        validate = Request.model_validate_json if kind == "request" else Response.validate_json
        if expected:
            validate(json.dumps(value))
        else:
            with self.assertRaises(ValidationError):
                validate(json.dumps(value))

    def test_request_dependencies(self):
        req = example("ready")["request"]
        for changes, expected in [
            ({}, True), ({"memory_pool_id": None}, False),
            ({"available_bytes": None, "memory_pool_id": None}, True),
            ({"dataset_revision": "a" * 40}, False),
            ({"addressable_memory_limit_bytes": 4}, False),
        ]:
            with self.subTest(changes=changes):
                self.assert_contract("request", req | changes, expected)

    def test_ready_selected_and_alternatives(self):
        reply = example("ready")["response"]
        training = example("lora")["response"]["selected"]["training"]
        for position in ("selected", "alternatives"):
            for changes, placeholder, expected in [
                ({}, True, True), ({"support": "unknown"}, False, False),
                ({"execution_validation": "FAILED"}, False, False),
                ({"execution_validation": "PASSED"}, True, False),
                ({"execution_validation": "PASSED"}, False, True),
                ({"training": training}, True, False),
                ({"workload": "lora", "training": None}, True, False),
                ({"workload": "qlora", "training": training}, True, True),
            ]:
                with self.subTest(position=position, changes=changes, placeholder=placeholder):
                    candidate = reply["selected"] | changes
                    value = candidate if position == "selected" else [candidate]
                    self.assert_contract("response", reply | {"placeholder": placeholder, position: value}, expected)

    def test_device_budget(self):
        gib = 1024 ** 3
        raw = example("lora")["request"] | {"available_bytes": 16*gib, "reserved_bytes": gib}
        for limit, expected in [(4*gib, 4*gib), (20*gib, 15*gib), (0, 0), (None, None)]:
            with self.subTest(limit=limit):
                request = Request.model_validate_json(json.dumps(raw | {"addressable_memory_limit_bytes": limit}))
                self.assertEqual(request.memory_budget_bytes(), expected)
        cpu = Request.model_validate_json(json.dumps(raw | {"device_id": "cpu", "addressable_memory_limit_bytes": None}))
        self.assertEqual(cpu.memory_budget_bytes(), 15*gib)
