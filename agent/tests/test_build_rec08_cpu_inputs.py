"""HW-05 evidence -> REC-08 inputs: which runs count and which memory value each platform gets."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build_inputs", ROOT / "tools/build_rec08_cpu_inputs.py")
build_inputs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_inputs)

GIB, MIB = 1024 ** 3, 1024 ** 2
CATALOG = {m["model_id"]: m for m in json.loads(
    (ROOT / "backend/examples/demo-models.json").read_text(encoding="utf-8"))}
SMALL, LARGE = "qwen3-0-6b", "qwen3-14b"
SHA = {"cpu-mac": "1" * 64, "cpu-x86": "2" * 64, "cuda13-arm": "3" * 64, "cuda13-x86": "4" * 64, "mlx-mac": "5" * 64}
CONDITIONS = {"cpu-apple-inference": ["Native arm64 CPU binary."], "cpu-wsl-inference": ["ISA must match."],
              "nvidia-spark-inference": ["GB10 only."], "nvidia-wsl-inference": ["Driver pinned."],
              "apple-metal-inference": ["MLX wheel pinned."]}


def profile(identifier, os_name, arch, backend):
    return {"id": identifier, "platform": {"os": os_name, "architecture": arch},
            "runtime": {"backend": backend}, "artifact": {"checksum": "sha256:" + SHA[identifier]}}


PROFILES = {"profiles": [profile("cpu-mac", "macos", "aarch64", "cpu"), profile("cpu-x86", "linux", "x86_64", "cpu"),
                         profile("cuda13-arm", "linux", "aarch64", "cuda"),
                         profile("cuda13-x86", "linux", "x86_64", "cuda"),
                         profile("mlx-mac", "macos", "aarch64", "mlx")]}


def matrix(os_name, arch, runs, profile_id=None, sha=None, speculative=None):
    """runs: {(model_id, context): summary overrides}; profile_id None = pre-profile (CPU) matrix."""
    runtime = {"sha256": sha or SHA[profile_id or ("cpu-mac" if os_name == "macos" else "cpu-x86")]}
    if profile_id:
        runtime["profile_id"] = profile_id
    if speculative:
        runtime["speculative"] = speculative
    models = sorted({model_id for model_id, _ in runs})
    base = {"samples": 1, "succeeded": 1, "peak_rss_bytes_max": GIB, "eval_tokens_per_second_median": 10.0}
    return {
        "schema_version": "hw05-model-matrix-v1", "recorded_at": "2026-11-14T10:00:00Z",
        "host": {"os": os_name, "architecture": arch}, "runtime": runtime,
        "models": [{"id": m, "sha256": CATALOG[m]["checksum"].removeprefix("sha256:")} for m in models],
        "results": [{"model": m, "runs": [
            {"context_tokens": context, "summary": base | {"observed_context_tokens": context} | override}
            for (key, context), override in runs.items() if key == m]} for m in models],
    }


def write_tree(tmp_path, matrices, platforms):
    files = {"backend/examples/demo-models.json": list(CATALOG.values()),
             "contracts/runtime-profiles.json": PROFILES,
             "recommendation/contracts/rec06/catalog.json": {"rows": [
                 {"id": row, "conditions": conditions} for row, conditions in CONDITIONS.items()]},
             **matrices}
    for name, value in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    return {"reserved_bytes": 2 * GIB, "valid_days": 60, "evidence_commit": "0" * 40,
            "matrices": list(matrices), "platforms": platforms,
            # 0.5 GiB of KV for LARGE at 2048 tokens; the draft (SMALL) adds none.
            "kv_bytes_per_token": {SMALL: 0, LARGE: GIB // 4096}}


CPU_APPLE = {"platform_id": "cpu-apple", "row": "cpu-apple-inference", "os": "macos", "architecture": "aarch64",
             "profile_ids": ["cpu-mac"], "condition_evidence": ["docs/a.json"]}
CPU_WSL = {"platform_id": "cpu-wsl", "row": "cpu-wsl-inference", "os": "linux", "architecture": "x86_64",
           "profile_ids": ["cpu-x86"], "condition_evidence": ["docs/b.json"]}
SPARK = {"platform_id": "nvidia-spark", "row": "nvidia-spark-inference", "os": "linux", "architecture": "aarch64",
         "backend": "cuda", "memory": "unified", "profile_ids": ["cuda13-arm"], "condition_evidence": ["docs/c.json"]}
NVIDIA_WSL = {"platform_id": "nvidia-wsl", "row": "nvidia-wsl-inference", "os": "linux", "architecture": "x86_64",
              "backend": "cuda", "memory": "discrete", "profile_ids": ["cuda13-x86"], "condition_evidence": []}
APPLE_MLX = {"platform_id": "apple-metal", "row": "apple-metal-inference", "os": "macos", "architecture": "aarch64",
             "backend": "mlx", "memory": "unified", "profile_ids": ["mlx-mac"], "condition_evidence": []}


def options(value):
    return {(o["platform_id"], o["model_id"], o["context_tokens"]): o for o in value["options"]}


def test_candidate_bytes_rounds_need_plus_twenty_percent_up_to_half_gib():
    assert build_inputs.candidate_bytes(1648803840) == 2 * GIB          # 0.6B @2048 on M5 -> 2.0 GiB
    assert build_inputs.candidate_bytes(int(16.48 * GIB)) == 20 * GIB   # 14B @2048 on M5 -> 20.0 GiB
    assert build_inputs.candidate_bytes(GIB * 5 // 6) == GIB


def test_cpu_options_are_cpu_independent_and_prefer_same_architecture(tmp_path):
    spec = write_tree(tmp_path, {
        "arm.json": matrix("macos", "aarch64", {(SMALL, 2048): {"peak_rss_bytes_max": int(1.5 * GIB)},
                                                (LARGE, 2048): {"peak_rss_bytes_max": int(16.5 * GIB)}}),
        "x86.json": matrix("linux", "x86_64", {(SMALL, 2048): {"peak_rss_bytes_max": int(1.2 * GIB)}}),
    }, [CPU_APPLE, CPU_WSL])
    got = options(build_inputs.build(spec, root=tmp_path))
    assert all("cpu_model" not in option and "backend" not in option for option in got.values())
    assert (got[("cpu-apple", SMALL, 2048)]["memory_bytes"], got[("cpu-apple", SMALL, 2048)]["memory_confidence"]) \
        == (2 * GIB, "medium")
    wsl_small, wsl_large = got[("cpu-wsl", SMALL, 2048)], got[("cpu-wsl", LARGE, 2048)]
    assert (wsl_small["memory_bytes"], wsl_small["memory_confidence"]) == (int(1.5 * GIB), "medium")
    assert wsl_small["memory_reference"].endswith("/x86.json")
    # No x86 run of the large model: the other architecture's value, marked low confidence.
    assert (wsl_large["memory_bytes"], wsl_large["memory_confidence"]) == (20 * GIB, "low")
    assert wsl_large["runtime_checksum"] == "sha256:" + SHA["cpu-x86"]
    assert got[("cpu-apple", LARGE, 2048)]["quality_rank"] == 1 and got[("cpu-apple", SMALL, 2048)]["speed_rank"] == 1
    assert list(got[("cpu-apple", SMALL, 2048)]["platform_conditions"]) == CONDITIONS["cpu-apple-inference"]


def test_gpu_options_count_device_buffers_by_memory_model(tmp_path):
    cuda = {(SMALL, 2048): {"peak_rss_bytes_max": GIB, "offloaded_layers": [29, 29], "device_buffers_mib": {
        "CUDA0": 1024.0, "CUDA_Host": 50.0, "CPU_Mapped": 157.0}}}
    spec = write_tree(tmp_path, {"spark.json": matrix("linux", "aarch64", cuda, "cuda13-arm")},
                      [SPARK, NVIDIA_WSL, CPU_WSL])
    got = options(build_inputs.build(spec, root=tmp_path))
    spark, wsl = got[("nvidia-spark", SMALL, 2048)], got[("nvidia-wsl", SMALL, 2048)]
    # Unified: host RSS + device buffers from the same pool (2 GiB x 1.2 -> 2.5 GiB).
    assert (spark["backend"], spark["memory_bytes"], spark["memory_confidence"]) == ("cuda", int(2.5 * GIB), "medium")
    # Discrete VRAM: device buffers + CUDA context overhead, derived from a unified run -> low.
    assert (wsl["memory_bytes"], wsl["memory_confidence"]) == (int(2.0 * GIB), "low")
    assert wsl["runtime_checksum"] == "sha256:" + SHA["cuda13-x86"]
    assert ("cpu-wsl", SMALL, 2048) not in got  # CUDA runs never become CPU evidence


@pytest.mark.parametrize("override", [
    {"samples": 3, "succeeded": 2},       # one sample failed
    {"observed_context_tokens": 256},     # llama allocated another context
    {"observed_context_tokens": None},    # context never reported (pre-check evidence)
    {"samples": 0, "succeeded": 0},       # nothing ran
])
def test_runs_that_are_not_evidence_produce_no_option(tmp_path, override):
    spec = write_tree(tmp_path, {"arm.json": matrix("macos", "aarch64", {(SMALL, 2048): override})}, [CPU_APPLE])
    assert build_inputs.build(spec, root=tmp_path)["options"] == []


def test_gpu_run_without_full_offload_is_not_evidence(tmp_path):
    cuda = {(SMALL, 2048): {"offloaded_layers": [20, 29], "device_buffers_mib": {"CUDA0": 900.0}}}
    spec = write_tree(tmp_path, {"spark.json": matrix("linux", "aarch64", cuda, "cuda13-arm")}, [SPARK])
    assert build_inputs.build(spec, root=tmp_path)["options"] == []


def test_matrix_from_another_runtime_build_is_refused(tmp_path):
    spec = write_tree(tmp_path, {"arm.json": matrix("macos", "aarch64", {(SMALL, 2048): {}}, sha="f" * 64)},
                      [CPU_APPLE])
    with pytest.raises(ValueError, match="pinned profile"):
        build_inputs.build(spec, root=tmp_path)


def test_mlx_options_use_the_larger_of_rss_and_mlx_peak_without_offload_lines(tmp_path):
    runs = {(SMALL, 2048): {"peak_rss_bytes_max": GIB, "mlx_peak_memory_bytes": int(1.5 * GIB)},
            (LARGE, 2048): {"peak_rss_bytes_max": GIB, "mlx_peak_memory_bytes": None}}
    spec = write_tree(tmp_path, {"mlx.json": matrix("macos", "aarch64", runs, "mlx-mac")}, [APPLE_MLX, CPU_APPLE])
    got = options(build_inputs.build(spec, root=tmp_path))
    option = got[("apple-metal", SMALL, 2048)]
    # RSS already holds MLX's Metal allocations: max(1, 1.5) GiB x 1.2 -> 2 GiB; no layer line needed.
    assert (option["backend"], option["memory_bytes"], option["memory_confidence"]) == ("mlx", 2 * GIB, "medium")
    assert option["runtime_checksum"] == "sha256:" + SHA["mlx-mac"]
    assert ("apple-metal", LARGE, 2048) not in got  # no MLX peak reported: not evidence
    assert ("cpu-apple", SMALL, 2048) not in got  # MLX runs never become CPU evidence


def test_mlx_keeps_the_faster_measured_draft_config_and_its_memory(tmp_path):
    draft = {"draft_model_id": SMALL, "num_draft_tokens": 3}
    plain = {(LARGE, 2048): {"peak_rss_bytes_max": GIB // 2, "mlx_peak_memory_bytes": GIB,
                             "eval_tokens_per_second_median": 100.0}}
    spec = {(LARGE, 2048): {"peak_rss_bytes_max": GIB // 2, "mlx_peak_memory_bytes": int(1.5 * GIB),
                            "eval_tokens_per_second_median": 130.0}}
    spec_tree = write_tree(tmp_path, {"plain.json": matrix("macos", "aarch64", plain, "mlx-mac"),
                                      "draft.json": matrix("macos", "aarch64", spec, "mlx-mac", speculative=draft)},
                           [APPLE_MLX])
    option, = build_inputs.build(spec_tree, root=tmp_path)["options"]
    assert (option["backend"], option["speculative"]) == ("mlx", draft)
    # Unified pool: max(RSS, MLX peak) of the draft configuration + full-context KV (2 GiB x 1.2 -> 2.5 GiB).
    assert option["memory_bytes"] == int(2.5 * GIB) and option["memory_reference"].endswith("/draft.json")
    spec[(LARGE, 2048)]["eval_tokens_per_second_median"] = 90.0  # draft slower -> plain config wins
    (tmp_path / "draft.json").write_text(json.dumps(matrix("macos", "aarch64", spec, "mlx-mac", speculative=draft)))
    option, = build_inputs.build(spec_tree, root=tmp_path)["options"]
    assert "speculative" not in option and option["memory_bytes"] == 2 * GIB  # 1.5 GiB x 1.2 -> 2 GiB
    del spec_tree["kv_bytes_per_token"][LARGE]
    with pytest.raises(ValueError, match="kv_bytes_per_token"):
        build_inputs.build(spec_tree, root=tmp_path)


def test_llama_draft_recorded_by_gguf_id_becomes_the_catalog_draft(tmp_path):
    # measure_models.py names a llama.cpp draft by its tool GGUF id; the checksum identifies it.
    draft = {"draft_model_id": "qwen3-0.6b-q8_0", "draft_model": "qwen3-0.6b-q8_0", "num_draft_tokens": 4,
             "draft_sha256": CATALOG[SMALL]["checksum"].removeprefix("sha256:"), "type": "draft-simple"}
    run = {"offloaded_layers": [41, 41], "device_buffers_mib": {"CUDA0": 1024.0}}
    spec = write_tree(tmp_path, {
        "plain.json": matrix("linux", "aarch64", {(LARGE, 2048): run | {"eval_tokens_per_second_median": 26.1}},
                             "cuda13-arm"),
        "draft.json": matrix("linux", "aarch64", {(LARGE, 2048): run | {"eval_tokens_per_second_median": 33.4}},
                             "cuda13-arm", speculative=draft)}, [SPARK])
    option, = build_inputs.build(spec, root=tmp_path)["options"]
    assert option["speculative"] == {"draft_model_id": SMALL, "num_draft_tokens": 4}
    draft["draft_sha256"] = "f" * 64
    (tmp_path / "draft.json").write_text(json.dumps(matrix("linux", "aarch64", {(LARGE, 2048): run}, "cuda13-arm",
                                                           speculative=draft)))
    with pytest.raises(ValueError, match="not in the catalog"):
        build_inputs.build(spec, root=tmp_path)


def test_measured_speed_only_for_options_measured_on_their_machine_class(tmp_path):
    run = {"offloaded_layers": [29, 29], "device_buffers_mib": {"CUDA0": 1024.0}}
    spark = matrix("linux", "aarch64", {(SMALL, 2048): run | {"eval_tokens_per_second_median": 296.5},
                                        (LARGE, 2048): run | {"eval_tokens_per_second_median": 26.3}}, "cuda13-arm")
    spark |= {"machine_label": "spark", "parameters": {"prompt_sha256": "ab" * 32, "max_tokens": 128}}
    spec = write_tree(tmp_path, {"spark.json": spark}, [SPARK, NVIDIA_WSL])
    got = options(build_inputs.build(spec, root=tmp_path))
    group = "hw05:spark:cuda:prompt-abababababab:128tok"
    assert got[("nvidia-spark", SMALL, 2048)]["speed"] == {
        "tokens_per_second": 296.5, "comparison_group": group,
        "reference": got[("nvidia-spark", SMALL, 2048)]["memory_reference"]}
    assert got[("nvidia-spark", LARGE, 2048)]["speed"]["tokens_per_second"] == 26.3
    # Discrete VRAM borrows the unified-memory run (confidence low): no speed of another machine class.
    assert all("speed" not in got[("nvidia-wsl", model, 2048)] for model in (SMALL, LARGE))


def test_excluded_tool_ids_are_skipped_and_other_unknown_models_still_fail(tmp_path):
    arm = matrix("macos", "aarch64", {(SMALL, 2048): {}, (LARGE, 2048): {}})
    arm["models"].append({"id": "smollm3-3b-q4_k_m", "sha256": "e" * 64})  # no longer in the catalog
    arm["results"].append({"model": "smollm3-3b-q4_k_m", "runs": arm["results"][0]["runs"]})
    spec = write_tree(tmp_path, {"arm.json": arm}, [CPU_APPLE])
    with pytest.raises(ValueError, match="smollm3-3b-q4_k_m is not in the catalog"):
        build_inputs.build(spec, root=tmp_path)
    spec["excluded_models"] = ["smollm3-3b-q4_k_m"]
    assert set(options(build_inputs.build(spec, root=tmp_path))) == {("cpu-apple", SMALL, 2048),
                                                                      ("cpu-apple", LARGE, 2048)}
    # A listed model is skipped even while the catalog still has it (removed from the product).
    spec["excluded_models"].append(LARGE)
    got = options(build_inputs.build(spec, root=tmp_path))
    assert set(got) == {("cpu-apple", SMALL, 2048)} and got[("cpu-apple", SMALL, 2048)]["quality_rank"] == 1


def quality_report(models, per_language=2):
    items = [{"id": f"{language}:x/test/{index}", "predicted": "A", "correct": True}
             for language in ("ko", "en") for index in range(per_language)]
    return {"schema_version": "hw05-quality-v1", "comparison_group": "global-mmlu@0e619dbeb342:test:ko2+en2:seed1:v1",
            "eval": {"languages": ["ko", "en"], "sample": {"per_language": per_language}},
            "models": [{"model_id": model_id, "model_checksum": CATALOG[model_id]["checksum"], "accuracy": accuracy,
                        "total": 2 * per_language, "items": items} for model_id, accuracy in models.items()]}


def test_quality_is_the_model_files_measured_score_on_every_platform(tmp_path):
    run = {"offloaded_layers": [29, 29], "device_buffers_mib": {"CUDA0": 1024.0}}
    spec = write_tree(tmp_path, {
        "arm.json": matrix("macos", "aarch64", {(SMALL, 2048): {}, (LARGE, 2048): {}}),
        "spark.json": matrix("linux", "aarch64", {(SMALL, 2048): run}, "cuda13-arm"),
        "quality.json": quality_report({SMALL: 0.5})}, [CPU_APPLE, CPU_WSL, SPARK, NVIDIA_WSL])
    spec["matrices"].remove("quality.json")
    spec["quality"] = "quality.json"
    got = options(build_inputs.build(spec, root=tmp_path))
    expected = {"score": 0.5, "comparison_group": "global-mmlu@0e619dbeb342:test:ko2+en2:seed1:v1",
                "reference": "https://github.com/eouya2/local-llm-compass/blob/" + "0" * 40 + "/quality.json"}
    assert [key for key, option in got.items() if option.get("quality") == expected] == [
        key for key in got if key[1] == SMALL] and len([key for key in got if key[1] == SMALL]) == 4
    assert all("quality" not in option for key, option in got.items() if key[1] == LARGE)
    report = quality_report({SMALL: 0.5})
    report["models"][0]["items"].pop()
    (tmp_path / "quality.json").write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="whole sample"):
        build_inputs.build(spec, root=tmp_path)


def test_long_contexts_without_a_measurement_are_extrapolated_low_keeping_their_class_speed(tmp_path):
    labelled = {"machine_label": "m5", "parameters": {"prompt_sha256": "ab" * 32, "max_tokens": 128}}
    arm = matrix("macos", "aarch64", {(LARGE, 2048): {"peak_rss_bytes_max": 4 * GIB},
                                      (LARGE, 8192): {"peak_rss_bytes_max": 5 * GIB},
                                      (LARGE, 16384): {"peak_rss_bytes_max": 6 * GIB}}) | labelled
    x86 = matrix("linux", "x86_64", {(LARGE, 2048): {"peak_rss_bytes_max": 3 * GIB}}) | labelled
    spec = write_tree(tmp_path, {"arm.json": arm, "x86.json": x86}, [CPU_APPLE, CPU_WSL])
    spec |= {"contexts": [2048, 8192, 16384, 32768, 65536], "max_context_tokens": 32768}
    got = options(build_inputs.build(spec, root=tmp_path))
    assert sorted(key[2] for key in got if key[0] == "cpu-apple") == [2048, 8192, 16384, 32768]
    assert all(option["max_context_tokens"] == 32768 for option in got.values())
    measured, extrapolated = got[("cpu-apple", LARGE, 16384)], got[("cpu-apple", LARGE, 32768)]
    assert measured["memory_confidence"] == "medium" and measured["speed"]["tokens_per_second"] == 10.0
    # 6 GiB at 16384 + 16384 more tokens x 256 KiB/token (4 GiB) = 10 GiB x 1.2 -> 12 GiB.
    assert (extrapolated["memory_bytes"], extrapolated["memory_confidence"]) == (12 * GIB, "low")
    # Same prompt and token count measured at 16384 on this class: the speed carries over, so a
    # long-context option never knocks the target off measured-speed ranking.
    assert extrapolated["speed"] == measured["speed"] and extrapolated["memory_reference"].endswith("/arm.json")
    # x86 measured only 2048: its own class extrapolates (3 GiB + 6144 x 256 KiB = 4.5 GiB -> 5.5 GiB)
    # rather than borrowing the arm64 measurement at 8192.
    wsl = got[("cpu-wsl", LARGE, 8192)]
    assert (wsl["memory_bytes"], wsl["memory_confidence"], wsl["memory_reference"][-8:]) == (
        int(5.5 * GIB), "low", "x86.json")
    assert wsl["speed"]["comparison_group"] == got[("cpu-wsl", LARGE, 2048)]["speed"]["comparison_group"]


def test_extrapolated_mlx_option_adds_the_draft_kv_and_check_compares_with_measurement(tmp_path):
    draft = {"draft_model_id": SMALL, "num_draft_tokens": 3}
    runs = {(LARGE, 8192): {"peak_rss_bytes_max": GIB, "mlx_peak_memory_bytes": GIB},
            (LARGE, 16384): {"peak_rss_bytes_max": GIB, "mlx_peak_memory_bytes": int(1.25 * GIB)}}
    spec = write_tree(tmp_path, {"draft.json": matrix("macos", "aarch64", runs, "mlx-mac", speculative=draft)},
                      [APPLE_MLX])
    spec |= {"contexts": [8192, 16384, 32768], "kv_bytes_per_token": {SMALL: GIB // 16384, LARGE: GIB // 8192}}
    got = options(build_inputs.build(spec, root=tmp_path))
    # MLX need at 16384: 1.25 GiB peak + (64 + 128 KiB/token) x 16384 = 4.25 GiB; +16384 tokens -> 7.25 GiB.
    assert got[("apple-metal", LARGE, 16384)]["memory_bytes"] == build_inputs.candidate_bytes(int(4.25 * GIB))
    option = got[("apple-metal", LARGE, 32768)]
    assert (option["memory_bytes"], option["memory_confidence"], option["speculative"]) == (
        build_inputs.candidate_bytes(int(7.25 * GIB)), "low", draft)
    row, = build_inputs.check_extrapolation(spec, root=tmp_path)["rows"]
    # From 8192: 1 GiB peak + 192 KiB/token x 8192 (1.5 GiB) + 8192 more tokens (1.5 GiB) = 4.0 GiB;
    # measured at 16384: 1.25 GiB + 3 GiB = 4.25 GiB.
    assert (row["context_tokens"], row["predicted_need_bytes"], row["measured_need_bytes"]) == (
        16384, 4 * GIB, int(4.25 * GIB))
    assert row["error_percent"] == round(100 * (4 - 4.25) / 4.25, 2) and row["speculative"] == draft


def test_extrapolated_kv_is_counted_as_the_memory_model_counts_it(tmp_path):
    # Unified llama.cpp (Spark CUDA, Apple Metal): the device KV is also in the process RSS, so the
    # measured need grows 2x the KV per token; discrete VRAM counts the device buffer only (1x).
    run = {"peak_rss_bytes_max": GIB, "offloaded_layers": [41, 41], "device_buffers_mib": {"CUDA0": 1024.0}}
    spec = write_tree(tmp_path, {"spark.json": matrix("linux", "aarch64", {(LARGE, 2048): run}, "cuda13-arm")},
                      [SPARK, NVIDIA_WSL])
    spec |= {"contexts": [2048, 6144], "kv_bytes_per_token": {LARGE: GIB // 4096}}  # 4096 tokens = 1 GiB of KV
    got = options(build_inputs.build(spec, root=tmp_path))
    # Spark: 2 GiB + 2 x 1 GiB = 4 GiB x 1.2 -> 5 GiB; WSL VRAM: 1.5 GiB + 1 GiB = 2.5 GiB x 1.2 -> 3 GiB.
    assert (got[("nvidia-spark", LARGE, 6144)]["memory_bytes"], got[("nvidia-wsl", LARGE, 6144)]["memory_bytes"]) == (
        5 * GIB, 3 * GIB)
    assert all(got[(platform, LARGE, 6144)]["memory_confidence"] == "low" for platform in ("nvidia-spark", "nvidia-wsl"))
