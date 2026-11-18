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
            "format": "gguf", "checksum": "sha256:" + "b" * 64, "placeholder": True,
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
        self.assertEqual(len(self.catalog.platforms), 16)
        self.assertEqual(len(self.catalog.rows), 49)
        for platform in self.catalog.platforms:
            with self.subTest(platform=platform.id):
                rows = [r for r in self.catalog.rows if r.platform_id == platform.id]
                self.assertEqual({r.workload for r in rows}, {"inference", "lora", "qlora"})
                # Apple Metal inference has two backends: MLX-LM and the llama.cpp Metal build.
                self.assertEqual(len(rows), 4 if platform.id == "apple-metal" else 3)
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
        self.assertEqual(len(required), 5)
        self.assertTrue(all(r.rec07_runner == "cpu-native" and r.workload == "inference"
                            for r in required))

    def test_metal_runner_follows_backend(self):
        row = next(r for r in self.catalog.rows if r.id == "apple-metal-llamacpp-inference")
        self.assertEqual((row.platform_id, row.backend, row.rec07_runner, row.support),
                         ("apple-metal", "llama.cpp", "metal-native", "conditional"))
        for row_id, runner in (("apple-metal-llamacpp-inference", "mlx-native"),
                               ("apple-metal-inference", "metal-native"),
                               ("cpu-apple-inference", "metal-native")):
            with self.subTest(row=row_id):
                data = deepcopy(self.raw)
                next(r for r in data["rows"] if r["id"] == row_id)["rec07_runner"] = runner
                with self.assertRaisesRegex(ValidationError, "runner must match"):
                    Catalog.model_validate(data)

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

    def test_model_pin_wire_formats(self):
        hw01 = json.loads((ROOT.parent / "contracts/hardware-capability.schema.json").read_text(encoding="utf-8"))
        hw03 = json.loads((ROOT.parent / "agent/src/compass_agent/plan_contracts/request.json").read_text(encoding="utf-8"))
        revision_validator = Draft202012Validator(hw01["$defs"]["execution"]["properties"]["model_revision"])
        checksum_validator = Draft202012Validator(hw03["$defs"]["artifact"]["properties"]["checksum"])
        for length in (40, 64):
            model = self.model(revision="a" * length)
            revision_validator.validate(model.revision)
            checksum_validator.validate(model.checksum)
            result = inspect_handoff(self.catalog, self.cpu().id, model)
            self.assertNotIn("revision", result.missing)
            self.assertNotIn("checksum", result.missing)
            self.assertEqual(model.checksum, "sha256:" + "b" * 64)
        for revision in ("main", "a" * 39, "a" * 41, "a" * 63, "a" * 65, "A" * 40):
            with self.subTest(revision=revision), self.assertRaises(ValidationError):
                self.model(revision=revision)
        for checksum in ("b" * 64, "sha256:" + "b" * 63, "sha512:" + "b" * 64):
            with self.subTest(checksum=checksum), self.assertRaises(ValidationError):
                self.model(checksum=checksum)

    def test_pinned_urls_reject_traversal_and_alternate_components(self):
        source = self.raw["sources"][0]
        prefix = source["repository"] + "/blob/" + source["revision"] + "/"
        urls = [prefix + tail for tail in ("../main/README.md", "./README.md", "a//README.md",
                "%2e%2e/main/README.md", "%252e%252e/main/README.md", "a\\README.md",
                "README.md?raw=1", "README.md#section", "README.md\n")]
        urls += [prefix.replace("ggml-org", "other") + "README.md",
                 prefix.replace("/blob/", "/raw/") + "README.md"]
        for url in urls:
            for field in ("license_url", "documents"):
                with self.subTest(url=url, field=field):
                    data = deepcopy(self.raw)
                    data["sources"][0][field] = url if field == "license_url" else [url]
                    with self.assertRaises(ValidationError):
                        Catalog.model_validate(data)

    def test_cpu_fallback_and_gpu_unknown_profile_keys(self):
        profiles = {p.id: p for p in self.catalog.platforms}
        for name, arch, context in (("cpu-linux-aarch64", "aarch64", "native_host"),
                                    ("cpu-wsl", "x86_64", "wsl")):
            key = dict(os="linux", architecture=arch, execution_context=context, runtime_backend="cpu")
            self.assertTrue(profiles[name].matches(**key))
            for unknown_context in (None, "unknown", "vm", "container", "native"):
                self.assertFalse(profiles[name].matches(**(key | {"execution_context": unknown_context})))
        for p in self.catalog.platforms:
            if p.runtime_backend == "cpu":
                continue
            key = dict(os=p.os, architecture=p.architecture, execution_context=p.execution_context,
                       runtime_backend=p.runtime_backend, gpu_vendor=p.gpu_vendor)
            self.assertFalse(p.matches(**key, device_kind=None))
            self.assertFalse(p.matches(**key, device_kind="unknown"))
        spark = profiles["nvidia-spark"]
        key = dict(os="linux", architecture="aarch64", execution_context="native_host",
                   runtime_backend="cuda", gpu_vendor="nvidia", device_kind="discrete")
        self.assertFalse(spark.matches(**key))  # Also matches Jetson; insufficient identity.
        self.assertTrue(spark.matches(**key, verified_platform="dgx-spark"))
        self.assertFalse(profiles["nvidia-linux"].matches(**key))


if __name__ == "__main__":
    unittest.main()
