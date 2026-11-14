"""Real PostgreSQL, stored hardware and catalog fixtures, synthetic REC decisions."""
import json
from uuid import uuid4

import pytest

from contract import plan_digest
import recommendations_api as api
import test_database
from test_database import REV, sql
import test_job_control_database
from test_job_control_database import fixture, report
from test_job_dispatch_database import call, claim, job_create, policy

pytestmark = pytest.mark.database
backend = test_job_control_database.backend
db = test_database.db


def engine(**inputs):
    request, runtime = inputs["request"], inputs["runtime"]
    model = inputs["models"][0]
    return {
        "contract_version": "rec-07-v0.2-draft", "catalog_revision": inputs["catalog_revision"],
        "algorithm_revision": inputs["algorithm_revision"], "report_id": request["report_id"], "placeholder": False,
        "status": "ready", "alternatives": [], "selected": {
            "candidate_id": "selection1", "model_id": model["model_id"], "model_revision": model["revision"],
            "license": model["license"], "workload": "inference", "runner": "cpu-native", "backend": "llama.cpp",
            "os": inputs["report"]["system"]["os"]["value"], "support": "supported",
            "backend_version": runtime["version"], "config_version": "config-v1", "training": None,
            "quantization": model["quantization"], "context_tokens": 2048, "batch_size": 1,
            "estimated_memory_bytes": 1234, "confidence": "medium", "reasons": ["Synthetic decision"],
            "execution_validation": "NOT_TESTED",
        },
    }


def request_for(backend, item):
    with backend.engine.connect() as connection:
        report_id = sql(connection, "SELECT report_id FROM recommendations WHERE id=:id",
                        id=item.recommendation).scalar_one()
    return {"host_id": item.host, "report_id": report_id, "workload": "inference",
            "priority": "memory", "min_context_tokens": 1024}


def test_recommendation_snapshot_plan_consent_and_claim(backend, monkeypatch):
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item = fixture(backend)
    value = request_for(backend, item)
    assert call(backend, "POST", "/recommendations", value, token="bob").status_code == 404
    assert call(backend, "POST", "/recommendations", value, token=item.runner).status_code == 403
    generated = []

    def decide(**inputs):
        model = next(record for record in inputs["models"] if record["model_id"] == item.model)
        generated.append(inputs)
        return engine(**(inputs | {"models": [model]}))

    monkeypatch.setattr(api, "recommendation_engine", lambda: (decide, REV))
    key = uuid4().hex
    response = call(backend, "POST", "/recommendations", value, key=key)
    assert response.status_code == 201
    recommendation = response.json()
    identifier = recommendation["recommendation_id"]
    assert recommendation["status"] == "ready"
    assert recommendation["candidates"][0]["configuration"]["model_id"] == item.model
    assert call(backend, "POST", "/recommendations", value, key=key).json() == recommendation
    assert len(generated) == 1
    assert call(backend, "GET", f"/recommendations/{identifier}", token="bob").status_code == 404
    assert call(backend, "GET", f"/recommendations/{identifier}").json() == recommendation

    selection = {"host_id": item.host, "recommendation_id": identifier, "candidate_id": "selection1"}
    assert call(backend, "POST", "/installation-plans/generate", selection, token="bob").status_code == 404
    assert call(backend, "POST", "/installation-plans/generate", selection | {"changes": []}).status_code == 400
    plan_key = uuid4().hex
    response = call(backend, "POST", "/installation-plans/generate", selection, key=plan_key)
    assert response.status_code == 201
    plan = response.json()
    assert call(backend, "POST", "/installation-plans/generate", selection, key=plan_key).json() == plan
    assert plan["changes"][0]["runtime"]["profile_id"] == "llama-cpp-b12110-cpu-macos-aarch64"
    assert plan["changes"][1]["model"]["revision"] == REV
    digest_input = {key: value for key, value in plan.items() if key not in ("digest", "plan_id", "expires_at")}
    assert plan_digest(digest_input) == plan["digest"]
    digest_input["changes"][0]["runtime"]["source"] = "https://example.com/changed-runtime"
    assert plan_digest(digest_input) != plan["digest"]

    def consent_for(plan):
        response = call(backend, "POST", f"/installation-plans/{plan['plan_id']}/consents",
                        {"plan_version": plan["version"], "plan_digest": plan["digest"]})
        assert response.status_code == 201
        return response.json()["consent_id"]

    consent = consent_for(plan)
    updated = call(backend, "POST", "/installation-plans/generate", selection).json()
    assert updated["version"] == plan["version"] + 1 and updated["digest"] != plan["digest"]
    assert call(backend, "GET", f"/consents/{consent}").json()["status"] == "superseded"
    current_consent = consent_for(updated)
    job = call(backend, "POST", "/jobs", job_create(item, plan_id=updated["plan_id"],
        consent_id=current_consent, recommendation_id=identifier, candidate_id="selection1",
        configuration=updated["configuration"]))
    assert job.status_code == 202
    # The existing fixture job is older. Cancel it before claiming the generated plan's job.
    assert call(backend, "POST", f"/jobs/{item.job}/cancel", {}).status_code == 202
    lease = claim(backend, item.runner).json()
    assert lease["job"]["job_id"] == job.json()["job_id"]
    assert lease["runtime"] == updated["changes"][0]["runtime"]
    assert lease["model"] == updated["changes"][1]["model"]


def test_missing_input_unavailable_engine_and_untrusted_decision(backend, monkeypatch):
    item = fixture(backend)
    value = request_for(backend, item)
    missing = call(backend, "POST", "/recommendations", value | {"min_context_tokens": None})
    assert missing.status_code == 201 and missing.json()["status"] == "needs_information"
    monkeypatch.setattr(api, "import_module", lambda _: (_ for _ in ()).throw(ImportError()))
    assert call(backend, "POST", "/recommendations", value).status_code == 503
    monkeypatch.setattr(api, "recommendation_engine", lambda: (lambda **inputs:
        engine(**inputs) | {"placeholder": True}, REV))
    failed = call(backend, "POST", "/recommendations", value, key=uuid4().hex)
    assert failed.status_code == 503
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM recommendations WHERE host_id=:host",
                   host=item.host).scalar_one() == 2  # fixture and missing-information response


def test_claim_ignores_jobs_based_on_a_previous_capability_report(backend, monkeypatch):
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item = fixture(backend)
    diag = "diag_" + uuid4().hex
    observed = report(diag)["report"]
    with backend.engine.begin() as connection:
        sql(connection, """INSERT INTO diagnostics(id,host_id,owner_id,status)
            VALUES (:id,:host,'alice','succeeded')""", id=diag, host=item.host)
        sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,
            schema_version,report) VALUES (:id,:host,'alice',:diag,:runner,:version,CAST(:report AS jsonb))""",
            id=observed["report_id"], host=item.host, diag=diag, runner=item.runner,
            version=observed["schema_version"], report=json.dumps(observed))
    response = claim(backend, item.runner)
    assert response.status_code == 200 and response.json()["job"] is None
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM leases WHERE job_id=:id", id=item.job).scalar_one() == 0
