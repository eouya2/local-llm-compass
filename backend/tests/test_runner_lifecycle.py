import json
from fastapi.testclient import TestClient
import pytest

from app import app


def test_registration_policy_fails_closed(monkeypatch):
    client = TestClient(app)
    path = "/api/v1/runners/sample/enrollment"
    monkeypatch.delenv("RUNNER_LIFECYCLE_POLICY", raising=False)
    assert client.post(path, json={"enrollment_secret": "test-only"}).status_code == 501
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", json.dumps({
        "enrollment_ttl_seconds": 1, "access_ttl_seconds": 1, "offline_after_seconds": True}))
    unavailable = client.post(path, json={"enrollment_secret": "test-only"})
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == "UNAVAILABLE"


@pytest.mark.parametrize("token", ["lc_runner_short", "lc_runner_" + "x" * 43])
def test_agent_bearer_has_no_user_verifier_fallback(token, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = TestClient(app).get("/api/v1/me", headers={"Authorization": "Bearer " + token})
    assert response.status_code == (401 if token.endswith("short") else 503)
    assert token not in response.text
