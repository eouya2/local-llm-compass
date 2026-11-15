"""Synthetic evidence -> real PostgreSQL CUDA plan/consent/lease/dataset/result/cancel flow.

These fixtures do not execute PyTorch and are not measurements of a real GPU.
"""
import copy
import json

import pytest

from catalog import register
from contract import plan_digest
import cuda_training_fixtures as fixtures
import datasets as ds
import gpu_reports
import models
import test_datasets
import test_gpu_dispatch_database
from test_database import sql
from test_gpu_dispatch_database import store_report
from test_job_control_database import backend, db, fixture  # noqa: F401
from test_job_dispatch_database import call, claim, job_create

pytestmark = pytest.mark.database
api = test_gpu_dispatch_database.api
pinned = test_datasets.pinned


def prepare(api, pinned, workload="qlora", *, mutate=None):
    item = fixture(api)
    report = gpu_reports.nvidia_dgpu("610.88", context="wsl")
    store_report(api, item, report)
    with api.engine.begin() as connection:
        register(connection, "models", fixtures.record())
        dataset = ds.provision_datasets(connection)[0]
    dataset.pop("active")
    option = fixtures.option(report, dataset, workload)
    if mutate is not None:
        mutate(option)
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30,
                                      "options": [option]}))
    response = call(api, "POST", "/recommendations", {
        "host_id": item.host, "report_id": report["report_id"], "workload": workload, "priority": "memory",
        "min_context_tokens": 512, "dataset": dataset})
    assert response.status_code == 201, response.text
    return item, dataset, response.json()


def dispatch(api, pinned, workload="qlora", *, claim_now=True):
    item, dataset, recommendation = prepare(api, pinned, workload)
    assert recommendation["status"] == "ready", recommendation
    [candidate] = recommendation["candidates"]
    assert candidate["configuration"]["backend"] == "pytorch"
    response = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"]})
    assert response.status_code == 201, response.text
    plan = response.json()
    plan_input = {key: value for key, value in plan.items() if key not in {"digest", "plan_id", "expires_at"}}
    assert plan_digest(plan_input) == plan["digest"]
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents", {
        "plan_version": plan["version"], "plan_digest": plan["digest"]})
    assert consent.status_code == 201, consent.text
    value = job_create(item, recommendation_id=recommendation["recommendation_id"],
                       candidate_id=candidate["candidate_id"], plan_id=plan["plan_id"],
                       consent_id=consent.json()["consent_id"], configuration=plan["configuration"],
                       dataset=dataset, input=None)
    bad = copy.deepcopy(value)
    bad["configuration"]["training"]["iters"] += 1
    assert call(api, "POST", "/jobs", bad).status_code == 409
    response = call(api, "POST", "/jobs", value)
    assert response.status_code == 202, response.text
    lease = None
    if claim_now:
        leased = claim(api, item.runner)
        assert leased.status_code == 200, leased.text
        lease = leased.json()
        models.Lease.model_validate(lease)
    return item, response.json(), plan, lease


@pytest.mark.parametrize("workload,precision", [("lora", "bf16"), ("qlora", "nf4")])
def test_cuda_plan_consent_claim_dataset_and_result(api, pinned, workload, precision):
    item, job, plan, lease = dispatch(api, pinned, workload)
    runtime = lease["runtime"]
    package, model = plan["changes"]
    assert runtime["name"] == "pytorch" and runtime["backend"] == "cuda"
    assert lease["model"]["format"] == "safetensors-snapshot" and "files" in lease["model"]
    assert job["configuration"]["quantization"] == precision and "speculative" not in lease
    assert runtime == package["runtime"] and lease["model"] == model["model"]
    artifacts = [runtime, *runtime["extra_artifacts"]]
    assert package["download_bytes"] == sum(item["download_bytes"] for item in artifacts)
    assert package["installed_bytes"] == sum(item["installed_bytes"] for item in artifacts)
    assert model["download_bytes"] == lease["model"]["size_bytes"]
    modified = copy.deepcopy({key: value for key, value in plan.items() if key not in {"digest", "plan_id", "expires_at"}})
    modified["changes"][0]["runtime"]["extra_artifacts"][0]["checksum"] = "sha256:" + "0" * 64
    assert plan_digest(modified) != plan["digest"]
    params = {"lease_id": lease["lease_id"]}
    root = f"/jobs/{job['job_id']}"
    assert call(api, "GET", root + "/dataset/files/train.jsonl", params=params).status_code == 403
    assert call(api, "GET", root + "/dataset/files/train.jsonl", params=params, token=item.other).status_code == 403
    assert call(api, "GET", root + "/dataset/files/train.jsonl", params=params, token=item.runner).status_code == 200
    assert call(api, "POST", root + "/events", params | {
        "sequence": 1, "status": "running", "progress": 5, "message": None}, token=item.runner).status_code == 200
    result = params | {"job_id": job["job_id"], "sequence": 2, "status": "succeeded",
                       "execution_validation": "PASSED", "failure_code": None,
                       "training_metrics": copy.deepcopy(fixtures.EXAMPLES["TrainingMetrics"]) | {"workload": workload},
                       "artifacts": [
                           {"artifact_id": job["job_id"] + "-adapter-config", "kind": "adapter", "checksum": "sha256:" + "a" * 64,
                            "size_bytes": 3, "media_type": "application/json"},
                           {"artifact_id": job["job_id"] + "-adapter-weights", "kind": "adapter", "checksum": "sha256:" + "b" * 64,
                            "size_bytes": 7, "media_type": "application/octet-stream"}]}
    response = call(api, "POST", root + "/result", result, token=item.runner)
    assert response.status_code == 200, response.text
    assert call(api, "GET", root + "/result").json()["training_metrics"] == result["training_metrics"]
    assert call(api, "GET", root + "/dataset/files/train.jsonl", params=params, token=item.runner).status_code == 409


def test_cuda_cancel_stops_downloads_and_requires_runner_ack(api, pinned):
    item, job, _, lease = dispatch(api, pinned)
    root = f"/jobs/{job['job_id']}"
    params = {"lease_id": lease["lease_id"]}
    response = call(api, "POST", root + "/cancel", {})
    assert response.status_code == 202 and response.json()["cancel_requested"]
    assert call(api, "GET", root + "/dataset/files/train.jsonl", params=params, token=item.runner).status_code == 409
    result = params | {"job_id": job["job_id"], "sequence": 1, "status": "cancelled",
                       "execution_validation": "NOT_TESTED", "failure_code": None, "artifacts": []}
    response = call(api, "POST", root + "/result", result, token=item.runner)
    assert response.status_code == 200, response.text
    assert call(api, "GET", root).json()["status"] == "cancelled"


def test_unmeasured_cuda_is_not_a_missing_runtime_error(api, pinned):
    _, _, recommendation = prepare(api, pinned, mutate=lambda option: option.update(runtime_checksum="sha256:" + "e" * 64))
    assert recommendation["status"] == "no_candidates"
    assert {item["reason"] for item in recommendation["exclusions"]} == {"training_not_measured"}


def test_cuda_claim_rechecks_pinned_dataset_bytes(api, pinned, tmp_path):
    _, job, _, _ = dispatch(api, pinned, claim_now=False)
    (tmp_path / pinned["dataset_id"] / "valid.jsonl").write_bytes(b"tampered\n")
    with api.engine.connect() as connection:
        runner = sql(connection, "SELECT id FROM runners WHERE host_id=:host AND name='assigned'", host=job["host_id"]).scalar_one()
    assert claim(api, runner).status_code == 409
