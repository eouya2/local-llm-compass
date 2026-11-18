"""Unified-memory (DGX Spark GB10) CUDA training admission; synthetic fixtures, never a GPU run."""
import copy
from datetime import date
import importlib
import importlib.util
import json

import pytest
from pydantic import ValidationError

import cuda_training as cuda
import cuda_training_fixtures as fixtures
import gpu_reports
import recommendation_adapter as adapter
import runtime_profiles
from contract import ROOT

GIB = gpu_reports.GIB


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent / "recommendation"))
    return importlib.import_module("rec08_selector")


def dataset():
    return copy.deepcopy(fixtures.EXAMPLES["Dataset"])


def spark(available=120 * GIB, **changes):
    return gpu_reports.build(os_name="linux", architecture="aarch64", context="native_host",
                             cpu_model="Cortex-X925*10 + Cortex-A725*10", ram=(128 * GIB, available),
                             ram_kind="shared_system",
                             devices=[gpu_reports.gpu("nvidia", "NVIDIA GB10", "615.71.09", ["environment-ram"])],
                             **changes)


def measured(report=None, workload="qlora"):
    return fixtures.measurement(report or spark(), dataset(), workload)


def validate(value):
    return cuda.Measurement.model_validate_json(json.dumps(value))


def test_spark_report_selects_the_aarch64_profile_native_only():
    [selection] = runtime_profiles.select_runtimes(spark(), "lora")
    runtime = selection["runtime"]
    assert runtime["profile_id"] == cuda.PROFILE_AARCH64
    assert runtime["accelerator"]["execution_contexts"] == ["native_host"]
    report = spark()
    report["system"]["execution_context"] = gpu_reports.observed("wsl", "fastfetch-kernel")
    assert [item["runtime"]["name"] for item in runtime_profiles.select_runtimes(report, "lora")] == []


def test_unified_need_adds_reservation_and_process_rss_while_discrete_ignores_rss():
    value = validate(measured())
    metrics = value.training_metrics
    assert cuda.memory_need(value) == metrics.peak_memory_bytes + metrics.peak_rss_bytes
    assert cuda.platform_id(value) == "nvidia-spark"
    discrete = validate(fixtures.measurement(gpu_reports.nvidia_dgpu("610.88"), dataset()))
    assert discrete.platform.dedicated_vram_total_bytes == 24 * GIB
    # x86_64 discrete admission is unchanged: allocator reservation only, RSS stays host memory.
    assert cuda.memory_need(discrete) == discrete.training_metrics.peak_memory_bytes
    assert cuda.platform_id(discrete) == "nvidia-linux"


@pytest.mark.parametrize("rss_offset,accepted", [(0, True), (1, False)])
def test_unified_need_must_fit_the_observed_shared_pool_exactly(rss_offset, accepted):
    value = measured()
    total = value["platform"]["shared_memory_total_bytes"]
    value["training_metrics"]["peak_rss_bytes"] = total - value["training_metrics"]["peak_memory_bytes"] + rss_offset
    if accepted:
        assert cuda.memory_need(validate(value)) == total
    else:
        with pytest.raises(ValidationError):
            validate(value)


@pytest.mark.parametrize("change", [
    lambda value: value["training_metrics"].update(peak_rss_bytes=0),
    lambda value: value["training_metrics"].update(peak_memory_bytes=0),
    lambda value: value.update(memory_metric=cuda.DISCRETE_METRIC),
    lambda value: value["runtime"].update(profile_id=cuda.PROFILE_X86_64),
    lambda value: value["platform"].update(execution_context="wsl"),
    lambda value: value["platform"].update(architecture="x86_64"),
    lambda value: value["platform"].update(memory_pool_kind="dedicated_vram"),
    lambda value: value["platform"].update(device_kind="discrete"),
    lambda value: value["platform"].update(compute_capability="7.5"),
    lambda value: value["platform"].pop("shared_memory_total_bytes"),
])
def test_unified_measurement_cannot_borrow_the_discrete_contract(change):
    value = measured()
    change(value)
    with pytest.raises(ValidationError):
        validate(value)


@pytest.mark.parametrize("change", [
    lambda value: value["runtime"].update(profile_id=cuda.PROFILE_AARCH64),
    lambda value: value.update(memory_metric=cuda.UNIFIED_METRIC),
])
def test_discrete_measurement_cannot_claim_the_unified_profile_or_metric(change):
    value = fixtures.measurement(gpu_reports.nvidia_dgpu("610.88"), dataset())
    change(value)
    with pytest.raises(ValidationError):
        validate(value)


def test_unified_host_match_uses_observed_model_driver_arch_os_and_shared_pool():
    report = spark()
    platform = validate(measured(report)).platform
    # HW-01 reports neither device_kind nor a framebuffer for GB10; that is admissible.
    assert report["gpu_inventory"]["devices"][0]["device_kind"]["status"] == "unknown"
    assert cuda.matches_host(platform, report, {"device_id": "gpu-0"})


@pytest.mark.parametrize("change", [
    lambda report: report["gpu_inventory"]["devices"][0].update(device_kind=gpu_reports.observed("discrete", "gpu-probe")),
    lambda report: report["gpu_inventory"]["devices"][0]["driver_version"].update(value="615.71.10"),
    lambda report: report["gpu_inventory"]["devices"][0]["model"].update(value="NVIDIA GH200"),
    lambda report: report["cpu"]["model"].update(value="Neoverse-V2"),
    lambda report: report["memory"]["pools"][0]["total_bytes"].update(value=64 * GIB),
    lambda report: report["memory"]["pools"][0].update(
        available_bytes=gpu_reports.unknown("fastfetch-memory")),
    lambda report: report["memory"]["pools"][0].update(kind="system_ram"),
    lambda report: report["cpu"].update(memory_pool_ids=[]),
    lambda report: report["gpu_inventory"]["devices"][0].update(memory_pool_ids=[]),
])
def test_unified_measurement_is_not_reused_on_a_different_topology(change):
    report = spark()
    platform = validate(measured(report)).platform
    change(report)
    assert not cuda.matches_host(platform, report, {"device_id": "gpu-0"})


def test_unified_and_discrete_platforms_never_match_each_others_hosts():
    gb10, rtx = spark(), gpu_reports.nvidia_dgpu("610.88")
    assert not cuda.matches_host(validate(measured(gb10)).platform, rtx, {"device_id": "gpu-0"})
    discrete = validate(fixtures.measurement(rtx, dataset())).platform
    assert not cuda.matches_host(discrete, gb10, {"device_id": "gpu-0"})


@pytest.mark.parametrize("change", [
    lambda value: value.update(platform_id="nvidia-linux"),
    lambda value: value.update(memory_bytes=cuda.memory_budget(
        value["cuda_training_measurement"]["training_metrics"]["peak_memory_bytes"])),
])
def test_spark_option_binds_its_platform_row_and_combined_budget(selector, change):
    value = fixtures.option(spark(), dataset())
    assert value["platform_id"] == "nvidia-spark"
    adapter.InputOption.model_validate_json(json.dumps(value))
    change(value)
    with pytest.raises(ValidationError):
        adapter.InputOption.model_validate_json(json.dumps(value))


def decide(selector, tmp_path, report, workload):
    option = fixtures.option(report, dataset(), workload)
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30,
                                  "options": [option]}))
    request = {"report_id": report["report_id"], "workload": workload, "priority": "memory",
               "min_context_tokens": 512, "dataset": dataset(), "dataset_revision": dataset()["revision"]}
    return option, adapter.select(selector, request=request, report=report, models=[fixtures.record()],
        runtimes=runtime_profiles.select_runtimes(report, workload), catalog_revision="a" * 40,
        algorithm_revision=selector.ALGORITHM_REVISION,
        evidence_as_of=date.fromisoformat(report["created_at"][:10]), inputs_path=str(inputs))


@pytest.mark.parametrize("workload,precision", [("lora", "bf16"), ("qlora", "nf4")])
def test_measured_spark_option_is_selected_on_the_same_gb10(selector, tmp_path, workload, precision):
    _, decision = decide(selector, tmp_path, spark(), workload)
    assert decision["status"] == "ready", decision
    selected = decision["selected"]
    assert selected["backend"] == "pytorch" and selected["quantization"] == precision
    assert selected["runner"] == "cuda-worker"


def test_spark_budget_above_observed_available_memory_is_not_admitted(selector, tmp_path):
    option = fixtures.option(spark(), dataset(), "lora")
    # Available system memory minus the reserved policy cannot hold the combined budget.
    report = spark(available=option["memory_bytes"])
    _, decision = decide(selector, tmp_path, report, "lora")
    assert decision["status"] != "ready"
    assert any("insufficient_resources" in reason for reason in decision.get("reasons", [])), decision


def load_builder():
    spec = importlib.util.spec_from_file_location("cuda_inputs_generator", ROOT.parent / "tools/build_rec08_cpu_inputs.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return builder


def test_generator_turns_a_spark_tool_output_into_a_spark_option(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent / "recommendation"))
    builder = load_builder()
    value = measured(workload="lora")
    path = tmp_path / "spark-lora.json"
    path.write_text(json.dumps(value))
    rows = {row["id"]: row for row in builder.load(ROOT.parent / "recommendation/contracts/rec06/catalog.json")["rows"]}
    [option] = builder.cuda_training_options(
        {"valid_days": 60, "cuda_training_measurements": [{"path": str(path), "reference": fixtures.SOURCE}]},
        ROOT.parent, builder.load(ROOT.parent / "contracts/runtime-profiles.json"),
        builder.load(ROOT / "examples/demo-models.json"), rows)
    metrics = value["training_metrics"]
    assert option["platform_id"] == "nvidia-spark"
    assert option["memory_bytes"] == cuda.memory_budget(metrics["peak_memory_bytes"] + metrics["peak_rss_bytes"])
    assert set(option["platform_conditions"]) == set(rows["nvidia-spark-lora"]["conditions"])
