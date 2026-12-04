"""Exact, measured CUDA training admission; inference/RSS evidence is never device VRAM.

Two fixed memory models: a discrete GPU's PyTorch allocator reservation must fit its dedicated
VRAM; a unified-memory GPU (DGX Spark GB10) draws the allocator reservation and the training
process's resident memory from one shared system pool, so both peaks are added.
"""
from datetime import datetime
from functools import lru_cache
import importlib.util
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from contract import ROOT
import models as m

PROFILE_X86_64 = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64"
PROFILE_AARCH64 = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64"
PROFILE_IDS = tuple(m.CUDA_TRAINING_PROFILE_CONTEXTS)
DISCRETE_METRIC = "pytorch_cuda_max_memory_reserved"
UNIFIED_METRIC = "pytorch_cuda_max_memory_reserved_plus_process_peak_rss"
MODEL_ID = "qwen3-0-6b-cuda-training"
MAX_BYTES = 2**63 - 1
ROUND_BYTES = 512 * 2**20


@lru_cache(maxsize=1)
def _bundle_contract():
    spec = importlib.util.spec_from_file_location(
        "compass_cuda_training_contract", ROOT / "vendor/cuda-training-contract/cuda_training_contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def runtime_bundle_checksum(runtime):
    """One shared canonical algorithm, vendored byte-for-byte from the runtime contract."""
    return _bundle_contract().runtime_bundle_checksum(runtime)


def memory_budget(peak):
    """At least 20% or 512 MiB headroom, rounded up to 512 MiB; no float/overflow rounding."""
    if type(peak) is not int or not 0 < peak <= MAX_BYTES:
        raise ValueError("CUDA training memory need must be a known positive signed-64-bit byte count")
    need = max((peak * 6 + 4) // 5, peak + ROUND_BYTES)
    budget = ((need + ROUND_BYTES - 1) // ROUND_BYTES) * ROUND_BYTES
    if budget > MAX_BYTES:
        raise ValueError("CUDA training VRAM budget overflows the wire byte limit")
    return budget


def allowed_model_ids(profile_id):
    from model_manifests import TORCH_MANIFESTS

    if profile_id == PROFILE_AARCH64:
        return {model_id for model_id, _ in TORCH_MANIFESTS}
    return {MODEL_ID} if profile_id == PROFILE_X86_64 else set()


def recipe_matches(configuration, runtime):
    """The immutable profile v1 recipe, not an arbitrary PEFT parameter surface."""
    training = configuration.get("training") or {}
    return (runtime["name"] == "pytorch" and runtime["profile_id"] in PROFILE_IDS
            and runtime["backend"] == "cuda" and runtime["version"] == "2.9.1+cu130"
            and configuration["backend"] == "pytorch"
            and configuration["backend_version"] == runtime["version"]
            and configuration["model_id"] in allowed_model_ids(runtime["profile_id"])
            and configuration["workload"] in {"lora", "qlora"}
            and configuration["quantization"] == ("bf16" if configuration["workload"] == "lora" else "nf4")
            and configuration["batch_size"] == 2 and configuration["context_length"] == 512
            and training.get("max_seq_length") == 512 and training.get("lora_rank") == 8
            and training.get("num_layers") == 8 and training.get("iters") == 120)


class RuntimeIdentity(m.Contract):
    profile_id: Literal["pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64",
                        "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64"]
    bundle_checksum: m.Digest


class ModelIdentity(m.Contract):
    model_id: Literal["qwen3-0-6b-cuda-training"]
    revision: m.Revision
    checksum: m.Digest


class DatasetIdentity(m.Contract):
    dataset_id: m.ID
    revision: m.Revision
    checksum: m.Digest


class DevicePlatform(m.Contract):
    os: Literal["linux"]
    architecture: Literal["x86_64"]
    execution_context: Literal["native_host", "wsl"]
    cpu_model: m.Text
    gpu_model: m.Text
    driver_version: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6}){1,3}$")]
    device_kind: Literal["discrete"]
    dedicated_vram_total_bytes: Annotated[int, Field(gt=0, le=MAX_BYTES)]


Capability = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,2}\.[0-9]$")]


class Platform(DevicePlatform):
    compute_capability: Capability


class UnifiedPlatform(m.Contract):
    """GB10-class GPU without a framebuffer: one observed shared_system pool with the CPU.

    No device_kind or VRAM figure is claimed; HW-01 reports neither for this topology.
    """
    os: Literal["linux"]
    architecture: Literal["aarch64"]
    execution_context: Literal["native_host"]
    cpu_model: m.Text
    gpu_model: m.Text
    driver_version: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,6}(\.[0-9]{1,6}){1,3}$")]
    memory_pool_kind: Literal["shared_system"]
    shared_memory_total_bytes: Annotated[int, Field(gt=0, le=MAX_BYTES)]
    compute_capability: Capability


class Artifact(m.Contract):
    path: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")]
    checksum: m.Digest
    size_bytes: Annotated[int, Field(gt=0, le=MAX_BYTES)]


class Measurement(m.Contract):
    schema_version: Literal["cuda-training-measurement-v1"]
    collected_at: datetime
    runtime: RuntimeIdentity
    model: ModelIdentity
    dataset: DatasetIdentity
    platform: Platform | UnifiedPlatform
    configuration: m.Configuration
    training_metrics: m.TrainingMetrics
    memory_metric: Literal["pytorch_cuda_max_memory_reserved",
                           "pytorch_cuda_max_memory_reserved_plus_process_peak_rss"]
    artifacts: Annotated[list[Artifact], Field(min_length=2, max_length=64)]
    status: Literal["succeeded"]
    adapter_reload_verified: Literal[True]
    server_consent_verified: Literal[False]

    @model_validator(mode="after")
    def exact_recipe(self):
        from runtime_profiles import driver_at_least

        config = self.configuration.model_dump()
        runtime = {"name": "pytorch", "profile_id": self.runtime.profile_id,
                   "backend": "cuda", "version": "2.9.1+cu130"}
        unified = isinstance(self.platform, UnifiedPlatform)
        if (self.collected_at.tzinfo is None or not recipe_matches(config, runtime)
                or self.runtime.profile_id != (PROFILE_AARCH64 if unified else PROFILE_X86_64)
                or self.memory_metric != (UNIFIED_METRIC if unified else DISCRETE_METRIC)
                or self.configuration.model_id != self.model.model_id
                or self.configuration.model_revision != self.model.revision
                or self.configuration.training.dataset_revision != self.dataset.revision
                or tuple(map(int, self.platform.compute_capability.split("."))) < (8, 0)
                or not driver_at_least(self.platform.driver_version, "580.65.06")):
            raise ValueError("measurement does not bind the fixed CUDA training recipe/platform")
        metrics = self.training_metrics
        if (metrics.workload != self.configuration.workload or metrics.iters != 120
                or metrics.lora_rank != 8 or metrics.num_layers != 8 or metrics.batch_size != 2
                or metrics.max_seq_length != 512 or metrics.peak_memory_bytes <= 0
                or (unified and metrics.peak_rss_bytes <= 0)
                or memory_need(self) > (self.platform.shared_memory_total_bytes if unified
                                        else self.platform.dedicated_vram_total_bytes)):
            raise ValueError("measurement metrics differ from the exact measured configuration/memory")
        memory_budget(memory_need(self))
        paths = [item.path for item in self.artifacts]
        if (len(set(paths)) != len(paths)
                or not {"adapter_config.json", "adapter_model.safetensors"} <= set(paths)
                or sum(item.size_bytes for item in self.artifacts) != metrics.adapter_bytes):
            raise ValueError("measurement requires the actual saved/reloaded PEFT adapter artifacts")
        return self


def memory_need(measurement):
    """Discrete: allocator reservation in VRAM. Unified: reservation + process peak RSS, one pool.

    The sum may double count pages the driver maps into the process; it never undercounts either.
    """
    metrics = measurement.training_metrics
    if isinstance(measurement.platform, UnifiedPlatform):
        return metrics.peak_memory_bytes + metrics.peak_rss_bytes
    return metrics.peak_memory_bytes


def platform_id(measurement):
    """The REC-06 platform row this exact measurement may authorize."""
    if isinstance(measurement.platform, UnifiedPlatform):
        return "nvidia-spark"
    return "nvidia-wsl" if measurement.platform.execution_context == "wsl" else "nvidia-linux"


def matches_host(platform, report, selection):
    """No borrowing between CPUs, GPU models, drivers, memory topology or WSL/native contexts."""
    from recommendation_adapter import cpu_pool, gpu_pool, observed, same_cpu

    device = next((item for item in report["gpu_inventory"]["devices"]
                   if item["id"] == selection["device_id"]), None)
    if device is None:
        return False
    pool = gpu_pool(report, device)
    system = report["system"]
    same_host = ((observed(system["os"], str), observed(system["architecture"], str),
                  observed(system["execution_context"], str))
                 == (platform.os, platform.architecture, platform.execution_context)
                 and same_cpu(platform.cpu_model, observed(report["cpu"]["model"], str))
                 and observed(device["model"], str) == platform.gpu_model
                 and observed(device["vendor"], str) == "nvidia"
                 and observed(device["driver_version"], str) == platform.driver_version)
    if isinstance(platform, UnifiedPlatform):
        # The GPU's pool must be the CPU's own environment pool: one budget, never summed twice.
        total = None if pool is None else observed(pool["total_bytes"], int)
        available = None if pool is None else observed(pool["available_bytes"], int)
        return (same_host and pool is not None and pool["kind"] == "shared_system"
                and pool["scope"] == "execution_environment" and cpu_pool(report)[0] == pool["id"]
                and total == platform.shared_memory_total_bytes
                and type(available) is int and 0 <= available <= total
                and observed(device["device_kind"], str) != "discrete")
    return (same_host and isinstance(platform, DevicePlatform)
            and pool is not None and pool["kind"] == "dedicated_vram"
            and observed(pool["total_bytes"], int) == platform.dedicated_vram_total_bytes
            and type(observed(pool["available_bytes"], int)) is int
            and 0 <= observed(pool["available_bytes"], int) <= platform.dedicated_vram_total_bytes
            and observed(device["device_kind"], str) in {None, "discrete"})
