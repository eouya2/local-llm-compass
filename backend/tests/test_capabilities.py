"""Input/role boundaries only; no production credential verifier is substituted here."""
from fastapi.testclient import TestClient
import pytest

from app import app
import catalog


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
