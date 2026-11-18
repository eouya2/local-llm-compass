"""Runner authentication is real; only the still-unconfigured user IdP is substituted."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from starlette.exceptions import HTTPException
from starlette.requests import Request

from app import app
import catalog
import models
import test_database
from test_database import sql

pytestmark = pytest.mark.database
db = test_database.db
ALICE = {"Authorization": "Bearer test-owner-alice"}
BOB = {"Authorization": "Bearer test-owner-bob"}


@pytest.fixture
def http(db, monkeypatch):
    def trusted_user_fixture(request: Request):
        header = request.headers.get("Authorization")
        if header == ALICE["Authorization"]:
            return catalog.Principal("alice")
        if header == BOB["Authorization"]:
            return catalog.Principal("bob")
        return catalog.verified_principal(request)

    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, trusted_user_fixture)
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", json.dumps({
        "enrollment_ttl_seconds": 600, "access_ttl_seconds": 3600, "offline_after_seconds": 60}))
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"test": Fernet.generate_key().decode()}))
    return TestClient(app), db


def post(client, path, value, *, auth=ALICE, key=None):
    return client.post("/api/v1" + path, json=value,
                       headers={**auth, "Idempotency-Key": key or uuid4().hex})


def add_host(client):
    result = post(client, "/hosts", {"name": "test host"})
    assert result.status_code == 201
    return models.Host.model_validate(result.json())


def register(client, host_id, *, key=None, kind="agent"):
    response = post(client, f"/hosts/{host_id}/runners", {"kind": kind, "name": "test runner"}, key=key)
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    return models.RunnerRegistration.model_validate(response.json())


def enroll(client, registration, *, runner_id=None):
    runner_id = runner_id or registration.runner.runner_id
    return client.post(f"/api/v1/runners/{runner_id}/enrollment",
                       json={"enrollment_secret": registration.enrollment_secret})


def bearer(response):
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    credential = models.Credential.model_validate(response.json())
    return {"Authorization": "Bearer " + credential.access_token}


def test_owner_scope_enrollment_heartbeat_and_revocation(http):
    client, db = http
    host_id = add_host(client).host_id
    path = f"/api/v1/hosts/{host_id}"
    assert client.get("/api/v1/me", headers=ALICE).json() == {"user_id": "alice"}
    assert client.get(path, headers=BOB).status_code == 404
    assert post(client, f"/hosts/{host_id}/runners", {"kind": "agent", "name": "x"}, auth=BOB).status_code == 404
    assert all(row["host_id"] != host_id for row in client.get("/api/v1/hosts", headers=BOB).json())
    assert client.get("/api/v1/hosts/host1", headers=ALICE).json()["latest_report_id"] == "report1"
    key = uuid4().hex
    registration = register(client, host_id, key=key)
    assert register(client, host_id, key=key) == registration
    assert post(client, f"/hosts/{host_id}/runners", {"kind": "worker", "name": "x"}, key=key).status_code == 409
    runner = registration.runner.runner_id
    beat = f"/runners/{runner}/heartbeat"
    revoke = f"/runners/{runner}/revoke"
    assert enroll(client, registration, runner_id="another-runner").status_code == 401
    agent = bearer(enroll(client, registration))
    assert enroll(client, registration).status_code == 401
    assert post(client, f"/hosts/{host_id}/runners", {"kind": "agent", "name": "test runner"}, key=key).status_code == 409
    assert client.get(path, headers=ALICE).json()["connection"] == "never_connected"
    assert client.get("/api/v1/me", headers=agent).status_code == 403
    assert post(client, "/runners/runner2/heartbeat", {"version": "0.1.0"}, auth=agent).status_code == 403
    assert post(client, beat, {"version": "0.1.0"}, auth=ALICE).status_code == 403
    heartbeat_key = uuid4().hex
    response = post(client, beat, {"version": "0.1.0"}, auth=agent, key=heartbeat_key)
    assert response.status_code == 200
    assert models.RunnerHeartbeat.model_validate(response.json()).state == "active"
    assert client.get(path, headers=ALICE).json()["connection"] == "online"
    with db.begin() as connection:
        sql(connection, "UPDATE runners SET last_seen_at=clock_timestamp()-interval '2 minutes' WHERE id=:id", id=runner)
    assert client.get(path, headers=ALICE).json()["connection"] == "offline"
    assert post(client, beat, {"version": "0.1.0"}, auth=agent, key=heartbeat_key).json() == response.json()
    assert client.get(path, headers=ALICE).json()["connection"] == "offline"
    assert post(client, beat, {"version": "0.1.1"}, auth=agent, key=heartbeat_key).status_code == 409
    assert post(client, beat, {"version": "0.1.1"}, auth=agent).status_code == 200
    assert client.get(path, headers=ALICE).json()["connection"] == "online"
    assert post(client, revoke, {}, auth=BOB).status_code == 404

    # Simulate a request authenticated just before a concurrent owner revocation.
    request = Request({"type": "http", "headers": [(b"authorization", agent["Authorization"].encode())]})
    actor = catalog.verified_principal(request)
    assert post(client, revoke, {}).json() == {"accepted": True}
    with pytest.raises(HTTPException) as failure, catalog.transaction(actor, roles=("agent",), heartbeat=True):
        pass
    assert failure.value.status_code == 401
    assert post(client, beat, {"version": "0.1.1"}, auth=agent).status_code == 401
    assert client.get(path, headers=ALICE).json()["connection"] == "offline"
    with db.connect() as connection:
        credentials = sql(connection, "SELECT purpose,secret_hash,revoked_at FROM credentials WHERE runner_id=:id",
                          id=runner).mappings().all()
        assert {row["purpose"]: row["secret_hash"] for row in credentials} == {
            "enrollment": catalog.secret_digest(registration.enrollment_secret),
            "access": catalog.secret_digest(agent["Authorization"].split()[1]),
        }
        assert all(row["revoked_at"] is not None for row in credentials)


def test_only_one_concurrent_enrollment_issues_a_credential(http):
    client, db = http
    registration = register(client, add_host(client).host_id)
    start = Barrier(2)

    def attempt():
        start.wait(timeout=5)
        return enroll(client, registration).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(attempt) for _ in range(2)]
        assert sorted(task.result(timeout=10) for task in attempts) == [200, 401]
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM credentials WHERE runner_id=:id AND purpose='access'",
                   id=registration.runner.runner_id).scalar_one() == 1


def test_expired_credentials_and_worker_host_status(http):
    client, db = http
    host_id = add_host(client).host_id
    registration = register(client, host_id, kind="worker")
    worker_id = registration.runner.runner_id
    worker = bearer(enroll(client, registration))
    assert post(client, f"/runners/{worker_id}/heartbeat", {"version": "0.1.0"}, auth=worker).status_code == 200
    assert client.get(f"/api/v1/hosts/{host_id}", headers=ALICE).json()["connection"] == "never_connected"
    expired = "lc_runner_" + "Z" * 43
    pending = register(client, host_id)
    expired_enrollment = "lc_enroll_" + "A" * 43
    with db.begin() as connection:
        for runner_id, purpose, secret in ((worker_id, "access", expired),
                                           (pending.runner.runner_id, "enrollment", expired_enrollment)):
            sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,created_at,expires_at)
              VALUES (:id,:runner,:purpose,:digest,clock_timestamp()-interval '2 hours',clock_timestamp()-interval '1 hour')""",
                id=uuid4().hex, runner=runner_id, purpose=purpose, digest=catalog.secret_digest(secret))
    bad = {"Authorization": "Bearer " + expired}
    assert post(client, f"/runners/{worker_id}/heartbeat", {"version": "0.1.0"}, auth=bad).status_code == 401
    response = client.post(f"/api/v1/runners/{pending.runner.runner_id}/enrollment",
                           json={"enrollment_secret": expired_enrollment})
    assert response.status_code == 401
    assert expired_enrollment not in response.text


def test_heartbeat_renews_live_credential_without_replay_extending_it(http, monkeypatch):
    from datetime import datetime, timedelta

    client, db = http
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", json.dumps({
        "enrollment_ttl_seconds": 600, "access_ttl_seconds": 600, "offline_after_seconds": 60}))
    registration = register(client, add_host(client).host_id)
    enrollment = enroll(client, registration)
    original_expiry = datetime.fromisoformat(enrollment.json()["expires_at"])
    agent = bearer(enrollment)
    monkeypatch.setenv("RUNNER_LIFECYCLE_POLICY", json.dumps({
        "enrollment_ttl_seconds": 600, "access_ttl_seconds": 3600, "offline_after_seconds": 60}))
    runner_id = registration.runner.runner_id
    key = uuid4().hex
    path = f"/runners/{runner_id}/heartbeat"
    response = post(client, path, {"version": "0.1.0"}, auth=agent, key=key)
    assert response.status_code == 200
    renewed_expiry = datetime.fromisoformat(response.json()["credential_expires_at"])
    assert renewed_expiry > original_expiry + timedelta(minutes=40)
    assert post(client, path, {"version": "0.1.0"}, auth=agent, key=key).json() == response.json()
    with db.connect() as connection:
        stored = sql(connection, "SELECT expires_at FROM credentials WHERE runner_id=:id AND purpose='access'",
                     id=runner_id).scalar_one()
        assert stored == renewed_expiry


def test_credential_expiry_guard_rejects_revival_shortening_and_enrollment_renewal(http):
    from sqlalchemy.exc import IntegrityError

    client, db = http
    registration = register(client, add_host(client).host_id)
    runner_id = registration.runner.runner_id
    bearer(enroll(client, registration))
    cases = [
        ("access", "-1 hour", None, "2 hours"),
        ("access", "1 hour", None, "30 minutes"),
        ("access", "1 hour", "now", "2 hours"),
        ("enrollment", "1 hour", None, "2 hours"),
    ]
    for purpose, initial, revoked, replacement in cases:
        identifier = uuid4().hex
        with db.begin() as connection:
            sql(connection, """INSERT INTO credentials
                (id,runner_id,purpose,secret_hash,created_at,expires_at,revoked_at)
                VALUES (:id,:runner,:purpose,:digest,clock_timestamp()-interval '2 hours',
                  clock_timestamp()+CAST(:initial AS interval),
                  CASE WHEN CAST(:revoked AS text) IS NULL THEN NULL ELSE clock_timestamp() END)""",
                id=identifier, runner=runner_id, purpose=purpose,
                digest="sha256:" + uuid4().hex + uuid4().hex, initial=initial, revoked=revoked)
        with pytest.raises(IntegrityError), db.begin() as connection:
            sql(connection, "UPDATE credentials SET expires_at=clock_timestamp()+CAST(:replacement AS interval) WHERE id=:id",
                replacement=replacement, id=identifier)
