"""HW-05 evidence -> REC-08 CPU inputs: which runs count and which memory value each platform gets."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build_inputs", ROOT / "tools/build_rec08_cpu_inputs.py")
build_inputs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_inputs)

GIB = 1024 ** 3
CATALOG = {m["model_id"]: m for m in json.loads(
    (ROOT / "backend/examples/demo-models.json").read_text(encoding="utf-8"))}
PROFILES = json.loads((ROOT / "contracts/runtime-profiles.json").read_text(encoding="utf-8"))
ROWS = {row["id"]: row for row in json.loads(
    (ROOT / "recommendation/contracts/rec06/catalog.json").read_text(encoding="utf-8"))["rows"]}
SMALL, LARGE = "qwen3-0-6b", "qwen3-14b"


def runtime_sha(os_name, arch):
    return build_inputs.runtime_checksum(PROFILES, os_name, arch).removeprefix("sha256:")


def matrix(os_name, arch, runs, date="2026-11-14"):
    """runs: {(catalog model_id, context): (peak_rss, samples, succeeded, observed_context)}"""
    models = sorted({model_id for model_id, _ in runs})
    return {
        "schema_version": "hw05-model-matrix-v1", "recorded_at": date + "T10:00:00Z",
        "host": {"os": os_name, "architecture": arch},
        "runtime": {"sha256": runtime_sha(os_name, arch)},
        "models": [{"id": model_id, "sha256": CATALOG[model_id]["checksum"].removeprefix("sha256:")}
                   for model_id in models],
        "results": [{"model": model_id, "runs": [
            {"context_tokens": context, "summary": {
                "samples": samples, "succeeded": ok, "observed_context_tokens": seen,
                "peak_rss_bytes_max": rss, "eval_tokens_per_second_median": 10.0}}
            for (key, context), (rss, samples, ok, seen) in runs.items() if key == model_id]}
            for model_id in models],
    }


def write_tree(tmp_path, matrices):
    for name in ("backend/examples/demo-models.json", "contracts/runtime-profiles.json",
                 "recommendation/contracts/rec06/catalog.json"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    for name, value in matrices.items():
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    return {"reserved_bytes": 2 * GIB, "valid_days": 60, "evidence_commit": "0" * 40,
            "matrices": list(matrices),
            "platforms": [
                {"platform_id": "cpu-apple", "os": "macos", "architecture": "aarch64",
                 "condition_evidence": ["docs/a.json"]},
                {"platform_id": "cpu-wsl", "os": "linux", "architecture": "x86_64",
                 "condition_evidence": ["docs/b.json"]}]}


def by_platform(value):
    return {(o["platform_id"], o["model_id"], o["context_tokens"]): o for o in value["options"]}


def test_candidate_bytes_rounds_rss_plus_twenty_percent_up_to_half_gib():
    assert build_inputs.candidate_bytes(1648803840) == 2 * GIB          # 0.6B @2048 on M5 -> 2.0 GiB
    assert build_inputs.candidate_bytes(int(16.48 * GIB)) == 20 * GIB   # 14B @2048 on M5 -> 20.0 GiB
    assert build_inputs.candidate_bytes(GIB * 5 // 6) == GIB            # exactly 1.0 GiB stays 1.0


def test_options_are_cpu_independent_and_prefer_same_architecture(tmp_path):
    spec = write_tree(tmp_path, {
        "arm.json": matrix("macos", "aarch64", {(SMALL, 2048): (int(1.5 * GIB), 3, 3, 2048),
                                                (LARGE, 2048): (int(16.5 * GIB), 3, 3, 2048)}),
        "x86.json": matrix("linux", "x86_64", {(SMALL, 2048): (int(1.2 * GIB), 1, 1, 2048)}),
    })
    options = by_platform(build_inputs.build(spec, root=tmp_path))
    assert all("cpu_model" not in option for option in options.values())
    apple_small, wsl_small = options[("cpu-apple", "qwen3-0-6b", 2048)], options[("cpu-wsl", "qwen3-0-6b", 2048)]
    assert (apple_small["memory_bytes"], apple_small["memory_confidence"]) == (2 * GIB, "medium")
    assert (wsl_small["memory_bytes"], wsl_small["memory_confidence"]) == (int(1.5 * GIB), "medium")
    assert wsl_small["memory_reference"].endswith("/x86.json")
    # No x86 run of the large model: the other architecture's value, marked low confidence.
    wsl_large = options[("cpu-wsl", "qwen3-14b", 2048)]
    assert (wsl_large["memory_bytes"], wsl_large["memory_confidence"]) == (20 * GIB, "low")
    assert wsl_large["runtime_checksum"] == "sha256:" + runtime_sha("linux", "x86_64")
    assert options[("cpu-apple", "qwen3-14b", 2048)]["quality_rank"] == 1
    assert options[("cpu-apple", "qwen3-0-6b", 2048)]["speed_rank"] == 1
    assert set(apple_small["platform_conditions"]) == set(ROWS["cpu-apple-inference"]["conditions"])


@pytest.mark.parametrize("run", [
    (GIB, 3, 2, 2048),      # one sample failed
    (GIB, 1, 1, 256),       # llama allocated another context
    (GIB, 1, 1, None),      # context never reported (pre-check evidence)
    (GIB, 0, 0, None),      # nothing ran
])
def test_runs_that_are_not_evidence_produce_no_option(tmp_path, run):
    spec = write_tree(tmp_path, {"arm.json": matrix("macos", "aarch64", {(SMALL, 2048): run})})
    assert build_inputs.build(spec, root=tmp_path)["options"] == []


def test_matrix_from_another_runtime_build_is_refused(tmp_path):
    value = matrix("macos", "aarch64", {(SMALL, 2048): (GIB, 1, 1, 2048)})
    value["runtime"]["sha256"] = "f" * 64
    spec = write_tree(tmp_path, {"arm.json": value})
    with pytest.raises(ValueError, match="pinned profile"):
        build_inputs.build(spec, root=tmp_path)
