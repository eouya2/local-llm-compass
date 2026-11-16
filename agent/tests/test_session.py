"""Client lifecycle over a fixture HTTP server, not product authentication proof."""
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from compass_agent.connection import AgentClient, ConnectionFailure
from compass_agent.session import run_session


@pytest.fixture
def endpoint():
    calls = []
    state = {"heartbeats": [200], "enrollment": 200}
    secret = "fixture-one-time-secret"
    token = "fixture-private-access-token"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(self.path)
            authorized = self.headers.get("Authorization") == "Bearer " + token
            response = [] if authorized else {
                "code": "UNAUTHENTICATED", "message": token,
                "request_id": "00000000-0000-4000-8000-000000000001"}
            data = json.dumps(response).encode()
            self.send_response(200 if authorized else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(self.path)
            if self.path.endswith("/enrollment"):
                code = state["enrollment"] if body == {"enrollment_secret": secret} else 401
                response = {"access_token": token, "token_type": "Bearer",
                            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
            else:
                code = state["heartbeats"].pop(0) if state["heartbeats"] else 200
                if self.headers.get("Authorization") != "Bearer " + token:
                    code = 401
                response = {"runner_id": "runner-1", "host_id": "host-1",
                            "kind": "agent", "state": "active",
                            "credential_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
            if code != 200:
                response = {"code": "NOT_IMPLEMENTED" if code == 501 else "UNAUTHENTICATED",
                            "message": token, "request_id": "00000000-0000-4000-8000-000000000001"}
            data = json.dumps(response).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = "http://127.0.0.1:" + str(server.server_port)
        try:
            yield url, state, calls, secret, token
        finally:
            server.shutdown()
            thread.join(timeout=5)


def client_for(endpoint):
    return AgentClient(endpoint[0], "host-1", "runner-1", allow_insecure_loopback=True)


def no_diagnostics():
    raise AssertionError("no diagnostic was requested")


def test_stopping_after_ack_closes_only_local_session(endpoint):
    client = client_for(endpoint)
    stop, events = threading.Event(), []

    def emit(event):
        events.append(event)
        if event["state"] == "connected":
            stop.set()

    assert run_session(client, endpoint[3], 20, diagnose=no_diagnostics, emit=emit, stop=stop) == 0
    assert [event["state"] for event in events] == ["connecting", "connected", "closed"]
    assert events[-1]["reason"] == "user_stop"
    assert all(event["server_offline_confirmed"] is False for event in events)
    assert all(event["execution_authorized"] is False for event in events)
    assert len(endpoint[2]) == 2
    with pytest.raises(ConnectionFailure):
        client.heartbeat()
    assert endpoint[4] not in json.dumps(events)


def test_revocation_ends_session_without_reenrollment_or_offline_claim(endpoint):
    endpoint[1]["heartbeats"] = [200, 401]
    events = []
    assert run_session(client_for(endpoint), endpoint[3], 0.001, diagnose=no_diagnostics,
                       emit=events.append) == 2
    assert [event["state"] for event in events] == ["connecting", "connected", "connection_failed"]
    assert events[-1]["http_status"] == 401
    assert events[-1]["server_offline_confirmed"] is False
    assert sum(path.endswith("/enrollment") for path in endpoint[2]) == 1
    assert endpoint[4] not in json.dumps(events)


def test_unimplemented_enrollment_never_emits_connected(endpoint):
    endpoint[1]["enrollment"] = 501
    events = []
    assert run_session(client_for(endpoint), endpoint[3], 20, diagnose=no_diagnostics,
                       emit=events.append) == 2
    assert [event["state"] for event in events] == ["connecting", "connection_failed"]
    assert events[-1]["http_status"] == 501
    assert len(endpoint[2]) == 1


def test_preexisting_stop_does_not_consume_enrollment_secret(endpoint):
    stop, events = threading.Event(), []
    stop.set()
    assert run_session(client_for(endpoint), endpoint[3], 20, diagnose=no_diagnostics,
                       emit=events.append, stop=stop) == 0
    assert events[-1]["reason"] == "user_stop"
    assert endpoint[2] == []


def test_cli_handshake_check_reads_stdin_and_never_prints_credentials(endpoint):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "compass_agent", "connect", "--server-url", endpoint[0],
         "--host-id", "host-1", "--runner-id", "runner-1", "--heartbeat-interval", "20",
         "--enrollment-secret-stdin", "--once", "--allow-insecure-loopback"],
        input=endpoint[3] + "\n", capture_output=True, text=True, timeout=10, check=False,
        env=dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUTF8="1"),
    )
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["state"] for event in events] == ["connecting", "connected", "closed"]
    assert events[-1]["reason"] == "check_complete"
    assert endpoint[3] not in result.stdout + result.stderr
    assert endpoint[4] not in result.stdout + result.stderr


@pytest.mark.parametrize("interval", [0, -1, True, float("inf"), float("nan"), 1e300])
def test_invalid_interval_does_not_consume_enrollment(endpoint, interval):
    events = []
    assert run_session(client_for(endpoint), endpoint[3], interval, diagnose=no_diagnostics,
                       emit=events.append) == 2
    assert [event["state"] for event in events] == ["connection_failed"]
    assert events[0]["reason"] == "invalid_configuration"
    assert endpoint[2] == []
