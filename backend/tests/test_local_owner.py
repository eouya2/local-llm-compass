"""D1 local single-user mode: LOCAL_OWNER_TOKEN is the only user credential."""
import json
import secrets

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from app import app
import catalog
import test_database
from test_database import sql

db = test_database.db
TOKEN = secrets.token_urlsafe(32)


def bearer(value):
    return {"Authorization": "Bearer " + value}


@pytest.mark.parametrize("configured", [
    "short", "x" * 257, "has space" + "x" * 32, "lc_runner_" + "x" * 43, "é" * 40,
])
def test_misconfigured_owner_token_fails_closed(configured, monkeypatch):
    monkeypatch.setenv("LOCAL_OWNER_TOKEN", configured)
    response = TestClient(app).get("/api/v1/me", headers=bearer("x" * 43))
    assert response.status_code == 503
    assert configured not in response.text


@pytest.mark.parametrize("presented", ["x" * 43, TOKEN[:-1], TOKEN + "x", TOKEN.upper()])
def test_wrong_owner_token_is_unauthenticated_not_unimplemented(presented, monkeypatch):
    monkeypatch.setenv("LOCAL_OWNER_TOKEN", TOKEN)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    response = TestClient(app).get("/api/v1/me", headers=bearer(presented))
    assert response.status_code == 401
    assert TOKEN not in response.text and presented not in response.text


def test_without_owner_token_the_user_verifier_stays_unconfigured(monkeypatch):
    monkeypatch.delenv("LOCAL_OWNER_TOKEN", raising=False)
    assert TestClient(app).get("/api/v1/me", headers=bearer(TOKEN)).status_code == 501


@pytest.mark.database
def test_owner_token_is_the_single_local_owner_end_to_end(db, monkeypatch):
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("LOCAL_OWNER_TOKEN", TOKEN)
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", json.dumps({
        "enrollment_ttl_seconds": 600, "access_ttl_seconds": 3600, "offline_after_seconds": 60}))
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"test": Fernet.generate_key().decode()}))
    client = TestClient(app)

    # First use creates the owner; repeated use is idempotent.
    for _ in range(2):
        response = client.get("/api/v1/me", headers=bearer(TOKEN))
        assert (response.status_code, response.json()) == (200, {"user_id": catalog.LOCAL_OWNER_ID})
    host = client.post("/api/v1/hosts", json={"name": "local"},
                       headers={**bearer(TOKEN), "Idempotency-Key": "local-owner-host"})
    assert host.status_code == 201 and host.json()["owner_id"] == catalog.LOCAL_OWNER_ID
    assert client.get("/api/v1/hosts", headers=bearer(TOKEN)).json()[0]["host_id"] == host.json()["host_id"]

    # A deactivated owner is locked out even with the right token.
    with db.begin() as connection:
        sql(connection, "UPDATE users SET deactivated_at=clock_timestamp() WHERE id=:id",
            id=catalog.LOCAL_OWNER_ID)
    assert client.get("/api/v1/me", headers=bearer(TOKEN)).status_code == 401
