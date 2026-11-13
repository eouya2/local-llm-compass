"""Input/role boundaries only; no production credential verifier is substituted here."""
from fastapi.testclient import TestClient
import json
import pytest

from app import app
import catalog
from contract import ROOT
from validation import validate_payload


@pytest.mark.parametrize("path,role", [
    ("/hosts/host1/diagnostics", "agent"),
    ("/hosts/host1/diagnostics/d1/events", "user"),
    ("/hosts/host1/capabilities", "worker"),
    ("/installation-plans", "user"),
    ("/installation-plans/p1/consents", "agent"),
    ("/consents/c1/revoke", "worker"),
])
def test_wrong_role_rejected_before_body_or_db(monkeypatch, path, role):
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal,
                        lambda: catalog.Principal("alice", role))
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("No database access expected"))
    result = TestClient(app).post("/api/v1" + path, content="not-json")
    assert result.status_code == 403


@pytest.mark.parametrize("value", [{"status": "failed", "error_code": None}, {"status": "running", "error_code": "private exception"}, {"status": "failed", "error_code": "private exception"}])
def test_invalid_event_has_safe_400(monkeypatch, value):
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal,
                        lambda: catalog.Principal("alice", "agent", runner_id="runner1", host_id="host1"))
    result = TestClient(app).post("/api/v1/hosts/host1/diagnostics/d1/events", json=value)
    assert result.status_code == 400
    assert "private exception" not in result.text
    assert result.json()["request_id"] == result.headers["X-Request-ID"]


def test_report_identifier_bound_is_in_export_and_http(monkeypatch):
    value = json.loads((ROOT / "tests/fixtures/synthetic-capability.json").read_text(encoding="utf-8"))["report"]
    value["report_id"] = "r" * 129
    payload = {"diagnostic_id": "d1", "report": value}
    assert {"field": "/report/report_id", "code": "INVALID_VALUE"} in validate_payload("ReportUpload", payload)
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal,
                        lambda: catalog.Principal("alice", "agent", runner_id="runner1", host_id="host1"))
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Invalid ID reached DB"))
    assert TestClient(app).post("/api/v1/hosts/host1/capabilities", json=payload).status_code == 400


@pytest.mark.parametrize("schema,field,role,path", [
    ("PlanCreate", "version", "agent", "/installation-plans"),
    ("ConsentCreate", "plan_version", "user", "/installation-plans/p1/consents"),
])
def test_version_outside_db_integer_range_is_400(monkeypatch, schema, field, role, path):
    examples = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))
    value = examples[schema] | {field: 2147483648}
    assert validate_payload(schema, value)
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal,
                        lambda: catalog.Principal("alice", role, runner_id="runner1", host_id="host1"))
    monkeypatch.setattr(catalog.database, "engine", lambda: pytest.fail("Invalid version reached DB"))
    assert TestClient(app).post("/api/v1" + path, json=value).status_code == 400
