"""Job creation, runner claim, lease renewal and logs over HTTP on real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from time import sleep
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

import models
import test_database
from test_database import DIGEST, REV, add_job, sql
from test_job_control_database import backend, fixture  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.database
db = test_database.db
PROFILE = "llama-cpp-b12110-cpu-macos-aarch64"
INPUT = {"prompt": "Synthetic dispatch prompt", "max_tokens": 16}


def policy(offline_after=60):
    return json.dumps({"enrollment_ttl_seconds": 600, "access_ttl_seconds": 3600,
                       "offline_after_seconds": offline_after})


@pytest.fixture
def api(backend, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    return backend


def call(api, method, path, value=None, *, token="alice", key=None, params=None):
    headers = {"Authorization": "Bearer " + token}
    if method == "POST":
        headers["Idempotency-Key"] = key or uuid4().hex
    return api.client.request(method, "/api/v1" + path, json=value, headers=headers, params=params)


def job_create(item, **changes):
    return {"host_id": item.host, "recommendation_id": item.recommendation, "candidate_id": "candidate1",
            "plan_id": item.plan, "consent_id": item.consent, "configuration": item.config,
            "dataset": None, "input": INPUT} | changes


def claim(api, runner, *, token=None, **kwargs):
    return call(api, "POST", f"/runners/{runner}/jobs/claim", {}, token=token or runner, **kwargs)


def detail(response):
    return [entry["code"] for entry in response.json()["details"]]


def entry(sequence, **changes):
    return {"log_id": f"log_{sequence}", "sequence": sequence, "recorded_at": "2026-11-13T00:00:00Z",
            "level": "info", "message": f"token {sequence} generated"} | changes


def test_create_job_checks_owner_references_and_replays(api):
    item = fixture(api)
    value = job_create(item)
    assert call(api, "POST", "/jobs", value, token="bob").status_code == 404
    assert call(api, "POST", "/jobs", value, token=item.runner).status_code == 403
    for missing in ("consent_id", "plan_id"):
        assert call(api, "POST", "/jobs", value | {missing: "absent"}).status_code == 404
    assert call(api, "POST", "/jobs", value | {"recommendation_id": "absent"}).status_code == 404
    without_input = call(api, "POST", "/jobs", {key: field for key, field in value.items() if key != "input"})
    assert without_input.status_code == 400 and {"field": "/input", "code": "REQUIRED"} in without_input.json()["details"]
    assert call(api, "POST", "/jobs", value | {"input": {"prompt": "x", "max_tokens": 1025}}).status_code == 400
    changed = call(api, "POST", "/jobs", value | {"configuration": item.config | {"context_length": 4096}})
    assert changed.status_code == 409 and detail(changed) == ["JOB_REFERENCE_MISMATCH"]
    key = uuid4().hex
    created = call(api, "POST", "/jobs", value, key=key)
    assert created.status_code == 202
    job = models.Job.model_validate(created.json())
    assert job.status == "queued" and job.input.model_dump() == INPUT and job.retry_of_job_id is None
    assert call(api, "POST", "/jobs", value, key=key).json() == created.json()
    assert call(api, "POST", "/jobs", value | {"input": INPUT | {"max_tokens": 1}}, key=key).status_code == 409
    assert call(api, "GET", f"/jobs/{job.job_id}").json() == created.json()
    assert call(api, "GET", f"/jobs/{job.job_id}", token="bob").status_code == 404
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM audit_events WHERE resource_id=:id AND action='job.created'",
                   id=job.job_id).scalar_one() == 1
    with api.engine.begin() as connection:
        sql(connection, "UPDATE consents SET status='revoked' WHERE id=:id", id=item.consent)
    assert call(api, "POST", "/jobs", value).status_code == 409


def test_create_job_requires_a_runtime_profile_for_the_latest_report(api):
    item = fixture(api, platform=("windows", "x86_64"))
    response = call(api, "POST", "/jobs", job_create(item))
    assert response.status_code == 409 and detail(response) == ["RUNTIME_PROFILE_UNAVAILABLE"]
    stale = fixture(api, age=1200)
    assert call(api, "POST", "/jobs", job_create(stale)).status_code == 409


def test_create_job_rejects_work_no_runner_can_execute(api):
    item = fixture(api, model_format="safetensors")
    response = call(api, "POST", "/jobs", job_create(item))
    assert response.status_code == 409 and detail(response) == ["MODEL_NOT_DISPATCHABLE"]
    training = fixture(api, training=True)
    dataset = {"dataset_id": training.dataset, "revision": REV, "format": "jsonl-text-v1", "checksum": DIGEST,
               "license": "mit", "source": "https://example.com/data", "split": "train"}
    mismatch = call(api, "POST", "/jobs", job_create(training, input=None, dataset=dataset | {"split": "test"}))
    assert mismatch.status_code == 409 and detail(mismatch) == ["JOB_DATASET_MISMATCH"]
    lora = call(api, "POST", "/jobs", job_create(training, input=None, dataset=dataset))
    assert lora.status_code == 409 and detail(lora) == ["TRAINING_NOT_MEASURED"]
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM jobs WHERE host_id IN (:a,:b)",
                   a=item.host, b=training.host).scalar_one() == 2  # only the SQL fixtures


def test_claim_returns_runtime_and_model_then_renews_through_cancellation(api):
    item = fixture(api)
    assert claim(api, item.runner, token=item.other).status_code == 403
    assert call(api, "POST", f"/runners/{item.runner}/jobs/claim", {}).status_code == 403
    key = uuid4().hex
    claimed = claim(api, item.runner, key=key)
    assert claimed.status_code == 200
    lease = models.Lease.model_validate(claimed.json())
    assert lease.job.job_id == item.job and lease.job.status == "queued"
    assert lease.runtime.profile_id == PROFILE and lease.runtime.license == "MIT"
    assert lease.model.model_dump() == {"model_id": item.model, "revision": REV, "source": "https://example.com/model",
                                        "checksum": DIGEST, "size_bytes": 1, "format": "gguf", "license": "mit",
                                        "gated": False}
    assert claim(api, item.runner, key=key).json() == claimed.json()
    assert claim(api, item.other).json() == {"job": None, "lease_id": None, "expires_at": None,
                                             "runtime": None, "model": None}
    renewal = {"lease_id": lease.lease_id}
    assert call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.other).status_code == 403
    assert call(api, "POST", f"/jobs/{item.job}/lease", renewal).status_code == 403
    assert call(api, "POST", f"/jobs/{item.job}/lease", {"lease_id": "absent"}, token=item.runner).status_code == 409
    renewed = call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.runner)
    assert renewed.status_code == 200
    body = models.Lease.model_validate(renewed.json())
    assert body.lease_id == lease.lease_id and body.expires_at >= lease.expires_at
    assert (body.runtime, body.model) == (lease.runtime, lease.model)
    assert call(api, "POST", f"/jobs/{item.job}/cancel", {}).json()["cancel_requested"]
    cancelled = call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.runner)
    assert cancelled.status_code == 200 and cancelled.json()["job"]["cancel_requested"]
    assert cancelled.json()["lease_id"] == lease.lease_id
    stop = {"job_id": item.job, "lease_id": lease.lease_id, "sequence": 1, "status": "cancelled",
            "execution_validation": "NOT_TESTED", "failure_code": None, "artifacts": []}
    assert call(api, "POST", f"/jobs/{item.job}/result", stop, token=item.runner).status_code == 200
    assert call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.runner).status_code == 409
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT runtime->>'profile_id' FROM leases WHERE id=:id",
                   id=lease.lease_id).scalar_one() == PROFILE


def test_claim_skips_ineligible_jobs_and_orders_oldest_first(api):
    item = fixture(api)
    with api.engine.begin() as connection:
        add_job(connection, "second_" + item.job, host_id=item.host, recommendation_id=item.recommendation,
                plan_id=item.plan, consent_id=item.consent, configuration=json.dumps(item.config))
    first = claim(api, item.runner).json()
    second = claim(api, item.other).json()
    assert (first["job"]["job_id"], second["job"]["job_id"]) == (item.job, "second_" + item.job)
    assert claim(api, item.runner).json()["job"] is None
    revoked = fixture(api)
    with api.engine.begin() as connection:
        sql(connection, "UPDATE consents SET status='revoked' WHERE id=:id", id=revoked.consent)
    assert claim(api, revoked.runner).json()["job"] is None
    inactive = fixture(api)
    with api.engine.begin() as connection:
        sql(connection, "UPDATE model_revisions SET active=false WHERE model_id=:id", id=inactive.model)
    assert claim(api, inactive.runner).json()["job"] is None


def test_claim_without_runtime_profile_conflicts_and_admits_nothing(api):
    item = fixture(api, platform=(None, "aarch64"))
    response = claim(api, item.runner)
    assert response.status_code == 409 and detail(response) == ["RUNTIME_PROFILE_UNAVAILABLE"]
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM leases WHERE job_id=:id", id=item.job).scalar_one() == 0


@pytest.mark.parametrize("jobs,same_runner", [(1, False), (2, False), (2, True)])
def test_parallel_claims_never_assign_one_job_twice(api, jobs, same_runner):
    item = fixture(api)
    if jobs == 2:
        with api.engine.begin() as connection:
            add_job(connection, "second_" + item.job, host_id=item.host, recommendation_id=item.recommendation,
                    plan_id=item.plan, consent_id=item.consent, configuration=json.dumps(item.config))
    barrier = Barrier(2)

    def attempt(runner):
        barrier.wait(timeout=10)
        return claim(api, runner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(attempt, (item.runner, item.runner if same_runner else item.other)))
    assert [response.status_code for response in responses] == [200, 200]
    claimed = [response.json()["job"]["job_id"] for response in responses if response.json()["job"]]
    assert len(claimed) == jobs and len(set(claimed)) == jobs
    with api.engine.connect() as connection:
        assert sql(connection, """SELECT count(*) FROM leases l JOIN jobs j ON j.id=l.job_id
          WHERE j.host_id=:host AND l.released_at IS NULL""", host=item.host).scalar_one() == jobs
        assert sql(connection, """SELECT max(n) FROM (SELECT count(*) AS n FROM leases l JOIN jobs j ON j.id=l.job_id
          WHERE j.host_id=:host GROUP BY l.job_id) per_job""", host=item.host).scalar_one() == 1


def test_expired_lease_rejects_renewal_logs_and_events(api, monkeypatch):
    item = fixture(api)
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy(offline_after=1))
    lease = claim(api, item.runner).json()["lease_id"]
    sleep(1.2)
    assert call(api, "POST", f"/jobs/{item.job}/lease", {"lease_id": lease}, token=item.runner).status_code == 409
    assert call(api, "POST", f"/jobs/{item.job}/logs", {"lease_id": lease, "entries": [entry(1)]},
                token=item.runner).status_code == 409
    progress = {"lease_id": lease, "sequence": 1, "status": "running", "progress": 1, "message": None}
    assert call(api, "POST", f"/jobs/{item.job}/events", progress, token=item.runner).status_code == 409


def expire_consent(api, item):
    """Move the fixture's plan and consent `expires_at` into the past (as a slow download would)."""
    with api.engine.begin() as connection:
        sql(connection, "ALTER TABLE consents DISABLE TRIGGER consent_mutation")
        sql(connection, "ALTER TABLE installation_plans DISABLE TRIGGER history_immutable")
        sql(connection, """UPDATE consents SET created_at=clock_timestamp()-interval '2 hours',
          expires_at=clock_timestamp()-interval '1 minute' WHERE id=:id""", id=item.consent)
        sql(connection, """UPDATE installation_plans SET created_at=clock_timestamp()-interval '2 hours',
          expires_at=clock_timestamp()-interval '1 minute' WHERE id=:id""", id=item.plan)
        sql(connection, "ALTER TABLE installation_plans ENABLE TRIGGER history_immutable")
        sql(connection, "ALTER TABLE consents ENABLE TRIGGER consent_mutation")


def test_claimed_lease_outlives_plan_and_consent_expiry(api):
    item = fixture(api)
    lease = claim(api, item.runner).json()["lease_id"]
    expire_consent(api, item)
    renewal = {"lease_id": lease}
    # A long download past the consent's expiry keeps its lease and still reports progress.
    renewed = call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.runner)
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["lease_id"] == lease and not renewed.json()["job"]["cancel_requested"]
    progress = {"lease_id": lease, "sequence": 1, "status": "running", "progress": 40, "message": None}
    assert call(api, "POST", f"/jobs/{item.job}/events", progress, token=item.runner).status_code == 200
    # Admission still needs an unexpired consent: a new job on it is refused.
    assert call(api, "POST", "/jobs", job_create(item)).status_code == 409
    # Revocation still stops the job: renewal reports the stop request instead of extending silently.
    assert call(api, "POST", f"/consents/{item.consent}/revoke", {}).status_code in (200, 202)
    stopped = call(api, "POST", f"/jobs/{item.job}/lease", renewal, token=item.runner)
    assert stopped.status_code == 200 and stopped.json()["job"]["cancel_requested"]


def test_unclaimed_job_with_expired_consent_is_not_claimed(api):
    item = fixture(api)
    expire_consent(api, item)
    assert claim(api, item.runner).json()["job"] is None


def test_logs_are_idempotent_bounded_redacted_and_owner_only(api, monkeypatch):
    item = fixture(api)
    lease = claim(api, item.runner).json()["lease_id"]
    path = f"/jobs/{item.job}/logs"
    batch = {"lease_id": lease, "entries": [entry(2), entry(1, level="warning")]}
    assert call(api, "POST", path, batch, token=item.other).status_code == 403
    assert call(api, "POST", path, batch).status_code == 403
    key = uuid4().hex
    accepted = call(api, "POST", path, batch, token=item.runner, key=key)
    assert accepted.status_code == 202 and accepted.json() == {"accepted": True}
    assert call(api, "POST", path, batch, token=item.runner, key=key).json() == {"accepted": True}
    assert call(api, "POST", path, batch, token=item.runner).status_code == 202
    reused = call(api, "POST", path, {"lease_id": lease, "entries": [entry(3), entry(1, message="changed")]},
                  token=item.runner)
    assert reused.status_code == 409 and detail(reused) == ["LOG_ID_REUSED"]
    taken = call(api, "POST", path, {"lease_id": lease, "entries": [entry(1, log_id="other")]}, token=item.runner)
    assert taken.status_code == 409 and detail(taken) == ["LOG_SEQUENCE_REUSED"]
    for invalid in ([], [entry(n) for n in range(1, 102)], [entry(4, message="x" * 4097)],
                    [entry(4) | {"sequence": 0}], [entry(4, recorded_at="yesterday")], [entry(4, level="debug")]):
        assert call(api, "POST", path, {"lease_id": lease, "entries": invalid}, token=item.runner).status_code == 400
    secret = "lc_runner_" + "A" * 43
    owner = "test-only-owner-" + "A" * 43
    monkeypatch.setenv("LOCAL_OWNER_TOKEN", owner)
    extra = f"{owner} hf_TestSecret12345 Bearer private.bearer lc_install_private /home/privateuser/model"
    assert call(api, "POST", path, {"lease_id": lease, "entries": [entry(4, message=f"echo {secret} done {extra}")]},
                token=item.runner).status_code == 202
    assert call(api, "GET", path, token="bob").status_code == 404
    assert call(api, "GET", path, token=item.runner).status_code == 403
    logs = call(api, "GET", path).json()
    assert [row["sequence"] for row in logs] == [1, 2, 4] and logs[0]["level"] == "warning"
    assert logs[2]["message"].startswith("echo [REDACTED] done ")
    for private in (secret, owner, "TestSecret12345", "private.bearer", "lc_install_private", "privateuser"):
        assert private not in json.dumps(logs)
    for row in logs:
        models.LogEntry.model_validate(row)
    assert call(api, "GET", path, params={"limit": 1, "after_sequence": 1}).json() == [logs[1]]
    assert call(api, "GET", path, params={"limit": 101}).status_code == 400
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM job_logs WHERE job_id=:id AND lease_id=:lease",
                   id=item.job, lease=lease).scalar_one() == 3


def test_claimed_job_runs_to_a_result_and_retry_keeps_the_input(api):
    item = fixture(api)
    lease = claim(api, item.runner).json()["lease_id"]
    progress = {"lease_id": lease, "sequence": 1, "status": "running", "progress": 50, "message": None}
    assert call(api, "POST", f"/jobs/{item.job}/events", progress, token=item.runner).json()["status"] == "running"
    failed = {"job_id": item.job, "lease_id": lease, "sequence": 2, "status": "failed",
              "execution_validation": "FAILED", "failure_code": "RUNTIME_EXITED", "artifacts": []}
    assert call(api, "POST", f"/jobs/{item.job}/result", failed, token=item.runner).status_code == 200
    retry = call(api, "POST", f"/jobs/{item.job}/retry", {"consent_id": item.consent})
    assert retry.status_code == 202 and retry.json()["input"] == call(api, "GET", f"/jobs/{item.job}").json()["input"]
    assert claim(api, item.other).json()["job"]["job_id"] == retry.json()["job_id"]


def test_inference_job_without_input_is_rejected_by_the_database(api):
    item = fixture(api)
    with api.engine.begin() as connection:
        with pytest.raises(IntegrityError) as rejected:
            with connection.begin_nested():
                add_job(connection, "legacy_" + item.job, host_id=item.host, recommendation_id=item.recommendation,
                        plan_id=item.plan, consent_id=item.consent, configuration=json.dumps(item.config), input=None)
        assert rejected.value.orig.sqlstate == "23514"
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                sql(connection, "UPDATE jobs SET input=NULL WHERE id=:id", id=item.job)
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                sql(connection, "UPDATE jobs SET input=CAST(:input AS jsonb) WHERE id=:id",
                    input=json.dumps({"prompt": "x", "max_tokens": 2000}), id=item.job)
