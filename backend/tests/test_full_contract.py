import copy
import json

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError

import models as m
from app import app
from contract import KEYLESS, OPERATIONS, ROOT, authorize, transition_allowed
from hardware import validate_hardware

SPEC = app.openapi()
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def errors(name, value):
    schema = {"$ref": "#/components/schemas/" + name, "components": SPEC["components"]}
    return list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value))


@pytest.mark.parametrize("name,value", EXAMPLES.items())
def test_wire_examples(name, value):
    assert not errors(name, value)
    getattr(m, name).model_validate(value)


@pytest.mark.parametrize("operation", OPERATIONS, ids=lambda op: op[0] + op[1])
def test_operations_have_auth_errors_and_fail_closed(operation):
    method, suffix, body, response, status, roles, policy = operation
    op = SPEC["paths"]["/api/v1" + suffix][method]
    assert op["security"] == ([{"HTTPBearer": []}] if roles else [])
    assert op["x-ownership"] == policy
    assert {"400", "401", "403", "404", "409", "501", str(status)} <= op["responses"].keys()
    if body is bytes:
        # Streamed artifact upload: integrity headers instead of a JSON body; PUT needs no Idempotency-Key.
        required = {p["name"] for p in op["parameters"] if p.get("required")}
        assert {"lease_id", "name", "X-Checksum", "Content-Length"} <= required
        assert "Idempotency-Key" not in required
        assert set(op["requestBody"]["content"]) == {"application/octet-stream"}
    elif body:
        assert body.__name__ in EXAMPLES
        # The runner chat poll is read-only and every discovery search is new (KEYLESS): no Idempotency-Key.
        assert any(p["name"] == "Idempotency-Key" and p["required"] for p in op["parameters"]) == (
            bool(roles) and suffix not in KEYLESS)
    path = "/api/v1" + suffix
    for segment in suffix.split("/"):
        if segment.startswith("{"):
            path = path.replace(segment, "fixture-id")
    client = TestClient(app)
    missing = client.request(method, path)
    assert missing.status_code in ({401} if roles else {400, 501})
    fake = client.request(method, path, headers={"Authorization": "Bearer definitely-not-a-token"})
    assert fake.status_code in {400, 401, 501}
    assert "definitely-not-a-token" not in fake.text
    assert fake.json()["request_id"] == fake.headers["X-Request-ID"]
    assert not errors("Error", fake.json())


@pytest.mark.parametrize("roles", [["user"], ["agent"], ["agent", "worker"]])
def test_authorization_matrix(roles):
    for role in ["user", "agent", "worker"]:
        assert authorize(role, roles, authenticated=False) == 401
        if role not in roles:
            assert authorize(role, roles) == 403
        else:
            assert authorize(role, roles) == 200
            assert authorize(role, roles, owner=False) == 404
            assert authorize(role, roles, exists=False) == 404
            assert authorize(role, roles, scope=False) == 403


@pytest.mark.parametrize("current", ["succeeded", "failed", "cancelled", "timed_out"])
def test_terminal_jobs_never_restart(current):
    assert not transition_allowed(current, "running")
    assert not transition_allowed(current, "queued")
    assert transition_allowed("queued", "running")
    assert transition_allowed("running", current)
    assert not transition_allowed("queued", "succeeded")


@pytest.mark.parametrize("field", ["dataset_id", "revision", "format", "checksum", "license", "source", "split"])
def test_missing_dataset_fields_rejected_by_export(field):
    dataset = copy.deepcopy(EXAMPLES["Dataset"])
    del dataset[field]
    assert errors("Dataset", dataset)


@pytest.mark.parametrize("row", [{}, {"text": ""}, {"text": "  \t\n"}, {"text": 1}])
def test_invalid_jsonl_rows_rejected_by_export(row):
    assert errors("TrainingRow", row)


@pytest.mark.parametrize("name,changes", [
    ("HostCreate", {"owner_id": "attacker"}),
    ("RecommendationCreate", {"host_id": "host", "report_id": "report"}),
    ("JobCreate", {"dataset": None}),
    ("ConsentCreate", {"plan_digest": "stale"}),
    ("SnapshotCreate", {"manual": {"os": None, "architecture": None, "ram_total_bytes": -1, "gpu_name": None, "provenance": "user_report"}}),
])
def test_boundary_failures(name, changes):
    value = {**EXAMPLES[name], **changes}
    assert errors(name, value)
    with pytest.raises(ValidationError):
        getattr(m, name).model_validate(value)


@pytest.mark.parametrize("path", sorted((ROOT / "vendor/hw01/examples").glob("*.json")), ids=lambda p: p.name)
def test_hardware_examples(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    assert not errors("HardwareReport", report)
    assert not validate_hardware(report, allow_example=True)
    assert validate_hardware(report)  # fixtures must not become live evidence


def test_invalid_hardware_formats_unknown_and_probe_scope():
    source = json.loads((ROOT / "vendor/hw01/examples/apple-m5-max.json").read_text(encoding="utf-8"))
    bad = copy.deepcopy(source)
    bad["created_at"] = "not-a-date"
    assert validate_hardware(bad, allow_example=True)
    bad = copy.deepcopy(source)
    bad["evidence"][0]["reference_url"] = "not a uri"
    assert validate_hardware(bad, allow_example=True)
    bad = copy.deepcopy(source)
    bad["system"]["kernel_version"]["value"] = "invented"
    assert validate_hardware(bad, allow_example=True)
    bad = copy.deepcopy(source)
    bad["report_kind"] = "observation"
    bad["gpu_inventory"] = {"status": "complete", "devices": [], "evidence_ids": ["invalid-probe"]}
    bad["runtimes"] = []
    bad["errors"] = []
    bad["evidence"].append({"id": "invalid-probe", "kind": "local_probe", "scope": "reference",
        "source": "Synthetic regression test, not a physical measurement",
        "recorded_at": bad["created_at"], "observed_at": bad["created_at"], "reference_url": None})
    assert any("reference scope" in error or "actual observation scope" in error for error in validate_hardware(bad))
    bad["evidence"][-1]["scope"] = "execution_environment"
    assert not validate_hardware(bad)


def test_openapi_lint_rejects_unresolved_reference():
    from openapi_spec_validator import validate
    broken = copy.deepcopy(SPEC)
    broken["paths"]["/api/v1/me"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] = {"$ref": "#/components/schemas/Missing"}
    with pytest.raises(Exception):
        validate(broken)


def test_pinned_hardware_is_unmodified():
    import hashlib
    vendor = ROOT / "vendor/hw01"
    manifest = json.loads((vendor / "manifest.json").read_text(encoding="utf-8"))
    for name, checksum in manifest["files"].items():
        assert hashlib.sha256((vendor / name).read_bytes()).hexdigest() == checksum


def test_example_training_file_checksum():
    import hashlib
    checksum = "sha256:" + hashlib.sha256((ROOT / "examples/train.jsonl").read_bytes()).hexdigest()
    assert EXAMPLES["Dataset"]["checksum"] == checksum
