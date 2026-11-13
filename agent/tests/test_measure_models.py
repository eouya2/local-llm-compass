"""HW-05 measurement tool: parsing and selection logic only (no downloads or runs)."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("measure_models", ROOT / "tools/measure_models.py")
measure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(measure)

# Captured from llama-completion b12110 (macOS arm64, stories260K, --log-verbosity 4).
SAMPLE_LOG = """\
0.03.545.462 I load_tensors:   CPU_Mapped model buffer size =     1.12 MiB
0.03.545.588 I llama_context:        CPU  output buffer size =     0.00 MiB
0.03.545.646 I llama_kv_cache:        CPU KV buffer size =     0.16 MiB
0.03.546.195 I sched_reserve:        CPU compute buffer size =     1.01 MiB
0.03.549.844 I common_perf_print:    sampling time =       0.18 ms
0.03.549.844 I common_perf_print:    samplers time =       0.18 ms /    37 tokens
0.03.549.845 I common_perf_print:        load time =       0.45 ms
0.03.549.845 I common_perf_print: prompt eval time =       0.36 ms /     5 tokens \
(    0.07 ms per token, 14044.94 tokens per second)
0.03.549.846 I common_perf_print:        eval time =       1.69 ms /    31 runs   \
(    0.05 ms per token, 18332.35 tokens per second)
0.03.549.846 I common_perf_print:       total time =       2.41 ms /    36 tokens
"""


def test_parse_timings_from_captured_b12110_log():
    parsed = measure.parse_timings(SAMPLE_LOG)
    assert parsed == {
        "load_ms": 0.45, "prompt_ms": 0.36, "prompt_tokens": 5,
        "prompt_tokens_per_second": 14044.94, "eval_ms": 1.69, "eval_runs": 31,
        "eval_tokens_per_second": 18332.35, "model_buffer_mib": 1.12,
        "model_buffer_by_type_mib": {"CPU_Mapped": 1.12},
        "kv_buffer_mib": 0.16, "compute_buffer_mib": 1.01,
    }


def test_parse_timings_keeps_unknown_as_none_not_zero():
    parsed = measure.parse_timings("llama_model_load: error loading model\n")
    assert set(parsed.values()) == {None}


def test_parse_timings_legacy_prefix_and_non_finite_rate():
    log = ("llama_perf_context_print: prompt eval time =       0.00 ms /     0 tokens "
           "(     nan ms per token,      inf tokens per second)\n"
           "llama_perf_context_print:        eval time =      10.00 ms /     4 runs   "
           "(    2.50 ms per token,   400.00 tokens per second)\n")
    parsed = measure.parse_timings(log)
    assert parsed["prompt_tokens"] == 0
    assert parsed["prompt_tokens_per_second"] is None
    assert parsed["eval_runs"] == 4 and parsed["eval_tokens_per_second"] == 400.0


def test_parse_timings_sums_buffers_across_devices():
    # Shape of the b12110 Qwen3-8B Q4_K_M log on macOS arm64 (per-layer mapped rows).
    log = ("load_tensors:   CPU_Mapped model buffer size =   333.86 MiB\n"
           "load_tensors:   CPU_Mapped model buffer size =     0.02 MiB\n"
           "load_tensors:   CPU_REPACK model buffer size =  4454.17 MiB\n")
    parsed = measure.parse_timings(log)
    assert parsed["model_buffer_mib"] == 4788.05
    assert parsed["model_buffer_by_type_mib"] == {"CPU_Mapped": 333.88, "CPU_REPACK": 4454.17}


@pytest.mark.parametrize(("system", "machine", "expected"), [
    ("Darwin", "arm64", ("macos", "aarch64")),
    ("Linux", "aarch64", ("linux", "aarch64")),
    ("Linux", "x86_64", ("linux", "x86_64")),
    ("Linux", "AMD64", ("linux", "x86_64")),
    ("Windows", "AMD64", ("windows", "x86_64")),
    ("FreeBSD", "riscv64", (None, None)),
])
def test_native_target(system, machine, expected):
    assert measure.native_target(system, machine) == expected


@pytest.mark.parametrize(("target", "archive"), [
    (("macos", "aarch64"), "llama-b12110-bin-macos-arm64.tar.gz"),
    (("linux", "aarch64"), "llama-b12110-bin-ubuntu-arm64.tar.gz"),
    (("linux", "x86_64"), "llama-b12110-bin-ubuntu-x64.tar.gz"),
])
def test_select_runtime_pin_matches_runner_examples(target, archive):
    pin = measure.select_runtime_pin(*target)
    example = json.loads((measure.EXAMPLES / measure.RUNTIME_EXAMPLES[target]).read_text())
    runtime = example["runtime_artifact"]
    assert pin["source"].endswith("/b12110/" + archive)
    assert pin["version"] == "b12110"
    assert "sha256:" + pin["sha256"] == runtime["checksum"]
    assert pin["download_bytes"] == runtime["download_bytes"]
    assert pin["installed_bytes"] == runtime["installed_bytes"]
    assert pin["entrypoint"] == "llama-b12110/llama-completion"


@pytest.mark.parametrize("target", [("windows", "x86_64"), ("macos", "x86_64"), (None, None)])
def test_select_runtime_pin_refuses_unpinned_platforms(target):
    with pytest.raises(measure.MeasureError):
        measure.select_runtime_pin(*target)


def test_select_runtime_pin_refuses_mismatched_example(tmp_path):
    example = json.loads((measure.EXAMPLES / "cpu-smoke-b12110-linux-x64.json").read_text())
    (tmp_path / "cpu-smoke-b12110-macos-arm64.json").write_text(json.dumps(example))
    with pytest.raises(measure.MeasureError):
        measure.select_runtime_pin("macos", "aarch64", tmp_path)


def test_rss_units_macos_bytes_linux_kib():
    assert measure.rss_bytes(1652129792, "Darwin") == 1652129792
    assert measure.rss_bytes(1613408, "Linux") == 1613408 * 1024
    with pytest.raises(measure.MeasureError):
        measure.rss_bytes(1, "Windows")


def test_select_models_subset_order_and_unknown():
    assert [m["id"] for m in measure.select_models("all")] == [m["id"] for m in measure.MODELS]
    chosen = measure.select_models("qwen3-8b-q4_k_m, qwen3-0.6b-q8_0")
    assert [m["id"] for m in chosen] == ["qwen3-8b-q4_k_m", "qwen3-0.6b-q8_0"]
    for bad in ("qwen3-70b", ",", ""):
        with pytest.raises(measure.MeasureError):
            measure.select_models(bad)


def test_model_pins_are_https_revision_pinned():
    for model in measure.MODELS:
        assert model["url"] == (f"https://huggingface.co/{model['repo']}/resolve/"
                                f"{model['revision']}/{model['file']}")
        assert len(model["revision"]) == 40 and len(model["sha256"]) == 64
        assert model["bytes"] > 0


def _sample(exit_code=0, rss=100, gen=10.0, timed_out=False):
    return {"exit_code": exit_code, "timed_out": timed_out, "peak_rss_bytes": rss,
            "load_ms": 5.0, "prompt_tokens_per_second": 50.0, "eval_tokens_per_second": gen,
            "wall_seconds": 1.0, "model_buffer_mib": 1.0, "kv_buffer_mib": 2.0,
            "compute_buffer_mib": 3.0, "output_bytes": 7}


def test_summarize_samples_max_rss_median_rate_excludes_failures():
    summary = measure.summarize_samples([
        _sample(rss=100, gen=10.0), _sample(rss=300, gen=30.0), _sample(rss=200, gen=20.0),
        _sample(exit_code=1, rss=999, gen=99.0), _sample(rss=999, timed_out=True)])
    assert summary["samples"] == 5 and summary["succeeded"] == 3
    assert summary["peak_rss_bytes_max"] == 300 and summary["peak_rss_bytes_min"] == 100
    assert summary["eval_tokens_per_second_median"] == 20.0
    assert summary["eval_tokens_per_second_range"] == [10.0, 30.0]
    assert summary["kv_buffer_mib"] == 2.0 and summary["output_bytes"] == 7


def test_summarize_samples_all_failed_is_unknown():
    summary = measure.summarize_samples([_sample(exit_code=-9)])
    assert summary["succeeded"] == 0
    assert summary["peak_rss_bytes_max"] is None
    assert summary["eval_tokens_per_second_median"] is None
    assert summary["eval_tokens_per_second_range"] is None
    assert summary["kv_buffer_mib"] is None


def test_median_even_count():
    assert measure._median([4.0, 1.0, 3.0, 2.0]) == 2.5
