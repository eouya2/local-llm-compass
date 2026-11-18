"""D3 diagnostics over a loopback fixture server, not product authentication proof."""
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent import connection
from compass_agent.connection import AgentClient
from compass_agent.session import run_session


TOKEN = "fixture-diagnostics-token"
SECRET = "fixture-diagnostics-secret"
PRIVATE = "/private/detector/path"
DIAGNOSTICS = "/api/v1/hosts/host-1/diagnostics"


def diagnostic(identifier="diag-1", status="queued", report_id=None, host_id="host-1"):
    return {"diagnostic_id": identifier, "host_id": host_id, "status": status, "report_id": report_id}


def report(report_id="report-1"):
    return {"schema_version": "0.1.0", "report_id": report_id, "created_at": "2026-11-13T00:00:00Z",
            "label": "detected-fixture"}


def error(code):
    return {"code": code, "message": TOKEN + PRIVATE, "request_id": str(uuid.uuid4()), "details": []}


@pytest.fixture
def server():
    """Scripted replies per operation; defaults answer like the backend for valid requests."""
    state = SimpleNamespace(requests=[], replies={key: deque() for key in
                                                  ("heartbeat", "list", "event", "upload")})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, payload=None, body=None, headers=None):
            data = json.dumps(payload).encode() if body is None else body
            self.send_response(status)
            for key, value in headers or [("Content-Type", "application/json"),
                                          ("Content-Length", str(len(data)))]:
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def handle_request(self, method):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw) if raw else None
            state.requests.append(SimpleNamespace(method=method, path=self.path,
                                                  headers=dict(self.headers), body=body))
            if self.path.endswith("/enrollment"):
                return self.reply(200, {"access_token": TOKEN, "token_type": "Bearer", "expires_at": (
                    datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()})
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.reply(401, error("UNAUTHENTICATED"))
            if self.path.endswith("/heartbeat"):
                kind, default = "heartbeat", (200, {"runner_id": "runner-1", "host_id": "host-1",
                                                    "kind": "agent", "state": "active",
                                                    "credential_expires_at": (datetime.now(timezone.utc) +
                                                                              timedelta(hours=1)).isoformat()})
            elif method == "GET":
                kind, default = "list", (200, [])
            elif self.path.endswith("/events"):
                identifier = self.path.split("/")[-2]
                kind, default = "event", (200, diagnostic(identifier, body["status"]))
            else:
                kind, default = "upload", (201, {"diagnostic_id": body["diagnostic_id"],
                                                 "report_id": body["report"]["report_id"], "host_id": "host-1",
                                                 "received_at": "2026-11-13T00:00:01.5Z"})
            queued = state.replies[kind]
            reply = queued.popleft() if queued else {}
            self.reply(reply.get("status", default[0]), reply["payload"] if "payload" in reply else default[1],
                       reply.get("body"), reply.get("headers"))

        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        state.url = "http://127.0.0.1:" + str(http.server_port)
        try:
            yield state
        finally:
            http.shutdown()
            thread.join(timeout=5)


def session(server, diagnose, *, until=None, interval=0.001):
    """Run until an event matching ``until`` or a session-ending failure; return exit code and events."""
    stop, events = threading.Event(), []

    def emit(event):
        events.append(event)
        if until is not None and until(event):
            stop.set()

    client = AgentClient(server.url, "host-1", "runner-1", allow_insecure_loopback=True)
    code = run_session(client, SECRET, interval, diagnose=diagnose, emit=emit, stop=stop)
    rendered = json.dumps(events)
    assert TOKEN not in rendered and SECRET not in rendered and PRIVATE not in rendered
    return code, events


def operations(server):
    return [(item.method, re.sub(r"\?.*", "", item.path)) for item in server.requests
            if not item.path.endswith(("/enrollment", "/heartbeat"))]


def failed_events(server):
    return [item.body for item in server.requests if item.path.endswith("/events")
            and item.body["status"] == "failed"]


def uploads(server):
    return [item for item in server.requests if item.path.split("?")[0].endswith("/capabilities")]


def test_queued_diagnostic_is_detected_uploaded_once(server):
    server.replies["list"].extend([
        {"payload": [diagnostic("diag-0", "succeeded", "old-report"), diagnostic("diag-1")]},
        {"payload": [diagnostic("diag-1", "succeeded", "report-1")]},
    ])
    calls = []

    def diagnose():
        calls.append(1)
        return report()

    code, events = session(server, diagnose, until=lambda event: event["state"] == "connected"
                           and len(calls) == 1 and len(server.requests) > 5)
    assert code == 0 and calls == [1]
    assert operations(server)[:3] == [
        ("GET", DIAGNOSTICS), ("POST", DIAGNOSTICS + "/diag-1/events"), ("POST", "/api/v1/hosts/host-1/capabilities")]
    listing, running, upload = [item for item in server.requests
                                if not item.path.endswith(("/enrollment", "/heartbeat"))][:3]
    assert listing.path == DIAGNOSTICS + "?status=queued&limit=100" and listing.body is None
    assert upload.path == "/api/v1/hosts/host-1/capabilities?response=receipt"
    assert "Idempotency-Key" not in listing.headers
    assert running.body == {"status": "running", "error_code": None}
    assert upload.body == {"diagnostic_id": "diag-1", "report": report()}
    for item in (running, upload):
        assert item.headers["Authorization"] == "Bearer " + TOKEN
        assert re.fullmatch(r"[A-Za-z0-9_-]{16,128}", item.headers["Idempotency-Key"])
    assert running.headers["Idempotency-Key"] != upload.headers["Idempotency-Key"]
    states = [(event["state"], event.get("diagnostic_id")) for event in events]
    assert states[:4] == [("connecting", None), ("connected", None), ("running", "diag-1"), ("uploaded", "diag-1")]
    assert failed_events(server) == []


def test_no_pending_diagnostic_never_runs_detector(server):
    server.replies["list"].append({"payload": [diagnostic("diag-1", "cancelled"), diagnostic("diag-2", "running")]})
    code, events = session(server, lambda: pytest.fail("detector must not run"),
                           until=lambda event: event["state"] == "connected" and len(server.requests) > 4)
    assert code == 0
    assert {operation for operation in operations(server)} == {("GET", DIAGNOSTICS)}
    assert all(event["schema_version"] == "agent-connection-v1" for event in events)


def test_full_page_continues_after_last_identifier(server):
    first = [diagnostic("diag-%03d" % index, "succeeded", "r%03d" % index) for index in range(100)]
    server.replies["list"].extend([{"payload": first}, {"payload": [diagnostic("diag-zzz")]}])
    code, _ = session(server, report, until=lambda event: event["state"] == "uploaded")
    assert code == 0
    paths = [item.path for item in server.requests if item.method == "GET"]
    assert paths[:2] == [DIAGNOSTICS + "?status=queued&limit=100",
                         DIAGNOSTICS + "?status=queued&limit=100&after_id=diag-099"]


@pytest.mark.parametrize("status,wire,error_code", [
    (400, "INVALID_REQUEST", "REPORT_REJECTED"), (409, "CONFLICT", "REPORT_CONFLICT"),
    (503, "UNAVAILABLE", "UPLOAD_FAILED"),
])
def test_rejected_upload_reports_failed_event_and_session_continues(server, status, wire, error_code):
    server.replies["list"].append({"payload": [diagnostic()]})
    server.replies["upload"].append({"status": status, "payload": error(wire)})
    seen = []
    code, events = session(server, report, until=lambda event: seen.append(event["state"])
                           or (event["state"] == "connected" and "failed" in seen))
    assert code == 0
    assert failed_events(server) == [{"status": "failed", "error_code": error_code}]
    failed = next(event for event in events if event["state"] == "failed")
    assert failed["http_status"] == status
    assert sum(event["state"] == "connected" for event in events) >= 2


def test_detector_exception_is_sanitized_failed_event(server):
    server.replies["list"].append({"payload": [diagnostic()]})

    def diagnose():
        raise OSError(PRIVATE + " " + TOKEN)

    code, events = session(server, diagnose, until=lambda event: event["state"] == "failed")
    assert code == 0
    assert failed_events(server) == [{"status": "failed", "error_code": "DETECTOR_FAILED"}]
    assert not uploads(server)
    assert PRIVATE not in json.dumps([item.body for item in server.requests])
    assert events[-2]["reason"] == "detector_failed"


@pytest.mark.parametrize("value,code", [
    ({"report_id": "r", "value": float("nan")}, "REPORT_INVALID"),
    ({"created_at": "2026-11-13T00:00:00Z"}, "REPORT_INVALID"),
    ({"report_id": "r", "padding": "x" * (1024 * 1024)}, "REPORT_TOO_LARGE"),
])
def test_unsendable_report_is_never_uploaded(server, value, code):
    server.replies["list"].append({"payload": [diagnostic()]})
    session(server, lambda: value, until=lambda event: event["state"] == "failed")
    assert failed_events(server) == [{"status": "failed", "error_code": code}]
    assert not uploads(server)


@pytest.mark.parametrize("operation", ["list", "event", "upload"])
def test_revoked_credential_ends_session_without_further_requests(server, operation):
    revoked = {"status": 401, "payload": error("UNAUTHENTICATED")}
    server.replies["list"].append(revoked if operation == "list" else {"payload": [diagnostic()]})
    if operation != "list":
        server.replies[operation].append(revoked)
    code, events = session(server, report)
    assert code == 2
    assert events[-1]["state"] == "connection_failed"
    assert events[-1]["reason"] == "auth_required" and events[-1]["http_status"] == 401
    last = {"list": ("GET", DIAGNOSTICS), "event": ("POST", DIAGNOSTICS + "/diag-1/events"),
            "upload": ("POST", "/api/v1/hosts/host-1/capabilities")}[operation]
    assert operations(server)[-1] == last and len(server.requests) == 2 + len(operations(server))
    assert failed_events(server) == []


def test_credential_expiring_before_upload_ends_session_without_request(server, monkeypatch):
    server.replies["list"].append({"payload": [diagnostic()]})
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(connection, "_utcnow", lambda: clock[0])

    def diagnose():
        clock[0] += timedelta(hours=2)
        return report()

    code, events = session(server, diagnose)
    assert code == 2 and events[-1]["reason"] == "credential_expired"
    assert not uploads(server)


@pytest.mark.parametrize("reply,reason", [
    ({"body": b"[" * 17 + b"]" * 17}, "invalid_response"),
    ({"body": b"[]", "headers": [("Content-Type", "application/json"), ("Content-Length", "99999999")]},
     "response_too_large"),
    ({"payload": [{"diagnostic_id": "x" * 70000}]}, "response_too_large"),
    ({"payload": [diagnostic(host_id="host-2")]}, "invalid_response"),
    ({"payload": [dict(diagnostic(), extra=True)]}, "invalid_response"),
    ({"payload": [diagnostic(status=["queued"])]}, "invalid_response"),
    ({"payload": [diagnostic(), diagnostic()]}, "invalid_response"),
    ({"payload": {"items": []}}, "invalid_response"),
    ({"status": 302, "payload": [], "headers": [("Location", "http://127.0.0.1:9/"),
                                                ("Content-Type", "application/json"), ("Content-Length", "2")]},
     "redirect_refused"),
])
def test_malformed_or_oversized_listing_ends_session(server, reply, reason):
    server.replies["list"].append(reply)
    code, events = session(server, lambda: pytest.fail("detector must not run"))
    assert code == 2 and events[-1]["reason"] == reason
    assert not [item for item in server.requests if item.method == "POST" and "/hosts/" in item.path]


@pytest.mark.parametrize("reply", [
    {"status": 200, "payload": {}},
    {"status": 201, "payload": {"diagnostic_id": "diag-1", "report_id": "other", "host_id": "host-1",
                                "received_at": "2026-11-13T00:00:01Z"}},
    {"status": 201, "payload": {"diagnostic_id": "diag-1", "report_id": "report-1", "host_id": "host-1",
                                "received_at": "yesterday"}},
    {"status": 201, "payload": {"diagnostic_id": "diag-1", "report_id": "report-1", "report": report(),
                                "host_id": "host-1", "received_at": "2026-11-13T00:00:01Z"}},
    {"status": 201, "body": b"{}", "headers": [("Content-Type", "application/json"),
                                               ("Content-Length", str(64 * 1024 + 1))]},
])
def test_malformed_upload_response_is_failed_event(server, reply):
    server.replies["list"].append({"payload": [diagnostic()]})
    server.replies["upload"].append(reply)
    code, events = session(server, report, until=lambda event: event["state"] == "failed")
    assert code == 0
    assert failed_events(server) == [{"status": "failed", "error_code": "UPLOAD_FAILED"}]


def test_refused_start_is_skipped_and_not_retried_in_session(server):
    server.replies["list"].extend([{"payload": [diagnostic()]}, {"payload": [diagnostic()]}])
    server.replies["event"].append({"status": 409, "payload": error("CONFLICT")})
    code, events = session(server, lambda: pytest.fail("detector must not run"),
                           until=lambda event: event["state"] == "connected" and len(server.requests) > 6)
    assert code == 0
    assert [event["state"] for event in events if "diagnostic_id" in event] == ["skipped"]
    assert sum(item.path.endswith("/events") for item in server.requests) == 1


def test_unacknowledged_failure_is_reported_locally(server):
    server.replies["list"].append({"payload": [diagnostic()]})
    server.replies["upload"].append({"status": 409, "payload": error("CONFLICT")})
    server.replies["event"].extend([{"status": 200, "payload": diagnostic(status="running")},
                                    {"status": 409, "payload": error("CONFLICT")}])
    code, events = session(server, report, until=lambda event: event["state"] == "failure_unreported")
    assert code == 0 and events[-2]["reason"] == "conflict"


def test_cli_connect_serves_diagnostic_with_real_detector(server, tmp_path):
    server.replies["list"].append({"payload": [diagnostic()]})
    server.replies["heartbeat"].extend([{}, {"status": 401, "payload": error("UNAUTHENTICATED")}])
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "compass_agent", "connect", "--server-url", server.url,
         "--host-id", "host-1", "--runner-id", "runner-1", "--heartbeat-interval", "0.01",
         "--enrollment-secret-stdin", "--allow-insecure-loopback",
         "--fastfetch", str(tmp_path / "missing-fastfetch"), "--detect-timeout", "5"],
        input=SECRET + "\n", capture_output=True, text=True, timeout=120, check=False,
        env=dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUTF8="1"),
    )
    assert result.returncode == 2, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["state"] for event in events] == [
        "connecting", "connected", "running", "uploaded", "connection_failed"]
    upload = uploads(server)[0]
    uploaded = upload.body["report"]
    assert uploaded["schema_version"] == "0.2.0"
    assert any(item["code"] == "command_unavailable" for item in uploaded["errors"])
    for sensitive in (SECRET, TOKEN, str(tmp_path)):
        assert sensitive not in result.stdout + result.stderr
