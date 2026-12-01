"""Chat with a trained adapter on real PostgreSQL: admission, the lease grant and the runner-only download.

The training job, its adapter bytes and the hardware report are synthetic; no model runs here.
"""
import copy
import hashlib

import pytest
from pydantic import ValidationError
from starlette.exceptions import HTTPException

import gpu_reports
import job_control
import models
from catalog import register
from catalog_seed import load_demo_models
from test_artifact_store_database import upload_adapters
from test_database import sql
from test_datasets import create_training, metrics, pinned  # noqa: F401
from test_gpu_dispatch_database import api as dispatch_api, recommend, store_report
from test_host_performance_database import line, observed, run
from test_job_control_database import backend, db, fixture  # noqa: F401
from test_job_dispatch_database import call, claim, detail, job_create
from test_mlx_dispatch_database import write_options

pytestmark = pytest.mark.database
api = dispatch_api
CHAT = {"prompt": "Synthetic first question", "max_tokens": 16, "mode": "chat", "idle_timeout_seconds": 120}
FILES = {"adapter_config.json": b'{"lora_parameters": {"rank": 8}}', "adapters.safetensors": bytes(range(256)) * 7}
UNAVAILABLE = "Adapter job is not a finished MLX training job on this host"
SNAPSHOT = "Adapter was trained on a different model snapshot"
NOT_STORED = "Adapter files are not stored on the server"


def digest(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def grant(job_id, files=FILES):
    return {"job_id": job_id, "files": [{"name": name, "checksum": digest(content), "size_bytes": len(content)}
                                        for name, content in files.items()]}


@pytest.fixture
def training(api, pinned, tmp_path, monkeypatch):  # noqa: F811
    """A claimed, running MLX LoRA job: (item, training job id, its lease id)."""
    monkeypatch.setenv("ARTIFACT_DIR", str(tmp_path / "artifacts"))
    item, job, lease = create_training(api, pinned, "lora")
    assert call(api, "POST", f"/jobs/{job['job_id']}/events", {
        "lease_id": lease["lease_id"], "sequence": 1, "status": "running", "progress": 5,
        "message": None}, token=item.runner).status_code == 200
    item.trained_config = job["configuration"]
    return item, job["job_id"], lease["lease_id"]


def finish(api, tmp_path, monkeypatch, item, job_id, lease_id, files=FILES):
    """Upload ``files`` and report the training job succeeded with them."""
    artifacts = upload_adapters(api, monkeypatch, tmp_path, job_id, lease_id, item.runner, files)
    result = {"job_id": job_id, "lease_id": lease_id, "sequence": 2, "status": "succeeded",
              "execution_validation": "PASSED", "failure_code": None, "artifacts": artifacts,
              "training_metrics": metrics("lora") | {"adapter_bytes": sum(map(len, files.values()))}}
    assert call(api, "POST", f"/jobs/{job_id}/result", result, token=item.runner).status_code == 200
    return artifacts


def chat_request(api, item, record=None, **input_changes):
    """A consented MLX inference job request on ``item``'s host for ``record`` (default: the trained model)."""
    config = item.trained_config
    record = record or next(row for row in load_demo_models() if row["model_id"] == config["model_id"]
                            and row["revision"] == config["model_revision"])
    report = gpu_reports.apple()
    store_report(api, item, report)
    write_options(api, report, [(record["model_id"], record["revision"], record["checksum"], "mlx")])
    recommendation = recommend(api, item, report)
    [candidate] = recommendation["candidates"]
    plan = call(api, "POST", "/installation-plans/generate", {
        "host_id": item.host, "recommendation_id": recommendation["recommendation_id"],
        "candidate_id": candidate["candidate_id"]}).json()
    consent = call(api, "POST", f"/installation-plans/{plan['plan_id']}/consents", {
        "plan_version": plan["version"], "plan_digest": plan["digest"]}).json()
    assert plan["configuration"]["backend"] == "mlx"
    return job_create(item, plan_id=plan["plan_id"], consent_id=consent["consent_id"],
                      recommendation_id=recommendation["recommendation_id"], candidate_id=candidate["candidate_id"],
                      configuration=plan["configuration"], input=CHAT | input_changes)


def refused(response, message, status=409):
    assert response.status_code == status, response.text
    assert response.json()["message"] == message
    return detail(response)


def test_adapter_chat_is_admitted_leased_and_retried_with_the_same_pins(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    request = chat_request(api, item, adapter_job_id=trained)
    assert request["configuration"]["quantization"] == item.trained_config["quantization"] == "8bit"
    # A training job that has not succeeded yet grants nothing.
    assert refused(call(api, "POST", "/jobs", request), UNAVAILABLE) == ["ADAPTER_JOB_UNAVAILABLE"]
    finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    created = call(api, "POST", "/jobs", request)
    assert created.status_code == 202, created.text
    job = created.json()
    assert job["input"] == CHAT | {"adapter_job_id": trained}
    assert call(api, "GET", f"/jobs/{job['job_id']}").json()["input"]["adapter_job_id"] == trained
    lease = claim(api, item.runner).json()
    assert lease["job"]["job_id"] == job["job_id"] and lease["adapter"] == grant(trained)
    assert lease["runtime"]["backend"] == "mlx"
    models.Lease.model_validate(lease)
    renewal = {"lease_id": lease["lease_id"]}
    renewed = call(api, "POST", f"/jobs/{job['job_id']}/lease", renewal, token=item.runner)
    assert renewed.status_code == 200 and renewed.json()["adapter"] == lease["adapter"]
    # The lease model itself refuses a grant that is not exactly the one the input names.
    for change in (lambda value: value.pop("adapter"),
                   lambda value: value["adapter"].update(job_id="job_other"),
                   lambda value: value["adapter"]["files"].reverse(),
                   lambda value: value["adapter"]["files"][0].update(size_bytes=512 * 2**20 + 1),
                   lambda value: value["job"]["input"].pop("adapter_job_id")):
        changed = copy.deepcopy(lease)
        change(changed)
        with pytest.raises(ValidationError):
            models.Lease.model_validate(changed)
    # Cancel does not end the lease or change the grant; the confirmed stop makes the job retryable.
    assert call(api, "POST", f"/jobs/{job['job_id']}/cancel", {}).status_code == 202
    assert call(api, "POST", f"/jobs/{job['job_id']}/lease", renewal, token=item.runner).json()["adapter"] == grant(trained)
    stopped = renewal | {"job_id": job["job_id"], "sequence": 1, "status": "cancelled",
                         "execution_validation": "NOT_TESTED", "failure_code": None, "artifacts": []}
    assert call(api, "POST", f"/jobs/{job['job_id']}/result", stopped, token=item.runner).status_code == 200
    retry = call(api, "POST", f"/jobs/{job['job_id']}/retry", {"consent_id": request["consent_id"]})
    assert retry.status_code == 202, retry.text
    assert retry.json()["input"] == job["input"] and retry.json()["retry_of_job_id"] == job["job_id"]
    again = claim(api, item.runner).json()
    assert again["job"]["job_id"] == retry.json()["job_id"] and again["adapter"] == lease["adapter"]


def test_base_candidate_does_not_report_adapter_chat_speed(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    base = chat_request(api, item)
    adapted = base | {"input": base["input"] | {"adapter_job_id": trained}}
    recommendation = base["recommendation_id"]
    adapter_speed = line("mlx", generation="55.25")

    run(api, item, request=adapted, message=adapter_speed)
    assert observed(api, recommendation) is None
    base_job = run(api, item, request=base, message=line("mlx", generation="31.50"))
    run(api, item, request=adapted, message=adapter_speed, status="cancelled")
    measurement = observed(api, recommendation)
    assert (measurement["job_id"], measurement["generation_tokens_per_second"]) == (base_job, 31.5)


def test_jobs_without_an_adapter_keep_their_wire_shape(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    created = call(api, "POST", "/jobs", chat_request(api, item))
    assert created.status_code == 202 and created.json()["input"] == CHAT
    lease = claim(api, item.runner).json()
    assert lease["job"]["job_id"] == created.json()["job_id"] and "adapter" not in lease
    assert "adapter_job_id" not in lease["job"]["input"]
    path = f"/jobs/{created.json()['job_id']}/adapter/files/adapter_config.json"
    response = call(api, "GET", path, params={"lease_id": lease["lease_id"]}, token=item.runner)
    refused(response, "Job does not load an adapter")
    assert models.JobInput.model_validate(CHAT | {"adapter_job_id": None}).model_dump() == CHAT
    with pytest.raises(ValidationError):
        models.Lease.model_validate(lease | {"adapter": grant(trained)})


def test_adapter_reference_is_only_valid_for_an_mlx_chat(api, training):
    item, trained, _ = training
    message = "adapter_job_id requires a chat job on the mlx backend"
    # The fixture plan is llama.cpp: refused before any reference is looked up.
    llama = call(api, "POST", "/jobs", job_create(item, input=CHAT | {"adapter_job_id": trained}))
    assert refused(llama, message, 422) == ["INVALID_VALUE"] and llama.json()["code"] == "INVALID_REQUEST"
    single = chat_request(api, item, adapter_job_id=trained)
    single["input"] = {"prompt": "Synthetic prompt", "max_tokens": 16, "adapter_job_id": trained}
    assert refused(call(api, "POST", "/jobs", single), message, 422) == ["INVALID_VALUE"]
    single["input"] = CHAT | {"adapter_job_id": "../" + trained}
    assert call(api, "POST", "/jobs", single).status_code == 400
    with api.engine.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM jobs WHERE host_id=:host AND input ? 'adapter_job_id'",
                   host=item.host).scalar_one() == 0


def test_adapter_job_must_be_the_owners_finished_mlx_training_on_this_host(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    request = chat_request(api, item, adapter_job_id="job_absent")
    assert refused(call(api, "POST", "/jobs", request), UNAVAILABLE) == ["ADAPTER_JOB_UNAVAILABLE"]
    # The fixture's own job on this host is a cancelled llama.cpp inference job.
    request["input"] = CHAT | {"adapter_job_id": item.job}
    refused(call(api, "POST", "/jobs", request), UNAVAILABLE)
    other = fixture(api)
    with api.engine.connect() as connection:
        arguments = (item.trained_config, {"adapter_job_id": trained})
        assert job_control.stored_adapter(connection, "alice", item.host, *arguments)[0] == trained
        for owner, host in (("bob", item.host), ("alice", other.host)):
            with pytest.raises(HTTPException) as caught:
                job_control.stored_adapter(connection, owner, host, *arguments)
            assert (caught.value.status_code, caught.value.detail["message"]) == (409, UNAVAILABLE)
        for key, value in (("model_id", "other-model"), ("model_revision", "0" * 40), ("quantization", "4bit")):
            with pytest.raises(HTTPException) as caught:
                job_control.stored_adapter(connection, "alice", item.host, item.trained_config | {key: value},
                                           arguments[1])
            assert (caught.value.status_code, caught.value.detail["message"]) == (409, SNAPSHOT)
        assert sql(connection, "SELECT count(*) FROM jobs WHERE host_id=:host AND input ? 'adapter_job_id'",
                   host=item.host).scalar_one() == 0


def test_adapter_trained_on_another_model_snapshot_is_refused(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    record = next(row for row in load_demo_models() if row["format"] == "mlx" and row["quantization"] == "4bit")
    with api.engine.begin() as connection:
        register(connection, "models", record)
    request = chat_request(api, item, record, adapter_job_id=trained)
    assert request["configuration"]["model_id"] != item.trained_config["model_id"]
    assert refused(call(api, "POST", "/jobs", request), SNAPSHOT) == ["ADAPTER_MODEL_MISMATCH"]


@pytest.mark.parametrize("files", [
    {"adapter_config.json": FILES["adapter_config.json"], "adapter_model.safetensors": FILES["adapters.safetensors"]},
    {"adapters.safetensors": FILES["adapters.safetensors"]},
])
def test_adapter_without_both_stored_mlx_files_is_refused(api, training, tmp_path, monkeypatch, files):
    item, trained, training_lease = training
    finish(api, tmp_path, monkeypatch, item, trained, training_lease, files)
    request = chat_request(api, item, adapter_job_id=trained)
    assert refused(call(api, "POST", "/jobs", request), NOT_STORED) == ["ADAPTER_NOT_STORED"]


def test_adapter_download_is_bound_to_the_chat_jobs_live_lease(api, training, tmp_path, monkeypatch):
    item, trained, training_lease = training
    # A training job never downloads an adapter, even under its own live lease.
    own = call(api, "GET", f"/jobs/{trained}/adapter/files/adapter_config.json",
               params={"lease_id": training_lease}, token=item.runner)
    refused(own, "Job does not load an adapter")
    artifacts = finish(api, tmp_path, monkeypatch, item, trained, training_lease)
    job = call(api, "POST", "/jobs", chat_request(api, item, adapter_job_id=trained)).json()["job_id"]
    lease = claim(api, item.runner).json()
    params = {"lease_id": lease["lease_id"]}
    path = f"/jobs/{job}/adapter/files/"
    for name, content in FILES.items():
        response = call(api, "GET", path + name, params=params, token=item.runner)
        assert response.status_code == 200, response.text
        assert response.content == content and response.headers["X-Checksum"] == digest(content)
        assert response.headers["Content-Length"] == str(len(content))
        assert response.headers["Content-Type"] == "application/octet-stream"
    assert call(api, "GET", path + "adapters.safetensors", params=params).status_code == 403
    assert call(api, "GET", path + "adapters.safetensors", params=params, token=item.other).status_code == 403
    assert call(api, "GET", path + "adapters.safetensors", token=item.runner).status_code == 400
    assert call(api, "GET", path + "adapters.safetensors", params={"lease_id": "lease_absent"},
                token=item.runner).status_code == 409
    # The finished training job's released lease opens nothing, on either job.
    for job_id in (job, trained):
        assert call(api, "GET", f"/jobs/{job_id}/adapter/files/adapters.safetensors",
                    params={"lease_id": training_lease}, token=item.runner).status_code == 409
    api.identities["foreign"] = api.identities[item.runner].__class__("bob", "worker", runner_id="runner2",
                                                                      host_id="host2")
    assert call(api, "GET", path + "adapters.safetensors", params=params, token="foreign").status_code == 404
    for name in ("manifest.json", "adapter_model.safetensors", artifacts[0]["artifact_id"]):
        refused(call(api, "GET", path + name, params=params, token=item.runner), "Adapter file not found", 404)
    # The owner download endpoint keeps its role: a runner never reads through it.
    assert call(api, "GET", f"/jobs/{trained}/artifacts/{artifacts[0]['artifact_id']}",
                token=item.runner).status_code == 403
    # Stored bytes are re-hashed before every download.
    stored = tmp_path / "artifacts" / trained / artifacts[1]["artifact_id"]
    stored.write_bytes(FILES["adapters.safetensors"][:-1] + b"x")
    changed = call(api, "GET", path + "adapters.safetensors", params=params, token=item.runner)
    assert refused(changed, "Stored artifact has changed") == ["ARTIFACT_UNAVAILABLE"]
    stored.unlink()
    missing = call(api, "GET", path + "adapters.safetensors", params=params, token=item.runner)
    assert refused(missing, "Stored artifact is unavailable") == ["ARTIFACT_UNAVAILABLE"]
    assert call(api, "GET", path + "adapter_config.json", params=params, token=item.runner).status_code == 200
    # A cancel request or a released lease ends downloads.
    assert call(api, "POST", f"/jobs/{job}/cancel", {}).status_code == 202
    refused(call(api, "GET", path + "adapter_config.json", params=params, token=item.runner),
            "Job does not accept adapter downloads")
    with api.engine.begin() as connection:
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=lease["lease_id"])
    refused(call(api, "GET", path + "adapter_config.json", params=params, token=item.runner),
            "Lease is released or expired")
