"""REC-03: explicit, configuration-bound LoRA estimates, never execution approval."""
from datetime import date
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from support_matrix import Cell, Evidence, EvidenceKind, Support, Task, evaluate

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Positive = Annotated[int, Field(gt=0)]
Bytes = Annotated[int, Field(ge=0)]
Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{40}([a-f0-9]{24})?$")]
Checksum = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
PPM = Annotated[int, Field(ge=0, le=1_000_000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Model(Contract):
    model_id: Text
    revision: Revision | None
    checksum: Checksum | None
    license: Text | None
    parameters: Positive | None
    format: Text | None
    weight_dtype: Text | None
    metadata_reference: Text | None


class Module(Contract):
    """One resolved linear module, e.g. layers.0.self_attn.q_proj (not a regex)."""
    name: Text
    input_features: Positive
    output_features: Positive
    rank: Positive


class Training(Contract):
    dataset_revision: Revision | None
    modules: list[Module] | None
    sequence_length: Positive
    micro_batch: Positive
    gradient_accumulation: Positive
    checkpointing: bool | None
    optimizer: Text | None
    adapter_dtype: Text | None
    bias: Literal["none", "all", "lora_only"]
    modules_to_save: list[Text]


class Backend(Contract):
    runner: Text | None
    name: Text | None
    version: Text | None
    training_library: Text | None
    training_library_version: Text | None
    os: Text | None
    accelerator: Text | None


class Profile(Contract):
    """Allocation assumptions for exactly configuration_checksum(request)."""
    configuration_checksum: Checksum
    revision: Revision
    reference: Text
    assumptions: list[Text] = Field(min_length=1)
    gradient_bytes_per_parameter: Positive | None
    optimizer_bytes_per_parameter: Bytes | None
    master_bytes_per_parameter: Bytes | None
    # Frozen-base copies/repacking, not the file size and not trainable gradients.
    extra_weight_bytes: Bytes | None
    runtime_bytes: Bytes | None
    host_bytes: Bytes | None
    # Coefficients are supplied for this exact checkpoint/optimizer/module configuration.
    activation_bytes_per_token: Bytes | None
    attention_bytes_per_token_squared: Bytes | None
    fixed_activation_bytes: Bytes | None
    safety_margin_ppm: PPM


class Pool(Contract):
    id: Text
    kind: Literal["system_ram", "shared_system", "dedicated_vram", "unknown"]
    scope: Literal["execution_environment", "device", "physical_host", "unknown"]
    available_bytes: Bytes | None
    reserved_bytes: Bytes | None


class Hardware(Contract):
    report_id: Text
    runtime_id: Text
    device_id: Text
    target_pool: Pool
    host_pool: Pool | None
    addressable_limit_bytes: Bytes | None


class Claim(Contract):
    # An inference or another-backend cell cannot authorize this LoRA configuration.
    workload: Literal["inference", "lora", "qlora"]
    runner: Text
    os: Text
    accelerator: Text
    backend: Text
    backend_version: Text
    precision: Text
    model_id: Text
    revision: Revision
    license: Text
    configuration_checksum: Checksum
    support: Literal["supported", "unsupported", "conditional", "unknown"]
    kind: Literal["documentation", "code", "measurement"]
    reference: Text
    collected: date
    expires: date


class Request(Contract):
    schema_version: Literal["rec03-v1-draft"]
    model: Model
    backend: Backend
    training: Training
    hardware: Hardware
    profile: Profile | None
    evidence: list[Claim]
    as_of: date
    placeholder: bool


class PoolResult(Contract):
    pool_id: Text
    required_bytes: Bytes | None
    budget_bytes: int | None
    headroom_bytes: int | None


class ExcludedEvidence(Contract):
    input_index: Bytes
    reference: str
    reason: Literal["configuration_mismatch", "workload_mismatch", "cell_mismatch",
                    "invalid_date_range", "not_yet_collected", "expired"]


class Result(Contract):
    schema_version: Literal["rec03-result-v1-draft"] = "rec03-result-v1-draft"
    status: Literal["fits", "does_not_fit", "needs_information", "unsupported", "invalid_request"]
    model_id: str
    model_revision: str | None
    license: str | None
    configuration_checksum: str
    profile_revision: str | None
    support: str
    execution_validation: Literal["NOT_TESTED"] = "NOT_TESTED"
    recommendable: bool
    components: dict[str, int | None]
    pools: list[PoolResult]
    recommended_micro_batch: int | None
    assumptions: list[str]
    reasons: list[str]
    missing: list[str]
    references: list[str]
    support_references: list[str]
    estimate_references: list[str]
    used_evidence_indices: list[int]
    excluded_evidence: list[ExcludedEvidence]


def configuration_checksum(request: Request) -> str:
    """Bind metadata, every resolved target/rank and training/backend settings; no hardware budget."""
    body = {key: getattr(request, key).model_dump(mode="json")
            for key in ("model", "backend", "training")}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _support(request: Request, fingerprint: str):
    m, b = request.model, request.backend
    cell = Cell(Task.LORA, b.runner or "", b.os or "", b.accelerator or "", b.name or "",
                b.version or "", m.weight_dtype or "", m.model_id, m.revision, m.license)
    evidence, used, excluded = [], [], []
    for index, claim in enumerate(request.evidence):
        claim_cell = Cell(Task(claim.workload), claim.runner, claim.os, claim.accelerator,
                          claim.backend, claim.backend_version, claim.precision,
                          claim.model_id, claim.revision, claim.license)
        reason = None
        if claim.configuration_checksum != fingerprint:
            reason = "configuration_mismatch"
        elif claim.workload != "lora":
            reason = "workload_mismatch"
        elif claim_cell != cell:
            reason = "cell_mismatch"
        elif claim.expires < claim.collected:
            reason = "invalid_date_range"
        elif claim.collected > request.as_of:
            reason = "not_yet_collected"
        elif claim.expires < request.as_of:
            reason = "expired"
        if reason:
            excluded.append(ExcludedEvidence(input_index=index, reference=claim.reference, reason=reason))
            continue
        used.append(index)
        evidence.append(Evidence(claim_cell, EvidenceKind(claim.kind), Support(claim.support),
                                 claim.reference, claim.collected, claim.expires))
    decision = evaluate(cell, evidence, as_of=request.as_of, placeholder=request.placeholder)
    return decision, used, excluded


def estimate(request: Request) -> Result:
    """Strict DTO validation is separate; semantic errors are invalid_request, unknown stays null.

    Fits is a policy-bound estimate, not a hardware execution test or OOM guarantee.
    """
    m, t, b, h, p = request.model, request.training, request.backend, request.hardware, request.profile
    fingerprint = configuration_checksum(request)
    support, used_evidence, excluded_evidence = _support(request, fingerprint)
    missing, invalid, unsupported = [], [], []
    for prefix, fields in (("model", m.model_dump()), ("backend", b.model_dump())):
        missing.extend(f"{prefix}.{name}" for name, value in fields.items() if value is None)
    for name in ("dataset_revision", "modules", "checkpointing", "optimizer", "adapter_dtype"):
        if getattr(t, name) is None:
            missing.append(f"training.{name}")
    if t.modules is not None:
        names = [module.name for module in t.modules]
        if not names or len(set(names)) != len(names):
            invalid.append("target module은 중복 없는 실제 linear module 목록이어야 합니다.")
        if any(module.rank > min(module.input_features, module.output_features) for module in t.modules):
            invalid.append("LoRA rank가 target module 차원을 초과합니다.")
    if t.bias != "none" or t.modules_to_save:
        unsupported.append("추가 bias/modules_to_save 학습은 이 계산 범위 밖입니다.")
    dtype_bytes = {"float16": 2, "bfloat16": 2, "float32": 4}
    if m.weight_dtype is not None and m.weight_dtype not in dtype_bytes:
        unsupported.append("양자화 base weight 계산은 REC-04 계약이 필요합니다.")
    if t.adapter_dtype is not None and t.adapter_dtype not in dtype_bytes:
        unsupported.append("adapter dtype을 지원하지 않습니다.")
    if t.optimizer not in ("adam", "adamw", "sgd"):
        missing.append("training.known_optimizer")
    if m.format is not None and m.format != "safetensors":
        unsupported.append("이 LoRA 계약은 safetensors 모델만 다룹니다.")
    mlx = b.runner == "mlx-native" and b.name == "mlx" and b.training_library == "mlx-lm"
    cuda = b.runner == "cuda-worker" and b.name == "pytorch" and b.training_library == "peft"
    if not (mlx or cuda):
        missing.append("backend.supported_training_path")
    if mlx and b.accelerator is not None and b.accelerator != "apple":
        unsupported.append("MLX 학습 경로는 Apple 가속기가 필요합니다.")
    if cuda and b.accelerator is not None and b.accelerator != "nvidia":
        unsupported.append("CUDA PEFT 학습 경로는 NVIDIA 가속기가 필요합니다.")
    if mlx and b.os is not None and b.os != "macos":
        unsupported.append("MLX 경로는 macOS 계약입니다.")
    if cuda and b.os is not None and b.os != "linux":
        unsupported.append("CUDA PEFT 경로는 Linux/WSL Linux 계약입니다.")
    if h.device_id == "cpu":
        invalid.append("GPU 학습 경로에 CPU device를 사용할 수 없습니다.")
    if p is None:
        missing.append("profile")
    elif p.configuration_checksum != fingerprint:
        missing.append("profile.configuration_checksum")
    profile_matches = p is not None and p.configuration_checksum == fingerprint
    if profile_matches:
        for name in ("gradient_bytes_per_parameter", "optimizer_bytes_per_parameter",
                     "master_bytes_per_parameter", "extra_weight_bytes", "runtime_bytes", "host_bytes",
                     "activation_bytes_per_token", "attention_bytes_per_token_squared", "fixed_activation_bytes"):
            if getattr(p, name) is None:
                missing.append(f"profile.{name}")
    if support.support in (Support.UNKNOWN, Support.CONDITIONAL):
        missing.append("current_lora_support_evidence")
    if support.support == Support.UNSUPPORTED:
        unsupported.append("해당 LoRA 설정은 미지원 근거가 있습니다.")

    count = (sum(x.rank * (x.input_features + x.output_features) for x in t.modules)
             if t.modules and not invalid else None)
    def multiply(left, right):
        return None if left is None or right is None else left * right

    def profile_value(name):
        return getattr(p, name) if profile_matches else None

    components = {
        "adapter_parameters": count,
        "base_weights_bytes": multiply(m.parameters, dtype_bytes.get(m.weight_dtype)),
        "adapter_bytes": multiply(count, dtype_bytes.get(t.adapter_dtype)),
        "gradients_bytes": multiply(count, profile_value("gradient_bytes_per_parameter")),
        "optimizer_bytes": multiply(count, profile_value("optimizer_bytes_per_parameter")),
        "master_weights_bytes": multiply(count, profile_value("master_bytes_per_parameter")),
        "extra_weights_bytes": profile_value("extra_weight_bytes"),
        "runtime_bytes": profile_value("runtime_bytes"),
        "host_bytes": profile_value("host_bytes"),
    }
    coefficients = [profile_value(name) for name in (
        "activation_bytes_per_token", "attention_bytes_per_token_squared", "fixed_activation_bytes")]
    components["activations_bytes"] = (None if None in coefficients else coefficients[2] + t.micro_batch * (
        coefficients[0] * t.sequence_length + coefficients[1] * t.sequence_length ** 2))
    # Parameter count is a count, never part of the byte sum. Host allocations share the MLX pool once.
    target_items = [value for name, value in components.items()
                    if name != "adapter_parameters" and (mlx or name != "host_bytes")]
    subtotal = None if None in target_items else sum(target_items)
    def with_margin(value):
        return None if value is None or not profile_matches else (
            value * (1_000_000 + p.safety_margin_ppm) + 999_999) // 1_000_000
    required = with_margin(subtotal)
    components["target_safety_bytes"] = None if required is None else required - subtotal
    pools = []
    def add_pool(pool, need, target, kinds, scopes):
        known = pool.kind in kinds and pool.scope in scopes
        if not known:
            missing.append(f"pool.{pool.id}.kind_or_scope")
        budget = None
        if pool.available_bytes is None or pool.reserved_bytes is None:
            missing.append(f"pool.{pool.id}.available_or_reserved_bytes")
        elif known:
            budget = pool.available_bytes - pool.reserved_bytes
        if target:
            if h.addressable_limit_bytes is None:
                missing.append("hardware.addressable_limit_bytes")
                budget = None
            elif budget is not None:
                budget = min(budget, h.addressable_limit_bytes)
        pools.append(PoolResult(pool_id=pool.id, required_bytes=need, budget_bytes=budget,
                                headroom_bytes=None if need is None or budget is None else budget - need))
    add_pool(h.target_pool, required, True,
             {"shared_system"} if mlx else {"dedicated_vram"},
             {"execution_environment"} if mlx else {"device"})
    if mlx and h.host_pool is not None:
        invalid.append("MLX는 공유 pool 하나만 사용하며 별도 host pool을 합산하지 않습니다.")
    if cuda:
        if h.host_pool is None:
            missing.append("hardware.host_pool")
        elif h.host_pool.id == h.target_pool.id:
            invalid.append("CUDA host RAM과 VRAM은 서로 다른 pool이어야 합니다.")
        else:
            add_pool(h.host_pool, with_margin(profile_value("host_bytes")), False,
                     {"system_ram", "shared_system"}, {"execution_environment"})
    if invalid:
        status, reasons = "invalid_request", invalid
    elif unsupported:
        status, reasons = "unsupported", unsupported
    elif missing or any(x.headroom_bytes is None for x in pools):
        status, reasons = "needs_information", ["학습 지원·메모리·설정 정보가 부족하여 실행 가능성을 확정할 수 없습니다."]
    elif any(x.headroom_bytes < 0 for x in pools):
        status, reasons = "does_not_fit", ["예약량과 안전 여유분을 반영한 메모리 예산이 부족합니다."]
    else:
        status, reasons = "fits", ["명시된 가정에서 각 메모리 pool의 예산을 만족합니다. 실제 학습 검증은 아닙니다."]
    assumptions = ["base weights는 동결하며 linear LoRA의 A/B 행렬만 학습합니다.",
                   "adapter parameters = Σ rank × (input_features + output_features).",
                   "activations = fixed + micro_batch × (linear × sequence + quadratic × sequence²).",
                   "gradient accumulation은 effective batch만 바꾸며 메모리에 곱하지 않습니다.",
                   "checkpointing 효과는 해당 설정에 결합된 allocation profile 계수로만 반영합니다.",
                   "OOM 여유 폭은 예측값이며 실시간 메모리 할당을 보장하지 않습니다.",
                   "권장 micro-batch는 fits인 요청값만 반환하며 더 작은 값의 성공을 추측하지 않습니다."]
    if p:
        assumptions += p.assumptions + [f"안전 여유 정책: {p.safety_margin_ppm} ppm; profile {p.revision}."]
    support_references = sorted({request.evidence[i].reference for i in used_evidence})
    estimate_references = sorted(({p.reference} if profile_matches else set())
                                 | ({m.metadata_reference} if m.metadata_reference else set()))
    return Result(status=status, model_id=m.model_id, model_revision=m.revision, license=m.license,
                  configuration_checksum=fingerprint, profile_revision=p.revision if p else None,
                  support=support.support.value, recommendable=status == "fits" and not request.placeholder,
                  components=components, pools=pools,
                  recommended_micro_batch=t.micro_batch if status == "fits" else None,
                  assumptions=assumptions, reasons=reasons, missing=sorted(set(missing)),
                  references=sorted(set(support_references + estimate_references)),
                  support_references=support_references, estimate_references=estimate_references,
                  used_evidence_indices=used_evidence, excluded_evidence=excluded_evidence)
