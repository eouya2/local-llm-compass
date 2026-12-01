"""Job admission, dispatch, control and logs over stored recommendation, consent and lease snapshots."""
import argparse
from datetime import datetime
import json
import logging
import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from starlette.exceptions import HTTPException

import datasets
import catalog as c
from capabilities import (active_record, cancel_unclaimed, candidate_runtime, host, latest_observation,
                          report_is_fresh, runtime_applies, speculative_lease, utc)
from evidence_bundle import SCHEMA_VERSION as EVIDENCE_VERSION, manifest_for
from contract import transition_allowed
import model_manifests
import models as m
from privacy import mask_sensitive
from runner_lifecycle import Policy
from runtime_profiles import engine, select_runtimes

router = APIRouter(prefix="/api/v1", include_in_schema=False)
RUNNER_ROLES = ("agent", "worker")
RETRYABLE = ("failed", "cancelled", "timed_out")
FAILURE_CODE = re.compile(m.JOB_FAILURE_PATTERN)
# Runner credentials are never stored in job logs, even if a runner echoes one.
CREDENTIAL = re.compile(r"lc_(?:runner|enroll)_[A-Za-z0-9_-]+")
SCHEMAS = {"jobs": m.JobCreate, "cancel": m.Empty, "retry": m.RetryCreate, "events": m.JobEvent, "evidence-bundle": m.Empty,
           "result": m.ResultUpload, "claim": m.Empty, "lease": m.JobRenewal, "logs": m.LogUpload,
           "stop-confirmation": m.StopConfirmationCreate}
USER_ACTIONS = ("jobs", "cancel", "retry", "evidence-bundle")
EMPTY_LEASE = {"job": None, "lease_id": None, "expires_at": None, "runtime": None, "model": None}


async def payload(request: Request, actor: c.Actor):
    action = request.url.path.rsplit("/", 1)[-1]
    roles = ("user",) if action in USER_ACTIONS else RUNNER_ROLES
    if actor.role not in roles:
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, SCHEMAS[action])


Payload = Annotated[dict, Depends(payload)]


def conflict(message, code, field=""):
    """409 with a stable machine-readable reason in the safe error details."""
    return HTTPException(409, {"message": message, "details": [{"field": field, "code": code}]})


def owned_job(connection, job_id, owner_id, *, lock=False):
    row = c.execute(connection, """SELECT * FROM jobs WHERE id=:id AND owner_id=:owner"""
                    + (" FOR UPDATE" if lock else ""), id=job_id, owner=owner_id).mappings().first()
    if row is None:
        raise HTTPException(404, "Job not found")
    return row


def job_views(connection, owner_id, *, job_id=None, after_id="", limit=50):
    rows = c.execute(connection, """SELECT j.id AS job_id,j.owner_id,j.host_id,j.recommendation_id,
        j.candidate_id,j.plan_id,j.consent_id,j.configuration,j.input,j.status,j.cancel_requested,j.retry_of_job_id,
        (SELECT jsonb_build_object('dataset_id',d.dataset_id,'revision',d.revision,'format',d.format,
          'checksum',d.checksum,'license',d.license_id,'source',d.source,'split',d.split)
          FROM dataset_revisions d WHERE d.dataset_id=j.dataset_id AND d.revision=j.dataset_revision) AS dataset
        FROM jobs j WHERE j.owner_id=:owner AND j.id>:after_id
          AND (CAST(:job AS text) IS NULL OR j.id=:job)
        ORDER BY j.id LIMIT :limit""", owner=owner_id, after_id=after_id, job=job_id, limit=limit)
    return rows.mappings()


def job_view(connection, job_id, owner_id):
    row = job_views(connection, owner_id, job_id=job_id).first()
    if row is None:
        raise HTTPException(404, "Job not found")
    return dict(row)


def result_view(connection, job_id):
    row = c.execute(connection, """SELECT r.job_id,r.status,r.execution_validation,r.failure_code,r.training_metrics,
        (SELECT coalesce(jsonb_agg(jsonb_build_object('artifact_id',a.id,'kind',a.kind,'checksum',a.checksum,
            'size_bytes',a.size_bytes,'media_type',a.media_type,'file_name',u.file_name,
            'stored',u.artifact_id IS NOT NULL) ORDER BY a.id),'[]'::jsonb)
          FROM artifacts a LEFT JOIN artifact_uploads u ON u.artifact_id=a.id AND u.job_id=a.job_id
          WHERE a.job_id=r.job_id) AS artifacts
        FROM job_results r WHERE r.job_id=:job""", job=job_id).mappings().first()
    if row is None:
        raise HTTPException(409, "Job result is not available")
    result = dict(row)
    if result["failure_code"] is not None and not FAILURE_CODE.fullmatch(result["failure_code"]):
        result["failure_code"] = None
    if result["training_metrics"] is None:
        result.pop("training_metrics")
    return result


def audit(connection, owner_id, action, job_id, request_id):
    c.execute(connection, """INSERT INTO audit_events(owner_id,action,resource_id,request_id)
        VALUES (:owner,:action,:job,:request)""", owner=owner_id, action=action, job=job_id, request=request_id)


@router.get("/jobs")
def list_jobs(actor: c.Actor, limit: int = Query(50, ge=1, le=100), after_id: m.ID | None = None):
    with c.transaction(actor) as connection:
        return [dict(row) for row in job_views(connection, actor.user_id, after_id=after_id or "", limit=limit)]


@router.get("/jobs/{job_id}")
def get_job(job_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        return job_view(connection, job_id, actor.user_id)


@router.get("/jobs/{job_id}/result")
def get_result(job_id: m.ID, actor: c.Actor):
    with c.transaction(actor) as connection:
        owned_job(connection, job_id, actor.user_id)
        return result_view(connection, job_id)


@router.post("/jobs/{job_id}/evidence-bundle")
def export_evidence(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        job = owned_job(connection, job_id, actor.user_id, lock=True)

        def export():
            manifest = manifest_for(connection, job, request.app.version)
            audit(connection, actor.user_id, "job.evidence_exported", job_id, request.state.request_id)
            return manifest

        def require_current_export(saved):
            if saved.get("schema_version") != EVIDENCE_VERSION:
                raise HTTPException(409, "Previous evidence format; export again with a new Idempotency-Key")

        return c.replayable(connection, request, actor, value, 200, export, replay_guard=require_current_export)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        job = owned_job(connection, job_id, actor.user_id, lock=True)

        def cancel():
            if job["status"] in ("queued", "running"):
                if not job["cancel_requested"]:
                    c.execute(connection, "UPDATE jobs SET cancel_requested=true WHERE id=:id", id=job_id)
                    audit(connection, actor.user_id, "job.cancel_requested", job_id, request.state.request_id)
                cancel_unclaimed(connection, job_id=job_id)
            return job_view(connection, job_id, actor.user_id)

        return c.replayable(connection, request, actor, value, 202, cancel)


def assigned_job(connection, actor, job_id, lease_id):
    current = owned_job(connection, job_id, actor.user_id)
    if current["host_id"] != actor.host_id:
        raise HTTPException(403, "Runner host scope mismatch")
    # Renewal and revocation take the lease lock before the job lock.
    lease = c.execute(connection, """SELECT runner_id,released_at,expires_at FROM leases
        WHERE id=:lease AND job_id=:job FOR NO KEY UPDATE""", lease=lease_id, job=job_id).mappings().first()
    if lease is None:
        raise HTTPException(409, "Lease is not available for this job")
    if lease["runner_id"] != actor.runner_id:
        raise HTTPException(403, "Runner lease scope mismatch")
    return owned_job(connection, job_id, actor.user_id, lock=True), lease


def require_live_lease(connection, lease):
    now = c.execute(connection, "SELECT clock_timestamp()").scalar_one()
    if lease["released_at"] is not None or lease["expires_at"] <= now:
        raise HTTPException(409, "Lease is released or expired")


def require_live_event(connection, job, lease, sequence):
    require_live_lease(connection, lease)
    if sequence <= job["last_sequence"]:
        raise HTTPException(409, "Event sequence must increase")


def append_event(connection, job_id, lease_id, sequence, status, progress=None):
    c.execute(connection, """INSERT INTO job_events(job_id,lease_id,sequence,status,progress)
        VALUES (:job,:lease,:sequence,:status,:progress)""", job=job_id, lease=lease_id,
        sequence=sequence, status=status, progress=progress)


@router.post("/jobs/{job_id}/events")
def progress(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        job, lease = assigned_job(connection, actor, job_id, value["lease_id"])

        def update():
            require_live_event(connection, job, lease, value["sequence"])
            if job["cancel_requested"] or not (job["status"] == "running" or transition_allowed(job["status"], "running")):
                raise HTTPException(409, "Job no longer accepts progress")
            if job["status"] != "running":
                c.execute(connection, "UPDATE jobs SET status='running' WHERE id=:id", id=job_id)
            append_event(connection, job_id, value["lease_id"], value["sequence"], "running", value["progress"])
            return job_view(connection, job_id, actor.user_id)

        return c.replayable(connection, request, actor, value, 200, update)


def require_uploaded_adapters(connection, job_id, artifacts):
    """Adapters are server-stored files: each must be this job's verified upload, byte-for-byte."""
    for index, artifact in enumerate(artifacts):
        if artifact["kind"] != "adapter":
            continue  # output/metrics stay metadata-only (the output may hold owner prompts).
        stored = c.execute(connection, """SELECT 1 FROM artifact_uploads WHERE artifact_id=:id AND job_id=:job
            AND checksum=:checksum AND size_bytes=:size AND media_type=:media""", id=artifact["artifact_id"],
            job=job_id, checksum=artifact["checksum"], size=artifact["size_bytes"],
            media=artifact["media_type"]).first()
        if stored is None:
            raise conflict("Adapter artifact was not uploaded with these bytes", "ARTIFACT_NOT_UPLOADED",
                           f"/artifacts/{index}")


def finish_job(connection, job_id, lease_id, status, validation, *, confirmed_stop, failure_code=None, training_metrics=None):
    c.execute(connection, """UPDATE jobs SET status=:status,
        stopped_at=CASE WHEN :confirmed THEN clock_timestamp() ELSE NULL END WHERE id=:job""",
        job=job_id, status=status, confirmed=confirmed_stop)
    c.execute(connection, """INSERT INTO job_results(job_id,status,execution_validation,failure_code,training_metrics)
        VALUES (:job,:status,:validation,:code,CAST(:metrics AS jsonb))""", job=job_id, status=status,
        validation=validation, code=failure_code, metrics=json.dumps(training_metrics) if training_metrics is not None else None)
    c.execute(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:lease", lease=lease_id)

@router.post("/jobs/{job_id}/result")
def submit_result(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    if value["job_id"] != job_id:
        raise HTTPException(400, "Job result does not match the request path")
    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        job, lease = assigned_job(connection, actor, job_id, value["lease_id"])

        def finish():
            require_live_event(connection, job, lease, value["sequence"])
            status, validation = value["status"], value["execution_validation"]
            if not transition_allowed(job["status"], status) or (status == "cancelled" and not job["cancel_requested"]):
                raise HTTPException(409, "Job cannot accept that terminal result")
            if validation == "PASSED" and status != "succeeded":
                raise HTTPException(400, "PASSED requires a succeeded result")
            metrics = value.get("training_metrics")
            configuration = job["configuration"]
            if configuration["workload"] == "inference":
                if metrics is not None:
                    raise HTTPException(400, "Inference results cannot attach training metrics")
            elif metrics is not None:
                expected = configuration["training"] | {"workload": configuration["workload"],
                                                        "batch_size": configuration["batch_size"]}
                if any(metrics.get(key) != field for key, field in expected.items() if key != "dataset_revision"):
                    raise HTTPException(400, "Training metrics do not match the consented configuration")
                if sum(a["size_bytes"] for a in value["artifacts"] if a["kind"] == "adapter") != metrics["adapter_bytes"]:
                    raise HTTPException(400, "Adapter artifact sizes do not match training metrics")
            elif status == "succeeded":
                raise HTTPException(400, "Successful training requires before/after metrics")
            require_uploaded_adapters(connection, job_id, value["artifacts"])
            finish_job(connection, job_id, value["lease_id"], status, validation,
                       confirmed_stop=True, failure_code=value["failure_code"], training_metrics=metrics)
            append_event(connection, job_id, value["lease_id"], value["sequence"], status)
            for artifact in value["artifacts"]:
                c.execute(connection, """INSERT INTO artifacts(id,job_id,kind,checksum,size_bytes,media_type)
                    VALUES (:artifact_id,:job,:kind,:checksum,:size_bytes,:media_type)""", job=job_id, **artifact)
            audit(connection, actor.user_id, "job.stop_confirmed", job_id, request.state.request_id)
            return result_view(connection, job_id)

        return c.replayable(connection, request, actor, value, 200, finish)


def require_stopped_retry_lineage(connection, job):
    if job["status"] not in RETRYABLE or job["stopped_at"] is None:
        raise HTTPException(409, "Retry requires a stopped, retryable job")
    unresolved = c.execute(connection, """WITH RECURSIVE ancestors AS (
        SELECT id,retry_of_job_id FROM jobs WHERE id=:job
        UNION ALL SELECT parent.id,parent.retry_of_job_id FROM jobs parent
            JOIN ancestors child ON parent.id=child.retry_of_job_id
      ), lineage AS (
        SELECT j.id,j.status,j.stopped_at FROM jobs j
            JOIN ancestors root ON root.id=j.id WHERE root.retry_of_job_id IS NULL
        UNION ALL SELECT child.id,child.status,child.stopped_at FROM jobs child
            JOIN lineage parent ON child.retry_of_job_id=parent.id
      ) SELECT EXISTS (
        SELECT 1 FROM lineage j WHERE j.stopped_at IS NULL OR j.status IN ('queued','running')
          OR EXISTS (SELECT 1 FROM leases l WHERE l.job_id=j.id AND l.released_at IS NULL)
      )""", job=job["id"]).scalar_one()
    if unresolved:
        raise HTTPException(409, "A job in the retry history has not stopped")


def require_current_inputs(connection, job, consent_id):
    """Validate current job inputs and return the fresh HW-01 report."""
    scope = dict(plan=job["plan_id"], owner=job["owner_id"], host=job["host_id"],
                 rec=job["recommendation_id"], candidate=job["candidate_id"])
    approved = c.execute(connection, """SELECT p.id FROM installation_plans p JOIN consents s ON s.plan_id=p.id
        WHERE p.id=:plan AND p.owner_id=:owner AND p.host_id=:host
          AND s.id=:consent AND s.owner_id=p.owner_id AND s.plan_version=p.version AND s.plan_digest=p.digest
          AND s.status='active' AND least(s.expires_at,p.expires_at)>clock_timestamp()
          AND NOT EXISTS (SELECT 1 FROM installation_plans newer
            WHERE newer.host_id=p.host_id AND newer.recommendation_id=p.recommendation_id
              AND newer.candidate_id=p.candidate_id AND newer.version>p.version) FOR SHARE OF s""",
        consent=consent_id, **scope).first()
    model = c.execute(connection, """SELECT m.model_id FROM candidates c JOIN model_revisions m
        ON m.model_id=c.model_id AND m.revision=c.model_revision
        WHERE c.recommendation_id=:rec AND c.id=:candidate AND m.active FOR SHARE OF m""", **scope).first()
    if approved is None or model is None:
        raise HTTPException(409, "Job needs current consent and active catalog inputs")
    if job["dataset_id"] is not None:
        active = c.execute(connection, """SELECT d.id FROM datasets d JOIN dataset_revisions r ON r.dataset_id=d.id
            WHERE d.id=:id AND r.revision=:rev AND r.active
              AND (d.owner_id=:owner OR d.visibility='public_example') FOR SHARE OF r""",
            id=job["dataset_id"], rev=job["dataset_revision"], owner=job["owner_id"]).first()
        if active is None:
            raise HTTPException(409, "Job dataset revision is no longer available")
    report = c.execute(connection, """SELECT h.report,clock_timestamp() AS now FROM recommendations r
        JOIN capability_reports h ON h.id=r.report_id AND h.host_id=r.host_id AND h.owner_id=r.owner_id
        WHERE r.id=:rec AND r.host_id=:host AND r.owner_id=:owner AND h.id=(
            SELECT id FROM capability_reports WHERE host_id=:host
            ORDER BY received_at DESC,id DESC LIMIT 1)""", **scope).mappings().first()
    if report is None:
        raise HTTPException(409, "Job needs the latest capability report")
    if not report_is_fresh(report["report"], report["now"]):
        raise HTTPException(409, "Job capability observation is outside the accepted time window")
    return report["report"]


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        original = owned_job(connection, job_id, actor.user_id)
        # Share BE-05's host lock so reports, plans, consent and retry admission serialize.
        host(connection, original["host_id"], actor)
        original = owned_job(connection, job_id, actor.user_id, lock=True)

        def retry():
            require_stopped_retry_lineage(connection, original)
            if original["configuration"].get("workload") == "inference" and original["input"] is None:
                raise HTTPException(409, "Retry needs the stored inference input")
            require_current_inputs(connection, original, value["consent_id"])
            stored_adapter(connection, original["owner_id"], original["host_id"], original["configuration"],
                           original["input"])
            retry_id = "job_" + uuid4().hex
            c.execute(connection, """INSERT INTO jobs(id,owner_id,host_id,recommendation_id,candidate_id,plan_id,
                consent_id,configuration,dataset_id,dataset_revision,dataset_manifest,input,retry_of_job_id)
                SELECT :retry,owner_id,host_id,recommendation_id,candidate_id,plan_id,
                  :consent,configuration,dataset_id,dataset_revision,dataset_manifest,input,id FROM jobs WHERE id=:job""",
                retry=retry_id, consent=value["consent_id"], job=job_id)
            audit(connection, actor.user_id, "job.retry_created", retry_id, request.state.request_id)
            return job_view(connection, retry_id, actor.user_id)

        return c.replayable(connection, request, actor, value, 202, retry)


def require_job_snapshot(connection, value):
    """The request must restate exactly the consented plan, its candidate and its dataset snapshot."""
    row = c.execute(connection, """SELECT p.host_id,p.recommendation_id,p.candidate_id,p.configuration,
          s.plan_id AS consent_plan_id,r.host_id AS recommendation_host_id,r.status,
          (SELECT jsonb_build_object('dataset_id',d.dataset_id,'revision',d.revision,'format',d.format,
            'checksum',d.checksum,'license',d.license_id,'source',d.source,'split',d.split)
            FROM dataset_revisions d WHERE d.dataset_id=r.dataset_id AND d.revision=r.dataset_revision) AS dataset
        FROM installation_plans p, consents s, recommendations r
        WHERE p.id=:plan AND s.id=:consent AND r.id=:rec""", plan=value["plan_id"], consent=value["consent_id"],
        rec=value["recommendation_id"]).mappings().one()
    if (row["host_id"], row["recommendation_id"], row["candidate_id"], row["consent_plan_id"],
            row["recommendation_host_id"], row["configuration"]) != (
            value["host_id"], value["recommendation_id"], value["candidate_id"], value["plan_id"],
            value["host_id"], value["configuration"]):
        raise conflict("Job references do not match the consented installation plan", "JOB_REFERENCE_MISMATCH")
    if row["status"] != "ready":
        raise conflict("Recommendation is not ready", "JOB_REFERENCE_MISMATCH", "/recommendation_id")
    if row["dataset"] != value["dataset"]:
        raise conflict("Job dataset does not match the recommendation snapshot", "JOB_DATASET_MISMATCH", "/dataset")


# The model format each dispatchable Configuration.backend executes.
FORMATS = {"llama.cpp": "gguf", "mlx": "mlx", "pytorch": "safetensors-snapshot"}


def lease_model(connection, configuration):
    row = c.execute(connection, """SELECT model_id,revision,source,checksum,size_bytes,format,
        license_id AS license,gated,files,generation_defaults FROM model_revisions
        WHERE model_id=:id AND revision=:rev""",
        id=configuration["model_id"], rev=configuration["model_revision"]).mappings().first()
    try:
        if row is None or row["format"] != FORMATS.get(configuration["backend"]):
            raise ValueError("model format does not match the configured backend")
        # Snapshot files (native or MLX) must bind the exact catalog checksum.
        return model_manifests.lease_model(row)
    except ValueError:
        raise conflict("Model revision is not an ungated GGUF file or pinned snapshot for this backend",
                       "MODEL_NOT_DISPATCHABLE", "/configuration/model_revision") from None


def require_training_runtime(configuration, runtime):
    if configuration["workload"] == "inference":
        return
    from cuda_training import recipe_matches

    if runtime["name"] == "pytorch":
        valid = recipe_matches(configuration, runtime)
    else:
        training = configuration.get("training") or {}
        quantization = "8bit" if configuration["workload"] == "lora" else "4bit"
        valid = (runtime["name"] == "mlx-lm" and configuration["backend"] == "mlx"
                 and configuration["backend_version"] == runtime["version"]
                 and configuration["quantization"] == quantization
                 and training.get("num_layers") == 8 and training.get("lora_rank") == 8
                 and configuration["context_length"] == training.get("max_seq_length")
                 and configuration["batch_size"] == 2)
    if not valid:
        raise conflict("Training requires the exact measured configuration and fixed runtime recipe",
                       "TRAINING_NOT_MEASURED", "/configuration")


def pinned_training_dataset(dataset, configuration):
    if configuration["workload"] == "inference":
        return None
    if configuration["training"]["dataset_revision"] != dataset["revision"]:
        raise conflict("Training settings do not bind the dataset revision", "JOB_DATASET_MISMATCH", "/dataset")
    try:
        return datasets.dataset_manifest(dataset)
    except (OSError, ValueError, KeyError, TypeError):
        raise conflict("Pinned dataset revision fails integrity validation", "JOB_DATASET_UNAVAILABLE", "/dataset") from None


def runtime_for_job(connection, job, report):
    """The runtime the consented plan (or, without structured artifacts, the candidate) bound."""
    if not select_runtimes(report, job["configuration"]["workload"]):
        raise conflict("No fixed runtime profile matches the host's latest capability report",
                       "RUNTIME_PROFILE_UNAVAILABLE", "/host_id")
    changes = c.execute(connection, "SELECT changes FROM installation_plans WHERE id=:id",
                        id=job["plan_id"]).scalar_one()
    bindings = [change for change in changes if change.get("runtime") or change.get("model")]
    if bindings:
        expected_runtime = [change["runtime"] for change in bindings if change.get("runtime")]
        expected_model = [change["model"] for change in bindings if change.get("model")]
        model = lease_model(connection, job["configuration"])
        runtime = expected_runtime[0] if len(expected_runtime) == 1 else None
        if runtime is not None:
            # A training job bound to a runtime/settings with no measured recipe is that, not a host change.
            require_training_runtime(job["configuration"], runtime)
        if (not runtime_applies(runtime, report, job["configuration"]["workload"]) or expected_model != [model]
                or engine(runtime)[0] != job["configuration"]["backend"]
                or not speculative_still_valid(connection, changes, job["configuration"])):
            raise conflict("Plan artifacts no longer match the execution inputs", "JOB_REFERENCE_MISMATCH")
        return runtime
    snapshot = c.execute(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                         id=job["recommendation_id"]).scalar_one()
    runtime = candidate_runtime(snapshot, job["candidate_id"])
    if runtime is not None:
        require_training_runtime(job["configuration"], runtime)
    if not runtime_applies(runtime, report, job["configuration"]["workload"]):
        raise conflict("The candidate's runtime profile does not apply to the host's latest capability report",
                       "RUNTIME_PROFILE_UNAVAILABLE", "/candidate_id")
    if engine(runtime)[0] != job["configuration"]["backend"]:
        raise conflict("The candidate's runtime does not execute the configured backend",
                       "JOB_REFERENCE_MISMATCH", "/configuration")
    return runtime


def plan_speculative(changes):
    """The consented Lease.speculative of a server plan, else None (at most one draft change)."""
    granted = [change["speculative"] for change in changes if change.get("speculative")]
    if len(granted) > 1:
        raise conflict("Plan artifacts no longer match the execution inputs", "JOB_REFERENCE_MISMATCH")
    return granted[0] if granted else None


def speculative_still_valid(connection, changes, configuration):
    """No draft, or the consented draft still passes the pair rules for this target (same format)."""
    granted = plan_speculative(changes)
    if configuration["workload"] != "inference" and granted is not None:
        return False
    if granted is None:
        return True
    draft = granted["draft_model"]
    target = active_record(connection, configuration["model_id"], configuration["model_revision"],
                           draft["format"])
    try:
        return target is not None and speculative_lease(connection, target, {
            "draft_model_id": draft["model_id"], "draft_model_revision": draft["revision"],
            "num_draft_tokens": granted["num_draft_tokens"]}) == granted
    except ValueError:
        return False


def stored_adapter(connection, owner_id, host_id, configuration, job_input):
    """(training job id, its two stored adapter file rows by name) for an input naming one, else None."""
    source_id = (job_input or {}).get("adapter_job_id")
    if source_id is None:
        return None
    field = "/input/adapter_job_id"
    source = c.execute(connection, """SELECT configuration FROM jobs WHERE id=:id AND owner_id=:owner
        AND host_id=:host AND status='succeeded' AND configuration->>'workload' IN ('lora','qlora')
        AND configuration->>'backend'='mlx'""", id=source_id, owner=owner_id, host=host_id).scalar()
    if source is None:
        raise conflict("Adapter job is not a finished MLX training job on this host", "ADAPTER_JOB_UNAVAILABLE", field)
    if configuration["backend"] != "mlx" or any(
            source.get(key) != configuration[key] for key in ("model_id", "model_revision", "quantization")):
        raise conflict("Adapter was trained on a different model snapshot", "ADAPTER_MODEL_MISMATCH", field)
    # Only files the terminal result references; an orphan upload is not a result.
    rows = c.execute(connection, """SELECT u.artifact_id,u.file_name AS name,u.checksum,u.size_bytes FROM artifacts a
        JOIN artifact_uploads u ON u.artifact_id=a.id AND u.job_id=a.job_id
        WHERE a.job_id=:job AND a.kind='adapter' AND u.file_name IN (:config,:weights)""",
        job=source_id, config=m.ADAPTER_FILES[0], weights=m.ADAPTER_FILES[1]).mappings().all()
    rows = sorted(rows, key=lambda row: row["name"])
    if tuple(row["name"] for row in rows) != m.ADAPTER_FILES:
        raise conflict("Adapter files are not stored on the server", "ADAPTER_NOT_STORED", field)
    return source_id, rows


def adapter_grant(connection, job):
    """Lease.adapter: uploads are immutable, so claim and every renewal return the same pins."""
    stored = stored_adapter(connection, job["owner_id"], job["host_id"], job["configuration"], job["input"])
    if stored is None:
        return None
    return {"job_id": stored[0], "files": [{key: row[key] for key in ("name", "checksum", "size_bytes")}
                                           for row in stored[1]]}


@router.post("/jobs")
def create_job(request: Request, actor: c.Actor, value: Payload):
    adapter_input = value["input"] or {}
    if adapter_input.get("adapter_job_id") is not None and (
            adapter_input.get("mode") != "chat" or value["configuration"]["backend"] != "mlx"):
        raise HTTPException(422, {"message": "adapter_job_id requires a chat job on the mlx backend",
                                  "details": [{"field": "/input/adapter_job_id", "code": "INVALID_VALUE"}]})
    with c.transaction(actor) as connection:
        # Owner checks (404) precede replay so a guessed foreign id is never disclosed.
        # host() also takes BE-05's host lock, serializing with reports, plans, consents and claims.
        host(connection, value["host_id"], actor)
        found = c.execute(connection, """SELECT
            EXISTS (SELECT 1 FROM recommendations r JOIN candidates k ON k.recommendation_id=r.id
              WHERE r.id=:rec AND k.id=:candidate AND r.owner_id=:owner)
            AND EXISTS (SELECT 1 FROM installation_plans WHERE id=:plan AND owner_id=:owner)
            AND EXISTS (SELECT 1 FROM consents WHERE id=:consent AND owner_id=:owner)""",
            rec=value["recommendation_id"], candidate=value["candidate_id"], plan=value["plan_id"],
            consent=value["consent_id"], owner=actor.user_id).scalar_one()
        if not found:
            raise HTTPException(404, "Job reference not found")

        def create():
            require_job_snapshot(connection, value)
            configuration = value["configuration"]
            if configuration["backend"] not in FORMATS:
                raise conflict("This backend has no dispatchable runner runtime",
                               "JOB_WORKLOAD_NOT_DISPATCHABLE", "/configuration")
            dataset = value["dataset"] or {}
            report = require_current_inputs(connection, {
                "plan_id": value["plan_id"], "owner_id": actor.user_id, "host_id": value["host_id"],
                "recommendation_id": value["recommendation_id"], "candidate_id": value["candidate_id"],
                "dataset_id": dataset.get("dataset_id"), "dataset_revision": dataset.get("revision"),
                "configuration": configuration,
            }, value["consent_id"])
            lease_model(connection, configuration)
            runtime_for_job(connection, value, report)
            stored_adapter(connection, actor.user_id, value["host_id"], configuration, value["input"])
            manifest = pinned_training_dataset(dataset, configuration)
            job_id = "job_" + uuid4().hex
            c.execute(connection, """INSERT INTO jobs(id,owner_id,host_id,recommendation_id,candidate_id,plan_id,
                consent_id,configuration,dataset_id,dataset_revision,dataset_manifest,input)
                VALUES (:id,:owner,:host,:rec,:candidate,:plan,:consent,CAST(:configuration AS jsonb),
                  :dataset_id,:dataset_revision,CAST(:manifest AS jsonb),CAST(:input AS jsonb))""",
                id=job_id, owner=actor.user_id, host=value["host_id"], rec=value["recommendation_id"],
                candidate=value["candidate_id"], plan=value["plan_id"], consent=value["consent_id"],
                configuration=json.dumps(configuration), dataset_id=dataset.get("dataset_id"),
                dataset_revision=dataset.get("revision"), manifest=json.dumps(manifest) if manifest else None,
                input=json.dumps(value["input"]) if value["input"] is not None else None)
            audit(connection, actor.user_id, "job.created", job_id, request.state.request_id)
            return job_view(connection, job_id, actor.user_id)

        return c.replayable(connection, request, actor, value, 202, create)


def lease_view(connection, actor, job_id, lease_id, expires_at, runtime):
    job = job_view(connection, job_id, actor.user_id)
    changes = c.execute(connection, "SELECT changes FROM installation_plans WHERE id=:id",
                        id=job["plan_id"]).scalar_one()
    manifest = c.execute(connection, "SELECT dataset_manifest FROM jobs WHERE id=:id", id=job_id).scalar_one()
    # Claim checked the draft (runtime_for_job); renewals return the identical consented grant.
    return m.Lease.model_validate({"job": job, "lease_id": lease_id, "expires_at": utc(expires_at),
                                   "runtime": runtime, "model": lease_model(connection, job["configuration"]),
                                   "speculative": plan_speculative(changes), "dataset_manifest": manifest,
                                   "adapter": adapter_grant(connection, job)}).model_dump()


@router.post("/runners/{runner_id}/jobs/claim")
def claim_job(runner_id: m.ID, request: Request, actor: c.Actor, value: Payload, policy: Policy):
    if actor.runner_id != runner_id:
        raise HTTPException(403, "Runner scope mismatch")
    # Lock order: runner (write, the lease trigger updates it) -> host -> job, so claims
    # on one host serialize with each other and with BE-05 report/plan/consent changes.
    with c.transaction(actor, roles=RUNNER_ROLES, write_runner=True) as connection:
        host(connection, actor.host_id, actor)

        def claim():
            observation = latest_observation(connection, actor.host_id)
            if observation is None or not report_is_fresh(observation["report"], observation["now"]):
                return EMPTY_LEASE
            # Any lease history disqualifies a job: it may have run and needs a stop confirmation.
            job = c.execute(connection, """SELECT j.id FROM jobs j
                JOIN model_revisions mr ON mr.model_id=j.configuration->>'model_id'
                  AND mr.revision=j.configuration->>'model_revision'
                JOIN consents s ON s.id=j.consent_id JOIN installation_plans p ON p.id=j.plan_id
                JOIN recommendations r ON r.id=j.recommendation_id
                WHERE j.host_id=:host AND j.owner_id=:owner AND j.status='queued' AND NOT j.cancel_requested
                  AND ((j.input IS NOT NULL AND j.configuration->>'workload'='inference'
                    AND ((j.configuration->>'backend'='llama.cpp' AND mr.format='gguf')
                      OR (j.configuration->>'backend'='mlx' AND mr.format='mlx')))
                    OR (j.configuration->>'workload' IN ('lora','qlora') AND j.input IS NULL
                      AND j.dataset_manifest IS NOT NULL
                      AND ((j.configuration->>'backend'='mlx' AND mr.format='mlx')
                        OR (j.configuration->>'backend'='pytorch' AND mr.format='safetensors-snapshot'))))
                  AND mr.active AND NOT mr.gated
                  AND s.status='active' AND least(s.expires_at,p.expires_at)>clock_timestamp()
                  AND r.report_id=:report
                  AND NOT EXISTS (SELECT 1 FROM leases l WHERE l.job_id=j.id)
                ORDER BY j.created_at,j.id LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
                host=actor.host_id, owner=actor.user_id, report=observation["id"]).scalar()
            if job is None:
                return EMPTY_LEASE
            current = owned_job(connection, job, actor.user_id)
            observation = require_current_inputs(connection, current, current["consent_id"])
            runtime = runtime_for_job(connection, current, observation)
            if current["configuration"]["workload"] != "inference":
                dataset = job_view(connection, job, actor.user_id)["dataset"]
                if pinned_training_dataset(dataset, current["configuration"]) != current["dataset_manifest"]:
                    raise conflict("Dataset manifest differs from the pinned job snapshot", "JOB_DATASET_MISMATCH")
            lease_id = "lease_" + uuid4().hex
            expires_at = c.execute(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at,runtime)
                VALUES (:id,:job,:runner,clock_timestamp()+make_interval(secs=>:ttl),CAST(:runtime AS jsonb))
                RETURNING expires_at""", id=lease_id, job=job, runner=actor.runner_id,
                ttl=policy.offline_after_seconds, runtime=json.dumps(runtime)).scalar_one()
            audit(connection, actor.user_id, "job.claimed", job, request.state.request_id)
            return lease_view(connection, actor, job, lease_id, expires_at, runtime)

        return c.replayable(connection, request, actor, value, 200, claim)


@router.post("/jobs/{job_id}/lease")
def renew_lease(job_id: m.ID, request: Request, actor: c.Actor, value: Payload, policy: Policy):
    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        _, lease = assigned_job(connection, actor, job_id, value["lease_id"])

        def renew():
            require_live_lease(connection, lease)
            # A cancel request does not end the lease: the runner learns it here and confirms the stop.
            row = c.execute(connection, """UPDATE leases
                SET expires_at=greatest(expires_at,clock_timestamp()+make_interval(secs=>:ttl))
                WHERE id=:lease RETURNING expires_at,runtime""",
                lease=value["lease_id"], ttl=policy.offline_after_seconds).mappings().one()
            if row["runtime"] is None:
                raise HTTPException(409, "Lease was not issued by a runner claim")
            return lease_view(connection, actor, job_id, value["lease_id"], row["expires_at"], row["runtime"])

        return c.replayable(connection, request, actor, value, 200, renew)


@router.post("/jobs/{job_id}/stop-confirmation")
def confirm_stop(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    """Record a stop the lease holder confirmed after its lease expired, so the owner may retry.

    The runner's word is the only stop evidence: a live lease must still end through /result, and
    only the runner credential that held this lease (still valid, not revoked) can confirm it.
    """
    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        job, lease = assigned_job(connection, actor, job_id, value["lease_id"])

        def confirm():
            current = job
            now = c.execute(connection, "SELECT clock_timestamp()").scalar_one()
            if lease["released_at"] is None:
                if lease["expires_at"] > now:
                    raise conflict("Lease is still live; report the stop through the job result",
                                   "JOB_LEASE_ACTIVE", "/lease_id")
                if transition_allowed(current["status"], "timed_out"):
                    # The sweep has not reached this expired lease yet: apply the same expiry first.
                    finish_job(connection, job_id, value["lease_id"], "timed_out", "NOT_TESTED",
                               confirmed_stop=False, failure_code="LEASE_EXPIRED")
                    audit(connection, actor.user_id, "job.timed_out", job_id, request.state.request_id)
                    current = owned_job(connection, job_id, actor.user_id)
            if current["stopped_at"] is None:
                if current["status"] not in ("timed_out", "failed"):
                    raise conflict("Job has no unconfirmed stop for this lease", "JOB_STOP_NOT_PENDING", "/lease_id")
                c.execute(connection, "UPDATE jobs SET stopped_at=clock_timestamp() WHERE id=:id", id=job_id)
                audit(connection, actor.user_id, "job.stop_confirmed_late", job_id, request.state.request_id)
                current = owned_job(connection, job_id, actor.user_id)
            return m.StopConfirmation.model_validate({"job_id": job_id, "status": current["status"],
                                                      "stopped_at": utc(current["stopped_at"])}).model_dump()

        return c.replayable(connection, request, actor, value, 200, confirm)


def log_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, "Invalid log timestamp") from None
    if parsed.tzinfo is None:
        raise HTTPException(400, "Invalid log timestamp")
    return parsed


@router.post("/jobs/{job_id}/logs")
def upload_logs(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        _, lease = assigned_job(connection, actor, job_id, value["lease_id"])

        def append():
            require_live_lease(connection, lease)
            for entry in value["entries"]:
                entry = entry | {"message": mask_sensitive(CREDENTIAL.sub("[REDACTED]", entry["message"])),
                                 "recorded_at": log_timestamp(entry["recorded_at"])}
                saved = c.execute(connection, """SELECT sequence,level,redacted_message AS message,recorded_at
                    FROM job_logs WHERE job_id=:job AND id=:id""", job=job_id, id=entry["log_id"]).mappings().first()
                if saved is not None:
                    if dict(saved) != {key: entry[key] for key in saved.keys()}:
                        raise conflict("Log id was already used with different content", "LOG_ID_REUSED")
                    continue
                if c.execute(connection, "SELECT 1 FROM job_logs WHERE job_id=:job AND sequence=:sequence",
                             job=job_id, sequence=entry["sequence"]).first():
                    raise conflict("Log sequence was already used by another log id", "LOG_SEQUENCE_REUSED")
                c.execute(connection, """INSERT INTO job_logs(job_id,id,sequence,level,redacted_message,recorded_at,lease_id)
                    VALUES (:job,:id,:sequence,:level,:message,:recorded_at,:lease)""", job=job_id,
                    id=entry["log_id"], sequence=entry["sequence"], level=entry["level"],
                    message=entry["message"], recorded_at=entry["recorded_at"], lease=value["lease_id"])
            return {"accepted": True}

        return c.replayable(connection, request, actor, value, 202, append)


@router.get("/jobs/{job_id}/logs")
def list_logs(job_id: m.ID, actor: c.Actor, limit: int = Query(50, ge=1, le=100),
              after_sequence: int = Query(0, ge=0, le=2**63 - 1)):
    with c.transaction(actor) as connection:
        owned_job(connection, job_id, actor.user_id)
        rows = c.execute(connection, """SELECT id AS log_id,sequence,recorded_at,level,redacted_message AS message
            FROM job_logs WHERE job_id=:job AND sequence>:after ORDER BY sequence LIMIT :limit""",
            job=job_id, after=after_sequence, limit=limit).mappings()
        return [dict(row) | {"recorded_at": utc(row["recorded_at"])} for row in rows]


def expire_leases(connection, limit=25):
    """Trusted bounded sweep. A deadline supplies no evidence that a process stopped."""
    leases = c.execute(connection, """SELECT l.id,l.job_id,j.owner_id FROM leases l
        JOIN jobs j ON j.id=l.job_id WHERE l.released_at IS NULL AND l.expires_at<=clock_timestamp()
          AND j.status IN ('queued','running') ORDER BY l.expires_at,l.id
        LIMIT :limit FOR NO KEY UPDATE OF l SKIP LOCKED""", limit=limit).mappings().all()
    for lease in leases:
        job = owned_job(connection, lease["job_id"], lease["owner_id"], lock=True)
        if not transition_allowed(job["status"], "timed_out"):
            continue
        finish_job(connection, job["id"], lease["id"], "timed_out", "NOT_TESTED",
                   confirmed_stop=False, failure_code="LEASE_EXPIRED")
        audit(connection, job["owner_id"], "job.timed_out", job["id"], uuid4())
    return len(leases)


def lease_sweep_loop(stop, interval):
    """Run one bounded transaction per interval, retrying failures without claiming success."""
    while not stop.is_set():
        try:
            with c.db_transaction() as connection:
                expire_leases(connection)
        except Exception:
            # DB diagnostics can contain connection secrets; keep the operational message fixed.
            logging.getLogger(__name__).error("Lease expiry sweep failed; retrying on next interval")
        if stop.wait(interval):
            break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mark a batch of expired job leases as timed out.")
    parser.add_argument("operation", choices=["expire-leases"])
    parser.parse_args()
    with c.db_transaction() as connection:
        expired = expire_leases(connection)
    print(f"Expired job leases: {expired}")
