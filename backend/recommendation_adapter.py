"""Translate an owned hardware observation and configured evidence into REC-08 targets.

One selector Target per applicable runtime (runtime_profiles.select_runtimes): MLX and GPU targets
first, then the platform's CPU target. Every target's request, catalog and trace is persisted; a GPU
target that cannot be measured is skipped with a recorded reason and never blocks the CPU result.
A target only considers catalog models of the format its runtime executes (MLX: mlx, llama.cpp: gguf).

C8: catalog models get missing context options from the inputs' memory estimators and current runtime
calibration templates, independently of model performance figures. Exact measured configurations win;
stale or mismatched evidence never suppresses an estimate. Hybrid caches require their actual attention
layer count and recurrent state size; unknown cache layouts are reported rather than fitted as dense.
Speed/quality fits are limited to the dense calibration range and otherwise remain explicitly unknown.
"""
from datetime import date
from functools import lru_cache
import json
import math
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, model_validator
from starlette.exceptions import HTTPException

from contract import ROOT
from model_manifests import draft_problem
import models as m
from cuda_training import (
    DevicePlatform, Measurement, matches_host, memory_budget, memory_need, platform_id as training_platform_id, runtime_bundle_checksum,
)
import training_estimates
from runtime_profiles import engine, select_runtimes

Reference = Annotated[str, Field(pattern=r"^https://[^\s]+$")]
# REC-07 runner per runtime backend. Vulkan has no REC-07 runner yet, so it is never recommended.
RUNNERS = {"cpu": "cpu-native", "metal": "metal-native", "cuda": "cuda-worker", "mlx": "mlx-native"}
RUNNER_BACKENDS = {runner: backend for backend, runner in RUNNERS.items()}
# MLX executes on the Apple GPU through Metal: REC-06 matches it as an apple-metal target.
TARGET_BACKENDS = {"mlx": "metal"}
# Runtimes with a speculative draft path: mlx-lm, and llama-server (`-md`) on every llama.cpp backend.
SPECULATIVE_RUNTIMES = frozenset({"mlx", "cpu", "metal", "cuda", "vulkan"})
# C8: contexts synthesized for estimated options (up to the model's native context and the option limit).
ESTIMATED_CONTEXTS = (2048, 8192, 16384, 32768)
MAX_OPTION_CONTEXT = 32768
# Parameter/bit range of the dense HW-05 calibration records in examples/demo-models.json.
DENSE_PARAMETER_RANGE = (596_049_920, 14_768_307_200)
DENSE_BITS_RANGE = (4.0, 9.0)


def quantization_backend_problem(record, backend):
    # The pinned llama.cpp loader knows NVFP4, but its Metal backend has no NVFP4 kernels.
    if backend == "metal" and (40 in (record.get("architecture") or {}).get("tensor_types", [])
                               or str(record.get("quantization") or "").upper() == "NVFP4"):
        return "quantization_backend_unsupported"
    return None


class InputSpeed(m.Contract):
    """HW-05 generation speed; REC-08 compares it only within one comparison_group.

    `estimated`: from the platform's speed estimator (C8) instead of a measurement of this model.
    """
    tokens_per_second: float = Field(gt=0, allow_inf_nan=False)
    comparison_group: m.Text
    reference: Reference
    estimated: bool = False


class InputQuality(m.Contract):
    """Measured accuracy of this exact model file on a fixed, versioned eval set (same on every platform).

    REC-08 compares it only within one comparison_group (the eval set and its version). `estimated`: from
    the quality estimator (accuracy trend over parameters, C8) instead of an eval of this file.
    """
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    comparison_group: m.Text
    reference: Reference
    estimated: bool = False


class _TrainingRecipe(m.Contract):
    workload: Literal["lora", "qlora"]
    dataset_revision: m.Revision
    lora_rank: int = Field(gt=0, le=256)
    iters: int = Field(gt=0, le=10000)
    max_seq_length: int = Field(gt=0, le=32768)
    num_layers: int = Field(gt=0, le=256)


class InputTraining(_TrainingRecipe):
    """A measured recipe additionally records its observed cost."""
    seconds_per_iter: float = Field(gt=0, allow_inf_nan=False)
    reference: Reference


class _OptionFields(m.Contract):
    model_id: m.ID
    model_revision: m.Revision
    model_checksum: m.Digest
    runtime_checksum: m.Digest
    # Legacy inference/MLX evidence keeps runtime_checksum = main archive SHA-256. CUDA training
    # additionally requires the digest of the entire Python+wheel+recipe/profile closure.
    runtime_bundle_checksum: m.Digest | None = None
    cuda_training_measurement: Measurement | None = None
    # Contributor inference buffers belong only to this exact discrete GPU/driver/context.
    cuda_inference_device: DevicePlatform | None = None
    platform_id: m.ID
    # Runtime backend this evidence is for; memory_bytes is device memory for a GPU backend.
    backend: m.RuntimeBackend = "cpu"
    # None: evidence for any CPU on platform_id. A string pins one observed `cpu.model`
    # (compared with whitespace collapsed).
    cpu_model: m.Text | None = None
    context_tokens: int = Field(ge=256, le=32768, multiple_of=256)
    max_context_tokens: int = Field(gt=0)
    batch_size: int = Field(gt=0, le=512)
    memory_bytes: int = Field(gt=0, le=2**63 - 1)
    memory_confidence: Literal["low", "medium", "high"]
    # Provenance of memory_bytes (tools/build_rec08_cpu_inputs.py): measured by this machine class at this
    # context; extrapolated from its smaller context + KV; borrowed from another machine class; fitted by
    # the C8 estimator (synthesized only, never in an inputs file). Only "measured" reads as measured.
    memory_basis: Literal["measured", "extrapolated", "borrowed", "fitted"] = "measured"
    # Context of the run memory_bytes (and speed) was sized from; None = this context / not a run.
    source_context_tokens: int | None = Field(default=None, ge=256, le=32768)
    memory_reference: Reference
    support_reference: Reference
    collected: date
    expires: date
    platform_conditions: dict[m.Text, list[Reference]] = Field(default_factory=dict)
    quality_rank: int | None = Field(default=None, gt=0)
    speed_rank: int | None = Field(default=None, gt=0)
    # HW-05 measured this configuration faster with a draft model; memory_bytes then includes the draft.
    speculative: m.CandidateSpeculative | None = None
    # HW-05 generation tok/s on this platform's machine class; absent when borrowed from another.
    speed: InputSpeed | None = None
    # Measured eval-set accuracy of model_checksum's file; absent = quality_rank policy order.
    quality: InputQuality | None = None


class InputOption(_OptionFields):
    # Measured training option (REC-03/04): workload lora|qlora with these settings; the
    # dataset comes from the request. Absent on inference options.
    training: "InputTraining | None" = None

    @model_validator(mode="after")
    def provenance(self):
        source = self.source_context_tokens
        if self.memory_basis == "measured" and source not in (None, self.context_tokens):
            raise ValueError("a measured memory budget is measured at its own context")
        if self.memory_basis == "extrapolated" and (source is None or source >= self.context_tokens):
            raise ValueError("an extrapolated memory budget names the smaller measured context it grew from")
        if self.memory_basis == "borrowed" and (source is None or source > self.context_tokens or self.speed):
            raise ValueError("a borrowed memory budget names its source context and carries no speed")
        if self.memory_basis == "fitted" and source is not None:
            raise ValueError("a fitted memory budget has no source run")
        if self.memory_basis != "measured" and self.training is not None:
            raise ValueError("training options use their own measured peak")
        return self

    @model_validator(mode="after")
    def training_binding(self):
        if self.training is not None and (
                self.speculative is not None or self.context_tokens != self.training.max_seq_length):
            raise ValueError("training options require their measured sequence length and no speculative draft")
        if self.cuda_inference_device is not None and (self.backend != "cuda" or self.training is not None):
            raise ValueError("discrete inference scope cannot become training evidence")
        cuda_training = self.backend == "cuda" and self.training is not None
        if cuda_training != (self.cuda_training_measurement is not None):
            raise ValueError("CUDA training requires its actual product measurement, not inference evidence")
        if cuda_training:
            measured = self.cuda_training_measurement
            config = measured.configuration
            expected_training = self.training.model_dump(exclude={"workload", "seconds_per_iter", "reference"})
            if (self.runtime_bundle_checksum != measured.runtime.bundle_checksum
                    or (self.model_id, self.model_revision, self.model_checksum) != (
                        measured.model.model_id, measured.model.revision, measured.model.checksum)
                    or config.training.model_dump() != expected_training
                    or config.workload != self.training.workload
                    or config.context_length != self.context_tokens or config.batch_size != self.batch_size
                    or self.cpu_model != measured.platform.cpu_model
                    or self.platform_id != training_platform_id(measured)
                    or self.memory_bytes != memory_budget(memory_need(measured))
                    or self.training.seconds_per_iter != measured.training_metrics.seconds_per_iter
                    or self.collected != measured.collected_at.date()
                    or self.expires < self.collected):
                raise ValueError("CUDA option differs from its exact model/runtime/dataset/configuration measurement")
        return self


class _FittedTrainingOption(_OptionFields):
    """Only created locally, never accepted as measurement input; has no seconds/iteration."""
    training: _TrainingRecipe
    memory_basis: Literal["fitted"] = "fitted"
    memory_confidence: Literal["low"] = "low"
    anchor_model_id: m.ID
    anchor_snapshot_bytes: int


def cuda_measurement_matches(option, runtime, request, record, report, selection, *, exact_host=True):
    """Exact bundle and dataset; only an exact host match can be called measured."""
    measurement = option.cuda_training_measurement
    dataset = request.get("dataset") or {}
    return (measurement is not None and record["quantization"] == "bf16"
            and measurement.runtime.profile_id == runtime["profile_id"]
            and option.runtime_bundle_checksum == runtime_bundle_checksum(runtime)
            and measurement.dataset.model_dump() == {
                "dataset_id": dataset.get("dataset_id"), "revision": dataset.get("revision"),
                "checksum": dataset.get("checksum")}
            and measurement.configuration.workload == request["workload"]
            and (not exact_host or matches_host(measurement.platform, report, selection)))


BORROWED_TRAINING_REASON = ("이 메모리·시간 근거는 같은 학습 설정을 기본 예제 데이터셋으로 실측한 값이며, "
                            "올린 데이터 파일로 측정한 값이 아닙니다. 실제 사용량은 데이터 길이에 따라 다를 수 있습니다.")


def training_dataset_basis(option, backend, request):
    """How a measured training option applies to the requested dataset, or None when it does not.

    "measured": the option ran on exactly the requested dataset revision. "borrowed": MLX only; the
    request is the owner's uploaded chat JSONL and the option ran on the bundled sample revision the
    server names in request["recipe_dataset_revision"]. Its recipe then runs on the upload while its
    memory and time remain the sample's. CUDA evidence binds its dataset bytes and is never borrowed.
    """
    measured_on = option.training.dataset_revision
    if measured_on == request.get("dataset_revision"):
        return "measured"
    if backend == "mlx" and measured_on == request.get("recipe_dataset_revision"):
        return "borrowed"
    return None


class MemoryEstimator(m.Contract):
    """need = weights_factor x file bytes + overhead_bytes + kv_factor x KV bytes/token x context;
    memory_bytes = need x margin rounded up to round_bytes (as the generator sizes measured options)."""
    memory: Literal["system", "unified", "discrete"]
    form: Literal["affine", "unit_weights", "proportional"]
    weights_factor: float = Field(gt=0, allow_inf_nan=False)
    overhead_bytes: int = Field(ge=-(2**62), le=2**62)
    kv_factor: int = Field(ge=1, le=2)
    margin: float = Field(ge=1, allow_inf_nan=False)
    round_bytes: int = Field(gt=0, le=2**40)
    reference: Reference


class SpeedEstimator(m.Contract):
    """Generation tok/s over file bytes, in the platform's measured comparison group."""
    form: Literal["latency", "bandwidth", "power"]
    seconds_per_token: float | None = Field(default=None, allow_inf_nan=False)
    seconds_per_byte: float | None = Field(default=None, allow_inf_nan=False)
    bytes_per_second: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    log_coefficient: float | None = Field(default=None, allow_inf_nan=False)
    exponent: float | None = Field(default=None, allow_inf_nan=False)
    comparison_group: m.Text
    reference: Reference

    @model_validator(mode="after")
    def constants(self):
        needed = {"latency": ("seconds_per_token", "seconds_per_byte"), "bandwidth": ("bytes_per_second",),
                  "power": ("log_coefficient", "exponent")}[self.form]
        if any(getattr(self, name) is None for name in needed):
            raise ValueError(f"{self.form} speed estimator needs {', '.join(needed)}")
        return self

    def tokens_per_second(self, weights_bytes):
        if self.form == "latency":
            seconds = self.seconds_per_token + self.seconds_per_byte * weights_bytes
            return 1 / seconds if seconds > 0 else None
        if self.form == "bandwidth":
            return self.bytes_per_second / weights_bytes
        return math.exp(self.log_coefficient + self.exponent * math.log(weights_bytes))


class QualityEstimator(m.Contract):
    """Accuracy = intercept + per_log_parameter x ln(parameters) [+ per_bit_per_weight x bits], clamped."""
    form: Literal["log_parameters", "log_parameters_bits"]
    intercept: float = Field(allow_inf_nan=False)
    per_log_parameter: float = Field(allow_inf_nan=False)
    per_bit_per_weight: float | None = Field(default=None, allow_inf_nan=False)
    range: tuple[float, float]
    comparison_group: m.Text
    reference: Reference

    def score(self, parameters, bits_per_weight):
        value = self.intercept + self.per_log_parameter * math.log(parameters)
        if self.form == "log_parameters_bits":
            value += (self.per_bit_per_weight or 0.0) * bits_per_weight
        low, high = self.range
        return min(1.0, high, max(0.0, low, value))


class Estimators(m.Contract):
    """C8 estimators from tools/build_rec08_cpu_inputs.py, keyed "<platform_id>/<backend>"."""
    version: Literal["estimate-v1"]
    memory: dict[m.Text, MemoryEstimator]
    speed: dict[m.Text, SpeedEstimator]
    quality: QualityEstimator | None = None
    # Leave-one-out errors published with the fit (documentation; not read by the adapter).
    validation: dict[str, Any]


class Inputs(m.Contract):
    schema_version: Literal["rec08-cpu-inputs-v1"]
    reserved_bytes: int = Field(ge=0, le=2**63 - 1)
    options: list[InputOption] = Field(max_length=1000)
    estimators: Estimators | None = None


def observed(field, kind):
    value = field.get("value")
    return value if field.get("status") == "observed" and type(value) is kind else None


def same_cpu(pinned, observed_model):
    if pinned is None:
        return True
    return observed_model is not None and " ".join(pinned.split()) == " ".join(observed_model.split())


def measured(pool):
    value = observed(pool["available_bytes"], int)
    return value if value is not None and value >= 0 else None


def cpu_pool(report):
    # Match the CPU's pool in this execution environment, never a separate GPU or physical host.
    # Apple Silicon reports the CPU's RAM as `shared_system` once Metal confirms unified memory.
    ids = set(report.get("cpu", {}).get("memory_pool_ids", []))
    pools = [p for p in report["memory"]["pools"] if p["id"] in ids
             and p["scope"] == "execution_environment" and p["kind"] in {"system_ram", "shared_system"}]
    if len(pools) != 1:
        return None, None
    return pools[0]["id"], measured(pools[0])


def gpu_pool(report, device):
    """The GPU's own pool: dedicated VRAM, or unified memory shared with this environment."""
    ids = set(device.get("memory_pool_ids", []))
    pools = [p for p in report["memory"]["pools"] if p["id"] in ids and (
        (p["kind"] == "dedicated_vram" and p["scope"] in {"device", "execution_environment"})
        or (p["kind"] == "shared_system" and p["scope"] == "execution_environment"))]
    return pools[0] if len(pools) == 1 else None


def device_kind(device, vendor, pool_kind):
    """Observed kind, else the kind the observed memory topology establishes."""
    kind = observed(device["device_kind"], str)
    if kind in {"soc", "integrated", "discrete"}:
        return kind
    if vendor == "apple" and pool_kind == "shared_system":
        return "soc"  # Apple GPUs sharing the environment's unified memory are part of the SoC.
    if pool_kind == "dedicated_vram":
        return "discrete"  # Dedicated VRAM is the defining property of a discrete GPU.
    return None


@lru_cache(maxsize=2)
def load_platforms(path):
    from rec06_contract import load_catalog

    return load_catalog(path)


def validate_condition_keys(inputs, platforms):
    allowed = {}
    for row in platforms.rows:
        allowed.setdefault((row.platform_id, row.workload, row.rec07_runner), set()).update(row.conditions)
    for option in inputs.options:
        workload = option.training.workload if option.training else "inference"
        conditions = allowed.get((option.platform_id, workload, RUNNERS.get(option.backend)), set())
        if set(option.platform_conditions) - conditions:
            raise ValueError("Unknown platform condition key")


def gpu_target(report, selection, base):
    """Target fields and memory for one GPU selection, or a skip reason."""
    backend = selection["runtime"]["backend"]
    if backend not in RUNNERS:
        return None, "no_rec07_runner"
    device = next(d for d in report["gpu_inventory"]["devices"] if d["id"] == selection["device_id"])
    vendor = observed(device["vendor"], str)
    if vendor not in {"apple", "nvidia", "amd"}:
        return None, "gpu_vendor_unsupported"
    pool = gpu_pool(report, device)
    if pool is None:
        return None, "gpu_memory_pool_unresolved"
    available = measured(pool)
    if available is None:
        return None, "gpu_available_bytes_unknown"
    limit = observed(device["addressable_memory_limit_bytes"], int)
    context = base["execution_context"]
    if context is None and base["os"] == "macos" and vendor == "apple":
        context = "native_host"
    spark = (observed(device["model"], str) == "NVIDIA GB10"
             and (base["os"], base["architecture"]) == ("linux", "aarch64"))
    return {
        "fields": base | {"device_id": device["id"], "memory_pool_id": pool["id"], "execution_context": context,
                          "runtime_backend": TARGET_BACKENDS.get(backend, backend), "gpu_vendor": vendor,
                          "device_kind": device_kind(device, vendor, pool["kind"]),
                          "verified_platform": "dgx-spark" if spark else None},
        "available": available,
        # C2: the GPU budget is its pool's availability unless the device reports a lower limit.
        "limit": limit if limit is not None and limit >= 0 else available,
        "limit_source": "device" if limit is not None and limit >= 0 else "memory_pool",
    }, None


def calculator_check(calculation, pool_id):
    """The selector's CalculatorCheck from a calculator_trace diagnostic: its status and, only when it
    evaluated the option (fits/does_not_fit), the target pool's required bytes. Nothing is filled in."""
    result = calculation.get("result") or {}
    status = result.get("status") or calculation["status"]
    required = next((pool.get("required_bytes") for pool in result.get("pools") or []
                     if pool.get("pool_id") == pool_id), None) if status in ("fits", "does_not_fit") else None
    return {"calculator": calculation["calculator"], "status": status, "required_bytes": required}


def _fitted_training_options(templates, records, covered, runtime, request):
    workload = request["workload"]
    eligible = {key: record for key, record in records.items()
                if training_estimates.compatible(record, runtime, workload)}
    anchors = [(opt, eligible[key]["size_bytes"]) for opt in templates
               if opt.context_tokens == 512 and opt.training is not None
               and (key := (opt.model_id, opt.model_revision, opt.model_checksum)) in eligible]
    if not anchors or request["min_context_tokens"] > 512:
        return []
    result = []
    for key, record in eligible.items():
        if key in covered:
            continue
        size = record["size_bytes"]
        anchor, anchor_size = min(anchors, key=lambda pair: (abs(size - pair[1]), pair[0].model_id))
        budget = training_estimates.budget(anchor, anchor_size, size)
        if budget is None:
            continue
        source = record["source"]
        guidance = training_estimates.REFERENCES[runtime["profile_id"]]
        result.append(_FittedTrainingOption(
            model_id=key[0], model_revision=key[1], model_checksum=key[2],
            platform_id=anchor.platform_id, backend=anchor.backend, runtime_checksum=runtime["checksum"],
            context_tokens=512, max_context_tokens=record["architecture"]["context_length"], batch_size=2,
            training=_TrainingRecipe(workload=workload, dataset_revision=request["dataset_revision"],
                                     max_seq_length=512, iters=120, num_layers=8, lora_rank=8),
            memory_bytes=budget, memory_reference=anchor.memory_reference, support_reference=source,
            anchor_model_id=anchor.model_id, anchor_snapshot_bytes=anchor_size,
            platform_conditions={k: [*refs, guidance, source] for k, refs in anchor.platform_conditions.items()},
            collected=anchor.collected, expires=anchor.expires))
    return result


def evaluate(selector, *, request, selection, target_info, inputs, platforms, models, cpu_model, identity,
             evidence_as_of, report):
    """Run REC-08 for one target; returns (entry, response) with response=None when skipped."""
    from rec07_contract import NeedsInformation, Request
    from support_matrix import Evidence, EvidenceKind, Support
    from calculator_trace import evaluate_option

    runtime = selection["runtime"]
    backend = runtime["backend"]
    gpu = backend != "cpu"
    target = selector.Target(**target_info["fields"])
    entry = {"runtime_id": runtime["profile_id"], "backend": backend, "device_id": target.device_id,
             "memory_pool_id": target.memory_pool_id}
    if gpu:
        entry["addressable_limit_source"] = target_info["limit_source"]
    platform_ids = selector.matching_platforms(platforms, target)
    if gpu and not platform_ids:
        return entry | {"status": "skipped", "reason": "no_platform_profile"}, None
    candidates, evidence, grants, dropped, sources = [], [], {}, [], {}
    configuration_backend, model_format = engine(runtime)
    # A runtime only runs its own model format: MLX snapshots on MLX, GGUF files on llama.cpp.
    unsupported = [{"model_id": record["model_id"], "reason": reason, "backend": backend,
                    "repo": (record.get("hf") or {}).get("repo"),
                    "detail": "고정 llama.cpp Metal 런타임은 NVFP4를 지원하지 않습니다. CPU/CUDA 대안을 확인하세요."}
                   for record in models if record["format"] == model_format
                   and (reason := quantization_backend_problem(record, backend)) is not None]
    if unsupported:
        entry["runtime_exclusions"] = unsupported
    records = {(record["model_id"], record["revision"], record["checksum"]): record for record in models
               if record["format"] == model_format and quantization_backend_problem(record, backend) is None}
    workload = request["workload"]
    training_request = workload in ("lora", "qlora")
    fit_platform = (training_request and runtime["profile_id"] in training_estimates.REFERENCES
                    and target.memory_pool_id == cpu_pool(report)[0] and cpu_model is not None
                    and ((backend == "mlx" and target.device_kind in {"soc", "integrated"} and "apple-metal" in platform_ids)
                         or (backend == "cuda" and target.verified_platform == "dgx-spark"
                             and target.device_kind != "discrete" and "nvidia-spark" in platform_ids)))
    if training_request:
        entry["calculator_boundary"] = {
            "mode": "diagnostic_only", "execution_authorized": False,
            "candidate_generation": "measured_or_pinned_training_estimates" if fit_platform else "measured_training_options_only",
        }
    calculations = {}
    templates = [option for option in inputs.options
                        if option.backend == backend and option.runtime_checksum == runtime["checksum"]
                        and option.platform_id in platform_ids
                        and (fit_platform or same_cpu(option.cpu_model, cpu_model))
                        and (option.cuda_inference_device is None
                             or matches_host(option.cuda_inference_device, report, selection))
                        and option.collected <= evidence_as_of <= option.expires
                        and (option.training.workload if option.training else "inference") == workload
                        and (option.training is None or training_dataset_basis(option, backend, request) is not None)
                        and (not training_request
                             or (option.model_id, option.model_revision, option.model_checksum) in records)
                        and (not training_request or (
                            option.speculative is None and option.cpu_model is not None
                            and option.training.num_layers == 8 and option.training.lora_rank == 8
                            and option.batch_size == 2
                            and ((runtime["name"] == "mlx-lm"
                                  and records.get((option.model_id, option.model_revision, option.model_checksum), {}).get(
                                      "quantization") == ("8bit" if workload == "lora" else "4bit"))
                                 or (runtime["name"] == "pytorch"
                                     and cuda_measurement_matches(option, runtime, request,
                                         records[(option.model_id, option.model_revision, option.model_checksum)],
                                         report, selection, exact_host=not fit_platform)))))
                        and option.context_tokens <= option.max_context_tokens
                        and (training_request or option.batch_size == min(option.context_tokens, 512))]
    calibration_options = ([option for option in templates if same_cpu(option.cpu_model, cpu_model)
                            and (option.cuda_training_measurement is None
                                 or matches_host(option.cuda_training_measurement.platform, report, selection))]
                           if fit_platform else templates)
    measured_options = [option for option in calibration_options
                        if (option.model_id, option.model_revision, option.model_checksum) in records
                        and (not training_request or option.training is not None)
                        and option.context_tokens <= (
                            (records[(option.model_id, option.model_revision, option.model_checksum)].get("architecture")
                             or {}).get("context_length", option.max_context_tokens))]
    if any(option.training is not None and training_dataset_basis(option, backend, request) == "borrowed"
           for option in measured_options):
        entry["training_dataset_evidence"] = {
            "basis": "borrowed", "measured_dataset_revision": request["recipe_dataset_revision"],
            "executed_dataset_revision": request["dataset_revision"]}
    measured_ids = {option.model_id for option in measured_options}
    measured_refs = {id(option) for option in measured_options}
    calibration_refs = {id(option) for option in calibration_options}
    rejected = []
    for index, option in enumerate(inputs.options):
        if option.backend != backend or id(option) in measured_refs:
            continue
        record = records.get((option.model_id, option.model_revision, option.model_checksum))
        reasons = [reason for reason, invalid in (
            ("model_revision_checksum_evidence", record is None),
            ("runtime_checksum_evidence", option.runtime_checksum != runtime["checksum"]),
            ("platform_evidence", option.platform_id not in platform_ids),
            ("exact_cpu_model_evidence", not same_cpu(option.cpu_model, cpu_model)),
            ("current_support_evidence", not option.collected <= evidence_as_of <= option.expires),
            ("workload_evidence", (option.training.workload if option.training else "inference") != workload),
            ("dataset_revision_evidence", option.training is not None
             and training_dataset_basis(option, backend, request) is None),
            ("model_context_evidence", option.context_tokens > min(option.max_context_tokens,
             ((record or {}).get("architecture") or {}).get("context_length", option.max_context_tokens))),
            ("inference_batch_policy", not training_request and option.batch_size != min(option.context_tokens, 512)),
            ("gpu_device_evidence", option.cuda_inference_device is not None
             and not matches_host(option.cuda_inference_device, report, selection)),
        ) if invalid]
        rejected.append({"option_index": index, "reasons": reasons or ["exact_training_configuration_evidence"],
                         "calibration_usable": id(option) in calibration_refs})
    if rejected:
        entry["input_rejections"] = rejected
    unknown = [{"model_id": record["model_id"], "reason": "memory_estimate_unknown"}
               for record in records.values() if record["model_id"] not in measured_ids
               and record.get("architecture") is not None
               and (architecture_of(record) is None or cache_layout(architecture_of(record)) is None)
               ] if not training_request else []
    if unknown:
        entry["estimate_unknown"] = unknown
    if training_request:
        covered = {(o.model_id, o.model_revision, o.model_checksum) for o in measured_options}
        estimated_options = _fitted_training_options(templates, records, covered, runtime, request) if fit_platform else []
    else:
        estimated_options = synthesize(inputs, records.values(), backend, calibration_options,
                                       request["min_context_tokens"], measured_options)
    options = [(option, False) for option in measured_options] + [(option, True) for option in estimated_options]
    if estimated_options:
        options = with_policy_ranks(options, records)
    training_speed = {seconds: index for index, seconds in enumerate(sorted({
        option.training.seconds_per_iter for option in measured_options if option.training is not None}), 1)}
    for option, estimated in options:
        record = records[(option.model_id, option.model_revision, option.model_checksum)]
        model = selector.ModelIdentity(model_id=option.model_id, revision=option.model_revision,
            license=record["license"], active=True, accessible=True, placeholder=False,
            max_context_tokens=option.max_context_tokens)
        grant, reason = speculation(option, record, models, backend)
        # The retained memory figure is a conservative borrowed bound for a different run plan.
        memory_basis = option.memory_basis if reason is None else "borrowed"
        if option.training is not None and not estimated:
            memory_basis = training_dataset_basis(option, backend, request)
        quantization = (("bf16" if workload == "lora" else "nf4")
                        if runtime["name"] == "pytorch" else record["quantization"])
        settings = selector.Option.model_validate_json(json.dumps({
            "workload": option.training.workload if option.training else "inference",
            "runner": RUNNERS[backend], "os": target.os,
            "accelerator": TARGET_BACKENDS.get(backend, backend),
            "backend": configuration_backend, "backend_version": runtime["version"],
            "precision": quantization or record["format"], "quantization": quantization,
            "context_tokens": option.context_tokens, "batch_size": option.batch_size,
            "training": None if option.training is None else {
                "dataset_revision": request["dataset_revision"], "lora_rank": option.training.lora_rank,
                "iters": option.training.iters, "max_seq_length": option.training.max_seq_length,
                "num_layers": option.training.num_layers},
            "platform_id": option.platform_id, "platform_conditions": option.platform_conditions,
            "memory": {"bytes": option.memory_bytes, "confidence": option.memory_confidence,
                       "reference": option.memory_reference, "estimated": memory_basis != "measured",
                       "basis": memory_basis},
            "quality_rank": option.quality_rank,
            "speed_rank": (len(training_speed) + 1 if estimated else training_speed[option.training.seconds_per_iter])
                          if training_request else option.speed_rank,
            "speed": None if training_request or option.speed is None or reason is not None else option.speed.model_dump(),
            "quality": None if training_request or option.quality is None else option.quality.model_dump(),
            "install_items": 2 + len(runtime["extra_artifacts"]) + (grant is not None),
        }))
        calculation = evaluate_option(
            option=option.model_dump(mode="json"), configuration=settings.model_dump(mode="json"),
            record=record, runtime=runtime, target=target.model_dump(mode="json"), report=report,
            host_pool_id=cpu_pool(report)[0], addressable_limit=target_info.get("limit"),
            limit_source=target_info.get("limit_source"), reserved_bytes=inputs.reserved_bytes,
            evidence_as_of=evidence_as_of, dataset=request.get("dataset"), memory_basis=memory_basis)
        if training_request and estimated:
            calculation["training_memory_fit"] = {"method": "training-snapshot-v1",
                "anchor_model_id": option.anchor_model_id, "anchor_snapshot_bytes": option.anchor_snapshot_bytes,
                "target_snapshot_bytes": record["size_bytes"], "runtime_guidance": training_estimates.REFERENCES[runtime["profile_id"]]}
        settings = selector.Option.model_validate_json(json.dumps(
            settings.model_dump(mode="json") | {"calculator": calculator_check(calculation, target.memory_pool_id)}))
        candidate, = selector.expand_candidates(model, [settings])
        candidates.append(candidate)
        calculations[candidate.candidate_id] = calculation
        sources[candidate.candidate_id] = {
            "memory": "measured" if memory_basis == "measured" else "estimated",
            "memory_basis": memory_basis,
            **{field: None if value is None else "estimated" if value.estimated else "measured"
               for field, value in (("speed", option.speed if reason is None else None), ("quality", option.quality))}}
        if grant is not None:
            grants[candidate.candidate_id] = grant
        elif reason is not None:
            # Fail closed: the candidate stays (its memory figure includes the draft) without speculation.
            dropped.append({"candidate_id": candidate.candidate_id, "model_id": option.model_id,
                            "draft_model_id": option.speculative.draft_model_id, "reason": reason})
        evidence.append(Evidence(candidate.cell(), EvidenceKind.DOCUMENTATION, Support.SUPPORTED,
                                 option.support_reference, option.collected, option.expires))
    if not candidates:
        if training_request:
            response = identity | {"status": "no_candidates", "reasons": [
                f"training_not_measured: {backend} 플랫폼·런타임에 적용 가능한 {workload} 실측 또는 추정 학습 설정이 없습니다. "
                "학습 불가능 판정은 아닙니다."]}
            return entry | {"status": "excluded", "reason": "training_not_measured", "response": response}, response
        if gpu:
            return entry | {"status": "skipped", "reason": "no_option_evidence"}, None
        response = NeedsInformation(**identity, status="needs_information",
            missing_fields=["model_cache_layout"] if unknown else list(dict.fromkeys(
                reason for item in rejected for reason in item["reasons"])) or ["exact_cpu_model_evidence"],
            question="모델 캐시 구조·상태 크기 근거를 확인해 주세요." if unknown else
                     "현재 플랫폼·런타임에 맞는 모델 근거를 확인해 주세요.").model_dump(mode="json")
        return entry | {"status": "needs_information", "response": response}, response
    snapshot = selector.CatalogSnapshot(revision=identity["catalog_revision"], placeholder=False,
        evidence_as_of=evidence_as_of, target=target, candidates=candidates, evidence=evidence)
    engine_request = Request.model_validate_json(json.dumps(identity | {
        "runtime_id": target.runtime_id, "device_id": target.device_id,
        "addressable_memory_limit_bytes": target_info["limit"] if gpu else None,
        "workload": request["workload"], "priority": request["priority"],
        "candidate_ids": [item.candidate_id for item in candidates], "memory_pool_id": target.memory_pool_id,
        "available_bytes": target_info["available"], "reserved_bytes": inputs.reserved_bytes,
        "min_context_tokens": request["min_context_tokens"],
        "dataset_revision": request.get("dataset_revision"),
    }))
    result = selector.recommend_with_trace(engine_request, snapshot, platforms)
    response = result.response.model_dump(mode="json")
    if not training_request and response["status"] == "ready":
        for choice in (response["selected"], *response["alternatives"]):
            provenance = sources[choice["candidate_id"]]
            if provenance["speed"] is None:
                choice["reasons"].append("이 모델·양자화의 생성 속도는 검증된 추정 범위 밖이거나 실측 근거가 없어 알 수 없습니다.")
            if provenance["quality"] is None:
                choice["reasons"].append("이 모델·양자화의 품질은 검증된 추정 범위 밖이거나 평가 근거가 없어 알 수 없습니다.")
    if training_request and response["status"] == "ready":
        for choice in (response["selected"], *response["alternatives"]):
            if sources[choice["candidate_id"]]["memory_basis"] == "borrowed":
                # The selector's wording for a borrowed budget names another machine class.
                choice["reasons"] = [BORROWED_TRAINING_REASON if reason == selector.BASIS_REASONS["borrowed"]
                                     else reason for reason in choice["reasons"]]
            elif sources[choice["candidate_id"]]["memory_basis"] == "fitted":
                choice["reasons"].append(training_estimates.REASON)
    if training_request and response["status"] == "no_candidates" and any(
            "memory_exceeds_budget" in item["rules"] for item in result.trace["candidates"]):
        response["reasons"].insert(0, "insufficient_resources: 학습 메모리 요구량이 이 장치의 가용 예산을 초과합니다.")
    return entry | {"status": "selected", "request": engine_request.model_dump(mode="json"),
                    "catalog": snapshot.model_dump(mode="json"), "trace": result.trace | {"calculators": calculations},
                    "speculative": grants, "speculative_dropped": dropped, "evidence": sources,
                    "response": response}, response


def architecture_of(record):
    """Normalize architecture metadata without inventing a cache layout or active MoE size."""
    value = record.get("architecture")
    if not isinstance(value, dict):
        return None
    shape = {key: value.get(key) for key in ("parameters", "layers", "kv_heads", "head_dim", "context_length")}
    bits = value.get("bits_per_weight")
    active = value.get("active_parameters")
    cache_type = value.get("cache_type", "attention")
    attention_layers = value.get("attention_layers")
    recurrent = value.get("recurrent_state_bytes")
    is_moe = value.get("is_moe", False)
    if (any(type(item) is not int or item <= 0 for item in shape.values())
            or type(bits) not in (int, float) or not math.isfinite(bits) or bits <= 0
            or active is not None and (type(active) is not int or not 0 < active < shape["parameters"])
            or cache_type not in ("attention", "hybrid", "unknown") or type(is_moe) is not bool
            or attention_layers is not None and (
                type(attention_layers) is not int or not 0 <= attention_layers <= shape["layers"])
            or recurrent is not None and (type(recurrent) is not int or recurrent < 0)):
        return None
    return shape | {"bits_per_weight": float(bits), "active_parameters": active,
                    "is_moe": is_moe or active is not None, "cache_type": cache_type,
                    "attention_layers": attention_layers, "recurrent_state_bytes": recurrent}


def cache_layout(architecture):
    """(attention layers, fixed per-sequence recurrent bytes), or unknown; never guess hybrid state."""
    kind = architecture["cache_type"]
    if kind == "attention":
        if architecture["attention_layers"] not in (None, architecture["layers"]):
            return None
        if architecture["recurrent_state_bytes"] not in (None, 0):
            return None
        return architecture["layers"], 0
    if kind == "hybrid" and architecture["attention_layers"] is not None and (
            architecture["recurrent_state_bytes"] is not None):
        return architecture["attention_layers"], architecture["recurrent_state_bytes"]
    return None


def dense_calibration(architecture, record):
    """The dense fit is not a calibrated performance claim for MoE, hybrid or larger/low-bit models."""
    return (record.get("quantization") in {"Q4_K_M", "Q8_0", "4bit", "8bit"}
            and not architecture["is_moe"] and architecture["cache_type"] == "attention"
            and DENSE_PARAMETER_RANGE[0] <= architecture["parameters"] <= DENSE_PARAMETER_RANGE[1]
            and DENSE_BITS_RANGE[0] <= architecture["bits_per_weight"] <= DENSE_BITS_RANGE[1])


def estimate(estimators, platform_id, backend, record, architecture, context):
    """Fit full resident weights + actual fp16 attention KV + fixed recurrent state, then add margin.

    Non-calibrated architectures retain memory estimates only. Missing hybrid cache metadata means
    unknown fit, not a dense-cache approximation. Every MoE expert remains resident.
    """
    key = f"{platform_id}/{backend}"
    memory = estimators.memory.get(key)
    layout = cache_layout(architecture)
    if memory is None or layout is None:
        return None
    attention_layers, recurrent = layout
    kv_per_token = 2 * attention_layers * architecture["kv_heads"] * architecture["head_dim"] * 2
    need = (max(1.0, memory.weights_factor) * record["size_bytes"] + max(0, memory.overhead_bytes)
            + memory.kv_factor * kv_per_token * context + recurrent)
    memory_bytes = math.ceil(max(need, 1) * memory.margin / memory.round_bytes) * memory.round_bytes
    speed = quality = None
    if dense_calibration(architecture, record):
        if (estimator := estimators.speed.get(key)) is not None:
            value = estimator.tokens_per_second(record["size_bytes"])
            if value is not None and math.isfinite(value) and round(value, 2) > 0:
                speed = InputSpeed(tokens_per_second=round(value, 2), comparison_group=estimator.comparison_group,
                                   reference=estimator.reference, estimated=True)
        if (estimator := estimators.quality) is not None:
            quality = InputQuality(
                score=round(estimator.score(architecture["parameters"], architecture["bits_per_weight"]), 4),
                comparison_group=estimator.comparison_group, reference=estimator.reference, estimated=True)
    return memory_bytes, speed, quality


def synthesize(inputs, records, backend, calibration_options, min_context_tokens=2048, measured_options=None):
    """Fill missing per-context configurations using current runtime templates, not user metric coverage.

    Include the requested minimum rounded up to the runtime's 256-token step, natural context points,
    and the native ceiling rounded down. Only already validated measured options cover a configuration.
    """
    if inputs.estimators is None:
        return []
    templates = {}
    for option in sorted(calibration_options, key=lambda item: (item.platform_id, item.model_id, item.context_tokens)):
        if option.training is None and option.cuda_inference_device is None:
            templates.setdefault(option.platform_id, option)
    if measured_options is None:
        measured_options = calibration_options
    covered = {(option.model_id, option.model_revision, option.model_checksum, option.platform_id,
                option.context_tokens, option.batch_size)
               for option in measured_options if option.backend == backend and option.training is None}
    result = []
    minimum = max(256, math.ceil(min_context_tokens / 256) * 256)
    for record in sorted(records, key=lambda item: (item["model_id"], item["revision"])):
        architecture = architecture_of(record)
        if architecture is None or cache_layout(architecture) is None:
            continue
        native = min(architecture["context_length"], MAX_OPTION_CONTEXT) // 256 * 256
        contexts = sorted({*ESTIMATED_CONTEXTS, minimum, native})
        source = (record.get("hf") or {}).get("url") or record.get("source")
        for platform_id, template in sorted(templates.items()):
            for context in (context for context in contexts if 256 <= context <= native):
                if (record["model_id"], record["revision"], record["checksum"], platform_id,
                        context, min(context, 512)) in covered:
                    continue
                values = estimate(inputs.estimators, platform_id, backend, record, architecture, context)
                if values is None:
                    break
                memory_bytes, speed, quality = values
                try:
                    result.append(InputOption(
                        model_id=record["model_id"], model_revision=record["revision"],
                        model_checksum=record["checksum"], runtime_checksum=template.runtime_checksum,
                        platform_id=platform_id, backend=backend, context_tokens=context, max_context_tokens=native,
                        batch_size=min(context, 512), memory_bytes=memory_bytes, memory_confidence="low",
                        memory_basis="fitted",
                        memory_reference=inputs.estimators.memory[f"{platform_id}/{backend}"].reference,
                        support_reference=source, collected=template.collected, expires=template.expires,
                        platform_conditions={condition: [*references, source]
                                             for condition, references in template.platform_conditions.items()},
                        speed=speed, quality=quality))
                except ValidationError:
                    break
    return result


def with_policy_ranks(options, records):
    """quality_rank / speed_rank as the generator assigns them (file size descending / ascending), over
    every model of a target that mixes measured and estimated options."""
    sizes = sorted({(records[(o.model_id, o.model_revision, o.model_checksum)]["size_bytes"], o.model_id)
                    for o, _ in options}, reverse=True)
    quality_rank = {model_id: index for index, (_, model_id) in enumerate(sizes, 1)}
    return [(option.model_copy(update={"quality_rank": quality_rank[option.model_id],
                                       "speed_rank": len(sizes) + 1 - quality_rank[option.model_id]}), estimated)
            for option, estimated in options]


def speculation(option, record, models, backend):
    """(grant, None) for a valid speculative option, (None, reason) to drop it, (None, None) without one.

    The draft is the single active catalog revision of draft_model_id in the runtime's format: for MLX
    its pinned manifest shares every tokenizer file with the target's; for GGUF (llama.cpp cpu/metal/
    cuda/vulkan) the pinned speculative-pairs table lists it for the target's checksum.
    """
    if option.speculative is None:
        return None, None
    if backend not in SPECULATIVE_RUNTIMES:
        return None, "speculative_unsupported_runtime"
    drafts = [item for item in models if item["model_id"] == option.speculative.draft_model_id
              and item["format"] == record["format"]]
    if len(drafts) != 1:
        return None, "draft_model_unavailable"
    reason = draft_problem(record, drafts[0])
    if reason is not None:
        return None, reason
    return {"draft_model_id": drafts[0]["model_id"], "draft_model_revision": drafts[0]["revision"],
            "num_draft_tokens": option.speculative.num_draft_tokens}, None


def measured_backend_order(choices, targets, priority):
    """Compare real HW-05 tok/s across engines only for the same hardware/prompt/token setup.

    Backend is a group component because the old selector operates per runtime. Removing that
    one component from known HW-05 groups does not equate unrelated evaluation procedures.
    Unknown/estimated speed never becomes a claim that MLX is faster.
    """
    observations = {}
    for target in targets:
        for candidate in (target.get("catalog") or {}).get("candidates", []):
            speed = candidate.get("speed")
            if speed is None or speed.get("estimated", False):
                continue
            parts = speed["comparison_group"].split(":")
            if len(parts) != 5 or parts[0] != "hw05" or parts[2] not in RUNNERS:
                continue
            observations[candidate["candidate_id"]] = (tuple(parts[:2] + parts[3:]), speed["tokens_per_second"])
    groups = {group for group, _ in observations.values()}
    if len(groups) != 1 or not observations or priority == "memory":
        return choices
    if priority == "speed":
        return sorted(choices, key=lambda choice: (
            0, -observations[choice["candidate_id"]][1]) if choice["candidate_id"] in observations else (1, 0))
    # Preserve model-quality order, but choose the fastest measured engine for identical model
    # names (the curated MLX twin carries a '-mlx' suffix), not MLX by fiat.
    ordered = list(choices)
    for index, choice in enumerate(ordered):
        key = choice["model_id"].removesuffix("-mlx")
        positions = [i for i in range(index, len(ordered))
                     if ordered[i]["model_id"].removesuffix("-mlx") == key
                     and ordered[i]["context_tokens"] == choice["context_tokens"]
                     and ordered[i]["candidate_id"] in observations]
        ranked = sorted((ordered[i] for i in positions),
                        key=lambda item: -observations[item["candidate_id"]][1])
        for position, item in zip(positions, ranked):
            ordered[position] = item
    return ordered


def merge(identity, responses, targets=(), priority="quality"):
    """Prefer MLX when no comparison exists; actual comparable speed overrides engine preference."""
    from rec07_contract import Response

    ready = [r for r in responses if r["status"] == "ready"]
    if ready:
        choices = [choice for r in ready for choice in (r["selected"], *r["alternatives"])]
        if len({choice["candidate_id"] for choice in choices}) != len(choices):
            raise ValueError("duplicate candidate across targets")
        choices = measured_backend_order(choices, targets, priority)
        merged = identity | {"status": "ready", "selected": choices[0], "alternatives": choices[1:]}
    elif invalid := next((r for r in responses if r["status"] == "invalid_request"), None):
        merged = invalid
    elif asking := [r for r in responses if r["status"] == "needs_information"]:
        fields = list(dict.fromkeys(field for r in asking for field in r["missing_fields"]))
        merged = identity | {"status": "needs_information", "missing_fields": fields,
                             "question": asking[0]["question"]}
    else:
        merged = identity | {"status": "no_candidates", "reasons": list(dict.fromkeys(
            reason for r in responses for reason in r["reasons"]))}
    return Response.validate_json(json.dumps(merged)).model_dump(mode="json")


def select(selector, *, request, report, models, runtimes, catalog_revision, algorithm_revision,
           evidence_as_of, inputs_path, platforms_path=None):
    from rec07_contract import NeedsInformation

    pool_id, available = cpu_pool(report)
    context = observed(report["system"]["execution_context"], str)
    os_name = observed(report["system"]["os"], str)
    architecture = observed(report["system"]["architecture"], str)
    cpu_model = observed(report["cpu"]["model"], str)
    cpu_missing = [key for key, absent in (
        ("memory_pool_id", pool_id is None), ("available_bytes", available is None)) if absent]
    missing = [key for key, absent in (
        ("target.platform", os_name is None or architecture is None),
        ("target.container_runtime", context == "container"),
        ("memory_reservation_policy", not inputs_path),
    ) if absent]
    identity = dict(contract_version="rec-07-v0.2-draft", report_id=request["report_id"],
                    placeholder=False, algorithm_revision=algorithm_revision, catalog_revision=catalog_revision)
    question = "진단 관측값과 추천 정책을 확인해 주세요."
    if missing:
        return NeedsInformation(**identity, status="needs_information", missing_fields=cpu_missing + missing,
                                question=question).model_dump(mode="json")

    try:
        inputs = Inputs.model_validate_json(Path(inputs_path).read_bytes())
        path = Path(platforms_path) if platforms_path else ROOT.parent / "recommendation/contracts/rec06/catalog.json"
        platforms = load_platforms(path.resolve())
        validate_condition_keys(inputs, platforms)
        base = dict(report_id=request["report_id"], os=os_name, architecture=architecture,
                    execution_context=context)
        targets, responses = [], []
        for selection in runtimes:
            runtime = selection["runtime"]
            if (request["workload"] == "inference" and runtime["name"] == "pytorch"
                    or request["workload"] != "inference" and runtime["name"] not in {"mlx-lm", "pytorch"}):
                continue
            if runtime["backend"] == "cpu":
                if cpu_missing:
                    response = NeedsInformation(**identity, status="needs_information",
                        missing_fields=cpu_missing, question=question).model_dump(mode="json")
                    targets.append({"runtime_id": runtime["profile_id"], "backend": "cpu", "device_id": "cpu",
                                    "memory_pool_id": pool_id, "status": "needs_information",
                                    "response": response})
                    responses.append(response)
                    continue
                info = {"fields": base | {"runtime_id": runtime["profile_id"], "device_id": "cpu",
                                          "memory_pool_id": pool_id, "runtime_backend": "cpu"},
                        "available": available}
            else:
                info, reason = gpu_target(report, selection, base | {"runtime_id": runtime["profile_id"]})
                if info is None:
                    targets.append({"runtime_id": runtime["profile_id"], "backend": runtime["backend"],
                                    "device_id": selection["device_id"], "status": "skipped", "reason": reason})
                    continue
            entry, response = evaluate(selector, request=request, selection=selection, target_info=info,
                                       inputs=inputs, platforms=platforms, models=models, cpu_model=cpu_model,
                                       identity=identity, evidence_as_of=evidence_as_of, report=report)
            targets.append(entry)
            if response is not None:
                responses.append(response)
        if not responses:
            if request["workload"] != "inference":
                responses.append(identity | {"status": "no_candidates", "reasons": [
                    "training_not_measured: 관측 장비·런타임·데이터·설정에 일치하는 CUDA/MLX 학습 실측 근거가 없습니다."]})
            else:
                raise ValueError("no CPU target for the report platform")
        result = merge(identity, responses, targets, request["priority"])
    except (OSError, ValueError):
        raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None
    return result | {"rec08": {"targets": targets}}


@lru_cache(maxsize=4)
def cached_inputs(path, modified, size):
    return Inputs.model_validate_json(Path(path).read_bytes())


def estimate_record(record, report, context_length, inputs_path=None, platforms_path=None):
    """C8 estimate of one catalog record (C6, e.g. a Hugging Face discovery result) on a host report, for
    display before import; recommendations synthesize the same values. Pure: no database, no network.

    Runtime = the first of select_runtimes(report) (GPU first, CPU last) that runs the record's format and
    whose REC-06 platform has a memory estimator and measured options for that runtime. Returns
    {context_length, memory_bytes, generation_tokens_per_second|None, quality_score|None, platform_id,
    backend}, or None without architecture, applicable runtime, estimators or readable inputs.
    """
    import os
    from importlib import import_module

    architecture = architecture_of(record)
    inputs_path = inputs_path or os.environ.get("REC08_CPU_INPUTS")
    platforms_path = platforms_path or os.environ.get("REC08_PLATFORMS_PATH")
    if architecture is None or not inputs_path or type(context_length) is not int or context_length <= 0:
        return None
    try:
        selector = import_module("rec08_selector")
        stat = Path(inputs_path).stat()
        inputs = cached_inputs(str(Path(inputs_path).resolve()), stat.st_mtime_ns, stat.st_size)
        path = Path(platforms_path) if platforms_path else ROOT.parent / "recommendation/contracts/rec06/catalog.json"
        platforms = load_platforms(path.resolve())
        validate_condition_keys(inputs, platforms)
        system = report["system"]
        base = dict(report_id="estimate", os=observed(system["os"], str),
                    architecture=observed(system["architecture"], str),
                    execution_context=observed(system["execution_context"], str))
        runtimes = select_runtimes(report)
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return None
    if inputs.estimators is None or None in (base["os"], base["architecture"]) or base["execution_context"] == "container":
        return None
    native = min(architecture["context_length"], MAX_OPTION_CONTEXT) // 256 * 256
    context = min(math.ceil(context_length / 256) * 256, native)
    if context < 256:
        return None
    for selection in runtimes:
        runtime = selection["runtime"]
        backend = runtime["backend"]
        if quantization_backend_problem(record, backend) is not None:
            continue
        if backend not in RUNNERS or engine(runtime)[1] != record.get("format"):
            continue
        if backend == "cpu":
            fields = base | {"runtime_id": runtime["profile_id"], "device_id": "cpu", "memory_pool_id": None,
                             "runtime_backend": "cpu"}
        else:
            info, _ = gpu_target(report, selection, base | {"runtime_id": runtime["profile_id"]})
            if info is None:
                continue
            fields = info["fields"]
        for platform_id in selector.matching_platforms(platforms, selector.Target(**fields)):
            if not any(option.platform_id == platform_id and option.backend == backend
                       and option.runtime_checksum == runtime["checksum"] and option.training is None
                       and option.cuda_inference_device is None
                       and same_cpu(option.cpu_model, observed(report["cpu"]["model"], str))
                       and option.collected <= date.today() <= option.expires
                       and option.context_tokens <= option.max_context_tokens
                       and option.batch_size == min(option.context_tokens, 512) for option in inputs.options):
                continue
            values = estimate(inputs.estimators, platform_id, backend, record, architecture, context)
            if values is None:
                continue
            memory_bytes, speed, quality = values
            return {"context_length": context, "memory_bytes": memory_bytes,
                    "generation_tokens_per_second": speed.tokens_per_second if speed else None,
                    "quality_score": quality.score if quality else None,
                    "platform_id": platform_id, "backend": backend}
    return None
