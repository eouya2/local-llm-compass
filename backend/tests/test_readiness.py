from fastapi.testclient import TestClient

from app import app


def test_liveness_does_not_claim_database_readiness(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert response.headers["X-Request-ID"]


def test_invalid_database_configuration_is_not_exposed(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///secret-connection-path")
    response = TestClient(app).get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}
    assert "secret" not in response.text
