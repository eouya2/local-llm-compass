"""Dataset integrity and real selector -> plan -> consent -> training lease on PostgreSQL.

Hardware/evidence/runner results are synthetic inputs; these tests never run a model.
"""
import hashlib
import json

import pytest

import datasets as ds
import gpu_reports
import models
import test_gpu_dispatch_database
from catalog import register
from catalog_seed import load_demo_models
from contract import ROOT
from runtime_profiles import select_runtimes
from test_database import sql
from test_job_control_database import backend, db, fixture  # noqa: F401
from test_gpu_dispatch_database import store_report
from test_job_dispatch_database import call, claim, job_create

pytestmark = pytest.mark.database
api = test_gpu_dispatch_database.api
SOURCE = "https://example.com/test-only/training-evidence"


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "dataset_dir", lambda: tmp_path)
    folder = tmp_path / "compass-ko-sample-v1"
    folder.mkdir()
    files = {}
    for name in ("train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"):
        content = ('{"messages":[{"role":"user","content":"Question"},{"role":"assistant","content":"Answer"}]}\n'
                   if name.endswith(".jsonl") else "[]\n").encode()
        (folder / name).write_bytes(content)
        files[name] = {"checksum": ds.digest(content), "size_bytes": len(content)}
    manifest = {"schema_version": "compass-dataset-v1", "dataset_id": "compass-ko-sample-v1",
                "revision": "d" * 40, "format": "jsonl-chat-v1", "license": "CC0-1.0",
                "source": "https://example.com/ds", "split": "train", "files": files,
                "checksum": files["train.jsonl"]["checksum"]}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def prepare(api, pinned, workload="qlora", *, memory=3 * 2**30, training=True):
    from rec06_contract import load_catalog

    item = fixture(api)
    report = gpu_reports.apple()
    store_report(api, item, report)
    quantization = "8bit" if workload == "lora" else "4bit"
    record = next(row for row in load_demo_models() if row["format"] == "mlx" and row["quantization"] == quantization)
    with api.engine.begin() as connection:
        register(connection, "models", record)
        dataset = ds.provision_datasets(connection)[0]
    listing = call(api, "GET", "/datasets")
    assert listing.status_code == 200
    assert dataset in listing.json()
    dataset.pop("active")
    runtime = next(entry["runtime"] for entry in select_runtimes(report) if entry["runtime"]["backend"] == "mlx")
    catalog = load_catalog(ROOT.parent / "recommendation/contracts/rec06/catalog.json")
    row = next(row for row in catalog.rows if row.id == "apple-metal-" + (workload if training else "inference"))
    option = {"model_id": record["model_id"], "model_revision": record["revision"],
              "model_checksum": record["checksum"], "runtime_checksum": runtime["checksum"],
              "platform_id": "apple-metal", "backend": "mlx", "context_tokens": 512,
              "max_context_tokens": 32768, "batch_size": 2 if training else 512,
              "cpu_model": report["cpu"]["model"]["value"],
              "memory_bytes": memory, "memory_confidence": "medium", "memory_reference": SOURCE,
              "support_reference": SOURCE, "collected": "2020-01-01", "expires": "2099-12-31",
              "platform_conditions": {condition: [SOURCE] for condition in row.conditions},
              "quality_rank": 1, "speed_rank": 1}
    if training:
        option["training"] = {"dataset_revision": dataset["revision"], "workload": workload,
                              "lora_rank": 8, "num_layers": 8, "iters": 120,
                              "max_seq_length": 512, "seconds_per_iter": 0.5, "reference": SOURCE}
    api.inputs.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": 2**30,
                                      "options": [option]}), encoding="utf-8")
    value = {"host_id": item.host, "report_id": report["report_id"], "workload": workload,
             "priority": "memory", "min_context_tokens": 512, "dataset": dataset}
    response = call(api, "POST", "/recommendations", value)
    assert response.status_code == 201, response.text
    return item, dataset, response.json()


def create_training(api, pinned, workload="qlora", *, claim_now=True):
    item, dataset, recommendation = prepare(api, pinned, workload)
    assert recommendation["status"] == "ready", recommendation
    [candidate] = recommendation["candidates"]
    assert candidate["configuration"]["workload"] == workload and "speculative" not in candidate
    plan = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"]})
    assert plan.status_code == 201, plan.text
    plan = plan.json()
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents", {
        "plan_version": plan["version"], "plan_digest": plan["digest"]})
    assert consent.status_code == 201, consent.text
    value = job_create(item, plan_id=plan["plan_id"], consent_id=consent.json()["consent_id"],
                       recommendation_id=recommendation["recommendation_id"], candidate_id=candidate["candidate_id"],
                       configuration=plan["configuration"], dataset=dataset, input=None)
    mismatch = call(api, "POST", "/jobs", value | {"dataset": dataset | {"split": "test"}})
    assert mismatch.status_code == 409
    created = call(api, "POST", "/jobs", value)
    assert created.status_code == 202, created.text
    lease = None
    if claim_now:
        response = claim(api, item.runner)
        assert response.status_code == 200, response.text
        lease = response.json()
        assert lease["job"]["job_id"] == created.json()["job_id"]
        models.Lease.model_validate(lease)
    return item, created.json(), lease


def test_manifest_checks_hash_size_and_training_binding(pinned, tmp_path):
    [manifest] = list(ds.load_manifest(tmp_path))
    dataset = ds.dataset_record(manifest).model_dump()
    snapshot = ds.dataset_manifest(dataset)
    content = (tmp_path / dataset["dataset_id"] / "manifest.json").read_bytes()
    assert snapshot["manifest_checksum"] == ds.digest(content)
    assert snapshot["manifest_size_bytes"] == len(content)
    path = tmp_path / dataset["dataset_id"] / "train.jsonl"
    path.write_bytes(b"tampered\n")
    with pytest.raises(ValueError):
        list(ds.load_manifest(tmp_path))


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_training_dispatch_pins_integrity_and_download_authorization(api, pinned, tmp_path, workload):
    item, job, lease = create_training(api, pinned, workload)
    assert lease["runtime"]["backend"] == "mlx" and "speculative" not in lease
    assert lease["job"]["configuration"]["training"] == {
        "dataset_revision": pinned["revision"], "lora_rank": 8, "num_layers": 8, "iters": 120, "max_seq_length": 512}
    assert lease["job"]["configuration"]["batch_size"] == 2
    path = f"/jobs/{job['job_id']}/dataset/files/"
    params = {"lease_id": lease["lease_id"]}
    assert call(api, "GET", path + "train.jsonl", params=params).status_code == 403
    assert call(api, "GET", path + "train.jsonl", params=params, token=item.other).status_code == 403
    assert call(api, "GET", path + "train.jsonl", params={"lease_id": "absent"}, token=item.runner).status_code == 409
    assert call(api, "GET", path + "train.jsonl", token=item.runner).status_code == 400
    api.identities["foreign"] = api.identities[item.runner].__class__("bob", "worker", runner_id="runner2", host_id="host2")
    assert call(api, "GET", path + "train.jsonl", params=params, token="foreign").status_code == 404
    assert call(api, "GET", path + "LICENSE", params=params, token=item.runner).status_code == 404
    assert call(api, "GET", "/datasets/compass-ko-sample-v1/revisions/" + pinned["revision"] + "/files/train.jsonl",
                token=item.runner).status_code == 404
    for name in ("train.jsonl", "valid.jsonl", "eval_prompts.json", "manifest.json"):
        response = call(api, "GET", path + name, params=params, token=item.runner)
        assert response.status_code == 200, response.text
        assert response.headers["X-Checksum"] == "sha256:" + hashlib.sha256(response.content).hexdigest()
    renewed = call(api, "POST", f"/jobs/{job['job_id']}/lease", params, token=item.runner)
    assert renewed.json()["dataset_manifest"] == lease["dataset_manifest"]
    (tmp_path / pinned["dataset_id"] / "valid.jsonl").write_bytes(b"changed\n")
    assert call(api, "GET", path + "valid.jsonl", params=params, token=item.runner).status_code == 409
    with api.engine.begin() as connection:
        sql(connection, "UPDATE leases SET expires_at=expires_at WHERE id=:id", id=lease["lease_id"])
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=lease["lease_id"])
    assert call(api, "GET", path + "train.jsonl", params=params, token=item.runner).status_code == 409


def test_changed_dataset_manifest_blocks_claim(api, pinned, tmp_path):
    item, job, _ = create_training(api, pinned, claim_now=False)
    path = tmp_path / pinned["dataset_id"] / "manifest.json"
    path.write_text(path.read_text() + "\n", encoding="utf-8")
    response = claim(api, item.runner)
    assert response.status_code == 409
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM leases WHERE job_id=:id", id=job["job_id"]).scalar_one() == 0


def test_training_never_borrows_inference_options_and_reports_memory_exclusion(api, pinned):
    _, _, recommendation = prepare(api, pinned, training=False)
    assert recommendation["status"] == "no_candidates"
    assert {e["reason"] for e in recommendation["exclusions"]} == {"training_not_measured"}
    _, _, recommendation = prepare(api, pinned, memory=2**60)
    assert recommendation["status"] == "no_candidates"
    assert any(e["reason"] == "insufficient_resources" for e in recommendation["exclusions"])
    item, dataset, _ = prepare(api, pinned)
    evidence = json.loads(api.inputs.read_text())
    evidence["options"][0]["training"]["dataset_revision"] = "e" * 40
    api.inputs.write_text(json.dumps(evidence), encoding="utf-8")
    with api.engine.connect() as connection:
        report_id = sql(connection, "SELECT id FROM capability_reports WHERE host_id=:host ORDER BY received_at DESC LIMIT 1",
                        host=item.host).scalar_one()
    mismatched = call(api, "POST", "/recommendations", {
        "host_id": item.host, "report_id": report_id, "workload": "qlora", "priority": "memory",
        "min_context_tokens": 512, "dataset": dataset})
    assert mismatched.status_code == 201 and mismatched.json()["status"] == "no_candidates"
    assert any(e["reason"] == "training_not_measured" for e in mismatched.json()["exclusions"])


def metrics(workload="qlora"):
    return {"workload": workload, "iters": 120, "lora_rank": 8, "num_layers": 8, "batch_size": 2,
            "max_seq_length": 512, "seconds": 60.0, "seconds_per_iter": 0.5,
            "peak_memory_bytes": 2**30, "peak_rss_bytes": 2**31, "validation_loss_before": 3.0,
            "validation_loss_after": 1.0, "keyword_hits_before": 0, "keyword_hits_after": 1,
            "eval_items": 1, "adapter_bytes": 10, "evaluation_scope": "training_facts_memorization",
            "eval_results": [{"prompt": "Synthetic question", "expected_keywords": ["answer"],
                              "before": "unknown", "after": "answer"}]}


def test_training_result_persists_comparison_and_matches_consented_settings(api, pinned, tmp_path, monkeypatch):
    from test_artifact_store_database import upload_adapters

    item, job, lease = create_training(api, pinned)
    path = f"/jobs/{job['job_id']}"
    lease_ref = {"lease_id": lease["lease_id"]}
    assert call(api, "POST", path + "/events", lease_ref | {
        "sequence": 1, "status": "running", "progress": 5, "message": None}, token=item.runner).status_code == 200
    artifacts = upload_adapters(api, monkeypatch, tmp_path, job["job_id"], lease["lease_id"], item.runner,
                                {"adapter_config.json": b"{}\n", "adapters.safetensors": b"weights"})
    value = lease_ref | {"job_id": job["job_id"], "sequence": 2, "status": "succeeded",
                         "execution_validation": "PASSED", "failure_code": None, "artifacts": artifacts}
    assert call(api, "POST", path + "/result", value, token=item.runner).status_code == 400
    assert call(api, "POST", path + "/result", value | {"training_metrics": metrics() | {"lora_rank": 16}},
                token=item.runner).status_code == 400
    response = call(api, "POST", path + "/result", value | {"training_metrics": metrics()}, token=item.runner)
    assert response.status_code == 200, response.text
    saved = call(api, "GET", path + "/result").json()
    assert saved["training_metrics"] == metrics()
    assert saved["artifacts"] == [artifact | {"file_name": name, "stored": True} for artifact, name in
                                  zip(artifacts, ("adapter_config.json", "adapters.safetensors"))]
    assert call(api, "GET", path + "/result", token="bob").status_code == 404
    assert call(api, "GET", path + "/dataset/files/train.jsonl", params=lease_ref, token=item.runner).status_code == 409


def test_inference_cannot_read_training_files_or_submit_training_metrics(api):
    item = fixture(api)
    lease = claim(api, item.runner).json()
    path = f"/jobs/{item.job}"
    lease_ref = {"lease_id": lease["lease_id"]}
    assert "dataset_manifest" not in lease
    assert call(api, "GET", path + "/dataset/files/train.jsonl", params=lease_ref, token=item.runner).status_code == 409
    assert call(api, "POST", path + "/events", lease_ref | {
        "sequence": 1, "status": "running", "progress": 5, "message": None}, token=item.runner).status_code == 200
    result = lease_ref | {"job_id": item.job, "sequence": 2, "status": "succeeded",
                          "execution_validation": "PASSED", "failure_code": None, "artifacts": [],
                          "training_metrics": metrics()}
    assert call(api, "POST", path + "/result", result, token=item.runner).status_code == 400


def test_catalog_stores_chat_without_relabelling_existing_text(api, pinned):
    with api.engine.begin() as connection:
        dataset = ds.provision_datasets(connection)[0]
        formats = sql(connection, """SELECT dataset_id,format FROM dataset_revisions
            WHERE dataset_id IN ('dataset1','compass-ko-sample-v1')""").all()
    assert dataset["format"] == "jsonl-chat-v1"
    assert dict(formats) == {"dataset1": "jsonl-text-v1", "compass-ko-sample-v1": "jsonl-chat-v1"}
    invalid = ds.dataset_record(pinned).model_dump() | {"dataset_id": "invalid-format", "format": "csv"}
    assert call(api, "POST", "/datasets", invalid).status_code == 400


def test_provisioning_retires_unserved_revision_without_touching_other_datasets(api, pinned, tmp_path):
    original = pinned | {"dataset_id": "cutover-lifecycle-dataset"}
    folder = tmp_path / original["dataset_id"]
    (tmp_path / pinned["dataset_id"]).rename(folder)
    (folder / "manifest.json").write_text(json.dumps(original) + "\n")
    other = ds.dataset_record(original).model_dump() | {"dataset_id": "cutover-unrelated"}
    with api.engine.begin() as connection:
        register(connection, "datasets", other)
        ds.provision_datasets(connection)
    replacement = original | {"revision": "e" * 40}
    (folder / "manifest.json").write_text(json.dumps(replacement) + "\n")
    with api.engine.begin() as connection:
        ds.provision_datasets(connection)
    historical = call(api, "GET", f"/datasets/{original['dataset_id']}/revisions/{original['revision']}")
    assert historical.status_code == 200
    assert historical.json()["active"] is False
    records = call(api, "GET", "/datasets").json()
    current = next(item for item in records if item["dataset_id"] == original["dataset_id"])
    assert current["revision"] == replacement["revision"] and current["active"] is True
    assert next(item for item in records if item["dataset_id"] == other["dataset_id"])["active"] is True
