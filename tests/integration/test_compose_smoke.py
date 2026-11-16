"""Smoke tests for compose.yml through the published web entry point (127.0.0.1:WEB_PORT).

Product user authentication is not implemented in the backend yet: owner Bearer
tokens are answered with 501, so user endpoints are only checked for not being
rejected as unauthenticated.
"""
import socket
import subprocess
import uuid

import pytest

from conftest import BASE_URL as ALLOWED_ORIGIN
# Well-formed but unknown one-time secret: the backend must look it up in the database.
UNKNOWN_ENROLLMENT_SECRET = "lc_enroll_" + "A" * 43


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["code"] == code


def test_web_index_served_with_security_headers(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<div id="root">' in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["server"] == "nginx"


def test_spa_routes_fall_back_to_index(client):
    response = client.get("/hardware/consent")
    assert response.status_code == 200
    assert '<div id="root">' in response.text


def test_health_and_readiness_through_proxy(client):
    health = client.get("/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    ready = client.get("/health/ready")
    assert ready.status_code == 200 and ready.json() == {"status": "ready"}


def test_request_id_is_set_by_proxy_and_logged_by_web_and_api(client):
    """nginx replaces any client X-Request-ID with its own; api and both access logs carry it."""
    supplied = "00000000-0000-4000-8000-000000000001"
    response = client.get("/api/v1/hosts/host_unknown_for_request_id", headers={"X-Request-ID": supplied})
    request_id = response.headers["x-request-id"]
    assert request_id != supplied
    assert str(uuid.UUID(request_id)) == request_id
    assert response.json()["request_id"] == request_id
    logs = subprocess.run(["docker", "compose", "logs", "--no-color", "web", "api"], capture_output=True,
                          text=True, check=True, timeout=60).stdout
    assert f"rid={request_id.replace('-', '')}" in logs
    assert f'"request_id": "{request_id}"' in logs
    assert supplied not in logs


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "localhost:9999", "127.0.0.1", "localhost.evil.example:8080"])
@pytest.mark.parametrize("path", ["/", "/health/ready", "/api/v1/hosts"])
def test_unexpected_host_rejected(client, host, path):
    assert client.get(path, headers={"Host": host}).status_code == 421


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Origin": "http://localhost:3000"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Origin": ALLOWED_ORIGIN, "Sec-Fetch-Site": "cross-site"},
])
def test_cross_site_api_requests_rejected(client, headers):
    assert_error(client.get("/api/v1/hosts", headers=headers), 403, "FORBIDDEN")
    assert_error(client.post("/api/v1/hosts", headers=headers, json={}), 403, "FORBIDDEN")


def test_same_origin_browser_request_reaches_backend_with_owner_token(client):
    response = client.get("/api/v1/hosts", headers={"Origin": ALLOWED_ORIGIN, "Sec-Fetch-Site": "same-origin"})
    # Without the injected owner Bearer the backend answers 401 "Bearer token required".
    assert response.status_code != 401
    assert response.headers["x-request-id"]


def test_request_without_authorization_gets_owner_token(client):
    response = client.get("/api/v1/hosts")
    assert response.status_code != 401
    assert response.headers["x-request-id"]


def test_runner_authorization_passes_through_unchanged(client):
    # A runner-shaped credential is verified by the backend itself; had the proxy
    # replaced it with the owner token, the answer would not be this 401.
    response = client.get("/api/v1/hosts", headers={"Authorization": "Bearer lc_runner_invalid"})
    assert_error(response, 401, "UNAUTHENTICATED")
    assert response.json()["message"] == "Invalid or expired credential"


def test_enrollment_reaches_database_through_proxy(client):
    response = client.post("/api/v1/runners/runner-smoke/enrollment",
                           json={"enrollment_secret": UNKNOWN_ENROLLMENT_SECRET})
    # 501/503 would mean missing policy or database; 401 means the secret was looked up and not found.
    assert_error(response, 401, "UNAUTHENTICATED")
    assert response.headers["x-request-id"]


@pytest.mark.parametrize("port", [8000, 5432])
def test_internal_services_not_published(port):
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_owner_token_absent_from_every_response_kind(client):
    # The client fixture asserts on every response; this sweeps the remaining kinds.
    client.get("/assets/missing.js")
    client.get("/api/v1/does-not-exist")
    client.post("/api/v1/hosts", json={"name": "smoke"})
    client.get("/api/v1/me", headers={"Authorization": ""})
    client.options("/api/v1/hosts", headers={"Origin": ALLOWED_ORIGIN})
