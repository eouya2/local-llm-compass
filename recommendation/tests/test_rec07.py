import json
from pathlib import Path
import unittest

from pydantic import ValidationError
from rec07_contract import Request, Response

ROOT = Path(__file__).resolve().parents[1]


class ContractTests(unittest.TestCase):
    def test_exported_schemas_match_contract(self):
        for name, schema in (("request", Request.model_json_schema()), ("response", Response.json_schema())):
            self.assertEqual(json.loads((ROOT / "schemas" / (name + ".json")).read_text()), schema)

    def test_shared_examples(self):
        for path in sorted((ROOT / "fixtures/rec07").glob("*.json")):
            with self.subTest(case=path.stem):
                pair = json.loads(path.read_text(encoding="utf-8"))
                reply = Response.validate_json(json.dumps(pair["response"]))
                raw = pair["request"]
                if reply.status == "invalid_request":
                    with self.assertRaises(ValidationError) as error:
                        Request.model_validate_json(json.dumps(raw))
                    self.assertIn((reply.field,), [e["loc"] for e in error.exception.errors()])
                    continue
                req = Request.model_validate_json(json.dumps(raw))
                for key in ("report_id", "placeholder", "catalog_revision", "algorithm_revision"):
                    self.assertEqual(getattr(req, key), getattr(reply, key))
                if reply.status == "ready":
                    selected = reply.selected
                    self.assertIn(selected.candidate_id, req.candidate_ids)
                    self.assertEqual(selected.workload, req.workload)
                    self.assertIsNotNone(req.memory_budget_bytes())
                    self.assertLessEqual(selected.estimated_memory_bytes, req.memory_budget_bytes())
                    if selected.training:
                        self.assertEqual(selected.training.dataset_revision, req.dataset_revision)
                elif reply.status == "needs_information":
                    self.assertTrue(all(raw.get(key) is None for key in reply.missing_fields))
                else:
                    boundary = json.loads((path.parent / "ready.json").read_text(encoding="utf-8"))
                    estimate = boundary["response"]["selected"]["estimated_memory_bytes"]
                    self.assertGreater(estimate + req.reserved_bytes, req.available_bytes)
