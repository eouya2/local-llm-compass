"""REC-04: quantized training estimates with independent MLX and bitsandbytes evidence."""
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


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class QuantizedTensor(Contract):
    name: Text
    parameters: Positive
    bits: Literal[4, 8]
    block_elements: Positive
    pad_last_block: bool
    scale_bytes: Bytes | None
    zero_bytes: Bytes | None
    codebook_bytes: Bytes | None
    nested_metadata_bytes: Bytes | None

    def packed_bytes(self) -> int:
        blocks, tail = divmod(self.parameters, self.block_elements)
        block_bytes = (self.block_elements * self.bits + 7) // 8
        return blocks * block_bytes + (block_bytes if tail and self.pad_last_block
                                       else (tail * self.bits + 7) // 8)


class Model(Contract):
    model_id: Text
    revision: Revision | None
    checksum: Checksum | None
    license: Text | None
    format: Text | None
    metadata_reference: Text | None
    total_parameters: Positive | None
    tensors: list[QuantizedTensor] | None
    unquantized_parameters: Bytes | None
    unquantized_dtype: Text | None
    quantization: Text | None
    double_quantization: bool | None


class LinearTarget(Contract):
    name: Text
    input_features: Positive
    output_features: Positive
    rank: Positive


class Training(Contract):
    dataset_revision: Revision | None
    targets: list[LinearTarget] | None
    sequence_length: Positive
    micro_batch: Positive
    gradient_accumulation: Positive
    checkpointing: bool | None
    optimizer: Text | None
    adapter_dtype: Text | None
    compute_dtype: Text | None
    paged_optimizer: bool | None
    cpu_offload: bool | None
    bias: Literal["none", "all", "lora_only"]
    modules_to_save: list[Text]


class Environment(Contract):
    runner: Text | None
    backend: Text | None
    backend_version: Text | None
    training_library: Text | None
    training_library_version: Text | None
    quantization_library: Text | None
    quantization_library_version: Text | None
    os: Text | None
    gpu_vendor: Text | None
    gpu_architecture: Text | None
    driver_version: Text | None


class Allocation(Contract):
    configuration_checksum: Checksum
    policy_revision: Revision
    reference: Text
    assumptions: list[Text] = Field(min_length=1)
    gradient_bytes_per_parameter: Positive | None
    optimizer_bytes_per_parameter: Bytes | None
    master_bytes_per_parameter: Bytes | None
    dequant_buffer_bytes: Bytes | None
    extra_weight_bytes: Bytes | None
    runtime_bytes: Bytes | None
    host_bytes: Bytes | None
    activation_linear_bytes: Bytes | None
    activation_quadratic_bytes: Bytes | None
    activation_fixed_bytes: Bytes | None
    safety_margin_ppm: Annotated[int, Field(ge=0, le=1_000_000)]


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


class SupportClaim(Contract):
    configuration_checksum: Checksum
    workload: Literal["inference", "lora", "qlora"]
    verdict: Literal["supported", "unsupported", "conditional", "unknown"]
    kind: Literal["documentation", "code", "measurement"]
    reference: Text
    collected: date
    expires: date


class Request(Contract):
    schema_version: Literal["rec04-v1-draft"]
    model: Model
    training: Training
    environment: Environment
    hardware: Hardware
    allocation: Allocation | None
    support_claims: list[SupportClaim]
    as_of: date
    placeholder: bool


class PoolEstimate(Contract):
    pool_id: Text
    required_bytes: Bytes | None
    budget_bytes: int | None
    headroom_bytes: int | None


class RejectedAllocation(Contract):
    policy_revision: Revision
    reference: Text
    reason: Literal["configuration_checksum_mismatch"]


class Result(Contract):
    schema_version: Literal["rec04-result-v1-draft"] = "rec04-result-v1-draft"
    status: Literal["fits", "does_not_fit", "needs_information", "unsupported", "invalid_request"]
    model_id: str
    model_revision: str | None
    license: str | None
    path: Literal["apple_quantized_lora", "nvidia_bitsandbytes_qlora", "unknown"]
    configuration_checksum: str
    policy_revision: str | None
    rejected_allocation: RejectedAllocation | None = None
    support: Literal["supported", "unsupported", "conditional", "unknown"]
    support_references: list[str]
    estimate_references: list[str]
    execution_validation: Literal["NOT_TESTED"] = "NOT_TESTED"
    recommendable: bool
    adapter_parameters: int | None
    components_bytes: dict[str, int | None]
    pools: list[PoolEstimate]
    assumptions: list[str]
    missing: list[str]
    reasons: list[str]


def configuration_checksum(request: Request) -> str:
    snapshot = {key: getattr(request, key).model_dump(mode="json")
                for key in ("model", "training", "environment")}
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _support(request, fingerprint):
    m, e = request.model, request.environment
    def cell(task):
        return Cell(task, e.runner or "", e.os or "", e.gpu_vendor or "", e.backend or "",
                    e.backend_version or "", m.quantization or "", m.model_id, m.revision, m.license)
    claims = [c for c in request.support_claims
              if c.configuration_checksum == fingerprint and c.collected <= request.as_of <= c.expires]
    evidence = [Evidence(cell(Task(c.workload)), EvidenceKind(c.kind), Support(c.verdict),
                         c.reference, c.collected, c.expires) for c in claims]
    decision = evaluate(cell(Task.QLORA), evidence, as_of=request.as_of, placeholder=request.placeholder)
    return decision, sorted({c.reference for c in claims if c.workload == "qlora"})


def estimate(request: Request) -> Result:
    """Requires validated Request. No automatic driver minimum or inferred backend support."""
    m, t, e, h, a = request.model, request.training, request.environment, request.hardware, request.allocation
    fingerprint = configuration_checksum(request)
    decision, support_refs = _support(request, fingerprint)
    missing, invalid, unsupported = [], [], []
    for prefix, obj in (("model", m), ("training", t), ("environment", e)):
        missing.extend(f"{prefix}.{key}" for key, value in obj.model_dump().items() if value is None)
    widths = {"float16": 2, "bfloat16": 2, "float32": 4}
    for label, dtype in (("unquantized", m.unquantized_dtype), ("adapter", t.adapter_dtype),
                         ("compute", t.compute_dtype)):
        if dtype is not None and dtype not in widths:
            unsupported.append(f"{label} dtype은 현재 계산 범위 밖입니다.")
    mlx = (e.runner, e.backend, e.training_library, e.quantization_library) == (
        "mlx-native", "mlx", "mlx-lm", "mlx")
    cuda = (e.runner, e.backend, e.training_library, e.quantization_library) == (
        "cuda-worker", "pytorch", "peft", "bitsandbytes")
    path = "apple_quantized_lora" if mlx else "nvidia_bitsandbytes_qlora" if cuda else "unknown"
    if path == "unknown":
        missing.append("environment.training_path")
    if mlx and ((e.os is not None and e.os != "macos") or
                (e.gpu_vendor is not None and e.gpu_vendor != "apple")):
        unsupported.append("Apple 양자화 LoRA는 macOS/Apple 경로입니다.")
    if cuda and ((e.os is not None and e.os != "linux") or
                 (e.gpu_vendor is not None and e.gpu_vendor != "nvidia")):
        unsupported.append("이 bitsandbytes 계약은 Linux/WSL NVIDIA 경로입니다.")
    if m.format is not None and m.format != "safetensors":
        unsupported.append("GGUF 등 추론 포맷은 이 학습 입력 포맷이 아닙니다.")
    if mlx and m.quantization is not None and m.quantization != "mlx-affine":
        unsupported.append("MLX affine과 bitsandbytes NF4/FP4는 서로 다른 형식입니다.")
    if cuda and m.quantization is not None and m.quantization not in ("nf4", "fp4", "int8"):
        unsupported.append("해당 양자화 형식은 bitsandbytes 계산 범위 밖입니다.")
    nested_forbidden = m.quantization in ("int8", "mlx-affine")
    if nested_forbidden and m.double_quantization:
        invalid.append("이 양자화 scheme은 double quantization을 지원하지 않습니다.")
    if t.cpu_offload:
        unsupported.append("CPU offload 배치는 아직 별도 allocation 계약이 없습니다.")
    if t.bias != "none" or t.modules_to_save:
        unsupported.append("추가 bias/modules_to_save 학습 메모리는 범위 밖입니다.")
    if t.optimizer not in ("adam", "adamw", "sgd"):
        missing.append("training.known_optimizer")
    if mlx and t.paged_optimizer:
        unsupported.append("CUDA paged optimizer를 MLX 경로에 재사용하지 않습니다.")
    if h.device_id == "cpu":
        invalid.append("GPU 학습 요청에 CPU device가 지정되었습니다.")
    if m.tensors is not None:
        names = [x.name for x in m.tensors]
        if not names or len(names) != len(set(names)):
            invalid.append("양자화 tensor 목록은 비어 있지 않고 이름이 고유해야 합니다.")
        if m.total_parameters is not None and m.unquantized_parameters is not None:
            if sum(x.parameters for x in m.tensors) + m.unquantized_parameters != m.total_parameters:
                invalid.append("양자화·비양자화 parameter 합계가 모델 metadata와 다릅니다.")
        nested_sizes = [tensor.nested_metadata_bytes for tensor in m.tensors]
        if nested_forbidden or m.double_quantization is False:
            if any(size is not None and size > 0 for size in nested_sizes):
                invalid.append("양자화 설정과 양수 nested metadata 크기가 모순됩니다.")
        elif m.quantization in ("nf4", "fp4") and m.double_quantization:
            if nested_sizes and all(size == 0 for size in nested_sizes):
                invalid.append("double quantization을 사용하지만 모든 tensor의 nested metadata가 0입니다.")
        for tensor in m.tensors:
            for field in ("scale_bytes", "zero_bytes", "codebook_bytes", "nested_metadata_bytes"):
                if getattr(tensor, field) is None:
                    missing.append(f"tensor.{tensor.name}.{field}")
            if cuda and m.quantization in ("nf4", "fp4", "int8"):
                if tensor.bits != (8 if m.quantization == "int8" else 4):
                    invalid.append("양자화 scheme과 tensor bit 폭이 다릅니다.")
    if t.targets is not None:
        names = [x.name for x in t.targets]
        if not names or len(names) != len(set(names)):
            invalid.append("LoRA target은 중복 없는 실제 linear module 목록이어야 합니다.")
        if any(x.rank > min(x.input_features, x.output_features) for x in t.targets):
            invalid.append("rank가 linear module 차원을 초과합니다.")
    matches = a is not None and a.configuration_checksum == fingerprint
    if not matches:
        missing.append("allocation.configuration_checksum")
    else:
        missing.extend(f"allocation.{key}" for key, value in a.model_dump().items() if value is None)
    if decision.support in (Support.UNKNOWN, Support.CONDITIONAL):
        missing.append("current_qlora_support_evidence")
    if decision.support == Support.UNSUPPORTED:
        unsupported.append("현재 설정의 backend 미지원 근거가 있어 메모리와 무관하게 제외합니다.")

    def value(name):
        return getattr(a, name) if matches else None
    def product(left, right):
        return None if left is None or right is None else left * right
    def total(values):
        return None if None in values else sum(values)
    count = sum(x.rank * (x.input_features + x.output_features) for x in t.targets) if t.targets else None
    components = {
        "packed_weights": sum(x.packed_bytes() for x in m.tensors) if m.tensors else None,
        "quant_metadata": total([getattr(x, k) for x in m.tensors for k in (
            "scale_bytes", "zero_bytes", "codebook_bytes", "nested_metadata_bytes")]) if m.tensors else None,
        "unquantized_weights": product(m.unquantized_parameters, widths.get(m.unquantized_dtype)),
        "adapter": product(count, widths.get(t.adapter_dtype)),
        "gradients": product(count, value("gradient_bytes_per_parameter")),
        "optimizer": product(count, value("optimizer_bytes_per_parameter")),
        "master_weights": product(count, value("master_bytes_per_parameter")),
        "dequant_buffer": value("dequant_buffer_bytes"), "extra_weights": value("extra_weight_bytes"),
        "runtime": value("runtime_bytes"), "host": value("host_bytes"),
    }
    linear, quadratic, fixed = [value(k) for k in (
        "activation_linear_bytes", "activation_quadratic_bytes", "activation_fixed_bytes")]
    components["activations"] = (None if None in (linear, quadratic, fixed) else
                                 fixed + t.micro_batch * (linear * t.sequence_length + quadratic * t.sequence_length ** 2))
    target_subtotal = total([v for k, v in components.items() if k != "host" or mlx])
    def margin(n):
        return None if n is None or not matches else (n * (1_000_000 + a.safety_margin_ppm) + 999_999) // 1_000_000
    target_required = margin(target_subtotal)
    components["target_safety"] = None if target_required is None else target_required - target_subtotal
    pools = []
    def compare(pool, required, target, kinds, scopes):
        budget = None
        if pool.kind not in kinds or pool.scope not in scopes:
            missing.append(f"pool.{pool.id}.kind_or_scope")
        elif pool.available_bytes is None or pool.reserved_bytes is None:
            missing.append(f"pool.{pool.id}.available_or_reserved")
        else:
            budget = pool.available_bytes - pool.reserved_bytes
        if target:
            if h.addressable_limit_bytes is None:
                missing.append("hardware.addressable_limit_bytes")
                budget = None
            elif budget is not None:
                budget = min(budget, h.addressable_limit_bytes)
        pools.append(PoolEstimate(pool_id=pool.id, required_bytes=required, budget_bytes=budget,
                                  headroom_bytes=None if required is None or budget is None else budget - required))
    compare(h.target_pool, target_required, True, {"shared_system"} if mlx else {"dedicated_vram"},
            {"execution_environment"} if mlx else {"device"})
    if mlx and h.host_pool is not None:
        invalid.append("MLX 공유 pool은 하나만 전달해야 합니다.")
    if cuda:
        if h.host_pool is None:
            missing.append("hardware.host_pool")
        elif h.host_pool.id == h.target_pool.id:
            invalid.append("CUDA host RAM과 VRAM pool이 중복되었습니다.")
        else:
            compare(h.host_pool, margin(components["host"]), False,
                    {"system_ram", "shared_system"}, {"execution_environment"})
    if invalid:
        status, reasons = "invalid_request", invalid
    elif unsupported:
        status, reasons = "unsupported", unsupported
    elif missing or any(p.headroom_bytes is None for p in pools):
        status, reasons = "needs_information", ["양자화 metadata·학습 지원·메모리 정보가 부족합니다."]
    elif any(p.headroom_bytes < 0 for p in pools):
        status, reasons = "does_not_fit", ["양자화와 학습 추가 메모리를 포함한 예산이 부족합니다."]
    else:
        status, reasons = "fits", ["명시된 가정에서 각 pool 예산을 만족합니다. 실제 학습 성공을 의미하지 않습니다."]
    assumptions = [
        "양자화 가중치는 tensor별 block packing과 마지막 block padding을 계산합니다.",
        "scale/zero/codebook/nested metadata는 정확한 layout bytes를 입력하며 0을 추정하지 않습니다.",
        "역양자화·outlier·일시적 copy는 정확한 설정의 allocation profile에 별도로 포함해야 합니다.",
        "gradient accumulation을 메모리에 곱하지 않으며 checkpointing 효과를 임의 할인하지 않습니다.",
        "paged optimizer는 target state 전체를 계상하고 host residency를 별도로 입력합니다.",
        "예약량과 안전 여유분은 정책이며 관측값 또는 실제 OOM 보장이 아닙니다."]
    rejected = None
    if a is not None and not matches:
        rejected = RejectedAllocation(policy_revision=a.policy_revision, reference=a.reference,
                                      reason="configuration_checksum_mismatch")
    if matches:
        assumptions += a.assumptions + [f"안전 여유: {a.safety_margin_ppm} ppm; policy {a.policy_revision}."]
    return Result(status=status, model_id=m.model_id, model_revision=m.revision, license=m.license,
                  path=path, configuration_checksum=fingerprint, policy_revision=a.policy_revision if matches else None,
                  rejected_allocation=rejected,
                  support=decision.support.value, support_references=support_refs,
                  estimate_references=([a.reference] if matches else []) + ([m.metadata_reference] if m.metadata_reference else []),
                  recommendable=status == "fits" and not request.placeholder,
                  adapter_parameters=count, components_bytes=components, pools=pools,
                  assumptions=assumptions, missing=sorted(set(missing)), reasons=reasons)
