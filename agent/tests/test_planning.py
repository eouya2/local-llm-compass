"""HW-03 consumer tests. All reports and catalog entries are synthetic TEST DATA.

Observed-shaped facts below exercise the wire contract, not physical hardware
support. No fixture URL is fetched and no runtime is actually installed.
"""

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from compass_agent.normalize import normalize, observed, unknown
from compass_agent.planning import build_plan, verify_plan
from compass_agent.planning_validation import (
    PlanError, canonical_digest, load_json, validate, validate_hardware,
)


FIXTURES = Path(__file__).with_name("fixtures")
NOW = datetime(2026, 11, 7, tzinfo=timezone.utc)
GIB = 1024 ** 3
PROFILES = ("cpu-native", "metal-native", "mlx-native", "cuda-worker")
GGUF_PROFILES = {"cpu-native", "metal-native"}


def make_request(profile="cpu-native", *, now=NOW):
    """Construct complete REC inputs and semantically linked HW-01 evidence."""
    stamp = now.isoformat().replace("+00:00", "Z")
    filename, backend, hardware_backend, artifact_format = {
        "cpu-native": ("cpu-only-empty-gpu", "llama.cpp", "cpu", "archive"),
        "metal-native": ("apple-m5-max-macos", "llama.cpp", "metal", "archive"),
        "mlx-native": ("apple-m5-max-macos", "mlx", "metal", "wheel"),
        "cuda-worker": ("linux-x86-nvidia", "pytorch", "cuda", "oci"),
    }[profile]
    raw = json.loads((FIXTURES / (filename + ".json")).read_text(encoding="utf-8"))
    report = normalize(raw, version="2.61.0", observed_at=stamp)
    report["report_id"] = "test-report-" + profile
    report["evidence"].append({
        "id": "test-runtime-probe", "kind": "local_probe",
        "source": "Synthetic TEST DATA: explicit runtime/device binding",
        "recorded_at": stamp, "observed_at": stamp,
        "scope": "execution_environment", "reference_url": None,
    })
    available = observed(8 * GIB, "fastfetch-memory")
    report["memory"]["environment_available_bytes"] = deepcopy(available)
    pool = report["memory"]["pools"][0]
    pool["available_bytes"] = deepcopy(available)
    device_id, limit = "cpu", None
    if profile != "cpu-native":
        gpu = report["gpu_inventory"]["devices"][0]
        device_id, limit = gpu["id"], 4 * GIB
        gpu["addressable_memory_limit_bytes"] = observed(limit, "fastfetch-gpu")
        if profile == "cuda-worker":
            pool = {
                "id": "test-vram", "kind": "dedicated_vram", "scope": "device",
                "total_bytes": observed(24 * GIB, "fastfetch-gpu"),
                "available_bytes": observed(8 * GIB, "fastfetch-gpu"),
                "evidence_ids": ["fastfetch-gpu"],
            }
            report["memory"]["pools"].append(pool)
        gpu["memory_pool_ids"] = [pool["id"]]
    untested = {
        "status": "NOT_TESTED", "tested_at": None, "evidence_ref": None,
        "evidence_id": None, "model_revision": None, "configuration_id": None,
        "reason": "not_requested",
    }
    report["runtimes"] = [{
        "id": "test-runtime", "name": backend, "backend": hardware_backend,
        "device_ids": [device_id],
        "installed": observed(False, "test-runtime-probe"),
        "version": unknown("version_not_checked", "test-runtime-probe"),
        "execution": {key: deepcopy(untested) for key in
                      ("device_access", "inference", "lora", "qlora")},
    }]
    catalog = json.loads((FIXTURES / "planning/catalog.json").read_text(encoding="utf-8"))
    model = catalog["model"]
    if profile not in GGUF_PROFILES:
        model["format"] = "safetensors"
        model["source"] = "https://artifacts.example.org/models/synthetic-snapshot.tar.gz"
        catalog["model_layout"] = {
            "kind": "snapshot_archive", "complete": True,
            "files": [
                {"path": path, "role": role, "checksum": "sha256:" + digit * 64,
                 "size_bytes": size}
                for path, role, digit, size in [
                    ("config.json", "configuration", "1", 128),
                    ("tokenizer_config.json", "tokenizer_configuration", "2", 128),
                    ("tokenizer.json", "tokenizer", "3", 512),
                    ("model.safetensors", "weights", "4", 1048576),
                ]
            ],
            "weight_map": None,
        }
        catalog["runtime_environment"] = (
            {"kind": "python_wheels", "python_version": "3.13.1", "abi": "cp313",
             "platform_tag": "macosx_15_0_arm64", "dependencies_complete": True}
            if profile == "mlx-native" else
            {"kind": "oci_image", "platform": "linux/amd64"}
        )
    context = {
        "contract_version": "rec-07-v0.2-draft", "catalog_revision": catalog["revision"],
        "algorithm_revision": "b" * 40, "report_id": report["report_id"], "placeholder": False,
    }
    rec_request = dict(context, workload="inference", priority="memory",
                       candidate_ids=["test-candidate"], memory_pool_id=pool["id"],
                       available_bytes=8 * GIB, reserved_bytes=GIB,
                       min_context_tokens=256, runtime_id="test-runtime", device_id=device_id,
                       addressable_memory_limit_bytes=limit, dataset_revision=None)
    choice = {
        "candidate_id": "test-candidate", "model_id": model["model_id"],
        "model_revision": model["revision"], "license": model["license"],
        "workload": "inference", "runner": profile, "os": report["system"]["os"]["value"],
        "backend": backend, "backend_version": "1.2.3", "config_version": "config-v1",
        "quantization": "Q4", "context_tokens": 256, "batch_size": 1, "training": None,
        "estimated_memory_bytes": 2 * GIB, "support": "supported",
        "execution_validation": "NOT_TESTED", "confidence": "low",
        "reasons": ["Synthetic fixture with explicit target and measured pool."],
    }
    platform = {"os": choice["os"], "architecture": report["system"]["architecture"]["value"]}
    runtime = dict(platform, id="runtime", kind="image" if artifact_format == "oci" else "package",
                   role="runtime", name=backend, version="1.2.3", format=artifact_format,
                   source="https://artifacts.example.org/runtime-1.2.3.tar.gz",
                   checksum="sha256:" + "e" * 64, download_bytes=4096,
                   installed_bytes=8192, license="MIT", gated=False, access_conditions=None,
                   requires=[])
    if artifact_format == "oci":
        runtime["source"] = "registry.example.org/compass/runtime@sha256:" + "e" * 64
    elif artifact_format == "wheel":
        runtime["source"] = "https://artifacts.example.org/mlx-1.2.3-cp313-cp313-macosx_15_0_arm64.whl"
        runtime["requires"] = [{"name": "numpy", "version": "2.1.0"}]
    model_artifact = dict(platform, id="model", kind="model", role="model", name=model["model_id"],
                          version=model["revision"],
                          format="file" if profile in GGUF_PROFILES else "archive",
                          source=model["source"], checksum=model["checksum"],
                          download_bytes=model["size_bytes"],
                          installed_bytes=sum(f["size_bytes"] for f in catalog["model_layout"]["files"]),
                          license=model["license"], gated=model["gated"],
                          access_conditions=model["access_conditions"], requires=[])
    catalog["artifacts"] = [runtime, model_artifact]
    if profile == "mlx-native":
        dependency = dict(runtime, id="numpy", role="dependency", name="numpy", version="2.1.0",
                          source="https://artifacts.example.org/numpy-2.1.0-cp313-cp313-macosx_15_0_arm64.whl",
                          checksum="sha256:" + "f" * 64, requires=[])
        catalog["artifacts"].append(dependency)
    return {
        "schema_version": "hw03-request-v1", "host_id": "test-host",
        "recommendation_id": "test-recommendation", "version": 1, "hardware": report,
        "recommendation_request": rec_request,
        "recommendation_response": dict(context, status="ready", selected=choice, alternatives=[]),
        "catalog": catalog,
    }


def set_at(value, path, replacement):
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = replacement


def assert_no_plan(result, status=None):
    if status:
        assert result["status"] == status
    else:
        assert result["status"] in {"blocked", "needs_information"}
    assert result["execution_authorized"] is False
    assert result["issues"]
    assert result["plan"] is None
    assert result["digest"] is None
    assert result["backend_preview"] is None


def assert_rejected(request):
    """Malformed inputs raise; well-formed but unsafe inputs produce no steps."""
    try:
        result = build_plan(request, now=NOW)
    except PlanError:
        return
    assert_no_plan(result)


@pytest.mark.parametrize("profile", PROFILES)
def test_complete_profile_plans_without_authorizing_execution(profile):
    request = make_request(profile)
    original = deepcopy(request)
    validate_hardware(request["hardware"])
    validate(request["recommendation_request"], "recommendation_request")
    validate(request["recommendation_response"], "recommendation_response")
    result = build_plan(request, now=NOW)
    assert result["status"] == "planned"
    assert result["execution_authorized"] is False
    assert request == original
    plan = result["plan"]
    assert plan["request"] == original
    assert plan["profile"] == profile
    assert plan["download_bytes"] == sum(a["download_bytes"] for a in request["catalog"]["artifacts"])
    assert plan["disk_estimate_bytes"] == sum(a["download_bytes"] + a["installed_bytes"]
                                             for a in request["catalog"]["artifacts"])
    assert plan["free_disk_checked"] is False
    assert plan["restart_required"] is False
    assert plan["prerequisites"]
    assert result["digest"] == canonical_digest(plan)
    assert verify_plan(result, result["digest"], now=NOW) is None
    preview = result["backend_preview"]
    assert preview["submission_allowed"] is False
    assert set(preview["reasons"]) == {"artifact_manifest_binding_unagreed", "target_binding_unagreed"}
    validate(preview["plan_create"], "backend", definition="PlanCreate")
    assert preview["digest"] == canonical_digest(preview["plan_create"])
    assert preview["digest"] != result["digest"]
    assert build_plan(request, now=NOW) == result


@pytest.mark.parametrize("profile,required", [
    ("cpu-native", {"extract_archive", "stage_model"}),
    ("metal-native", {"extract_archive", "stage_model"}),
    ("mlx-native", {"create_venv", "install_wheels", "verify_model_snapshot",
                    "extract_model_snapshot", "stage_model"}),
    ("cuda-worker", {"pull_image", "create_volumes", "verify_model_snapshot",
                     "extract_model_snapshot", "stage_model"}),
])
def test_operations_verify_before_use_and_have_user_scoped_rollback(profile, required):
    request = make_request(profile)
    operations = build_plan(request, now=NOW)["plan"]["operations"]
    names = [step["operation"] for step in operations]
    assert required <= set(names)
    assert set(names) <= {"create_workspace", "download", "verify_checksum", "extract_archive",
                          "create_venv", "install_wheels", "pull_image", "create_volumes", "stage_model",
                          "verify_model_snapshot", "extract_model_snapshot"}
    artifacts = {a["id"]: a for a in request["catalog"]["artifacts"]}
    downloaded, verified = set(), set()
    for step in operations:
        assert step["privilege"] == "user"
        assert step["rollback"]
        assert step["purpose"]
        assert set(step["artifact_ids"]) <= artifacts.keys()
        ids = set(step["artifact_ids"])
        if step["operation"] == "download":
            downloaded.update(ids)
        elif step["operation"] == "verify_checksum":
            assert ids <= downloaded
            verified.update(ids)
        elif step["operation"] in {"extract_archive", "install_wheels", "stage_model",
                                   "verify_model_snapshot", "extract_model_snapshot"}:
            assert ids <= verified
    assert {a["id"] for a in artifacts.values() if a["format"] != "oci"} <= verified
    if profile not in GGUF_PROFILES:
        assert names.index("verify_model_snapshot") < names.index("extract_model_snapshot")
        assert names.index("extract_model_snapshot") < names.index("stage_model")
        for operation in ("verify_model_snapshot", "extract_model_snapshot", "stage_model"):
            assert "model" in next(step["artifact_ids"] for step in operations
                                   if step["operation"] == operation)


@pytest.mark.parametrize("path,value", [
    (("version",), True), (("version",), 1.0), (("version",), 0),
    (("version",), 2147483648), (("version",), "1"),
    (("catalog", "artifacts", 0, "download_bytes"), True),
    (("catalog", "artifacts", 0, "installed_bytes"), 1.0),
    (("recommendation_request", "reserved_bytes"), False),
    (("recommendation_response", "selected", "batch_size"), 1.0),
    (("hardware", "created_at"), "2026-11-07T00:00:00"),
    (("hardware", "evidence", 0, "observed_at"), "not-a-date"),
])
def test_strict_validation_rejects_invalid_types_and_formats(path, value):
    request = make_request()
    set_at(request, path, value)
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)


@pytest.mark.parametrize("path,value", [
    (("recommendation_request", "report_id"), "different-report"),
    (("recommendation_response", "report_id"), "different-report"),
    (("recommendation_response", "algorithm_revision"), "1" * 40),
    (("catalog", "revision"), "1" * 40),
    (("recommendation_request", "candidate_ids"), ["not-selected"]),
    (("recommendation_request", "runtime_id"), "missing-runtime"),
    (("recommendation_request", "memory_pool_id"), "missing-pool"),
    (("recommendation_request", "available_bytes"), 9 * GIB),
    (("recommendation_request", "min_context_tokens"), 1024),
    (("recommendation_response", "selected", "estimated_memory_bytes"), 9 * GIB),
    (("recommendation_response", "selected", "os"), "windows"),
    (("recommendation_response", "selected", "model_revision"), "1" * 40),
    (("recommendation_response", "selected", "license"), "different-license"),
    (("recommendation_response", "selected", "quantization"), "Q8"),
    (("recommendation_response", "selected", "execution_validation"), "PASSED"),
    (("catalog", "artifacts", 0, "architecture"), "aarch64"),
    (("catalog", "artifacts", 0, "version"), "9.9.9"),
    (("catalog", "artifacts", 1, "checksum"), "sha256:" + "0" * 64),
    (("catalog", "artifacts", 1, "download_bytes"), 123),
    (("catalog", "artifacts", 1, "license"), "different-license"),
    (("hardware", "runtimes", 0, "device_ids"), []),
])
def test_cross_contract_mismatches_never_produce_executable_steps(path, value):
    request = make_request()
    set_at(request, path, value)
    assert_rejected(request)


@pytest.mark.parametrize("url", [
    "http://artifacts.example.org/runtime.tar.gz", "https://user:password@artifacts.example.org/file",
    "https://artifacts.example.org/file?token=secret", "https://artifacts.example.org/file#fragment",
    "file:///tmp/runtime.tar.gz", "https://artifacts.example.org/file\ncommand",
])
def test_unsafe_artifact_sources_are_rejected(url):
    request = make_request()
    request["catalog"]["artifacts"][0]["source"] = url
    assert_rejected(request)


@pytest.mark.parametrize("version", ["latest", "main", "master", "stable", "nightly", "demo", "placeholder"])
def test_floating_runtime_versions_are_rejected(version):
    request = make_request()
    request["catalog"]["artifacts"][0]["version"] = version
    request["recommendation_response"]["selected"]["backend_version"] = version
    assert_rejected(request)


@pytest.mark.parametrize("location", [(), ("catalog",), ("catalog", "artifacts", 0),
                                      ("recommendation_response", "selected")])
def test_unknown_fields_cannot_smuggle_commands_or_credentials(location):
    request = make_request()
    node = request
    for key in location:
        node = node[key]
    node["shell_command"] = "sudo remove-everything --token=private-secret"
    with pytest.raises(PlanError) as error:
        build_plan(request, now=NOW)
    assert "private-secret" not in str(error.value)


@pytest.mark.parametrize("mutation", ["duplicate", "no-runtime", "no-model"])
def test_artifact_manifest_requires_unique_ids_and_complete_roles(mutation):
    request = make_request()
    artifacts = request["catalog"]["artifacts"]
    if mutation == "duplicate":
        artifacts.append(deepcopy(artifacts[0]))
    else:
        artifacts[:] = [a for a in artifacts if a["role"] != mutation.removeprefix("no-")]
    assert_rejected(request)


@pytest.mark.parametrize("field", ["os", "architecture"])
def test_unknown_required_environment_fact_needs_information(field):
    request = make_request()
    request["hardware"]["system"][field] = unknown("missing_field")
    assert_no_plan(build_plan(request, now=NOW), "needs_information")


@pytest.mark.parametrize("location", ["recommendation_request", "recommendation_response"])
def test_placeholder_recommendations_are_not_installation_basis(location):
    request = make_request()
    request[location]["placeholder"] = True
    assert_rejected(request)


def test_example_report_and_reported_environment_are_not_observations():
    request = make_request()
    request["hardware"]["report_kind"] = "example"
    assert_rejected(request)
    request = make_request()
    source = deepcopy(request["hardware"]["evidence"][0])
    source.update(id="test-user-report", kind="user_report", observed_at=None)
    request["hardware"]["evidence"].append(source)
    request["hardware"]["system"]["os"].update(status="reported", evidence_id=source["id"])
    validate_hardware(request["hardware"])
    assert_rejected(request)


@pytest.mark.parametrize("status,details,expected", [
    ("needs_information", {"missing_fields": ["available_bytes"], "question": "Measure available memory."}, "needs_information"),
    ("no_candidates", {"reasons": ["No model fits this measured budget."]}, "blocked"),
    ("invalid_request", {"field": "candidate_ids", "message": "Invalid candidate set."}, "blocked"),
])
def test_nonready_recommendations_do_not_receive_steps(status, details, expected):
    request = make_request()
    response = request["recommendation_response"]
    del response["selected"], response["alternatives"]
    response.update(status=status, **details)
    assert_no_plan(build_plan(request, now=NOW), expected)


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_training_is_explicitly_blocked_without_losing_inputs(workload):
    request = make_request("cuda-worker")
    dataset = {"dataset_id": "test-dataset", "revision": "2" * 40, "format": "jsonl-text-v1",
               "checksum": "sha256:" + "3" * 64, "license": "CC0-1.0",
               "source": "https://artifacts.example.org/training.jsonl", "split": "train"}
    request["catalog"]["dataset"] = dataset
    request["recommendation_request"].update(workload=workload, dataset_revision=dataset["revision"])
    request["recommendation_response"]["selected"].update(
        workload=workload, training={"dataset_revision": dataset["revision"], "lora_rank": 16})
    original = deepcopy(request)
    result = build_plan(request, now=NOW)
    assert_no_plan(result, "blocked")
    assert "training_mapping_unagreed" in {issue["code"] for issue in result["issues"]}
    assert request == original


@pytest.mark.parametrize("installed", [False, None])
def test_missing_runtime_installation_does_not_prevent_install_plan(installed):
    request = make_request()
    request["hardware"]["runtimes"][0]["installed"] = (
        observed(False, "test-runtime-probe") if installed is False else unknown("probe_not_implemented"))
    assert build_plan(request, now=NOW)["status"] == "planned"


@pytest.mark.parametrize("value,expected", [(0, "blocked"), (None, "needs_information")])
def test_zero_memory_is_not_unknown_memory(value, expected):
    request = make_request()
    fact = unknown("probe_not_implemented") if value is None else observed(value, "fastfetch-memory")
    request["hardware"]["memory"]["environment_available_bytes"] = deepcopy(fact)
    request["hardware"]["memory"]["pools"][0]["available_bytes"] = fact
    request["recommendation_request"].update(available_bytes=value, reserved_bytes=0)
    assert_no_plan(build_plan(request, now=NOW), expected)


@pytest.mark.parametrize("value,expected", [(0, "blocked"), (None, "needs_information")])
def test_gpu_allocation_limit_is_neither_inferred_nor_replaced_by_pool_size(value, expected):
    request = make_request("cuda-worker")
    gpu = request["hardware"]["gpu_inventory"]["devices"][0]
    gpu["addressable_memory_limit_bytes"] = (unknown("probe_not_implemented") if value is None
                                             else observed(value, "fastfetch-gpu"))
    request["recommendation_request"]["addressable_memory_limit_bytes"] = value
    assert_no_plan(build_plan(request, now=NOW), expected)


def test_amd_gpu_is_not_aliased_to_cuda():
    request = make_request("cuda-worker")
    request["hardware"]["gpu_inventory"]["devices"][0]["vendor"]["value"] = "amd"
    assert_rejected(request)


@pytest.mark.parametrize("age", [601, -61])
def test_stale_and_future_observations_require_new_information(age):
    request = make_request()
    assert_no_plan(build_plan(request, now=NOW + timedelta(seconds=age)), "needs_information")


def test_full_scope_snapshot_is_detached_and_unicode_hash_is_canonical():
    request = make_request()
    request["recommendation_response"]["selected"]["reasons"] = ["설치 검토 — café"]
    result = build_plan(request, now=NOW)
    frozen = deepcopy(result)
    request["catalog"]["artifacts"][0]["checksum"] = "sha256:" + "0" * 64
    assert result == frozen
    encoded = json.dumps(result["plan"], ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    assert result["digest"] == "sha256:" + hashlib.sha256(encoded).hexdigest()
    assert canonical_digest({"b": "한글", "a": [1, 2]}) == canonical_digest({"a": [1, 2], "b": "한글"})
    assert canonical_digest([1, 2]) != canonical_digest([2, 1])
    result["plan"]["request"]["catalog"]["model"]["license"] = "changed"
    assert request["catalog"]["model"]["license"] == "Apache-2.0"


@pytest.mark.parametrize("path,value", [
    (("request", "catalog", "artifacts", 0, "checksum"), "sha256:" + "0" * 64),
    (("request", "recommendation_request", "reserved_bytes"), 0),
    (("operations", 0, "rollback"), "Delete files outside plan workspace"),
    (("expires_at",), "2027-01-01T00:00:00Z"),
    (("download_bytes",), 1),
])
def test_full_plan_digest_detects_tampering(path, value):
    result = build_plan(make_request(), now=NOW)
    digest = result["digest"]
    set_at(result["plan"], path, value)
    with pytest.raises(PlanError):
        verify_plan(result, digest, now=NOW)


@pytest.mark.parametrize("operation", ["sudo", "download", "create_workspace"])
def test_recomputed_digest_cannot_authorize_injected_operations(operation):
    result = build_plan(make_request(), now=NOW)
    result["plan"]["operations"].append({
        "operation": operation, "artifact_ids": [], "purpose": "Injected operation",
        "privilege": "user", "rollback": "Retain all unrelated files",
    })
    result["digest"] = canonical_digest(result["plan"])
    with pytest.raises(PlanError):
        verify_plan(result, result["digest"], now=NOW)


@pytest.mark.parametrize("path,value", [
    (("execution_authorized",), True),
    (("backend_preview", "submission_allowed"), True),
    (("backend_preview", "plan_create", "host_id"), "another-host"),
    (("issues",), [{"code": "injected", "field": ""}]),
])
def test_verifier_rebuild_checks_fields_outside_full_plan_digest(path, value):
    result = build_plan(make_request(), now=NOW)
    set_at(result, path, value)
    with pytest.raises(PlanError):
        verify_plan(result, result["digest"], now=NOW)


def test_external_expected_digest_prevents_replacing_request_and_resigning():
    result = build_plan(make_request(), now=NOW)
    old_digest = result["digest"]
    changed = make_request()
    changed["host_id"] = "different-host"
    replacement = build_plan(changed, now=NOW)
    assert replacement["digest"] != old_digest
    with pytest.raises(PlanError):
        verify_plan(replacement, old_digest, now=NOW)


@pytest.mark.parametrize("seconds,expired", [(1799, False), (1800, True), (1801, True)])
def test_local_review_ttl_boundary(seconds, expired):
    result = build_plan(make_request(), now=NOW)
    instant = NOW + timedelta(seconds=seconds)
    if expired:
        with pytest.raises(PlanError):
            verify_plan(result, result["digest"], now=instant)
    else:
        assert verify_plan(result, result["digest"], now=instant) is None


@pytest.mark.parametrize("raw", [
    b'{"x":1,"x":2}', b'{"nested":{"x":1,"x":2}}', b'{"x":NaN}',
    b'{"x":Infinity}', b'{"x":-Infinity}', b'{"x":"\xff"}', b'{"x":',
    pytest.param(b' ' * (4 * 1024 * 1024 + 1), id="oversized-document"),
])
def test_json_loader_rejects_ambiguous_nonfinite_invalid_or_oversized_documents(tmp_path, raw):
    path = tmp_path / "untrusted.json"
    path.write_bytes(raw)
    with pytest.raises(PlanError):
        load_json(path)


def test_json_loader_preserves_valid_unicode_and_zero(tmp_path):
    path = tmp_path / "request.json"
    value = {"label": "설치 계획", "bytes": 0, "unknown": None}
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    assert load_json(path) == value


@pytest.mark.parametrize("mutation", ["scope", "dangling-evidence", "future-evidence", "pool-scope"])
def test_hardware_semantic_errors_are_rejected_not_normalized_away(mutation):
    request = make_request()
    report = request["hardware"]
    if mutation == "scope":
        report["evidence"][0]["scope"] = "physical_host"
    elif mutation == "dangling-evidence":
        report["system"]["os"]["evidence_id"] = "missing-evidence"
    elif mutation == "future-evidence":
        report["evidence"][0]["observed_at"] = "2026-11-07T00:00:01Z"
    else:
        report["memory"]["pools"][0]["scope"] = "physical_host"
    original = deepcopy(request)
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)
    assert request == original


@pytest.mark.parametrize("context", ["container", "vm", "wsl"])
def test_execution_environment_is_not_replaced_with_physical_host(context):
    request = make_request()
    report = request["hardware"]
    report["system"]["execution_context"] = observed(context, "test-runtime-probe")
    report["evidence"].append({
        "id": "test-host-probe", "kind": "local_probe", "scope": "physical_host",
        "source": "Synthetic TEST DATA: different physical host OS",
        "recorded_at": NOW.isoformat(), "observed_at": NOW.isoformat(), "reference_url": None,
    })
    report["system"]["physical_host_os"] = observed("windows", "test-host-probe")
    result = build_plan(request, now=NOW)
    assert result["status"] == "planned"
    assert result["plan"]["request"]["hardware"]["system"]["os"]["value"] == "linux"
    assert result["plan"]["request"]["hardware"]["system"]["physical_host_os"]["value"] == "windows"
    assert all(a["os"] == "linux" for a in result["plan"]["request"]["catalog"]["artifacts"])


@pytest.mark.parametrize("mutation", ["floating-tag", "digest-mismatch", "platform-mismatch",
                                    "wrong-backend", "missing-binding", "wrong-limit"])
def test_cuda_requires_exact_digest_platform_and_runtime_device_binding(mutation):
    request = make_request("cuda-worker")
    runtime = request["catalog"]["artifacts"][0]
    if mutation == "floating-tag":
        runtime["source"] = "registry.example.org/compass/runtime:latest"
    elif mutation == "digest-mismatch":
        runtime["checksum"] = "sha256:" + "0" * 64
    elif mutation == "platform-mismatch":
        runtime["os"] = "windows"
    elif mutation == "wrong-backend":
        request["hardware"]["runtimes"][0]["backend"] = "rocm"
    elif mutation == "missing-binding":
        request["hardware"]["gpu_inventory"]["devices"][0]["memory_pool_ids"] = []
    else:
        request["recommendation_request"]["addressable_memory_limit_bytes"] = 5 * GIB
    assert_rejected(request)


@pytest.mark.parametrize("field,value", [
    ("source", "https://artifacts.example.org/different-model.gguf"),
    ("version", "1" * 40), ("name", "another-model"),
    ("gated", True), ("access_conditions", "Acceptance required"),
])
def test_model_artifact_must_exactly_match_supplied_catalog(field, value):
    request = make_request()
    request["catalog"]["artifacts"][1][field] = value
    assert_rejected(request)


def test_recomputed_digest_cannot_extend_review_expiry_or_alter_rollback():
    for path, value in [
        (("expires_at",), "2027-01-01T00:00:00Z"),
        (("operations", 0, "rollback"), "Remove shared cache and unrelated files"),
    ]:
        result = build_plan(make_request(), now=NOW)
        set_at(result["plan"], path, value)
        result["digest"] = canonical_digest(result["plan"])
        with pytest.raises(PlanError):
            verify_plan(result, result["digest"], now=NOW)


def test_order_of_operations_is_part_of_integrity_even_after_resigning():
    result = build_plan(make_request(), now=NOW)
    original_digest = result["digest"]
    result["plan"]["operations"].reverse()
    result["digest"] = canonical_digest(result["plan"])
    assert result["digest"] != original_digest
    with pytest.raises(PlanError):
        verify_plan(result, result["digest"], now=NOW)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("field", ["model_layout", "runtime_environment"])
def test_unknown_bundle_metadata_needs_information(profile, field):
    request = make_request(profile)
    request["catalog"][field] = None
    assert_no_plan(build_plan(request, now=NOW), "needs_information")


@pytest.mark.parametrize("profile", PROFILES)
def test_explicitly_incomplete_model_layout_needs_information(profile):
    request = make_request(profile)
    request["catalog"]["model_layout"]["complete"] = False
    assert_no_plan(build_plan(request, now=NOW), "needs_information")


@pytest.mark.parametrize("profile,model_format", [
    ("cpu-native", "safetensors"), ("mlx-native", "gguf"), ("cuda-worker", "gguf"),
])
def test_model_format_must_match_runtime(profile, model_format):
    request = make_request(profile)
    request["catalog"]["model"]["format"] = model_format
    assert_rejected(request)


@pytest.mark.parametrize("profile", ["mlx-native", "cuda-worker"])
def test_lone_safetensors_file_is_not_a_complete_snapshot(profile):
    request = make_request(profile)
    catalog = request["catalog"]
    weights = deepcopy(catalog["model_layout"]["files"][-1])
    weights["checksum"] = catalog["model"]["checksum"]
    catalog["model_layout"] = {
        "kind": "single_file", "complete": True, "files": [weights], "weight_map": None,
    }
    catalog["artifacts"][1]["format"] = "file"
    catalog["artifacts"][1]["installed_bytes"] = weights["size_bytes"]
    assert_rejected(request)


@pytest.mark.parametrize("role", ["configuration", "tokenizer_configuration", "tokenizer", "weights"])
def test_snapshot_requires_every_model_loading_role(role):
    request = make_request("mlx-native")
    catalog = request["catalog"]
    catalog["model_layout"]["files"] = [
        f for f in catalog["model_layout"]["files"] if f["role"] != role
    ]
    catalog["artifacts"][1]["installed_bytes"] = sum(
        f["size_bytes"] for f in catalog["model_layout"]["files"]
    )
    assert_rejected(request)


@pytest.mark.parametrize("mutation", ["empty", "wrong-config-name", "wrong-tokenizer-name",
                                    "wrong-weight-extension", "installed-size", "unexpected-index",
                                    "unexpected-map"])
def test_snapshot_contradictions_cannot_be_planned(mutation):
    request = make_request("mlx-native")
    catalog = request["catalog"]
    layout = catalog["model_layout"]
    if mutation == "empty":
        layout["files"] = []
    elif mutation == "wrong-config-name":
        layout["files"][0]["path"] = "not-config.json"
    elif mutation == "wrong-tokenizer-name":
        layout["files"][2]["path"] = "not-tokenizer.json"
    elif mutation == "wrong-weight-extension":
        layout["files"][-1]["path"] = "model.gguf"
    elif mutation == "installed-size":
        catalog["artifacts"][1]["installed_bytes"] += 1
    elif mutation == "unexpected-index":
        layout["files"].append(dict(layout["files"][0], path="model.safetensors.index.json",
                                    role="weights_index"))
        catalog["artifacts"][1]["installed_bytes"] += layout["files"][0]["size_bytes"]
    else:
        layout["weight_map"] = {"tensor": "model.safetensors"}
    assert_rejected(request)


@pytest.mark.parametrize("path", [
    "/model.safetensors", "../model.safetensors", "dir/../model.safetensors",
    "./model.safetensors", "dir//model.safetensors", "dir\\model.safetensors",
    "C:/model.safetensors", "model\n.safetensors", "model\x00.safetensors",
])
def test_snapshot_paths_cannot_escape_or_have_ambiguous_components(path):
    request = make_request("mlx-native")
    request["catalog"]["model_layout"]["files"][-1]["path"] = path
    assert_rejected(request)


@pytest.mark.parametrize("path", ["config.json", "CONFIG.JSON"])
def test_snapshot_rejects_duplicate_and_casefold_colliding_paths(path):
    request = make_request("mlx-native")
    catalog = request["catalog"]
    duplicate = dict(catalog["model_layout"]["files"][0], path=path, role="auxiliary")
    catalog["model_layout"]["files"].append(duplicate)
    catalog["artifacts"][1]["installed_bytes"] += duplicate["size_bytes"]
    assert_rejected(request)


@pytest.mark.parametrize("field,value", [
    ("checksum", "sha256:" + "0" * 64), ("size_bytes", 1048577),
    ("path", "model.safetensors"), ("role", "auxiliary"),
])
def test_single_gguf_layout_is_bound_to_primary_model(field, value):
    request = make_request()
    request["catalog"]["model_layout"]["files"][0][field] = value
    assert_rejected(request)


def make_sharded_request(profile="mlx-native"):
    """Synthetic archive inventory; no actual model bytes are supplied."""
    request = make_request(profile)
    catalog = request["catalog"]
    layout = catalog["model_layout"]
    layout["files"][-1]["path"] = "model-00001-of-00002.safetensors"
    layout["files"].extend([
        {"path": "model-00002-of-00002.safetensors", "role": "weights",
         "checksum": "sha256:" + "5" * 64, "size_bytes": 4096},
        {"path": "model.safetensors.index.json", "role": "weights_index",
         "checksum": "sha256:" + "6" * 64, "size_bytes": 256},
        {"path": "generation_config.json", "role": "auxiliary",
         "checksum": "sha256:" + "7" * 64, "size_bytes": 128},
    ])
    layout["weight_map"] = {
        "layer.0.weight": "model-00001-of-00002.safetensors",
        "layer.1.weight": "model-00002-of-00002.safetensors",
    }
    catalog["artifacts"][1]["installed_bytes"] = sum(f["size_bytes"] for f in layout["files"])
    return request


@pytest.mark.parametrize("profile", ["mlx-native", "cuda-worker"])
def test_complete_sharded_snapshot_with_auxiliary_inventory_is_supported(profile):
    request = make_sharded_request(profile)
    result = build_plan(request, now=NOW)
    assert result["status"] == "planned"
    assert result["plan"]["request"]["catalog"]["model_layout"] == request["catalog"]["model_layout"]
    assert verify_plan(result, result["digest"], now=NOW) is None


@pytest.mark.parametrize("mutation", ["no-index", "wrong-index-name", "no-map", "empty-map",
                                    "missing-shard", "unreferenced-shard", "unknown-shard",
                                    "blank-tensor"])
def test_sharded_snapshot_requires_consistent_index_and_exact_shard_coverage(mutation):
    request = make_sharded_request()
    catalog = request["catalog"]
    layout = catalog["model_layout"]
    if mutation == "no-index":
        layout["files"] = [f for f in layout["files"] if f["role"] != "weights_index"]
    elif mutation == "wrong-index-name":
        next(f for f in layout["files"] if f["role"] == "weights_index")["path"] = "index.json"
    elif mutation == "no-map":
        layout["weight_map"] = None
    elif mutation == "empty-map":
        layout["weight_map"] = {}
    elif mutation == "missing-shard":
        layout["files"] = [f for f in layout["files"]
                           if f["path"] != "model-00002-of-00002.safetensors"]
    elif mutation == "unreferenced-shard":
        del layout["weight_map"]["layer.1.weight"]
    elif mutation == "unknown-shard":
        layout["weight_map"]["layer.1.weight"] = "missing.safetensors"
    else:
        layout["weight_map"][" "] = layout["weight_map"].pop("layer.1.weight")
    catalog["artifacts"][1]["installed_bytes"] = sum(f["size_bytes"] for f in layout["files"])
    assert_rejected(request)


@pytest.mark.parametrize("field,value", [("checksum", "sha256:" + "8" * 64), ("size_bytes", 129)])
@pytest.mark.parametrize("file_index", range(7))
def test_every_snapshot_file_hash_and_size_is_review_digest_bound(field, value, file_index):
    request = make_sharded_request()
    original = build_plan(request, now=NOW)
    changed = deepcopy(request)
    file_entry = changed["catalog"]["model_layout"]["files"][file_index]
    old_size = file_entry["size_bytes"]
    file_entry[field] = value
    changed["catalog"]["artifacts"][1]["installed_bytes"] += file_entry["size_bytes"] - old_size
    replacement = build_plan(changed, now=NOW)
    assert replacement["status"] == "planned"
    assert replacement["digest"] != original["digest"]
    with pytest.raises(PlanError):
        verify_plan(replacement, original["digest"], now=NOW)
    set_at(original["plan"], ("request", "catalog", "model_layout", "files", file_index, field), value)
    with pytest.raises(PlanError):
        verify_plan(original, original["digest"], now=NOW)


def test_source_archive_is_not_mistaken_for_prebuilt_runtime():
    request = make_request()
    request["catalog"]["runtime_environment"]["prebuilt"] = False
    result = build_plan(request, now=NOW)
    assert_no_plan(result, "blocked")
    assert "source_build_not_planned" in {issue["code"] for issue in result["issues"]}


@pytest.mark.parametrize("entrypoint", ["", "/bin/llama-cli", "../llama-cli", "bin\\llama-cli"])
def test_prebuilt_entrypoint_must_be_confined(entrypoint):
    request = make_request()
    request["catalog"]["runtime_environment"]["entrypoint"] = entrypoint
    assert_rejected(request)


def test_incomplete_offline_wheel_set_needs_information():
    request = make_request("mlx-native")
    request["catalog"]["runtime_environment"]["dependencies_complete"] = False
    assert_no_plan(build_plan(request, now=NOW), "needs_information")


@pytest.mark.parametrize("name,version", [("MLX", "1.2.3"), ("mlx", "1.2.4")])
def test_wheel_distribution_collisions_are_rejected_even_with_distinct_ids(name, version):
    request = make_request("mlx-native")
    runtime = request["catalog"]["artifacts"][0]
    request["catalog"]["artifacts"].append(dict(
        runtime, id="duplicate-wheel", role="dependency", name=name, version=version,
        source=f"https://artifacts.example.org/mlx-{version}-cp313-cp313-macosx_15_0_arm64.whl",
    ))
    assert_rejected(request)


def test_wheel_hyphen_underscore_names_share_one_distribution():
    request = make_request("mlx-native")
    dependency = request["catalog"]["artifacts"][-1]
    dependency.update(name="foo-bar", source="https://artifacts.example.org/foo_bar-2.1.0-py3-none-any.whl")
    request["catalog"]["artifacts"][0]["requires"] = [{"name": "foo-bar", "version": "2.1.0"}]
    request["catalog"]["artifacts"].append(dict(dependency, id="duplicate-wheel", name="foo_bar"))
    assert_rejected(request)


@pytest.mark.parametrize("mutation", ["missing-dependency", "wrong-pin", "filename-name",
                                    "filename-version", "invalid-filename", "abi", "interpreter",
                                    "platform", "future-deployment"])
def test_wheel_manifest_requires_pinned_closure_and_compatible_filename_tags(mutation):
    request = make_request("mlx-native")
    catalog = request["catalog"]
    runtime = catalog["artifacts"][0]
    if mutation == "missing-dependency":
        catalog["artifacts"].pop()
    elif mutation == "wrong-pin":
        runtime["requires"][0]["version"] = "2.2.0"
    elif mutation == "abi":
        catalog["runtime_environment"]["abi"] = "cp312"
    elif mutation == "interpreter":
        catalog["runtime_environment"]["python_version"] = "3.12.1"
    else:
        filename = {
            "filename-name": "other-1.2.3-cp313-cp313-macosx_15_0_arm64.whl",
            "filename-version": "mlx-1.2.4-cp313-cp313-macosx_15_0_arm64.whl",
            "invalid-filename": "mlx-1.2.3.whl",
            "platform": "mlx-1.2.3-cp313-cp313-manylinux_2_28_x86_64.whl",
            "future-deployment": "mlx-1.2.3-cp313-cp313-macosx_99_0_arm64.whl",
        }[mutation]
        runtime["source"] = "https://artifacts.example.org/" + filename
    assert_rejected(request)


@pytest.mark.parametrize("tag", [
    "py3-none-any", "py313-none-any", "py39-none-any", "py39.py310-none-any",
    "cp39-abi3-macosx_15_0_arm64",
])
def test_compatible_dependency_wheels_are_allowed(tag):
    request = make_request("mlx-native")
    request["catalog"]["artifacts"][-1]["source"] = (
        f"https://artifacts.example.org/numpy-2.1.0-{tag}.whl"
    )
    assert build_plan(request, now=NOW)["status"] == "planned"


@pytest.mark.parametrize("platform", ["linux/arm64", "linux/x86_64"])
def test_oci_platform_must_be_canonical_and_match_observed_architecture(platform):
    request = make_request("cuda-worker")
    request["catalog"]["runtime_environment"]["platform"] = platform
    assert_rejected(request)


@pytest.mark.parametrize("port", ["0", "65536", "99999"])
def test_oci_registry_port_must_be_in_valid_range(port):
    request = make_request("cuda-worker")
    request["catalog"]["artifacts"][0]["source"] = (
        f"registry.example.org:{port}/compass/runtime@sha256:" + "e" * 64
    )
    assert_rejected(request)


@pytest.mark.parametrize("port", ["1", "65535"])
def test_oci_registry_valid_boundary_ports_are_allowed(port):
    request = make_request("cuda-worker")
    request["catalog"]["artifacts"][0]["source"] = (
        f"registry.example.org:{port}/compass/runtime@sha256:" + "e" * 64
    )
    assert build_plan(request, now=NOW)["status"] == "planned"


@pytest.mark.parametrize("host", [
    "registry..example.org", "-registry.example.org", "registry-.example.org",
    "a" * 64 + ".example.org", ".".join(["a" * 63] * 4),
])
def test_oci_registry_rejects_invalid_dns_labels(host):
    request = make_request("cuda-worker")
    request["catalog"]["artifacts"][0]["source"] = (
        f"{host}/compass/runtime@sha256:" + "e" * 64
    )
    assert_rejected(request)


@pytest.mark.parametrize("version", [None, "unparseable-release", "9" * 5000 + ".0"])
def test_unknown_macos_deployment_version_needs_information(version):
    request = make_request("mlx-native")
    if version is None:
        request["hardware"]["system"]["os_version"] = unknown("missing_field")
    else:
        request["hardware"]["system"]["os_version"]["value"] = version
    assert_no_plan(build_plan(request, now=NOW), "needs_information")


@pytest.mark.parametrize("field", ["model_layout", "runtime_environment"])
def test_required_nullable_bundle_fields_cannot_be_omitted(field):
    request = make_request()
    del request["catalog"][field]
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)


def test_wheel_dependency_metadata_cannot_be_omitted():
    request = make_request("mlx-native")
    del request["catalog"]["artifacts"][0]["requires"]
    with pytest.raises(PlanError):
        build_plan(request, now=NOW)


@pytest.mark.parametrize("profile", PROFILES)
def test_runtime_environment_kind_cannot_be_used_for_another_profile(profile):
    request = make_request(profile)
    other = "mlx-native" if profile in GGUF_PROFILES else "cpu-native"
    request["catalog"]["runtime_environment"] = make_request(other)["catalog"]["runtime_environment"]
    assert_rejected(request)


def test_prebuilt_system_requirements_are_bound_to_review_not_installed():
    request = make_request()
    original = build_plan(request, now=NOW)
    request["catalog"]["runtime_environment"]["system_requirements"] = ["Synthetic libexample.so.1"]
    result = build_plan(request, now=NOW)
    assert result["status"] == "planned"
    assert result["digest"] != original["digest"]
    assert result["plan"]["operations"] == original["plan"]["operations"]
    with pytest.raises(PlanError):
        verify_plan(result, original["digest"], now=NOW)


@pytest.mark.parametrize("profile", PROFILES)
def test_same_target_alternative_does_not_require_another_artifact_catalog(profile):
    request = make_request(profile)
    alternative = deepcopy(request["recommendation_response"]["selected"])
    alternative["candidate_id"] = "same-target-alternative"
    request["recommendation_request"]["candidate_ids"].append(alternative["candidate_id"])
    request["recommendation_response"]["alternatives"] = [alternative]
    result = build_plan(request, now=NOW)
    assert result["status"] == "planned"
    verify_plan(result, result["digest"], now=NOW)


@pytest.mark.parametrize("runner,backend,code", [
    ("cuda-worker", "pytorch", "runner_device_mismatch"),
    ("metal-native", "llama.cpp", "runner_device_mismatch"),
    ("cpu-native", "pytorch", "profile_backend_mismatch"),
])
def test_alternative_cannot_escape_the_single_request_target(runner, backend, code):
    request = make_request()
    alternative = deepcopy(request["recommendation_response"]["selected"])
    alternative.update(candidate_id="other-target", runner=runner, backend=backend)
    request["recommendation_request"]["candidate_ids"].append(alternative["candidate_id"])
    request["recommendation_response"]["alternatives"] = [alternative]
    validate(request["recommendation_request"], "recommendation_request")
    validate(request["recommendation_response"], "recommendation_response")
    result = build_plan(request, now=NOW)
    assert_no_plan(result, "blocked")
    assert any(issue["code"] == code and issue["field"].startswith(
        "/recommendation_response/alternatives/0/") for issue in result["issues"])


@pytest.mark.parametrize("change,code", [
    (lambda request: request["recommendation_response"]["selected"].update(backend="mlx"),
     "profile_backend_mismatch"),
    (lambda request: request["hardware"]["gpu_inventory"]["devices"][0]["vendor"].update(value="nvidia"),
     "profile_vendor_mismatch"),
    (lambda request: request["hardware"]["runtimes"][0].update(backend="cpu"), "runtime_backend_mismatch"),
])
def test_metal_native_requires_llama_cpp_on_an_apple_gpu(change, code):
    request = make_request("metal-native")
    assert build_plan(request, now=NOW)["status"] == "planned"
    change(request)
    try:
        result = build_plan(request, now=NOW)
    except PlanError:
        return
    assert_no_plan(result)
    assert any(issue["code"] == code for issue in result["issues"])


def test_metal_native_plan_requires_the_full_gpu_offload_recheck():
    plan = build_plan(make_request("metal-native"), now=NOW)["plan"]
    assert plan["profile"] == "metal-native"
    assert any("Metal device" in item and "never a CPU fallback" in item for item in plan["prerequisites"])
