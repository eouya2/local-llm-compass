"""Read-only HTTP admission, real PostgreSQL ownership and fresh-report gates."""
import json
from uuid import uuid4

import pytest

import catalog
import datasets
import gpu_reports
from contract import ROOT
from test_database import sql
import test_database
import test_job_control_database
from test_job_control_database import fixture
from test_job_dispatch_database import call, policy
from test_gpu_dispatch_database import store_report

pytestmark = pytest.mark.database
db = test_database.db
backend = test_job_control_database.backend


def report_id(backend, item):
    with backend.engine.connect() as connection:
        return sql(connection, "SELECT report_id FROM recommendations WHERE id=:id", id=item.recommendation).scalar_one()


def counts(backend):
    with backend.engine.connect() as connection:
        return {table: sql(connection, f"SELECT count(*) FROM {table}").scalar_one() for table in (
            "recommendations", "candidates", "installation_plans", "consents", "jobs", "idempotency_records",
            "audit_events", "model_revisions", "dataset_revisions")}


def test_availability_is_owned_fresh_and_read_only(backend, monkeypatch):
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item, other = fixture(backend), fixture(backend)
    current = report_id(backend, item)
    path = f"/hosts/{item.host}/workload-availability?report_id={current}"
    assert call(backend, "GET", path, token="bob").status_code == 404
    assert call(backend, "GET", path, token=item.runner).status_code == 403
    assert call(backend, "GET", f"/hosts/{other.host}/workload-availability?report_id={current}").status_code == 404
    before = counts(backend)
    response = call(backend, "GET", path)
    assert response.status_code == 200
    value = response.json()
    assert value["report_id"] == current and value["host_id"] == item.host
    assert value["local_agent"]["connected"] is False and value["local_agent"]["local_tools"] is False
    assert all(not item["available"] for item in value["training"].values())
    assert call(backend, "GET", path).json() == value
    assert counts(backend) == before
    store_report(backend, item, gpu_reports.apple())
    assert call(backend, "GET", path).status_code == 409
    stale = fixture(backend, age=601)
    assert call(backend, "GET", f"/hosts/{stale.host}/workload-availability?report_id={report_id(backend, stale)}").status_code == 409


def test_default_sample_requires_active_exact_served_revision(db, monkeypatch):
    import workload_availability

    monkeypatch.setenv("DATASET_DIR", str(ROOT.parent / "datasets"))
    actor = catalog.Principal("alice")
    # Catalog deactivation is permanent in production. Roll these test-only state
    # transitions back so the module's shared schema does not retire the real sample.
    with db.connect() as connection, connection.begin() as transaction:
        try:
            [record] = datasets.provision_datasets(connection)
            expected = {key: value for key, value in record.items() if key != "active"}
            assert workload_availability.active_sample_dataset(connection, actor) == expected
            sql(connection, "UPDATE dataset_revisions SET active=false WHERE dataset_id=:id", id=record["dataset_id"])
            assert workload_availability.active_sample_dataset(connection, actor) is None
            unserved = expected | {"revision": "e" * 40}
            catalog.register(connection, "datasets", unserved)
            assert workload_availability.active_sample_dataset(connection, actor) is None
        finally:
            transaction.rollback()


def test_legacy_chat_snapshot_read_preserves_saved_bytes(backend):
    item = fixture(backend)
    identifier = "legacy_" + uuid4().hex
    examples = json.loads((ROOT / "examples/api.json").read_bytes())
    response = examples["Recommendation"] | {"recommendation_id": identifier,
        "status": "needs_information", "candidates": [], "missing_fields": ["min_context_tokens"],
        "input": {"host_id": item.host, "report_id": report_id(backend, item), "workload": "inference",
                  "priority": "memory", "purpose": "chat_ko"}}
    with backend.engine.begin() as connection:
        sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,workload,priority,status,
            algorithm_revision,catalog_revision,decision_snapshot)
            SELECT :id,owner_id,host_id,report_id,workload,priority,'needs_information',
                   algorithm_revision,catalog_revision,CAST(:snapshot AS jsonb)
            FROM recommendations WHERE id=:original""",
            snapshot=json.dumps({"response": response}), id=identifier, original=item.recommendation)
        snapshot = sql(connection, "SELECT decision_snapshot::text FROM recommendations WHERE id=:id", id=identifier).scalar_one()
    result = call(backend, "GET", f"/recommendations/{identifier}")
    assert result.status_code == 200 and result.json()["input"]["purpose"] == "chat_ko"
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT decision_snapshot::text FROM recommendations WHERE id=:id", id=identifier).scalar_one() == snapshot


def test_measured_endpoint_does_not_create_execution_state_and_tracks_agent_credentials(backend, monkeypatch, tmp_path):
    if not (ROOT.parent / "recommendation/rec08_selector.py").is_file():
        pytest.skip("REC-08 source is outside the backend-only build context")
    monkeypatch.syspath_prepend(str(ROOT.parent / "recommendation"))
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    monkeypatch.setenv("DATASET_DIR", str(ROOT.parent / "datasets"))
    import cuda_training_fixtures
    import live_recommendations

    item = fixture(backend)
    observed = gpu_reports.nvidia_dgpu("615.71.09")
    store_report(backend, item, observed)
    with backend.engine.begin() as connection:
        [dataset] = datasets.provision_datasets(connection)
        dataset.pop("active")
        catalog.register(connection, "models", cuda_training_fixtures.record())
        sql(connection, "UPDATE runners SET last_seen_at=clock_timestamp() WHERE id=:id", id=item.runner)
        sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,expires_at)
            VALUES (:id,:runner,'access',:hash,clock_timestamp()+interval '1 hour')""",
            id="credential_" + uuid4().hex, runner=item.runner,
            hash=catalog.secret_digest("test-only-availability-credential"))
    path = tmp_path / "inputs.json"
    path.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": gpu_reports.GIB,
        "options": [cuda_training_fixtures.option(observed, dataset, workload) for workload in ("lora", "qlora")]}),
        encoding="utf-8")
    monkeypatch.setenv("REC08_CPU_INPUTS", str(path))
    monkeypatch.setattr(live_recommendations, "collect", lambda *args, **kwargs: pytest.fail("read-only availability must not discover remote models"))
    before = counts(backend)
    endpoint = f"/hosts/{item.host}/workload-availability?report_id={observed['report_id']}"
    response = call(backend, "GET", endpoint)
    assert response.status_code == 200
    value = response.json()
    assert value["dataset"] == dataset
    assert all(item["available"] and item["candidate_count"] == 1 for item in value["training"].values())
    assert value["local_agent"]["connected"] and value["local_agent"]["model_chat"]
    assert value["local_agent"]["local_tools"] is False
    assert counts(backend) == before
    with backend.engine.begin() as connection:
        sql(connection, "UPDATE credentials SET revoked_at=clock_timestamp() WHERE runner_id=:runner", runner=item.runner)
    offline = call(backend, "GET", endpoint).json()["local_agent"]
    assert not offline["connected"] and not offline["model_chat"] and not offline["local_tools"]
