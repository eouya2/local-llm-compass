"""No database: HTTP trust boundaries, redacted validation and the frozen example."""
import copy
import hashlib
import json

from fastapi.testclient import TestClient
import pytest

from app import app
import catalog
from catalog_seed import load_example
from contract import ROOT
from validation import validate_payload

EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


@pytest.fixture
def trusted_client(monkeypatch):
    # Test-only trusted server identity; no runtime header/env path installs this override.
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal,
                        lambda: catalog.Principal("alice", permissions=frozenset({"catalog:write"})))
    return TestClient(app)


@pytest.mark.parametrize("path", ["/models", "/datasets", "/models/model1/revisions/" + "a" * 40, "/datasets/dataset1/revisions/" + "a" * 40])
def test_client_identity_headers_never_authenticate(path, monkeypatch):
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Unverified request reached the database"))
    client = TestClient(app)
    headers = {"X-User-ID": "alice", "X-Role": "user", "X-Permissions": "catalog:write"}
    assert client.get("/api/v1" + path, headers=headers).status_code == 401
    headers["Authorization"] = "Bearer unverified-secret"
    response = client.get("/api/v1" + path, headers=headers)
    assert response.status_code == 501 and "unverified-secret" not in response.text


@pytest.mark.parametrize("kind,schema,field", [("models", "Model", field) for field in ("revision", "license", "checksum", "source", "support_evidence")] + [("datasets", "Dataset", field) for field in ("revision", "checksum", "license", "source", "split")])
def test_http_missing_metadata_rejected(trusted_client, monkeypatch, kind, schema, field):
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Invalid input reached the database"))
    value = copy.deepcopy(EXAMPLES[schema])
    del value[field]
    response = trusted_client.post("/api/v1/" + kind, json=value)
    assert response.status_code == 400
    assert {"field": "/" + field, "code": "REQUIRED"} in response.json()["details"]
    assert not validate_payload("Error", response.json())
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize("schema,field,value", [("Model", "license", "  "), ("Model", "revision", "main"), ("Model", "checksum", "bad"), ("Model", "size_bytes", 2**63), ("Model", "size_bytes", -1), ("Dataset", "owner_id", "bob"), ("Dataset", "visibility", "public_example")])
def test_http_bad_values_and_owner_forgery(trusted_client, monkeypatch, schema, field, value):
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Invalid input reached the database"))
    payload = copy.deepcopy(EXAMPLES[schema]) | {field: value}
    response = trusted_client.post("/api/v1/" + ("models" if schema == "Model" else "datasets"), json=payload)
    assert response.status_code == 400


def test_http_evidence_format_and_invalid_json_are_redacted(trusted_client):
    payload = copy.deepcopy(EXAMPLES["Model"])
    payload["support_evidence"][0]["checked_at"] = "untrusted-sensitive-value"
    response = trusted_client.post("/api/v1/models", json=payload)
    assert response.status_code == 400 and "untrusted-sensitive-value" not in response.text
    response = trusted_client.post("/api/v1/models", content=b'{"license":"secret')
    assert response.status_code == 400 and "secret" not in response.text
    response = trusted_client.post("/api/v1/models", content=b" " * (1024 * 1024 + 1))
    assert response.status_code == 400
    encoded = json.dumps(copy.deepcopy(EXAMPLES["Model"]) | {"license": "\ud800"}).encode("ascii")
    response = trusted_client.post("/api/v1/models", content=encoded)
    assert response.status_code == 400 and not validate_payload("Error", response.json())

@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+00:01", "9999-12-31T23:59:59-00:01"])
def test_http_evidence_utc_overflow_is_a_redacted_input_error(trusted_client, monkeypatch, timestamp):
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Invalid timestamp reached the database"))
    payload = copy.deepcopy(EXAMPLES["Model"])
    payload["support_evidence"][0]["checked_at"] = timestamp
    response = trusted_client.post("/api/v1/models", json=payload,
                                   headers={"Idempotency-Key": "timestamp-overflow-regression"})
    assert response.status_code == 400
    assert not validate_payload("Error", response.json())
    assert response.json()["request_id"] == response.headers["X-Request-ID"]
    assert timestamp not in response.text



@pytest.mark.parametrize("principal", [catalog.Principal("alice"), catalog.Principal("alice", "worker", frozenset({"catalog:write"}))])
def test_model_write_permission_checked_before_input_or_db(principal, monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: principal)
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Forbidden request reached DB"))
    client = TestClient(app)
    assert client.post("/api/v1/models", json={}).status_code == 403
    assert client.post("/api/v1/models/model1/revisions/" + "a" * 40 + "/deactivate", json={}).status_code == 403


@pytest.mark.parametrize("path", ["/api/v1/models?limit=0", "/api/v1/models?limit=101", "/api/v1/datasets?limit=abc", "/api/v1/models/id/revisions/main"])
def test_query_and_path_validation_is_400(trusted_client, path):
    response = trusted_client.get(path)
    assert response.status_code == 400 and not validate_payload("Error", response.json())


def test_database_failure_is_generic_503(trusted_client, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = trusted_client.get("/api/v1/models")
    assert response.status_code == 503 and response.json()["code"] == "UNAVAILABLE"
    assert not validate_payload("Error", response.json())


def test_frozen_example_manifest():
    dataset = load_example()
    assert dataset["revision"] in dataset["source"]
    assert dataset["checksum"] == "sha256:" + hashlib.sha256((ROOT / "examples/train.jsonl").read_bytes()).hexdigest()


@pytest.mark.parametrize("invalid", ["checksum", "revision", "empty_text", "empty_file", "path_escape"])
def test_example_provisioning_rejects_bad_manifest(tmp_path, invalid):
    manifest = json.loads((ROOT / "examples/catalog-manifest.json").read_text(encoding="utf-8"))
    content = (ROOT / "examples/train.jsonl").read_bytes()
    if invalid == "checksum":
        manifest["dataset"]["checksum"] = "sha256:" + "0" * 64
    elif invalid == "revision":
        del manifest["dataset"]["revision"]
    elif invalid in ("empty_text", "empty_file"):
        content = b'{"text":" "}\n' if invalid == "empty_text" else b""
        manifest["dataset"]["checksum"] = "sha256:" + hashlib.sha256(content).hexdigest()
    else:
        manifest["file"] = "../outside.jsonl"
    (tmp_path / "catalog-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "train.jsonl").write_bytes(content)
    with pytest.raises(ValueError):
        load_example(tmp_path)
