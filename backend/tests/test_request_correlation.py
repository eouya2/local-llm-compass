import json
import logging

from fastapi.testclient import TestClient
import pytest

from app import access_log, app, mask_sensitive

NGINX_ID = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"  # nginx $request_id: 32 hex digits


@pytest.fixture
def logged(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(json.loads(record.getMessage()))
    access_log.addHandler(handler)
    yield records
    access_log.removeHandler(handler)


def test_proxy_request_id_reaches_response_error_body_and_access_log(logged):
    response = TestClient(app).get("/api/v1/jobs", headers={"X-Request-ID": NGINX_ID})
    expected = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    assert response.status_code == 401
    assert response.headers["X-Request-ID"] == expected == response.json()["request_id"]
    assert logged[-1] == {"event": "http_request", "request_id": expected, "method": "GET",
                          "path": "/api/v1/jobs", "status": 401, "duration_ms": logged[-1]["duration_ms"]}


@pytest.mark.parametrize("value", ["not-a-uuid", "x" * 37, "' OR 1=1 --", "urn:uuid:0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"])
def test_untrusted_request_ids_are_replaced(logged, value):
    response = TestClient(app).get("/health", headers={"X-Request-ID": value})
    assert value not in response.headers["X-Request-ID"]
    assert logged[-1]["request_id"] == response.headers["X-Request-ID"]


    TestClient(app, raise_server_exceptions=False).get(
        "/agent/wheels/lc_enroll_SECRETVALUE123/Users/alice/x.whl?code=lc_install_ABC&q=1")
    line = json.dumps(logged[-1])
    assert logged[-1]["path"] == "/agent/wheels/lc_enroll_[REDACTED]/Users/[USER]/x.whl"
    assert "SECRETVALUE" not in line and "lc_install_ABC" not in line and "alice" not in line


@pytest.mark.parametrize("text,masked", [
    ("Authorization: Bearer abc.def-123", "Authorization: Bearer [REDACTED]"),
    ("token hf_AbCdEfGhIjKlMnOp", "token hf_[REDACTED]"),
    ("/home/bob/.cache/x and C:\\Users\\Carol\\AppData", "/home/[USER]/.cache/x and C:\\Users\\[USER]\\AppData"),
    ("lc_runner_a-b_c", "lc_runner_[REDACTED]"),
    ("/api/v1/jobs/job_0123/events", "/api/v1/jobs/job_0123/events"),
])
def test_mask_sensitive(text, masked):
    assert mask_sensitive(text) == masked


def test_failed_request_is_logged_as_500(logged, monkeypatch):
    import app as module

    def broken():
        raise RuntimeError("private detail")
    monkeypatch.setattr(module.database, "is_ready", broken)
    response = TestClient(app, raise_server_exceptions=False).get("/health/ready")
    assert response.status_code == 500
    assert logged[-1]["status"] == 500 and logged[-1]["path"] == "/health/ready"
