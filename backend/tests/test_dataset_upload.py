"""Owner chat JSONL uploads: validation, deterministic split, privacy, atomic storage, pinned serving,
the borrowed MLX recipe and keyword-less results on PostgreSQL.

Hardware/evidence/runner results are synthetic inputs; these tests never run a model.
"""
import hashlib
import json
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

import catalog
import datasets as ds
import models
import recommendation_adapter
import recommendations_api
import test_cuda_training_database
import test_datasets
import test_gpu_dispatch_database
from test_artifact_store_database import upload_adapters
from test_database import sql
from test_job_control_database import backend, db  # noqa: F401
from test_job_dispatch_database import call, claim, job_create

pytestmark = pytest.mark.database
api = test_gpu_dispatch_database.api
pinned = test_datasets.pinned
DATA_FILES = ["eval_prompts.json", "test.jsonl", "train.jsonl", "valid.jsonl"]


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    root = tmp_path / "uploads"
    monkeypatch.setenv("DATASET_UPLOAD_DIR", str(root))
    return root


def rows(count, start=0):
    return "".join(json.dumps({"messages": [{"role": "user", "content": f"질문 {index}"},
                                            {"role": "assistant", "content": f"답변 {index}"}]},
                              ensure_ascii=False) + "\n" for index in range(start, start + count))


def upload(api, content, name="notes", **kwargs):
    return call(api, "POST", "/datasets/upload", {"name": name, "content": content}, **kwargs)


def uploaded(api, content=None, name="notes"):
    response = upload(api, content or rows(10), name)
    assert response.status_code == 201, response.text
    dataset = response.json()["dataset"]
    assert dataset.pop("active") is True
    return dataset


def revisions(api):
    with api.engine.connect() as connection:
        return sql(connection, "SELECT count(*) FROM dataset_revisions").scalar_one()


def recommend(api, item, dataset, workload):
    with api.engine.connect() as connection:
        report_id = sql(connection, """SELECT id FROM capability_reports WHERE host_id=:host
            ORDER BY received_at DESC,id DESC LIMIT 1""", host=item.host).scalar_one()
    response = call(api, "POST", "/recommendations", {
        "host_id": item.host, "report_id": report_id, "workload": workload, "priority": "memory",
        "min_context_tokens": 512, "dataset": dataset})
    assert response.status_code == 201, response.text
    return response.json()


def keywordless(workload):
    return test_datasets.metrics(workload) | {
        "keyword_hits_after": 0, "eval_items": 2, "evaluation_scope": "validation_prompt_responses",
        "eval_results": [{"prompt": f"질문 {index}", "expected_keywords": [], "before": "모름", "after": f"답변 {index}"}
                         for index in (8, 9)]}


@pytest.mark.parametrize("count,held", [(8, 2), (19, 2), (29, 2), (30, 3), (640, 64), (1000, 64)])
def test_split_is_a_deterministic_function_of_owner_name_and_rows(count, held):
    manifest, files = ds.build_upload("alice", "notes", rows(count))
    assert manifest["rows"] == {"train": count - held, "valid": held, "test": held}
    assert manifest["eval"]["items"] == min(8, held)
    assert files["train.jsonl"] + files["valid.jsonl"] == rows(count).replace(", ", ",").replace(": ", ":").encode()
    assert files["test.jsonl"] == files["valid.jsonl"]
    assert ds.build_upload("alice", " notes\n", "\ufeff" + rows(count).replace("\n", "\r\n\r\n")) == (manifest, files)
    assert ds.upload_identity(manifest) == (manifest["dataset_id"], manifest["revision"])
    others = [ds.build_upload("bob", "notes", rows(count)), ds.build_upload("alice", "other", rows(count)),
              ds.build_upload("alice", "notes", rows(count, 1))]
    assert len({manifest["revision"], *(other[0]["revision"] for other in others)}) == 4


def test_rows_that_break_lines_or_cannot_be_evaluated_are_handled():
    separators = "앞\u2028중간\u2029뒤\x85끝"
    line = json.dumps({"messages": [{"role": "user", "content": separators},
                                    {"role": "assistant", "content": "답"}]}, ensure_ascii=False) + "\n"
    manifest, files = ds.build_upload("alice", "notes", rows(8) + line * 2)
    ds.validate_rows(files["valid.jsonl"], "jsonl-chat-v1")
    assert [json.loads(row)["messages"][0]["content"] for row in files["valid.jsonl"].decode().splitlines()] == [separators] * 2
    assert json.loads(files["eval_prompts.json"]) == [{"prompt": separators, "expect": []}] * 2
    long = json.dumps({"messages": [{"role": "user", "content": "가" * 4097}, {"role": "assistant", "content": "답"}]})
    assert ds.build_upload("alice", "notes", rows(8) + long + "\n" + rows(1))[0]["eval"]["items"] == 1
    with pytest.raises(HTTPException) as refused:
        ds.build_upload("alice", "notes", rows(8) + (long + "\n") * 2)
    assert refused.value.status_code == 422 and refused.value.detail.startswith("None of the last 2 rows")
    with pytest.raises(HTTPException) as refused:
        ds.build_upload("alice", "notes", rows(8) + '{"messages":[{"role":"user","content":"\\ud800"},'
                                                    '{"role":"assistant","content":"x"}]}\n')
    assert refused.value.status_code == 422 and refused.value.detail.startswith("Line 9 is not a chat row")


def test_upload_pins_the_split_and_is_idempotent_and_private(api, uploads):
    content = rows(10)
    response = upload(api, content, "  My  Support Notes ", key="upload-key-000000001")
    assert response.status_code == 201, response.text
    body = response.json()
    dataset = body["dataset"]
    assert set(body) == {"dataset", "rows", "eval_items"}
    assert body["rows"] == {"train": 8, "valid": 2, "test": 2} and body["eval_items"] == 2
    assert dataset == {
        "dataset_id": "own-my-support-notes-" + dataset["revision"][:8], "revision": dataset["revision"],
        "format": "jsonl-chat-v1", "checksum": dataset["checksum"], "license": "LicenseRef-owner-upload",
        "source": "https://compass.invalid/owner-upload/" + dataset["dataset_id"], "split": "train", "active": True}
    folder = uploads / dataset["dataset_id"] / dataset["revision"]
    assert sorted(path.name for path in folder.iterdir()) == [*DATA_FILES[:1], "manifest.json", *DATA_FILES[1:]]
    lines = [json.loads(line) for line in content.splitlines()]
    assert [json.loads(line) for line in (folder / "train.jsonl").read_text().splitlines()] == lines[:8]
    assert [json.loads(line) for line in (folder / "valid.jsonl").read_text().splitlines()] == lines[8:]
    assert (folder / "test.jsonl").read_bytes() == (folder / "valid.jsonl").read_bytes()
    assert json.loads((folder / "eval_prompts.json").read_text()) == [
        {"prompt": "질문 8", "expect": []}, {"prompt": "질문 9", "expect": []}]
    assert dataset["checksum"] == ds.digest((folder / "train.jsonl").read_bytes())
    manifest = json.loads((folder / "manifest.json").read_text())
    assert (manifest["schema_version"], manifest["name"], manifest["owner"]) == (
        "compass-dataset-v1", "My Support Notes", "alice")
    derived = {key: value for key, value in manifest.items() if key not in ("revision", "dataset_id", "source")}
    assert dataset["revision"] == hashlib.sha256(json.dumps(
        derived, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:40]
    snapshot = ds.dataset_manifest({key: value for key, value in dataset.items() if key != "active"})
    assert snapshot["manifest_checksum"] == ds.digest((folder / "manifest.json").read_bytes())
    assert [entry["path"] for entry in snapshot["files"]] == DATA_FILES

    count = revisions(api)
    assert upload(api, content, "My Support Notes").json() == body
    assert upload(api, content, "  My  Support Notes ", key="upload-key-000000001").json() == body
    assert revisions(api) == count
    path = f"/datasets/{dataset['dataset_id']}/revisions/{dataset['revision']}"
    assert dataset in call(api, "GET", "/datasets").json()
    assert call(api, "GET", path).json() == dataset
    assert all(not item["dataset_id"].startswith("own-") for item in call(api, "GET", "/datasets", token="bob").json())
    assert call(api, "GET", path, token="bob").status_code == 404
    assert call(api, "POST", path + "/deactivate", {}, token="bob").status_code == 404
    other = upload(api, content, "My Support Notes", token="bob")
    assert other.status_code == 201 and other.json()["dataset"]["dataset_id"] != dataset["dataset_id"]
    dataset.pop("active")
    with api.engine.connect() as connection:
        with pytest.raises(HTTPException) as hidden:
            recommendations_api.check_dataset(connection, {"dataset": dataset}, catalog.Principal("bob"))
        assert hidden.value.status_code == 404
        assert ds.is_owner_upload(connection, "alice", dataset) and not ds.is_owner_upload(connection, "bob", dataset)
        assert sql(connection, "SELECT source FROM licenses WHERE id='LicenseRef-owner-upload'").scalar_one() == (
            "https://compass.invalid/owner-upload")

    assert call(api, "POST", path + "/deactivate", {}).json()["active"] is False
    again = upload(api, content, "My Support Notes")
    assert again.status_code == 409 and "deactivated" in again.json()["message"]


@pytest.mark.parametrize("name,content,message", [
    ("notes", rows(2) + "{not json}\n" + rows(8), "Line 3 is not valid JSON"),
    ("notes", rows(1) + '{"text":"plain text row"}\n' + rows(8), "Line 2 is not a chat row"),
    ("notes", rows(9) + '{"messages":[{"role":"user","content":"unanswered"}]}\n', "Line 10 is not a chat row"),
    ("notes", rows(7) + "\n\n", "At least 8 chat rows are required"),
    (" \t ", rows(10), "Dataset name must be 1 to 64 printable characters"),
    ("x" * 65, rows(10), "Dataset name must be 1 to 64 printable characters"),
])
def test_invalid_uploads_are_refused_with_the_reason_and_store_nothing(api, uploads, name, content, message):
    count = revisions(api)
    response = upload(api, content, name)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "INVALID_REQUEST" and response.json()["message"].startswith(message)
    assert not uploads.exists() and revisions(api) == count


def test_file_over_the_runner_limit_and_oversize_bodies_are_refused(api, uploads):
    def post(value):
        raw = json.dumps(value, ensure_ascii=False).encode()
        return len(raw), api.client.post("/api/v1/datasets/upload", content=raw, headers={
            "Authorization": "Bearer alice", "Idempotency-Key": uuid4().hex, "Content-Type": "application/json"})

    # Line separators are three bytes in the request and six once escaped in the stored row.
    heavy = "".join(json.dumps({"messages": [{"role": "user", "content": f"q{index}"},
                                             {"role": "assistant", "content": "답" + "\u2028" * 22000}]},
                               ensure_ascii=False) + "\n" for index in range(10))
    size, response = post({"name": "heavy", "content": heavy})
    assert size <= 1024 * 1024 and response.status_code == 422, response.text
    assert response.json()["message"].startswith("train.jsonl would be 105")
    assert "at most 1048576 bytes per dataset file" in response.json()["message"]
    size, response = post({"name": "big", "content": rows(8) + " " * 1024 * 1024})
    assert size > 1024 * 1024 and response.status_code == 400
    assert not uploads.exists()
    assert call(api, "POST", "/datasets/upload", {"name": "notes"}).status_code == 400
    assert call(api, "POST", "/datasets/upload", {"name": "notes", "content": rows(10), "license": "CC0-1.0"}).status_code == 400


def test_storage_is_required_and_a_failed_registration_or_rename_publishes_nothing(api, uploads, monkeypatch):
    count = revisions(api)
    monkeypatch.delenv("DATASET_UPLOAD_DIR")
    assert upload(api, rows(10)).status_code == 503
    monkeypatch.setenv("DATASET_UPLOAD_DIR", str(uploads))

    def refuse(*arguments, **options):
        raise HTTPException(409, "Immutable catalog metadata differs")

    with monkeypatch.context() as patch:
        patch.setattr(catalog, "register", refuse)
        assert upload(api, rows(10)).status_code == 409
    assert not uploads.exists()

    def full(source, target):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(ds.os, "rename", full)
        response = upload(api, rows(10))
    assert response.status_code == 503 and response.json()["message"] == "Dataset upload storage is unavailable"
    assert not list(uploads.glob("*/*")) and not list(uploads.glob(".staging-*")) and revisions(api) == count
    dataset = uploaded(api)
    assert revisions(api) == count + 1 and len(list(uploads.glob("*/*/manifest.json"))) == 1

    # A complete directory left by a commit that failed after the rename is adopted, a different one is not.
    manifest, files = ds.build_upload("alice", "notes", rows(10, 100))
    ds.publish(manifest, files)
    assert uploaded(api, rows(10, 100))["revision"] == manifest["revision"]
    (uploads / dataset["dataset_id"] / dataset["revision"] / "valid.jsonl").write_bytes(b"changed\n")
    with pytest.raises(ValueError):
        ds.dataset_manifest(dataset)
    with api.engine.connect() as connection:
        assert not ds.is_owner_upload(connection, "alice", dataset)


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_upload_runs_the_sample_measured_mlx_recipe_and_reports_keywordless_results(
        api, pinned, uploads, tmp_path, monkeypatch, workload):
    item, sample, measured = test_datasets.prepare(api, pinned, workload)
    [reference] = measured["candidates"]
    assert reference["evidence"] == {"memory": "measured", "memory_basis": "measured", "speed": None, "quality": None}
    assert not measured["notices"]
    assert upload(api, rows(10), token=item.runner).status_code == 403
    dataset = uploaded(api)
    recommendation = recommend(api, item, dataset, workload)
    assert recommendation["status"] == "ready", recommendation
    [candidate] = recommendation["candidates"]
    assert candidate["evidence"] == {"memory": "estimated", "memory_basis": "borrowed", "speed": None, "quality": None}
    assert candidate["runtime"] == reference["runtime"] and candidate["runtime"]["backend"] == "mlx"
    assert candidate["configuration"] == reference["configuration"] | {
        "training": reference["configuration"]["training"] | {"dataset_revision": dataset["revision"]}}
    assert candidate["estimated_memory_bytes"] == reference["estimated_memory_bytes"]
    assert recommendation_adapter.BORROWED_TRAINING_REASON in candidate["reasons"]
    assert not any("다른 장비 계열" in reason for reason in candidate["reasons"])
    assert len(recommendation["notices"]) == 1 and "예제 데이터셋" in recommendation["notices"][0]
    with api.engine.connect() as connection:
        snapshot = sql(connection, "SELECT decision_snapshot FROM recommendations WHERE id=:id",
                       id=recommendation["recommendation_id"]).scalar_one()
    [target] = [entry for entry in snapshot["engine_decision"]["rec08"]["targets"] if entry["backend"] == "mlx"]
    assert target["training_dataset_evidence"] == {
        "basis": "borrowed", "measured_dataset_revision": sample["revision"],
        "executed_dataset_revision": dataset["revision"]}
    assert target["request"]["dataset_revision"] == dataset["revision"]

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
    assert call(api, "POST", "/jobs", value | {"dataset": sample}).status_code == 409
    job = call(api, "POST", "/jobs", value)
    assert job.status_code == 202, job.text
    job = job.json()
    leased = claim(api, item.runner)
    assert leased.status_code == 200, leased.text
    lease = leased.json()
    models.Lease.model_validate(lease)
    assert lease["job"]["job_id"] == job["job_id"] and lease["job"]["dataset"] == dataset
    assert lease["job"]["configuration"]["training"]["dataset_revision"] == dataset["revision"]
    assert lease["dataset_manifest"] == ds.dataset_manifest(dataset)
    pins = {entry["path"]: entry for entry in lease["dataset_manifest"]["files"]}
    assert sorted(pins) == DATA_FILES and lease["dataset_manifest"]["manifest_size_bytes"] <= 65536

    folder = uploads / dataset["dataset_id"] / dataset["revision"]
    path = f"/jobs/{job['job_id']}"
    lease_ref = {"lease_id": lease["lease_id"]}
    for name in (*DATA_FILES, "manifest.json"):
        response = call(api, "GET", f"{path}/dataset/files/{name}", params=lease_ref, token=item.runner)
        assert response.status_code == 200, response.text
        assert response.content == (folder / name).read_bytes()
        assert response.headers["X-Checksum"] == ds.digest(response.content) == (
            pins[name]["checksum"] if name in pins else lease["dataset_manifest"]["manifest_checksum"])
    assert call(api, "GET", path + "/dataset/files/train.jsonl", params=lease_ref).status_code == 403
    assert call(api, "GET", path + "/dataset/files/train.jsonl", params=lease_ref, token=item.other).status_code == 403
    api.identities["foreign"] = catalog.Principal("bob", "worker", runner_id="runner2", host_id="host2")
    assert call(api, "GET", path + "/dataset/files/train.jsonl", params=lease_ref, token="foreign").status_code == 404
    renewed = call(api, "POST", path + "/lease", lease_ref, token=item.runner)
    assert renewed.json()["dataset_manifest"] == lease["dataset_manifest"]

    assert call(api, "POST", path + "/events", lease_ref | {
        "sequence": 1, "status": "running", "progress": 5, "message": None}, token=item.runner).status_code == 200
    artifacts = upload_adapters(api, monkeypatch, tmp_path, job["job_id"], lease["lease_id"], item.runner,
                                {"adapter_config.json": b"{}\n", "adapters.safetensors": b"weights"})
    result = lease_ref | {"job_id": job["job_id"], "sequence": 2, "status": "succeeded",
                          "execution_validation": "PASSED", "failure_code": None, "artifacts": artifacts}
    metrics = keywordless(workload)
    keyed = [row | {"expected_keywords": ["답변"]} for row in metrics["eval_results"]]
    for invalid in ({"keyword_hits_after": 1}, {"evaluation_scope": "training_facts_memorization"},
                    {"eval_results": keyed}, {"eval_results": [keyed[0], metrics["eval_results"][1]]}):
        assert call(api, "POST", path + "/result", result | {"training_metrics": metrics | invalid},
                    token=item.runner).status_code == 400
    accepted = call(api, "POST", path + "/result", result | {"training_metrics": metrics}, token=item.runner)
    assert accepted.status_code == 200, accepted.text
    assert call(api, "GET", path + "/result").json()["training_metrics"] == metrics
    bundle = call(api, "POST", path + "/evidence-bundle", {})
    assert bundle.status_code == 200, bundle.text
    exported = bundle.json()["manifest"]
    assert exported["dataset"] == {
        "id": dataset["dataset_id"], "revision": dataset["revision"], "format": "jsonl-chat-v1",
        "checksum": dataset["checksum"], "license": None,
        "manifest_checksum": lease["dataset_manifest"]["manifest_checksum"]}
    assert exported["training_metrics"] == {k: v for k, v in metrics.items() if k != "eval_results"}
    serialized = json.dumps(bundle.json(), ensure_ascii=False)
    for row in metrics["eval_results"]:
        for field in ("prompt", "before", "after"):
            assert row[field] not in serialized
    (folder / "valid.jsonl").write_bytes(b"changed\n")
    assert recommend(api, item, dataset, workload)["status"] == "no_candidates"


def test_mixed_keywords_keep_the_memorization_scope_and_count_only_keyed_prompts():
    metrics = keywordless("qlora")
    mixed = [metrics["eval_results"][0] | {"expected_keywords": ["답변"]}, metrics["eval_results"][1]]
    value = metrics | {"eval_results": mixed, "evaluation_scope": "training_facts_memorization", "keyword_hits_after": 1}
    assert models.TrainingMetrics.model_validate(value).model_dump() == value
    for invalid in ({"keyword_hits_after": 2}, {"evaluation_scope": "validation_prompt_responses"}):
        with pytest.raises(ValueError):
            models.TrainingMetrics.model_validate(value | invalid)
    models.TrainingMetrics.model_validate(test_datasets.metrics())
    with pytest.raises(ValueError):
        models.TrainingMetrics.model_validate(test_datasets.metrics() | {"eval_results": [
            test_datasets.metrics()["eval_results"][0] | {"expected_keywords": []}]})


def test_cuda_measurements_are_never_borrowed_for_an_upload(api, pinned, uploads):
    item, sample, measured = test_cuda_training_database.prepare(api, pinned)
    assert measured["status"] == "ready" and measured["candidates"][0]["configuration"]["backend"] == "pytorch"
    dataset = uploaded(api)
    with api.engine.connect() as connection:
        value = {"workload": "qlora", "dataset": dataset}
        assert recommendations_api.recipe_dataset_revision(connection, catalog.Principal("alice"), value) == sample["revision"]
        assert recommendations_api.recipe_dataset_revision(connection, catalog.Principal("alice"), value | {
            "dataset": sample}) is None
    recommendation = recommend(api, item, dataset, "qlora")
    assert recommendation["status"] == "no_candidates" and not recommendation["candidates"]
    assert {entry["reason"] for entry in recommendation["exclusions"]} == {"training_not_measured"}
    assert not recommendation["notices"]
