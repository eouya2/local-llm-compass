"""C8: catalog models nobody measured get options from the configured estimators (no database).

Runs the adapter and the real REC-08 selector on the committed demo inputs and catalog plus synthetic
discovered records (C6 `architecture`, `origin`, `hf`), as the recommendation API would pass them.
"""
from datetime import date
import json
import math

import pytest

from contract import ROOT
import gpu_reports
import recommendation_adapter as adapter
from runtime_profiles import select_runtimes

REC = ROOT.parent / "recommendation"
INPUTS = ROOT.parent / "config/rec08-cpu-inputs.demo.json"
pytestmark = pytest.mark.skipif(not (REC / "rec08_selector.py").is_file() or not INPUTS.is_file(),
                                reason="REC-08 sources and demo inputs are outside the backend-only build context")
CURATED = json.loads((ROOT / "examples/demo-models.json").read_text(encoding="utf-8"))
AS_OF = date(2026, 11, 15)


def discovered(model_id, model_format, quantization, size, family, parameters, shape, context, repo, digit):
    layers, kv_heads, head_dim = shape
    return {"model_id": model_id, "revision": digit * 40, "format": model_format, "quantization": quantization,
            "size_bytes": size, "license": "apache-2.0", "gated": False,
            "source": f"https://huggingface.co/{repo}", "checksum": "sha256:" + digit * 64,
            "access_conditions": None, "support_evidence": [], "origin": "discovered",
            "architecture": {"family": family, "parameters": parameters, "layers": layers, "kv_heads": kv_heads,
                             "head_dim": head_dim, "context_length": context,
                             "bits_per_weight": round(size * 8 / parameters, 4)},
            "hf": {"repo": repo, "url": f"https://huggingface.co/{repo}", "downloads": 1, "likes": 1,
                   "fetched_at": "2026-11-15T00:00:00Z"}}


QWEN = discovered("hf-unsloth-qwen3-1-7b-gguf-qwen3-1-7b-q8-0", "gguf", "Q8_0", 2_165_000_000, "qwen3",
                  2_031_739_904, (28, 8, 128), 40960, "unsloth/Qwen3-1.7B-GGUF", "1")
GEMMA = discovered("hf-ggml-org-gemma-3-4b-it-gguf-gemma-3-4b-it-q4-k-m", "gguf", "Q4_K_M", 2_489_757_856,
                   "gemma3", 3_880_263_168, (34, 4, 256), 131072, "ggml-org/gemma-3-4b-it-GGUF", "2")
LLAMA_MLX = discovered("hf-mlx-community-llama-3-2-3b-instruct-4bit", "mlx", "4bit", 1_807_000_000, "llama",
                       3_212_749_824, (28, 8, 128), 131072, "mlx-community/Llama-3.2-3B-Instruct-4bit", "3")
DISCOVERED = [QWEN, GEMMA, LLAMA_MLX]


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def run(selector, report, priority, models=CURATED + DISCOVERED, inputs=INPUTS, **request_updates):
    request = {"report_id": report["report_id"], "workload": "inference", "priority": priority,
               "min_context_tokens": 2048} | request_updates
    return adapter.select(selector, request=request, report=report, models=models, runtimes=select_runtimes(report),
                          catalog_revision="c" * 40, algorithm_revision=selector.ALGORITHM_REVISION,
                          evidence_as_of=AS_OF, inputs_path=str(inputs))


def candidates(decision):
    """(choice, persisted catalog candidate, evidence) per ranked candidate, best first."""
    catalog = {c["candidate_id"]: c for t in decision["rec08"]["targets"]
               for c in (t.get("catalog") or {}).get("candidates", [])}
    sources = {k: v for t in decision["rec08"]["targets"] for k, v in (t.get("evidence") or {}).items()}
    return [(c, catalog[c["candidate_id"]], sources[c["candidate_id"]])
            for c in (decision["selected"], *decision["alternatives"])]


def measured_options():
    return {(o["model_id"], o["platform_id"], o.get("backend", "cpu"), o["context_tokens"]): o
            for o in json.loads(INPUTS.read_text(encoding="utf-8"))["options"]}


@pytest.mark.parametrize(("report", "runners"), [
    (gpu_reports.apple, {"mlx-native", "metal-native", "cpu-native"}),
    (gpu_reports.gb10, {"cuda-worker", "cpu-native"}),
    (gpu_reports.amd_igpu_wsl, {"cpu-native"}),
])
def test_discovered_models_get_estimated_candidates_and_measured_ones_keep_their_values(selector, report, runners):
    decision = run(selector, report(), "speed")
    assert decision["status"] == "ready"
    rows = candidates(decision)
    assert {choice["runner"] for choice, _, _ in rows} == runners
    options = measured_options()
    backends = {"mlx-native": "mlx", "metal-native": "metal", "cuda-worker": "cuda", "cpu-native": "cpu"}
    for choice, item, evidence in rows:
        if choice["model_id"] in {QWEN["model_id"], GEMMA["model_id"], LLAMA_MLX["model_id"]}:
            assert evidence == {"memory": "estimated", "memory_basis": "fitted", "speed": "estimated",
                                "quality": "estimated"}
            assert choice["confidence"] == "low" and item["memory"]["estimated"]
            assert item["speed"]["estimated"] and item["quality"]["estimated"]
            assert any("추정식의 추정값" in reason for reason in choice["reasons"])
            # Same comparison group as the measured candidates of the target: one ranking.
            continue
        key = (choice["model_id"], item["platform_id"], backends[choice["runner"]], choice["context_tokens"])
        option = options.get(key)
        if option is None:
            assert evidence == {"memory": "estimated", "memory_basis": "fitted", "speed": "estimated",
                                "quality": "estimated"}
            assert choice["confidence"] == "low" and item["memory"]["estimated"]
            continue
        basis = option["memory_basis"]
        # Only a direct measurement at this context on this machine class reads as measured.
        assert evidence == {"memory": "measured" if basis == "measured" else "estimated", "memory_basis": basis,
                            "speed": "measured", "quality": "measured"}
        assert item["memory"]["basis"] == basis and item["memory"]["estimated"] == (basis != "measured")
        memory_reasons = [reason for reason in choice["reasons"] if "추정값입니다." in reason and "메모리" in reason]
        assert memory_reasons == ([] if basis == "measured" else [selector.BASIS_REASONS[basis]])
        assert (choice["estimated_memory_bytes"], item["speed"]["tokens_per_second"], item["quality"]["score"]) == (
            option["memory_bytes"], option["speed"]["tokens_per_second"], option["quality"]["score"])
    for target in decision["rec08"]["targets"]:
        groups = {c["speed"]["comparison_group"] for c in target["catalog"]["candidates"] if c["speed"]}
        assert len(groups) == 1 and target["trace"]["ranking_policy"] == "measured_speed"
    # A discovered model gets options on every applicable runtime of its format, at every context up to the
    # option limit (the persisted catalog; the ranking then drops what exceeds the memory budget).
    offered = {(c["runner"], c["model"]["model_id"], c["context_tokens"])
               for t in decision["rec08"]["targets"] for c in t["catalog"]["candidates"]}
    gguf_runners = runners - {"mlx-native"}
    assert {(runner, model_id, context) for runner in gguf_runners for model_id in (QWEN["model_id"], GEMMA["model_id"])
            for context in (2048, 8192, 16384, 32768)} <= offered
    assert {runner for runner, model_id, _ in offered if model_id == LLAMA_MLX["model_id"]} == (
        {"mlx-native"} if "mlx-native" in runners else set())


def test_estimates_follow_the_published_fits(selector):
    fits = json.loads(INPUTS.read_text(encoding="utf-8"))["estimators"]
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "quality")
    choice, item, evidence = next(row for row in candidates(decision)
                                  if row[0]["model_id"] == GEMMA["model_id"] and row[0]["context_tokens"] == 8192)
    memory, speed, quality = fits["memory"]["cpu-wsl/cpu"], fits["speed"]["cpu-wsl/cpu"], fits["quality"]
    kv = 2 * 34 * 4 * 256 * 2
    need = memory["weights_factor"] * GEMMA["size_bytes"] + memory["overhead_bytes"] + memory["kv_factor"] * kv * 8192
    half = memory["round_bytes"]
    assert choice["estimated_memory_bytes"] == -(-int(need * memory["margin"]) // half) * half
    assert item["speed"] == {"tokens_per_second": round(speed["bytes_per_second"] / GEMMA["size_bytes"], 2),
                             "comparison_group": speed["comparison_group"], "reference": speed["reference"],
                             "estimated": True}

    assert item["quality"]["score"] == round(
        quality["intercept"] + quality["per_log_parameter"] * math.log(GEMMA["architecture"]["parameters"]), 4)
    assert item["quality"]["comparison_group"] == quality["comparison_group"]
    # Native 131072 tokens, offered up to the option limit; the HF page joins the platform evidence.
    assert item["model"]["max_context_tokens"] == 32768
    assert all(GEMMA["hf"]["url"] in references for references in item["platform_conditions"].values())
    assert decision["rec08"]["targets"][-1]["trace"]["ranking_policy"] == "measured_quality"
    assert any("실측·추정 정답률 순" in reason for reason in choice["reasons"])
    assert any("크기별 추세로 계산한 추정값" in reason for reason in choice["reasons"])
    assert evidence == {"memory": "estimated", "memory_basis": "fitted", "speed": "estimated", "quality": "estimated"}


def test_no_speed_estimate_where_the_platform_has_no_measured_speed(selector):
    decision = run(selector, gpu_reports.nvidia_dgpu("580.95.05"), "speed")
    cuda = [row for row in candidates(decision) if row[0]["runner"] == "cuda-worker"]
    assert {row[0]["model_id"] for row in cuda} >= {QWEN["model_id"], GEMMA["model_id"], "qwen3-8b"}
    for choice, item, evidence in cuda:
        assert evidence["speed"] is None and item["speed"] is None and item["speed_rank"] is not None
    assert decision["rec08"]["targets"][0]["trace"]["ranking_policy"] == "speed"
    # Policy ranks span measured and estimated models by file size, as the generator assigns them.
    ranks = {item["model"]["model_id"]: item["quality_rank"] for _, item, _ in cuda}
    assert ranks["qwen3-14b"] == 1 and ranks[GEMMA["model_id"]] < ranks[QWEN["model_id"]] < ranks["qwen3-1-7b"]


def test_measured_options_win_and_records_without_architecture_or_inputs_estimators_get_none(selector, tmp_path):
    # Measured configurations win individually; missing contexts still receive estimates.
    curated = [record | {"architecture": QWEN["architecture"]} if record["model_id"] == "qwen3-1-7b" else record
               for record in CURATED]
    plain = {key: value for key, value in GEMMA.items() if key != "architecture"}
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "speed", models=curated + [plain])
    rows = candidates(decision)
    known = measured_options()
    for choice, item, evidence in rows:
        if choice["model_id"] == "qwen3-1-7b":
            key = (choice["model_id"], item["platform_id"], "cpu", choice["context_tokens"])
            assert (evidence["memory_basis"] == "fitted") == (key not in known)
    assert GEMMA["model_id"] not in {choice["model_id"] for choice, _, _ in rows}
    inputs = json.loads(INPUTS.read_text(encoding="utf-8"))
    del inputs["estimators"]
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "speed", inputs=path)
    assert all(evidence["memory_basis"] != "fitted" for _, _, evidence in candidates(decision))
    # A record the option contract rejects (here: a non-https source) is left out, not a 503.
    broken = GEMMA | {"hf": None, "source": "ftp://example.invalid/model.gguf"}
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "speed", models=CURATED + [broken])
    assert decision["status"] == "ready" and GEMMA["model_id"] not in {c["model_id"] for c, _, _ in candidates(decision)}


def test_estimate_record_previews_one_record_on_a_host(monkeypatch, selector):
    monkeypatch.setenv("REC08_CPU_INPUTS", str(INPUTS))
    apple = adapter.estimate_record(QWEN, gpu_reports.apple(), 8192)
    assert (apple["platform_id"], apple["backend"], apple["context_length"]) == ("apple-metal", "metal", 8192)
    assert apple["memory_bytes"] > QWEN["size_bytes"] and apple["generation_tokens_per_second"] > 0
    assert 0 < apple["quality_score"] < 1
    wsl = adapter.estimate_record(GEMMA, gpu_reports.amd_igpu_wsl(), 65536)
    assert (wsl["platform_id"], wsl["backend"], wsl["context_length"]) == ("cpu-wsl", "cpu", 32768)
    # The preview equals what a recommendation synthesizes for that platform and context (persisted catalog:
    # 32768 tokens exceed this host's budget, so the candidate is not ranked).
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "speed")
    item = next(c for t in decision["rec08"]["targets"] for c in t["catalog"]["candidates"]
                if c["model"]["model_id"] == GEMMA["model_id"] and c["context_tokens"] == 32768)
    assert (wsl["memory_bytes"], wsl["generation_tokens_per_second"], wsl["quality_score"]) == (
        item["memory"]["bytes"], item["speed"]["tokens_per_second"], item["quality"]["score"])
    assert adapter.estimate_record(LLAMA_MLX, gpu_reports.apple(), 8192)["backend"] == "mlx"
    assert adapter.estimate_record(LLAMA_MLX, gpu_reports.gb10(), 8192) is None  # no MLX runtime there
    assert adapter.estimate_record(GEMMA | {"architecture": None}, gpu_reports.apple(), 8192) is None
    # Dense performance fits do not become MoE speed/quality claims, even with known active parameters.
    moe = QWEN | {"architecture": QWEN["architecture"] | {
        "is_moe": True, "active_parameters": QWEN["architecture"]["parameters"] // 10}}
    sparse = adapter.estimate_record(moe, gpu_reports.apple(), 8192)
    assert sparse["memory_bytes"] == apple["memory_bytes"]
    assert sparse["generation_tokens_per_second"] is None and sparse["quality_score"] is None
    monkeypatch.delenv("REC08_CPU_INPUTS")
    assert adapter.estimate_record(QWEN, gpu_reports.apple(), 8192) is None


def test_calibration_templates_do_not_require_measured_models_or_performance_ids(selector):
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "quality", models=[QWEN],
                   performance_model_ids=[])
    assert decision["status"] == "ready"
    assert {choice["model_id"] for choice, _, _ in candidates(decision)} == {QWEN["model_id"]}
    assert all(source["memory_basis"] == "fitted" for _, _, source in candidates(decision))


@pytest.mark.parametrize("invalid", [
    {"expires": "2026-11-14"},
    {"collected": "2030-01-01", "expires": "2031-01-01"},
    {"runtime_checksum": "sha256:" + "f" * 64},
    {"cpu_model": "unrelated CPU"},
    {"batch_size": 1},
    {"max_context_tokens": 4096},
    {"model_revision": "f" * 40},
    {"model_checksum": "sha256:" + "f" * 64},
])
def test_invalid_measured_configuration_does_not_suppress_fitted_option(selector, tmp_path, invalid):
    raw = json.loads(INPUTS.read_bytes())
    template = next(option for option in raw["options"]
                    if option["platform_id"] == "cpu-wsl" and option["context_tokens"] == 8192)
    raw["options"].append(template | {
        "model_id": QWEN["model_id"], "model_revision": QWEN["revision"],
        "model_checksum": QWEN["checksum"]} | invalid)
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "memory", models=[QWEN], inputs=path)
    matches = [(choice, source) for choice, _, source in candidates(decision)
               if choice["context_tokens"] == 8192]
    assert len(matches) == 1 and matches[0][1]["memory_basis"] == "fitted"


def test_measured_coverage_is_per_context_not_model(selector, tmp_path):
    record = next(record for record in CURATED if record["model_id"] == "qwen3-1-7b")
    raw = json.loads(INPUTS.read_bytes())
    raw["options"] = [item for item in raw["options"] if not (
        item["model_id"] == record["model_id"] and item["platform_id"] == "cpu-wsl"
        and item["context_tokens"] >= 16384)]
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "memory", models=[record], inputs=path)
    target = next(target for target in decision["rec08"]["targets"] if target["backend"] == "cpu")
    rows = {item["context_tokens"]: target["evidence"][item["candidate_id"]]
            for item in target["catalog"]["candidates"]}
    assert rows[8192]["memory_basis"] != "fitted"
    assert rows[16384]["memory_basis"] == rows[32768]["memory_basis"] == "fitted"


def test_requested_minimum_and_native_ceiling_are_aligned_without_lowering_user_minimum(selector):
    record = QWEN | {"architecture": QWEN["architecture"] | {"context_length": 5500}}
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "memory", models=[record], min_context_tokens=5001)
    offered = {item["context_tokens"] for target in decision["rec08"]["targets"]
               for item in target["catalog"]["candidates"]}
    assert offered == {2048, 5120, 5376}
    assert {choice["context_tokens"] for choice, _, _ in candidates(decision)} == {5120, 5376}
    too_long = run(selector, gpu_reports.amd_igpu_wsl(), "memory", models=[record], min_context_tokens=5501)
    assert too_long["status"] == "no_candidates"


@pytest.mark.parametrize("attention_layers", [0, 4])
def test_hybrid_cache_uses_exact_attention_layers_and_fixed_state(selector, attention_layers):
    fits = adapter.Inputs.model_validate_json(INPUTS.read_bytes()).estimators
    memory = fits.memory["apple-metal/mlx"]
    recurrent = 2**30
    record = LLAMA_MLX | {"architecture": LLAMA_MLX["architecture"] | {
        "cache_type": "hybrid", "attention_layers": attention_layers,
        "recurrent_state_bytes": recurrent}}
    shape = adapter.architecture_of(record)
    for context in (8192, 16384):
        need = (record["size_bytes"] + memory.overhead_bytes
                + memory.kv_factor * 4 * attention_layers * 8 * 128 * context + recurrent)
        expected = math.ceil(need * memory.margin / memory.round_bytes) * memory.round_bytes
        size, speed, quality = adapter.estimate(fits, "apple-metal", "mlx", record, shape, context)
        assert size == expected and speed is None and quality is None


@pytest.mark.parametrize("metadata", [
    {"cache_type": "unknown"},
    {"cache_type": "hybrid", "attention_layers": 4},
    {"cache_type": "hybrid", "recurrent_state_bytes": 1024},
])
def test_unknown_cache_never_becomes_dense_fit_and_reports_missing_information(selector, metadata):
    record = QWEN | {"architecture": QWEN["architecture"] | metadata}
    fits = adapter.Inputs.model_validate_json(INPUTS.read_bytes()).estimators
    assert adapter.estimate(fits, "cpu-wsl", "cpu", record, adapter.architecture_of(record), 8192) is None
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "memory", models=[record])
    assert decision["status"] == "needs_information" and "model_cache_layout" in decision["missing_fields"]
    assert decision["rec08"]["targets"][0]["estimate_unknown"] == [
        {"model_id": record["model_id"], "reason": "memory_estimate_unknown"}]


@pytest.mark.parametrize("metadata", [
    {"parameters": 120_000_000_000},
    {"bits_per_weight": 2.5},
    {"is_moe": True, "active_parameters": None},
])
def test_outside_dense_calibration_preserves_fit_but_not_fake_performance(selector, metadata):
    record = QWEN | {"architecture": QWEN["architecture"] | metadata}
    decision = run(selector, gpu_reports.amd_igpu_wsl(), "quality", models=[record])
    assert decision["status"] == "ready"
    for choice, item, source in candidates(decision):
        assert choice["estimated_memory_bytes"] >= record["size_bytes"]
        assert item["speed"] is item["quality"] is None
        assert source["speed"] is source["quality"] is None
        assert any("속도" in reason and "알 수 없습니다" in reason for reason in choice["reasons"])
        assert any("품질" in reason and "알 수 없습니다" in reason for reason in choice["reasons"])


@pytest.mark.parametrize("quantization", ["NVFP4", "MXFP4", "Q2_K", "IQ3_S"])
def test_new_quantizations_do_not_inherit_dense_calibrated_performance(selector, quantization):
    record = QWEN | {"quantization": quantization}
    decision = run(selector, gpu_reports.gb10(), "quality", models=[record])
    assert decision["status"] == "ready"
    assert all(item["speed"] is item["quality"] is None for _, item, _ in candidates(decision))


def test_nvfp4_excludes_metal_but_keeps_cpu_and_cuda_candidates(selector):
    record = QWEN | {"quantization": "NVFP4"}
    apple = run(selector, gpu_reports.apple(), "quality", models=[record])
    assert apple["status"] == "ready"
    assert {choice["runner"] for choice, _, _ in candidates(apple)} == {"cpu-native"}
    metal = next(target for target in apple["rec08"]["targets"] if target["backend"] == "metal")
    assert metal["runtime_exclusions"][0]["reason"] == "quantization_backend_unsupported"
    assert "Metal" in metal["runtime_exclusions"][0]["detail"]
    cuda = run(selector, gpu_reports.gb10(), "quality", models=[record])
    assert "cuda-worker" in {choice["runner"] for choice, _, _ in candidates(cuda)}
    mxfp4 = run(selector, gpu_reports.apple(), "quality", models=[record | {"quantization": "MXFP4"}])
    assert "metal-native" in {choice["runner"] for choice, _, _ in candidates(mxfp4)}
