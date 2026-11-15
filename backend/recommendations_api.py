"""Persist recommendation inputs and the recommendation team's decisions."""
import hashlib
from datetime import datetime, timezone
from functools import partial
from importlib import import_module
import json
import os
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter, ValidationError
from starlette.exceptions import HTTPException

import catalog as c
from capabilities import host, latest_observation, report_is_fresh, speculative_grants
import host_performance
import live_recommendations as live
from model_manifests import dispatchable, draft_problem
import models as m
from recommendation_adapter import RUNNER_BACKENDS, SPECULATIVE_RUNTIMES, select
from runtime_profiles import engine, select_runtimes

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
    if value["snapshot_id"] is not None:
        found = c.execute(connection, "SELECT id FROM hardware_snapshots WHERE id=:id AND owner_id=:owner",
                          id=value["snapshot_id"], owner=actor.user_id).first()
        if not found:
            raise HTTPException(404, "Hardware snapshot not found")
        return None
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


def active_models(connection):
    """Active ungated GGUF files and MLX snapshots; an MLX record without a matching pinned manifest
    could never be leased, so it is not offered to the selector either."""
    rows = c.execute(connection, c.select_records("models") + """
        WHERE r.active AND r.format IN ('gguf','mlx') AND NOT r.gated ORDER BY r.model_id,r.revision
        FOR SHARE OF r""").mappings()
    return [record for record in (c.serialize_record("models", row) for row in rows) if dispatchable(record)]


def validate_decision(decision, value, report, models, runtimes, catalog_revision, algorithm_revision):
    """Check engine output against the exact report, runtimes and catalog sent to it."""
    by_backend = {selection["runtime"]["backend"]: selection for selection in runtimes}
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
            selection = by_backend[RUNNER_BACKENDS[choice["runner"]]]
            runtime = selection["runtime"]
            configuration_backend, model_format = engine(runtime)
            if (choice["workload"], choice["backend"], choice["backend_version"],
                choice["license"], choice["quantization"], choice["training"], choice["execution_validation"],
                choice["os"], choice["support"], record["format"]
            ) != ("inference", configuration_backend, runtime["version"], record["license"],
                  record["quantization"], None, "NOT_TESTED", report["system"]["os"]["value"], "supported",
                  model_format):
                raise ValueError
            grant = grants.get(choice["candidate_id"])
            if grant is not None and (runtime["backend"] not in SPECULATIVE_RUNTIMES or draft_problem(
                    record, catalog[(grant["draft_model_id"], grant["draft_model_revision"])]) is not None):
                raise ValueError
            candidate = m.Candidate.model_validate({
                "candidate_id": choice["candidate_id"],
                "configuration": {"schema_version": choice["config_version"], "backend": choice["backend"],
                    "backend_version": choice["backend_version"], "model_id": record["model_id"],
                    "model_revision": record["revision"], "workload": choice["workload"],
                    "context_length": choice["context_tokens"], "batch_size": choice["batch_size"],
                    "quantization": record["quantization"]},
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


def store_recommendation(connection, actor, value, report):
    records = active_models(connection)
    runtimes = select_runtimes(report)
    metrics, exclusions, live_state = {}, [], {"status": "disabled"}
    notices = []
    if value["workload"] == "inference" and report is not None:
        try:
            metrics, exclusions, live_state = live.prepare(connection, records, runtimes, value)
        except (OSError, ValueError):
            raise HTTPException(503, "Recommendation evidence configuration is unavailable") from None
        records = active_models(connection)
        for record in records:
            if not metrics.get(record["model_id"]):
                exclusions.append({"model_id": record["model_id"], "repo": (record.get("hf") or {}).get("repo"),
                                   "reason": "no_performance_figures"})
    effective = dict(value)
    effective["performance_model_ids"] = list(metrics)
    chat = value.get("purpose", "chat_ko") in {"chat", "chat_ko"} and value["workload"] == "inference"
    if chat:
        effective["min_context_tokens"] = max(value["min_context_tokens"] or 1, 16384)
    catalog_revision = hashlib.sha256(c.canonical(records)).hexdigest()
    algorithm_revision = PRECHECK_REVISION
    # Runtimes were selected before live discovery to choose executable formats (Apple MLX first).
    missing = [field for field, absent in (
        ("report_id", report is None), ("min_context_tokens", effective["min_context_tokens"] is None),
        ("dataset", value["workload"] != "inference" and value["dataset"] is None),
    ) if absent]
    decision = None
    candidates = []
    if missing:
        status = "needs_information"
    elif not runtimes or not records or not metrics or value["workload"] != "inference":
        status = "no_candidates"
    else:
        run, algorithm_revision = recommendation_engine()
        # The engine owns candidate construction, memory policy and ranking.
        thresholds = [effective["min_context_tokens"]]
        if chat and (value["min_context_tokens"] or 1) < 16384:
            thresholds += [max(value["min_context_tokens"] or 1, 8192), value["min_context_tokens"] or 2048]
        for threshold in dict.fromkeys(thresholds):
            effective["min_context_tokens"] = threshold
            decision = run(request=effective, report=report, models=records, runtimes=runtimes,
                           catalog_revision=catalog_revision, algorithm_revision=algorithm_revision,
                           evidence_as_of=datetime.now(timezone.utc).date())
            status, missing, candidates = validate_decision(
                decision, effective, report, records, runtimes, catalog_revision, algorithm_revision)
            if status != "no_candidates":
                break
        candidates = live.annotate(candidates, metrics, records, value.get("purpose", "chat_ko"), value["priority"])
        decision["purpose_ranking"] = {
            "purpose": value.get("purpose", "chat_ko"),
            "candidate_ids": [candidate["candidate_id"] for candidate in candidates],
            "comparison": "same_source_setup_and_benchmark_coverage_only",
        }
        if chat and candidates:
            context = min(candidate["configuration"]["context_length"] for candidate in candidates)
            if context < 8192:
                notices.append("대화 권장 문맥 8,192 토큰도 확보하지 못했습니다. 짧은 대화만 가능하며 긴 대화는 지원하지 않습니다.")
            elif context < 16384:
                notices.append("자원/모델 한계로 권장 문맥 16,384 대신 8,192 토큰 이상을 사용합니다.")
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


@router.post("/recommendations")
def create(request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        def create_snapshot():
            report = owned_report(connection, actor, value)
            check_dataset(connection, value, actor)
            response = store_recommendation(connection, actor, value, report)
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
            response = m.Recommendation.model_validate(saved["decision_snapshot"]["response"]).model_dump()
        except ValidationError:
            raise HTTPException(409, "Recommendation predates per-candidate runtimes") from None
        return host_performance.annotate(connection, actor.user_id, saved["host_id"], response)
