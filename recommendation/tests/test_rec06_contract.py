"""Offline source, platform and HW-04 handoff regression tests."""
import json
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from rec06_contract import Catalog, ModelMetadata, inspect_handoff, load_catalog

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts" / "rec06"


class Rec06Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(CONTRACT / "catalog.json")
        cls.raw = json.loads((CONTRACT / "catalog.json").read_text(encoding="utf-8"))

    def model(self, **changes):
        return ModelMetadata.model_validate({
            "model_id": "synthetic-only", "revision": "a" * 40,
            "license": "MIT", "license_reference": "https://example.org/LICENSE",
            "format": "gguf", "checksum": "b" * 64, "placeholder": True,
        } | changes)

    def cpu(self):
        return next(r for r in self.catalog.rows
                    if r.platform_id == "cpu-linux" and r.workload == "inference")

    def test_exported_structural_schema_matches_model(self):
        schema = json.loads((CONTRACT / "schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema, Catalog.model_json_schema())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        validator.validate(self.raw)
        for field, value in (("execution_validation", "PASSED"),
                             ("support", "succeeded"), ("surprise", True)):
            with self.subTest(field=field):
                data = deepcopy(self.raw)
                data["rows"][0][field] = value
                self.assertTrue(list(validator.iter_errors(data)))
                with self.assertRaises(ValidationError):
                    Catalog.model_validate(data)

    def test_all_platforms_keep_three_workloads_separate(self):
        self.assertEqual(len(self.catalog.platforms), 14)
        for platform in self.catalog.platforms:
            with self.subTest(platform=platform.id):
                rows = [r for r in self.catalog.rows if r.platform_id == platform.id]
                self.assertEqual({r.workload for r in rows}, {"inference", "lora", "qlora"})
                self.assertEqual(len(rows), 3)
                self.assertTrue(all(r.execution_validation == "NOT_TESTED" for r in rows))

    def test_required_cpu_does_not_depend_on_optional_mlx(self):
        data = deepcopy(self.raw)
        for row in data["rows"]:
            if row["rec07_runner"] == "mlx-native":
                row["support"] = "unknown"
                row["implementation"] = "blocked"
        modified = Catalog.model_validate(data)
        self.assertEqual(inspect_handoff(self.catalog, self.cpu().id, self.model()),
                         inspect_handoff(modified, self.cpu().id, self.model()))
        required = [r for r in modified.rows if r.requirement == "required"]
        self.assertEqual(len(required), 3)
        self.assertTrue(all(r.rec07_runner == "cpu-native" and r.workload == "inference"
                            for r in required))

    def test_amd_cannot_borrow_cuda_runner(self):
        data = deepcopy(self.raw)
        row = next(r for r in data["rows"] if r["rec07_runner"] is None)
        result = inspect_handoff(self.catalog, row["id"], self.model())
        self.assertIn("rec07_runner_mapping", result.missing)
        row["rec07_runner"] = "cuda-worker"
        with self.assertRaisesRegex(ValidationError, "ROCm/Vulkan"):
            Catalog.model_validate(data)

    def test_relational_validation_is_required_beyond_json_schema(self):
        for mutation in ("duplicate", "platform", "source", "evidence", "course"):
            with self.subTest(mutation=mutation):
                data = deepcopy(self.raw)
                if mutation == "duplicate":
                    data["rows"].append(deepcopy(data["rows"][0]))
                elif mutation == "platform":
                    data["rows"][0]["platform_id"] = "missing"
                elif mutation == "source":
                    data["rows"][0]["source_ids"] = ["missing"]
                elif mutation == "evidence":
                    data["rows"][0]["evidence"] = ["https://example.org/unrelated"]
                else:
                    data["course_review"]["status"] = "not_used"
                with self.assertRaises(ValidationError):
                    Catalog.model_validate(data)

    def test_source_revision_urls_and_snapshot_paths_are_pinned(self):
        for field, value in (("revision", "main"),
                             ("license_url", "https://github.com/ggml-org/llama.cpp/blob/main/LICENSE"),
                             ("collected_on", "2026-02-30")):
            with self.subTest(field=field):
                data = deepcopy(self.raw)
                data["sources"][0][field] = value
                with self.assertRaises(ValidationError):
                    Catalog.model_validate(data)
        data = deepcopy(self.raw)
        data["sources"][0]["license_snapshot"]["path"] = "licenses/../../outside"
        with self.assertRaises(ValidationError):
            Catalog.model_validate(data)

    def test_license_byte_tampering_fails_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "contract"
            shutil.copytree(CONTRACT, root)
            snapshot = root / self.catalog.sources[0].license_snapshot.path
            snapshot.write_bytes(snapshot.read_bytes() + b"modified")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                load_catalog(root / "catalog.json")

    def test_source_license_never_fills_model_metadata(self):
        result = inspect_handoff(self.catalog, self.cpu().id,
                                 self.model(revision=None, license=None,
                                            license_reference=None, checksum=None))
        for field in ("revision", "license", "license_reference", "checksum"):
            self.assertIn(field, result.missing)
        self.assertIn("placeholder_model", result.blocked)
        self.assertFalse(result.execution_authorized)
        self.assertFalse(result.model_support_evaluated)

    def test_ci_license_and_wrong_format_remain_blocked(self):
        result = inspect_handoff(self.catalog, self.cpu().id,
                                 self.model(license="UNSPECIFIED_UPSTREAM_CI_ONLY",
                                            format="safetensors-snapshot", placeholder=False))
        self.assertIn("unverified_model_license", result.blocked)
        self.assertIn("model_format_mismatch", result.blocked)
        self.assertIn("dependency_license_audit", result.missing)
        self.assertEqual(result.execution_validation, "NOT_TESTED")

    def test_handoff_example_reproduces_expected_output(self):
        fixture = json.loads((ROOT / "fixtures/rec06-handoff.json").read_text(encoding="utf-8"))
        result = inspect_handoff(self.catalog, fixture["row_id"],
                                 ModelMetadata.model_validate(fixture["model"]))
        self.assertEqual(result.model_dump(mode="json"), fixture["expected"])
        with self.assertRaisesRegex(ValueError, "unknown contract row"):
            inspect_handoff(self.catalog, "absent", self.model())


if __name__ == "__main__":
    unittest.main()
