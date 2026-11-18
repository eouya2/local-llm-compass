"""Loopback protocol fixtures, not verification of real product authentication."""
import json
import re
import socket
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from compass_agent import connection
from compass_agent.connection import AgentClient, ConnectionFailure


TOKEN = "fixture-token.not-product-auth+/_~=="
SECRET = "fixture-secret-not-product-enrollment"


def credential(**overrides):
    value = {"access_token": TOKEN, "token_type": "Bearer",
             "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    value.update(overrides)
    return value


def runner(**overrides):
    value = {"host_id": "host-1", "runner_id": "runner-1", "kind": "agent", "state": "active",
             "credential_expires_at": "2099-01-01T00:00:00Z"}
    value.update(overrides)
    return value


def error_payload(code):
    return {"code": code, "message": SECRET + TOKEN + "/private/server/path",
            "request_id": str(uuid.uuid4()), "details": []}


@pytest.fixture
def endpoint():
    servers = []

    def start(*replies):
        state = SimpleNamespace(replies=deque(replies), requests=[])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                state.requests.append({"path": self.path, "headers": dict(self.headers), "body": raw})
                reply = state.replies.popleft() if state.replies else {"status": 500, "payload": {}}
                time.sleep(reply.get("delay", 0))
                if reply.get("disconnect"):
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if reply.get("header_chunks"):
                    try:
                        for chunk in reply["header_chunks"]:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            time.sleep(reply.get("chunk_delay", 0))
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                body = reply.get("body")
                if body is None:
                    body = json.dumps(reply.get("payload", {})).encode("utf-8")
                try:
                    self.send_response(reply.get("status", 200))
                    for key, value in reply.get("headers", [("Content-Type", "application/json")]):
                        self.send_header(key, value)
                    if not reply.get("omit_length"):
                        self.send_header("Content-Length", str(reply.get("length", len(body))))
                    self.end_headers()
                    if reply.get("chunks"):
                        for chunk in reply["chunks"]:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            time.sleep(reply.get("chunk_delay", 0))
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            do_GET = do_POST

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        servers.append((server, thread))
        state.url = "http://127.0.0.1:" + str(server.server_port)
        return state

    yield start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def client_at(server, **kwargs):
    return AgentClient(server.url, "host-1", "runner-1", allow_insecure_loopback=True, **kwargs)


def assert_failure(code, action, status=None):
    with pytest.raises(ConnectionFailure) as caught:
        action()
    assert caught.value.code == code
    assert caught.value.http_status == status
    rendered = str(caught.value) + repr(caught.value)
    for sensitive in (TOKEN, SECRET, "/private", "enrollment_secret", "Authorization"):
        assert sensitive not in rendered
    return caught.value


def test_actual_exchange_keeps_credential_at_boundary(endpoint, monkeypatch, tmp_path, capsys):
    trap = endpoint()
    target = endpoint({"payload": credential()}, {"payload": runner()}, {"payload": runner()})
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, trap.url)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine 127.0.0.1 login injected-user password injected-password\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NETRC", str(netrc))
    client = client_at(target)
    assert client.enroll(SECRET) is None
    assert client.expires_at.tzinfo is not None
    assert TOKEN not in repr(client) and SECRET not in repr(client)
    assert client.heartbeat() == runner()
    assert client.heartbeat("0.2.0") == runner()
    client.close()
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)
    assert_failure("enrollment_already_attempted", lambda: client.enroll(SECRET))
    assert trap.requests == []
    assert len(target.requests) == 3
    enroll, first, second = target.requests
    assert enroll["path"] == "/api/v1/runners/runner-1/enrollment"
    assert json.loads(enroll["body"]) == {"enrollment_secret": SECRET}
    assert "Authorization" not in enroll["headers"]
    assert "Idempotency-Key" not in enroll["headers"]
    for item, version in ((first, "0.1.0"), (second, "0.2.0")):
        assert item["path"] == "/api/v1/runners/runner-1/heartbeat"
        assert json.loads(item["body"]) == {"version": version}
        assert item["headers"]["Authorization"] == "Bearer " + TOKEN
        assert re.fullmatch(r"[A-Za-z0-9_-]{16,128}", item["headers"]["Idempotency-Key"])
        assert SECRET not in repr(item)
    ids = [item["headers"]["X-Request-ID"] for item in target.requests]
    assert len(set(ids)) == 3
    assert all(str(uuid.UUID(value)) == value for value in ids)
    assert first["headers"]["Idempotency-Key"] != second["headers"]["Idempotency-Key"]
    assert list(tmp_path.iterdir()) == [netrc]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("url", [
    "http://localhost", "http://127.0.0.2", "http://0.0.0.0", "http://[::]",
    "http://2130706433", "http://127.1", "http://127.0.0.1.example.com",
    "https://name:password@example.com", "https://example.com/api", "https://example.com?",
    "https://example.com#", "https://example.com?token=" + TOKEN, "https://example.com/#x",
    "https://example.com\\evil", " https://example.com", "https://example.com\n",
    "https://example.com:", "https://example.com:0", "https://example.com:65536",
    "https://[::1]junk", "https://[fe80::1%25eth0]", "https://example..com",
    "https://example.com..", "file:///tmp/private", "https:///missing", "//example.com", None,
])
def test_rejects_unsafe_origins(url):
    assert_failure("invalid_configuration", lambda: AgentClient(
        url, "host-1", "runner-1", allow_insecure_loopback=True))


def test_http_requires_explicit_literal_loopback_opt_in():
    for url in ("http://127.0.0.1", "http://[::1]"):
        assert_failure("invalid_configuration", lambda: AgentClient(url, "host-1", "runner-1"))
        AgentClient(url, "host-1", "runner-1", allow_insecure_loopback=True).close()
    AgentClient("https://example.com:443/", "host-1", "runner-1").close()


@pytest.mark.parametrize("identifier", ["", "x/y", "../x", "x?y", "x\n", "-x", "é", "a" * 129, None])
def test_identifiers_follow_backend_grammar(identifier):
    assert_failure("invalid_configuration", lambda: AgentClient("https://example.com", identifier, "runner-1"))
    assert_failure("invalid_configuration", lambda: AgentClient("https://example.com", "host-1", identifier))


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "10", None])
def test_rejects_unbounded_timeout(timeout):
    assert_failure("invalid_configuration", lambda: AgentClient(
        "https://example.com", "host-1", "runner-1", timeout=timeout))


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("authenticated", [False, True])
def test_redirect_never_receives_secret_or_token(endpoint, status, authenticated):
    trap = endpoint({"payload": credential()})
    redirect = {"status": status, "headers": [("Location", trap.url + "/private")], "body": b""}
    target = endpoint(*([{"payload": credential()}, redirect] if authenticated else [redirect]))
    client = client_at(target)
    if authenticated:
        client.enroll(SECRET)
        action = client.heartbeat
    else:
        def action():
            return client.enroll(SECRET)
    assert_failure("redirect_refused", action, status)
    assert trap.requests == []
    assert len(target.requests) == (2 if authenticated else 1)
    assert client.expires_at is None


@pytest.mark.parametrize("status,wire_code,local_code", [
    (400, "INVALID_REQUEST", "invalid_request"), (401, "UNAUTHENTICATED", "auth_required"),
    (403, "FORBIDDEN", "forbidden"), (404, "NOT_FOUND", "not_found"),
    (409, "CONFLICT", "conflict"), (501, "NOT_IMPLEMENTED", "not_implemented"),
    (503, "UNAVAILABLE", "unavailable"),
])
@pytest.mark.parametrize("authenticated", [False, True])
def test_backend_failure_is_not_success_or_retry(endpoint, status, wire_code, local_code, authenticated):
    failure = {"status": status, "payload": error_payload(wire_code)}
    target = endpoint(*([{"payload": credential()}, failure] if authenticated else [failure]))
    client = client_at(target)
    if authenticated:
        client.enroll(SECRET)
        action = client.heartbeat
    else:
        def action():
            return client.enroll(SECRET)
    assert_failure(local_code, action, status)
    if authenticated and status == 503:
        # A transient 503 says nothing about the credential: it is kept for a later reconnect.
        assert client.expires_at is not None
        assert len(target.requests) == 2
        return
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)
    assert_failure("enrollment_already_attempted", lambda: client.enroll(SECRET))
    assert len(target.requests) == (2 if authenticated else 1)


@pytest.mark.parametrize("body", [
    b'{"access_token":"a","access_token":"b","token_type":"Bearer","expires_at":"2099-01-01T00:00:00Z"}',
    b'{"x": NaN}', b'{"x": Infinity}', b'{"x": -Infinity}', b'{"x": 1e999}',
    b'\xff', b'{} trailing', b'null', b'[]', b'{', b'\xef\xbb\xbf{}',
    b'[' * 20 + b'0' + b']' * 20,
])
def test_malformed_json_never_creates_credential(endpoint, body):
    target = endpoint({"body": body})
    client = client_at(target)
    assert_failure("invalid_response", lambda: client.enroll(SECRET), 200)
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)
    assert len(target.requests) == 1


@pytest.mark.parametrize("payload", [
    {}, {"access_token": TOKEN}, credential(extra="forbidden"), credential(access_token=42),
    credential(access_token=""), credential(access_token="a\r\nInjected: value"),
    credential(access_token="a b"), credential(access_token="é"), credential(access_token="=abc"),
    credential(access_token="a=b"), credential(access_token="a" * 4097),
    credential(token_type="bearer"), credential(token_type="Basic"),
    credential(expires_at="2099-01-01T00:00:00"), credential(expires_at="tomorrow"),
    credential(expires_at="2099-01-01T00:00:00+00:99"), credential(expires_at=None),
])
def test_invalid_credential_schema_never_authenticates(endpoint, payload):
    target = endpoint({"payload": payload})
    client = client_at(target)
    assert_failure("invalid_response", lambda: client.enroll(SECRET), 200)
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)


@pytest.mark.parametrize("reply,code", [
    ({"headers": []}, "invalid_response"),
    ({"headers": [("Content-Type", "text/html")]}, "invalid_response"),
    ({"headers": [("Content-Type", "application/json; charset=latin-1")]}, "invalid_response"),
    ({"headers": [("Content-Type", "application/json"), ("Content-Type", "application/json")]}, "invalid_response"),
    ({"headers": [("Content-Type", "application/json"), ("Content-Encoding", "gzip")]}, "invalid_response"),
    ({"headers": [("Content-Type", "application/json"), ("Content-Length", "2")]}, "invalid_response"),
    ({"headers": [("Content-Type", "application/json"), ("Transfer-Encoding", "chunked")]}, "invalid_response"),
    ({"length": 65537, "body": b"{}"}, "response_too_large"),
    ({"omit_length": True, "body": b" " * 65537}, "response_too_large"),
    ({"length": 100, "body": b"{}"}, "transport_disconnected"),
])
def test_response_contract_and_size_bounds(endpoint, reply, code):
    target = endpoint(dict({"payload": credential()}, **reply))
    client = client_at(target)
    assert_failure(code, lambda: client.enroll(SECRET), 200)
    assert client.expires_at is None


def test_chunked_response_size_is_bounded(endpoint):
    chunk = b"x" * 65537
    body = ("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n0\r\n\r\n"
    target = endpoint({"body": body, "omit_length": True,
                       "headers": [("Content-Type", "application/json"), ("Transfer-Encoding", "chunked")]})
    assert_failure("response_too_large", lambda: client_at(target).enroll(SECRET), 200)


@pytest.mark.parametrize("status", [201, 202, 204, 500])
def test_uncontracted_status_cannot_succeed(endpoint, status):
    target = endpoint({"status": status, "payload": credential()})
    assert_failure("unexpected_status", lambda: client_at(target).enroll(SECRET), status)


def test_error_payload_must_match_status_contract(endpoint):
    target = endpoint({"status": 501, "payload": error_payload("UNAVAILABLE")})
    assert_failure("invalid_response", lambda: client_at(target).enroll(SECRET), 501)


@pytest.mark.parametrize("updates,code", [
    ({"host_id": "other-host"}, "runner_mismatch"),
    ({"runner_id": "other-runner"}, "runner_mismatch"),
    ({"kind": "worker"}, "runner_mismatch"),
    ({"state": "pending"}, "runner_inactive"),
    ({"state": "offline"}, "runner_inactive"),
    ({"state": "revoked"}, "runner_revoked"),
    ({"state": "online"}, "invalid_response"),
    ({"state": []}, "invalid_response"),
    ({"host_id": "bad/id"}, "invalid_response"),
    ({"extra": "forbidden"}, "invalid_response"),
])
def test_only_matching_active_agent_is_connected(endpoint, updates, code):
    target = endpoint({"payload": credential()}, {"payload": runner(**updates)})
    client = client_at(target)
    client.enroll(SECRET)
    assert_failure(code, client.heartbeat, 200)
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)
    assert len(target.requests) == 2


def test_expired_enrollment_is_rejected(endpoint):
    target = endpoint({"payload": credential(expires_at="2000-01-01T00:00:00Z")})
    client = client_at(target)
    assert_failure("credential_expired", lambda: client.enroll(SECRET), 200)
    assert client.expires_at is None
    assert_failure("auth_required", client.heartbeat)


def test_expiry_prevents_network_request(endpoint, monkeypatch):
    target = endpoint({"payload": credential()})
    client = client_at(target)
    client.enroll(SECRET)
    expires_at = client.expires_at
    monkeypatch.setattr(connection, "_utcnow", lambda: expires_at)
    assert_failure("credential_expired", client.heartbeat)
    assert client.expires_at is None
    assert len(target.requests) == 1


def test_expiry_during_response_cannot_mark_connected(endpoint, monkeypatch):
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    target = endpoint({"payload": credential(expires_at=expiry.isoformat())},
                      {"payload": runner(credential_expires_at=expiry.isoformat())})
    client = client_at(target)
    client.enroll(SECRET)
    stamps = iter([expiry - timedelta(seconds=1), expiry])
    monkeypatch.setattr(connection, "_utcnow", lambda: next(stamps))
    assert_failure("credential_expired", client.heartbeat, 200)
    assert client.expires_at is None
    assert len(target.requests) == 2


def test_missing_credential_never_sends(endpoint):
    target = endpoint()
    client = client_at(target)
    assert_failure("auth_required", client.heartbeat)
    client.close()
    client.close()
    assert_failure("auth_required", client.heartbeat)
    assert target.requests == []


@pytest.mark.parametrize("reply,code", [({"disconnect": True}, "transport_disconnected"),
                                         ({"delay": 0.15, "payload": credential()}, "timeout")])
def test_transport_failures_are_sanitized_and_never_retried(endpoint, reply, code):
    target = endpoint(reply)
    client = client_at(target, timeout=0.05)
    assert_failure(code, lambda: client.enroll(SECRET))
    assert client.expires_at is None
    assert_failure("enrollment_already_attempted", lambda: client.enroll(SECRET))
    assert len(target.requests) == 1


def test_body_trickle_has_overall_deadline(endpoint):
    target = endpoint({"omit_length": True, "chunks": [b" "] * 20, "chunk_delay": 0.02})
    client = client_at(target, timeout=0.08)
    assert_failure("timeout", lambda: client.enroll(SECRET), 200)
    assert client.expires_at is None


def test_exception_constructor_does_not_render_arbitrary_input():
    failure = ConnectionFailure(SECRET + TOKEN + "/private", SECRET)
    assert failure.code == "connection_failed"
    assert failure.http_status is None
    assert SECRET not in repr(failure) and TOKEN not in str(failure)


def test_header_trickle_is_interrupted_by_overall_deadline(endpoint):
    target = endpoint({"header_chunks": [b"HTTP/1.0 200 OK\r\nX-Trickle: "] + [b"x"] * 100,
                       "chunk_delay": 0.02})
    started = time.monotonic()
    with pytest.raises(ConnectionFailure) as caught:
        client_at(target, timeout=0.08).enroll(SECRET)
    assert caught.value.code == "timeout"
    assert caught.value.http_status in (None, 200)
    # Without the watchdog, a peer sending each byte before the socket's
    # inactivity timeout would hold getresponse for the whole two seconds.
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("secret", ["", "   ", "x" * 4097, None, 42])
def test_invalid_enrollment_input_never_leaves_process(endpoint, secret):
    target = endpoint()
    client = client_at(target)
    assert_failure("invalid_secret", lambda: client.enroll(secret))
    assert client.expires_at is None
    assert target.requests == []


def test_invalid_version_never_sends_heartbeat(endpoint):
    target = endpoint({"payload": credential()})
    client = client_at(target)
    client.enroll(SECRET)
    assert_failure("invalid_version", lambda: client.heartbeat(""))
    assert len(target.requests) == 1
    client.close()


def test_chunked_valid_response_and_timezone_offset(endpoint):
    payload = json.dumps(credential(expires_at="2099-01-01T03:00:00+03:00")).encode()
    body = ("%x\r\n" % len(payload)).encode() + payload + b"\r\n0\r\n\r\n"
    target = endpoint({"body": body, "omit_length": True,
                       "headers": [("Content-Type", 'application/json; charset="UTF-8"'),
                                   ("Transfer-Encoding", "chunked")]})
    client = client_at(target)
    client.enroll(SECRET)
    assert client.expires_at == datetime(2099, 1, 1, tzinfo=timezone.utc)
    client.close()


@pytest.mark.parametrize("headers", [
    [("Content-Type", "application/json"), ("X-Request-ID", "not-a-uuid")],
    [("Content-Type", "application/json"), ("X-Request-ID", str(uuid.uuid4())),
     ("X-Request-ID", str(uuid.uuid4()))],
])
def test_invalid_response_request_id_is_rejected(endpoint, headers):
    target = endpoint({"payload": credential(), "headers": headers})
    assert_failure("invalid_response", lambda: client_at(target).enroll(SECRET), 200)


def test_service_resume_renews_only_after_authenticated_heartbeat(endpoint, monkeypatch):
    target = endpoint({"payload": runner()})
    client = client_at(target)
    saved = credential()
    client.resume(saved)
    assert client.credential() == saved
    client.heartbeat()
    assert [request["path"] for request in target.requests] == ["/api/v1/runners/runner-1/heartbeat"]
    monkeypatch.setattr(connection, "_utcnow", lambda: client.expires_at)
    assert_failure("credential_expired", client.credential)
    assert client.expires_at is None


def test_renewal_allows_requests_after_original_deadline(endpoint, monkeypatch):
    original = datetime.now(timezone.utc) + timedelta(minutes=1)
    renewed = original + timedelta(hours=1)
    target = endpoint({"payload": credential(expires_at=original.isoformat())},
                      {"payload": runner(credential_expires_at=renewed.isoformat())},
                      {"payload": runner(credential_expires_at=renewed.isoformat())})
    client = client_at(target)
    client.enroll(SECRET)
    client.heartbeat()
    monkeypatch.setattr(connection, "_utcnow", lambda: original + timedelta(seconds=1))
    client.heartbeat()
    assert client.expires_at == renewed
    assert client.credential()["access_token"] == TOKEN


@pytest.mark.parametrize("expiry", ["not-a-date", "2099-01-01T00:00:00", "2000-01-01T00:00:00Z", None])
def test_invalid_renewal_drops_credential(endpoint, expiry):
    target = endpoint({"payload": credential()}, {"payload": runner(credential_expires_at=expiry)})
    client = client_at(target)
    client.enroll(SECRET)
    with pytest.raises(ConnectionFailure):
        client.heartbeat()
    assert client.expires_at is None
    assert_failure("auth_required", client.credential)


@pytest.mark.parametrize("reply,limit,code,status", [
    ({"status": 302, "body": b"", "headers": [("Location", "https://untrusted.invalid")]}, 20, "redirect_refused", 302),
    ({"status": 401, "body": b"denied"}, 20, "auth_required", 401),
    ({"body": b"x" * 21}, 20, "response_too_large", 200),
    ({"body": b"ok", "delay": 0.15}, 20, "timeout", None),
])
def test_dataset_raw_download_bounds_and_auth(endpoint, reply, limit, code, status):
    target = endpoint(reply)
    client = client_at(target, timeout=0.05)
    client.resume(credential())
    assert_failure(code, lambda: client.fetch_dataset_file("job-1", "lease-1", "train.jsonl", limit), status)
    if status == 401:
        assert client.expires_at is None
    assert len(target.requests) == 1


@pytest.mark.parametrize("reply,code,status", [
    ({"disconnect": True}, "transport_disconnected", None),
    ({"status": 502, "body": b"<html>Bad Gateway</html>", "headers": [("Content-Type", "text/html")]},
     "unexpected_status", 502),
    ({"status": 503, "body": b"<html>down</html>", "headers": [("Content-Type", "text/html")]},
     "invalid_response", 503),
    ({"status": 504, "payload": {}}, "unexpected_status", 504),
    ({"status": 503, "payload": error_payload("UNAVAILABLE")}, "unavailable", 503),
])
def test_transient_heartbeat_failure_keeps_the_credential(endpoint, reply, code, status):
    target = endpoint(reply, {"payload": runner()})
    client = client_at(target)
    client.resume(credential())
    failure = assert_failure(code, client.heartbeat, status)
    assert connection.transient(failure)
    assert client.expires_at is not None
    assert client.heartbeat()["state"] == "active"
    assert [request["headers"]["Authorization"] for request in target.requests] == ["Bearer " + TOKEN] * 2


@pytest.mark.parametrize("reply,code,status", [
    ({"status": 401, "payload": error_payload("UNAUTHENTICATED")}, "auth_required", 401),
    ({"status": 403, "payload": error_payload("FORBIDDEN")}, "forbidden", 403),
    ({"status": 409, "payload": error_payload("CONFLICT")}, "conflict", 409),
    ({"status": 200, "body": b"<html/>", "headers": [("Content-Type", "text/html")]}, "invalid_response", 200),
])
def test_rejected_heartbeat_is_not_transient_and_drops_the_credential(endpoint, reply, code, status):
    target = endpoint(reply)
    client = client_at(target)
    client.resume(credential())
    assert not connection.transient(assert_failure(code, client.heartbeat, status))
    assert client.expires_at is None


def test_stop_confirmation_is_replayed_with_one_key_and_checked(endpoint):
    record = {"job_id": "job-1", "status": "timed_out", "stopped_at": "2026-11-16T09:00:05Z"}
    target = endpoint({"status": 503, "payload": error_payload("UNAVAILABLE")}, {"payload": record})
    client = client_at(target)
    client.resume(credential())
    confirmed = client.confirm_stop("job-1", "lease-1")
    assert confirmed == {"job_id": "job-1", "status": "timed_out",
                         "stopped_at": datetime(2026, 11, 16, 9, 0, 5, tzinfo=timezone.utc)}
    assert [request["path"] for request in target.requests] == ["/api/v1/jobs/job-1/stop-confirmation"] * 2
    assert [json.loads(request["body"]) for request in target.requests] == [{"lease_id": "lease-1"}] * 2
    keys = {request["headers"]["Idempotency-Key"] for request in target.requests}
    assert len(keys) == 1


@pytest.mark.parametrize("payload", [
    {"job_id": "job-2", "status": "timed_out", "stopped_at": "2026-11-16T09:00:05Z"},
    {"job_id": "job-1", "status": "running", "stopped_at": "2026-11-16T09:00:05Z"},
    {"job_id": "job-1", "status": "timed_out", "stopped_at": None},
    {"job_id": "job-1", "status": "timed_out", "stopped_at": "2026-11-16T09:00:05Z", "extra": 1},
])
def test_stop_confirmation_reply_must_record_this_job_stop(endpoint, payload):
    target = endpoint({"payload": payload})
    client = client_at(target)
    client.resume(credential())
    assert_failure("invalid_response", lambda: client.confirm_stop("job-1", "lease-1"), 200)



@pytest.mark.parametrize("method", ["claim", "renew"])
def test_lease_transport_accepts_complete_512_file_target_and_draft(endpoint, method):
    from compass_agent.mlx_contract import model_checksum
    from test_job_worker import make_job

    revision, repo = "a" * 40, "org/large"
    prefix = "/".join(["x" * 180] * 5) + "/model"
    files = [{"path": f"{prefix}-{index:05d}-of-00512.gguf",
              "source": f"https://huggingface.co/{repo}/resolve/{revision}/{prefix}-{index:05d}-of-00512.gguf",
              "checksum": "sha256:" + "b" * 64, "size_bytes": 1} for index in range(1, 513)]
    model = {"model_id": "large", "revision": revision, "format": "gguf", "gated": False,
             "source": f"https://huggingface.co/{repo}/tree/{revision}", "license": "Apache-2.0",
             "checksum": model_checksum(repo, revision, files), "size_bytes": 512, "files": files}
    payload = {"job": make_job(), "lease_id": "lease-1", "expires_at": "2099-01-01T00:00:00Z",
               "runtime": {}, "model": model,
               "speculative": {"draft_model": model, "num_draft_tokens": 4}}
    assert len(json.dumps(payload).encode()) > 2 * 1024 * 1024
    target = endpoint({"payload": payload})
    client = client_at(target)
    client.resume(credential())
    result = client.claim_job() if method == "claim" else client.renew_lease("job-1", "lease-1")
    assert result["model"]["files"] == files
    assert result["speculative"]["draft_model"]["files"] == files
    client.close()


@pytest.mark.parametrize("method", ["claim", "renew"])
def test_lease_transport_keeps_a_finite_separate_reply_cap(endpoint, method):
    target = endpoint({"length": connection._MAX_LEASE_RESPONSE_BYTES + 1, "body": b"{}"})
    client = client_at(target)
    client.resume(credential())
    call = client.claim_job if method == "claim" else lambda: client.renew_lease("job-1", "lease-1")
    assert_failure("response_too_large", call, 200)
    client.close()


def test_nonlease_heartbeat_retains_original_64_kib_reply_cap(endpoint):
    payload = runner()
    payload["padding"] = "x" * (64 * 1024)
    target = endpoint({"payload": payload})
    client = client_at(target)
    client.resume(credential())
    assert_failure("response_too_large", client.heartbeat, 200)
    client.close()
