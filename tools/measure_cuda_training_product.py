"""Measure the fixed product CUDA training recipe on the machine running this command.

Uses the product's strict snapshot/recipe validation, pinned HTTPS cache, offline
wheel preparation and CUDA runner under an explicitly approved LOCAL measurement.
Requires this checkout's installed agent (-e ./agent), not a manually installed GPU framework. No driver/system package changes.
The profile follows this machine's architecture: Linux x86_64 (native/WSL) records the
discrete device's dedicated VRAM; Linux aarch64 (DGX Spark GB10, native only) records the
unified system-memory pool that HW-01 links to both the CPU and the GPU.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import threading

from compass_agent.accelerator_check import accelerator_available
from compass_agent.cli import write_report
from compass_agent.collect import collect
from compass_agent.cuda_training import CudaTrainingRunner
from compass_agent.cuda_training_contract import (
    LOCAL_CUDA_TRAINING_REQUEST, architecture_profile, build_cuda_training_request, runtime_bundle_checksum,
)
from compass_agent.job_worker import JobSettings, LocalExecutor, lease_runtime, load_profiles
from compass_agent.mlx_contract import model_checksum
from compass_agent.planning_validation import PlanError, load_json
from compass_agent.runner_contract import native_platform, validate_request

ROOT = Path(__file__).resolve().parents[1]


def observed(fact, expected):
    if (not isinstance(fact, dict) or fact.get("status") != "observed"
            or not isinstance(fact.get("value"), expected)):
        raise PlanError("measurement_hardware_not_observed")
    return fact["value"]


def pinned_model(path):
    table = load_json(path)
    if table.get("schema_version") != "torch-model-manifests-v1":
        raise PlanError("invalid_model_manifest")
    entries = [entry for entry in table["manifests"] if entry["model_id"] == "qwen3-0-6b-cuda-training"]
    if len(entries) != 1:
        raise PlanError("invalid_model_manifest")
    entry = entries[0]
    return {"model_id": entry["model_id"], "revision": entry["revision"], "format": "safetensors-snapshot",
        "source": f"https://huggingface.co/{entry['repo']}/tree/{entry['revision']}",
        "checksum": model_checksum(entry["repo"], entry["revision"], entry["files"]),
        "size_bytes": sum(item["size_bytes"] for item in entry["files"]),
        "license": "Apache-2.0", "gated": False, "files": entry["files"]}


def dataset_grant(directory):
    path = directory / "manifest.json"
    if path.is_symlink() or path.stat().st_size > 65536:
        raise PlanError("invalid_dataset_manifest")
    raw = path.read_bytes()
    manifest = json.loads(raw)
    if (manifest["schema_version"] != "compass-dataset-v1" or manifest["format"] != "jsonl-chat-v1"
            or manifest["revision"] != "8b8c774e0110466b88b4af04fe79f179c06ca612"):
        raise PlanError("invalid_dataset_manifest")
    dataset = {key: manifest[key] for key in ("dataset_id", "revision", "license", "checksum")}
    grant = {"manifest_checksum": "sha256:" + hashlib.sha256(raw).hexdigest(), "manifest_size_bytes": len(raw),
        "files": [{"path": name, **pin} for name, pin in sorted(manifest["files"].items())]}
    return dataset, grant


CONTEXTS = {"x86_64": {"native_host", "wsl"}, "aarch64": {"native_host"}}
UNIFIED_MEMORY_METRIC = "pytorch_cuda_max_memory_reserved_plus_process_peak_rss"


def _nvidia_devices(report, evidence):
    return [device for device in report["gpu_inventory"]["devices"]
            if device.get("vendor", {}).get("value") == "nvidia"
            and device.get("model", {}).get("value") == evidence["device"]]


def _discrete(report, evidence):
    matches = []
    for device in _nvidia_devices(report, evidence):
        pools = [pool for pool in report["memory"]["pools"]
                 if pool["id"] in device["memory_pool_ids"] and pool["kind"] == "dedicated_vram"]
        for pool in pools:
            total = observed(pool["total_bytes"], int)
            if total == evidence["total_memory_bytes"]:
                matches.append((device, total))
    if len(matches) != 1:
        raise PlanError("measurement_discrete_vram_not_observed")
    device, total = matches[0]
    kind = device.get("device_kind", {})
    if kind.get("status") == "observed" and kind.get("value") != "discrete":
        raise PlanError("measurement_discrete_vram_not_observed")
    return device, {"device_kind": "discrete", "dedicated_vram_total_bytes": total}


def _unified(report, evidence):
    """The one execution-environment shared_system pool HW-01 links to the CPU and this GPU.

    GB10 has no framebuffer (NVML memory queries are unsupported), so the CUDA device's own
    total is not a VRAM size and is never compared; device_kind may be unknown, never discrete.
    """
    cpu_pools = set(report["cpu"]["memory_pool_ids"])
    matches = []
    for device in _nvidia_devices(report, evidence):
        matches += [(device, pool) for pool in report["memory"]["pools"]
                    if pool["id"] in device["memory_pool_ids"] and pool["id"] in cpu_pools
                    and pool["kind"] == "shared_system" and pool["scope"] == "execution_environment"]
    if len(matches) != 1:
        raise PlanError("measurement_unified_memory_not_observed")
    device, pool = matches[0]
    kind = device.get("device_kind", {})
    if kind.get("status") == "observed" and kind.get("value") == "discrete":
        raise PlanError("measurement_unified_memory_not_observed")
    return device, {"memory_pool_kind": "shared_system",
                    "shared_memory_total_bytes": observed(pool["total_bytes"], int)}


def hardware_platform(report, evidence, architecture):
    system = report["system"]
    platform = {key: observed(system[key], str) for key in ("os", "architecture", "execution_context")}
    if ((platform["os"], platform["architecture"]) != ("linux", architecture)
            or platform["execution_context"] not in CONTEXTS[architecture]):
        raise PlanError("measurement_platform_unsupported")
    platform["cpu_model"] = observed(report["cpu"]["model"], str)
    device, memory = (_unified if architecture == "aarch64" else _discrete)(report, evidence)
    if observed(device["driver_version"], str) != evidence["driver_version"]:
        raise PlanError("measurement_driver_changed")
    platform.update(gpu_model=observed(device["model"], str), driver_version=observed(device["driver_version"], str),
        **memory, compute_capability=".".join(map(str, evidence["compute_capability"])))
    return platform


def measure(args):
    os.umask(0o077)
    platform = native_platform()
    if platform[0] != "linux" or platform[1] not in CONTEXTS:
        raise PlanError("measurement_platform_unsupported")
    profile_id = architecture_profile(platform[1])
    profiles = load_profiles()
    profile = next((item for item in profiles if item["id"] == profile_id), None)
    if profile is None:
        raise PlanError("invalid_cuda_training_profile")
    runtime = lease_runtime(profile)
    if not accelerator_available(runtime["accelerator"], platform):
        raise PlanError("gpu_unavailable")
    model = pinned_model(args.model_manifest)
    dataset_dir = args.dataset.resolve(strict=True)
    dataset, grant = dataset_grant(dataset_dir)
    configuration = {"schema_version": "config-v1", "backend": "pytorch", "backend_version": runtime["version"],
        "model_id": model["model_id"], "model_revision": model["revision"], "workload": args.workload,
        "context_length": 512, "batch_size": 2, "quantization": "bf16" if args.workload == "lora" else "nf4",
        "training": {"dataset_revision": dataset["revision"], "lora_rank": 8, "num_layers": 8,
                     "iters": 120, "max_seq_length": 512}}
    download_bytes = runtime["download_bytes"] + sum(item["download_bytes"] for item in runtime["extra_artifacts"])
    download_bytes += model["size_bytes"]
    print(json.dumps({"scope": "local_measurement", "maximum_download_bytes": download_bytes,
                      "requires_explicit_yes": True, "server_consent_verified": False}), file=sys.stderr)
    if args.yes is not True:
        raise PlanError("measurement_approval_required")
    training = {key: value for key, value in configuration["training"].items() if key != "dataset_revision"}
    training.update(workload=args.workload, batch_size=configuration["batch_size"], dataset={**dataset, **grant})
    settings = JobSettings(run_timeout_seconds=args.timeout_seconds)
    spec = build_cuda_training_request(runtime, model, training, configuration["context_length"], platform,
        settings, configuration["quantization"], request_kind=LOCAL_CUDA_TRAINING_REQUEST)
    digest = validate_request(spec)
    workspace = args.workspace.resolve(strict=True)
    if workspace.is_symlink() or not workspace.is_dir():
        raise PlanError("invalid_workspace")
    executor = LocalExecutor(workspace, settings)
    cancelled = threading.Event()
    runner = None
    def stop(signum, frame):
        cancelled.set()
        if runner is not None:
            runner.cancel()
    previous = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        runtime_path = executor.acquire_runtime(spec, digest, cancelled)
        wheels = executor.acquire_runtime_extras(spec, digest, cancelled)
        models = executor.acquire_model_files(spec, digest, cancelled)
        executor.jobs.mkdir(mode=0o700, exist_ok=True)
        def fetch(name, limit):
            if cancelled.is_set():
                raise PlanError("model_download_cancelled")
            path = dataset_dir / name
            if name not in {"manifest.json", "train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"} or path.is_symlink():
                return 404, {}, b""
            with path.open("rb") as stream:
                raw = stream.read(limit + 1)
            return 200, {}, raw
        runner = CudaTrainingRunner(spec, runtime_path, wheels, models, executor.jobs, fetch, approved_digest=digest)
        if cancelled.is_set():
            runner.cancel()
        runner.start()
        manifest = runner.wait()
        if manifest["state"] != "succeeded":
            raise PlanError(manifest.get("error") or manifest["state"])
        # Collect fresh host facts and tie the memory topology to the CUDA process's actual device.
        report = collect()
        measured_platform = hardware_platform(report, manifest["evidence"], platform[1])
        from compass_agent.normalize import now
        measurement = {"schema_version": "cuda-training-measurement-v1", "collected_at": now(),
            "runtime": {"profile_id": profile_id, "bundle_checksum": runtime_bundle_checksum(runtime)},
            "model": {key: model[key] for key in ("model_id", "revision", "checksum")},
            "dataset": {key: dataset[key] for key in ("dataset_id", "revision", "checksum")},
            "platform": measured_platform, "configuration": configuration,
            "training_metrics": manifest["training"], "artifacts": runner.adapter_artifacts(),
            "status": "succeeded", "adapter_reload_verified": True, "server_consent_verified": False,
            "memory_metric": (UNIFIED_MEMORY_METRIC if "shared_memory_total_bytes" in measured_platform
                              else manifest["evidence"]["memory_metric"])}
        # Preserve the actual checked/reloaded adapters before disposable job cleanup.
        destination = args.output.with_name(args.output.stem + "-adapters")
        if destination.exists() or args.output.exists():
            raise PlanError("measurement_output_exists")
        destination.mkdir(mode=0o700)
        for artifact in measurement["artifacts"]:
            copied = destination / artifact["path"]
            shutil.copyfile(runner.job_dir / "adapters" / artifact["path"], copied)
            checksum = hashlib.sha256()
            with copied.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum.update(chunk)
            if (copied.stat().st_size != artifact["size_bytes"]
                    or "sha256:" + checksum.hexdigest() != artifact["checksum"]):
                raise PlanError("artifact_checksum_mismatch")
        write_report(report, args.output.with_name(args.output.stem + "-hardware.json"))
        write_report(measurement, args.output)
        return measurement
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if runner is not None:
            runner.close()
            manifest = runner.wait()
            if manifest.get("runtime_retained") and manifest.get("cleanup_confirmed"):
                executor.cleanup(runner)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=ROOT / "datasets" / "compass-ko-sample-v1")
    parser.add_argument("--model-manifest", type=Path, default=ROOT / "contracts" / "torch-model-manifests.json")
    parser.add_argument("--workload", choices=("lora", "qlora"), required=True)
    parser.add_argument("--timeout-seconds", type=int, default=3600)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--yes", action="store_true", help="Approve the printed maximum download size and local GPU training")
    args = parser.parse_args()
    try:
        result = measure(args)
    except (PlanError, OSError, KeyError, ValueError) as error:
        print(json.dumps({"status": "failed", "error": getattr(error, "code", "measurement_input_or_io_failed")}), file=sys.stderr)
        return 1
    print(json.dumps({"status": result["status"], "workload": args.workload,
                      "profile_id": result["runtime"]["profile_id"], "memory_metric": result["memory_metric"],
                      "peak_cuda_bytes": result["training_metrics"]["peak_memory_bytes"],
                      "peak_rss_bytes": result["training_metrics"]["peak_rss_bytes"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
