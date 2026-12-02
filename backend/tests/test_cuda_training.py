"""Synthetic contract/admission regressions, never real CUDA training evidence."""
import copy
from datetime import date
import importlib
import json

import pytest
from pydantic import ValidationError

import cuda_training as cuda
import cuda_training_fixtures as fixtures
import gpu_reports
import model_manifests
import models as m
import recommendation_adapter as adapter
import runtime_profiles
from contract import ROOT


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent / "recommendation"))
    return importlib.import_module("rec08_selector")


def dataset():
    return copy.deepcopy(fixtures.EXAMPLES["Dataset"])


def test_runtime_families_coexist_without_cuda_backend_collision():
    report = gpu_reports.nvidia_dgpu("610.88", context="wsl")
    inference = runtime_profiles.select_runtimes(report, "inference")
    training = runtime_profiles.select_runtimes(report, "qlora")
    assert [item["runtime"]["name"] for item in inference] == ["llama.cpp", "llama.cpp"]
    assert [item["runtime"]["name"] for item in training] == ["pytorch"]
    assert training[0]["device_id"] == inference[0]["device_id"]
    assert runtime_profiles.engine(training[0]["runtime"]) == ("pytorch", "safetensors-snapshot")
    assert runtime_profiles.select_runtimes(gpu_reports.nvidia_dgpu("580.65.05"), "lora") == []
    spark = runtime_profiles.select_runtimes(gpu_reports.gb10(), "qlora")
    assert [item["runtime"]["profile_id"] for item in spark] == [cuda.PROFILE_AARCH64]
    assert runtime_profiles.select_runtimes(gpu_reports.gb10(driver="580.65.05"), "lora") == []
    assert runtime_profiles.select_runtimes(gpu_reports.nvidia_dgpu("610.88", context="vm"), "lora") == []


def test_native_snapshot_is_not_an_mlx_conversion_and_is_checksum_bound():
    record = fixtures.record()
    lease = model_manifests.lease_model(record)
    assert lease["format"] == "safetensors-snapshot" and record["quantization"] == "bf16"
    assert record["architecture"]["parameters"] == 751632384
    assert lease["size_bytes"] == sum(item["size_bytes"] for item in lease["files"])
    entry = model_manifests.TORCH_MANIFESTS[(record["model_id"], record["revision"])]
    assert model_manifests.digest(entry) == lease["checksum"]
    assert model_manifests.files_for(record | {"format": "mlx"}) is None
    with pytest.raises(ValueError):
        model_manifests.lease_model(record | {"checksum": "sha256:" + "0" * 64})


def test_spark_sharded_manifests_bind_both_deployed_copies_and_catalog():
    source = (ROOT.parent / "contracts/torch-model-manifests.json").read_bytes()
    assert (ROOT / "vendor/torch-model-manifests/torch-model-manifests.json").read_bytes() == source
    assert (ROOT.parent / "agent/src/compass_agent/plan_contracts/torch-model-manifests.json").read_bytes() == source
    records = {row["model_id"]: row for row in json.loads((ROOT / "examples/demo-models.json").read_text())}
    for size, shard_count in (("1-7b", 2), ("4b", 3), ("8b", 5)):
        record = records[f"qwen3-{size}-cuda-training"]
        lease = model_manifests.lease_model(record)
        assert record["quantization"] == "bf16" and lease["format"] == "safetensors-snapshot"
        paths = {item["path"] for item in lease["files"]}
        assert paths == {"config.json", "tokenizer.json", "tokenizer_config.json", "generation_config.json",
                         "model.safetensors.index.json"} | {
            f"model-{i:05d}-of-{shard_count:05d}.safetensors" for i in range(1, shard_count + 1)}


@pytest.mark.parametrize("peak", [0, -1, True, None, 2**63 - 1, 2**63])
def test_cuda_vram_unknown_zero_and_overflow_fail_closed(peak):
    with pytest.raises(ValueError):
        cuda.memory_budget(peak)


def test_cuda_vram_headroom_is_integer_and_conservative():
    assert cuda.memory_budget(1) == 2 * cuda.ROUND_BYTES
    assert cuda.memory_budget(2**30) == 3 * cuda.ROUND_BYTES
    assert cuda.memory_budget(5 * 2**30) == 6 * 2**30


@pytest.mark.parametrize("change", [
    lambda value: value["configuration"].update(quantization="4bit"),
    lambda value: value["configuration"]["training"].update(iters=121),
    lambda value: value["configuration"].update(batch_size=1),
    lambda value: value["configuration"].update(model_revision="f" * 40),
    lambda value: value["platform"].update(compute_capability="7.5"),
    lambda value: value["platform"].update(device_kind="soc"),
    lambda value: value["platform"].update(driver_version="580.65.05"),
    lambda value: value["training_metrics"].update(peak_memory_bytes=0),
    lambda value: value.update(memory_metric="pytorch_cuda_max_memory_allocated"),
    lambda value: value.update(adapter_reload_verified=False),
    lambda value: value.update(artifacts=[]),
])
def test_measurement_configuration_and_production_reload_are_required(change):
    value = fixtures.measurement(gpu_reports.nvidia_dgpu("610.88"), dataset())
    change(value)
    with pytest.raises(ValidationError):
        cuda.Measurement.model_validate_json(json.dumps(value))


def test_bundle_identity_includes_every_wheel_installed_bytes_and_recipe():
    runtime = fixtures.runtime(gpu_reports.nvidia_dgpu("610.88"))
    original = cuda.runtime_bundle_checksum(runtime)
    for key, value in (("checksum", "sha256:" + "0" * 64), ("installed_bytes", runtime["installed_bytes"] + 1),
                       ("profile_id", cuda.PROFILE_AARCH64)):
        assert cuda.runtime_bundle_checksum(runtime | {key: value}) != original
    changed = copy.deepcopy(runtime)
    changed["extra_artifacts"][0]["checksum"] = "sha256:" + "f" * 64
    assert cuda.runtime_bundle_checksum(changed) != original


@pytest.mark.parametrize("workload,precision", [("lora", "bf16"), ("qlora", "nf4")])
def test_measured_cuda_option_selects_pytorch_not_mlx(selector, tmp_path, workload, precision):
    report = gpu_reports.nvidia_dgpu("610.88", context="wsl")
    option = fixtures.option(report, dataset(), workload)
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30,
                                 "options": [option]}))
    request = {"report_id": report["report_id"], "workload": workload, "priority": "memory",
               "min_context_tokens": 512, "dataset": dataset(), "dataset_revision": dataset()["revision"]}
    decision = adapter.select(selector, request=request, report=report, models=[fixtures.record()],
                              runtimes=runtime_profiles.select_runtimes(report, workload),
                              catalog_revision="a" * 40, algorithm_revision=selector.ALGORITHM_REVISION,
                              evidence_as_of=date.fromisoformat(report["created_at"][:10]), inputs_path=str(inputs))
    assert decision["status"] == "ready", decision
    assert decision["selected"]["backend"] == "pytorch" and decision["selected"]["quantization"] == precision
    assert decision["selected"]["runner"] == "cuda-worker"
    assert fixtures.record()["quantization"] == "bf16"


@pytest.mark.parametrize("change", [
    lambda request, report, runtime: request["dataset"].update(checksum="sha256:" + "0" * 64),
    lambda request, report, runtime: request["dataset"].update(dataset_id="different-dataset"),
    lambda request, report, runtime: report["gpu_inventory"]["devices"][0]["driver_version"].update(value="610.89"),
    lambda request, report, runtime: report["gpu_inventory"]["devices"][0]["model"].update(value="Different NVIDIA GPU"),
    lambda request, report, runtime: report["memory"]["pools"][1]["total_bytes"].update(value=16 * 2**30),
    lambda request, report, runtime: runtime["extra_artifacts"][0].update(checksum="sha256:" + "e" * 64),
])
def test_old_measurement_cannot_cross_dataset_device_driver_or_wheel(selector, change):
    report = gpu_reports.nvidia_dgpu("610.88")
    selected = fixtures.runtime(report)
    option = adapter.InputOption.model_validate_json(json.dumps(fixtures.option(report, dataset())))
    request = {"dataset": dataset(), "workload": "qlora"}
    change(request, report, selected)
    assert not adapter.cuda_measurement_matches(option, selected, request, fixtures.record(), report,
                                               {"device_id": "gpu-0"})


def test_inference_runtime_checksum_is_still_the_archive_compatibility_field():
    base = {"model_id": "m", "model_revision": "a" * 40, "model_checksum": "sha256:" + "b" * 64,
            "runtime_checksum": "sha256:" + "c" * 64, "platform_id": "cpu-linux", "context_tokens": 512,
            "max_context_tokens": 512, "batch_size": 512, "memory_bytes": 1024,
            "memory_confidence": "low", "memory_reference": fixtures.SOURCE, "support_reference": fixtures.SOURCE,
            "collected": "2020-01-01", "expires": "2099-12-31"}
    assert adapter.InputOption.model_validate_json(json.dumps(base)).runtime_bundle_checksum is None


@pytest.mark.parametrize("change", [
    lambda value: value.update(runtime_bundle_checksum=None),
    lambda value: value.update(cuda_training_measurement=None),
    lambda value: value.update(model_checksum="sha256:" + "0" * 64),
    lambda value: value.update(memory_bytes=1),
    lambda value: value["training"].update(iters=121),
    lambda value: value.update(cpu_model="Different CPU"),
])
def test_option_cannot_weaken_or_rewrite_measurement(selector, change):
    value = fixtures.option(gpu_reports.nvidia_dgpu("610.88"), dataset())
    change(value)
    with pytest.raises(ValidationError):
        adapter.InputOption.model_validate_json(json.dumps(value))


@pytest.mark.parametrize("changes", [
    {"name": "mlx-lm"}, {"backend": "mlx"}, {"version": "2.9.1"},
    {"profile_id": "pytorch-unapproved"}, {"entrypoint": "bin/python3"}, {"extra_artifacts": []},
])
def test_pytorch_lease_runtime_requires_the_exact_distributed_family(changes):
    runtime = fixtures.runtime(gpu_reports.nvidia_dgpu("610.88"))
    with pytest.raises(ValidationError):
        m.LeaseRuntime.model_validate(runtime | changes)


def test_native_wire_examples_are_pins_not_a_training_measurement():
    model = json.loads((ROOT / "examples/cuda-training-model.json").read_bytes())
    assert m.LeaseModel.model_validate(model).model_dump() == model
    assert model["checksum"] == fixtures.record()["checksum"]
    configs = json.loads((ROOT / "examples/cuda-training-configurations.json").read_bytes())
    assert [m.Configuration.model_validate(item).quantization for item in configs] == ["bf16", "nf4"]


@pytest.mark.parametrize("value", [True, None, "false"])
def test_local_measurement_never_claims_server_consent(value):
    measured = fixtures.measurement(gpu_reports.nvidia_dgpu("610.88"), dataset())
    measured["server_consent_verified"] = value
    with pytest.raises(ValidationError):
        cuda.Measurement.model_validate_json(json.dumps(measured))
