"""Adapter + real REC-08 selector per runtime target (no database). Evidence and reports are test inputs."""
from datetime import date
import json

import pytest
from starlette.exceptions import HTTPException

from contract import ROOT
import gpu_reports
from gpu_reports import GIB
import recommendation_adapter as adapter
from runtime_profiles import select_runtimes

REC = ROOT.parent / "recommendation"
pytestmark = pytest.mark.skipif(not (REC / "rec08_selector.py").is_file(),
                                reason="REC-08 sources are outside the backend-only build context")
SOURCE = "https://example.com/test-only/evidence"
PLATFORM_ROWS = {"cpu-apple": "cpu-apple-inference", "apple-metal": "apple-metal-llamacpp-inference",
                 "cpu-linux": "cpu-linux-inference", "nvidia-linux": "nvidia-linux-inference",
                 "cpu-wsl": "cpu-wsl-inference", "nvidia-wsl": "nvidia-wsl-inference",
                 "cpu-linux-aarch64": "cpu-linux-aarch64-inference", "nvidia-spark": "nvidia-spark-inference"}


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def model(name, model_format="gguf", quantization="Q4_K_M"):
    return {"model_id": name, "revision": "a" * 40, "checksum": "sha256:" + "b" * 64, "license": "MIT",
            "quantization": quantization, "format": model_format}


# GGUF files for llama.cpp targets and one MLX snapshot for the MLX target.
MODELS = [model("small-model"), model("large-model"), model("small-mlx", "mlx", "4bit")]


def option(name, platform_id, report, backend="cpu", memory=2 * GIB):
    from rec06_contract import load_catalog

    platforms = load_catalog(REC / "contracts/rec06/catalog.json")
    row_id = "apple-metal-inference" if backend == "mlx" else PLATFORM_ROWS[platform_id]
    row = next(r for r in platforms.rows if r.id == row_id)
    runtime = next(e["runtime"] for e in select_runtimes(report) if e["runtime"]["backend"] == backend)
    value = {"model_id": name, "model_revision": "a" * 40, "model_checksum": "sha256:" + "b" * 64,
             "runtime_checksum": runtime["checksum"], "platform_id": platform_id, "context_tokens": 4096,
             "max_context_tokens": 8192, "batch_size": 512, "memory_bytes": memory, "memory_confidence": "low",
             "memory_reference": SOURCE, "support_reference": SOURCE, "collected": "2020-01-01",
             "expires": "2099-12-31", "platform_conditions": {c: [SOURCE] for c in row.conditions}}
    return value | ({"backend": backend} if backend != "cpu" else {})


def run(selector, tmp_path, report, options, *, priority="memory"):
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": GIB,
                                  "options": options}), encoding="utf-8")
    request = {"report_id": report["report_id"], "workload": "inference", "priority": priority,
               "min_context_tokens": 1024}
    return adapter.select(selector, request=request, report=report, models=MODELS, runtimes=select_runtimes(report),
                          catalog_revision="c" * 40, algorithm_revision=selector.ALGORITHM_REVISION,
                          evidence_as_of=date(2026, 11, 14), inputs_path=str(inputs))


def ranked(decision):
    return [(c["model_id"], c["runner"]) for c in (decision["selected"], *decision["alternatives"])]


def targets(decision):
    return [(t["runtime_id"], t["status"], t.get("reason")) for t in decision["rec08"]["targets"]]


@pytest.mark.parametrize("changes,reason", [
    ({"runtime_checksum": "sha256:" + "f" * 64}, "runtime_checksum_evidence"),
    ({"model_checksum": "sha256:" + "f" * 64}, "model_revision_checksum_evidence"),
    ({"expires": "2020-01-01"}, "current_support_evidence"),
])
def test_input_rejection_names_the_actual_candidate_constraint(selector, tmp_path, changes, reason):
    report = gpu_reports.apple()
    value = option("small-model", "cpu-apple", report) | changes
    decision = run(selector, tmp_path, report, [value])
    assert decision["status"] == "needs_information"
    assert decision["missing_fields"] == [reason]
    cpu = next(target for target in decision["rec08"]["targets"] if target["backend"] == "cpu")
    assert cpu["input_rejections"][0]["reasons"] == [reason]


def test_unknown_condition_key_is_a_configuration_error(selector, tmp_path):
    report = gpu_reports.apple()
    value = option("small-model", "cpu-apple", report)
    value["platform_conditions"]["misspelled condition"] = [SOURCE]
    with pytest.raises(HTTPException) as error:
        run(selector, tmp_path, report, [value])
    assert error.value.status_code == 503


def test_unused_backend_option_does_not_break_the_supported_cpu_target(selector, tmp_path):
    report = gpu_reports.apple()
    value = option("small-model", "cpu-apple", report)
    unused = value | {"backend": "vulkan", "platform_conditions": {}}
    decision = run(selector, tmp_path, report, [value, unused])
    assert ranked(decision) == [("small-model", "cpu-native")]


def test_apple_metal_candidates_come_first(selector, tmp_path):
    report = gpu_reports.apple()
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-apple", report), option("large-model", "cpu-apple", report, memory=8 * GIB),
        option("small-model", "apple-metal", report, "metal"),
        option("large-model", "apple-metal", report, "metal", memory=8 * GIB)])
    assert decision["status"] == "ready"
    assert ranked(decision) == [("small-model", "metal-native"), ("large-model", "metal-native"),
                                ("small-model", "cpu-native"), ("large-model", "cpu-native")]
    mlx, metal, cpu = decision["rec08"]["targets"]
    # No MLX evidence: the MLX target is skipped with a reason and never blocks Metal or CPU.
    assert (mlx["runtime_id"], mlx["status"], mlx["reason"]) == (
        "mlx-lm-0-32-2-macos-aarch64", "skipped", "no_option_evidence")
    assert (metal["runtime_id"], metal["status"], metal["device_id"]) == (
        "llama-cpp-b12110-metal-macos-aarch64", "selected", "gpu-0")
    # Shared unified memory: the GPU budget is the shared pool minus the reservation, counted once.
    assert metal["memory_pool_id"] == cpu["memory_pool_id"] == "environment-ram"
    assert metal["trace"]["budget_bytes"] == cpu["trace"]["budget_bytes"] == 63 * GIB
    target = metal["catalog"]["target"]
    assert (target["runtime_backend"], target["gpu_vendor"], target["device_kind"], target["execution_context"]) == (
        "metal", "apple", "soc", "native_host")
    assert metal["request"]["addressable_memory_limit_bytes"] == 64 * GIB
    assert metal["addressable_limit_source"] == "memory_pool"
    assert cpu["request"]["addressable_memory_limit_bytes"] is None


def test_apple_mlx_candidates_come_before_metal_and_cpu(selector, tmp_path):
    report = gpu_reports.apple()
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-apple", report), option("small-model", "apple-metal", report, "metal"),
        option("small-mlx", "apple-metal", report, "mlx")])
    assert decision["status"] == "ready"
    assert ranked(decision) == [("small-mlx", "mlx-native"), ("small-model", "metal-native"),
                                ("small-model", "cpu-native")]
    assert [(c["backend"], c["backend_version"], c["quantization"]) for c in
            (decision["selected"], *decision["alternatives"])] == [
        ("mlx", "0.32.2", "4bit"), ("llama.cpp", "b12110", "Q4_K_M"), ("llama.cpp", "b12110", "Q4_K_M")]
    mlx, metal, cpu = decision["rec08"]["targets"]
    assert (mlx["runtime_id"], mlx["backend"], mlx["status"], mlx["device_id"]) == (
        "mlx-lm-0-32-2-macos-aarch64", "mlx", "selected", "gpu-0")
    # MLX runs on the Apple GPU through Metal: REC-06 apple-metal, REC-07 runner mlx-native.
    target = mlx["catalog"]["target"]
    assert (target["runtime_backend"], target["gpu_vendor"], target["device_kind"]) == ("metal", "apple", "soc")
    candidate, = mlx["catalog"]["candidates"]
    assert (candidate["runner"], candidate["accelerator"], candidate["backend"], candidate["platform_id"]) == (
        "mlx-native", "metal", "mlx", "apple-metal")
    assert mlx["memory_pool_id"] == metal["memory_pool_id"] == cpu["memory_pool_id"] == "environment-ram"


def test_runtime_targets_only_consider_their_own_model_format(selector, tmp_path):
    report = gpu_reports.apple()
    # A GGUF file offered to MLX and an MLX snapshot offered to llama.cpp Metal/CPU are never candidates.
    decision = run(selector, tmp_path, report, [
        option("small-model", "apple-metal", report, "mlx"), option("small-mlx", "apple-metal", report, "metal"),
        option("small-mlx", "cpu-apple", report), option("small-model", "cpu-apple", report)])
    assert ranked(decision) == [("small-model", "cpu-native")]
    assert targets(decision)[:2] == [("mlx-lm-0-32-2-macos-aarch64", "skipped", "no_option_evidence"),
                                     ("llama-cpp-b12110-metal-macos-aarch64", "skipped", "no_option_evidence")]


def test_mlx_needs_the_apple_gpu(selector, tmp_path):
    report = gpu_reports.build(os_name="macos", architecture="aarch64", context=None, cpu_model="Apple M5 Max",
                               ram=(128 * GIB, 64 * GIB))
    assert [entry["runtime"]["backend"] for entry in select_runtimes(report)] == ["cpu"]
    decision = run(selector, tmp_path, report, [option("small-model", "cpu-apple", report)])
    assert ranked(decision) == [("small-model", "cpu-native")]


def test_speed_priority_ranks_by_measured_tokens_per_second_within_one_group(selector, tmp_path):
    report = gpu_reports.build(os_name="macos", architecture="aarch64", context=None, cpu_model="Apple M5 Max",
                               ram=(128 * GIB, 64 * GIB))

    def measured(name, rank, tps, group="hw05:m5:cpu:prompt-x:128tok"):
        value = option(name, "cpu-apple", report) | {"speed_rank": rank}
        return value | ({"speed": {"tokens_per_second": tps, "comparison_group": group, "reference": SOURCE}}
                        if tps else {})

    # The policy rank says small first; the measurements say the large model generated faster.
    decision = run(selector, tmp_path, report, [measured("small-model", 1, 10.0), measured("large-model", 2, 20.0)],
                   priority="speed")
    assert ranked(decision) == [("large-model", "cpu-native"), ("small-model", "cpu-native")]
    assert decision["rec08"]["targets"][0]["trace"]["ranking_policy"] == "measured_speed"
    # A missing measurement or a second comparison group: the whole target falls back to the policy rank.
    for options in ([measured("small-model", 1, 10.0), measured("large-model", 2, None)],
                    [measured("small-model", 1, 10.0), measured("large-model", 2, 20.0, "hw05:other:cpu:x")]):
        decision = run(selector, tmp_path, report, options, priority="speed")
        assert ranked(decision) == [("small-model", "cpu-native"), ("large-model", "cpu-native")]
        assert decision["rec08"]["targets"][0]["trace"]["ranking_policy"] == "speed"


def test_quality_priority_ranks_by_measured_accuracy_within_one_group(selector, tmp_path):
    report = gpu_reports.build(os_name="macos", architecture="aarch64", context=None, cpu_model="Apple M5 Max",
                               ram=(128 * GIB, 64 * GIB))

    def measured(name, rank, score, group="eval:fixture-set-v1"):
        value = option(name, "cpu-apple", report) | {"quality_rank": rank}
        return value | ({"quality": {"score": score, "comparison_group": group, "reference": SOURCE}}
                        if score is not None else {})

    # The size rank says large first; the eval-set accuracy of the exact files says small scored higher.
    decision = run(selector, tmp_path, report, [measured("small-model", 2, 0.8), measured("large-model", 1, 0.6)],
                   priority="quality")
    assert ranked(decision) == [("small-model", "cpu-native"), ("large-model", "cpu-native")]
    target, = decision["rec08"]["targets"]
    assert target["trace"]["ranking_policy"] == "measured_quality"
    # The persisted catalog snapshot keeps each measurement for audit.
    assert sorted(c["quality"]["score"] for c in target["catalog"]["candidates"]) == [0.6, 0.8]
    assert "같은 평가 세트에서 실측한 정답률 순으로 정렬했습니다." in decision["selected"]["reasons"]
    # A missing measurement or a second eval group: the whole target falls back to the size rank.
    for options in ([measured("small-model", 2, 0.8), measured("large-model", 1, None)],
                    [measured("small-model", 2, 0.8), measured("large-model", 1, 0.6, "eval:other-set")]):
        decision = run(selector, tmp_path, report, options, priority="quality")
        assert ranked(decision) == [("large-model", "cpu-native"), ("small-model", "cpu-native")]
        assert decision["rec08"]["targets"][0]["trace"]["ranking_policy"] == "quality"
        assert "카탈로그 품질 정책 순위를 사용했습니다. 실측 품질 점수가 아닙니다." in decision["selected"]["reasons"]
    # Candidate ids do not depend on the measurement.
    plain = run(selector, tmp_path, report, [option("small-model", "cpu-apple", report) | {"quality_rank": 1}],
                priority="quality")
    scored = run(selector, tmp_path, report, [measured("small-model", 1, 0.8)], priority="quality")
    assert plain["selected"]["candidate_id"] == scored["selected"]["candidate_id"]


@pytest.mark.parametrize("score", [-0.1, 1.1])
def test_quality_score_outside_unit_interval_is_rejected(score):
    with pytest.raises(ValueError):
        adapter.InputQuality(score=score, comparison_group="eval:set-v1", reference=SOURCE)
    assert adapter.InputQuality(score=1.0, comparison_group="eval:set-v1", reference=SOURCE).score == 1.0


@pytest.mark.parametrize("driver,profile", [
    ("575.57.08", "llama-cpp-b12110-cuda12-linux-x86-64"), ("590.48.01", "llama-cpp-b12110-cuda13-linux-x86-64"),
    ("560.35.03", None),
])
def test_nvidia_dgpu_uses_the_highest_applicable_cuda_profile(selector, tmp_path, driver, profile):
    report = gpu_reports.nvidia_dgpu(driver)
    options = [option("small-model", "cpu-linux", report)]
    if profile is not None:
        options.append(option("small-model", "nvidia-linux", report, "cuda"))
    decision = run(selector, tmp_path, report, options)
    if profile is None:
        assert targets(decision) == [("llama-cpp-b12110-cpu-linux-x86-64", "selected", None)]
        assert ranked(decision) == [("small-model", "cpu-native")]
        return
    assert ranked(decision) == [("small-model", "cuda-worker"), ("small-model", "cpu-native")]
    gpu = decision["rec08"]["targets"][0]
    assert (gpu["runtime_id"], gpu["memory_pool_id"]) == (profile, "gpu-0-vram")
    assert gpu["catalog"]["target"]["device_kind"] == "discrete"
    assert gpu["trace"]["budget_bytes"] == 21 * GIB  # dedicated VRAM, not system RAM
    assert decision["rec08"]["targets"][1]["trace"]["budget_bytes"] == 31 * GIB


def test_wsl_nvidia_uses_the_wsl_cuda_platform(selector, tmp_path):
    report = gpu_reports.nvidia_dgpu("591.44", context="wsl")
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-wsl", report), option("small-model", "nvidia-wsl", report, "cuda"),
        option("large-model", "nvidia-linux", report, "cuda")])  # native-host evidence never applies to WSL
    assert ranked(decision) == [("small-model", "cuda-worker"), ("small-model", "cpu-native")]
    gpu = decision["rec08"]["targets"][0]
    assert gpu["runtime_id"] == "llama-cpp-b12110-cuda13-linux-x86-64"
    assert gpu["catalog"]["target"]["execution_context"] == "wsl"


def test_gb10_is_spark_cuda_on_aarch64(selector, tmp_path):
    report = gpu_reports.gb10()
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux-aarch64", report), option("small-model", "nvidia-spark", report, "cuda")])
    assert ranked(decision) == [("small-model", "cuda-worker"), ("small-model", "cpu-native")]
    gpu = decision["rec08"]["targets"][0]
    assert gpu["runtime_id"] == "llama-cpp-b12110-cuda13-linux-aarch64"
    assert gpu["catalog"]["target"]["verified_platform"] == "dgx-spark"
    assert gpu["memory_pool_id"] == "environment-ram" and gpu["trace"]["budget_bytes"] == 119 * GIB


def test_other_nvidia_aarch64_is_not_spark(selector, tmp_path):
    report = gpu_reports.gb10(model="NVIDIA Thor")
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux-aarch64", report), option("small-model", "nvidia-spark", report, "cuda")])
    assert targets(decision) == [("llama-cpp-b12110-cuda13-linux-aarch64", "skipped", "no_platform_profile"),
                                 ("llama-cpp-b12110-cpu-linux-aarch64", "selected", None)]
    assert ranked(decision) == [("small-model", "cpu-native")]


def test_amd_igpu_in_wsl_is_cpu_only(selector, tmp_path):
    report = gpu_reports.amd_igpu_wsl()
    decision = run(selector, tmp_path, report, [option("small-model", "cpu-wsl", report)])
    assert targets(decision) == [("llama-cpp-b12110-cpu-linux-x86-64", "selected", None)]
    assert ranked(decision) == [("small-model", "cpu-native")]


@pytest.mark.parametrize("report,reason", [
    (lambda: gpu_reports.nvidia_dgpu("590.48.01", with_pool=False), "gpu_memory_pool_unresolved"),
    (lambda: gpu_reports.nvidia_dgpu("590.48.01", vram_available=None), "gpu_available_bytes_unknown"),
])
def test_unmeasurable_gpu_is_skipped_and_cpu_still_recommended(selector, tmp_path, report, reason):
    report = report()
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux", report), option("small-model", "nvidia-linux", report, "cuda")])
    assert targets(decision) == [("llama-cpp-b12110-cuda13-linux-x86-64", "skipped", reason),
                                 ("llama-cpp-b12110-cpu-linux-x86-64", "selected", None)]
    assert ranked(decision) == [("small-model", "cpu-native")]


def test_gpu_without_evidence_or_room_falls_back_to_cpu(selector, tmp_path):
    report = gpu_reports.nvidia_dgpu("590.48.01", vram_available=4 * GIB)
    decision = run(selector, tmp_path, report, [option("small-model", "cpu-linux", report)])
    assert targets(decision)[0] == ("llama-cpp-b12110-cuda13-linux-x86-64", "skipped", "no_option_evidence")
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux", report),
        option("large-model", "nvidia-linux", report, "cuda", memory=8 * GIB)])
    gpu = decision["rec08"]["targets"][0]
    assert gpu["status"] == "selected" and gpu["response"]["status"] == "no_candidates"
    assert ranked(decision) == [("small-model", "cpu-native")]


def test_observed_device_limit_caps_the_gpu_budget(selector, tmp_path):
    report = gpu_reports.nvidia_dgpu("590.48.01", limit=5 * GIB)
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux", report), option("small-model", "nvidia-linux", report, "cuda")])
    gpu = decision["rec08"]["targets"][0]
    assert gpu["addressable_limit_source"] == "device" and gpu["trace"]["budget_bytes"] == 5 * GIB


def test_gpu_ready_wins_over_cpu_missing_evidence(selector, tmp_path):
    report = gpu_reports.apple()
    decision = run(selector, tmp_path, report, [option("small-model", "apple-metal", report, "metal")])
    assert ranked(decision) == [("small-model", "metal-native")]
    assert [t["status"] for t in decision["rec08"]["targets"]] == ["skipped", "selected", "needs_information"]
    decision = run(selector, tmp_path, report, [])
    assert decision["status"] == "needs_information"
    assert decision["missing_fields"] == ["exact_cpu_model_evidence"]


def test_unknown_cpu_pool_still_allows_gpu(selector, tmp_path):
    report = gpu_reports.nvidia_dgpu("590.48.01")
    report["memory"]["pools"][0]["available_bytes"] = gpu_reports.unknown("fastfetch-memory")
    decision = run(selector, tmp_path, report, [
        option("small-model", "cpu-linux", report), option("small-model", "nvidia-linux", report, "cuda")])
    assert ranked(decision) == [("small-model", "cuda-worker")]
    assert decision["rec08"]["targets"][1]["response"]["missing_fields"] == ["available_bytes"]


def test_global_gaps_and_bad_configuration(selector, tmp_path):
    report = gpu_reports.apple()
    request = {"report_id": report["report_id"], "workload": "inference", "priority": "memory",
               "min_context_tokens": 1024}
    common = dict(request=request, report=report, models=MODELS, runtimes=select_runtimes(report),
                  catalog_revision="c" * 40, algorithm_revision=selector.ALGORITHM_REVISION,
                  evidence_as_of=date(2026, 11, 14))
    missing = adapter.select(selector, **common, inputs_path=None)
    assert missing["missing_fields"] == ["memory_reservation_policy"]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 0,
                                  "options": [option("small-model", "cpu-apple", report) | {"backend": "rocm"}]}))
    with pytest.raises(HTTPException) as error:
        adapter.select(selector, **common, inputs_path=str(broken))
    assert error.value.status_code == 503
