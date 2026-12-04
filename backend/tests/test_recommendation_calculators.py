"""Analytical diagnostics consume real adapter options without granting execution.

CUDA measurements in this file are synthetic admission fixtures, never actual GPU proof.
"""
from datetime import date
import json

import pytest

from catalog_seed import load_demo_models
from contract import ROOT
import cuda_training_fixtures as cuda
import gpu_reports
import recommendation_adapter as adapter
from runtime_profiles import select_runtimes

REC = ROOT.parent / "recommendation"
pytestmark = pytest.mark.skipif(not (REC / "rec08_selector.py").is_file(),
                                reason="recommendation package is outside backend-only build context")


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def run(selector, tmp_path, report, workload, options, dataset, reserved=2**30):
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1",
                                "reserved_bytes": reserved, "options": options}))
    request = {"report_id": report["report_id"], "workload": workload, "priority": "memory",
               "min_context_tokens": 512, "dataset": dataset,
               "dataset_revision": dataset["revision"]}
    return adapter.select(selector, request=request, report=report, models=load_demo_models(),
                          runtimes=select_runtimes(report, workload), catalog_revision="c" * 40,
                          algorithm_revision=selector.ALGORITHM_REVISION,
                          evidence_as_of=date.fromisoformat(options[0]["collected"]) if options else date(2026, 11, 16),
                          inputs_path=str(path))


def mlx_options(workload):
    data = json.loads((ROOT.parent / "config/rec08-cpu-inputs.demo.json").read_text())
    return [option for option in data["options"] if (option.get("training") or {}).get("workload") == workload
            and option.get("backend") == "mlx"]


def mlx_dataset(options):
    return {"dataset_id": "test-only-dataset", "revision": options[0]["training"]["dataset_revision"],
            "checksum": "sha256:" + "a" * 64}


def diagnostics(decision):
    return [(target, candidate_id, value) for target in decision["rec08"]["targets"]
            for candidate_id, value in target.get("trace", {}).get("calculators", {}).items()]


def test_measured_mlx_8bit_lora_survives_rec03_scope_mismatch(selector, tmp_path):
    options = mlx_options("lora")
    decision = run(selector, tmp_path, gpu_reports.apple(), "lora", options, mlx_dataset(options))
    assert decision["status"] == "ready"
    target, candidate_id, diagnostic = diagnostics(decision)[0]
    assert diagnostic["calculator"] == "rec03_lora_memory"
    assert diagnostic["result"]["status"] == "unsupported"
    assert diagnostic["applicability"] == "outside_calculator_scope"
    assert diagnostic["request"]["model"]["weight_dtype"] == "8bit"
    assert diagnostic["request"]["backend"]["version"] == "0.32.4"  # MLX, not mlx-lm
    assert diagnostic["request"]["backend"]["training_library_version"] == "0.32.2"
    assert diagnostic["request"]["training"]["optimizer"] == "adam"
    assert diagnostic["request"]["training"]["gradient_accumulation"] == 1
    candidate = next(item for item in target["catalog"]["candidates"] if item["candidate_id"] == candidate_id)
    assert candidate["memory"]["bytes"] == diagnostic["selection_memory_bytes"] == options[0]["memory_bytes"]
    assert diagnostic["effect"] == "diagnostic_only" and not diagnostic["execution_authorized"]
    assert diagnostic["result"]["execution_validation"] == "NOT_TESTED"
    assert diagnostic["request"]["profile"] is None


def test_qlora_uses_current_pins_without_fabricating_quantization_or_calibration(selector, tmp_path):
    options = mlx_options("qlora")
    dataset = mlx_dataset(options)
    decision = run(selector, tmp_path, gpu_reports.apple(), "qlora", options, dataset)
    assert decision["status"] == "ready"
    assert sum(d["selection_memory_basis"] == "measured" for _, _, d in diagnostics(decision)) == len(options)
    for target, candidate_id, diagnostic in diagnostics(decision):
        assert diagnostic["calculator"] == "rec04_qlora_memory"
        assert diagnostic["status"] == "needs_information"
        assert diagnostic["result"]["support"] == "unknown"
        assert diagnostic["result"]["components_bytes"]["packed_weights"] is None
        assert diagnostic["request"]["model"]["tensors"] is None
        assert diagnostic["request"]["training"]["targets"] is None
        assert diagnostic["request"]["allocation"] is None
        assert diagnostic["request"]["support_claims"] == []
        assert diagnostic["request"]["model"]["quantization"] == "mlx-affine"
        assert diagnostic["dataset"] == dataset
        assert diagnostic["runtime"]["checksum"] == options[0]["runtime_checksum"]
        assert diagnostic["result"]["execution_validation"] == "NOT_TESTED"
        candidate = next(item for item in target["catalog"]["candidates"] if item["candidate_id"] == candidate_id)
        assert candidate["memory"]["bytes"] == diagnostic["selection_memory_bytes"]
        assert diagnostic["request"]["hardware"]["host_pool"] is None  # no double-counted shared RAM


def test_training_fit_needs_current_evidence_and_available_memory(selector, tmp_path):
    options = mlx_options("lora")
    data = mlx_dataset(options)
    # Another Apple Silicon model cannot inherit the calibration model's measured label.
    report = gpu_reports.apple()
    report["cpu"]["model"]["value"] = report["gpu_inventory"]["devices"][0]["model"]["value"] = "Apple M4 Max"
    decision = run(selector, tmp_path, report, "lora", options, data)
    assert decision["status"] == "ready"
    target, = decision["rec08"]["targets"]
    assert target["evidence"] and all(row["memory_basis"] == "fitted" for row in target["evidence"].values())
    assert all(d["training_memory_fit"]["anchor_model_id"] == options[0]["model_id"]
               for _, _, d in diagnostics(decision))
    report["memory"]["pools"][0]["available_bytes"]["value"] = 2**30
    limited = run(selector, tmp_path, report, "lora", options, data)
    assert limited["status"] == "no_candidates" and limited["reasons"][0].startswith("insufficient_resources:")
    assert run(selector, tmp_path, gpu_reports.apple(), "lora", [], data)["status"] == "no_candidates"


def test_even_fits_cannot_lower_the_measured_training_budget(selector, tmp_path, monkeypatch):
    import rec04_qlora_memory

    original = rec04_qlora_memory.estimate

    def tiny_fit(request):
        result = original(request)
        return result.model_copy(update={"status": "fits", "recommendable": True,
            "pools": [rec04_qlora_memory.PoolEstimate(pool_id=request.hardware.target_pool.id,
                      required_bytes=1, budget_bytes=2**40, headroom_bytes=2**40 - 1)]})

    monkeypatch.setattr(rec04_qlora_memory, "estimate", tiny_fit)
    options = mlx_options("qlora")[:1]
    reserved = 2**30
    report = gpu_reports.apple(available=reserved + options[0]["memory_bytes"] - 1)
    decision = run(selector, tmp_path, report, "qlora", options, mlx_dataset(options), reserved)
    assert decision["status"] == "no_candidates"
    target, _, diagnostic = diagnostics(decision)[0]
    assert diagnostic["status"] == "fits"
    assert target["catalog"]["candidates"][0]["memory"]["bytes"] == options[0]["memory_bytes"]
    assert not diagnostic["execution_authorized"]


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_exact_cuda_measurement_retains_budget_and_full_configuration_trace(selector, tmp_path, workload):
    report = gpu_reports.nvidia_dgpu("610.88", context="wsl")
    dataset = cuda.EXAMPLES["Dataset"]
    option = cuda.option(report, dataset, workload)
    decision = run(selector, tmp_path, report, workload, [option], dataset)
    assert decision["status"] == "ready"
    target, _, diagnostic = diagnostics(decision)[0]
    assert diagnostic["selection_memory_bytes"] == option["memory_bytes"]
    assert diagnostic["selection_configuration"]["training"] == option["cuda_training_measurement"]["configuration"]["training"]
    assert diagnostic["request"]["training"]["optimizer"] == "adamw"
    assert diagnostic["request"]["hardware"]["target_pool"]["kind"] == "dedicated_vram"
    assert diagnostic["request"]["hardware"]["host_pool"]["id"] != target["memory_pool_id"]
    assert diagnostic["result"]["execution_validation"] == "NOT_TESTED"
    assert diagnostic["status"] == "needs_information"
    if workload == "qlora":
        assert diagnostic["request"]["model"]["quantization"] == "nf4"
        assert diagnostic["request"]["model"]["double_quantization"] is True
        assert diagnostic["request"]["environment"]["training_library_version"] == "0.21.2"
        assert diagnostic["request"]["environment"]["quantization_library_version"] == "0.50.2"


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_no_cuda_measurement_never_calls_calculator_or_creates_a_candidate(selector, tmp_path, monkeypatch, workload):
    import calculator_trace

    monkeypatch.setattr(calculator_trace, "evaluate_option", lambda **kwargs: pytest.fail("no measured run plan"))
    decision = run(selector, tmp_path, gpu_reports.nvidia_dgpu("610.88"), workload, [], cuda.EXAMPLES["Dataset"])
    assert decision["status"] == "no_candidates"
    assert not diagnostics(decision)
    target, = decision["rec08"]["targets"]
    assert target["reason"] == "training_not_measured"
    assert target["calculator_boundary"]["candidate_generation"] == "measured_training_options_only"


def test_current_inference_consumes_rec02_but_keeps_existing_selection(selector, tmp_path):
    from test_recommendation_adapter import option, run as inference_run

    report = gpu_reports.apple()
    decision = inference_run(selector, tmp_path, report, [
        option("small-model", "cpu-apple", report),
        option("small-model", "apple-metal", report, "metal"),
        option("small-mlx", "apple-metal", report, "mlx")])
    assert decision["status"] == "ready" and decision["selected"]["runner"] == "mlx-native"
    for target, candidate_id, diagnostic in diagnostics(decision):
        assert diagnostic["calculator"] == "rec02_memory"
        assert diagnostic["selection_memory_bytes"] == 2**31
        assert diagnostic["request"]["configuration"]["parallel_sequences"] == 1
        assert diagnostic["request"]["configuration"]["prompt_batch_tokens"] == 512
        assert diagnostic["request"]["configuration"]["key_cache_dtype"] is None
        if target["backend"] == "metal":
            assert diagnostic["status"] == "not_applicable" and diagnostic["result"] is None
            assert diagnostic["request"]["configuration"]["runner"] == "metal-native"
        else:
            assert diagnostic["status"] == "needs_information"
            assert diagnostic["result"]["estimated_total_bytes"] is None
            assert diagnostic["result"]["execution_validation"] == "NOT_TESTED"
        assert not diagnostic["execution_authorized"]
