"""Job control over stored recommendation, consent and lease snapshots."""
import argparse
from datetime import datetime
import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from starlette.exceptions import HTTPException

import catalog as c
from capabilities import REPORT_FUTURE_SKEW_SECONDS, REPORT_MAX_AGE_SECONDS, cancel_unclaimed, host
from contract import transition_allowed
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
RUNNER_ROLES = ("agent", "worker")
RETRYABLE = ("failed", "cancelled", "timed_out")
FAILURE_CODE = re.compile(m.JOB_FAILURE_PATTERN)


async def payload(request: Request, actor: c.Actor):
    action = request.url.path.rsplit("/", 1)[-1]
    schema = {"cancel": m.Empty, "retry": m.RetryCreate, "events": m.JobEvent, "result": m.ResultUpload}[action]
    roles = RUNNER_ROLES if action in ("events", "result") else ("user",)
    if actor.role not in roles:
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, schema)


Payload = Annotated[dict, Depends(payload)]


def owned_job(connection, job_id, owner_id, *, lock=False):
    row = c.execute(connection, """SELECT * FROM jobs WHERE id=:id AND owner_id=:owner"""
                    + (" FOR UPDATE" if lock else ""), id=job_id, owner=owner_id).mappings().first()
    if row is None:
        raise HTTPException(404, "Job not found")
    return row


def job_views(connection, owner_id, *, job_id=None, after_id="", limit=50):
    rows = c.execute(connection, """SELECT j.id AS job_id,j.owner_id,j.host_id,j.recommendation_id,
        j.candidate_id,j.plan_id,j.consent_id,j.configuration,j.status,j.cancel_requested,j.retry_of_job_id,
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
    row = c.execute(connection, """SELECT r.job_id,r.status,r.execution_validation,r.failure_code,
        (SELECT coalesce(jsonb_agg(jsonb_build_object('artifact_id',a.id,'kind',a.kind,'checksum',a.checksum,
            'size_bytes',a.size_bytes,'media_type',a.media_type) ORDER BY a.id),'[]'::jsonb)
          FROM artifacts a WHERE a.job_id=r.job_id) AS artifacts
        FROM job_results r WHERE r.job_id=:job""", job=job_id).mappings().first()
    if row is None:
        raise HTTPException(409, "Job result is not available")
    result = dict(row)
    if result["failure_code"] is not None and not FAILURE_CODE.fullmatch(result["failure_code"]):
        result["failure_code"] = None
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


def require_live_event(connection, job, lease, sequence):
    now = c.execute(connection, "SELECT clock_timestamp()").scalar_one()
    if lease["released_at"] is not None or lease["expires_at"] <= now:
        raise HTTPException(409, "Lease is released or expired")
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


def finish_job(connection, job_id, lease_id, status, validation, *, confirmed_stop, failure_code=None):
    c.execute(connection, """UPDATE jobs SET status=:status,
        stopped_at=CASE WHEN :confirmed THEN clock_timestamp() ELSE NULL END WHERE id=:job""",
        job=job_id, status=status, confirmed=confirmed_stop)
    c.execute(connection, """INSERT INTO job_results(job_id,status,execution_validation,failure_code)
        VALUES (:job,:status,:validation,:code)""", job=job_id, status=status, validation=validation, code=failure_code)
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
            finish_job(connection, job_id, value["lease_id"], status, validation,
                       confirmed_stop=True, failure_code=value["failure_code"])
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


def require_retry_inputs(connection, job, consent_id):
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
        raise HTTPException(409, "Retry needs current consent and active catalog inputs")
    if job["dataset_id"] is not None:
        active = c.execute(connection, """SELECT d.id FROM datasets d JOIN dataset_revisions r ON r.dataset_id=d.id
            WHERE d.id=:id AND r.revision=:rev AND r.active
              AND (d.owner_id=:owner OR d.visibility='public_example') FOR SHARE OF r""",
            id=job["dataset_id"], rev=job["dataset_revision"], owner=job["owner_id"]).first()
        if active is None:
            raise HTTPException(409, "Retry dataset revision is no longer available")
    report = c.execute(connection, """SELECT h.report,clock_timestamp() AS now FROM recommendations r
        JOIN capability_reports h ON h.id=r.report_id AND h.host_id=r.host_id AND h.owner_id=r.owner_id
        WHERE r.id=:rec AND r.host_id=:host AND r.owner_id=:owner AND h.id=(
            SELECT id FROM capability_reports WHERE host_id=:host
            ORDER BY received_at DESC,id DESC LIMIT 1)""", **scope).mappings().first()
    if report is None:
        raise HTTPException(409, "Retry needs the latest capability report")
    try:
        observed = datetime.fromisoformat(report["report"]["created_at"].replace("Z", "+00:00"))
        age = (report["now"] - observed).total_seconds()
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        raise HTTPException(409, "Retry needs a dated capability observation") from None
    if not -REPORT_FUTURE_SKEW_SECONDS <= age <= REPORT_MAX_AGE_SECONDS:
        raise HTTPException(409, "Retry capability observation is outside the accepted time window")


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: m.ID, request: Request, actor: c.Actor, value: Payload):
    with c.transaction(actor) as connection:
        original = owned_job(connection, job_id, actor.user_id)
        # Share BE-05's host lock so reports, plans, consent and retry admission serialize.
        host(connection, original["host_id"], actor)
        original = owned_job(connection, job_id, actor.user_id, lock=True)

        def retry():
            require_stopped_retry_lineage(connection, original)
            require_retry_inputs(connection, original, value["consent_id"])
            retry_id = "job_" + uuid4().hex
            c.execute(connection, """INSERT INTO jobs(id,owner_id,host_id,recommendation_id,candidate_id,plan_id,
                consent_id,configuration,dataset_id,dataset_revision,retry_of_job_id)
                SELECT :retry,owner_id,host_id,recommendation_id,candidate_id,plan_id,
                  :consent,configuration,dataset_id,dataset_revision,id FROM jobs WHERE id=:job""",
                retry=retry_id, consent=value["consent_id"], job=job_id)
            audit(connection, actor.user_id, "job.retry_created", retry_id, request.state.request_id)
            return job_view(connection, retry_id, actor.user_id)

        return c.replayable(connection, request, actor, value, 202, retry)


def expire_leases(connection, limit=25):
    """Trusted one-shot sweep. A deadline supplies no evidence that a process stopped."""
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mark a batch of expired job leases as timed out.")
    parser.add_argument("operation", choices=["expire-leases"])
    parser.parse_args()
    with c.db_transaction() as connection:
        expired = expire_leases(connection)
    print(f"Expired job leases: {expired}")
