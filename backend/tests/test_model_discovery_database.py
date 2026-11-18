"""HF discovery API (HF_PLAN C7) over HTTP on real PostgreSQL, with the offline Hugging Face fixture."""
import json
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx2
import pytest
from sqlalchemy.exc import IntegrityError

from app import app
import capabilities
import catalog
from catalog_seed import provision_demo_models
from contract import ROOT
from hf_fixtures import FakeHub, gguf, serving
import gpu_reports
import job_control
import model_manifests
import models as m
import recommendation_adapter
import recommendations_api
import test_database
from test_database import sql
from test_model_discovery import artifact_hub, gguf_hub, mlx_hub, split_artifacts

pytestmark = pytest.mark.database
db = test_database.db
WRITER = catalog.Principal("alice", permissions=frozenset({"catalog:write"}))
EIGHT = "hf-qwen-qwen3-8b-gguf-qwen3-8b-q4-k-m"
FOUR = "hf-qwen-qwen3-4b-gguf-qwen3-4b-q4-k-m"
SMALL = "hf-unsloth-qwen3-0-6b-gguf-qwen3-0-6b-q8-0"


@pytest.fixture
def http(db, monkeypatch, tmp_path):
    actor = [WRITER]
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: actor[0])
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test-v1")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"test-v1": Fernet.generate_key().decode()}))
    policy = json.loads((ROOT.parent / "config/model-discovery.json").read_text(encoding="utf-8"))
    policy["publishers"] = {"gguf": ["Qwen", "unsloth"], "mlx": ["mlx-community"]}
    path = tmp_path / "model-discovery.json"
    path.write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setenv("MODEL_DISCOVERY_POLICY", str(path))
    return TestClient(app), actor, db


def search(client, body=None, **headers):
    return client.post("/api/v1/model-discovery", json=body or {"format": "gguf", "query": "qwen3"}, headers=headers)


def import_models(client, discovery_id, model_ids, key=None):
    headers = {} if key is False else {"Idempotency-Key": key or uuid4().hex}
    return client.post(f"/api/v1/model-discovery/{discovery_id}/import", json={"model_ids": model_ids},
                       headers=headers)


def count(connection, statement, **values):
    return sql(connection, statement, **values).scalar_one()


def test_search_stores_the_result_and_import_adds_discovered_catalog_records(http):
    client, _, db = http
    with serving(gguf_hub()):
        # A client Idempotency-Key on the search is accepted and ignored.
        response = search(client, **{"Idempotency-Key": uuid4().hex})
    assert response.status_code == 200
    body = m.Discovery.model_validate(response.json()).model_dump()
    assert body["format"] == "gguf" and body["query"] == "qwen3" and body["publishers"] == ["Qwen", "unsloth"]
    assert body["discovery_id"].startswith("disc_") and body["fetched_at"].endswith("Z")
    assert len(body["found"]) == 9 and body["excluded"] == []
    assert all(not item["in_catalog"] and item["estimate"] is None and item["origin"] == "discovered"
               for item in body["found"])
    with db.connect() as connection:
        stored = sql(connection, "SELECT owner_id,format,result FROM model_discoveries WHERE id=:id",
                     id=body["discovery_id"]).one()
    assert stored[0] == "alice" and stored[1] == "gguf"
    assert stored[2]["found"] == [{key: value for key, value in item.items() if key not in ("in_catalog", "estimate")}
                                  for item in body["found"]]
    key = uuid4().hex
    created = import_models(client, body["discovery_id"], [FOUR, SMALL], key)
    assert created.status_code == 201 and created.json() == {"imported": [FOUR, SMALL]}
    replay = import_models(client, body["discovery_id"], [FOUR, SMALL], key)
    assert replay.status_code == 201 and replay.json() == created.json()
    again = import_models(client, body["discovery_id"], [SMALL, FOUR])  # new key: idempotent registration
    assert again.status_code == 201 and again.json() == {"imported": [SMALL, FOUR]}
    with db.connect() as connection:
        for model_id in (FOUR, SMALL):
            assert count(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id", id=model_id) == 1
            assert count(connection, "SELECT origin FROM model_revisions WHERE model_id=:id", id=model_id) == "discovered"
    listed = {item["model_id"]: item for item in client.get("/api/v1/models", params={"limit": 100}).json()}
    expected = {item["model_id"]: item for item in body["found"]}
    for model_id in (FOUR, SMALL):
        assert listed[model_id] == {key: value for key, value in expected[model_id].items()
                                    if key not in ("in_catalog", "estimate")} | {"active": True}
    # A MoE record round-trips with its active parameters (whole file resident, a fraction run per token).
    moe = next(item for item in body["found"] if item["architecture"]["active_parameters"] is not None)
    assert import_models(client, body["discovery_id"], [moe["model_id"]]).status_code == 201
    listed = {item["model_id"]: item for item in client.get("/api/v1/models", params={"limit": 100}).json()}
    assert listed[moe["model_id"]]["architecture"] == moe["architecture"]
    assert 0 < moe["architecture"]["active_parameters"] < moe["architecture"]["parameters"]
    # Recommendations consider active discovered records like any other catalog row.
    with db.connect() as connection:
        considered = {record["model_id"] for record in recommendations_api.active_models(connection)}
    assert {FOUR, SMALL} <= considered
    # A later discovery (new hf counters and time) re-confirms the imported revision unchanged.
    hub = gguf_hub()
    hub.api["/api/models/Qwen/Qwen3-4B-GGUF"]["downloads"] += 1000
    with serving(hub):
        later = search(client).json()
    assert {item["model_id"]: item["in_catalog"] for item in later["found"]}[FOUR] is True
    assert import_models(client, later["discovery_id"], [FOUR]).json() == {"imported": [FOUR]}
    with db.connect() as connection:
        assert sql(connection, "SELECT hf->>'downloads' FROM model_revisions WHERE model_id=:id",
                   id=FOUR).scalar_one() == str(expected[FOUR]["hf"]["downloads"])


def test_a_file_already_in_the_catalog_is_reported_and_reused(http):
    client, _, db = http
    with db.begin() as connection:
        provision_demo_models(connection)
    with serving(gguf_hub()):
        body = search(client).json()
    found = {item["model_id"]: item for item in body["found"]}
    # Qwen/Qwen3-8B-GGUF still serves the curated pinned Q4_K_M file (same checksum).
    assert found[EIGHT]["in_catalog"] is True
    created = import_models(client, body["discovery_id"], [EIGHT])
    assert created.status_code == 201 and created.json() == {"imported": ["qwen3-8b"]}
    with db.connect() as connection:
        assert count(connection, "SELECT count(*) FROM model_revisions WHERE model_id=:id", id=EIGHT) == 0


def test_discovered_mlx_snapshot_is_imported_with_its_files_and_leasable(http):
    client, _, db = http
    repo = "mlx-community/Qwen3-8B-4bit"
    hub, *_ = mlx_hub(repo)
    hub.lists[("mlx-community", "mlx")] = [stub for stub in hub.lists[("mlx-community", "mlx")] if stub["id"] == repo]
    with serving(hub):
        body = search(client, {"format": "mlx", "query": "qwen3"}).json()
    [record] = body["found"]
    assert record["model_id"] == "hf-mlx-community-qwen3-8b-4bit" and record["files"]
    assert import_models(client, body["discovery_id"], [record["model_id"]]).status_code == 201
    configuration = {"model_id": record["model_id"], "model_revision": record["revision"], "backend": "mlx"}
    with db.connect() as connection:
        lease = job_control.lease_model(connection, configuration)
        row = capabilities.active_record(connection, record["model_id"], record["revision"], "mlx")
    assert lease["files"] == record["files"] and lease["checksum"] == record["checksum"]
    assert model_manifests.lease_model(row) == lease


def test_import_refuses_unknown_foreign_expired_and_mismatched_selections(http):
    client, actor, db = http
    with serving(gguf_hub()):
        body = search(client).json()
    discovery = body["discovery_id"]
    assert import_models(client, "disc_missing", [FOUR]).status_code == 404
    refused = import_models(client, discovery, [FOUR, "hf-not-found"])
    assert refused.status_code == 400 and refused.json()["details"] == [{"field": "/model_ids/1",
                                                                          "code": "NOT_IN_DISCOVERY"}]
    assert import_models(client, discovery, [FOUR], key=False).status_code == 400  # Idempotency-Key required
    assert import_models(client, discovery, [FOUR, FOUR]).status_code == 400
    assert client.post(f"/api/v1/model-discovery/{discovery}/import", json={"model_ids": []},
                       headers={"Idempotency-Key": uuid4().hex}).status_code == 400
    actor[0] = catalog.Principal("bob", permissions=frozenset({"catalog:write"}))
    assert import_models(client, discovery, [FOUR]).status_code == 404  # another owner's discovery
    actor[0] = WRITER
    with db.begin() as connection:
        sql(connection, """UPDATE model_discoveries SET created_at=clock_timestamp()-interval '2 days',
            expires_at=clock_timestamp()-interval '1 day' WHERE id=:id""", id=discovery)
    assert import_models(client, discovery, [FOUR]).status_code == 404
    for invalid in ({"format": "safetensors"}, {"format": "gguf", "limit": 31}, {"format": "gguf", "limit": 0},
                    {"format": "gguf", "query": "x" * 101}, {"format": "gguf", "context_length": 100},
                    {"format": "gguf", "extra": 1}):
        assert search(client, invalid).status_code == 400, invalid
    with serving(gguf_hub()):
        assert search(client, {"format": "gguf", "report_id": "report-missing"}).status_code == 404


@pytest.mark.skipif(not (ROOT.parent / "recommendation/rec08_selector.py").is_file(),
                    reason="REC-08 sources are outside the backend-only build context")
def test_report_id_adds_c8_estimates_for_that_host(http, monkeypatch):
    client, _, db = http
    monkeypatch.syspath_prepend(str(ROOT.parent / "recommendation"))
    monkeypatch.setenv("REC08_CPU_INPUTS", str(ROOT.parent / "config/rec08-cpu-inputs.demo.json"))
    report = gpu_reports.apple()
    with db.begin() as connection:
        sql(connection, "INSERT INTO diagnostics(id,host_id,owner_id,status) VALUES ('diag-hf','host1','alice','succeeded')")
        sql(connection, """INSERT INTO capability_reports(id,host_id,owner_id,diagnostic_id,runner_id,schema_version,report)
            VALUES (:id,'host1','alice','diag-hf','runner1',:version,CAST(:report AS jsonb))""",
            id=report["report_id"], version=report["schema_version"], report=json.dumps(report))
    with serving(gguf_hub()):
        body = search(client, {"format": "gguf", "query": "qwen3", "report_id": report["report_id"],
                               "context_length": 16384}).json()
    for item in body["found"]:
        record = {key: value for key, value in item.items() if key not in ("in_catalog", "estimate")}
        assert item["estimate"] == recommendation_adapter.estimate_record(record, report, 16384)
        estimate = item["estimate"]
        assert (estimate["platform_id"], estimate["backend"], estimate["context_length"]) == (
            "apple-metal", "metal", 16384)
        assert estimate["memory_bytes"] > item["size_bytes"]
        if item["quantization"] in {"Q4_K_M", "Q8_0"} and not item["architecture"].get("is_moe"):
            assert estimate["generation_tokens_per_second"] > 0 and 0 < estimate["quality_score"] < 1
        else:
            assert estimate["generation_tokens_per_second"] is None and estimate["quality_score"] is None
    # bob cannot use alice's report.
    actor = http[1]
    actor[0] = catalog.Principal("bob", permissions=frozenset({"catalog:write"}))
    with serving(gguf_hub()):
        assert search(client, {"format": "gguf", "report_id": report["report_id"]}).status_code == 404
    actor[0] = WRITER


def test_owner_credential_is_required(http, monkeypatch):
    client, actor, db = http
    for principal in (catalog.Principal("alice"), catalog.Principal("alice", "agent", runner_id="runner1",
                                                                    host_id="host1")):
        actor[0] = principal
        assert search(client).status_code == 403
        assert import_models(client, "disc_any", [FOUR]).status_code == 403
    # Local single-user mode: the operator's LOCAL_OWNER_TOKEN is the credential.
    app.dependency_overrides.pop(catalog.verified_principal)
    token = "t" * 40
    monkeypatch.setenv("LOCAL_OWNER_TOKEN", token)
    assert search(client).status_code == 401
    assert search(client, Authorization="Bearer " + "u" * 40).status_code == 401
    with serving(gguf_hub()):
        response = search(client, Authorization="Bearer " + token)
    assert response.status_code == 200
    with db.connect() as connection:
        assert sql(connection, "SELECT owner_id FROM model_discoveries WHERE id=:id",
                   id=response.json()["discovery_id"]).scalar_one() == catalog.LOCAL_OWNER_ID


@pytest.mark.parametrize("status,where", [(503, "/api/models"), (503, "/resolve/"), (None, "/api/models/")])
def test_hugging_face_failure_is_502_and_writes_nothing(http, status, where):
    client, _, db = http
    with db.connect() as connection:
        before = (count(connection, "SELECT count(*) FROM model_discoveries"),
                  count(connection, "SELECT count(*) FROM model_revisions"))
    hub = gguf_hub()

    def fail(request):
        if where in request.url.path and (where != "/api/models" or request.url.path == where):
            if status is None:
                raise httpx2.ConnectError("synthetic outage", request=request)
            return httpx2.Response(status)
        return None
    hub.fail = fail
    with serving(hub):
        response = search(client)
    assert response.status_code == 502
    assert response.json()["code"] == "HF_UNAVAILABLE"
    assert response.json()["details"] == [{"field": "", "code": "HF_UNAVAILABLE"}]
    with db.connect() as connection:
        assert (count(connection, "SELECT count(*) FROM model_discoveries"),
                count(connection, "SELECT count(*) FROM model_revisions")) == before


def test_policy_unavailable_is_503(http, monkeypatch, tmp_path):
    client, _, _ = http
    monkeypatch.setenv("MODEL_DISCOVERY_POLICY", str(tmp_path / "missing.json"))
    with serving(FakeHub()):
        assert search(client).status_code == 503


def test_stored_discovered_revisions_are_immutable(http):
    client, _, db = http
    with serving(gguf_hub()):
        body = search(client).json()
    assert import_models(client, body["discovery_id"], [FOUR]).status_code == 201
    with pytest.raises(IntegrityError), db.begin() as connection:
        sql(connection, "UPDATE model_revisions SET architecture=NULL WHERE model_id=:id", id=FOUR)
    # A discovered revision must record its architecture and Hugging Face source.
    with pytest.raises(IntegrityError), db.begin() as connection:
        sql(connection, "INSERT INTO models(id) VALUES ('bad-discovered')")
        sql(connection, """INSERT INTO model_revisions(model_id,revision,license_id,source,checksum,format,size_bytes,
            gated,origin) VALUES ('bad-discovered',:rev,'mit','https://example.com/model',:digest,'gguf',1,false,
            'discovered')""", rev="c" * 40, digest="sha256:" + "c" * 64)


def test_split_gguf_survives_import_and_lease_with_all_pinned_shards(http):
    client, _, db = http
    repo, hub = artifact_hub(split_artifacts())
    hub.lists[("Qwen", "gguf")] = [{"id": repo, "downloads": 1}]
    hub.lists[("unsloth", "gguf")] = []
    with serving(hub):
        response = search(client)
    assert response.status_code == 200
    body = response.json()
    [record] = body["found"]
    assert record["size_bytes"] == 160 * 1024**3 and len(record["files"]) == 2
    assert import_models(client, body["discovery_id"], [record["model_id"]]).status_code == 201
    with db.connect() as connection:
        lease = job_control.lease_model(connection, {
            "model_id": record["model_id"], "model_revision": record["revision"], "backend": "llama.cpp"})
    assert lease["files"] == record["files"]
    assert lease["checksum"] == record["checksum"] and lease["source"] == record["source"]


def test_partial_search_imports_complete_artifacts_without_the_failed_variant(http):
    client, _, _ = http
    repo, hub = artifact_hub([
        ("ready-Q4_K_M.gguf", gguf(tensor_type=12), 10**9),
        ("unfinished-Q8_0.gguf", gguf(tensor_type=8), 2 * 10**9),
    ])
    hub.fail = lambda request: httpx2.Response(503) if request.url.path.endswith("/unfinished-Q8_0.gguf") else None
    with serving(hub):
        response = search(client, {"format": "gguf", "query": "qwen3", "limit": 30})
    assert response.status_code == 200
    body = m.Discovery.model_validate(response.json()).model_dump()
    assert body["status"] == "partial"
    assert f"{repo}: artifact_read:http_503" in body["errors"]
    ready = next(record for record in body["found"] if record["source"].endswith("/ready-Q4_K_M.gguf"))
    assert not any(record["source"].endswith("/unfinished-Q8_0.gguf") for record in body["found"])
    imported = import_models(client, body["discovery_id"], [ready["model_id"]])
    assert imported.status_code == 201 and imported.json()["imported"] == [ready["model_id"]]
    listed = {record["model_id"]: record for record in client.get("/api/v1/models", params={"limit": 100}).json()}
    assert listed[ready["model_id"]]["checksum"] == ready["checksum"]
