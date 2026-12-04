"""BE-05 draft persistence; trusted user/agent identity is still supplied externally."""
from datetime import datetime, timezone
import json
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from starlette.exceptions import HTTPException

import catalog as c
from contract import plan_digest
from model_manifests import draft_problem, lease_model, speculative_lease as pinned_speculative
import models as m
from runtime_profiles import DESCRIPTIONS, engine, select_runtimes

router = APIRouter(prefix="/api/v1", include_in_schema=False)
# Existing CONTRACT.md proposals, pending HW/frontend/infrastructure agreement.
REPORT_MAX_AGE_SECONDS = 600
REPORT_FUTURE_SKEW_SECONDS = 60
DIAGNOSTIC_MAX_AGE_SECONDS = 600
PLAN_TTL_SECONDS = 1800
MODEL_DESCRIPTIONS = {
    "gguf": "등록된 GGUF 파일의 크기와 SHA-256을 확인해 로컬 작업 공간에 저장합니다.",
    "mlx": "고정된 MLX 모델 manifest의 파일마다 크기와 SHA-256을 확인해 로컬 작업 공간의 모델 디렉터리에 저장합니다.",
    "safetensors-snapshot": "고정된 원본 BF16 safetensors snapshot의 모든 파일 크기·SHA-256을 검증합니다. 실행 BF16/NF4와 학습 recipe는 동의한 PyTorch 런타임 프로필 v1에 별도로 고정됩니다.",
}
DRAFT_DESCRIPTIONS = {
    "mlx": ("speculative decoding 초안 모델: 고정된 MLX manifest의 파일마다 크기와 SHA-256을 확인해 저장하고, "
            "대상 모델과 tokenizer 파일이 같을 때만 토큰 {tokens}개씩 미리 제안하는 데 사용합니다."),
    "gguf": ("speculative decoding 초안 모델: 등록된 GGUF 파일의 크기와 SHA-256을 확인해 저장하고, "
             "고정된 speculative-pairs 표가 대상 모델과 짝지은 경우에만 토큰 {tokens}개씩 미리 제안하는 데 사용합니다."),
}
# Owner-requested draft probes (tuning): the draft lengths HW-05 measured per runtime family, and how many
# of the recommendation's smallest candidates are checked against the pair rules.
PROBE_DRAFT_TOKENS = {"mlx": 3, "gguf": 4}
PROBE_DRAFT_CANDIDATES = 16


def report_is_fresh(report, now):
    try:
        observed = datetime.fromisoformat(report["created_at"].replace("Z", "+00:00"))
        age = (now - observed).total_seconds()
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return False
    return -REPORT_FUTURE_SKEW_SECONDS <= age <= REPORT_MAX_AGE_SECONDS


def latest_observation(connection, host_id):
    return c.execute(connection, """SELECT id,report,clock_timestamp() AS now FROM capability_reports
        WHERE host_id=:host ORDER BY received_at DESC,id DESC LIMIT 1""", host=host_id).mappings().first()


def utc(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def host(connection, host_id, actor):
    if actor.role == "agent" and actor.host_id != host_id:
        raise HTTPException(403, "Agent host scope mismatch")
    # ponytail: serialize this host's BE-05 operations; finer locks if throughput requires it.
    found = c.execute(connection, "SELECT id FROM hosts WHERE id=:id AND owner_id=:owner FOR UPDATE",
                      id=host_id, owner=actor.user_id).first()
    if not found:
        raise HTTPException(404, "Host not found")


def diagnostic(connection, host_id, diagnostic_id):
    row = c.execute(connection, """SELECT d.id AS diagnostic_id,d.host_id,d.status,
      (SELECT r.id FROM capability_reports r WHERE r.diagnostic_id=d.id) AS report_id
      FROM diagnostics d WHERE d.id=:id AND d.host_id=:host""", id=diagnostic_id, host=host_id).mappings().first()
    if row is None:
        raise HTTPException(404, "Diagnostic not found")
    return dict(row)


def expire_diagnostics(connection, host_id):
    c.execute(connection, """UPDATE diagnostics SET status='timed_out'
        WHERE host_id=:host AND status IN ('queued','running')
          AND created_at <= clock_timestamp()-make_interval(secs=>:ttl)""",
        host=host_id, ttl=DIAGNOSTIC_MAX_AGE_SECONDS)


def plan(connection, plan_id, owner):
    row = c.execute(connection, "SELECT * FROM installation_plans WHERE id=:id AND owner_id=:owner", id=plan_id, owner=owner).mappings().first()
    if row is None:
        raise HTTPException(404, "Installation plan not found")
    return row


def candidate_runtime(snapshot, candidate_id):
    """The full Lease.runtime the recommendation evaluated this candidate on, else None."""
    try:
        chosen = next(item["runtime"]["profile_id"] for item in snapshot["response"]["candidates"]
                      if item["candidate_id"] == candidate_id)
        return next(entry["runtime"] for entry in snapshot["runtimes"]
                    if entry["runtime"]["profile_id"] == chosen)
    except (KeyError, TypeError, StopIteration):
        return None


def speculative_grants(decision):
    """{candidate_id: {draft_model_id, draft_model_revision, num_draft_tokens}} the adapter granted."""
    targets = ((decision or {}).get("rec08") or {}).get("targets", [])
    return {candidate_id: grant for target in targets
            for candidate_id, grant in (target.get("speculative") or {}).items()}


def candidate_speculative(snapshot, candidate_id):
    """The pinned draft grant behind a candidate's public `speculative`, None without one.

    Raises ValueError when the stored response and the engine trace disagree.
    """
    public = next((item.get("speculative") for item in snapshot["response"]["candidates"]
                   if item["candidate_id"] == candidate_id), None)
    grant = speculative_grants(snapshot.get("engine_decision")).get(candidate_id)
    if public is None and grant is None:
        return None
    if public is None or grant is None or public != {key: grant[key] for key in public}:
        raise ValueError("speculative grant does not match the recommendation")
    return grant


def active_record(connection, model_id, revision, model_format):
    """The active ungated catalog row (Lease.model fields + a discovered MLX row's `files`) of one revision
    in one format, else None."""
    row = c.execute(connection, """SELECT model_id,revision,source,checksum,size_bytes,format,
        license_id AS license,gated,files,generation_defaults FROM model_revisions
        WHERE model_id=:model AND revision=:revision AND active AND format=:format AND NOT gated
        FOR SHARE""", model=model_id, revision=revision, format=model_format).mappings().first()
    return None if row is None else dict(row)


def speculative_lease(connection, target, grant):
    """Lease.speculative for a target row and a stored grant; ValueError when the draft is no longer an
    active revision in the target's format that the pair rules (model_manifests.draft_problem) accept."""
    draft = active_record(connection, grant["draft_model_id"], grant["draft_model_revision"], target["format"])
    if draft is None:
        raise ValueError("draft model revision is not active")
    return pinned_speculative(target, draft, grant["num_draft_tokens"])


def probe_speculative(connection, target, snapshot, candidate_id):
    """A draft grant the owner asked to measure on a candidate the evidence left without one.

    The draft is the recommendation's own smallest candidate on the same runtime profile and context that
    the pair rules accept; the sum of both stored memory figures must fit the target's budget, exactly as
    a measured draft option would. HTTPException(409) names why no draft can be tried.
    """
    candidates = snapshot["response"]["candidates"]
    chosen = next(item for item in candidates if item["candidate_id"] == candidate_id)
    profile, context = chosen["runtime"]["profile_id"], chosen["configuration"]["context_length"]
    request = next((entry.get("request") or {} for entry in snapshot["engine_decision"]["rec08"]["targets"]
                    if (entry.get("runtime_id"), entry.get("device_id")) == (profile, chosen["runtime"]["device_id"])),
                   {})
    if type(request.get("available_bytes")) is not int or type(chosen.get("estimated_memory_bytes")) is not int:
        raise HTTPException(409, "Draft probe needs the candidate's memory budget")
    budget = max(0, request["available_bytes"] - request["reserved_bytes"])
    if request.get("addressable_memory_limit_bytes") is not None:
        budget = min(budget, request["addressable_memory_limit_bytes"])
    smaller = sorted((item for item in candidates
                      if item["runtime"]["profile_id"] == profile
                      and item["configuration"]["context_length"] == context
                      and item["configuration"]["model_id"] != target["model_id"]
                      and type(item.get("estimated_memory_bytes")) is int
                      and item["estimated_memory_bytes"] < chosen["estimated_memory_bytes"]),
                     key=lambda item: (item.get("source") != "curated", item["estimated_memory_bytes"],
                                       item["configuration"]["model_id"]))
    paired = False
    for item in smaller[:PROBE_DRAFT_CANDIDATES]:
        draft = active_record(connection, item["configuration"]["model_id"],
                              item["configuration"]["model_revision"], target["format"])
        if draft is None or draft["size_bytes"] >= target["size_bytes"] or draft_problem(target, draft) is not None:
            continue
        paired = True
        if chosen["estimated_memory_bytes"] + item["estimated_memory_bytes"] <= budget:
            return {"draft_model_id": draft["model_id"], "draft_model_revision": draft["revision"],
                    "num_draft_tokens": PROBE_DRAFT_TOKENS[target["format"]]}
    raise HTTPException(409, "Draft does not fit the memory budget with this candidate" if paired
                        else "No draft model pairs with this candidate")


def runtime_applies(runtime, report, workload="inference"):
    """The same workload/runtime family still applies to the latest observed host."""
    return runtime is not None and runtime in [
        entry["runtime"] for entry in select_runtimes(report, workload)]


def plan_response(row):
    return {key: row[key] for key in m.PlanCreate.model_fields} | {
        "plan_id": row["id"], "digest": row["digest"], "expires_at": utc(row["expires_at"])}


def plan_version(connection, value):
    return c.execute(connection, """SELECT max(version) FROM installation_plans WHERE host_id=:host_id
        AND recommendation_id=:recommendation_id AND candidate_id=:candidate_id""",
        **value).scalar() or 0


def store_plan(connection, owner_id, value):
    identifier = "plan_" + uuid4().hex
    changes = [{key: field for key, field in change.items()
                if key not in ("runtime", "model", "speculative") or field is not None}
               for change in value["changes"]]
    c.execute(connection, """INSERT INTO installation_plans(id,owner_id,host_id,recommendation_id,candidate_id,version,digest,configuration,changes,expires_at)
      VALUES (:id,:owner,:host_id,:recommendation_id,:candidate_id,:version,:digest,CAST(:configuration AS jsonb),CAST(:changes AS jsonb),clock_timestamp()+:ttl*interval '1 second')""",
      **(value | {"configuration": json.dumps(value["configuration"]), "changes": json.dumps(changes)}),
      id=identifier, owner=owner_id, digest=plan_digest(value), ttl=PLAN_TTL_SECONDS)
    ids = c.execute(connection, """SELECT id FROM installation_plans WHERE host_id=:host_id
        AND recommendation_id=:recommendation_id AND candidate_id=:candidate_id AND version<:version
        ORDER BY version""", **value).scalars().all()
    for previous in ids:
        invalidate_consents(connection, previous)
    return plan_response(plan(connection, identifier, owner_id))


def consent(connection, consent_id, owner):
    row = c.execute(connection, "SELECT * FROM consents WHERE id=:id AND owner_id=:owner", id=consent_id, owner=owner).mappings().first()
    if row is None:
        raise HTTPException(404, "Consent not found")
    return row


def consent_response(connection, row):
    expired = c.execute(connection, "SELECT :expiry <= clock_timestamp()", expiry=row["expires_at"]).scalar_one()
    return {key: row[key] for key in ("plan_id", "owner_id", "plan_version", "plan_digest")} | {
        "consent_id": row["id"], "status": "expired" if row["status"] == "active" and expired else row["status"],
        "expires_at": utc(row["expires_at"])}


async def payload(request: Request, actor: c.Actor):
    path = request.url.path
    agent = path.endswith(("/events", "/capabilities")) or path == "/api/v1/installation-plans"
    if actor.role != ("agent" if agent else "user"):
        raise HTTPException(403, "Caller role is not allowed")
    schema = (m.DiagnosticEvent if path.endswith("/events") else m.ReportUpload if path.endswith("/capabilities")
              else m.PlanCreate if path == "/api/v1/installation-plans"
              else m.ServerPlanCreate if path == "/api/v1/installation-plans/generate"
              else m.ConsentCreate if path.endswith("/consents") else m.Empty)
    return await c.body(request, schema)


Payload = Annotated[dict, Depends(payload)]


@router.post("/hosts/{host_id}/diagnostics")
def create_diagnostic(host_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        host(connection, host_id, actor)
        def create():
            identifier = "diag_" + uuid4().hex
            c.execute(connection, "INSERT INTO diagnostics(id,host_id,owner_id) VALUES (:id,:host,:owner)", id=identifier, host=host_id, owner=actor.user_id)
            return diagnostic(connection, host_id, identifier)
        return c.replayable(connection, request, actor, value, 202, create)


@router.get("/hosts/{host_id}/diagnostics/{diagnostic_id}")
def get_diagnostic(host_id: m.ID, diagnostic_id: m.ID, actor: c.Actor):
    with c.transaction(actor, roles=("user", "agent")) as connection:
        host(connection, host_id, actor)
        expire_diagnostics(connection, host_id)
        value = diagnostic(connection, host_id, diagnostic_id)
        if actor.role == "user" and value["status"] == "failed":
            value["error_code"] = c.execute(connection, "SELECT error_code FROM diagnostics WHERE id=:id",
                                            id=diagnostic_id).scalar_one()
        return value


@router.get("/hosts/{host_id}/diagnostics")
def list_diagnostics(host_id: m.ID, actor: c.Actor, limit: int = Query(50, ge=1, le=100),
                     after_id: m.ID | None = None, status: Literal["queued"] | None = None):
    with c.transaction(actor, roles=("agent",)) as connection:
        host(connection, host_id, actor)
        expire_diagnostics(connection, host_id)
        queued = " AND status='queued'" if status == "queued" else ""
        ids = c.execute(connection, "SELECT id FROM diagnostics WHERE host_id=:host AND id>:after"
                        + queued + " ORDER BY id LIMIT :limit",
                        host=host_id, after=after_id or "", limit=limit).scalars().all()
        return [diagnostic(connection, host_id, identifier) for identifier in ids]


@router.post("/hosts/{host_id}/diagnostics/{diagnostic_id}/events")
def diagnostic_event(host_id: m.ID, diagnostic_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor, roles=("agent",)) as connection:
        host(connection, host_id, actor)
        current = diagnostic(connection, host_id, diagnostic_id)
        def update():
            if current["status"] not in ("queued", "running"):
                raise HTTPException(409, "Diagnostic is terminal")
            if current["status"] == "running" and value["status"] == "running":
                raise HTTPException(409, "Diagnostic has already started")
            updated = c.execute(connection, """UPDATE diagnostics SET status=:status,error_code=:error_code
                WHERE id=:id AND created_at > clock_timestamp()-make_interval(secs=>:ttl) RETURNING id""",
                id=diagnostic_id, ttl=DIAGNOSTIC_MAX_AGE_SECONDS, **value).first()
            if updated is None:
                raise HTTPException(409, "Diagnostic has expired")
            return diagnostic(connection, host_id, diagnostic_id)
        return c.replayable(connection, request, actor, value, 200, update)


@router.post("/hosts/{host_id}/diagnostics/{diagnostic_id}/cancel")
def cancel_diagnostic(host_id: m.ID, diagnostic_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        host(connection, host_id, actor)
        diagnostic(connection, host_id, diagnostic_id)
        def cancel():
            expire_diagnostics(connection, host_id)
            c.execute(connection, "UPDATE diagnostics SET status='cancelled' WHERE id=:id AND status IN ('queued','running')", id=diagnostic_id)
            return diagnostic(connection, host_id, diagnostic_id)
        return c.replayable(connection, request, actor, value, 200, cancel)


@router.post("/hosts/{host_id}/capabilities")
def upload_report(host_id: m.ID, request: Request, actor: c.Actor, value: Payload,
                  response: Literal["receipt"] | None = None):
    with c.transaction(actor, roles=("agent",)) as connection:
        host(connection, host_id, actor)
        current = diagnostic(connection, host_id, value["diagnostic_id"])
        def upload():
            report = value["report"]
            try:
                observed = datetime.fromisoformat(report["created_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
            except (ValueError, OverflowError):
                raise HTTPException(400, "Invalid report timestamp") from None
            now = c.execute(connection, "SELECT clock_timestamp()").scalar_one()
            age = (now - observed).total_seconds()
            if not -REPORT_FUTURE_SKEW_SECONDS <= age <= REPORT_MAX_AGE_SECONDS:
                code = "REPORT_CLOCK_AHEAD" if age < 0 else "REPORT_TOO_OLD"
                raise HTTPException(409, {"message": "Report is outside the accepted time window",
                                          "details": [{"field": "/report/created_at", "code": code}]})
            if current["status"] not in ("queued", "running"):
                raise HTTPException(409, "Diagnostic is terminal")
            updated = c.execute(connection, """UPDATE diagnostics SET status='succeeded'
                WHERE id=:id AND created_at > clock_timestamp()-make_interval(secs=>:ttl) RETURNING id""",
                id=value["diagnostic_id"], ttl=DIAGNOSTIC_MAX_AGE_SECONDS).first()
            if updated is None:
                raise HTTPException(409, "Diagnostic has expired")
            received = c.execute(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report)
              VALUES (:id,:host,:owner,:diagnostic,:runner,:version,CAST(:report AS jsonb)) RETURNING received_at""",
              id=report["report_id"], host=host_id, owner=actor.user_id, diagnostic=value["diagnostic_id"], runner=actor.runner_id,
              version=report["schema_version"], report=json.dumps(report, ensure_ascii=False)).scalar_one()
            envelope = {"host_id": host_id, "received_at": utc(received)}
            if response == "receipt":
                return envelope | {"diagnostic_id": value["diagnostic_id"], "report_id": report["report_id"]}
            return value | envelope
        fingerprint = value | {"response": response} if response is not None else value
        return c.replayable(connection, request, actor, fingerprint, 201, upload)


@router.get("/hosts/{host_id}/capabilities/{report_id}")
def get_report(host_id: m.ID, report_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        host(connection, host_id, actor)
        row = c.execute(connection, "SELECT diagnostic_id,report,received_at FROM capability_reports WHERE id=:id AND host_id=:host", id=report_id, host=host_id).mappings().first()
        if row is None:
            raise HTTPException(404, "Capability report not found")
        return dict(row) | {"host_id": host_id, "received_at": utc(row["received_at"])}


def invalidate_consents(connection, plan_id):
    c.execute(connection, "UPDATE consents SET status='superseded' WHERE plan_id=:id AND status='active'", id=plan_id)
    cancel_unclaimed(connection, plan_id=plan_id)


def cancel_unclaimed(connection, *, plan_id=None, consent_id=None, job_id=None):
    # Any lease history requires a stop acknowledgement; revocation also releases leases.
    rows = c.execute(connection, """UPDATE jobs j SET status='cancelled',stopped_at=clock_timestamp()
      WHERE j.cancel_requested AND j.status='queued' AND
      ((CAST(:plan AS text) IS NOT NULL AND j.plan_id=:plan)
      OR (CAST(:consent AS text) IS NOT NULL AND j.consent_id=:consent)
      OR (CAST(:job AS text) IS NOT NULL AND j.id=:job))
      AND NOT EXISTS (SELECT 1 FROM leases l WHERE l.job_id=j.id)
      RETURNING j.id""", plan=plan_id, consent=consent_id, job=job_id).scalars().all()
    for identifier in rows:
        c.execute(connection, "INSERT INTO job_results(job_id,status,execution_validation) VALUES (:id,'cancelled','NOT_TESTED')", id=identifier)


@router.post("/installation-plans")
def create_plan(request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor, roles=("agent",)) as connection:
        host(connection, value["host_id"], actor)
        # Check references before replay, so a guessed foreign recommendation is never disclosed.
        reference = c.execute(connection, """SELECT r.status,c.configuration FROM recommendations r
          JOIN candidates c ON c.recommendation_id=r.id WHERE r.id=:recommendation AND c.id=:candidate
          AND r.owner_id=:owner AND r.host_id=:host""", recommendation=value["recommendation_id"], candidate=value["candidate_id"], owner=actor.user_id, host=value["host_id"]).mappings().first()
        if reference is None:
            raise HTTPException(404, "Recommendation candidate not found")
        def create():
            # Both sides validate through the wire contract, so an absent optional field
            # (e.g. training on an inference configuration) compares equal to its default.
            stored = m.Configuration.model_validate(reference["configuration"]).model_dump()
            submitted = m.Configuration.model_validate(value["configuration"]).model_dump()
            if reference["status"] != "ready" or stored != submitted:
                raise HTTPException(409, "Plan does not match the recommendation candidate")
            if any(change["runtime"] or change["model"] or change["speculative"] for change in value["changes"]):
                raise HTTPException(400, "Structured artifacts must be generated by the server")
            if value["version"] <= plan_version(connection, value):
                raise HTTPException(409, "A strictly newer plan version is required")
            return store_plan(connection, actor.user_id, value)
        return c.replayable(connection, request, actor, value, 201, create)


@router.post("/installation-plans/generate")
def generate_plan(request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        host(connection, value["host_id"], actor)
        selection = {key: value[key] for key in ("host_id", "recommendation_id", "candidate_id")}
        candidate = c.execute(connection, """SELECT r.status,r.report_id,r.workload,r.decision_snapshot,
            k.configuration FROM recommendations r JOIN candidates k ON k.recommendation_id=r.id
            WHERE r.id=:recommendation_id AND r.host_id=:host_id AND r.owner_id=:owner
              AND k.id=:candidate_id""", **selection, owner=actor.user_id).mappings().first()
        if candidate is None:
            raise HTTPException(404, "Recommendation candidate not found")

        def generate():
            current = latest_observation(connection, value["host_id"])
            if current is None or current["id"] != candidate["report_id"] or not report_is_fresh(current["report"], current["now"]):
                raise HTTPException(409, "Plan needs the latest fresh capability report")
            runtime = candidate_runtime(candidate["decision_snapshot"], value["candidate_id"])
            configuration = candidate["configuration"]
            if (candidate["status"] != "ready"
                or not runtime_applies(runtime, current["report"], configuration["workload"])
                or configuration["backend"] != engine(runtime)[0]
                or configuration["backend_version"] != runtime["version"]):
                raise HTTPException(409, "Candidate has no applicable runtime profile")
            if configuration["workload"] != "inference":
                from job_control import require_training_runtime, pinned_training_dataset

                require_training_runtime(configuration, runtime)
                dataset = candidate["decision_snapshot"]["response"]["input"]["dataset"]
                c.dataset_access(connection, dataset["dataset_id"], actor)
                active = c.record(connection, "datasets", dataset["dataset_id"], dataset["revision"])
                if not active.pop("active") or active != dataset:
                    raise HTTPException(409, "Training dataset no longer matches the recommendation snapshot")
                pinned_training_dataset(dataset, configuration)
            record = active_record(connection, configuration["model_id"], configuration["model_revision"],
                                   engine(runtime)[1])
            try:
                model = None if record is None else lease_model(record)
            except ValueError:
                model = None
            if model is None:
                raise HTTPException(409, "Candidate model revision is no longer available")
            mode = value.get("speculative", "default")
            if mode != "default" and configuration["workload"] != "inference":
                raise HTTPException(409, "Only inference plans take a speculative mode")
            try:
                grant = candidate_speculative(candidate["decision_snapshot"], value["candidate_id"])
                if configuration["workload"] != "inference" and grant is not None:
                    raise ValueError("Training cannot use speculative decoding")
                if mode == "off":
                    grant = None
                elif mode == "probe" and grant is None:
                    if record["format"] not in PROBE_DRAFT_TOKENS:
                        raise HTTPException(409, "No draft model pairs with this candidate")
                    grant = probe_speculative(connection, record, candidate["decision_snapshot"],
                                              value["candidate_id"])
                if grant is not None and value.get("draft_tokens") is not None:
                    grant = grant | {"num_draft_tokens": value["draft_tokens"]}
                speculative = None if grant is None else speculative_lease(connection, record, grant)
            except (KeyError, TypeError, ValueError, StopIteration):
                raise HTTPException(409, "Candidate draft model is no longer available") from None
            if speculative is None and value.get("draft_tokens") is not None:
                raise HTTPException(409, "Draft token count needs a draft model")
            version = plan_version(connection, selection) + 1
            if version > 2147483647:
                raise HTTPException(409, "No further plan version is available")
            artifacts = [runtime, *runtime["extra_artifacts"]]
            changes = [
                {"kind": "package", "name": runtime["name"], "version": runtime["version"],
                 "download_bytes": sum(item["download_bytes"] for item in artifacts),
                 "installed_bytes": sum(item["installed_bytes"] for item in artifacts), "privilege": "user",
                 "description": DESCRIPTIONS[runtime["profile_id"]], "runtime": runtime},
                {"kind": "model", "name": model["model_id"], "version": model["revision"],
                 "download_bytes": model["size_bytes"], "privilege": "user",
                 "description": MODEL_DESCRIPTIONS[model["format"]], "model": model},
            ]
            if speculative is not None:
                draft = speculative["draft_model"]
                changes.append({"kind": "model", "name": draft["model_id"], "version": draft["revision"],
                                "download_bytes": draft["size_bytes"], "privilege": "user",
                                "description": DRAFT_DESCRIPTIONS[draft["format"]].format(
                                    tokens=speculative["num_draft_tokens"]),
                                "speculative": speculative})
            plan_value = m.PlanCreate.model_validate(selection | {
                "configuration": configuration, "version": version, "changes": changes}).model_dump()
            return store_plan(connection, actor.user_id, plan_value)

        return c.replayable(connection, request, actor, value, 201, generate)


@router.get("/installation-plans/{plan_id}")
def get_plan(plan_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        return plan_response(plan(connection, plan_id, actor.user_id))


@router.post("/installation-plans/{plan_id}/consents")
def create_consent(plan_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        current = plan(connection, plan_id, actor.user_id)
        host(connection, current["host_id"], actor)
        def create():
            valid = c.execute(connection, """SELECT p.expires_at>clock_timestamp() AND NOT EXISTS (
              SELECT 1 FROM installation_plans newer WHERE newer.host_id=p.host_id
              AND newer.recommendation_id=p.recommendation_id AND newer.candidate_id=p.candidate_id AND newer.version>p.version)
              FROM installation_plans p WHERE p.id=:id""", id=plan_id).scalar_one()
            if not valid or value["plan_version"] != current["version"] or value["plan_digest"] != current["digest"]:
                raise HTTPException(409, "Consent must match the current unexpired plan")
            identifier = "consent_" + uuid4().hex
            c.execute(connection, """INSERT INTO consents(id,owner_id,plan_id,plan_version,plan_digest,expires_at)
              VALUES (:id,:owner,:plan,:plan_version,:plan_digest,:expiry)""", **value, id=identifier, owner=actor.user_id, plan=plan_id, expiry=current["expires_at"])
            c.execute(connection, "INSERT INTO audit_events(owner_id,action,resource_id,request_id) VALUES (:owner,'consent.granted',:id,:request)", owner=actor.user_id, id=identifier, request=request.state.request_id)
            return consent_response(connection, consent(connection, identifier, actor.user_id))
        return c.replayable(connection, request, actor, value, 201, create)


@router.get("/consents/{consent_id}")
def get_consent(consent_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        return consent_response(connection, consent(connection, consent_id, actor.user_id))


@router.post("/consents/{consent_id}/revoke")
def revoke_consent(consent_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        current = consent(connection, consent_id, actor.user_id)
        current_plan = plan(connection, current["plan_id"], actor.user_id)
        host(connection, current_plan["host_id"], actor)
        def revoke():
            changed = c.execute(connection, "UPDATE consents SET status='revoked' WHERE id=:id AND status='active' RETURNING id", id=consent_id).first()
            if changed:
                c.execute(connection, "INSERT INTO audit_events(owner_id,action,resource_id,request_id) VALUES (:owner,'consent.revoked',:id,:request)", owner=actor.user_id, id=consent_id, request=request.state.request_id)
            cancel_unclaimed(connection, consent_id=consent_id)
            return consent_response(connection, consent(connection, consent_id, actor.user_id))
        return c.replayable(connection, request, actor, value, 200, revoke)
