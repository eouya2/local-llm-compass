"""Translate an owned hardware observation and configured CPU evidence for REC-08."""
from datetime import date
from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from starlette.exceptions import HTTPException

from contract import ROOT
import models as m

Reference = Annotated[str, Field(pattern=r"^https://[^\s]+$")]


class CPUOption(m.Contract):
    model_id: m.ID
    model_revision: m.Revision
    model_checksum: m.Digest
    runtime_checksum: m.Digest
    platform_id: m.ID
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


class CPUInputs(m.Contract):
    schema_version: Literal["rec08-cpu-inputs-v1"]
    reserved_bytes: int = Field(ge=0, le=2**63 - 1)
    options: list[CPUOption] = Field(max_length=1000)


def observed(field, kind):
    value = field.get("value")
    return value if field.get("status") == "observed" and type(value) is kind else None


def same_cpu(pinned, observed_model):
    if pinned is None:
        return True
    return observed_model is not None and " ".join(pinned.split()) == " ".join(observed_model.split())


def cpu_pool(report):
    # Match the CPU's pool in this execution environment, never a separate GPU or physical host.
    # Apple Silicon reports the CPU's RAM as `shared_system` once Metal confirms unified memory.
    ids = set(report.get("cpu", {}).get("memory_pool_ids", []))
    pools = [p for p in report["memory"]["pools"] if p["id"] in ids
             and p["scope"] == "execution_environment" and p["kind"] in {"system_ram", "shared_system"}]
    if len(pools) != 1:
        return None, None
    pool = pools[0]
    value = observed(pool["available_bytes"], int)
    return pool["id"], value if value is not None and value >= 0 else None


@lru_cache(maxsize=2)
def load_platforms(path):
    from rec06_contract import load_catalog

    return load_catalog(path)


def select(selector, *, request, report, models, runtime, catalog_revision, algorithm_revision,
           evidence_as_of, inputs_path, platforms_path=None):
    from rec07_contract import NeedsInformation, Request
    from support_matrix import Evidence, EvidenceKind, Support

    pool_id, available = cpu_pool(report)
    context = observed(report["system"]["execution_context"], str)
    os_name = observed(report["system"]["os"], str)
    architecture = observed(report["system"]["architecture"], str)
    cpu_model = observed(report["cpu"]["model"], str)
    missing = [key for key, absent in (
        ("memory_pool_id", pool_id is None), ("available_bytes", available is None),
        ("target.platform", os_name is None or architecture is None),
        ("target.container_runtime", context == "container"),
        ("memory_reservation_policy", not inputs_path),
    ) if absent]
    identity = dict(contract_version="rec-07-v0.2-draft", report_id=request["report_id"],
                    placeholder=False, algorithm_revision=algorithm_revision, catalog_revision=catalog_revision)
    if missing:
        return NeedsInformation(**identity, status="needs_information", missing_fields=missing,
                                question="진단 관측값과 추천 정책을 확인해 주세요.").model_dump(mode="json")

    try:
        inputs = CPUInputs.model_validate_json(Path(inputs_path).read_bytes())
        path = Path(platforms_path) if platforms_path else ROOT.parent / "recommendation/contracts/rec06/catalog.json"
        platforms = load_platforms(path.resolve())
        target = selector.Target(report_id=request["report_id"], runtime_id=runtime["profile_id"],
            device_id="cpu", memory_pool_id=pool_id, os=os_name, architecture=architecture,
            execution_context=context, runtime_backend="cpu")
        platform_ids = selector.matching_platforms(platforms, target)
        candidates, evidence, rejected = [], [], []
        records = {(record["model_id"], record["revision"], record["checksum"]): record for record in models}
        for index, option in enumerate(inputs.options):
            conditions = {condition for row in platforms.rows
                          if (row.platform_id, row.workload, row.backend, row.rec07_runner)
                          == (option.platform_id, "inference", "llama.cpp", "cpu-native")
                          for condition in row.conditions}
            if set(option.platform_conditions) - conditions:
                raise ValueError("Unknown CPU platform condition")
            record = records.get((option.model_id, option.model_revision, option.model_checksum))
            reasons = [reason for reason, invalid in (
                ("model_revision_checksum_evidence", record is None),
                ("runtime_checksum_evidence", option.runtime_checksum != runtime["checksum"]),
                ("platform_evidence", option.platform_id not in platform_ids),
                ("exact_cpu_model_evidence", not same_cpu(option.cpu_model, cpu_model)),
                ("current_support_evidence", not option.collected <= evidence_as_of <= option.expires),
                ("cpu_batch_policy", option.batch_size != min(option.context_tokens, 512)),
            ) if invalid]
            if reasons:
                rejected.append({"option_index": index, "reasons": reasons})
                continue
            model = selector.ModelIdentity(model_id=option.model_id, revision=option.model_revision,
                license=record["license"], active=True, accessible=True, placeholder=False,
                max_context_tokens=option.max_context_tokens)
            settings = selector.Option.model_validate_json(json.dumps({
                "workload": "inference", "runner": "cpu-native", "os": os_name, "accelerator": "cpu",
                "backend": "llama.cpp", "backend_version": runtime["version"],
                "precision": record["quantization"] or record["format"], "quantization": record["quantization"],
                "context_tokens": option.context_tokens, "batch_size": option.batch_size, "training": None,
                "platform_id": option.platform_id, "platform_conditions": option.platform_conditions,
                "memory": {"bytes": option.memory_bytes, "confidence": option.memory_confidence,
                           "reference": option.memory_reference},
                "quality_rank": option.quality_rank, "speed_rank": option.speed_rank, "install_items": 2,
            }))
            candidate, = selector.expand_candidates(model, [settings])
            candidates.append(candidate)
            evidence.append(Evidence(candidate.cell(), EvidenceKind.DOCUMENTATION, Support.SUPPORTED,
                                     option.support_reference, option.collected, option.expires))
        if not candidates:
            return NeedsInformation(**identity, status="needs_information",
                missing_fields=list(dict.fromkeys(reason for item in rejected for reason in item["reasons"]))
                    or ["model_support_evidence"],
                question="현재 플랫폼·런타임에 맞는 모델 근거를 확인해 주세요.").model_dump(mode="json") | {
                    "rec08": {"input_rejections": rejected}}
        snapshot = selector.CatalogSnapshot(revision=identity["catalog_revision"], placeholder=False,
            evidence_as_of=evidence_as_of, target=target, candidates=candidates, evidence=evidence)
        engine_request = Request.model_validate_json(json.dumps(identity | {
            "runtime_id": target.runtime_id, "device_id": target.device_id,
            "addressable_memory_limit_bytes": None, "workload": request["workload"], "priority": request["priority"],
            "candidate_ids": [item.candidate_id for item in candidates], "memory_pool_id": pool_id,
            "available_bytes": available, "reserved_bytes": inputs.reserved_bytes,
            "min_context_tokens": request["min_context_tokens"], "dataset_revision": None,
        }))
        result = selector.recommend_with_trace(engine_request, snapshot, platforms)
    except (OSError, ValueError):
        raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None
    return result.response.model_dump(mode="json") | {
        "rec08": {"request": engine_request.model_dump(mode="json"), "catalog": snapshot.model_dump(mode="json"),
                  "trace": result.trace, "input_rejections": rejected},
    }
