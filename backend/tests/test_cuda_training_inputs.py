"""Generator contract tests; CUDA training documents are explicitly synthetic fixtures."""
import copy
import importlib.util
import json

import pytest

from contract import ROOT
import cuda_training_fixtures as fixtures
import gpu_reports
import recommendation_adapter as adapter

REPO = ROOT.parent
spec = importlib.util.spec_from_file_location("cuda_inputs_generator", REPO / "tools/build_rec08_cpu_inputs.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.fixture
def selector_path(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "recommendation"))


def tables():
    profiles = builder.load(REPO / "contracts/runtime-profiles.json")
    catalog = builder.load(REPO / "backend/examples/demo-models.json")
    rows = {row["id"]: row for row in builder.load(REPO / "recommendation/contracts/rec06/catalog.json")["rows"]}
    return profiles, catalog, rows


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_generator_accepts_actual_tool_shape_and_preserves_exact_configuration(tmp_path, selector_path, workload):
    measured = fixtures.measurement(gpu_reports.nvidia_dgpu("610.88", context="wsl"), fixtures.EXAMPLES["Dataset"], workload)
    path = tmp_path / "synthetic-measurement.json"
    path.write_text(json.dumps(measured))
    config = {"valid_days": 60, "cuda_training_measurements": [{"path": str(path), "reference": fixtures.SOURCE}]}
    [option] = builder.cuda_training_options(config, REPO, *tables())
    assert option["cuda_training_measurement"]["configuration"] == measured["configuration"]
    assert option["runtime_checksum"] == fixtures.runtime(gpu_reports.nvidia_dgpu("610.88"))["checksum"]
    assert option["runtime_bundle_checksum"] == measured["runtime"]["bundle_checksum"]
    assert option["backend"] == "cuda" and option["platform_id"] == "nvidia-wsl"
    assert option["training"]["workload"] == workload
    assert adapter.InputOption.model_validate_json(json.dumps(option)).training.iters == 120


def test_generator_rejects_changed_wheel_bundle_not_only_main_archive(tmp_path):
    measured = fixtures.measurement(gpu_reports.nvidia_dgpu("610.88"), fixtures.EXAMPLES["Dataset"])
    measured["runtime"]["bundle_checksum"] = "sha256:" + "0" * 64
    path = tmp_path / "synthetic-measurement.json"
    path.write_text(json.dumps(measured))
    with pytest.raises(ValueError, match="bundle"):
        builder.cuda_training_options({"valid_days": 60, "cuda_training_measurements": [
            {"path": str(path), "reference": fixtures.SOURCE}]}, REPO, *tables())


def test_rtx_source_is_device_buffers_not_rss_or_spark_and_never_training():
    profiles, catalog, _ = tables()
    config = {"cuda_inference_measurements": [{
        "path": "docs/evidence/hw05/rtx-cuda-retry.json",
        "detection": "docs/evidence/hw02/rtx-cuda-detection-summary.json",
        "provenance": "docs/evidence/hw05/rtx-cuda-provenance.json"}]}
    runs = list(builder.discrete_inference_runs(config, REPO, catalog, profiles, frozenset({"smollm3-3b-q4_k_m"})))
    assert len(runs) == 10  # Six source models x2 succeeded; retired SmolLM3 is excluded from this catalog.
    assert {run["device_scope"]["gpu_model"] for run in runs} == {"NVIDIA GeForce RTX 4080 SUPER"}
    assert {run["device_scope"]["execution_context"] for run in runs} == {"wsl"}
    assert {run["device_scope"]["driver_version"] for run in runs} == {"610.88"}
    first = runs[0]
    assert first["path"].endswith("rtx-cuda-retry.json") and first["backend"] == "cuda"
    assert builder.need_bytes(first, "discrete") == int(first["gpu_mib"] * builder.MIB) + builder.DISCRETE_OVERHEAD
    assert all("training" not in run for run in runs)
    platform = {"platform_id": "nvidia-wsl", "backend": "cuda", "memory": "discrete",
                "os": "linux", "architecture": "x86_64"}
    assert builder.platform_runs(runs, platform) == runs
    assert builder.platform_runs(runs, platform | {"platform_id": "nvidia-linux"}) == []
    assert builder.platform_runs(runs, platform | {"memory": "unified", "architecture": "aarch64"}) == []


def test_scoped_inference_input_cannot_be_promoted_to_training(selector_path):
    report = gpu_reports.nvidia_dgpu("610.88")
    option = fixtures.option(report, fixtures.EXAMPLES["Dataset"])
    scope = copy.deepcopy(option["cuda_training_measurement"]["platform"])
    del scope["compute_capability"]
    option["cuda_inference_device"] = scope
    with pytest.raises(ValueError, match="inference scope"):
        adapter.InputOption.model_validate_json(json.dumps(option))
