"""REC-02 analytical inference estimates, not measured allocation guarantees."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator

from rec07_contract import Bytes, Contract, Positive, Revision, Text
from support_matrix import Cell, Evidence, Support, Task, evaluate

Checksum = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
# ggml-common.h at llama.cpp b12110 source cd959bae99ff4bed22bef2604f45241c09bbb8c8.
# Stored scale/min metadata is included; Q4_K_M is a mixture, not a tensor type.
BLOCKS = {
    "f32": (1, 4),
    "f16": (1, 2),
    "bf16": (1, 2),
    "q4_0": (32, 18),
    "q8_0": (32, 34),
    "q4_k": (256, 144),
    "q6_k": (256, 210),
}
Encoding = Literal["f32", "f16", "bf16", "q4_0", "q8_0", "q4_k", "q6_k"]


class TensorGroup(Contract):
    tensor_count: Positive
    rows_per_tensor: Positive
    elements_per_row: Positive
    encoding: Encoding

    def parameters(self):
        return self.tensor_count * self.rows_per_tensor * self.elements_per_row

    def weight_bytes(self):
        block, size = BLOCKS[self.encoding]
        # Round each row independently; never share padding between tensors.
        return (
            self.tensor_count
            * self.rows_per_tensor
            * ((self.elements_per_row + block - 1) // block)
            * size
        )


class ModelMetadata(Contract):
    model_id: Text
    revision: Revision | None
    checksum: Checksum | None
    artifact_bytes: Positive | None
    license: Text | None
    parameter_count: Positive | None
    tensors: list[TensorGroup] | None
    metadata_reference: Text | None
    cache_layout: Literal["dense_gqa", "other"] | None
    layers: Positive | None
    kv_heads: Positive | None
    key_head_dim: Positive | None
    value_head_dim: Positive | None
    max_context_tokens: Positive | None

    @model_validator(mode="after")
    def exact_parameters(self):
        if self.tensors is not None:
            if not self.tensors:
                raise ValueError("tensor breakdown must not be empty")
            if (
                self.parameter_count is not None
                and sum(t.parameters() for t in self.tensors) != self.parameter_count
            ):
                raise ValueError(
                    "tensor breakdown must cover the exact revision parameter count"
                )
        return self


class Configuration(Contract):
    runner: Literal["cpu-native", "mlx-native", "cuda-worker"]
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    os: Literal["linux", "macos", "windows"]
    architecture: Literal["x86_64", "aarch64"]
    precision: Text
    context_tokens: Positive
    parallel_sequences: Positive
    prompt_batch_tokens: Positive
    key_cache_dtype: Literal["f16", "bf16", "f32"] | None
    value_cache_dtype: Literal["f16", "bf16", "f32"] | None


class AllocationProfile(Contract):
    """Caller-supplied overhead policy tied to an exact model and configuration."""

    model_revision: Revision
    model_checksum: Checksum
    configuration: Configuration
    weight_copies: Positive
    extra_weight_bytes: Bytes | None
    runtime_bytes: Bytes | None
    workspace_bytes: Bytes | None
    host_weight_copies: Bytes
    host_runtime_bytes: Bytes | None
    safety_margin_bytes: Bytes | None
    reference: Text
    policy_revision: Revision
    assumptions: list[Text] = Field(min_length=1)


class Pool(Contract):
    id: Text
    scope: Literal["execution_environment", "device", "physical_host", "unknown"]
    kind: Literal["system_ram", "shared_system", "dedicated_vram", "unknown"]
    available_bytes: Bytes | None
    reserved_bytes: Bytes | None
    reservation_policy_revision: Revision | None


class Hardware(Contract):
    report_id: Text
    runtime_id: Text
    device_id: Text
    accelerator: Text | None
    # Topology must be established by HW facts; vendor/model names are not proof.
    topology: Literal["cpu", "unified", "discrete", "unknown"]
    os: Literal["linux", "macos", "windows"] | None
    architecture: Literal["x86_64", "aarch64"] | None
    runtime_backend: Literal["cpu", "metal", "cuda", "rocm", "vulkan"] | None
    target_pool_id: Text | None
    host_pool_id: Text | None
    addressable_memory_limit_bytes: Bytes | None
    pools: list[Pool]

    @model_validator(mode="after")
    def unique_pools(self):
        ids = [p.id for p in self.pools]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate memory pool ID")
        return self


class EstimateRequest(Contract):
    model: ModelMetadata
    configuration: Configuration
    profile: AllocationProfile | None
    hardware: Hardware
    cell: Cell
    evidence: list[Evidence]
    evidence_as_of: date
    placeholder: bool


class Component(Contract):
    name: Text
    pool_id: Text
    bytes: Bytes
    formula: Text


class PoolEstimate(Contract):
    pool_id: Text
    available_bytes: Bytes | None
    reserved_bytes: Bytes | None
    addressable_limit_bytes: Bytes | None
    budget_bytes: int | None
    required_bytes: Bytes
    headroom_bytes: int | None
    fits: bool | None


class EstimateResult(Contract):
    schema_version: Literal["rec-02-v1"] = "rec-02-v1"
    status: Literal[
        "fits", "does_not_fit", "needs_information", "unsupported", "invalid_request"
    ]
    support: Support
    recommendable: bool
    execution_validation: Literal["NOT_TESTED"] = "NOT_TESTED"
    estimated_total_bytes: Bytes | None
    components: list[Component]
    pools: list[PoolEstimate]
    missing_fields: list[str]
    reasons: list[str]
    assumptions: list[str]
    provenance: dict


def estimate(request: EstimateRequest) -> EstimateResult:
    model, config, hardware, profile = (
        request.model,
        request.configuration,
        request.hardware,
        request.profile,
    )
    support = evaluate(
        request.cell,
        request.evidence,
        as_of=request.evidence_as_of,
        placeholder=request.placeholder,
    )
    missing, reasons, components, pools = [], [], [], []
    assumptions = [
        "추론 전용 분석 추정이며 설치·실행·할당 성공을 보장하지 않습니다.",
        "가중치는 모든 tensor row의 block metadata/padding을 포함합니다.",
        "KV cache는 dense GQA, 전체 context, 독립 parallel_sequences 수로 계산합니다.",
        "prompt_batch_tokens는 KV sequence 수가 아닙니다. workspace 정책에 별도로 결합합니다.",
        "OS 예약량과 profile safety margin은 별도이며 숨은 기본값은 없습니다.",
    ]
    provenance = {
        "model_revision": model.revision,
        "model_checksum": model.checksum,
        "artifact_bytes": model.artifact_bytes,
        "metadata_reference": model.metadata_reference,
        "configuration": config.model_dump(mode="json"),
        "report_id": hardware.report_id,
        "runtime_id": hardware.runtime_id,
        "device_id": hardware.device_id,
        "topology": hardware.topology,
        "profile_reference": profile.reference if profile else None,
        "profile_policy_revision": profile.policy_revision if profile else None,
        "reservation_policies": {
            p.id: p.reservation_policy_revision for p in hardware.pools
        },
        "evidence_as_of": request.evidence_as_of.isoformat(),
        "support_references": sorted(
            {
                e.reference
                for e in request.evidence
                if e.cell == request.cell
                and e.collected <= request.evidence_as_of <= e.expires
            }
        ),
    }

    def finish(status):
        return EstimateResult(
            status=status,
            support=support.support,
            recommendable=status == "fits" and support.recommendable,
            estimated_total_bytes=sum(c.bytes for c in components)
            if components
            else None,
            components=components,
            pools=pools,
            missing_fields=sorted(set(missing)),
            reasons=reasons or ["명시된 근거와 메모리 가정을 확인했습니다."],
            assumptions=assumptions,
            provenance=provenance,
        )

    expected_cell = (
        Task.INFERENCE,
        config.runner,
        config.os,
        config.backend,
        config.backend_version,
        config.precision,
        model.model_id,
        model.revision,
        model.license,
    )
    actual_cell = (
        request.cell.task,
        request.cell.runner,
        request.cell.os,
        request.cell.backend,
        request.cell.backend_version,
        request.cell.precision,
        request.cell.model,
        request.cell.revision,
        request.cell.license,
    )
    if expected_cell != actual_cell:
        reasons.append("지원 근거의 작업·모델·backend·설정 식별자가 일치하지 않습니다.")
        return finish("invalid_request")
    if profile and (
        (model.revision is not None and profile.model_revision != model.revision)
        or (model.checksum is not None and profile.model_checksum != model.checksum)
        or profile.configuration != config
    ):
        reasons.append("메모리 profile의 고정 모델/실행 설정이 요청과 다릅니다.")
        return finish("invalid_request")
    if hardware.accelerator is None:
        missing.append("hardware.accelerator")
    elif hardware.accelerator != request.cell.accelerator:
        reasons.append("지원 행렬과 관측 대상 accelerator가 다릅니다.")
        return finish("invalid_request")
    if (
        hardware.os is None
        or hardware.architecture is None
        or hardware.runtime_backend is None
    ):
        missing.extend(
            "hardware." + f
            for f in ("os", "architecture", "runtime_backend")
            if getattr(hardware, f) is None
        )
    elif (hardware.os, hardware.architecture) != (config.os, config.architecture):
        reasons.append("관측 환경과 실행 설정의 OS/architecture가 다릅니다.")
        return finish("invalid_request")
    expected = {
        "cpu-native": ({"cpu", "unified"}, "cpu", {"llama.cpp"}),
        "mlx-native": ({"unified"}, "metal", {"mlx"}),
        "cuda-worker": ({"discrete"}, "cuda", {"llama.cpp", "pytorch"}),
    }[config.runner]
    if hardware.topology == "unknown":
        missing.append("hardware.topology")
    elif hardware.topology not in expected[0] or config.backend not in expected[2]:
        reasons.append(
            "이 v1 계산 경로가 지원하지 않는 runner/backend/메모리 topology입니다."
        )
        return finish("unsupported")
    if hardware.runtime_backend is not None and hardware.runtime_backend != expected[1]:
        reasons.append("관측 runtime backend와 요청 runner가 다릅니다.")
        return finish("invalid_request")
    if (config.runner == "cpu-native") != (hardware.device_id == "cpu"):
        reasons.append("CPU 예약 장치 ID와 runner가 다릅니다.")
        return finish("invalid_request")
    if config.runner == "mlx-native" and (config.os, config.architecture) != (
        "macos",
        "aarch64",
    ):
        reasons.append("MLX 경로에는 macOS aarch64가 필요합니다.")
        return finish("unsupported")
    for field in (
        "revision",
        "checksum",
        "artifact_bytes",
        "license",
        "parameter_count",
        "tensors",
        "metadata_reference",
        "cache_layout",
        "layers",
        "kv_heads",
        "key_head_dim",
        "value_head_dim",
        "max_context_tokens",
    ):
        if getattr(model, field) is None:
            missing.append("model." + field)
    for field in ("key_cache_dtype", "value_cache_dtype"):
        if getattr(config, field) is None:
            missing.append("configuration." + field)
    if model.cache_layout == "other":
        missing.append("model.dense_gqa_cache_layout")
    if (
        config.runner == "mlx-native"
        and model.tensors is not None
        and any(t.encoding not in {"f16", "bf16", "f32"} for t in model.tensors)
    ):
        # MLX affine/groupwise packing is not GGML block packing.
        missing.append("model.mlx_quantization_layout")
    if (model.license or "").strip().casefold() in {
        "unknown",
        "unspecified",
        "noassertion",
        "unspecified_upstream_ci_only",
    }:
        missing.append("model.verified_license")
    if (
        model.max_context_tokens is not None
        and config.context_tokens > model.max_context_tokens
    ):
        reasons.append("요청 문맥이 모델의 고정 metadata 한도를 초과합니다.")
        return finish("unsupported")
    if profile is None:
        missing.append("allocation_profile")
    else:
        assumptions.extend(profile.assumptions)
        if (
            config.runner == "cpu-native"
            and config.backend == "llama.cpp"
            and config.architecture == "aarch64"
            and model.tensors is not None
            and any(t.encoding in {"q8_0", "q4_k", "q6_k"} for t in model.tensors)
            and not profile.extra_weight_bytes
        ):
            missing.append("profile.arm64_repack_extra_weight_bytes")
            reasons.append(
                "arm64 양자화 CPU 경로는 근거 있는 양의 재배치 비용이 필요합니다."
            )
        for field in (
            "extra_weight_bytes",
            "runtime_bytes",
            "workspace_bytes",
            "host_runtime_bytes",
            "safety_margin_bytes",
        ):
            if getattr(profile, field) is None:
                missing.append("profile." + field)
    if (
        config.backend == "llama.cpp"
        and config.backend_version == "b12110"
        and config.context_tokens % 256
    ):
        missing.append("configuration.effective_context_tokens")
        reasons.append(
            "b12110의 실제 sequence별 문맥 길이를 256 정렬 후 확인해야 합니다."
        )
    by_id = {p.id: p for p in hardware.pools}
    target, host = by_id.get(hardware.target_pool_id), by_id.get(hardware.host_pool_id)
    if target is None:
        missing.append("hardware.target_pool")
    if host is None:
        missing.append("hardware.host_pool")
    if target and host:
        if any(p.scope in {"physical_host", "unknown"} for p in (target, host)):
            missing.append("hardware.execution_memory_scope")
            return finish("needs_information")
        if hardware.topology in {"cpu", "unified"}:
            if target.id != host.id or target.scope != "execution_environment":
                reasons.append("CPU/공유 메모리는 같은 실행 환경 pool 하나여야 합니다.")
                return finish("invalid_request")
            if hardware.topology == "unified" and target.kind != "shared_system":
                missing.append("hardware.shared_system_pool")
        elif hardware.topology == "discrete":
            if (
                target.id == host.id
                or target.scope != "device"
                or host.scope != "execution_environment"
            ):
                reasons.append(
                    "discrete VRAM과 host RAM은 서로 다른 scope의 pool이어야 합니다."
                )
                return finish("invalid_request")
            if target.kind != "dedicated_vram":
                missing.append("hardware.dedicated_vram_topology")
    # Unknown required calculation inputs never become a numerical zero.
    if missing:
        return finish("needs_information")

    weight = sum(t.weight_bytes() for t in model.tensors)
    key_bytes = BLOCKS[config.key_cache_dtype][1]
    value_bytes = BLOCKS[config.value_cache_dtype][1]
    kv = (
        model.layers
        * model.kv_heads
        * config.context_tokens
        * config.parallel_sequences
        * (model.key_head_dim * key_bytes + model.value_head_dim * value_bytes)
    )

    def add(name, pool, amount, formula):
        components.append(
            Component(name=name, pool_id=pool.id, bytes=amount, formula=formula)
        )

    add(
        "weights",
        target,
        weight * profile.weight_copies,
        f"sum(tensors * rows * ceil(row_elements/block_elements) * block_bytes)={weight}; copies={profile.weight_copies}",
    )
    add(
        "extra_weights",
        target,
        profile.extra_weight_bytes,
        "explicit profile extra_weight_bytes (e.g. repack)",
    )
    add(
        "kv_cache",
        target,
        kv,
        f"{model.layers} layers * {model.kv_heads} KV heads * {config.context_tokens} tokens * "
        f"{config.parallel_sequences} sequences * ({model.key_head_dim} * {key_bytes} + {model.value_head_dim} * {value_bytes})",
    )
    add(
        "runtime",
        target,
        profile.runtime_bytes,
        "explicit backend/model/config runtime profile bytes",
    )
    add(
        "workspace",
        target,
        profile.workspace_bytes,
        "explicit profile workspace bytes, bound to prompt batch",
    )
    add(
        "safety_margin",
        target,
        profile.safety_margin_bytes,
        "explicit profile safety margin bytes",
    )
    add(
        "host_weights",
        host,
        weight * profile.host_weight_copies,
        f"packed weights {weight} * host copies {profile.host_weight_copies}",
    )
    add(
        "host_runtime",
        host,
        profile.host_runtime_bytes,
        "explicit host runtime overhead bytes",
    )
    for pool_id in sorted({c.pool_id for c in components}):
        pool = by_id[pool_id]
        needed = sum(c.bytes for c in components if c.pool_id == pool_id)
        budget = None
        limit = (
            hardware.addressable_memory_limit_bytes
            if pool_id == target.id and hardware.device_id != "cpu"
            else None
        )
        for field in (
            "available_bytes",
            "reserved_bytes",
            "reservation_policy_revision",
        ):
            if getattr(pool, field) is None:
                missing.append("pools." + pool_id + "." + field)
        if (
            pool.available_bytes is not None
            and pool.reserved_bytes is not None
            and pool.reservation_policy_revision is not None
        ):
            budget = pool.available_bytes - pool.reserved_bytes
            if pool_id == target.id and hardware.device_id != "cpu":
                if limit is None:
                    budget = None
                    missing.append("hardware.addressable_memory_limit_bytes")
                else:
                    budget = min(budget, limit)
        pools.append(
            PoolEstimate(
                pool_id=pool_id,
                available_bytes=pool.available_bytes,
                reserved_bytes=pool.reserved_bytes,
                addressable_limit_bytes=limit,
                budget_bytes=budget,
                required_bytes=needed,
                headroom_bytes=None if budget is None else budget - needed,
                fits=None if budget is None else needed <= budget,
            )
        )
    if support.support == Support.UNSUPPORTED:
        reasons.append("지원 행렬의 정확한 모델 행이 unsupported입니다.")
        return finish("unsupported")
    if support.support != Support.SUPPORTED:
        missing.append("supported_evidence")
        reasons.append("지원 근거가 없거나 만료·충돌·조건부 상태입니다.")
    if missing:
        return finish("needs_information")
    if any(p.fits is False for p in pools):
        reasons.append(
            "필요한 pool 중 하나 이상에서 예상 사용량이 가용 예산을 초과합니다."
        )
        return finish("does_not_fit")
    if request.placeholder:
        reasons.append("합성 fixture의 메모리 적합성입니다. 실제 실행 추천이 아닙니다.")
    return finish("fits")


def error_ppm(predicted_bytes: int, measured_bytes: int) -> int:
    """Signed relative error in parts per million, rounded toward zero."""
    if (
        type(predicted_bytes) is not int
        or type(measured_bytes) is not int
        or predicted_bytes < 0
        or measured_bytes <= 0
    ):
        raise ValueError(
            "comparison requires a nonnegative estimate and positive measurement"
        )
    delta = predicted_bytes - measured_bytes
    return (1 if delta >= 0 else -1) * (abs(delta) * 1_000_000 // measured_bytes)
