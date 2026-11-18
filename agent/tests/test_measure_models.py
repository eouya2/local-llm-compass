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
            "runtime": {"name": "llama.cpp", "version": "b12110", "backend": backend, "source_revision": "c" * 40},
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
    linux = measure.runtime_environment(tmp_path, "Linux")["LD_LIBRARY_PATH"]
    assert linux.startswith(str(tmp_path / "cudart") + ":" + str(tmp_path / "llama-b12110"))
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


# Captured mlx-lm 0.32.2 `generate` stdout (M5 Max, Qwen3-0.6B-8bit, raw prompt).
MLX_STDOUT = """\
==========
 the main trade-offs are between model size and speed.
==========
Prompt: 132 tokens, 1348.021 tokens-per-sec
Generation: 128 tokens, 449.896 tokens-per-sec
Peak memory: 0.675 GB
"""


def test_parse_mlx_output_maps_mlx_statistics_and_requested_context():
    facts = measure.parse_mlx_output(MLX_STDOUT, 2048)
    assert (facts["prompt_tokens"], facts["prompt_tokens_per_second"]) == (132, 1348.021)
    assert (facts["eval_runs"], facts["eval_tokens_per_second"]) == (128, 449.896)
    assert (facts["mlx_peak_memory_gb"], facts["mlx_peak_memory_bytes"]) == (0.675, 675_000_000)
    assert facts["observed_context_tokens"] == 2048
    assert facts["observed_context_source"] == "requested_max_kv_size"
    assert facts["output_bytes"] == len(" the main trade-offs are between model size and speed.")
    assert facts["load_ms"] is None and facts["offloaded_layers"] is None and facts["device_buffers_mib"] is None


def test_parse_mlx_output_without_statistics_is_unknown():
    facts = measure.parse_mlx_output("==========\n\n==========\nNo text generated for this prompt\n", 2048)
    assert facts["eval_runs"] is None and facts["mlx_peak_memory_bytes"] is None
    assert facts["output_bytes"] == 0
    sample = {"timed_out": False, "exit_code": 0, **facts}
    assert measure.sample_failure(sample, 2048, gpu=True, mlx=True) == "no_generation"


@pytest.mark.parametrize("prompt_tokens,failure", [(132, None), (1921, "context_exceeded"), (None, "context_exceeded")])
def test_mlx_sample_counts_only_when_prompt_and_generation_fit_the_context(prompt_tokens, failure):
    sample = {"timed_out": False, "exit_code": 0, **measure.parse_mlx_output(MLX_STDOUT, 2048)}
    sample["prompt_tokens"] = prompt_tokens
    assert measure.sample_failure(sample, 2048, gpu=True, mlx=True) == failure


def test_mlx_summary_keeps_the_mlx_peak_and_llama_summary_does_not_gain_it():
    sample = {"timed_out": False, "exit_code": 0, "peak_rss_bytes": 10, "wall_seconds": 1.0,
              "load_average_1m_before": 1.0, **measure.parse_mlx_output(MLX_STDOUT, 2048)}
    sample["failure"] = measure.sample_failure(sample, 2048, gpu=True, mlx=True)
    assert measure.summarize_samples([sample])["mlx_peak_memory_bytes"] == 675_000_000
    assert "mlx_peak_memory_bytes" not in measure.summarize_samples([_judged()])


def test_mlx_profile_pins_the_interpreter_and_every_wheel():
    pin = measure.select_runtime_profile("macos", "aarch64", "mlx")
    assert pin["profile_id"] == "mlx-lm-0-32-2-macos-aarch64" and pin["name"] == "mlx-lm"
    assert pin["accelerator"]["device"] == "gpu" and pin["entrypoint"] == "python/bin/python3.13"
    assert pin["artifacts"][0]["source"].endswith("-aarch64-apple-darwin-install_only.tar.gz")
    wheels = pin["artifacts"][1:]
    assert len(wheels) == 38 and all(item["source"].endswith(".whl") for item in wheels)
    assert any("/mlx_lm-0.32.2-" in item["source"] for item in wheels)


def test_every_measured_model_has_an_mlx_build_with_its_catalog_checksum():
    for model in measure.MODELS:
        entry = measure.mlx_model(model)
        record = measure.mlx_model_record(model, entry)
        assert record["id"] == measure.MLX_MODELS[model["id"]] and record["gguf_model"] == model["id"]
        assert record["bytes"] == sum(item["size_bytes"] for item in entry["files"])
        assert len(record["sha256"]) == 64
    record = measure.mlx_model_record(measure.MODELS[0], measure.mlx_model(measure.MODELS[0]))
    assert record["sha256"] == "33e90b7fa9daffdf3361e67dc49e9fdc5a7f3dd072a9804a3c84139159e8e495"
    with pytest.raises(measure.MeasureError):
        measure.mlx_model({"id": "unknown"})


def test_mlx_argv_is_greedy_seeded_raw_prompt_on_stdin_with_kv_cache_at_the_context():
    argv = measure.mlx_argv("python", "model-dir", 8192)
    assert argv[:5] == ["python", "-I", "-m", "mlx_lm", "generate"]
    assert argv[argv.index("--prompt") + 1] == "-" and "--ignore-chat-template" in argv
    assert argv[argv.index("--temp") + 1] == "0" and argv[argv.index("--max-kv-size") + 1] == "8192"
    assert argv[argv.index("--max-tokens") + 1] == str(measure.MAX_TOKENS)


def test_mlx_argv_with_a_draft_model_adds_speculative_decoding():
    argv = measure.mlx_argv("python", "model-dir", 2048, "draft-dir", 4)
    assert argv[argv.index("--draft-model") + 1] == "draft-dir"
    assert argv[argv.index("--num-draft-tokens") + 1] == "4"
    assert "--draft-model" not in measure.mlx_argv("python", "model-dir", 2048)


@pytest.mark.parametrize("argv", [["--backend", "metal", "--draft", "not-a-model"],
                                  ["--backend", "metal", "--draft", "qwen3-0.6b-q8_0", "--num-draft-tokens", "0"],
                                  ["--backend", "mlx", "--draft", "qwen3-0.6b-q8_0", "--num-draft-tokens", "9"]])
def test_draft_needs_a_known_model_and_a_valid_draft_count(argv, tmp_path):
    with pytest.raises(measure.MeasureError):
        measure.main(["--label", "x", "--output", str(tmp_path / "o.json"), "--models", "qwen3-8b-q4_k_m", *argv])


# llama-server b12110 lines (DGX Spark shape) for a target plus a draft model.
SERVER_LOG = """\
0.00.101 I llama_prepare_model_devices: using device CUDA0 (NVIDIA GB10) (000f:01:00.0) - 1 MiB free
0.00.937 I load_tensors: offloaded 41/41 layers to GPU
0.00.938 I load_tensors:        CUDA0 model buffer size =  8423.00 MiB
0.00.994 I common_speculative_init_result: loading draft model 'draft.gguf'
0.01.011 I llama_prepare_model_devices: using device CUDA0 (NVIDIA GB10) (000f:01:00.0) - 1 MiB free
0.01.178 I load_tensors: offloaded 29/29 layers to GPU
0.01.179 I load_tensors:        CUDA0 model buffer size =   604.00 MiB
0.01.214 I srv    load_model: initializing, n_slots = 1, n_ctx_slot = 2048, kv_unified = 'false'
"""


def test_llama_server_argv_puts_target_and_draft_on_the_same_device():
    argv = measure.llama_server_argv("llama-server", "m.gguf", "d.gguf", 2048, 8, "MTL0", 4)
    assert argv[argv.index("--model-draft") + 1] == "d.gguf"
    assert argv[argv.index("--spec-type") + 1] == "draft-simple" and argv[argv.index("--spec-draft-n-max") + 1] == "4"
    index = argv.index("--device")
    assert argv[index:index + 8] == ["--device", "MTL0", "--gpu-layers", "999", "--spec-draft-device", "MTL0",
                                     "--spec-draft-ngl", "999"]
    assert argv[argv.index("--host") + 1] == "127.0.0.1" and argv[argv.index("--port") + 1] == "0"
    assert argv[argv.index("--parallel") + 1] == "1" and argv[argv.index("--ctx-size") + 1] == "2048"
    assert "--no-webui" in argv and "--offline" in argv
    cpu = measure.llama_server_argv("llama-server", "m.gguf", "d.gguf", 2048, 8, None, 3)
    index = cpu.index("--device")
    assert cpu[index:index + 9] == ["--device", "none", "--gpu-layers", "0", "--no-op-offload",
                                    "--spec-draft-device", "none", "--spec-draft-ngl", "0"]


def test_parse_server_log_splits_target_and_draft():
    facts = measure.parse_server_log(SERVER_LOG)
    assert facts["offloaded_layers"] == [41, 41] and facts["draft_offloaded_layers"] == [29, 29]
    assert facts["observed_context_tokens"] == 2048
    assert facts["device_buffers_mib"] == {"CUDA0": 9027.0}
    assert measure.parse_server_log(SERVER_LOG.split("0.00.994")[0])["draft_offloaded_layers"] is None


@pytest.mark.parametrize("draft,failure", [([29, 29], None), ([20, 29], "offload_incomplete"),
                                           (None, "offload_incomplete")])
def test_gpu_server_sample_needs_the_draft_fully_offloaded_too(draft, failure):
    sample = dict(_sample(offloaded=[41, 41]), draft_offloaded_layers=draft)
    assert measure.sample_failure(sample, 2048, gpu=True) == failure
    assert measure.sample_failure(sample, 2048) is None


def test_server_summary_reports_draft_acceptance_and_plain_summary_does_not():
    samples = [dict(_judged(gen=g), draft_offloaded_layers=[29, 29], draft_acceptance=a)
               for g, a in ((50.0, 0.4), (52.0, 0.5), (51.0, 0.45))]
    summary = measure.summarize_samples(samples)
    assert summary["draft_acceptance_median"] == 0.45 and summary["draft_acceptance_range"] == [0.4, 0.5]
    assert summary["draft_offloaded_layers"] == [29, 29] and summary["eval_tokens_per_second_median"] == 51.0
    assert "draft_acceptance_median" not in measure.summarize_samples([_judged()])


FAKE_SERVER = r'''
import json, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
LOG = {log!r}
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def reply(self, payload):
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        self.reply({{"status": "ok"}})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sys.stderr.write("request " + json.dumps(sorted(body.items())) + "\n")
        self.reply({{"content": " generated text", "timings": {{"prompt_n": 132, "prompt_ms": 400.0,
                    "prompt_per_second": 330.0, "predicted_n": 128, "predicted_ms": 1000.0,
                    "predicted_per_second": 128.0, "draft_n": 160, "draft_n_accepted": 96}}}})
server = HTTPServer(("127.0.0.1", 0), Handler)
signal.signal(signal.SIGTERM, lambda *_: sys.exit({code}))
sys.stderr.write(LOG + "srv  server_on_li: listening on http://127.0.0.1:%d\n" % server.server_port)
sys.stderr.flush()
server.serve_forever()
'''


@pytest.mark.parametrize("code,failure", [(0, None), (3, "exit_code")])
def test_run_once_serves_one_request_then_ends_the_server(tmp_path, code, failure):
    import sys

    script = tmp_path / "server.py"
    script.write_text(FAKE_SERVER.format(log=SERVER_LOG, code=code))
    sample = measure.run_once([sys.executable, "-I", str(script)], tmp_path, 30, lambda text: text, serve=True)
    assert sample["exit_code"] == code and sample["timed_out"] is False
    assert (sample["eval_runs"], sample["eval_tokens_per_second"], sample["prompt_tokens"]) == (128, 128.0, 132)
    assert (sample["draft_tokens"], sample["draft_accepted_tokens"], sample["draft_acceptance"]) == (160, 96, 0.6)
    assert sample["output_bytes"] == len(" generated text") and sample["observed_context_tokens"] == 2048
    assert sample["draft_offloaded_layers"] == [29, 29] and sample["load_ms"] is None
    assert measure.sample_failure(sample, 2048, gpu=True) == failure
    assert not (tmp_path / "stderr.txt").exists()


def test_run_once_server_that_never_listens_is_no_generation(tmp_path):
    import sys

    sample = measure.run_once([sys.executable, "-I", "-c", "import time; time.sleep(30)"], tmp_path, 1,
                              lambda text: text, serve=True)
    assert sample["timed_out"] is True and sample["eval_runs"] is None and sample["output_bytes"] == 0
