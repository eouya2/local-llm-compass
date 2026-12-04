"""Read-only admission facts for the latest owned report; no remote discovery or saved decisions."""
import hashlib
from datetime import datetime, timezone

from fastapi import APIRouter
from starlette.exceptions import HTTPException

import catalog as c
import datasets
import models as m
import recommendations_api as recommendations
from runner_lifecycle import Policy, host_rows
from runtime_profiles import engine, select_runtimes

router = APIRouter(prefix="/api/v1", include_in_schema=False)
DEFAULT_DATASET = "compass-ko-sample-v1"
TRAINING_MIN_CONTEXT = 256


def unavailable(reason, detail):
    return m.WorkloadSupport(available=False, reason=reason, detail=detail, candidate_count=0).model_dump()


def active_sample_dataset(connection, actor):
    """The same single active sample revision offered to training, including its served byte identity."""
    rows = c.execute(connection, c.select_records("datasets") + """
        JOIN datasets d ON d.id=r.dataset_id
        WHERE r.active AND r.dataset_id=:id AND r.split='train'
          AND (d.owner_id=:owner OR d.visibility='public_example')
        ORDER BY r.revision FOR SHARE OF r""", id=DEFAULT_DATASET, owner=actor.user_id).mappings().all()
    if len(rows) != 1:
        return None
    record = c.serialize_record("datasets", rows[0])
    record.pop("active")
    try:
        datasets.dataset_manifest(record)
    except (OSError, ValueError, KeyError):
        return None
    return record


def runtime_information_missing(report):
    """Do not turn an unobserved platform/GPU/driver into a hardware impossibility claim."""
    system = report["system"]
    if any(system[key].get("status") != "observed" for key in ("os", "architecture")):
        return True
    inventory = report.get("gpu_inventory") or {}
    if inventory.get("status") != "complete":
        return True
    if system["os"]["value"] == "linux" and system["execution_context"].get("status") != "observed":
        return True
    for device in inventory.get("devices", []):
        if device["vendor"].get("status") != "observed":
            return True
        if device["vendor"].get("value") == "nvidia" and device["driver_version"].get("status") != "observed":
            return True
    return False


def training_support(host_id, report, dataset, records, workload):
    """Use the production selector and output validator without storing a recommendation."""
    runtimes = select_runtimes(report, workload)
    if not runtimes:
        if runtime_information_missing(report):
            return unavailable("training_information_missing", "플랫폼·GPU·실행 환경·드라이버 관측이 부족해 지원 학습 런타임을 확인하지 못했습니다.")
        return unavailable("training_runtime_unavailable", "현재 관측 환경에 적용되는 고정 MLX/CUDA 학습 런타임이 없습니다. 하드웨어 자체의 학습 불가능 판정은 아닙니다.")
    if dataset is None:
        return unavailable("dataset_unavailable", "기본 예제 데이터셋의 단일 활성 revision과 제공 파일을 확인하지 못했습니다.")
    formats = {engine(selection["runtime"])[1] for selection in runtimes}
    if not any(record["format"] in formats for record in records):
        return unavailable("training_catalog_unavailable", "적용 가능한 학습 런타임 형식의 활성·무게이트 모델이 카탈로그에 없습니다.")
    value = m.RecommendationCreate(host_id=host_id, report_id=report["report_id"], workload=workload,
        priority="memory", purpose="chat", live_search=False, dataset=dataset,
        min_context_tokens=TRAINING_MIN_CONTEXT).model_dump()
    effective = value | {"dataset_revision": dataset["revision"]}
    catalog_revision = hashlib.sha256(c.canonical(records)).hexdigest()
    try:
        run, algorithm_revision = recommendations.recommendation_engine()
        decision = run(request=effective, report=report, models=records, runtimes=runtimes,
            catalog_revision=catalog_revision, algorithm_revision=algorithm_revision,
            evidence_as_of=datetime.now(timezone.utc).date())
        status, missing, candidates = recommendations.validate_decision(
            decision, effective, report, records, runtimes, catalog_revision, algorithm_revision)
    except HTTPException as error:
        if error.status_code != 503:
            raise
        return unavailable("training_evidence_unavailable", "학습 근거 또는 추천 엔진 설정을 읽거나 검증하지 못했습니다.")
    if status == "ready" and candidates:
        estimated = sum((c["evidence"] or {}).get("memory") == "estimated" for c in candidates)
        return m.WorkloadSupport(available=True, reason=None, candidate_count=len(candidates),
            detail=f"기본 예제와 현재 보고서 기준 {workload.upper()} 학습 설정 {len(candidates)}개(메모리 추정 {estimated}개). 실행 전 계획과 동의가 필요합니다.").model_dump()
    if status == "needs_information":
        return unavailable("training_information_missing", "학습 적합성 판단에 필요한 관측·정책 정보가 없습니다: " + ", ".join(missing))
    targets = (decision.get("rec08") or {}).get("targets", [])
    if any("memory_exceeds_budget" in row.get("rules", [])
           for target in targets for row in (target.get("trace") or {}).get("candidates", [])):
        return unavailable("insufficient_resources", "학습 설정의 메모리 요구량이 현재 장치의 가용 예산을 초과합니다.")
    if any(target.get("status") in {"skipped", "needs_information"}
           and target.get("reason") != "no_platform_profile" for target in targets):
        return unavailable("training_information_missing", "장치 메모리 풀·가용량 등 실행 대상 관측이 부족해 학습 후보를 선택하지 못했습니다.")
    return unavailable("training_not_measured", "현재 장비·런타임·모델·데이터에 맞는 실측 또는 추정 학습 설정이 없습니다. 학습 불가능 판정은 아닙니다.")


@router.get("/hosts/{host_id}/workload-availability", response_model=m.WorkloadAvailability)
def get(host_id: m.ID, report_id: m.ID, actor: c.Actor, policy: Policy):
    with c.transaction(actor) as connection:
        report = recommendations.owned_report(connection, actor, {
            "host_id": host_id, "report_id": report_id, "snapshot_id": None})
        dataset = active_sample_dataset(connection, actor)
        records = recommendations.active_models(connection)
        training = {workload: training_support(host_id, report, dataset, records, workload) for workload in ("lora", "qlora")}
        row = host_rows(connection, actor.user_id, policy.offline_after_seconds, host_id=host_id).first()
        connected = row is not None and row["connection"] == "online"
        model_chat = connected and bool(select_runtimes(report, "inference"))
        detail = ("로컬 에이전트가 연결되어 있고 모델 연속 대화 런타임을 지원합니다. 모델이 이미 로드되었다는 뜻은 아닙니다. "
                  if model_chat else "로컬 에이전트 연결 또는 적용 가능한 모델 대화 런타임이 없어 지금 연속 대화를 시작할 수 없습니다. ")
        return m.WorkloadAvailability(host_id=host_id, report_id=report_id, dataset=dataset, training=training,
            local_agent={"connected": connected, "model_chat": model_chat, "local_tools": False,
                "detail": detail + "현재 에이전트는 실행·진단용이며, LLM이 로컬 파일을 읽거나 명령을 실행하는 도구 루프는 구현되어 있지 않습니다."}).model_dump()
