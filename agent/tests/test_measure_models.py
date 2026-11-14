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
        "kv_buffer_mib": 0.16, "compute_buffer_mib": 1.01, "observed_context_tokens": None,
        "offloaded_layers": None, "device_buffers_mib": {"CPU_Mapped": 1.12, "CPU": 1.17},
    }


def test_parse_timings_keeps_unknown_as_none_not_zero():
    parsed = measure.parse_timings("llama_model_load: error loading model\n")
    assert set(parsed.values()) == {None}


def test_parse_timings_reads_the_allocated_context():
    # Line shape from the b12110 Linux run in docs/evidence/hw04/REMOTE_LINUX.json.
    log = "generate: n_ctx = 256, n_batch = 256, n_predict = 16, n_keep = 1\n"
    assert measure.parse_timings(log)["observed_context_tokens"] == 256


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
def test_cpu_profile_is_the_leased_runtime(target, archive):
    pin = measure.select_runtime_profile(*target)
    table = json.loads(measure.PROFILES.read_text(encoding="utf-8"))
    profile = next(p for p in table["profiles"] if p["id"] == pin["profile_id"])
    assert profile["runtime"]["backend"] == "cpu"
    assert pin["artifacts"][0]["source"].endswith("/b12110/" + archive)
    assert "sha256:" + pin["artifacts"][0]["sha256"] == profile["artifact"]["checksum"]
    assert pin["artifacts"][0]["installed_bytes"] == profile["artifact"]["installed_bytes"]
    assert pin["entrypoint"] == "llama-b12110/llama-completion"


@pytest.mark.parametrize("target", [("windows", "x86_64"), ("macos", "x86_64"), (None, None)])
def test_select_runtime_profile_refuses_unpinned_platforms(target):
    with pytest.raises(measure.MeasureError):
        measure.select_runtime_profile(*target)


def _profile(identifier, backend, minimum=None, extra=0):
    artifact = {"source": "https://example.invalid/" + identifier, "checksum": "sha256:" + "a" * 64,
                "download_bytes": 1, "installed_bytes": 2}
    return {"id": identifier, "platform": {"os": "linux", "architecture": "x86_64"},
            "runtime": {"version": "b12110", "backend": backend, "source_revision": "c" * 40},
            "accelerator": None if backend == "cpu" else {"device": "CUDA0", "min_driver_version": minimum},
            "artifact": artifact, "extra_artifacts": [artifact] * extra, "entrypoint": "x/llama-completion"}


def test_gpu_profile_prefers_newest_toolkit_and_keeps_extra_artifacts():
    table = {"profiles": [_profile("cpu", "cpu"), _profile("cuda12", "cuda", "570.26", 1),
                          _profile("cuda13", "cuda", "580.65.06", 1)]}
    pin = measure.select_runtime_profile("linux", "x86_64", "cuda", table=table)
    assert pin["profile_id"] == "cuda13" and len(pin["artifacts"]) == 2
    assert pin["accelerator"]["device"] == "CUDA0"
    assert measure.select_runtime_profile("linux", "x86_64", "cuda", "cuda12", table)["profile_id"] == "cuda12"
    with pytest.raises(measure.MeasureError):
        measure.select_runtime_profile("linux", "x86_64", "vulkan", table=table)


def test_gpu_argv_offloads_every_layer_cpu_argv_none():
    cpu = measure.llama_argv("llama", "m.gguf", "p.txt", 2048, 8)
    gpu = measure.llama_argv("llama", "m.gguf", "p.txt", 2048, 8, "CUDA0")
    assert cpu[cpu.index("--device") + 1] == "none" and cpu[cpu.index("--gpu-layers") + 1] == "0"
    assert gpu[gpu.index("--device") + 1] == "CUDA0" and gpu[gpu.index("--gpu-layers") + 1] == "999"
    assert "--no-op-offload" in cpu and "--no-op-offload" not in gpu


def test_runtime_environment_adds_library_dirs_on_linux_only(tmp_path):
    (tmp_path / "llama-b12110").mkdir()
    (tmp_path / "llama-b12110" / "libggml-cuda.so").write_bytes(b"")
    (tmp_path / "cudart").mkdir()
    (tmp_path / "cudart" / "libcudart.so.13").write_bytes(b"")
    linux = measure.runtime_environment(tmp_path, "Linux")["LD_LIBRARY_PATH"].split(":")
    assert linux[:2] == [str(tmp_path / "cudart"), str(tmp_path / "llama-b12110")]
    assert measure.runtime_environment(tmp_path, "Darwin").get("LD_LIBRARY_PATH") == \
        measure.os.environ.get("LD_LIBRARY_PATH")


def test_parse_offload_and_device_buffers():
    log = ("load_tensors: offloaded 29/29 layers to GPU\n"
           "load_tensors:        CUDA0 model buffer size =   604.00 MiB\n"
           "load_tensors:   CPU_Mapped model buffer size =   157.65 MiB\n"
           "llama_kv_cache:      CUDA0 KV buffer size =   224.00 MiB\n"
           "sched_reserve:      CUDA0 compute buffer size =   300.50 MiB\n"
           "sched_reserve:  CUDA_Host compute buffer size =    12.00 MiB\n")
    parsed = measure.parse_timings(log)
    assert parsed["offloaded_layers"] == [29, 29]
    assert parsed["device_buffers_mib"] == {"CUDA0": 1128.5, "CPU_Mapped": 157.65, "CUDA_Host": 12.0}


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


def _sample(exit_code=0, rss=100, gen=10.0, timed_out=False, context=2048, runs=127, output=7,
            offloaded=None):
    return {"exit_code": exit_code, "timed_out": timed_out, "peak_rss_bytes": rss,
            "load_ms": 5.0, "prompt_tokens_per_second": 50.0, "eval_tokens_per_second": gen,
            "wall_seconds": 1.0, "model_buffer_mib": 1.0, "kv_buffer_mib": 2.0,
            "compute_buffer_mib": 3.0, "output_bytes": output, "eval_runs": runs,
            "observed_context_tokens": context, "offloaded_layers": offloaded}


def _judged(**kwargs):
    sample = _sample(**kwargs)
    sample["failure"] = measure.sample_failure(sample, 2048)
    return sample


@pytest.mark.parametrize("kwargs,failure", [
    ({}, None),
    ({"context": 256}, "context_mismatch"),
    ({"context": None}, "context_unobserved"),
    ({"runs": 0}, "no_generation"),
    ({"runs": None}, "no_generation"),
    ({"output": 0}, "no_generation"),
    ({"exit_code": 1}, "exit_code"),
    ({"timed_out": True, "exit_code": -9}, "timed_out"),
])
def test_sample_counts_only_with_requested_context_and_generation(kwargs, failure):
    assert measure.sample_failure(_sample(**kwargs), 2048) == failure


@pytest.mark.parametrize("offloaded,failure", [
    ([29, 29], None), ([20, 29], "offload_incomplete"), ([0, 0], "offload_incomplete"),
    (None, "offload_incomplete"),
])
def test_gpu_sample_counts_only_with_every_layer_offloaded(offloaded, failure):
    assert measure.sample_failure(_sample(offloaded=offloaded), 2048, gpu=True) == failure
    assert measure.sample_failure(_sample(offloaded=offloaded), 2048) is None



def test_summarize_samples_max_rss_median_rate_excludes_failures():
    summary = measure.summarize_samples([
        _judged(rss=100, gen=10.0), _judged(rss=300, gen=30.0), _judged(rss=200, gen=20.0),
        _judged(exit_code=1, rss=999, gen=99.0), _judged(rss=999, timed_out=True),
        _judged(rss=999, context=256), _judged(rss=999, output=0)])
    assert summary["samples"] == 7 and summary["succeeded"] == 3
    assert summary["peak_rss_bytes_max"] == 300 and summary["peak_rss_bytes_min"] == 100
    assert summary["eval_tokens_per_second_median"] == 20.0
    assert summary["eval_tokens_per_second_range"] == [10.0, 30.0]
    assert summary["kv_buffer_mib"] == 2.0 and summary["output_bytes"] == 7


def test_summarize_samples_all_failed_is_unknown():
    summary = measure.summarize_samples([_judged(exit_code=-9)])
    assert summary["succeeded"] == 0
    assert summary["peak_rss_bytes_max"] is None
    assert summary["eval_tokens_per_second_median"] is None
    assert summary["eval_tokens_per_second_range"] is None
    assert summary["kv_buffer_mib"] is None


def test_median_even_count():
    assert measure._median([4.0, 1.0, 3.0, 2.0]) == 2.5
