#!/usr/bin/env python3
"""Measure pinned models with a pinned runtime profile: llama.cpp b12110 (GGUF) or mlx-lm (MLX) (HW-05).

Development measurement only. For every selected model and context size this runs
``llama-completion`` with a fixed seed and prompt on the chosen backend (CPU:
``--device none --gpu-layers 0``; GPU: the profile's device with every layer
offloaded), and records exit code, peak resident memory of the llama process, device
buffer sizes, model load time, prompt/generation tokens per second and output bytes.
``--draft`` on a llama.cpp backend instead starts a one-shot ``llama-server`` (same
archive) per sample with that GGUF as speculative draft model on the same device, sends
one greedy raw-prompt request, records the server's own timings and stops it.
``--backend mlx`` instead installs the pinned MLX profile (standalone CPython plus its
verified wheel closure, installed offline) and runs ``python -m mlx_lm generate`` on the
MLX build of the same model (contracts/mlx-model-manifests.json), with the same JSON
shape plus mlx-lm's own peak memory figure.

Standard library only (psutil is used when installed, for physical core counts).
Runtime artifacts come from ``contracts/runtime-profiles.json`` (the same profiles the
server leases). The agent staging code is not imported, to stay stdlib-only, but the
same verification rules apply: HTTPS only, exact byte size and sha256 before use,
archive members confined to the extraction directory, extracted regular-file bytes
equal to each artifact's pinned installed size.

Results are machine-specific. Nothing here is valid for another machine; the output
JSON contains no paths or hostnames, only the operator-supplied machine label.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.parse import urlsplit
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ROOT / "contracts" / "runtime-profiles.json"
MLX_MANIFESTS = ROOT / "contracts" / "mlx-model-manifests.json"
SCHEMA_VERSION = "hw05-model-matrix-v1"
CHUNK = 1024 * 1024
BACKENDS = ("cpu", "metal", "cuda", "vulkan", "mlx")
# GGUF model id -> MLX build of the same model (contracts/mlx-model-manifests.json).
MLX_MODELS = {"qwen3-0.6b-q8_0": "qwen3-0-6b-mlx", "qwen3-1.7b-q4_k_m": "qwen3-1-7b-mlx",
              "smollm3-3b-q4_k_m": "smollm3-mlx", "qwen3-4b-q4_k_m": "qwen3-4b-mlx",
              "qwen3-8b-q4_k_m": "qwen3-8b-mlx", "qwen3-14b-q4_k_m": "qwen3-14b-mlx"}

# Sizes and sha256 match the Hugging Face API at the pinned revision; all Apache-2.0, ungated.
MODELS = [
    {"id": "qwen3-0.6b-q8_0", "repo": "ggml-org/Qwen3-0.6B-GGUF",
     "file": "Qwen3-0.6B-Q8_0.gguf", "revision": "afe8ad3577aa22500b3cd1c880f153b3b0e1cae8",
     "bytes": 804753632,
     "sha256": "361cc68159042c36ebff7715dc5a2e4612153e88f3e9c9c234820849d6dc9e1d"},
    {"id": "qwen3-1.7b-q4_k_m", "repo": "ggml-org/Qwen3-1.7B-GGUF",
     "file": "Qwen3-1.7B-Q4_K_M.gguf", "revision": "daeb8e2d528a760970442092f6bf1e55c3b659eb",
     "bytes": 1282439264,
     "sha256": "d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5"},
    {"id": "smollm3-3b-q4_k_m", "repo": "ggml-org/SmolLM3-3B-GGUF",
     "file": "SmolLM3-Q4_K_M.gguf", "revision": "4965cb60b150737b68a0408c36aeefb65078f894",
     "bytes": 1915305312,
     "sha256": "8334b850b7bd46238c16b0c550df2138f0889bf433809008cc17a8b05761863e"},
    {"id": "qwen3-4b-q4_k_m", "repo": "ggml-org/Qwen3-4B-GGUF",
     "file": "Qwen3-4B-Q4_K_M.gguf", "revision": "2f3b082b1356a6123f7ed71e65aea340da25d53c",
     "bytes": 2497280640,
     "sha256": "ab27b9bfa375a178d6cba48f3ad892b94b7739659dcc7aae8058ce0ffed6b328"},
    {"id": "qwen3-8b-q4_k_m", "repo": "Qwen/Qwen3-8B-GGUF",
     "file": "Qwen3-8B-Q4_K_M.gguf", "revision": "7c41481f57cb95916b40956ab2f0b139b296d974",
     "bytes": 5027783488,
     "sha256": "d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785"},
    {"id": "qwen3-14b-q4_k_m", "repo": "ggml-org/Qwen3-14B-GGUF",
     "file": "Qwen3-14B-Q4_K_M.gguf", "revision": "af3732ec4e23a1dfff21a0479cd3545ace763e38",
     "bytes": 9001753376,
     "sha256": "5ff1fe7a07aebc8d090682d01b17cf268a1b4680c6477050ce75a600aecb9efb"},
]
for _model in MODELS:
    _model["license"] = "apache-2.0"
    _model["url"] = ("https://huggingface.co/{repo}/resolve/{revision}/{file}"
                     .format(**_model))

# Fixed English prompt (~180 tokens) so prompt throughput is not a 4-token artefact.
PROMPT = (
    "The following is a short technical note about running language models on personal "
    "computers. Local inference keeps data on the device, avoids network latency and lets "
    "people experiment without an account. The main constraints are memory capacity, memory "
    "bandwidth and compute throughput. Model weights must fit in memory together with the "
    "key-value cache, whose size grows with the context length. Quantization reduces the "
    "number of bits per weight, which lowers memory use and often speeds up generation, at "
    "some cost in quality. Prompt processing is usually limited by compute, while token "
    "generation is usually limited by memory bandwidth. Choosing a model therefore means "
    "balancing quality, speed and the hardware that is actually available. In summary,"
)
CONTEXTS = (2048, 8192)
MAX_TOKENS = 128
SEED = 1
LLAMA_NOTES = ["CPU: --device none --gpu-layers 0; GPU: every layer on the device"
               " and a sample counts only when llama reports N/N layers offloaded",
               "weights are memory-mapped (llama.cpp default)",
               "peak_rss_bytes is ru_maxrss of the llama process (wait4)",
               "device_buffers_mib: llama's model+KV+compute buffers per device",
               "load_ms is llama.cpp's own 'load time' perf line",
               "summary: max peak RSS, median throughput over samples"]
MLX_NOTES = ["MLX: python -m mlx_lm generate on the Apple GPU (MLX default device), raw prompt"
             " (--ignore-chat-template, as llama's --no-conversation), --temp 0, fixed seed",
             "observed_context_tokens is the REQUESTED context, not an observation: mlx-lm reports no"
             " context size; it is passed as --max-kv-size and a sample counts only when prompt +"
             " generated tokens fit it (observed_context_source = requested_max_kv_size)",
             "peak_rss_bytes is ru_maxrss of the python process (wait4); mlx_peak_memory_bytes is"
             " mlx-lm's own 'Peak memory: X GB' (MLX allocator peak, unified memory, X * 1e9)",
             "memory need for unified memory: peak_rss_bytes_max + mlx_peak_memory_bytes (summary max)",
             "load_ms, buffers and offloaded_layers are not reported by mlx-lm (null)",
             "eval_runs is mlx-lm's generated token count; output_bytes counts the answer text only",
             "models[].sha256 is the MLX catalog checksum (canonical manifest digest), not a file hash",
             "speculative (runtime block): every run used that MLX draft model with --draft-model/"
             "--num-draft-tokens (greedy speculative decoding: same output as the target alone); the target"
             " equal to the draft is skipped; peak RSS and the MLX peak then cover both models",
             "summary: max peak RSS, median throughput over samples"]
SERVER_NOTES = ["speculative (runtime block): every sample is one llama-server process from the same pinned"
                " archive with --model-draft <draft GGUF> --spec-type draft-simple --spec-draft-n-max N,"
                " both models on the same device (CPU: none/0 layers; GPU: every layer of both), loopback"
                " port picked by the server, -np 1; the target equal to the draft is skipped",
                "one POST /completion per process: the raw prompt (as llama-completion --no-conversation),"
                " n_predict = max_tokens, temperature 0 (greedy), fixed seed, cache_prompt false; then"
                " SIGTERM and the server must exit 0",
                "prompt/eval figures are the server's response timings (prompt_n/prompt_per_second,"
                " predicted_n/predicted_per_second); draft_tokens/draft_accepted_tokens are draft_n/"
                "draft_n_accepted and draft_acceptance their ratio; load_ms is not reported (null)",
                "observed_context_tokens is llama-server's n_ctx_slot; on a GPU backend a sample counts only"
                " when the log shows N/N layers offloaded for the target AND for the draft"
                " (offloaded_layers, draft_offloaded_layers)",
                "peak_rss_bytes is ru_maxrss of the server process (both models); device_buffers_mib sums"
                " the buffers of both models"]

_NUMBER = r"([0-9]+(?:\.[0-9]+)?|inf|nan)"
_PERF = r"(?:common_perf_print|llama_perf_context_print):\s+"
_LOAD_RE = re.compile(_PERF + r"load time =\s*" + _NUMBER + r" ms")
_PROMPT_RE = re.compile(
    _PERF + r"prompt eval time =\s*" + _NUMBER + r" ms /\s*(\d+) tokens \(\s*"
    + _NUMBER + r" ms per token,\s*" + _NUMBER + r" tokens per second\)")
_EVAL_RE = re.compile(
    _PERF + r"eval time =\s*" + _NUMBER + r" ms /\s*(\d+) runs\s*\(\s*"
    + _NUMBER + r" ms per token,\s*" + _NUMBER + r" tokens per second\)")
_BUFFER_RE = re.compile(r"\b(\S+)\s+(model|KV|compute) buffer size =\s*([0-9.]+) MiB")
_CONTEXT_RE = re.compile(r"generate: n_ctx = ([0-9]+),")
_OFFLOAD_RE = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
# llama-server b12110: the loopback port it bound, the per-slot context, where the draft's load starts.
_LISTENING_RE = re.compile(r"listening on http://127\.0\.0\.1:([0-9]{1,5})\s")
_SLOT_CONTEXT_RE = re.compile(r"n_ctx_slot = ([0-9]+)")
_DRAFT_LOADING = "common_speculative_init_result: loading draft model"
SERVER_EXIT_GRACE = 30.0


class MeasureError(Exception):
    """Fatal setup failure (download, verification, platform)."""


def _float(text):
    value = float(text)
    return value if math.isfinite(value) else None


def parse_timings(log_text):
    """Parse llama.cpp perf and buffer lines; absent values stay None (unknown, not 0).

    model_buffer_by_type_mib separates file-backed mmap weights (CPU_Mapped) from
    anonymous copies such as CPU_REPACK, which the OS cannot drop under pressure.
    """
    result = {"load_ms": None, "prompt_ms": None, "prompt_tokens": None,
              "prompt_tokens_per_second": None, "eval_ms": None, "eval_runs": None,
              "eval_tokens_per_second": None, "model_buffer_mib": None,
              "model_buffer_by_type_mib": None, "kv_buffer_mib": None,
              "compute_buffer_mib": None, "observed_context_tokens": None,
              "offloaded_layers": None, "device_buffers_mib": None}
    if match := _OFFLOAD_RE.search(log_text):
        result["offloaded_layers"] = [int(match.group(1)), int(match.group(2))]
    # Same line the CPU runner checks: the context llama actually allocated.
    if match := _CONTEXT_RE.search(log_text):
        result["observed_context_tokens"] = int(match.group(1))
    if match := _LOAD_RE.search(log_text):
        result["load_ms"] = _float(match.group(1))
    if match := _PROMPT_RE.search(log_text):
        result.update(prompt_ms=_float(match.group(1)), prompt_tokens=int(match.group(2)),
                      prompt_tokens_per_second=_float(match.group(4)))
    if match := _EVAL_RE.search(log_text):
        result.update(eval_ms=_float(match.group(1)), eval_runs=int(match.group(2)),
                      eval_tokens_per_second=_float(match.group(4)))
    for device, kind, mib in _BUFFER_RE.findall(log_text):
        key = {"model": "model_buffer_mib", "KV": "kv_buffer_mib",
               "compute": "compute_buffer_mib"}[kind]
        result[key] = round((result[key] or 0.0) + float(mib), 2)
        if kind == "model":
            by_type = result["model_buffer_by_type_mib"] or {}
            by_type[device] = round(by_type.get(device, 0.0) + float(mib), 2)
            result["model_buffer_by_type_mib"] = by_type
        # Model + KV + compute per device (CPU, CPU_Mapped, MTL0, CUDA0, CUDA_Host, Vulkan0, ...).
        by_device = result["device_buffers_mib"] or {}
        by_device[device] = round(by_device.get(device, 0.0) + float(mib), 2)
        result["device_buffers_mib"] = by_device
    return result


MLX_SEPARATOR = "=" * 10
_MLX_PROMPT_RE = re.compile(r"^Prompt: (\d+) tokens, " + _NUMBER + r" tokens-per-sec$", re.MULTILINE)
_MLX_GENERATION_RE = re.compile(r"^Generation: (\d+) tokens, " + _NUMBER + r" tokens-per-sec$", re.MULTILINE)
_MLX_PEAK_RE = re.compile(r"^Peak memory: ([0-9]+(?:\.[0-9]+)?) GB$", re.MULTILINE)


def parse_mlx_output(stdout_text, context):
    """mlx-lm's own ``generate`` statistics in parse_timings' keys; absent values stay None.

    eval_runs is mlx-lm's generated token count. mlx-lm reports no load time, no buffers
    and no context size: observed_context_tokens is the REQUESTED --max-kv-size
    (observed_context_source says so); the context is honoured when prompt + generated
    tokens fit it (sample_failure). mlx_peak_memory_bytes is its "Peak memory: X GB"
    (mx.get_peak_memory() / 1e9, 3 decimals) times 1e9. output_bytes counts the answer
    text only, without mlx-lm's separators and statistics.
    """
    result = parse_timings("")
    end = stdout_text.rfind("\n" + MLX_SEPARATOR + "\n")
    answer = ""
    if stdout_text.startswith(MLX_SEPARATOR + "\n") and end >= len(MLX_SEPARATOR):
        answer = stdout_text[len(MLX_SEPARATOR) + 1:end]
    stats = stdout_text[end:] if end >= 0 else ""
    if match := _MLX_PROMPT_RE.search(stats):
        result.update(prompt_tokens=int(match.group(1)), prompt_tokens_per_second=_float(match.group(2)))
    if match := _MLX_GENERATION_RE.search(stats):
        result.update(eval_runs=int(match.group(1)), eval_tokens_per_second=_float(match.group(2)))
    peak = _MLX_PEAK_RE.search(stats)
    result.update(mlx_peak_memory_gb=float(peak.group(1)) if peak else None,
                  mlx_peak_memory_bytes=round(float(peak.group(1)) * 1e9) if peak else None,
                  observed_context_tokens=context, observed_context_source="requested_max_kv_size",
                  output_bytes=len(answer.encode("utf-8")))
    return result


def native_target(system=None, machine=None):
    system = platform.system() if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    os_name = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}.get(system)
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64",
            "amd64": "x86_64"}.get(machine)
    return os_name, arch


def _version_key(text):
    return tuple(int(part) for part in re.findall(r"\d+", text or "0"))


def select_runtime_profile(os_name, arch, backend="cpu", profile_id=None, table=None):
    """The pinned runtime profile for this platform and backend from contracts/runtime-profiles.json.

    Several GPU profiles may share a platform (CUDA 13 and 12); without ``profile_id`` the
    one with the highest minimum driver (newest toolkit) is used.
    """
    if table is None:
        table = json.loads(PROFILES.read_text(encoding="utf-8"))
    found = [p for p in table["profiles"]
             if p["platform"] == {"os": os_name, "architecture": arch}
             and p["runtime"]["backend"] == backend
             and (profile_id is None or p["id"] == profile_id)]
    if not found:
        raise MeasureError(f"no pinned {backend} runtime for {os_name}/{arch}")
    profile = max(found, key=lambda p: _version_key((p.get("accelerator") or {}).get("min_driver_version")))
    artifacts = []
    for artifact in [profile["artifact"], *profile.get("extra_artifacts", [])]:
        algorithm, _, digest = artifact["checksum"].partition(":")
        if algorithm != "sha256" or len(digest) != 64:
            raise MeasureError(f"{profile['id']} artifact checksum is not sha256")
        artifacts.append({"source": artifact["source"], "sha256": digest,
                          "download_bytes": artifact["download_bytes"],
                          "installed_bytes": artifact["installed_bytes"]})
    return {"profile_id": profile["id"], "name": profile["runtime"]["name"],
            "version": profile["runtime"]["version"],
            "backend": backend, "accelerator": profile.get("accelerator"),
            "artifacts": artifacts, "entrypoint": profile["entrypoint"],
            "source_revision": profile["runtime"]["source_revision"]}


def rss_bytes(ru_maxrss, system=None):
    """ru_maxrss is bytes on macOS and KiB on Linux (getrusage(2))."""
    system = platform.system() if system is None else system
    if system == "Darwin":
        return int(ru_maxrss)
    if system == "Linux":
        return int(ru_maxrss) * 1024
    raise MeasureError(f"ru_maxrss unit unknown on {system}")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def fetch(url, sha256, size, destination, timeout=60):
    """Download once into destination (or reuse it after rehash); return downloaded bytes."""
    destination = Path(destination)
    if destination.exists():
        if destination.stat().st_size == size and _sha256(destination) == sha256:
            return 0
        raise MeasureError(f"cached {destination.name} fails size/sha256; remove it")
    if urlsplit(url).scheme != "https":
        raise MeasureError("only HTTPS sources are allowed")
    partial = destination.with_name(destination.name + ".partial")
    digest, total = hashlib.sha256(), 0
    request = urllib.request.Request(url, headers={"User-Agent": "local-llm-compass-hw05"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, \
                open(partial, "xb") as output:
            if urlsplit(response.geturl()).scheme != "https":
                raise MeasureError("redirected to a non-HTTPS source")
            while block := response.read(CHUNK):
                total += len(block)
                if total > size:
                    raise MeasureError(f"{destination.name} larger than pinned size")
                digest.update(block)
                output.write(block)
        if total != size or digest.hexdigest() != sha256:
            raise MeasureError(f"{destination.name} fails size/sha256 verification")
        partial.rename(destination)
    finally:
        if partial.exists():
            partial.unlink()
    return total


def install_runtime(archives, pin, directory):
    """Extract each verified archive (main, then extras such as cudart) into one directory.

    tarfile's data filter confines members; each archive's regular-file bytes must equal its pin.
    """
    if not hasattr(tarfile, "data_filter"):
        raise MeasureError("Python lacks tarfile extraction filters (need >=3.9.17)")
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    for archive, artifact in zip(archives, pin["artifacts"], strict=True):
        with tarfile.open(archive) as bundle:
            members = bundle.getmembers()
            installed = sum(member.size for member in members if member.isfile())
            if installed != artifact["installed_bytes"]:
                raise MeasureError(f"{Path(archive).name}: installed bytes differ from the pin")
            bundle.extractall(directory, members=members, filter="data")
    executable = directory / pin["entrypoint"]
    if not executable.is_file():
        raise MeasureError("runtime entrypoint missing after extraction")
    return executable


def install_mlx_runtime(archives, pin, directory, timeout=900):
    """Extract the verified CPython archive, then pip-install the verified wheels into it offline.

    ``archives`` are the fetched (size/sha256-verified) files: the interpreter archive, then
    every wheel under its published file name. pip runs with --no-index --no-deps
    --require-hashes on exactly those files, so nothing else can be installed.
    """
    if not hasattr(tarfile, "data_filter"):
        raise MeasureError("Python lacks tarfile extraction filters (need >=3.9.17)")
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    with tarfile.open(archives[0]) as bundle:
        members = bundle.getmembers()
        if sum(member.size for member in members if member.isfile()) != pin["artifacts"][0]["installed_bytes"]:
            raise MeasureError(f"{Path(archives[0]).name}: installed bytes differ from the pin")
        bundle.extractall(directory, members=members, filter="data")
    python = directory / pin["entrypoint"]
    if not python.is_file():
        raise MeasureError("runtime entrypoint missing after extraction")
    requirements = directory / "requirements.txt"
    requirements.write_text("".join(f"{wheel} --hash=sha256:{artifact['sha256']}\n"
                                    for wheel, artifact in zip(archives[1:], pin["artifacts"][1:], strict=True)),
                            encoding="utf-8")
    try:
        subprocess.run([str(python), "-I", "-m", "pip", "install", "--isolated", "--no-index", "--no-deps",
                        "--require-hashes", "--only-binary", ":all:", "--no-cache-dir",
                        "--disable-pip-version-check", "--no-warn-script-location", "--no-input",
                        "-r", str(requirements)],
                       capture_output=True, timeout=timeout, check=True, env=mlx_environment(directory))
    except (OSError, subprocess.SubprocessError):
        raise MeasureError("offline install of the pinned wheels failed") from None
    return python


def mlx_environment(directory):
    """Offline Hugging Face libraries; ``python -I`` already ignores PYTHON* variables and user site."""
    environment = dict(os.environ)
    environment.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                       HF_HOME=str(Path(directory) / "hf-home"))
    return environment


def mlx_model(model, table=None):
    """The MLX manifest entry for a GGUF model id (same model, MLX build)."""
    if table is None:
        table = json.loads(MLX_MANIFESTS.read_text(encoding="utf-8"))
    wanted = MLX_MODELS.get(model["id"])
    entry = next((item for item in table["manifests"] if item["model_id"] == wanted), None)
    if entry is None:
        raise MeasureError(f"no pinned MLX build of {model['id']}")
    return entry


def runtime_environment(directory, system=None):
    """Linux: put every extracted directory holding shared libraries on LD_LIBRARY_PATH."""
    system = platform.system() if system is None else system
    environment = dict(os.environ)
    if system == "Linux":
        found = sorted({str(path.parent) for path in Path(directory).rglob("*.so*") if path.is_file()})
        if found:
            environment["LD_LIBRARY_PATH"] = ":".join(
                found + [item for item in [environment.get("LD_LIBRARY_PATH")] if item])
    return environment


def physical_cores(system=None):
    system = platform.system() if system is None else system
    try:
        import psutil
        count = psutil.cpu_count(logical=False)
        if count:
            return count
    except ImportError:
        pass
    if system == "Darwin":
        value = _command(["sysctl", "-n", "hw.physicalcpu"])
        return int(value) if value and value.isdigit() else None
    if system == "Linux":
        cores = set()
        for topology in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/topology"):
            try:
                cores.add(((topology / "physical_package_id").read_text().strip(),
                           (topology / "core_id").read_text().strip()))
            except OSError:
                continue
        return len(cores) or None
    return None


def default_threads(host, system=None):
    """CPU threads as the agent runs jobs: macOS top-tier cores (hw.perflevel0), else physical cores."""
    system = platform.system() if system is None else system
    if system == "Darwin":
        value = _command(["sysctl", "-n", "hw.perflevel0.physicalcpu"])
        if value and value.isdigit() and int(value) > 0:
            return int(value)
    return host["physical_cores"]


def _command(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=10,
                              check=True).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def host_facts():
    system = platform.system()
    cpu = ram = None
    if system == "Darwin":
        cpu = _command(["sysctl", "-n", "machdep.cpu.brand_string"])
        memsize = _command(["sysctl", "-n", "hw.memsize"])
        ram = int(memsize) if memsize and memsize.isdigit() else None
        version = platform.mac_ver()[0] or None
    else:
        version = platform.release() or None
        try:
            info = Path("/proc/cpuinfo").read_text(errors="replace")
            names = re.findall(r"^model name\s*:\s*(.+)$", info, re.MULTILINE)
            cpu = names[0].strip() if names else None
        except OSError:
            pass
        if cpu is None:
            lscpu = _command(["lscpu"]) or ""
            names = re.findall(r"^Model name:\s*(.+)$", lscpu, re.MULTILINE)
            cpu = names[0].strip() if names else None
        try:
            meminfo = Path("/proc/meminfo").read_text()
            match = re.search(r"^MemTotal:\s+(\d+) kB", meminfo, re.MULTILINE)
            ram = int(match.group(1)) * 1024 if match else None
        except OSError:
            pass
    os_name, arch = native_target()
    return {"os": os_name, "os_version": version, "architecture": arch, "cpu_model": cpu,
            "physical_cores": physical_cores(system), "logical_cpus": os.cpu_count(),
            "ram_total_bytes": ram, "python": platform.python_version()}


def llama_argv(executable, model_path, prompt_path, context, threads, device=None):
    """CPU when ``device`` is None; otherwise every layer on that llama.cpp device (MTL0, CUDA0, ...)."""
    batch = str(min(context, 512))
    placement = (["--device", "none", "--gpu-layers", "0", "--no-op-offload"] if device is None
                 else ["--device", device, "--gpu-layers", "999"])
    return [str(executable), "--model", str(model_path), "--file", str(prompt_path),
            "--n-predict", str(MAX_TOKENS), "--ctx-size", str(context),
            "--batch-size", batch, "--ubatch-size", batch, "--log-verbosity", "4",
            "--threads", str(threads), "--threads-batch", str(threads),
            "--seed", str(SEED), *placement, "--fit", "off", "--offline", "--no-conversation",
            "--no-display-prompt", "--simple-io", "--no-warmup", "--no-escape"]


def mlx_argv(python, model_dir, context, draft_dir=None, num_draft_tokens=3):
    """Greedy, seeded mlx-lm generation of MAX_TOKENS on the raw prompt (stdin), KV cache = context.

    --ignore-chat-template matches llama_argv's --no-conversation: both measure the raw prompt.
    ``draft_dir`` adds speculative decoding with that MLX draft model.
    """
    argv = [str(python), "-I", "-m", "mlx_lm", "generate", "--model", str(model_dir), "--prompt", "-",
            "--ignore-chat-template", "--max-tokens", str(MAX_TOKENS), "--temp", "0",
            "--seed", str(SEED), "--max-kv-size", str(context)]
    if draft_dir is not None:
        argv += ["--draft-model", str(draft_dir), "--num-draft-tokens", str(num_draft_tokens)]
    return argv


def _load_average():
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def llama_server_argv(executable, model_path, draft_path, context, threads, device=None, num_draft_tokens=3):
    """One-shot llama-server: target + draft on the same placement as llama_argv, loopback, port 0."""
    batch = str(min(context, 512))
    placement = (["--device", "none", "--gpu-layers", "0", "--no-op-offload",
                  "--spec-draft-device", "none", "--spec-draft-ngl", "0"] if device is None
                 else ["--device", device, "--gpu-layers", "999", "--spec-draft-device", device,
                       "--spec-draft-ngl", "999"])
    return [str(executable), "--model", str(model_path), "--model-draft", str(draft_path),
            "--spec-type", "draft-simple", "--spec-draft-n-max", str(num_draft_tokens),
            "--ctx-size", str(context), "--parallel", "1", "--batch-size", batch, "--ubatch-size", batch,
            "--log-verbosity", "4", "--log-colors", "off", "--threads", str(threads),
            "--threads-batch", str(threads), "--seed", str(SEED), *placement, "--fit", "off", "--offline",
            "--host", "127.0.0.1", "--port", "0", "--no-webui", "--no-slots", "--cache-ram", "0"]


def parse_server_log(log_text):
    """parse_timings' log facts for a llama-server run, split at the draft model's load.

    observed_context_tokens is n_ctx_slot (the context one request gets); offloaded_layers is
    the target's offload line and draft_offloaded_layers the draft's. Rates come from the
    response timings instead (server_exchange); llama-server prints no load time.
    """
    target, marker, draft = log_text.partition(_DRAFT_LOADING)
    result = parse_timings(log_text)
    offload = _OFFLOAD_RE.search(target)
    result["offloaded_layers"] = [int(offload.group(1)), int(offload.group(2))] if offload else None
    offload = _OFFLOAD_RE.search(draft) if marker else None
    result["draft_offloaded_layers"] = [int(offload.group(1)), int(offload.group(2))] if offload else None
    match = _SLOT_CONTEXT_RE.search(log_text)
    result["observed_context_tokens"] = int(match.group(1)) if match else None
    return result


def server_exchange(pid, stderr_path, deadline, exited):
    """Wait for the server's port and /health, POST one greedy raw-prompt /completion, then end it.

    ``exited`` is set by the caller once wait4 reaped the server (this thread never reaps).
    The server gets SIGTERM, then SIGKILL if still running after SERVER_EXIT_GRACE seconds.
    Returns the measured facts (empty when the server never answered with a generation).
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    facts = {}
    try:
        port = None
        while time.monotonic() < deadline and not exited.is_set():
            if port is None:
                match = _LISTENING_RE.search(stderr_path.read_text(encoding="utf-8", errors="replace"))
                port = int(match.group(1)) if match else None
            if port is not None:
                try:
                    with opener.open(f"http://127.0.0.1:{port}/health", timeout=5) as reply:
                        if reply.status == 200:
                            break
                except OSError:  # 503 while loading, connection refused before listening
                    pass
            time.sleep(0.1)
        else:
            return facts
        body = json.dumps({"prompt": PROMPT, "n_predict": MAX_TOKENS, "temperature": 0, "seed": SEED,
                           "cache_prompt": False, "stream": False}).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{port}/completion", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with opener.open(request, timeout=max(1.0, deadline - time.monotonic())) as reply:
            payload = json.loads(reply.read())
        timings = payload["timings"]

        def rate(key):  # 2 decimals, as llama.cpp prints its own perf lines
            value = timings.get(key)
            return round(value, 2) if isinstance(value, (int, float)) and math.isfinite(value) else None

        drafted, accepted = timings.get("draft_n"), timings.get("draft_n_accepted")
        facts = {"prompt_ms": rate("prompt_ms"), "prompt_tokens": timings.get("prompt_n"),
                 "prompt_tokens_per_second": rate("prompt_per_second"),
                 "eval_ms": rate("predicted_ms"), "eval_runs": timings.get("predicted_n"),
                 "eval_tokens_per_second": rate("predicted_per_second"),
                 "draft_tokens": drafted, "draft_accepted_tokens": accepted,
                 "draft_acceptance": round(accepted / drafted, 4) if drafted else None,
                 "output_bytes": len(payload["content"].encode("utf-8"))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        facts = {}
    finally:
        for signum in (signal.SIGTERM, signal.SIGKILL):
            if exited.is_set():
                break
            try:
                os.killpg(pid, signum)
            except ProcessLookupError:
                break
            if signum == signal.SIGTERM:
                exited.wait(SERVER_EXIT_GRACE)
    return facts


def run_once(argv, workdir, timeout, redact, environment=None, stdin_path=None, parse_stdout=None, serve=False):
    """Run the runtime in its own session; wait4 gives this child's own rusage.

    llama.cpp facts come from its stderr log; ``parse_stdout(text)`` (mlx-lm) reads them
    from stdout instead and may set output_bytes to the answer alone. ``serve`` treats the
    process as a one-shot llama-server: server_exchange talks to it, then ends it with
    SIGTERM (SIGKILL after SERVER_EXIT_GRACE); the facts are the log's plus its timings.
    """
    stdout_path, stderr_path = workdir / "stdout.txt", workdir / "stderr.txt"
    load_before = _load_average()
    started = time.monotonic()
    timed_out = threading.Event()
    exited, served = threading.Event(), {}
    with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err, \
            open(stdin_path or os.devnull, "rb") as stdin:
        process = subprocess.Popen(argv, stdin=stdin, stdout=out, stderr=err,
                                   cwd=workdir, start_new_session=True, env=environment)

        def kill(expired=True):
            if expired:
                timed_out.set()
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        timer = threading.Timer(timeout, kill)
        timer.start()
        exchange = None
        if serve:
            exchange = threading.Thread(target=lambda: served.update(
                server_exchange(process.pid, stderr_path, started + timeout, exited)), daemon=True)
            exchange.start()
        try:
            _pid, status, usage = os.wait4(process.pid, 0)
        except BaseException:
            # Interrupted (Ctrl-C/SIGTERM): never leave the session-detached llama running.
            kill(expired=False)
            os.waitpid(process.pid, 0)
            process.returncode = -signal.SIGKILL
            raise
        finally:
            timer.cancel()
            exited.set()
            if exchange is not None:
                exchange.join()
        process.returncode = os.waitstatus_to_exitcode(status)
    wall = time.monotonic() - started
    log = stderr_path.read_text(encoding="utf-8", errors="replace")
    result = {"exit_code": process.returncode, "timed_out": timed_out.is_set(),
              "wall_seconds": round(wall, 3),
              "peak_rss_bytes": rss_bytes(usage.ru_maxrss),
              "user_cpu_seconds": round(usage.ru_utime, 3),
              "system_cpu_seconds": round(usage.ru_stime, 3),
              "output_bytes": stdout_path.stat().st_size,
              # 1-minute system load before the run; includes unrelated host activity.
              "load_average_1m_before": load_before}
    if serve:
        result.update(parse_server_log(log))
        result.update(served or {"output_bytes": 0})
    else:
        result.update(parse_timings(log) if parse_stdout is None else
                      parse_stdout(stdout_path.read_text(encoding="utf-8", errors="replace")))
    if process.returncode != 0 or timed_out.is_set():
        tail = [line for line in log.splitlines() if line.strip()][-8:]
        result["error_tail"] = [redact(line) for line in tail]
    stdout_path.unlink()
    stderr_path.unlink()
    return result


def _median(values):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    middle = len(values) // 2
    if len(values) % 2:
        return values[middle]
    return round((values[middle - 1] + values[middle]) / 2, 2)


def sample_failure(sample, context, gpu=False, mlx=False):
    """Why a sample is not evidence for `context`; None when it is.

    A run counts only if it exited 0 in time, llama reported the requested
    context, it generated tokens and, on a GPU backend, every layer was offloaded
    (a llama-server sample with a draft model: every layer of the target and of the draft).
    mlx-lm reports neither context nor offload: an MLX run (on the GPU by construction)
    counts when prompt + generated tokens fit the requested --max-kv-size.
    """
    if sample["timed_out"]:
        return "timed_out"
    if sample["exit_code"] != 0:
        return "exit_code"
    if sample.get("observed_context_tokens") is None:
        return "context_unobserved"
    if sample["observed_context_tokens"] != context:
        return "context_mismatch"
    if not sample.get("eval_runs") or not sample.get("output_bytes"):
        return "no_generation"
    if mlx:
        if sample.get("prompt_tokens") is None or sample["prompt_tokens"] + sample["eval_runs"] > context:
            return "context_exceeded"
    elif gpu:
        for key in ("offloaded_layers", "draft_offloaded_layers") if "draft_offloaded_layers" in sample else (
                "offloaded_layers",):
            layers = sample.get(key)
            if not layers or layers[0] != layers[1] or layers[1] == 0:
                return "offload_incomplete"
    return None


def summarize_samples(samples):
    """Worst-case memory, median throughput; None when no sample reported a value."""
    ok = [sample for sample in samples if sample.get("failure") is None]
    rss = [sample["peak_rss_bytes"] for sample in ok]
    summary = {"samples": len(samples), "succeeded": len(ok),
               "peak_rss_bytes_max": max(rss) if rss else None,
               "peak_rss_bytes_min": min(rss) if rss else None}
    for key in ("load_ms", "prompt_tokens_per_second", "eval_tokens_per_second",
                "wall_seconds", "load_average_1m_before"):
        values = [sample.get(key) for sample in ok if sample.get(key) is not None]
        summary[key + "_median"] = _median(values)
        summary[key + "_range"] = [min(values), max(values)] if values else None
    for key in ("model_buffer_mib", "model_buffer_by_type_mib", "kv_buffer_mib",
                "compute_buffer_mib", "output_bytes", "observed_context_tokens",
                "offloaded_layers", "device_buffers_mib"):
        distinct = []
        for sample in ok:
            if sample.get(key) not in distinct:
                distinct.append(sample.get(key))
        # One value when every sample agrees (expected: fixed seed and allocations).
        summary[key] = distinct[0] if len(distinct) == 1 else (distinct or None)
    if any("mlx_peak_memory_bytes" in sample for sample in samples):
        # Unified memory: the MLX allocator's own peak, next to the process peak RSS.
        peaks = [sample["mlx_peak_memory_bytes"] for sample in ok if sample.get("mlx_peak_memory_bytes")]
        summary["mlx_peak_memory_bytes"] = max(peaks) if peaks else None
    if any("draft_offloaded_layers" in sample for sample in samples):
        # llama-server with a draft model: how much of the draft the target accepted, and its offload.
        values = [sample.get("draft_acceptance") for sample in ok if sample.get("draft_acceptance") is not None]
        summary["draft_acceptance_median"] = _median(values)
        summary["draft_acceptance_range"] = [min(values), max(values)] if values else None
        distinct = []
        for sample in ok:
            if sample.get("draft_offloaded_layers") not in distinct:
                distinct.append(sample.get("draft_offloaded_layers"))
        summary["draft_offloaded_layers"] = distinct[0] if len(distinct) == 1 else (distinct or None)
    return summary


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", required=True,
                        help="machine label recorded in the output (no hostnames)")
    parser.add_argument("--models", default="all",
                        help="comma-separated model ids, or 'all': "
                        + ", ".join(model["id"] for model in MODELS))
    parser.add_argument("--contexts", default=",".join(map(str, CONTEXTS)))
    parser.add_argument("--threads", type=int, default=None,
                        help="default: physical cores of the fastest core tier (macOS hw.perflevel0), "
                        "else physical cores; the agent's job default")
    parser.add_argument("--cache", type=Path, default=None,
                        help="persistent download cache; default: temporary, removed at exit")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=900.0, help="per run, seconds")
    parser.add_argument("--repeats", type=int, default=3,
                        help="runs per model and context (default 3)")
    parser.add_argument("--delete-models", action="store_true",
                        help="delete each model from the cache after measuring it")
    parser.add_argument("--backend", choices=BACKENDS, default="cpu",
                        help="runtime profile backend (GPU backends offload every layer)")
    parser.add_argument("--profile", default=None,
                        help="exact runtime profile id (default: newest for the backend)")
    parser.add_argument("--draft", default=None,
                        help="model id of the speculative draft model for every run: its MLX build on mlx,"
                        " else that GGUF through a one-shot llama-server")
    parser.add_argument("--num-draft-tokens", type=int, default=3, help="--draft only: tokens per draft (1..8)")
    return parser.parse_args(argv)


def select_models(spec):
    if spec == "all":
        return list(MODELS)
    wanted = [item.strip() for item in spec.split(",") if item.strip()]
    known = {model["id"]: model for model in MODELS}
    unknown = [item for item in wanted if item not in known]
    if unknown or not wanted:
        raise MeasureError("unknown model ids: " + ", ".join(unknown or ["<empty>"]))
    return [known[item] for item in wanted]


def mlx_model_record(model, entry):
    """Report entry of an MLX model: sha256 is its catalog checksum (canonical manifest digest)."""
    canonical = json.dumps({"repo": entry["repo"], "revision": entry["revision"],
                            "files": [{key: item[key] for key in ("path", "checksum", "size_bytes")}
                                      for item in entry["files"]]}, sort_keys=True, separators=(",", ":"))
    return {"id": entry["model_id"], "gguf_model": model["id"], "repo": entry["repo"],
            "revision": entry["revision"], "files": len(entry["files"]),
            "bytes": sum(item["size_bytes"] for item in entry["files"]),
            "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(), "license": model["license"]}


def fetch_mlx_model(entry, cache):
    """Fetch every manifest file (size/sha256-verified) into one model directory; return (dir, bytes)."""
    directory = cache / f"{entry['model_id']}-{entry['revision'][:12]}"
    got = 0
    for item in entry["files"]:
        destination = directory / item["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        algorithm, _, digest = item["checksum"].partition(":")
        if algorithm != "sha256":
            raise MeasureError(f"{item['path']} checksum is not sha256")
        got += fetch(item["source"], digest, item["size_bytes"], destination)
    return directory, got


def main(argv=None):
    args = parse_args(argv)
    started = time.monotonic()
    models = select_models(args.models)
    contexts = [int(item) for item in args.contexts.split(",")]
    os_name, arch = native_target()
    pin = select_runtime_profile(os_name, arch, args.backend, args.profile)
    mlx = args.backend == "mlx"
    manifests = {model["id"]: mlx_model(model) for model in models} if mlx else {}
    if args.draft is not None and not 1 <= args.num_draft_tokens <= 8:
        raise MeasureError("--draft needs --num-draft-tokens 1..8")
    draft = None
    if args.draft is not None:
        draft = mlx_model({"id": args.draft}) if mlx else select_models(args.draft)[0]
    server = draft is not None and not mlx
    device = (pin["accelerator"] or {}).get("device") if args.backend != "cpu" else None
    if args.backend != "cpu" and not device:
        raise MeasureError(f"{pin['profile_id']} names no accelerator device")
    host = host_facts()
    # mlx-lm schedules its own GPU work; it takes no thread count.
    threads = None if mlx else args.threads or default_threads(host)
    if not threads and not mlx:
        raise MeasureError("physical core count unknown; pass --threads")
    if args.repeats < 1:
        raise MeasureError("--repeats must be at least 1")
    temporary = args.cache is None
    cache = Path(tempfile.mkdtemp(prefix="hw05-models-")) if temporary else args.cache
    cache.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="hw05-run-"))

    def redact(text):
        for private, label in ((str(cache.resolve()), "<cache>"), (str(cache), "<cache>"),
                               (str(work.resolve()), "<work>"), (str(work), "<work>"),
                               (str(Path.home()), "<home>")):
            text = text.replace(private, label)
        return text

    downloaded = reused = 0
    results = []

    def write_report(complete):
        """Atomic rewrite after every model: an interrupted run keeps what it measured."""
        report = {
            "schema_version": SCHEMA_VERSION,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "scope": "development measurement on the labelled machine only; not valid for others",
            "machine_label": args.label,
            "complete": complete,
            "host": host,
            "runtime": {"name": pin["name"], "version": pin["version"], "profile_id": pin["profile_id"],
                        "backend": pin["backend"], "device": device,
                        "source": pin["artifacts"][0]["source"], "sha256": pin["artifacts"][0]["sha256"],
                        "extra_artifacts": [{"source": a["source"], "sha256": a["sha256"]}
                                            for a in pin["artifacts"][1:]],
                        "source_revision": pin["source_revision"],
                        "executable": "python -m mlx_lm generate" if mlx else "llama-server" if server
                        else "llama-completion",
                        "speculative": None if draft is None else {
                            "draft_model_id": draft["model_id"], "draft_model": args.draft,
                            "draft_sha256": mlx_model_record({"id": args.draft, "license": "apache-2.0"},
                                                             draft)["sha256"],
                            "num_draft_tokens": args.num_draft_tokens} if mlx else {
                            "draft_model_id": draft["id"], "draft_model": args.draft, "draft_sha256": draft["sha256"],
                            "num_draft_tokens": args.num_draft_tokens, "type": "draft-simple"}},
            "parameters": {"threads": threads, "max_tokens": MAX_TOKENS, "seed": SEED,
                           "contexts": contexts, "repeats": args.repeats, "prompt_sha256":
                           hashlib.sha256(PROMPT.encode()).hexdigest(),
                           "argv_first_context": (["python"] + mlx_argv(
                               "python", "<model dir>", contexts[0], None if draft is None else "<draft dir>",
                               args.num_draft_tokens)[1:]
                                                  if mlx else ["llama-server"] + llama_server_argv(
                                                      "llama-server", "<model.gguf>", "<draft.gguf>", contexts[0],
                                                      threads, device, args.num_draft_tokens)[1:]
                                                  if server else ["llama-completion"] + llama_argv(
                                                      "llama-completion", "<model.gguf>", "<prompt.txt>",
                                                      contexts[0], threads, device)[1:]),
                           "notes": MLX_NOTES if mlx else LLAMA_NOTES + SERVER_NOTES if server else LLAMA_NOTES},
            "models": [mlx_model_record(model, manifests[model["id"]]) if mlx else
                       {key: model[key] for key in ("id", "repo", "file", "revision", "bytes", "sha256", "license")}
                       for model in models],
            "results": results,
            "totals": {"downloaded_bytes": downloaded, "cache_reused_model_bytes": reused,
                       "wall_seconds": round(time.monotonic() - started, 1)},
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        partial = args.output.with_name(args.output.name + ".partial")
        partial.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        partial.replace(args.output)

    try:
        archives = []
        for artifact in pin["artifacts"]:
            archives.append(cache / Path(urlsplit(artifact["source"]).path).name)
            downloaded += fetch(artifact["source"], artifact["sha256"], artifact["download_bytes"],
                                archives[-1])
        if mlx:
            executable = install_mlx_runtime(archives, pin, work / "runtime")
            environment = mlx_environment(work / "runtime")
        else:
            executable = install_runtime(archives, pin, work / "runtime")
            environment = runtime_environment(work / "runtime")
            if server:
                executable = executable.with_name("llama-server")
                if not executable.is_file():
                    raise MeasureError("llama-server missing from the pinned runtime archive")
        prompt_path = work / "prompt.txt"
        prompt_path.write_text(PROMPT, encoding="utf-8")
        draft_path = None
        if draft is not None:
            if mlx:
                draft_path, got = fetch_mlx_model(draft, cache)
            else:
                draft_path = cache / f"{draft['id']}-{draft['sha256'][:12]}.gguf"
                got = fetch(draft["url"], draft["sha256"], draft["bytes"], draft_path)
            downloaded += got
        for model in models:
            # MLX matrices name models by their MLX catalog id (results[].model == models[].id).
            label = manifests[model["id"]]["model_id"] if mlx else model["id"]
            if draft is not None and model["id"] == args.draft:
                results.append({"model": label, "skipped": "target is the draft model", "runs": []})
                continue
            fetch_started = time.monotonic()
            size = sum(item["size_bytes"] for item in manifests[model["id"]]["files"]) if mlx else model["bytes"]
            try:
                if mlx:
                    model_path, got = fetch_mlx_model(manifests[model["id"]], cache)
                else:
                    model_path = cache / f"{model['id']}-{model['sha256'][:12]}.gguf"
                    got = fetch(model["url"], model["sha256"], model["bytes"], model_path)
            except (MeasureError, OSError) as error:
                results.append({"model": label, "error": redact(str(error))})
                continue
            downloaded += got
            reused += size if got == 0 else 0
            entry = {"model": label, "downloaded_bytes": got, "cache_hit": got == 0,
                     "fetch_seconds": round(time.monotonic() - fetch_started, 1), "runs": []}
            for context in contexts:
                samples = []
                for repeat in range(1, args.repeats + 1):
                    print(f"[measure] {label} ctx={context} #{repeat}",
                          file=sys.stderr, flush=True)
                    if mlx:
                        sample = run_once(mlx_argv(executable, model_path, context, draft_path,
                                                   args.num_draft_tokens), work, args.timeout,
                                          redact, environment, stdin_path=prompt_path,
                                          parse_stdout=lambda text, context=context: parse_mlx_output(
                                              text, context))
                    elif server:
                        sample = run_once(llama_server_argv(executable, model_path, draft_path, context, threads,
                                                            device, args.num_draft_tokens),
                                          work, args.timeout, redact, environment, serve=True)
                    else:
                        sample = run_once(llama_argv(executable, model_path, prompt_path, context, threads,
                                                     device),
                                          work, args.timeout, redact, environment)
                    sample["failure"] = sample_failure(sample, context, gpu=device is not None, mlx=mlx)
                    samples.append(sample)
                entry["runs"].append({"context_tokens": context,
                                      "summary": summarize_samples(samples),
                                      "samples": samples})
            results.append(entry)
            write_report(complete=False)
            if args.delete_models:
                if mlx:
                    shutil.rmtree(model_path)
                else:
                    model_path.unlink()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if temporary:
            shutil.rmtree(cache, ignore_errors=True)
    write_report(complete=True)
    failed = [item for item in results if "error" in item
              or any(run["summary"]["succeeded"] != run["summary"]["samples"]
                     for run in item.get("runs", []))]
    return 1 if failed else 0


if __name__ == "__main__":
    # Turn SIGTERM into SystemExit so run_once and main's cleanup still run.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
    try:
        sys.exit(main())
    except MeasureError as error:
        print(f"measure_models: {error}", file=sys.stderr)
        sys.exit(2)
