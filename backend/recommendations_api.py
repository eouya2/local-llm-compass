"""Persist recommendation inputs and the recommendation team's decisions."""
import hashlib
from datetime import datetime, timezone
from functools import partial
from importlib import import_module
import json
import os
import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter, ValidationError
from starlette.exceptions import HTTPException

import catalog as c
from capabilities import host, latest_observation, report_is_fresh, speculative_grants
import datasets
import hardware_snapshots as snapshots
import host_performance
import live_recommendations as live
from model_manifests import dispatchable, draft_problem
import models as m
from recommendation_adapter import RUNNER_BACKENDS, SPECULATIVE_RUNTIMES, select
from runtime_profiles import engine, select_runtimes
import training_estimates

router = APIRouter(prefix="/api/v1", include_in_schema=False)
REVISION = TypeAdapter(m.Revision)
PRECHECK_REVISION = hashlib.sha256(b"compass-backend-recommendation-precheck-v1").hexdigest()


def recommendation_engine():
    """The REC team supplies the engine package in the integration environment."""
    try:
        module = import_module("rec08_selector")
        run = partial(select, module, inputs_path=os.environ.get("REC08_CPU_INPUTS"),
                      platforms_path=os.environ.get("REC08_PLATFORMS_PATH"))
        return run, REVISION.validate_python(module.ALGORITHM_REVISION)
    except (ImportError, AttributeError, ValidationError):
        raise HTTPException(503, "Recommendation engine is unavailable") from None


async def request_body(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, m.RecommendationCreate)


Payload = Annotated[dict, Depends(request_body)]


def owned_report(connection, actor, value):
    """The latest fresh observation, or a manual snapshot's non-executable preview report."""
    if value["snapshot_id"] is not None:
        return snapshots.preview_report(value["snapshot_id"],
                                        snapshots.owned(connection, value["snapshot_id"], actor))
    host(connection, value["host_id"], actor)
    found = c.execute(connection, """SELECT 1 FROM capability_reports
        WHERE id=:id AND host_id=:host AND owner_id=:owner""",
        id=value["report_id"], host=value["host_id"], owner=actor.user_id).first()
    if not found:
        raise HTTPException(404, "Capability report not found")
    current = latest_observation(connection, value["host_id"])
    if current["id"] != value["report_id"] or not report_is_fresh(current["report"], current["now"]):
        raise HTTPException(409, "Recommendation needs the latest fresh capability report")
    return current["report"]


def check_dataset(connection, value, actor):
    dataset = value["dataset"]
    if dataset is None:
        return
    c.dataset_access(connection, dataset["dataset_id"], actor)
    record = c.record(connection, "datasets", dataset["dataset_id"], dataset["revision"])
    if not record.pop("active") or record != dataset:
        raise HTTPException(409, "Dataset does not match an active catalog revision")


def recipe_dataset_revision(connection, actor, value):
    """For the owner's uploaded chat JSONL: the bundled sample revision whose measured MLX recipe may run on it.

    The upload itself was never measured. The adapter offers only options measured on this revision and
    labels them as borrowed; the candidate's training.dataset_revision stays the upload's own.
    """
    from workload_availability import active_sample_dataset  # imports this module

    dataset = value["dataset"]
    if (value["workload"] == "inference" or dataset is None
            or not datasets.is_owner_upload(connection, actor.user_id, dataset)):
        return None
    sample = active_sample_dataset(connection, actor)
    return sample["revision"] if sample is not None and sample["format"] == dataset["format"] else None


def active_models(connection):
    """Active ungated GGUF or independently pinned snapshot revisions only."""
    rows = c.execute(connection, c.select_records("models") + """
        WHERE r.active AND r.format IN ('gguf','mlx','safetensors-snapshot') AND NOT r.gated ORDER BY r.model_id,r.revision
        FOR SHARE OF r""").mappings()
    return [record for record in (c.serialize_record("models", row) for row in rows) if dispatchable(record)]


def validate_decision(decision, value, report, models, runtimes, catalog_revision, algorithm_revision):
    """Check engine output against the exact report, runtimes and catalog sent to it."""
    by_family = {(engine(selection["runtime"])[0], selection["runtime"]["version"],
                  selection["runtime"]["backend"]): selection for selection in runtimes}
    try:
        if not isinstance(decision, dict) or (
            decision.get("contract_version"), decision.get("report_id"), decision.get("placeholder"),
            decision.get("catalog_revision"), decision.get("algorithm_revision")
        ) != ("rec-07-v0.2-draft", value["report_id"], False, catalog_revision, algorithm_revision):
            raise ValueError
        status = decision["status"]
        if status == "needs_information":
            fields = TypeAdapter(list[m.Text]).validate_python(decision["missing_fields"], strict=True)
            if not fields:
                raise ValueError
            return status, fields, []
        if status == "no_candidates":
            return status, [], []
        if status != "ready" or not isinstance(decision["alternatives"], list):
            raise ValueError
        catalog = {(item["model_id"], item["revision"]): item for item in models}
        grants = speculative_grants(decision)
        # C8: where each candidate's memory/speed/quality comes from, as the adapter recorded it per target.
        sources = {candidate_id: value for target in (decision.get("rec08") or {}).get("targets", [])
                   for candidate_id, value in (target.get("evidence") or {}).items()}
        candidates = []
        seen = set()
        for choice in [decision["selected"], *decision["alternatives"]]:
            record = catalog[(choice["model_id"], choice["model_revision"])]
            # The runner names the runtime the candidate was evaluated for (GPU or CPU).
            selection = by_family[(choice["backend"], choice["backend_version"],
                                   RUNNER_BACKENDS[choice["runner"]])]
            runtime = selection["runtime"]
            configuration_backend, model_format = engine(runtime)
            training = choice["training"]
            if choice["workload"] != value["workload"]:
                raise ValueError
            if (value["workload"] != "inference") != (training is not None):
                raise ValueError
            quantization = record["quantization"]
            if training is not None:
                if training["dataset_revision"] != value["dataset"]["revision"]:
                    raise ValueError
                if runtime["name"] == "pytorch":
                    from cuda_training import recipe_matches

                    quantization = "bf16" if value["workload"] == "lora" else "nf4"
                    if record["quantization"] != "bf16" or not recipe_matches({
                            "backend": choice["backend"], "backend_version": choice["backend_version"],
                            "model_id": record["model_id"], "workload": choice["workload"],
                            "quantization": choice["quantization"], "batch_size": choice["batch_size"],
                            "context_length": choice["context_tokens"], "training": training}, runtime):
                        raise ValueError
                elif (runtime["name"] != "mlx-lm" or training["lora_rank"] != 8
                      or training["num_layers"] != 8 or choice["batch_size"] != 2
                      or record["quantization"] != ("8bit" if value["workload"] == "lora" else "4bit")):
                    raise ValueError
                basis = (sources.get(choice["candidate_id"]) or {}).get("memory_basis")
                if basis == "fitted":
                    if (not training_estimates.compatible(record, runtime, choice["workload"])
                            or choice["confidence"] != "low" or choice["context_tokens"] != 512
                            or training["max_seq_length"] != 512 or training["iters"] != 120):
                        raise ValueError
                elif basis not in (None, "measured") and (
                        basis != "borrowed" or runtime["name"] != "mlx-lm"
                        or value.get("recipe_dataset_revision") is None):
                    raise ValueError
            if (choice["backend"], choice["backend_version"], choice["license"], choice["quantization"],
                choice["execution_validation"], choice["os"], choice["support"], record["format"]
            ) != (configuration_backend, runtime["version"], record["license"], quantization,
                  "NOT_TESTED", report["system"]["os"]["value"], "supported", model_format):
                raise ValueError
            grant = grants.get(choice["candidate_id"])
            if grant is not None and (training is not None or runtime["backend"] not in SPECULATIVE_RUNTIMES or draft_problem(
                    record, catalog[(grant["draft_model_id"], grant["draft_model_revision"])]) is not None):
                raise ValueError
            candidate = m.Candidate.model_validate({
                "candidate_id": choice["candidate_id"],
                "configuration": {"schema_version": choice["config_version"], "backend": choice["backend"],
                    "backend_version": choice["backend_version"], "model_id": record["model_id"],
                    "model_revision": record["revision"], "workload": choice["workload"],
                    "context_length": choice["context_tokens"], "batch_size": choice["batch_size"],
                    "quantization": quantization,
                    **({} if choice["training"] is None else {"training": choice["training"]})},
                "estimated_memory_bytes": choice["estimated_memory_bytes"], "confidence": choice["confidence"],
                "reasons": choice["reasons"], "execution_validation": choice["execution_validation"],
                "runtime": {"profile_id": runtime["profile_id"], "backend": runtime["backend"],
                            "device_id": selection["device_id"]},
                "speculative": None if grant is None else {
                    "draft_model_id": grant["draft_model_id"], "num_draft_tokens": grant["num_draft_tokens"]},
                "evidence": sources.get(choice["candidate_id"]),
                "generation_defaults": record.get("generation_defaults"),
            })
            if (candidate.candidate_id in seen or candidate.configuration.context_length < value["min_context_tokens"]
                or not candidate.reasons or candidate.estimated_memory_bytes is None
                or candidate.estimated_memory_bytes > 2**63 - 1):
                raise ValueError
            seen.add(candidate.candidate_id)
            candidates.append(candidate.model_dump())
        return status, [], candidates
    except (KeyError, TypeError, ValueError, ValidationError):
        raise HTTPException(503, "Recommendation engine returned an invalid decision") from None


def store_recommendation(connection, actor, value, report, *, collection=None):
    preview = snapshots.is_preview(report)
    unknown = snapshots.missing_fields(report)
    hardware = None if unknown else snapshots.engine_view(report)
    records = active_models(connection)
    runtimes = select_runtimes(hardware, value["workload"])
    metrics, exclusions, live_state = {}, [], {"status": "disabled"}
    notices = snapshots.notices(report) if preview else []
    if value["workload"] == "inference" and hardware is not None:
        try:
            if collection is None:
                raise ValueError("Inference collection must finish before opening the write transaction")
            metrics, exclusions, live_state = live.persist_collection(connection, collection)
        except (OSError, ValueError):
            raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None
        records = active_models(connection)
    effective = value | {"dataset_revision": (value.get("dataset") or {}).get("revision")}
    if (recipe := recipe_dataset_revision(connection, actor, value)) is not None:
        effective["recipe_dataset_revision"] = recipe
    if preview:
        effective["report_id"] = report["report_id"]
    chat = value.get("purpose", "chat") == "chat" and value["workload"] == "inference"
    catalog_revision = hashlib.sha256(c.canonical(records)).hexdigest()
    algorithm_revision = PRECHECK_REVISION
    # Runtimes were selected before live discovery to choose executable formats (Apple MLX first).
    missing = unknown + [field for field, absent in (
        ("min_context_tokens", effective["min_context_tokens"] is None),
        ("dataset", value["workload"] != "inference" and value["dataset"] is None),
    ) if absent]
    decision = None
    candidates = []
    if missing:
        status = "needs_information"
    elif not runtimes or not records:
        status = "no_candidates"
    else:
        run, algorithm_revision = recommendation_engine()
        # The engine owns candidate construction, memory policy and ranking. Training requests
        # retain the dataset revision and are matched only against measured training options.
        decision = run(request=effective, report=hardware, models=records, runtimes=runtimes,
                       catalog_revision=catalog_revision, algorithm_revision=algorithm_revision,
                       evidence_as_of=datetime.now(timezone.utc).date())
        status, missing, candidates = validate_decision(
            decision, effective, hardware, records, runtimes, catalog_revision, algorithm_revision)
        unknown_memory = {item["model_id"] for target in (decision.get("rec08") or {}).get("targets", [])
                          for item in target.get("estimate_unknown", [])}
        for record in records:
            if record["model_id"] in unknown_memory:
                exclusions.append({"model_id": record["model_id"], "repo": (record.get("hf") or {}).get("repo"),
                                   "reason": "memory_estimate_unknown",
                                   "detail": "캐시 구조·상태 크기 근거가 없어 메모리 적합성을 추정하지 않았습니다."})
        by_model = {record["model_id"]: record for record in records}
        memory_notes = 0
        for target in (decision.get("rec08") or {}).get("targets", []):
            exclusions.extend(target.get("runtime_exclusions", []))
            if value["workload"] != "inference":
                continue
            grouped = {}
            for row in (target.get("trace") or {}).get("candidates", []):
                identifier = (row.get("configuration", {}).get("model") or {}).get("model_id")
                if identifier and "context_below_minimum" not in row["rules"]:
                    grouped.setdefault(identifier, []).append(row)
            for identifier, rows in grouped.items():
                if not all("memory_exceeds_budget" in row["rules"] for row in rows):
                    continue
                detail = "검사한 최소 문맥 충족 설정의 메모리 근거가 장치 예산을 초과합니다."
                required = [(row.get("calculator") or {}).get("selection_memory_bytes") for row in rows]
                required = [amount for amount in required if type(amount) is int and amount > 0]
                request_info = target.get("request") or {}
                if required and type(request_info.get("available_bytes")) is int:
                    budget = max(0, request_info["available_bytes"] - request_info["reserved_bytes"])
                    limit = request_info.get("addressable_memory_limit_bytes")
                    if limit is not None:
                        budget = min(budget, limit)
                    detail += f" 최소 {min(required) / 2**30:.1f} GiB > 예산 {budget / 2**30:.1f} GiB."
                detail += " 미실측 추정에 따른 제외는 실제 실행 불가를 확정하지 않습니다."
                repo = (by_model.get(identifier, {}).get("hf") or {}).get("repo")
                exclusions.append({"model_id": identifier, "repo": repo, "reason": "insufficient_resources",
                                   "backend": target["backend"], "detail": detail})
                if memory_notes < 5:
                    notices.append(f"미선택: {repo or identifier} ({target['backend']}) · {detail}")
                    memory_notes += 1
        if value["workload"] == "inference":
            candidates = live.annotate(candidates, metrics, records, value.get("purpose", "chat"), value["priority"])
            decision["purpose_ranking"] = {
                "purpose": value.get("purpose", "chat"),
                "candidate_ids": [candidate["candidate_id"] for candidate in candidates],
                "comparison": "matched_setup_partial_order_capacity_tiebreak",
            }
        if chat and candidates:
            context = min(candidate["configuration"]["context_length"] for candidate in candidates)
            if context < 8192:
                notices.append("일부 대안은 권장 문맥 8,192보다 짧습니다. 해당 설정은 짧은 대화용이며 긴 대화에는 더 긴 문맥 후보를 선택하세요.")
            elif context < 16384:
                notices.append("일부 대안은 권장 문맥 16,384보다 짧은 8,192 토큰 이상입니다. 모델 크기와 문맥의 절충안입니다.")
    if value["workload"] != "inference" and not missing:
        for target in (decision or {}).get("rec08", {}).get("targets", []):
            reason = target.get("reason")
            details = (target.get("response") or {}).get("reasons", [])
            if any(detail.startswith("insufficient_resources:") for detail in details):
                reason = "insufficient_resources"
            if reason in ("training_not_measured", "training_runtime_unavailable", "insufficient_resources"):
                exclusions.append({"reason": reason, "backend": target["backend"],
                                   "detail": details[0] if details else reason})
        if not candidates and not exclusions:
            exclusions.append({"reason": "training_not_measured", "backend": None,
                               "detail": "이 플랫폼·런타임에 적용 가능한 실측 또는 추정 학습 설정이 없습니다."})
        if any((candidate["evidence"] or {}).get("memory_basis") == "borrowed" for candidate in candidates):
            notices.append("‘차용’ 후보의 메모리·시간 근거는 기본 예제 데이터셋으로 실측한 값입니다. "
                           "올린 데이터로 측정한 값이 아니므로 실제 사용량과 시간은 다를 수 있습니다.")
    identifier = "rec_" + uuid4().hex
    response = m.Recommendation.model_validate({
        "recommendation_id": identifier, "input": value, "status": status, "missing_fields": missing,
        "candidates": candidates, "algorithm_revision": algorithm_revision, "catalog_revision": catalog_revision,
        "notices": notices, "exclusions": exclusions, "live_search": live_state,
    }).model_dump()
    dataset = value["dataset"] or {}
    # Each candidate's runtime.profile_id selects its full Lease.runtime from `runtimes` for plans.
    snapshot = {"response": host_performance.without_observations(response), "engine_decision": decision,
                "runtimes": runtimes, "catalog": records,
                "min_context_source": "user" if value["min_context_tokens"] is not None else None}
    if preview:
        snapshot["preview_report"] = report  # user-reported values, never an observation
    c.execute(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,snapshot_id,
        dataset_id,dataset_revision,workload,priority,status,algorithm_revision,catalog_revision,decision_snapshot)
        VALUES (:id,:owner,:host_id,:report_id,:snapshot_id,:dataset_id,:dataset_revision,
          :workload,:priority,:status,:algorithm,:catalog,CAST(:snapshot AS jsonb))""",
        **value, id=identifier, owner=actor.user_id, dataset_id=dataset.get("dataset_id"),
        dataset_revision=dataset.get("revision"), status=status, algorithm=algorithm_revision,
        catalog=catalog_revision, snapshot=json.dumps(snapshot, allow_nan=False))
    for candidate in candidates:
        configuration = candidate["configuration"]
        c.execute(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,
            estimated_memory_bytes,confidence,reasons,execution_validation)
            VALUES (:rec,:candidate_id,:model,:rev,CAST(:configuration AS jsonb),
              :estimated_memory_bytes,:confidence,CAST(:reasons AS jsonb),:execution_validation)""",
            candidate_id=candidate["candidate_id"], estimated_memory_bytes=candidate["estimated_memory_bytes"],
            confidence=candidate["confidence"], execution_validation=candidate["execution_validation"],
            configuration=json.dumps(configuration), reasons=json.dumps(candidate["reasons"]),
            rec=identifier, model=configuration["model_id"], rev=configuration["model_revision"])
    return response


def saved_response(connection, request, actor, value):
    """Short read-only preflight; final writes still use the shared idempotency implementation."""
    key = request.headers.get("Idempotency-Key", "")
    if re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key) is None:
        raise HTTPException(400, "Valid Idempotency-Key required")
    existing = c.execute(connection, """SELECT 1 FROM idempotency_records
        WHERE principal_kind='user' AND principal_id=:owner AND method='POST' AND path=:path AND key=:key""",
        owner=actor.user_id, path=request.url.path, key=key).first()
    if existing is None:
        return None

    def changed():
        raise HTTPException(409, "Saved request changed during replay; retry with the same key")

    return c.replayable(connection, request, actor, value, 201, changed)


@router.post("/recommendations")
def create(request: Request, actor: c.Actor, value: Payload):
    if value["workload"] != "inference":
        # Training does not perform live I/O and keeps its measured-only transaction path.
        with c.transaction(actor) as connection:
            def create_training_snapshot():
                report = owned_report(connection, actor, value)
                check_dataset(connection, value, actor)
                response = store_recommendation(connection, actor, value, report)
                return host_performance.annotate(connection, actor.user_id, value["host_id"], response)

            return c.replayable(connection, request, actor, value, 201, create_training_snapshot)

    # Finish and close all ownership/catalog reads before any remote metadata/file I/O.
    with c.transaction(actor) as connection:
        replay = saved_response(connection, request, actor, value)
        if replay is not None:
            return replay
        report = owned_report(connection, actor, value)
        check_dataset(connection, value, actor)
        records = active_models(connection)
        report_snapshot, catalog_snapshot = c.canonical(report), c.canonical(records)
    try:
        hardware = None if snapshots.missing_fields(report) else snapshots.engine_view(report)
        collection = live.collect(records, select_runtimes(hardware, value["workload"]), value,
                                  report=hardware) if hardware is not None else None
    except (OSError, ValueError):
        raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None

    # Recheck the key and every mutable input before importing any discovered models or persisting
    # a recommendation. A report/catalog change aborts this transaction, including its replay row.
    with c.transaction(actor) as connection:
        def create_snapshot():
            current = owned_report(connection, actor, value)
            check_dataset(connection, value, actor)
            if c.canonical(current) != report_snapshot:
                raise HTTPException(409, "Hardware report changed while collecting the recommendation")
            if c.canonical(active_models(connection)) != catalog_snapshot:
                raise HTTPException(409, "Model catalog changed while collecting the recommendation")
            response = store_recommendation(connection, actor, value, current, collection=collection)
            return host_performance.annotate(connection, actor.user_id, value["host_id"], response)

        return c.replayable(connection, request, actor, value, 201, create_snapshot)


@router.get("/recommendations/{recommendation_id}")
def get(recommendation_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        saved = c.execute(connection, """SELECT host_id,decision_snapshot FROM recommendations
            WHERE id=:id AND owner_id=:owner""", id=recommendation_id, owner=actor.user_id).mappings().first()
        if saved is None:
            raise HTTPException(404, "Recommendation not found")
        if "response" not in saved["decision_snapshot"]:
            raise HTTPException(409, "Recommendation predates stored responses")
        try:
            response = historical_response(saved["decision_snapshot"])
        except (ValidationError, KeyError, TypeError, ValueError):
            raise HTTPException(409, "Recommendation predates per-candidate runtimes") from None
        return host_performance.annotate(connection, actor.user_id, saved["host_id"], response)


def historical_response(snapshot):
    """Project #63's single pinned CPU profile on read; never rewrite its immutable snapshot."""
    response = snapshot["response"]
    legacy = snapshot.get("runtime") or {}
    candidates = []
    for candidate in response["candidates"]:
        if "runtime" not in candidate:
            configuration = candidate["configuration"]
            if (legacy.get("name"), legacy.get("backend"), legacy.get("version")) != (
                    "llama.cpp", "cpu", configuration["backend_version"]) or configuration["backend"] != "llama.cpp":
                raise ValueError("Legacy candidate has no pinned matching CPU runtime")
            candidate = candidate | {"runtime": {"profile_id": legacy["profile_id"], "backend": "cpu", "device_id": "cpu"}}
        candidates.append(candidate)
    return m.Recommendation.model_validate(response | {"candidates": candidates}).model_dump()
