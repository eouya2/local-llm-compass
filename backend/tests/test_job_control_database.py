"""Fixed job/report/plan fixtures on real PostgreSQL, with test-only identities."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from starlette.requests import Request

from app import app
import catalog
import job_control
import models
import runtime_profiles
from test_capabilities_database import report
import test_database
from test_database import CONFIG, DIGEST, REV, add_job, sql

pytestmark = pytest.mark.database
db = test_database.db


@pytest.fixture
def backend(db, monkeypatch):
    identities = {"alice": catalog.Principal("alice"), "bob": catalog.Principal("bob")}

    def verified(request: Request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token in identities:
            return identities[token]
        return catalog.verified_principal(request)

    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, verified)
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "job-fixture")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"job-fixture": Fernet.generate_key().decode()}))
    return SimpleNamespace(client=TestClient(app), engine=db, identities=identities)


def fixture(backend, *, lease=False, training=False, age=0, short_lease=False, platform=None,
            model_format="gguf", inference_input=None):
    suffix = uuid4().hex[:12]
    item = SimpleNamespace(**{name: name + "_" + suffix for name in
                            ("job", "host", "runner", "other", "plan", "consent", "recommendation", "model", "lease")})
    item.dataset = "dataset_" + suffix if training else None
    item.config = CONFIG | {"model_id": item.model, "workload": "lora" if training else "inference"}
    if training:
        item.config["training"] = {"dataset_revision": REV, "lora_rank": 8, "iters": 120,
                                   "max_seq_length": 512, "num_layers": 8}
    diagnostic = "diag_" + suffix
    observed = report(diagnostic, age=age)["report"]
    if platform is not None:
        observed["system"]["os"]["value"], observed["system"]["architecture"]["value"] = platform
    with backend.engine.begin() as connection:
        sql(connection, "INSERT INTO hosts(id,owner_id,name) VALUES (:host,'alice','fixture')", host=item.host)
        sql(connection, """INSERT INTO runners(id,host_id,kind,name,state) VALUES
          (:runner,:host,'agent','assigned','active'),(:other,:host,'agent','unassigned','active')""",
            runner=item.runner, other=item.other, host=item.host)
        sql(connection, "INSERT INTO diagnostics(id,host_id,owner_id,status) VALUES (:id,:host,'alice','succeeded')",
            id=diagnostic, host=item.host)
        sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report)
          VALUES (:id,:host,'alice',:diag,:runner,:version,CAST(:report AS jsonb))""",
            id=observed["report_id"], host=item.host, diag=diagnostic, runner=item.runner,
            version=observed["schema_version"], report=json.dumps(observed))
        sql(connection, "INSERT INTO models(id) VALUES (:id)", id=item.model)
        sql(connection, """INSERT INTO model_revisions(model_id,revision,license_id,source,checksum,format,size_bytes,gated)
          VALUES (:id,:rev,'mit','https://example.com/model',:digest,:format,1,false)""",
            id=item.model, rev=REV, digest=DIGEST, format=model_format)
        if item.dataset:
            sql(connection, "INSERT INTO datasets(id,owner_id,visibility) VALUES (:id,'alice','private')", id=item.dataset)
            sql(connection, """INSERT INTO dataset_revisions(dataset_id,revision,format,checksum,license_id,source,split)
              VALUES (:id,:rev,'jsonl-text-v1',:digest,'mit','https://example.com/data','train')""",
                id=item.dataset, rev=REV, digest=DIGEST)
        # The fixture candidate was evaluated on the platform's CPU runtime profile.
        runtimes = runtime_profiles.select_runtimes(observed)
        cpu = [entry for entry in runtimes if entry["device_id"] == "cpu"]
        snapshot = {"runtimes": runtimes, "response": {"candidates": [
            {"candidate_id": "candidate1", "runtime": {"profile_id": entry["runtime"]["profile_id"],
                                                       "backend": "cpu", "device_id": "cpu"}} for entry in cpu]}}
        sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,dataset_id,dataset_revision,
          workload,priority,status,algorithm_revision,catalog_revision,decision_snapshot)
          VALUES (:id,'alice',:host,:report,:dataset,:dataset_rev,:workload,'memory','ready',:rev,:rev,
          CAST(:snapshot AS jsonb))""",
            id=item.recommendation, host=item.host, report=observed["report_id"], dataset=item.dataset,
            dataset_rev=REV if training else None, workload=item.config["workload"], rev=REV,
            snapshot=json.dumps(snapshot))
        sql(connection, """INSERT INTO candidates(recommendation_id,id,model_id,model_revision,configuration,
          confidence,reasons,execution_validation) VALUES (:rec,'candidate1',:model,:rev,CAST(:config AS jsonb),
          'unknown','[]','NOT_TESTED')""", rec=item.recommendation, model=item.model, rev=REV,
            config=json.dumps(item.config))
        sql(connection, """INSERT INTO installation_plans(id,owner_id,host_id,recommendation_id,candidate_id,
          version,digest,configuration,changes,expires_at) VALUES (:plan,'alice',:host,:rec,'candidate1',
          1,:digest,CAST(:config AS jsonb),'[{"kind":"configuration"}]',clock_timestamp()+interval '30 minutes')""",
            plan=item.plan, host=item.host, rec=item.recommendation, digest=DIGEST, config=json.dumps(item.config))
        sql(connection, """INSERT INTO consents(id,owner_id,plan_id,plan_version,plan_digest,expires_at)
          VALUES (:consent,'alice',:plan,1,:digest,clock_timestamp()+interval '20 minutes')""",
            consent=item.consent, plan=item.plan, digest=DIGEST)
        add_job(connection, item.job, host_id=item.host, recommendation_id=item.recommendation, plan_id=item.plan,
                consent_id=item.consent, configuration=json.dumps(item.config), dataset_id=item.dataset,
                dataset_revision=REV if training else None,
                **({"input": json.dumps(inference_input)} if inference_input else {}))
        if lease:
            sql(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at)
              VALUES (:lease,:job,:runner,clock_timestamp()+make_interval(secs=>:ttl))""",
                lease=item.lease, job=item.job, runner=item.runner, ttl=1 if short_lease else 600)
    for runner in (item.runner, item.other):
        backend.identities[runner] = catalog.Principal("alice", "agent", runner_id=runner, host_id=item.host)
    return item


def request(backend, method, path, value=None, *, token="alice", key=None):
    headers = {"Authorization": "Bearer " + token}
    if method == "POST":
        headers["Idempotency-Key"] = key or uuid4().hex
    return backend.client.request(method, "/api/v1/jobs" + path, json=value, headers=headers)


def post(backend, job, action, value, **kwargs):
    return request(backend, "POST", f"/{job}/{action}", value, **kwargs)


def event(item, sequence=1):
    return {"lease_id": item.lease, "sequence": sequence, "status": "running", "progress": 7,
            "message": "synthetic text omitted from state history"}


def result(item, sequence=2, status="cancelled", artifacts=None):
    return {"job_id": item.job, "lease_id": item.lease, "sequence": sequence, "status": status,
            "execution_validation": "NOT_TESTED", "failure_code": None, "artifacts": artifacts or []}


def test_unassigned_cancel_is_terminal_and_owner_scoped(backend):
    item = fixture(backend)
    assert request(backend, "GET", f"/{item.job}", token="bob").status_code == 404
    assert request(backend, "GET", f"/{item.job}/result", token="bob").status_code == 404
    assert request(backend, "GET", f"/{item.job}/result").status_code == 409
    assert not request(backend, "GET", "", token="bob").json()
    assert post(backend, item.job, "cancel", {}, token="bob").status_code == 404
    key = uuid4().hex
    response = post(backend, item.job, "cancel", {}, key=key)
    assert response.status_code == 202
    assert response.json()["status"] == "cancelled" and response.json()["cancel_requested"]
    assert post(backend, item.job, "cancel", {}, key=key).json() == response.json()
    assert post(backend, item.job, "cancel", {}).json() == response.json()
    persisted = models.JobResult.model_validate(request(backend, "GET", f"/{item.job}/result").json())
    assert persisted.status == "cancelled" and persisted.execution_validation == "NOT_TESTED"
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT stopped_at IS NOT NULL FROM jobs WHERE id=:id", id=item.job).scalar_one()
        assert sql(connection, "SELECT count(*) FROM audit_events WHERE resource_id=:id AND action='job.cancel_requested'",
                   id=item.job).scalar_one() == 1


def test_active_lease_requires_matching_runner_sequence_and_stop_confirmation(backend):
    item = fixture(backend, lease=True)
    assert post(backend, item.job, "events", event(item), token=item.other).status_code == 403
    assert post(backend, item.job, "result", result(item), token=item.runner).status_code == 409
    event_key = uuid4().hex
    started = post(backend, item.job, "events", event(item), token=item.runner, key=event_key)
    assert started.status_code == 200 and started.json()["status"] == "running"
    assert post(backend, item.job, "events", event(item), token=item.runner, key=event_key).json() == started.json()
    assert post(backend, item.job, "events", event(item) | {"progress": 8},
                token=item.runner, key=event_key).status_code == 409
    assert post(backend, item.job, "events", event(item) | {"sequence": 2**63}, token=item.runner).status_code == 400
    cancelling = post(backend, item.job, "cancel", {})
    assert cancelling.status_code == 202 and cancelling.json()["status"] == "running"
    assert cancelling.json()["cancel_requested"]
    assert request(backend, "GET", f"/{item.job}/result").status_code == 409
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == 409
    assert post(backend, item.job, "events", event(item, 2), token=item.runner).status_code == 409
    assert post(backend, item.job, "result", result(item, 1), token=item.runner).status_code == 409
    assert post(backend, item.job, "result", result(item) | {"job_id": "different"}, token=item.runner).status_code == 400
    result_key = uuid4().hex
    stopped = post(backend, item.job, "result", result(item), token=item.runner, key=result_key)
    assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"
    assert post(backend, item.job, "result", result(item), token=item.runner, key=result_key).json() == stopped.json()
    assert post(backend, item.job, "result", result(item, 3), token=item.runner).status_code == 409
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT stopped_at IS NOT NULL FROM jobs WHERE id=:id", id=item.job).scalar_one()
        assert sql(connection, "SELECT released_at IS NOT NULL FROM leases WHERE id=:id", id=item.lease).scalar_one()
        assert sql(connection, "SELECT count(*) FROM job_events WHERE job_id=:id", id=item.job).scalar_one() == 2
        assert sql(connection, "SELECT count(*) FROM audit_events WHERE resource_id=:id AND action='job.stop_confirmed'",
                   id=item.job).scalar_one() == 1
    retry = post(backend, item.job, "retry", {"consent_id": item.consent})
    assert retry.status_code == 202 and retry.json()["retry_of_job_id"] == item.job


def test_released_lease_never_completes_cancellation(backend):
    item = fixture(backend, lease=True)
    with backend.engine.begin() as connection:
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=item.lease)
    response = post(backend, item.job, "cancel", {})
    assert response.json()["status"] == "queued" and response.json()["cancel_requested"]
    assert request(backend, "GET", f"/{item.job}/result").status_code == 409
    assert post(backend, item.job, "result", result(item), token=item.runner).status_code == 409
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == 409


def test_timeout_releases_lease_without_recording_stop(backend):
    item = fixture(backend, lease=True, short_lease=True)
    with backend.engine.begin() as connection:
        sql(connection, "SELECT pg_sleep(1)")
        assert job_control.expire_leases(connection) == 1
        assert job_control.expire_leases(connection) == 0
        assert sql(connection, "SELECT stopped_at FROM jobs WHERE id=:id", id=item.job).scalar_one() is None
    persisted = request(backend, "GET", f"/{item.job}/result").json()
    assert persisted["status"] == "timed_out" and persisted["failure_code"] == "LEASE_EXPIRED"
    assert post(backend, item.job, "result", result(item), token=item.runner).status_code == 409
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == 409


def test_retry_preserves_training_snapshot_and_serializes_the_lineage(backend):
    item = fixture(backend, training=True)
    original = post(backend, item.job, "cancel", {}).json()
    assert post(backend, item.job, "retry", {"consent_id": item.consent, "configuration": CONFIG}).status_code == 400
    value = {"consent_id": item.consent}
    keys = [uuid4().hex, uuid4().hex]
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(post, backend, item.job, "retry", value, key=key) for key in keys]
        responses = [pending.result() for pending in requests]
    assert sorted(r.status_code for r in responses) == [202, 409]
    retry, winning_key = next((r.json(), key) for r, key in zip(responses, keys) if r.status_code == 202)
    assert post(backend, item.job, "retry", value, key=winning_key).json() == retry
    retry_id = retry["job_id"]
    assert retry["retry_of_job_id"] == item.job and retry["status"] == "queued"
    for field in ("configuration", "dataset", "recommendation_id", "candidate_id", "plan_id"):
        assert retry[field] == original[field]
    assert retry["dataset"]["dataset_id"] == item.dataset
    post(backend, retry_id, "cancel", {})
    next_attempt = post(backend, retry_id, "retry", value)
    assert next_attempt.status_code == 202
    assert post(backend, item.job, "retry", value).status_code == 409


@pytest.mark.parametrize("gate", ["old_report", "new_report", "model", "dataset", "consent"])
def test_retry_rechecks_current_inputs(backend, gate):
    item = fixture(backend, training=True, age=1200 if gate == "old_report" else 0)
    post(backend, item.job, "cancel", {})
    with backend.engine.begin() as connection:
        if gate == "model":
            sql(connection, "UPDATE model_revisions SET active=false WHERE model_id=:id", id=item.model)
        elif gate == "dataset":
            sql(connection, "UPDATE dataset_revisions SET active=false WHERE dataset_id=:id", id=item.dataset)
        elif gate == "consent":
            sql(connection, "UPDATE consents SET status='revoked' WHERE id=:id", id=item.consent)
        elif gate == "new_report":
            diag = "diag_" + uuid4().hex
            observed = report(diag)["report"]
            sql(connection, """INSERT INTO diagnostics(id,host_id,owner_id,status)
              VALUES (:id,:host,'alice','succeeded')""", id=diag, host=item.host)
            sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,
              schema_version,report) VALUES (:id,:host,'alice',:diag,:runner,:version,CAST(:report AS jsonb))""",
                id=observed["report_id"], host=item.host, diag=diag, runner=item.runner,
                version=observed["schema_version"], report=json.dumps(observed))
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == 409
    assert request(backend, "GET", f"/{item.job}").json()["dataset"]["dataset_id"] == item.dataset
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM jobs WHERE retry_of_job_id=:id", id=item.job).scalar_one() == 0


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_terminal_result_and_artifacts_commit_or_rollback_together(backend, status):
    item = fixture(backend, lease=True)
    assert post(backend, item.job, "events", event(item), token=item.runner).status_code == 200
    artifact = {"artifact_id": item.job + "_output", "kind": "output", "checksum": DIGEST,
                "size_bytes": 1, "media_type": "application/octet-stream"}
    malformed = result(item, status="failed") | {"failure_code": "C:/raw/path"}
    assert post(backend, item.job, "result", malformed, token=item.runner).status_code == 400
    failed = post(backend, item.job, "result", result(item, status=status, artifacts=[artifact, artifact]),
                  token=item.runner)
    assert failed.status_code == 409
    assert request(backend, "GET", f"/{item.job}").json()["status"] == "running"
    assert request(backend, "GET", f"/{item.job}/result").status_code == 409
    finished = post(backend, item.job, "result", result(item, status=status, artifacts=[artifact]),
                    token=item.runner)
    assert finished.status_code == 200 and finished.json()["artifacts"] == [artifact | {"file_name": None, "stored": False}] and finished.json()["status"] == status
    assert request(backend, "GET", f"/{item.job}/result").json() == finished.json()
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == (202 if status == "failed" else 409)
