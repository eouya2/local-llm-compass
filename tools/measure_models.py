#!/usr/bin/env python3
"""Measure pinned GGUF models with the pinned llama.cpp b12110 CPU runtime (HW-05).

Development measurement only. For every selected model and context size this runs
``llama-completion`` CPU-only (``--device none --gpu-layers 0``) with a fixed seed and
prompt, and records exit code, peak resident memory of the llama process, model load
time, prompt/generation tokens per second and output bytes.

Standard library only (psutil is used when installed, for physical core counts).
The agent download/staging code (``compass_agent.model_cache``/``runner_artifacts``)
is deliberately not reused: its public entry points enforce the 1 GiB development
artifact cap (``runner_contract.MAX_ARTIFACT_BYTES``) that these models exceed, and it
imports jsonschema. This tool keeps the same pins and the same verification rules:
HTTPS only, exact byte size and sha256 before use, archive members confined to the
extraction directory, extracted regular-file bytes equal to the pinned installed size.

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
EXAMPLES = ROOT / "agent" / "examples"
SCHEMA_VERSION = "hw05-model-matrix-v1"
CHUNK = 1024 * 1024

# (os, architecture) -> pinned b12110 runner example holding the runtime archive pin.
RUNTIME_EXAMPLES = {
    ("macos", "aarch64"): "cpu-smoke-b12110-macos-arm64.json",
    ("linux", "aarch64"): "cpu-smoke-b12110-linux-arm64.json",
    ("linux", "x86_64"): "cpu-smoke-b12110-linux-x64.json",
}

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
              "compute_buffer_mib": None}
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
    return result


def native_target(system=None, machine=None):
    system = platform.system() if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    os_name = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}.get(system)
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64",
            "amd64": "x86_64"}.get(machine)
    return os_name, arch


def select_runtime_pin(os_name, arch, examples_dir=EXAMPLES):
    """Return the pinned runtime artifact for this platform from the runner examples."""
    name = RUNTIME_EXAMPLES.get((os_name, arch))
    if name is None:
        raise MeasureError(f"no pinned b12110 runtime for {os_name}/{arch}")
    spec = json.loads((Path(examples_dir) / name).read_text(encoding="utf-8"))
    runtime = spec["runtime_artifact"]
    if (runtime["os"], runtime["architecture"]) != (os_name, arch):
        raise MeasureError(f"{name} does not pin {os_name}/{arch}")
    algorithm, _, digest = runtime["checksum"].partition(":")
    if algorithm != "sha256" or len(digest) != 64:
        raise MeasureError(f"{name} runtime checksum is not sha256")
    return {"version": runtime["version"], "source": runtime["source"], "sha256": digest,
            "download_bytes": runtime["download_bytes"],
            "installed_bytes": runtime["installed_bytes"],
            "entrypoint": spec["runtime_environment"]["entrypoint"],
            "source_revision": spec["build"]["source_revision"],
            "example": name}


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


def install_runtime(archive, pin, directory):
    """Extract the verified archive with tarfile's data filter; check installed bytes."""
    if not hasattr(tarfile, "data_filter"):
        raise MeasureError("Python lacks tarfile extraction filters (need >=3.9.17)")
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        installed = sum(member.size for member in members if member.isfile())
        if installed != pin["installed_bytes"]:
            raise MeasureError("runtime archive installed bytes differ from the pin")
        bundle.extractall(directory, members=members, filter="data")
    executable = directory / pin["entrypoint"]
    if not executable.is_file():
        raise MeasureError("runtime entrypoint missing after extraction")
    return executable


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


def llama_argv(executable, model_path, prompt_path, context, threads):
    batch = str(min(context, 512))
    return [str(executable), "--model", str(model_path), "--file", str(prompt_path),
            "--n-predict", str(MAX_TOKENS), "--ctx-size", str(context),
            "--batch-size", batch, "--ubatch-size", batch, "--log-verbosity", "4",
            "--threads", str(threads), "--threads-batch", str(threads),
            "--seed", str(SEED), "--device", "none", "--gpu-layers", "0",
            "--no-op-offload", "--fit", "off", "--offline", "--no-conversation",
            "--no-display-prompt", "--simple-io", "--no-warmup", "--no-escape"]


def _load_average():
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def run_once(argv, workdir, timeout, redact):
    """Run llama in its own session; wait4 gives this child's own rusage."""
    stdout_path, stderr_path = workdir / "stdout.txt", workdir / "stderr.txt"
    load_before = _load_average()
    started = time.monotonic()
    timed_out = threading.Event()
    with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   cwd=workdir, start_new_session=True)

        def kill(expired=True):
            if expired:
                timed_out.set()
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        timer = threading.Timer(timeout, kill)
        timer.start()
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
    result.update(parse_timings(log))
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


def summarize_samples(samples):
    """Worst-case memory, median throughput; None when no sample reported a value."""
    ok = [sample for sample in samples if sample["exit_code"] == 0 and not sample["timed_out"]]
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
                "compute_buffer_mib", "output_bytes"):
        distinct = []
        for sample in ok:
            if sample.get(key) not in distinct:
                distinct.append(sample.get(key))
        # One value when every sample agrees (expected: fixed seed and allocations).
        summary[key] = distinct[0] if len(distinct) == 1 else (distinct or None)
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
                        help="default: physical core count")
    parser.add_argument("--cache", type=Path, default=None,
                        help="persistent download cache; default: temporary, removed at exit")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=900.0, help="per run, seconds")
    parser.add_argument("--repeats", type=int, default=3,
                        help="runs per model and context (default 3)")
    parser.add_argument("--delete-models", action="store_true",
                        help="delete each model from the cache after measuring it")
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


def main(argv=None):
    args = parse_args(argv)
    started = time.monotonic()
    models = select_models(args.models)
    contexts = [int(item) for item in args.contexts.split(",")]
    os_name, arch = native_target()
    pin = select_runtime_pin(os_name, arch)
    host = host_facts()
    threads = args.threads or host["physical_cores"]
    if not threads:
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
    try:
        archive = cache / Path(urlsplit(pin["source"]).path).name
        downloaded += fetch(pin["source"], pin["sha256"], pin["download_bytes"], archive)
        executable = install_runtime(archive, pin, work / "runtime")
        prompt_path = work / "prompt.txt"
        prompt_path.write_text(PROMPT, encoding="utf-8")
        for model in models:
            model_path = cache / f"{model['id']}-{model['sha256'][:12]}.gguf"
            fetch_started = time.monotonic()
            try:
                got = fetch(model["url"], model["sha256"], model["bytes"], model_path)
            except (MeasureError, OSError) as error:
                results.append({"model": model["id"], "error": redact(str(error))})
                continue
            downloaded += got
            reused += model["bytes"] if got == 0 else 0
            entry = {"model": model["id"], "downloaded_bytes": got, "cache_hit": got == 0,
                     "fetch_seconds": round(time.monotonic() - fetch_started, 1), "runs": []}
            for context in contexts:
                samples = []
                for repeat in range(1, args.repeats + 1):
                    print(f"[measure] {model['id']} ctx={context} #{repeat}",
                          file=sys.stderr, flush=True)
                    samples.append(run_once(llama_argv(executable, model_path, prompt_path,
                                                       context, threads),
                                            work, args.timeout, redact))
                entry["runs"].append({"context_tokens": context,
                                      "summary": summarize_samples(samples),
                                      "samples": samples})
            results.append(entry)
            if args.delete_models:
                model_path.unlink()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if temporary:
            shutil.rmtree(cache, ignore_errors=True)
    report = {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "scope": "development measurement on the labelled machine only; not valid for others",
        "machine_label": args.label,
        "host": host,
        "runtime": {"name": "llama.cpp", "version": pin["version"],
                    "source": pin["source"], "sha256": pin["sha256"],
                    "source_revision": pin["source_revision"], "pin_file": pin["example"],
                    "executable": "llama-completion"},
        "parameters": {"threads": threads, "max_tokens": MAX_TOKENS, "seed": SEED,
                       "contexts": contexts, "repeats": args.repeats, "prompt_sha256":
                       hashlib.sha256(PROMPT.encode()).hexdigest(),
                       "argv_first_context": ["llama-completion"] + llama_argv(
                           "llama-completion", "<model.gguf>", "<prompt.txt>",
                           contexts[0], threads)[1:],
                       "notes": ["CPU only: --device none --gpu-layers 0",
                                 "weights are memory-mapped (llama.cpp default)",
                                 "peak_rss_bytes is ru_maxrss of the llama process (wait4)",
                                 "load_ms is llama.cpp's own 'load time' perf line",
                                 "summary: max peak RSS, median throughput over samples"]},
        "models": [{key: model[key] for key in
                    ("id", "repo", "file", "revision", "bytes", "sha256", "license")}
                   for model in models],
        "results": results,
        "totals": {"downloaded_bytes": downloaded, "cache_reused_model_bytes": reused,
                   "wall_seconds": round(time.monotonic() - started, 1)},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
    failed = [item for item in results if "error" in item
              or any(run["summary"]["succeeded"] != run["summary"]["samples"]
                     for run in item["runs"])]
    return 1 if failed else 0


if __name__ == "__main__":
    # Turn SIGTERM into SystemExit so run_once and main's cleanup still run.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
    try:
        sys.exit(main())
    except MeasureError as error:
        print(f"measure_models: {error}", file=sys.stderr)
        sys.exit(2)
