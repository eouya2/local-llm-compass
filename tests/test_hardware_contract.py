"""HW-01 relational checks. JSON Schema validation is a separate check."""

import copy
import importlib.util
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hardware_semantics", ROOT / "tools/check_hardware_semantics.py")
semantics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(semantics)


def example(name="apple-m5-max"):
    return json.loads((ROOT / "contracts/examples/hardware" / f"{name}.json").read_text())


def synthetic(value):
    return {"value": value, "status": "synthetic", "evidence_id": "fixture", "confidence": "high", "reason": None}


def fixture(vendor="nvidia", integrated=False):
    report = example()
    report["evidence"] = [{"id": "fixture", "kind": "fixture", "source": "Synthetic cross-platform contract test; no device was measured.", "recorded_at": report["created_at"], "observed_at": None, "scope": "reference", "reference_url": None}]
    for _, item in semantics.facts(report):
        if item["value"] is not None:
            item.update(synthetic(item["value"]))
    report["system"]["os"] = synthetic("linux")
    report["system"]["physical_host_os"] = synthetic("linux")
    report["system"]["architecture"] = synthetic("x86_64")
    report["cpu"]["model"] = synthetic("Example x86 CPU")
    report["cpu"]["memory_pool_ids"] = ["ram"]
    report["memory"]["environment_total_bytes"] = synthetic(32 * 2**30)
    report["memory"]["environment_available_bytes"] = synthetic(16 * 2**30)
    report["memory"]["pools"] = [{"id": "ram", "kind": "shared_system" if integrated else "system_ram", "scope": "physical_host", "total_bytes": synthetic(32 * 2**30), "available_bytes": synthetic(16 * 2**30), "evidence_ids": ["fixture"]}]
    gpu = report["gpu_inventory"]["devices"][0]
    gpu["vendor"] = synthetic(vendor)
    gpu["model"] = synthetic(f"Example {vendor} GPU")
    gpu["device_kind"] = synthetic("integrated" if integrated else "discrete")
    gpu["memory_pool_ids"] = ["ram"] if integrated else ["vram-0"]
    if not integrated:
        report["memory"]["pools"].append({"id": "vram-0", "kind": "dedicated_vram", "scope": "device", "total_bytes": synthetic(8 * 2**30), "available_bytes": synthetic(6 * 2**30), "evidence_ids": ["fixture"]})
    report["gpu_inventory"]["status"] = "complete"
    report["gpu_inventory"]["evidence_ids"] = ["fixture"]
    report["runtimes"] = report["runtimes"][:2]
    report["runtimes"][1]["backend"] = "rocm" if vendor == "amd" else "cuda"
    report["runtimes"][1]["name"] = "llama.cpp"
    report["errors"] = []
    return report


class HardwareContractTests(unittest.TestCase):
    def assert_valid(self, report):
        self.assertEqual([], semantics.validate_report_semantics(report))

    def assert_invalid(self, report, fragment):
        errors = semantics.validate_report_semantics(report)
        self.assertTrue(any(fragment in error for error in errors), errors)

    def test_all_examples_are_semantically_valid(self):
        files = list((ROOT / "contracts/examples/hardware").glob("*.json"))
        self.assertEqual(4, len(files))
        for path in files:
            with self.subTest(path=path.name):
                self.assert_valid(json.loads(path.read_text()))

    def test_storage_belongs_to_contract_version_0_2_0_only(self):
        current = example("apple-m5-max-v0.2.0")
        self.assertEqual("0.2.0", current["schema_version"])
        self.assert_valid(current)
        previous = example()
        self.assertEqual(("0.1.0", False), (previous["schema_version"], "storage" in previous))
        self.assert_valid(previous)
        previous["storage"] = copy.deepcopy(current["storage"])
        previous["evidence"].extend(item for item in current["evidence"]
                                    if item["id"] in current["storage"]["evidence_ids"])
        self.assert_invalid(previous, "storage requires schema_version 0.2.0")
        del current["storage"]
        self.assert_invalid(current, "schema_version 0.2.0 requires storage")

    def test_storage_volumes_keep_capacity_identity_and_evidence_rules(self):
        def changed(change):
            report = example("apple-m5-max-v0.2.0")
            change(report["storage"], report)
            return report

        def duplicate(storage, _):
            storage["volumes"].append(copy.deepcopy(storage["volumes"][0]))

        def same_role(storage, _):
            storage["volumes"].append(dict(copy.deepcopy(storage["volumes"][0]), id="system"))

        def too_much_free(storage, _):
            volume = storage["volumes"][0]
            volume["available_bytes"]["value"] = volume["total_bytes"]["value"] + 1

        def dangling(storage, _):
            storage["volumes"][0]["evidence_ids"].append("missing")

        def dangling_list(storage, _):
            storage["evidence_ids"].append("missing")

        def host_scope(storage, _):
            # Capacity measured inside the environment is not a physical-host fact.
            storage["volumes"][0]["scope"] = "physical_host"

        def zero_is_not_unknown(storage, _):
            storage["volumes"][0]["medium"].update(value=None)

        for change, fragment in [
            (duplicate, "duplicate storage volume"), (same_role, "roles must be unique"),
            (too_much_free, "volume:user-data"), (dangling, "dangling evidence"),
            (dangling_list, "storage references missing evidence"),
            (host_scope, "measurement and volume scopes disagree"),
            (zero_is_not_unknown, "medium"),
        ]:
            with self.subTest(change=change.__name__):
                self.assert_invalid(changed(change), fragment)

    def test_apple_and_spark_use_one_shared_pool(self):
        for name in ["apple-m5-max", "dgx-spark"]:
            report = example(name)
            self.assertEqual({"system"}, semantics.referenced_pool_ids(report, ["cpu", "gpu-0"]))

    def test_nvidia_discrete_gpu_does_not_alias_system_ram(self):
        report = fixture()
        self.assert_valid(report)
        self.assertEqual({"vram-0"}, semantics.referenced_pool_ids(report, ["gpu-0"]))
        self.assertEqual({"ram"}, semantics.referenced_pool_ids(report, ["cpu"]))

    def test_nvidia_wsl2_and_container_are_representable(self):
        for context in ["wsl", "container"]:
            report = fixture()
            report["system"]["execution_context"] = synthetic(context)
            report["system"]["physical_host_os"] = synthetic("windows")
            if context == "wsl":
                report["system"]["wsl_version"] = synthetic(2)
            report["memory"]["pools"][0]["scope"] = "execution_environment"
            self.assert_valid(report)

    def test_amd_discrete_and_integrated_are_both_representable(self):
        for integrated in [False, True]:
            report = fixture("amd", integrated)
            self.assert_valid(report)
            self.assertEqual({"ram"} if integrated else {"vram-0"}, semantics.referenced_pool_ids(report, ["gpu-0"]))

    def test_multiple_gpu_vendors_do_not_require_one_backend(self):
        report = fixture()
        amd = copy.deepcopy(report["gpu_inventory"]["devices"][0])
        amd.update(id="gpu-1", vendor=synthetic("amd"), device_kind=synthetic("integrated"), memory_pool_ids=["ram"])
        report["gpu_inventory"]["devices"].append(amd)
        report["memory"]["pools"][0]["kind"] = "shared_system"
        runtime = copy.deepcopy(report["runtimes"][1])
        runtime.update(id="amd-rocm", backend="rocm", device_ids=["gpu-1"])
        report["runtimes"].append(runtime)
        self.assert_valid(report)

    def test_cpu_only_and_unknown_inventory_remain_distinct(self):
        report = fixture()
        report["gpu_inventory"]["devices"] = []
        report["runtimes"] = report["runtimes"][:1]
        report["memory"]["pools"] = report["memory"]["pools"][:1]
        self.assert_valid(report)
        report["gpu_inventory"]["status"] = "unknown"
        report["gpu_inventory"]["evidence_ids"] = []
        self.assert_valid(report)
        self.assertEqual("unknown", report["gpu_inventory"]["status"])

    def test_wsl_memory_is_not_assumed_to_be_host_gpu_memory(self):
        report = example("wsl-x86-64-amd-igpu")
        self.assertEqual([], report["gpu_inventory"]["devices"][0]["memory_pool_ids"])
        self.assertIsNone(report["system"]["wsl_version"]["value"])
        self.assert_valid(report)

    def test_guest_probe_cannot_assert_physical_host_os(self):
        report = example()
        report["system"]["physical_host_os"] = copy.deepcopy(report["system"]["os"])
        self.assert_invalid(report, "physical host fact requires physical_host evidence")
        report["evidence"].append({**report["evidence"][0], "id": "host-probe", "scope": "physical_host"})
        report["system"]["physical_host_os"]["evidence_id"] = "host-probe"
        self.assert_valid(report)

    def test_guest_memory_cannot_be_promoted_to_host_capacity(self):
        report = example()
        report["memory"]["pools"][0]["scope"] = "physical_host"
        self.assert_invalid(report, "measurement and pool scopes disagree")

    def test_host_capacity_cannot_be_promoted_to_guest_memory(self):
        report = example()
        report["system"]["execution_context"]["value"] = "container"
        report["evidence"].append({**report["evidence"][0], "id": "host-probe", "scope": "physical_host"})
        report["memory"]["environment_total_bytes"]["evidence_id"] = "host-probe"
        self.assert_invalid(report, "environment fact requires execution_environment evidence")

    def test_host_installed_runtime_is_not_guest_installation(self):
        report = example()
        report["system"]["execution_context"]["value"] = "container"
        report["evidence"].append({**report["evidence"][0], "id": "host-probe", "scope": "physical_host"})
        report["runtimes"][0]["installed"] = {"value": True, "status": "observed", "evidence_id": "host-probe", "confidence": "high", "reason": None}
        self.assert_invalid(report, "environment fact requires execution_environment evidence")

    def test_reference_scope_cannot_claim_live_measurements(self):
        report = example()
        report["evidence"][0]["scope"] = "reference"
        self.assert_invalid(report, "actual observation scope")

    def test_complete_inventory_rejects_reference_scope_enumeration(self):
        report = example()
        report["report_kind"] = "observation"
        report["gpu_inventory"]["status"] = "complete"
        report["gpu_inventory"]["devices"] = []
        report["gpu_inventory"]["evidence_ids"] = ["enum-probe"]
        report["runtimes"] = []
        report["errors"] = []
        probe = copy.deepcopy(report["evidence"][0])
        probe.update({"id": "enum-probe", "source": "Synthetic review reproduction: enumeration claim without an actual observation scope", "scope": "reference"})
        report["evidence"].append(probe)
        self.assert_invalid(report, "actual observation scope")

    def test_complete_inventory_accepts_environment_scope_enumeration(self):
        report = example()
        report["report_kind"] = "observation"
        report["gpu_inventory"]["status"] = "complete"
        report["gpu_inventory"]["devices"] = []
        report["gpu_inventory"]["evidence_ids"] = ["enum-probe"]
        report["runtimes"] = []
        report["errors"] = []
        probe = copy.deepcopy(report["evidence"][0])
        probe.update({"id": "enum-probe", "source": "Synthetic control: enumeration evidence in the execution environment", "scope": "execution_environment"})
        report["evidence"].append(probe)
        self.assert_valid(report)

    def test_guest_os_observation_requires_environment_evidence(self):
        report = example()
        report["system"]["execution_context"]["value"] = "wsl"
        probe = copy.deepcopy(report["evidence"][0])
        probe.update({"id": "host-probe", "scope": "physical_host"})
        report["evidence"].append(probe)
        report["system"]["os"]["evidence_id"] = "host-probe"
        self.assert_invalid(report, "environment fact requires execution_environment evidence")

    def test_unknown_is_not_zero(self):
        report = example()
        report["memory"]["environment_available_bytes"]["value"] = 0
        self.assert_invalid(report, "unknown/not_applicable must be null")

    def test_observed_zero_available_memory_is_valid(self):
        report = fixture()
        report["memory"]["environment_available_bytes"] = synthetic(0)
        self.assert_valid(report)

    def test_boolean_is_not_a_byte_count(self):
        report = fixture()
        report["memory"]["pools"][0]["total_bytes"] = synthetic(True)
        self.assert_invalid(report, "bytes must be a non-negative integer")

    def test_available_memory_cannot_exceed_total(self):
        report = fixture()
        report["memory"]["pools"][1]["available_bytes"] = synthetic(9 * 2**30)
        self.assert_invalid(report, "available bytes exceed total")

    def test_duplicate_pool_id_is_rejected(self):
        report = fixture()
        report["memory"]["pools"].append(copy.deepcopy(report["memory"]["pools"][0]))
        self.assert_invalid(report, "duplicate memory pool")

    def test_dangling_memory_or_runtime_device_reference_is_rejected(self):
        report = fixture()
        report["gpu_inventory"]["devices"][0]["memory_pool_ids"] = ["missing"]
        self.assert_invalid(report, "dangling memory pool")
        report = fixture()
        report["runtimes"][0]["device_ids"] = ["missing"]
        self.assert_invalid(report, "dangling device")

    def test_reported_gpu_cannot_be_claimed_as_complete_local_enumeration(self):
        report = example("wsl-x86-64-amd-igpu")
        report["gpu_inventory"]["status"] = "complete"
        self.assert_invalid(report, "complete GPU inventory")

    def test_reference_spec_cannot_be_relabelled_as_measurement(self):
        report = example("dgx-spark")
        report["system"]["architecture"]["status"] = "observed"
        self.assert_invalid(report, "fact status and evidence kind disagree")

    def test_installed_runtime_is_not_a_successful_workload(self):
        report = example()
        runtime = report["runtimes"][0]
        runtime["installed"] = {"value": True, "status": "observed", "evidence_id": "local-system", "confidence": "high", "reason": None}
        self.assert_valid(report)
        self.assertEqual("NOT_TESTED", runtime["execution"]["inference"]["status"])

    def test_execution_success_requires_evidence_and_model_revision(self):
        report = example()
        result = report["runtimes"][0]["execution"]["inference"]
        result.update(status="PASSED", tested_at=report["created_at"])
        self.assert_invalid(report, "execution claim lacks evidence")
        result.update(evidence_ref="artifact://test/log", configuration_id="test-config")
        self.assert_invalid(report, "model workload lacks model revision")

    def test_execution_claim_requires_local_environment_evidence(self):
        # Fabricated unit-test probe record, never a real model execution claim.
        report = example()
        runtime = report["runtimes"][0]
        runtime["installed"] = {"value": True, "status": "observed", "evidence_id": "local-system", "confidence": "high", "reason": None}
        run_probe = {**report["evidence"][0], "id": "test-run", "source": "Unit-test-only mocked execution probe"}
        report["evidence"].append(run_probe)
        result = runtime["execution"]["inference"]
        result.update(status="PASSED", tested_at=report["created_at"], evidence_id="test-run", evidence_ref="artifact://fixture-only/log", configuration_id="fixture-config", model_revision="a" * 40, reason=None)
        self.assert_valid(report)
        result["evidence_id"] = "missing-run"
        self.assert_invalid(report, "missing execution evidence record")
        result["evidence_id"] = "test-run"
        run_probe["scope"] = "physical_host"
        self.assert_invalid(report, "execution requires a probe in the execution environment")
        run_probe["scope"] = "execution_environment"
        result["tested_at"] = "2026-11-06T00:00:00Z"
        self.assert_invalid(report, "execution time and evidence observation disagree")

    def test_model_execution_requires_a_pinned_revision(self):
        for workload in ("inference", "lora", "qlora"):
            for status in ("PASSED", "FAILED"):
                report = fixture()
                runtime = report["runtimes"][0]
                runtime["installed"] = synthetic(True)
                result = runtime["execution"][workload]
                result.update(status=status, tested_at=report["created_at"], evidence_id="fixture",
                              evidence_ref="artifact://fixture-only/log", configuration_id="fixture-config")
                for revision in ("main", "v1.0", "a" * 39, "a" * 41, "a" * 63, "a" * 65, "A" * 40, "g" * 40, "a" * 40 + "\n"):
                    with self.subTest(workload=workload, status=status, revision=revision):
                        result["model_revision"] = revision
                        self.assert_invalid(report, "model revision must be an immutable")
                for revision in ("a" * 40, "a" * 64):
                    with self.subTest(workload=workload, status=status, revision=revision):
                        result["model_revision"] = revision
                        self.assert_valid(report)

    def test_device_access_does_not_require_a_model_revision(self):
        report = fixture()
        runtime = report["runtimes"][0]
        runtime["installed"] = synthetic(True)
        result = runtime["execution"]["device_access"]
        result.update(status="PASSED", tested_at=report["created_at"], evidence_id="fixture",
                      evidence_ref="artifact://fixture-only/log", configuration_id="fixture-config",
                      model_revision=None)
        self.assert_valid(report)

    def test_invalid_error_pointer_is_rejected(self):
        report = example()
        report["errors"][0]["field_paths"] = ["/missing"]
        self.assert_invalid(report, "invalid structure")

    def test_nonstandard_json_pointer_array_index_is_rejected(self):
        for index in ["-1", "00", "+0"]:
            report = example()
            report["errors"][0]["field_paths"] = [f"/memory/pools/{index}/total_bytes"]
            self.assert_invalid(report, "invalid JSON Pointer array index")

    def test_timezone_is_required(self):
        report = example()
        report["created_at"] = "2026-11-06T04:51:50"
        self.assert_invalid(report, "timezone")

    def test_observation_report_cannot_claim_synthetic_facts(self):
        report = fixture()
        report["report_kind"] = "observation"
        self.assert_invalid(report, "synthetic measurements")


if __name__ == "__main__":
    unittest.main()
