"""Deterministic REC-08 selection over an explicit, versioned catalog snapshot.

No probes, installation, model execution or wall-clock reads. The backend owns
access control and constructs Target from one scope-checked HW report.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from rec06_contract import Catalog as PlatformCatalog
from rec07_contract import (
    Bytes, Choice, Contract, InvalidRequest, NeedsInformation, NoCandidates,
    Positive, Ready, Request, Response, Revision, Text, Training,
)
from support_matrix import Cell, Evidence, Support, Task, Verification, evaluate

ALGORITHM_VERSION = "rec-08-v1"
# Hash normalized source bytes, not a pretend Git commit or host-dependent CRLF.
ALGORITHM_REVISION = hashlib.sha256(b"\0".join(
    (Path(__file__).parent / name).read_text(encoding="utf-8").encode("utf-8")
    for name in ("rec08_selector.py", "rec07_contract.py", "rec06_contract.py", "support_matrix.py")
)).hexdigest()

# Korean reason per ranking policy; a policy rank must never read as a measurement.
RANKING_REASONS = {
    "speed": "비교 가능한 속도 실측이 부족해 전체 후보에 정책 순위를 적용했습니다. 실측 속도가 아닙니다.",
    "measured_speed": "같은 비교군에서 실측한 생성 속도(tok/s) 순으로 정렬했습니다.",
    "quality": "카탈로그 품질 정책 순위를 사용했습니다. 실측 품질 점수가 아닙니다.",
    "measured_quality": "같은 평가 세트에서 실측한 정답률 순으로 정렬했습니다.",
}
# When a ranked group contains fitted values (C8 estimators), the order is no longer purely measured.
MIXED_RANKING_REASONS = {
    "measured_speed": "같은 비교군의 실측·추정 생성 속도(tok/s) 순으로 정렬했습니다. 실측이 없는 모델은 추정값입니다.",
    "measured_quality": "같은 평가 세트의 실측·추정 정답률 순으로 정렬했습니다. 실측이 없는 모델은 추정값입니다.",
}
ESTIMATE_REASONS = {
    "memory": "이 모델은 이 플랫폼에서 실측하지 않아 메모리는 실측 장비로 맞춘 추정식의 추정값입니다.",
    "measured_speed": "이 모델의 생성 속도(tok/s)는 실측이 아니라 같은 비교군 실측으로 맞춘 추정값입니다.",
    "measured_quality": "이 모델의 정답률은 실측이 아니라 실측 모델의 크기별 추세로 계산한 추정값입니다.",
}
# Memory provenance other than a fitted estimator (MemoryEstimate.basis); "fitted" uses ESTIMATE_REASONS.
BASIS_REASONS = {
    "extrapolated": "이 문맥 길이의 메모리는 실측이 아니라 같은 장비 계열의 더 짧은 문맥 실측에 KV 캐시 증가분을 더한 외삽 추정값입니다.",
    "borrowed": "이 메모리는 이 장비 계열의 실측이 아니라 다른 장비 계열 실측에서 가져온 추정값입니다.",
}
# Calculator policy: an analytical figure further than this from the option's budget is reported.
CALCULATOR_TOLERANCE = 0.25
CALCULATOR_EVALUATED = frozenset({"fits", "does_not_fit"})
CALCULATOR_EXCLUDED = "분석 계산기가 추정 메모리 후보의 필요량이 예산을 넘는다고 계산해 해당 후보를 제외했습니다."
CALCULATOR_UNEVALUATED = {
    "needs_information": "필요한 입력 정보가 부족해",
    "unsupported": "지원 범위 밖이라",
    "invalid_request": "요청과 근거 식별자가 맞지 않아",
    "not_applicable": "이 실행 경로에 계산 계약이 없어",
    "fits": "대상 메모리 풀 수치를 내지 않아",
    "does_not_fit": "대상 메모리 풀 수치를 내지 않아",
}


def calculator_policy(item, budget):
    """Trace entry (+ Korean reason) for the option's analytical calculator outcome, or None without one.

    Measured budgets are never replaced or excluded by an analytical figure. A non-measured budget
    (extrapolated, borrowed, fitted) is excluded when the evaluated target-pool figure exceeds the
    selection budget. A figure further than CALCULATOR_TOLERANCE from the option's budget is reported
    either way. A calculator that did not evaluate never contributes a number.
    """
    check = item.calculator
    if check is None or item.memory is None:
        return None
    basis, memory = item.memory.provenance(), item.memory.bytes
    entry = {"calculator": check.calculator, "status": check.status, "required_bytes": check.required_bytes,
             "selection_memory_bytes": memory, "memory_basis": basis, "tolerance": CALCULATOR_TOLERANCE}
    required = check.required_bytes
    if required is None:
        reason = None if basis == "measured" else (
            f"분석 계산기는 {CALCULATOR_UNEVALUATED[check.status]} 이 추정 메모리를 교차검증하지 못했습니다. "
            "계산기 수치는 만들지 않았습니다.")
        return entry | {"gap": None, "effect": "none", "reason": reason}
    gap = (required - memory) / memory
    label = "실측" if basis == "measured" else "추정"
    if basis != "measured" and required > budget:
        effect, reason = "excluded", (f"분석 계산기 추정 {required} bytes가 예산 {budget} bytes를 넘어 "
                                      "이 추정 메모리 후보를 제외했습니다.")
    elif abs(gap) > CALCULATOR_TOLERANCE:
        effect = "disagreement"
        reason = (f"분석 계산기 추정 {required} bytes가 {label} 예산 {memory} bytes와 {100 * gap:+.1f}% 차이 납니다"
                  f"(허용 ±{CALCULATOR_TOLERANCE:.0%}). " + (
                      "실측 예산을 그대로 사용합니다." if basis == "measured"
                      else f"계산기 추정도 예산 {budget} bytes 이내입니다."))
    else:
        effect = "agreement"
        reason = (f"분석 계산기 추정 {required} bytes가 {label} 예산 {memory} bytes와 "
                  f"허용 오차 ±{CALCULATOR_TOLERANCE:.0%} 이내로 일치합니다.")
    return entry | {"gap": round(gap, 4), "effect": effect, "reason": reason}


class Target(Contract):
    report_id: Text
    runtime_id: Text
    device_id: Text
    memory_pool_id: Text | None
    os: Literal["macos", "linux", "windows"] | None
    architecture: Literal["aarch64", "x86_64"] | None
    execution_context: Literal["native_host", "wsl", "vm", "container"] | None
    runtime_backend: Literal["cpu", "metal", "cuda", "rocm", "vulkan"] | None
    gpu_vendor: Literal["apple", "nvidia", "amd"] | None = None
    device_kind: Literal["soc", "integrated", "discrete"] | None = None
    verified_platform: Literal["dgx-spark"] | None = None


def matching_platforms(catalog: PlatformCatalog, target: Target) -> list[str]:
    """CPU context does not assert native_host; compare the binary's OS/arch.

    Includes containers only for already resolved in-container runtime/pool facts.
    GPU comparison keeps REC-06's context, vendor and identity restrictions.
    """
    context = target.execution_context
    if target.runtime_backend == "cpu":
        context = "wsl" if context == "wsl" else "native_host"
    return sorted(p.id for p in catalog.platforms if p.matches(
        os=target.os, architecture=target.architecture, execution_context=context,
        runtime_backend=target.runtime_backend, gpu_vendor=target.gpu_vendor,
        device_kind=target.device_kind, verified_platform=target.verified_platform,
    ))


class MemoryEstimate(Contract):
    bytes: Bytes
    confidence: Literal["low", "medium", "high"]
    reference: Text
    # True when memory is not a direct measurement of this model at this context on this machine class.
    estimated: bool = False
    # measured | extrapolated | borrowed | fitted; None = legacy (estimated ⇒ fitted, else measured).
    basis: Literal["measured", "extrapolated", "borrowed", "fitted"] | None = None

    @model_validator(mode="after")
    def consistent_basis(self):
        if self.basis is not None and self.estimated != (self.basis != "measured"):
            raise ValueError("only a measured memory basis is not estimated")
        return self

    def provenance(self) -> str:
        return self.basis or ("fitted" if self.estimated else "measured")


class CalculatorCheck(Contract):
    """REC-02/03/04 analytical outcome for this exact option (calculator_trace). required_bytes is the
    target pool's figure, only ever present when the calculator evaluated it (fits/does_not_fit)."""
    calculator: Text
    status: Literal["fits", "does_not_fit", "needs_information", "unsupported", "invalid_request",
                    "not_applicable"]
    required_bytes: Bytes | None = None

    @model_validator(mode="after")
    def numbers_only_when_evaluated(self):
        if self.required_bytes is not None and self.status not in CALCULATOR_EVALUATED:
            raise ValueError("a calculator figure exists only when the calculator evaluated the option")
        return self


class SpeedMeasurement(Contract):
    """Generation tok/s; compared only within one group. `estimated`: a fitted value in that group."""
    tokens_per_second: float = Field(gt=0, allow_inf_nan=False)
    comparison_group: Text
    reference: Text
    estimated: bool = False


class QualityMeasurement(Contract):
    """Accuracy of the exact model file on a fixed, versioned eval set; compared only within one group.

    `estimated`: a fitted value in that group (accuracy trend over model size), not an eval of the file.
    """
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    comparison_group: Text
    reference: Text
    estimated: bool = False


class Option(Contract):
    """One explicit backend/configuration option, never an inferred capability."""
    workload: Task
    runner: Literal["cpu-native", "mlx-native", "metal-native", "cuda-worker"]
    os: Literal["macos", "linux", "windows"]
    accelerator: Text
    backend: Literal["llama.cpp", "mlx", "pytorch"]
    backend_version: Text
    precision: Text
    quantization: Text | None
    context_tokens: Positive
    batch_size: Positive
    training: Training | None
    platform_id: Text
    # Exact REC-06 condition text -> evidence references supplied by the adapter.
    platform_conditions: dict[str, list[Text]] = Field(default_factory=dict)
    memory: MemoryEstimate | None
    quality_rank: Positive | None = None
    speed_rank: Positive | None = None
    speed: SpeedMeasurement | None = None
    quality: QualityMeasurement | None = None
    install_items: Bytes
    calculator: CalculatorCheck | None = None

    @model_validator(mode="after")
    def workload_settings(self):
        if (self.workload != Task.INFERENCE) != (self.training is not None):
            raise ValueError("training settings must match workload")
        return self


class ModelIdentity(Contract):
    model_id: Text
    revision: Revision | None
    license: Text | None
    active: bool
    accessible: bool
    placeholder: bool
    max_context_tokens: Positive | None


class Candidate(Option):
    candidate_id: Text
    model: ModelIdentity
    execution_validation: Verification = Verification.NOT_TESTED

    def cell(self) -> Cell:
        return Cell(self.workload, self.runner, self.os, self.accelerator,
                    self.backend, self.backend_version, self.precision,
                    self.model.model_id, self.model.revision, self.model.license)


def expand_candidates(model: ModelIdentity, options: list[Option]) -> list[Candidate]:
    """Expand supplied model/backend/config options; support is checked separately.

    IDs bind the exact cell and settings, independent of option order or scores.
    No training rank, precision, backend or memory default is invented here.
    """
    result = {}
    for option in options:
        identity = {"model": model.model_dump(mode="json", include={"model_id", "revision", "license"}),
                    "option": option.model_dump(mode="json", exclude={
                        "memory", "quality_rank", "speed_rank", "speed", "quality", "install_items",
                        "platform_conditions", "calculator"})}
        identifier = "rec08-" + _digest(identity)
        candidate = Candidate(**option.model_dump(), candidate_id=identifier, model=model)
        if identifier in result and result[identifier] != candidate:
            raise ValueError("same configuration has conflicting catalog metadata")
        result[identifier] = candidate
    return [result[key] for key in sorted(result)]


class CatalogSnapshot(Contract):
    revision: Revision
    placeholder: bool
    # Expiry evaluation is an explicit replay input, never date.today().
    evidence_as_of: date
    target: Target | None
    candidates: list[Candidate]
    evidence: list[Evidence]

    @model_validator(mode="after")
    def unique_candidates(self):
        ids = [item.candidate_id for item in self.candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate catalog candidate IDs")
        return self


@dataclass(frozen=True)
class SelectionResult:
    response: Ready | NeedsInformation | NoCandidates | InvalidRequest
    trace: dict


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _context(request):
    return request.model_dump(include={"contract_version", "catalog_revision", "algorithm_revision",
                                       "report_id", "placeholder"})


def recommend(request: Request, catalog: CatalogSnapshot, platforms: PlatformCatalog):
    """REC-07 Response only; use recommend_with_trace for audit/persistence."""
    return recommend_with_trace(request, catalog, platforms).response


def recommend_with_trace(request: Request, catalog: CatalogSnapshot,
                         platforms: PlatformCatalog) -> SelectionResult:
    context = _context(request)
    snapshot = catalog.model_dump(mode="json")
    snapshot["candidates"] = sorted(snapshot["candidates"], key=lambda c: c["candidate_id"])
    snapshot["evidence"] = sorted(snapshot["evidence"], key=lambda e: json.dumps(e, sort_keys=True))
    trace = {"algorithm_version": ALGORITHM_VERSION, "algorithm_revision": ALGORITHM_REVISION,
             "catalog_revision": catalog.revision, "catalog_fingerprint": _digest(snapshot),
             "platform_fingerprint": _digest(platforms.model_dump(mode="json")),
             "evidence_as_of": catalog.evidence_as_of.isoformat(),
             "request_fingerprint": _digest(request.model_dump(mode="json", exclude={"candidate_ids"})
                                            | {"candidate_ids": sorted(request.candidate_ids)}),
             "budget_bytes": request.memory_budget_bytes(), "ranking_policy": None,
             "selected_id": None, "candidates": []}

    def finish(response):
        # Keep the public wire schema unchanged, including placeholder constraints.
        Response.validate_json(response.model_dump_json())
        return SelectionResult(response, trace)

    def invalid(field, message):
        return finish(InvalidRequest(**context, status="invalid_request", field=field, message=message))

    def missing(fields):
        return finish(NeedsInformation(**context, status="needs_information",
                      missing_fields=sorted(set(fields)), question="대상·근거·메모리 또는 순위 정보를 확인해 주세요."))

    if request.algorithm_revision != ALGORITHM_REVISION:
        return invalid("/algorithm_revision", "요청한 알고리즘 revision과 실행 코드가 다릅니다.")
    if request.catalog_revision != catalog.revision:
        return invalid("/catalog_revision", "요청과 카탈로그 revision이 다릅니다.")
    if request.placeholder != catalog.placeholder:
        return invalid("/placeholder", "합성 카탈로그와 실제 요청을 혼용할 수 없습니다.")
    if len(set(request.candidate_ids)) != len(request.candidate_ids):
        return invalid("/candidate_ids", "후보 ID가 중복되었습니다.")
    candidates = {c.candidate_id: c for c in catalog.candidates}
    if not set(request.candidate_ids) <= candidates.keys():
        return invalid("/candidate_ids", "고정 카탈로그에 없는 후보입니다.")
    target = catalog.target
    if target is None:
        return missing(["target"])
    for field in ("report_id", "runtime_id", "device_id", "memory_pool_id"):
        if getattr(request, field) != getattr(target, field):
            return invalid("/" + field, "요청과 확인된 대상 연결이 다릅니다.")
    if (target.runtime_backend == "cpu") != (target.device_id == "cpu") and target.runtime_backend is not None:
        return invalid("/device_id", "CPU 런타임과 대상 장치가 일치하지 않습니다.")
    required = ["target." + field for field in ("os", "architecture", "runtime_backend")
                if getattr(target, field) is None]
    if request.available_bytes is None:
        required.append("available_bytes")
    if request.memory_pool_id is None:
        required.append("memory_pool_id")
    if request.device_id != "cpu":
        if request.addressable_memory_limit_bytes is None:
            required.append("addressable_memory_limit_bytes")
        if target.execution_context is None:
            required.append("target.execution_context")
        if target.gpu_vendor is None:
            required.append("target.gpu_vendor")
    if request.workload != Task.INFERENCE and request.dataset_revision is None:
        required.append("dataset_revision")
    if required:
        return missing(required)
    platform_ids = matching_platforms(platforms, target)
    if not platform_ids:
        return missing(["target.platform_support"])
    budget = request.memory_budget_bytes()
    eligible, unknown_fields = [], []
    for identifier in sorted(request.candidate_ids):
        item = candidates[identifier]
        excluded, unknown = [], []
        if not item.model.active or not item.model.accessible:
            excluded.append("inactive_or_inaccessible")
        if item.model.placeholder and not request.placeholder:
            excluded.append("placeholder_model")
        if item.execution_validation == Verification.FAILED:
            excluded.append("execution_failed")
        if item.workload != request.workload:
            excluded.append("workload_mismatch")
        if item.context_tokens < request.min_context_tokens:
            excluded.append("context_below_minimum")
        if item.model.max_context_tokens is None:
            unknown.append("model_max_context_tokens")
        elif item.context_tokens > item.model.max_context_tokens:
            excluded.append("context_exceeds_model_limit")
        if item.training is not None and item.training.dataset_revision != request.dataset_revision:
            excluded.append("dataset_revision_mismatch")
        rows = [r for r in platforms.rows if r.platform_id == item.platform_id
                and r.workload == item.workload and r.backend == item.backend and r.rec07_runner == item.runner]
        if item.platform_id not in platform_ids or item.os != target.os or not rows:
            excluded.append("target_or_backend_mismatch")
        elif any(r.support == "unsupported" for r in rows):
            excluded.append("platform_unsupported")
        elif any(r.support == "unknown" or (r.support == "conditional" and any(
                not item.platform_conditions.get(condition) for condition in r.conditions)) for r in rows):
            unknown.append("platform_support_conditions")
        decision = evaluate(item.cell(), catalog.evidence, as_of=catalog.evidence_as_of,
                            placeholder=item.model.placeholder or request.placeholder)
        if decision.support == Support.UNSUPPORTED:
            excluded.append("unsupported")
        elif decision.support != Support.SUPPORTED:
            unknown.append(decision.reason if decision.support == Support.UNKNOWN else "conditional_support")
        if (item.model.license or "").casefold().strip() in {
                "unknown", "unspecified", "unspecified_upstream_ci_only", "noassertion"}:
            unknown.append("model_license")
        if budget < 0:
            excluded.append("negative_memory_budget")
        if item.memory is None:
            unknown.append("estimated_memory_bytes")
        elif item.memory.bytes > budget:
            excluded.append("memory_exceeds_budget")
        calculator = calculator_policy(item, budget)
        if calculator and calculator["effect"] == "excluded":
            excluded.append("calculator_exceeds_budget")
        evidence = sorted({e.reference for e in catalog.evidence if e.cell == item.cell()
                           and e.collected <= catalog.evidence_as_of <= e.expires})
        disposition = "excluded" if excluded else "unknown" if unknown else "eligible"
        entry = {"candidate_id": identifier, "disposition": disposition,
                 "rules": sorted(set(excluded + unknown)), "support": decision.support.value,
                 "configuration": item.model_dump(mode="json", include={
                     "model", "workload", "runner", "os", "accelerator", "backend", "backend_version",
                     "precision", "quantization", "context_tokens", "batch_size", "training", "platform_id"}),
                 "passed_constraints": [] if disposition != "eligible" else [
                     "active_accessible_model", "single_target", "workload_dataset", "minimum_context",
                     "platform_conditions", "current_exact_cell_evidence", "memory_budget"],
                 "evidence": evidence, "memory_reference": item.memory.reference if item.memory else None,
                 "platform_conditions": {k: sorted(v) for k, v in sorted(item.platform_conditions.items())},
                 "reported_execution_validation": item.execution_validation.value,
                 "score": None}
        if calculator:
            entry["calculator"] = calculator
        trace["candidates"].append(entry)
        if disposition == "eligible":
            eligible.append(item)
        elif disposition == "unknown":
            unknown_fields.extend("candidates." + identifier + "." + field for field in unknown)
    if not eligible:
        if unknown_fields:
            return missing(unknown_fields)
        reasons = ["현재 후보는 작업·대상·문맥·지원 또는 메모리 제약을 충족하지 않습니다."]
        if any("calculator_exceeds_budget" in entry["rules"] for entry in trace["candidates"]):
            reasons.append(CALCULATOR_EXCLUDED)
        return finish(NoCandidates(**context, status="no_candidates", reasons=reasons))

    def measured(field):
        """True when every eligible candidate carries the measurement in one comparison group."""
        values = [getattr(c, field) for c in eligible]
        return all(v is not None for v in values) and len({v.comparison_group for v in values}) == 1

    policy = {"speed": "measured_speed" if measured("speed") else "speed",
              "quality": "measured_quality" if measured("quality") else "quality"}.get(
        request.priority, request.priority)
    rank_field = {"quality": "quality_rank", "speed": "speed_rank"}.get(policy)
    if rank_field:
        absent = ["candidates." + c.candidate_id + "." + rank_field
                  for c in eligible if getattr(c, rank_field) is None]
        if absent:
            return missing(absent)
    trace["ranking_policy"] = policy

    def score(item):
        primary = {"memory": lambda: item.memory.bytes,
                   "context": lambda: -item.context_tokens,
                   "quality": lambda: item.quality_rank,
                   "speed": lambda: item.speed_rank,
                   "measured_speed": lambda: -item.speed.tokens_per_second,
                   "measured_quality": lambda: -item.quality.score}[policy]()
        return (primary, item.install_items, item.memory.bytes, item.candidate_id)

    ordered = sorted(eligible, key=score)
    for entry in trace["candidates"]:
        if entry["disposition"] == "eligible":
            entry["score"] = list(score(candidates[entry["candidate_id"]]))
    trace["selected_id"] = ordered[0].candidate_id

    ranked_field = {"measured_speed": "speed", "measured_quality": "quality"}.get(policy)
    mixed = ranked_field is not None and any(getattr(c, ranked_field).estimated for c in eligible)

    def choice(item):
        reasons = ["작업별 지원 근거와 동일 대상·최소 문맥 제약을 충족했습니다.",
                   f"추정 메모리 {item.memory.bytes} bytes가 예산 {budget} bytes 이내입니다.",
                   "설치·모델 실행은 검증하지 않았습니다."]
        basis = item.memory.provenance()
        if basis == "fitted":
            reasons.append(ESTIMATE_REASONS["memory"])
        elif basis != "measured":
            reasons.append(BASIS_REASONS[basis])
        calculator = calculator_policy(item, budget)
        if calculator and calculator["reason"]:
            reasons.append(calculator["reason"])
        ranking_reason = (MIXED_RANKING_REASONS if mixed else RANKING_REASONS).get(policy)
        if ranking_reason:
            reasons.append(ranking_reason)
        if ranked_field is not None and getattr(item, ranked_field).estimated:
            reasons.append(ESTIMATE_REASONS[policy])
        if request.placeholder:
            reasons.append("합성 fixture 미리보기이며 설치·동의·실행에 사용할 수 없습니다.")
        return Choice(candidate_id=item.candidate_id, model_id=item.model.model_id,
                      model_revision=item.model.revision, license=item.model.license,
                      workload=item.workload, runner=item.runner, os=item.os, backend=item.backend,
                      backend_version=item.backend_version, config_version="config-v1",
                      quantization=item.quantization, context_tokens=item.context_tokens,
                      batch_size=item.batch_size, training=item.training,
                      estimated_memory_bytes=item.memory.bytes, support="supported",
                      execution_validation=Verification.NOT_TESTED.value,
                      confidence=item.memory.confidence, reasons=reasons)

    return finish(Ready(**context, status="ready", selected=choice(ordered[0]),
                        alternatives=[choice(c) for c in ordered[1:]]))
