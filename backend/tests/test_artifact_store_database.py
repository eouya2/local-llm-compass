"""Adapter upload/download and evidence v2 on real PostgreSQL with a real pinned training job.

The adapter bytes are synthetic; no model runs here (the M5 run is docs/evidence/hw04/ADAPTER_DOWNLOAD_M5.json).
"""
import copy
import hashlib
import json
import subprocess
import sys

import pytest

import artifact_store
import evidence_bundle
from contract import ROOT
from test_database import sql
from test_datasets import create_training, metrics, pinned  # noqa: F401
from test_job_control_database import backend, db  # noqa: F401
from test_job_dispatch_database import call, detail
from test_gpu_dispatch_database import api as dispatch_api
from validation import validate_payload

pytestmark = pytest.mark.database
api = dispatch_api
CONFIG = b'{"lora_parameters": {"rank": 8}}'
WEIGHTS = bytes(range(256)) * 7


def digest(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def put(api, job_id, artifact_id, content, *, token, lease_id, name="adapters.safetensors", checksum=None,
        headers=None):
    values = {"Authorization": "Bearer " + token, "Content-Type": "application/octet-stream",
              "X-Checksum": checksum or digest(content)} | (headers or {})
    params = {"name": name} | ({} if lease_id is None else {"lease_id": lease_id})
    return api.client.put(f"/api/v1/jobs/{job_id}/artifacts/{artifact_id}", content=content, headers=values,
                          params=params)


def upload_adapters(api, monkeypatch, tmp_path, job_id, lease_id, token, files):
    """Upload files {name: bytes} and return the result artifact entries that reference them."""
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path / "artifacts"))
    artifacts = []
    for name, content in files.items():
        artifact_id = job_id + "-" + name.replace(".", "-")
        response = put(api, job_id, artifact_id, content, token=token, lease_id=lease_id, name=name)
        assert response.status_code == 201, response.text
        artifacts.append({"artifact_id": artifact_id, "kind": "adapter", "checksum": digest(content),
                          "size_bytes": len(content), "media_type": "application/octet-stream"})
    return artifacts


@pytest.fixture
def leased(api, pinned, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path / "artifacts"))
    item, job, lease = create_training(api, pinned, "lora")
    root = f"/jobs/{job['job_id']}"
    assert call(api, "POST", root + "/events", {"lease_id": lease["lease_id"], "sequence": 1, "status": "running",
                                                 "progress": 5, "message": None}, token=item.runner).status_code == 200
    return item, job["job_id"], lease["lease_id"], tmp_path / "artifacts" / job["job_id"]


def training_result(job_id, lease_id, artifacts, sequence=2):
    return {"job_id": job_id, "lease_id": lease_id, "sequence": sequence, "status": "succeeded",
            "execution_validation": "PASSED", "failure_code": None, "artifacts": artifacts,
            "training_metrics": metrics("lora") | {"adapter_bytes": sum(a["size_bytes"] for a in artifacts)}}


def files_in(folder):
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_upload_is_verified_atomic_and_idempotent(api, leased):
    item, job_id, lease_id, folder = leased
    response = put(api, job_id, "weights-1", WEIGHTS, token=item.runner, lease_id=lease_id)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert not validate_payload("StoredArtifact", receipt)
    assert (receipt["checksum"], receipt["size_bytes"], receipt["file_name"]) == (
        digest(WEIGHTS), len(WEIGHTS), "adapters.safetensors")
    assert (folder / "weights-1").read_bytes() == WEIGHTS and files_in(folder) == ["weights-1"]
    assert (folder / "weights-1").stat().st_mode & 0o777 == 0o600
    # A retry of identical bytes replays the receipt; different bytes never replace stored ones.
    again = put(api, job_id, "weights-1", WEIGHTS, token=item.runner, lease_id=lease_id)
    assert again.status_code == 200 and again.json() == receipt
    changed = put(api, job_id, "weights-1", WEIGHTS[:-1] + b"x", token=item.runner, lease_id=lease_id)
    assert changed.status_code == 409 and detail(changed) == ["ARTIFACT_CONFLICT"]
    renamed = put(api, job_id, "weights-1", WEIGHTS, token=item.runner, lease_id=lease_id, name="other.bin")
    assert renamed.status_code == 409
    duplicate_name = put(api, job_id, "weights-2", CONFIG, token=item.runner, lease_id=lease_id)
    assert duplicate_name.status_code == 409 and detail(duplicate_name) == ["ARTIFACT_CONFLICT"]
    assert (folder / "weights-1").read_bytes() == WEIGHTS and files_in(folder) == ["weights-1"]
    # A stored file that went missing is restored by an identical re-upload.
    (folder / "weights-1").unlink()
    assert put(api, job_id, "weights-1", WEIGHTS, token=item.runner, lease_id=lease_id).status_code == 200
    assert (folder / "weights-1").read_bytes() == WEIGHTS


def test_checksum_size_and_header_violations_leave_nothing(api, leased, monkeypatch):
    item, job_id, lease_id, folder = leased
    mismatch = put(api, job_id, "bad-1", WEIGHTS, token=item.runner, lease_id=lease_id, checksum=digest(b"other"))
    assert mismatch.status_code == 400 and detail(mismatch) == ["ARTIFACT_CHECKSUM_MISMATCH"]
    assert put(api, job_id, "bad-2", WEIGHTS, token=item.runner, lease_id=lease_id,
               checksum="md5:abc").status_code == 400
    assert put(api, job_id, "bad-3", WEIGHTS, token=item.runner, lease_id=lease_id,
               headers={"Content-Type": "application/json"}).status_code == 400
    for name in ("../escape", ".hidden", "a/b"):
        assert put(api, job_id, "bad-4", WEIGHTS, token=item.runner, lease_id=lease_id, name=name).status_code in (400, 404)
    monkeypatch.setattr(artifact_store, "MAX_FILE_BYTES", len(WEIGHTS) - 1)
    oversize = put(api, job_id, "big-1", WEIGHTS, token=item.runner, lease_id=lease_id)
    assert oversize.status_code == 400 and detail(oversize) == ["ARTIFACT_TOO_LARGE"]
    monkeypatch.setattr(artifact_store, "MAX_FILE_BYTES", len(WEIGHTS))
    assert put(api, job_id, "exact-1", WEIGHTS, token=item.runner, lease_id=lease_id).status_code == 201
    monkeypatch.setattr(artifact_store, "MAX_JOB_BYTES", len(WEIGHTS) + len(CONFIG) - 1)
    quota = put(api, job_id, "config-1", CONFIG, token=item.runner, lease_id=lease_id, name="adapter_config.json")
    assert quota.status_code == 400 and detail(quota) == ["ARTIFACT_QUOTA_EXCEEDED"]
    assert files_in(folder) == ["exact-1"]  # no temp files survive a rejected body
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT artifact_id FROM artifact_uploads WHERE job_id=:job",
                   job=job_id).scalars().all() == ["exact-1"]


def test_upload_requires_the_assigned_runner_and_live_lease(api, leased):
    item, job_id, lease_id, folder = leased
    assert put(api, job_id, "w-1", WEIGHTS, token="alice", lease_id=lease_id).status_code == 403
    assert put(api, job_id, "w-1", WEIGHTS, token=item.other, lease_id=lease_id).status_code == 403
    assert put(api, job_id, "w-1", WEIGHTS, token=item.runner, lease_id="lease_absent").status_code == 409
    assert put(api, job_id, "w-1", WEIGHTS, token=item.runner, lease_id=None).status_code == 400
    api.identities["foreign"] = api.identities[item.runner].__class__("bob", "worker", runner_id="runner2", host_id="host2")
    assert put(api, job_id, "w-1", WEIGHTS, token="foreign", lease_id=lease_id).status_code == 404
    assert put(api, "job_absent", "w-1", WEIGHTS, token=item.runner, lease_id=lease_id).status_code == 404
    assert files_in(folder) == []
    with api.engine.begin() as connection:
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=lease_id)
    released = put(api, job_id, "w-1", WEIGHTS, token=item.runner, lease_id=lease_id)
    assert released.status_code == 409 and files_in(folder) == []


def test_cancel_requested_job_refuses_uploads(api, leased):
    item, job_id, lease_id, folder = leased
    assert call(api, "POST", f"/jobs/{job_id}/cancel", {}).status_code == 202
    refused = put(api, job_id, "w-1", WEIGHTS, token=item.runner, lease_id=lease_id)
    assert refused.status_code == 409 and detail(refused) == ["ARTIFACT_NOT_ACCEPTED"]


def test_result_references_only_uploaded_adapters_and_owner_downloads(api, leased, tmp_path, monkeypatch):
    item, job_id, lease_id, folder = leased
    root = f"/jobs/{job_id}"
    artifacts = upload_adapters(api, monkeypatch, tmp_path, job_id, lease_id, item.runner,
                                {"adapter_config.json": CONFIG, "adapters.safetensors": WEIGHTS})
    orphan = put(api, job_id, "orphan-1", b"unused", token=item.runner, lease_id=lease_id, name="unused.bin")
    assert orphan.status_code == 201
    missing = copy.deepcopy(artifacts) + [{"artifact_id": "never-uploaded", "kind": "adapter", "checksum": digest(b"x"),
                                           "size_bytes": 1, "media_type": "application/octet-stream"}]
    response = call(api, "POST", root + "/result", training_result(job_id, lease_id, missing), token=item.runner)
    assert response.status_code == 409 and detail(response) == ["ARTIFACT_NOT_UPLOADED"]
    wrong = copy.deepcopy(artifacts)
    wrong[1]["checksum"] = digest(b"claimed")
    response = call(api, "POST", root + "/result", training_result(job_id, lease_id, wrong), token=item.runner)
    assert response.status_code == 409 and detail(response) == ["ARTIFACT_NOT_UPLOADED"]
    retyped = copy.deepcopy(artifacts)
    retyped[0]["media_type"] = "application/json"
    assert call(api, "POST", root + "/result", training_result(job_id, lease_id, retyped),
                token=item.runner).status_code == 409
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT status FROM jobs WHERE id=:id", id=job_id).scalar_one() == "running"
    response = call(api, "POST", root + "/result", training_result(job_id, lease_id, artifacts), token=item.runner)
    assert response.status_code == 200, response.text
    saved = call(api, "GET", root + "/result").json()
    assert not validate_payload("JobResult", saved)
    assert [(a["file_name"], a["stored"]) for a in saved["artifacts"]] == [
        ("adapter_config.json", True), ("adapters.safetensors", True)]
    # The lease is released: no more uploads.
    assert put(api, job_id, "late-1", b"late", token=item.runner, lease_id=lease_id, name="late.bin").status_code == 409

    weights = next(a for a in artifacts if a["size_bytes"] == len(WEIGHTS))
    path = f"/api/v1{root}/artifacts/{weights['artifact_id']}"
    download = api.client.get(path, headers={"Authorization": "Bearer alice"})
    assert download.status_code == 200 and download.content == WEIGHTS
    assert download.headers["X-Checksum"] == digest(WEIGHTS) == digest(download.content)
    assert download.headers["Content-Disposition"] == 'attachment; filename="adapters.safetensors"'
    assert download.headers["Content-Type"] == "application/octet-stream"
    assert download.headers["Cache-Control"] == "no-store"
    assert api.client.get(path, headers={"Authorization": "Bearer bob"}).status_code == 404
    assert api.client.get(path, headers={"Authorization": "Bearer " + item.runner}).status_code == 403
    # Uploaded but never referenced by the result: not downloadable.
    assert api.client.get(f"/api/v1{root}/artifacts/orphan-1", headers={"Authorization": "Bearer alice"}).status_code == 404
    assert api.client.get(f"/api/v1{root}/artifacts/absent", headers={"Authorization": "Bearer alice"}).status_code == 404
    # Stored bytes are re-hashed before every download.
    (folder / weights["artifact_id"]).write_bytes(WEIGHTS[:-1] + b"!")
    tampered = api.client.get(path, headers={"Authorization": "Bearer alice"})
    assert tampered.status_code == 409 and detail(tampered) == ["ARTIFACT_UNAVAILABLE"]


def test_metadata_only_kinds_and_failed_results_cannot_claim_unuploaded_adapters(api, leased):
    item, job_id, lease_id, _ = leased
    adapter = {"artifact_id": "claimed-1", "kind": "adapter", "checksum": digest(b"x"), "size_bytes": 1,
               "media_type": "application/octet-stream"}
    failed = {"job_id": job_id, "lease_id": lease_id, "sequence": 2, "status": "failed",
              "execution_validation": "NOT_TESTED", "failure_code": "ARTIFACT_UPLOAD_FAILED", "artifacts": [adapter]}
    response = call(api, "POST", f"/jobs/{job_id}/result", failed, token=item.runner)
    assert response.status_code == 409 and detail(response) == ["ARTIFACT_NOT_UPLOADED"]
    failed["artifacts"] = [adapter | {"kind": "metrics", "media_type": "application/json"}]
    assert call(api, "POST", f"/jobs/{job_id}/result", failed, token=item.runner).status_code == 200
    saved = call(api, "GET", f"/jobs/{job_id}/result").json()["artifacts"]
    assert [(a["kind"], a["file_name"], a["stored"]) for a in saved] == [("metrics", None, False)]


def test_database_rejects_adapter_rows_without_a_matching_upload(api, leased):
    item, job_id, lease_id, _ = leased
    with api.engine.begin() as connection:
        sql(connection, "UPDATE jobs SET status='failed',stopped_at=clock_timestamp() WHERE id=:id", id=job_id)
        sql(connection, """INSERT INTO job_results(job_id,status,execution_validation)
            VALUES (:id,'failed','NOT_TESTED')""", id=job_id)
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=lease_id)
    with pytest.raises(Exception, match="adapter artifact was not uploaded"):
        with api.engine.begin() as connection:
            sql(connection, """INSERT INTO artifacts(id,job_id,kind,checksum,size_bytes,media_type)
                VALUES ('direct-1',:job,'adapter',:checksum,1,'application/octet-stream')""",
                job=job_id, checksum=digest(b"x"))


def test_evidence_has_reproduction_pins_and_verifies(api, leased, tmp_path, monkeypatch, pinned):  # noqa: F811
    item, job_id, lease_id, _ = leased
    root = f"/jobs/{job_id}"
    pending = call(api, "POST", root + "/evidence-bundle", {}).json()
    assert pending["manifest"]["artifacts_absent_reason"] == "result_pending"
    assert not validate_payload("EvidenceBundle", pending)
    artifacts = upload_adapters(api, monkeypatch, tmp_path, job_id, lease_id, item.runner,
                                {"adapter_config.json": CONFIG, "adapters.safetensors": WEIGHTS})
    value = training_result(job_id, lease_id, artifacts)
    assert call(api, "POST", root + "/result", value, token=item.runner).status_code == 200
    bundle = call(api, "POST", root + "/evidence-bundle", {}).json()
    assert not validate_payload("EvidenceBundle", bundle)
    manifest = bundle["manifest"]
    assert bundle["schema_version"] == "evidence-bundle-v3" and evidence_bundle.verify(bundle)
    job = call(api, "GET", root).json()
    configuration = job["configuration"]
    with api.engine.connect() as connection:
        lease_runtime = sql(connection, "SELECT runtime FROM leases WHERE id=:id", id=lease_id).scalar_one()
        model = sql(connection, "SELECT checksum,format FROM model_revisions WHERE model_id=:id AND revision=:rev",
                    id=configuration["model_id"], rev=configuration["model_revision"]).one()
    assert manifest["job"] == {"id": job_id, "status": "succeeded", "workload": "lora", "backend": "mlx",
                                    "backend_version": configuration["backend_version"],
                                    "quantization": configuration["quantization"],
                                    "context_length": configuration["context_length"], "batch_size": 2}
    assert manifest["model"]["id"] == configuration["model_id"]
    assert (manifest["model"]["revision"], manifest["model"]["checksum"], manifest["model"]["format"]) == (
        configuration["model_revision"], model.checksum, model.format)
    assert {key: manifest["runtime"][key] for key in ("profile_id", "version", "checksum", "backend")} == {
        key: lease_runtime[key] for key in ("profile_id", "version", "checksum", "backend")}
    assert manifest["training"] == configuration["training"]
    snapshot = job["dataset"]
    assert manifest["dataset"]["id"] == pinned["dataset_id"] and manifest["dataset"]["revision"] == pinned["revision"]
    assert manifest["dataset"]["checksum"] == snapshot["checksum"] and manifest["dataset"]["license"] == "CC0-1.0"
    with api.engine.connect() as connection:
        pinned_manifest = sql(connection, "SELECT dataset_manifest FROM jobs WHERE id=:id", id=job_id).scalar_one()
    assert manifest["dataset"]["manifest_checksum"] == pinned_manifest["manifest_checksum"]
    assert manifest["training_metrics"] == {k: v for k, v in value["training_metrics"].items() if k != "eval_results"}
    assert manifest["performance"] is None
    assert sorted(manifest["artifacts"], key=lambda a: a["file_name"]) == [
        {"kind": "adapter", "file_name": "adapter_config.json", "checksum": digest(CONFIG), "size_bytes": len(CONFIG), "stored": True},
        {"kind": "adapter", "file_name": "adapters.safetensors", "checksum": digest(WEIGHTS), "size_bytes": len(WEIGHTS), "stored": True}]
    args = manifest["reproduce"]["cli"]["args"]
    assert args[:3] == ["run", "--host-id", "<HOST_ID>"] and args[-1] == "--yes"
    pairs = dict(zip(args[3:-1:2], args[4:-1:2]))
    assert pairs == {"--workload": "lora", "--model": configuration["model_id"], "--priority": "memory",
                     "--min-context": str(configuration["context_length"]), "--backend": "mlx",
                     "--dataset": pinned["dataset_id"]}
    assert any(step["path"].endswith("/artifacts/{artifact_id}") for step in manifest["reproduce"]["api_steps"])
    text = json.dumps(bundle)
    for private in (lease_id, item.host, item.runner, "example.com", *(a["artifact_id"] for a in artifacts), "Answer"):
        assert private not in text
    # The documented CLI verifier accepts the exported bundle and rejects any edit.
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    verified = subprocess.run([sys.executable, "-m", "evidence_bundle", str(path)], cwd=ROOT,
                              capture_output=True, text=True)
    assert verified.returncode == 0, verified.stderr
    manifest["training"]["iters"] += 1
    path.write_text(json.dumps(bundle), encoding="utf-8")
    assert subprocess.run([sys.executable, "-m", "evidence_bundle", str(path)], cwd=ROOT,
                          capture_output=True).returncode != 0
