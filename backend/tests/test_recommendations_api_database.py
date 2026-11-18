"""Real PostgreSQL, stored hardware and catalog fixtures, synthetic REC decisions."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from uuid import uuid4

import pytest

from contract import ROOT, plan_digest
from catalog_seed import load_demo_models
import recommendations_api as api
import test_database
from test_database import REV, sql
import test_job_control_database
from test_job_control_database import fixture, report
from test_job_dispatch_database import call, claim, entry, job_create, policy
from runtime_profiles import select_runtimes

pytestmark = pytest.mark.database
backend = test_job_control_database.backend
db = test_database.db


@pytest.fixture(autouse=True)
def fixture_figures(monkeypatch):
    """Legacy dispatch fixtures supply synthetic figures, never query the real HF service."""
    monkeypatch.setattr(api.live, "measured_metrics", lambda records, path: {
        record["model_id"]: [{"benchmark": "fixture_accuracy", "value": 0.5, "source": "measured",
            "url": "https://example.com/test-only/quality-fixture", "comparison_group": "fixture-only"}]
        for record in records})


def engine(**inputs):
    request = inputs["request"]
    runtime = next(entry["runtime"] for entry in inputs["runtimes"] if entry["device_id"] == "cpu")
    model = inputs["models"][0]
    return {
        "contract_version": "rec-07-v0.2-draft", "catalog_revision": inputs["catalog_revision"],
        "algorithm_revision": inputs["algorithm_revision"], "report_id": request["report_id"], "placeholder": False,
        "status": "ready", "alternatives": [], "selected": {
            "candidate_id": "selection1", "model_id": model["model_id"], "model_revision": model["revision"],
            "license": model["license"], "workload": "inference", "runner": "cpu-native", "backend": "llama.cpp",
            "os": inputs["report"]["system"]["os"]["value"], "support": "supported",
            "backend_version": runtime["version"], "config_version": "config-v1", "training": None,
            "quantization": model["quantization"], "context_tokens": test_database.CONFIG["context_length"],
            "batch_size": 1,
            "estimated_memory_bytes": 1234, "confidence": "medium", "reasons": ["Synthetic decision"],
            "execution_validation": "NOT_TESTED",
        },
    }


def request_for(backend, item):
    with backend.engine.connect() as connection:
        report_id = sql(connection, "SELECT report_id FROM recommendations WHERE id=:id",
                        id=item.recommendation).scalar_one()
    return {"host_id": item.host, "report_id": report_id, "workload": "inference",
            "priority": "memory", "min_context_tokens": 1024, "purpose": "docs", "live_search": False}


def test_legacy_cpu_recommendation_remains_readable_without_rewriting_its_snapshot(backend, monkeypatch):
    item = fixture(backend)
    monkeypatch.setattr(api, "recommendation_engine", lambda: (engine, REV))
    created = call(backend, "POST", "/recommendations", request_for(backend, item))
    assert created.status_code == 201, created.text
    original_id = created.json()["recommendation_id"]
    identifier = "legacy_" + uuid4().hex
    with backend.engine.begin() as connection:
        snapshot = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                       id=original_id).scalar_one()
        runtime = next(e["runtime"] for e in snapshot.pop("runtimes") if e["device_id"] == "cpu")
        # #63 stored the single CPU runtime separately; its public candidates had no runtime field.
        snapshot["runtime"] = runtime
        snapshot["response"]["recommendation_id"] = identifier
        for candidate in snapshot["response"]["candidates"]:
            candidate.pop("runtime")
        sql(connection, """INSERT INTO recommendations(id,owner_id,host_id,report_id,workload,priority,status,
            algorithm_revision,catalog_revision,decision_snapshot)
            SELECT :id,owner_id,host_id,report_id,workload,priority,status,algorithm_revision,catalog_revision,
            CAST(:value AS jsonb) FROM recommendations WHERE id=:original""",
            id=identifier, original=original_id, value=json.dumps(snapshot))
    response = call(backend, "GET", f"/recommendations/{identifier}")
    assert response.status_code == 200, response.text
    assert response.json()["candidates"][0]["runtime"] == {
        "profile_id": runtime["profile_id"], "backend": "cpu", "device_id": "cpu"}
    assert call(backend, "GET", f"/recommendations/{identifier}", token="bob").status_code == 404
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                   id=identifier).scalar_one() == snapshot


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


def test_real_rec08_persists_choice_and_runs_backend_dispatch_flow(backend, monkeypatch, tmp_path):
    """Real selector and DB. Hardware observations, evidence and runner uploads are test inputs."""
    rec_root = ROOT.parent / "recommendation"
    if not (rec_root / "rec08_selector.py").is_file():
        pytest.skip("REC-08 sources are outside the backend-only build context")
    monkeypatch.syspath_prepend(str(rec_root))
    from rec06_contract import load_catalog
    from rec08_selector import ALGORITHM_REVISION

    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item = fixture(backend)
    diagnostic = call(backend, "POST", f"/hosts/{item.host}/diagnostics", {}).json()["diagnostic_id"]
    upload = report(diagnostic)
    observation = upload["report"]
    value = request_for(backend, item) | {"report_id": observation["report_id"]}
    capabilities = f"/hosts/{item.host}/capabilities?response=receipt"
    for pool in observation["memory"]["pools"]:
        pool["available_bytes"] = pool["total_bytes"] | {"value": 8 * 2**30}
        if pool["id"] in observation["cpu"]["memory_pool_ids"]:
            pool["kind"] = "shared_system"  # Apple Silicon once Metal confirms unified memory
    stored = call(backend, "POST", capabilities, upload, token=item.runner)
    assert stored.status_code == 201, stored.text

    monkeypatch.delenv("REC08_CPU_INPUTS", raising=False)
    blocked = call(backend, "POST", "/recommendations", value)
    assert blocked.status_code == 201
    assert "memory_reservation_policy" in blocked.json()["missing_fields"]
    platforms = load_catalog(rec_root / "contracts/rec06/catalog.json")
    row = next(row for row in platforms.rows if row.id == "cpu-apple-inference")
    runtime = next(entry["runtime"] for entry in select_runtimes(observation) if entry["device_id"] == "cpu")
    source = "https://example.com/test-only/cpu-fixture"
    with backend.engine.connect() as connection:
        checksum = sql(connection, "SELECT checksum FROM model_revisions WHERE model_id=:id",
                       id=item.model).scalar_one()
    inputs = tmp_path / "cpu-inputs.json"
    model = {"model_id": item.model, "model_revision": REV, "model_checksum": checksum,
             "runtime_checksum": runtime["checksum"], "platform_id": "cpu-apple",
             "cpu_model": observation["cpu"]["model"]["value"],
             "context_tokens": 2048, "max_context_tokens": 2048, "batch_size": 512,
             "memory_bytes": 2 * 2**30, "memory_confidence": "low", "memory_reference": source,
             "support_reference": source, "collected": "2020-01-01", "expires": "2099-12-31",
             "platform_conditions": {condition: [source] for condition in row.conditions}}
    policy_data = {"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30}
    monkeypatch.setenv("REC08_CPU_INPUTS", str(inputs))
    inputs.write_text(json.dumps(policy_data | {"options": [model | {"cpu_model": "Other CPU"}]}), encoding="utf-8")
    unmatched = call(backend, "POST", "/recommendations", value)
    assert unmatched.status_code == 201
    assert unmatched.json()["missing_fields"] == ["exact_cpu_model_evidence"]
    generic = {key: value for key, value in model.items() if key != "cpu_model"}
    inputs.write_text(json.dumps(policy_data | {"options": [generic]}), encoding="utf-8")

    key = uuid4().hex
    created = call(backend, "POST", "/recommendations", value, key=key)
    assert created.status_code == 201, created.text
    recommendation = created.json()
    assert recommendation["status"] == "ready", recommendation
    assert recommendation["algorithm_revision"] == ALGORITHM_REVISION
    candidate, = recommendation["candidates"]
    assert candidate["configuration"]["model_id"] == item.model
    assert candidate["execution_validation"] == "NOT_TESTED"
    # C8: a measured option without speed/quality evidence.
    assert candidate["evidence"] == {"memory": "measured", "memory_basis": "measured", "speed": None, "quality": None}
    rec_id = recommendation["recommendation_id"]
    assert call(backend, "GET", f"/recommendations/{rec_id}").json() == recommendation
    assert call(backend, "GET", f"/recommendations/{rec_id}", token="bob").status_code == 404
    assert call(backend, "POST", "/recommendations", value, key=key).json() == recommendation
    with backend.engine.connect() as connection:
        saved = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id", id=rec_id).scalar_one()
    targets = saved["engine_decision"]["rec08"]["targets"]
    assert targets[-1]["backend"] == "cpu" and targets[-1]["trace"]["budget_bytes"] == 7 * 2**30
    assert all(target["status"] == "skipped" for target in targets[:-1])  # No GPU evidence configured.

    plan = call(backend, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": rec_id, "candidate_id": candidate["candidate_id"]})
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    consent = call(backend, "POST", f"/installation-plans/{plan['plan_id']}/consents", {
        "plan_version": plan["version"], "plan_digest": plan["digest"]})
    assert consent.status_code == 201, consent.text
    job = call(backend, "POST", "/jobs", job_create(item, plan_id=plan["plan_id"],
        consent_id=consent.json()["consent_id"], recommendation_id=rec_id,
        candidate_id=candidate["candidate_id"], configuration=plan["configuration"]))
    assert job.status_code == 202, job.text
    job_id = job.json()["job_id"]
    lease = claim(backend, item.runner).json()
    assert lease["job"]["job_id"] == job_id and lease["runtime"] == runtime
    assert lease["model"] == plan["changes"][1]["model"]
    path = f"/jobs/{job_id}"
    lease_ref = {"lease_id": lease["lease_id"]}
    renewed = call(backend, "POST", path + "/lease", lease_ref, token=item.runner)
    assert renewed.status_code == 200 and renewed.json()["lease_id"] == lease["lease_id"]
    progress = lease_ref | {"sequence": 1, "status": "running", "progress": 50, "message": None}
    assert call(backend, "POST", path + "/events", progress, token=item.runner).status_code == 200
    logs = lease_ref | {"entries": [entry(1, message="Synthetic runner log")]}
    assert call(backend, "POST", path + "/logs", logs, token=item.runner).status_code == 202
    result = lease_ref | {"job_id": job_id, "sequence": 2, "status": "failed", "failure_code": "RUNNER_STOPPED",
                          "execution_validation": "NOT_TESTED", "artifacts": []}
    assert call(backend, "POST", path + "/result", result, token=item.runner).status_code == 200
    assert call(backend, "GET", path + "/result").json()["execution_validation"] == "NOT_TESTED"
    assert call(backend, "GET", path + "/logs").json() == logs["entries"]
    assert call(backend, "GET", path + "/logs", token="bob").status_code == 404


@pytest.mark.parametrize("changed", [None, "report", "catalog"])
def test_live_collection_does_not_lock_runner_and_rechecks_before_atomic_write(backend, monkeypatch, changed):
    """Block external collection while exercising real HTTP/PG runner operations."""
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", policy())
    item = fixture(backend)
    value = request_for(backend, item) | {"live_search": True}
    entered, release = Event(), Event()
    discovered = next(record for record in load_demo_models() if record["format"] == "gguf") | {
        "model_id": "hf-concurrency-" + uuid4().hex,
        "origin": "discovered",
        "hf": {"repo": "Qwen/Fixture", "url": "https://huggingface.co/Qwen/Fixture",
               "downloads": 1, "likes": 0, "fetched_at": "2026-11-15T00:00:00Z"},
    }

    def collect(records, runtimes, request, *, report=None):
        assert report is not None
        metrics = api.live.measured_metrics([*records, discovered], None)
        entered.set()
        assert release.wait(10), "Fixture collection was never released"
        return api.live.Collection([discovered], metrics, [], {
            "status": "completed", "formats": ["gguf"], "fetched_at": "2026-11-15T00:00:00Z",
            "message": "Synthetic blocked remote collection",
        })

    def decide(**inputs):
        record = next(record for record in inputs["models"] if record["model_id"] == item.model)
        return engine(**(inputs | {"models": [record]}))

    monkeypatch.setattr(api.live, "collect", collect)
    monkeypatch.setattr(api, "recommendation_engine", lambda: (decide, REV))
    key = uuid4().hex
    # Heartbeats renew the caller's stored access credential, so the runner authenticates with a real
    # `lc_runner_` token (the fixture's synthetic principal has none to renew).
    access = "lc_runner_" + uuid4().hex + "A" * 11
    with backend.engine.begin() as connection:
        sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,created_at,expires_at)
          VALUES (:id,:runner,'access',:digest,clock_timestamp(),clock_timestamp()+interval '1 hour')""",
            id=uuid4().hex, runner=item.runner, digest=api.c.secret_digest(access))
    with backend.engine.connect() as connection:
        before = sql(connection, "SELECT count(*) FROM recommendations WHERE host_id=:host",
                     host=item.host).scalar_one()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(call, backend, "POST", "/recommendations", value, key=key)
        try:
            assert entered.wait(5), "Request never reached remote collection"
            queued = call(backend, "GET", f"/hosts/{item.host}/diagnostics",
                          token=item.runner, params={"status": "queued"})
            assert queued.status_code == 200, queued.text
            heartbeat = call(backend, "POST", f"/runners/{item.runner}/heartbeat",
                             {"version": "0.1.0"}, token=access)
            assert heartbeat.status_code == 200, heartbeat.text
            assert not future.done()  # both calls finished while collection is still blocked
            with backend.engine.connect() as connection:
                assert sql(connection, """SELECT count(*) FROM idempotency_records
                    WHERE path='/api/v1/recommendations' AND key=:key""", key=key).scalar_one() == 0
            if changed == "report":
                diagnostic = call(backend, "POST", f"/hosts/{item.host}/diagnostics", {})
                assert diagnostic.status_code == 202, diagnostic.text
                uploaded = call(backend, "POST", f"/hosts/{item.host}/capabilities",
                                report(diagnostic.json()["diagnostic_id"]), token=item.runner)
                assert uploaded.status_code == 201, uploaded.text
            elif changed == "catalog":
                with backend.engine.begin() as connection:
                    sql(connection, "UPDATE model_revisions SET active=false WHERE model_id=:id",
                        id=item.model)
        finally:
            release.set()
        response = future.result(timeout=10)
    assert response.status_code == (201 if changed is None else 409), response.text
    with backend.engine.connect() as connection:
        count = sql(connection, "SELECT count(*) FROM recommendations WHERE host_id=:host",
                    host=item.host).scalar_one()
        saved = sql(connection, """SELECT count(*) FROM idempotency_records
            WHERE path='/api/v1/recommendations' AND key=:key""", key=key).scalar_one()
        imported = sql(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id",
                       id=discovered["model_id"]).scalar_one()
    if changed is None:
        assert count == before + 1 and saved == 1 and imported == 1
        monkeypatch.setattr(api.live, "collect", lambda *args: pytest.fail("Saved replay must not collect again"))
        assert call(backend, "POST", "/recommendations", value, key=key).json() == response.json()
        assert call(backend, "POST", "/recommendations", value | {"priority": "speed"}, key=key).status_code == 409
    else:
        assert count == before and saved == 0 and imported == 0  # no partial import or stale snapshot/replay
