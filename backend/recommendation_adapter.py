"""Translate an owned hardware observation and configured evidence into REC-08 targets.

One selector Target per applicable runtime (runtime_profiles.select_runtimes): MLX and GPU targets
first, then the platform's CPU target. Every target's request, catalog and trace is persisted; a GPU
target that cannot be measured is skipped with a recorded reason and never blocks the CPU result.
A target only considers catalog models of the format its runtime executes (MLX: mlx, llama.cpp: gguf).
"""
from datetime import date
from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from starlette.exceptions import HTTPException

from contract import ROOT
from model_manifests import draft_problem
import models as m
from runtime_profiles import engine

Reference = Annotated[str, Field(pattern=r"^https://[^\s]+$")]
# REC-07 runner per runtime backend. Vulkan has no REC-07 runner yet, so it is never recommended.
RUNNERS = {"cpu": "cpu-native", "metal": "metal-native", "cuda": "cuda-worker", "mlx": "mlx-native"}
RUNNER_BACKENDS = {runner: backend for backend, runner in RUNNERS.items()}
# MLX executes on the Apple GPU through Metal: REC-06 matches it as an apple-metal target.
TARGET_BACKENDS = {"mlx": "metal"}
# Runtimes with a speculative draft path: mlx-lm, and llama-server (`-md`) on every llama.cpp backend.
SPECULATIVE_RUNTIMES = frozenset({"mlx", "cpu", "metal", "cuda", "vulkan"})


class InputSpeed(m.Contract):
    """HW-05 measured generation speed; REC-08 compares it only within one comparison_group."""
    tokens_per_second: float = Field(gt=0, allow_inf_nan=False)
    comparison_group: m.Text
    reference: Reference


class InputQuality(m.Contract):
    """Measured accuracy of this exact model file on a fixed, versioned eval set (same on every platform).

    REC-08 compares it only within one comparison_group (the eval set and its version).
    """
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    comparison_group: m.Text
    reference: Reference


class InputOption(m.Contract):
    model_id: m.ID
    model_revision: m.Revision
    model_checksum: m.Digest
    runtime_checksum: m.Digest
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


class Inputs(m.Contract):
    schema_version: Literal["rec08-cpu-inputs-v1"]
    reserved_bytes: int = Field(ge=0, le=2**63 - 1)
    options: list[InputOption] = Field(max_length=1000)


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


def evaluate(selector, *, request, selection, target_info, inputs, platforms, models, cpu_model, identity,
             evidence_as_of):
    """Run REC-08 for one target; returns (entry, response) with response=None when skipped."""
    from rec07_contract import NeedsInformation, Request
    from support_matrix import Evidence, EvidenceKind, Support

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
    candidates, evidence, grants, dropped = [], [], {}, []
    configuration_backend, model_format = engine(runtime)
    # A runtime only runs its own model format: MLX snapshots on MLX, GGUF files on llama.cpp.
    records = {(record["model_id"], record["revision"], record["checksum"]): record for record in models
               if record["format"] == model_format}
    for option in inputs.options:
        record = records.get((option.model_id, option.model_revision, option.model_checksum))
        if (record is None or option.backend != backend or option.runtime_checksum != runtime["checksum"]
                or option.platform_id not in platform_ids
                or not same_cpu(option.cpu_model, cpu_model)
                or not option.collected <= evidence_as_of <= option.expires
                or option.batch_size != min(option.context_tokens, 512)):
            continue
        model = selector.ModelIdentity(model_id=option.model_id, revision=option.model_revision,
            license=record["license"], active=True, accessible=True, placeholder=False,
            max_context_tokens=option.max_context_tokens)
        grant, reason = speculation(option, record, models, backend)
        settings = selector.Option.model_validate_json(json.dumps({
            "workload": "inference", "runner": RUNNERS[backend], "os": target.os,
            "accelerator": TARGET_BACKENDS.get(backend, backend),
            "backend": configuration_backend, "backend_version": runtime["version"],
            "precision": record["quantization"] or record["format"], "quantization": record["quantization"],
            "context_tokens": option.context_tokens, "batch_size": option.batch_size, "training": None,
            "platform_id": option.platform_id, "platform_conditions": option.platform_conditions,
            "memory": {"bytes": option.memory_bytes, "confidence": option.memory_confidence,
                       "reference": option.memory_reference},
            "quality_rank": option.quality_rank, "speed_rank": option.speed_rank,
            "speed": option.speed.model_dump() if option.speed else None,
            "quality": option.quality.model_dump() if option.quality else None,
            "install_items": 2 + len(runtime["extra_artifacts"]) + (grant is not None),
        }))
        candidate, = selector.expand_candidates(model, [settings])
        candidates.append(candidate)
        if grant is not None:
            grants[candidate.candidate_id] = grant
        elif reason is not None:
            # Fail closed: the candidate stays (its memory figure includes the draft) without speculation.
            dropped.append({"candidate_id": candidate.candidate_id, "model_id": option.model_id,
                            "draft_model_id": option.speculative.draft_model_id, "reason": reason})
        evidence.append(Evidence(candidate.cell(), EvidenceKind.DOCUMENTATION, Support.SUPPORTED,
                                 option.support_reference, option.collected, option.expires))
    if not candidates:
        if gpu:
            return entry | {"status": "skipped", "reason": "no_option_evidence"}, None
        response = NeedsInformation(**identity, status="needs_information",
            missing_fields=["exact_cpu_model_evidence"],
            question="현재 플랫폼·런타임에 맞는 모델 근거를 확인해 주세요.").model_dump(mode="json")
        return entry | {"status": "needs_information", "response": response}, response
    snapshot = selector.CatalogSnapshot(revision=identity["catalog_revision"], placeholder=False,
        evidence_as_of=evidence_as_of, target=target, candidates=candidates, evidence=evidence)
    engine_request = Request.model_validate_json(json.dumps(identity | {
        "runtime_id": target.runtime_id, "device_id": target.device_id,
        "addressable_memory_limit_bytes": target_info["limit"] if gpu else None,
        "workload": request["workload"], "priority": request["priority"],
        "candidate_ids": [item.candidate_id for item in candidates], "memory_pool_id": target.memory_pool_id,
        "available_bytes": target_info["available"], "reserved_bytes": inputs.reserved_bytes,
        "min_context_tokens": request["min_context_tokens"], "dataset_revision": None,
    }))
    result = selector.recommend_with_trace(engine_request, snapshot, platforms)
    response = result.response.model_dump(mode="json")
    return entry | {"status": "selected", "request": engine_request.model_dump(mode="json"),
                    "catalog": snapshot.model_dump(mode="json"), "trace": result.trace,
                    "speculative": grants, "speculative_dropped": dropped, "response": response}, response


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


def merge(identity, responses):
    """GPU-first concatenation of ready rankings; otherwise the combined reason to ask or stop."""
    from rec07_contract import Response

    ready = [r for r in responses if r["status"] == "ready"]
    if ready:
        choices = [choice for r in ready for choice in (r["selected"], *r["alternatives"])]
        if len({choice["candidate_id"] for choice in choices}) != len(choices):
            raise ValueError("duplicate candidate across targets")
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
        base = dict(report_id=request["report_id"], os=os_name, architecture=architecture,
                    execution_context=context)
        targets, responses = [], []
        for selection in runtimes:
            runtime = selection["runtime"]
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
                                       identity=identity, evidence_as_of=evidence_as_of)
            targets.append(entry)
            if response is not None:
                responses.append(response)
        if not responses:
            raise ValueError("no CPU target for the report platform")
        result = merge(identity, responses)
    except (OSError, ValueError):
        raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None
    return result | {"rec08": {"targets": targets}}
