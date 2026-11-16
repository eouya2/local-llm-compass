"""AgentClient.upload_artifact against a loopback PUT server: streamed, verified, bounded, idempotent retries."""
import hashlib
import json
import os
import socket
import threading
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from compass_agent import connection
from compass_agent.connection import AgentClient, ConnectionFailure

TOKEN = "fixture-upload-token"
CONTENT = os.urandom(300 * 1024 + 17)
CHECKSUM = "sha256:" + hashlib.sha256(CONTENT).hexdigest()


def error(code):
    return {"code": code, "message": "fixture", "request_id": str(uuid.uuid4()), "details": []}


@pytest.fixture
def server():
    state = SimpleNamespace(replies=deque(), requests=[])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_PUT(self):
            reply = state.replies.popleft() if state.replies else {}
            length = int(self.headers["Content-Length"])
            if reply.get("disconnect_after"):
                self.rfile.read(reply["disconnect_after"])
                state.requests.append({"path": self.path, "headers": dict(self.headers), "body": None})
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            raw = self.rfile.read(length)
            state.requests.append({"path": self.path, "headers": dict(self.headers), "body": raw})
            status = reply.get("status", reply.get("ok_status", 201))
            if "status" in reply:
                payload = error({400: "INVALID_REQUEST", 401: "UNAUTHENTICATED", 404: "NOT_FOUND", 409: "CONFLICT",
                                 503: "UNAVAILABLE"}[status])
            else:
                payload = {"artifact_id": self.path.split("/")[6].split("?")[0], "job_id": "job-1",
                           "file_name": self.path.rsplit("name=", 1)[1],
                           "checksum": "sha256:" + hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
                           "media_type": "application/octet-stream", "uploaded_at": "2026-11-16T00:00:00Z"}
                payload |= reply.get("receipt", {})
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    state.url = "http://127.0.0.1:" + str(http.server_port)
    yield state
    http.shutdown()
    http.server_close()
    thread.join(timeout=2)


@pytest.fixture
def client(server, monkeypatch):
    monkeypatch.setattr(connection.time, "sleep", lambda seconds: None)
    value = AgentClient(server.url, "host-1", "runner-1", allow_insecure_loopback=True)
    value._token = TOKEN
    value._expires_at = connection._utcnow().replace(year=2099)
    return value


@pytest.fixture
def adapter(tmp_path):
    path = tmp_path / "adapters.safetensors"
    path.write_bytes(CONTENT)
    return path


def upload(client, path, **changes):
    values = dict(artifact_id="adapter_1", name="adapters.safetensors", path=path, checksum=CHECKSUM,
                  size_bytes=len(CONTENT)) | changes
    return client.upload_artifact("job-1", "lease-1", **values)


def failure(action):
    with pytest.raises(ConnectionFailure) as caught:
        action()
    return caught.value


def test_streams_exact_bytes_with_integrity_headers(server, client, adapter):
    receipt = upload(client, adapter)
    [request] = server.requests
    assert request["body"] == CONTENT
    assert request["path"] == "/api/v1/jobs/job-1/artifacts/adapter_1?lease_id=lease-1&name=adapters.safetensors"
    headers = request["headers"]
    assert (headers["Content-Type"], headers["Content-Length"], headers["X-Checksum"]) == (
        "application/octet-stream", str(len(CONTENT)), CHECKSUM)
    assert headers["Authorization"] == "Bearer " + TOKEN and "Idempotency-Key" not in headers
    assert (receipt["checksum"], receipt["size_bytes"], receipt["file_name"]) == (CHECKSUM, len(CONTENT),
                                                                                   "adapters.safetensors")


def test_idempotent_replay_status_is_accepted(server, client, adapter):
    server.replies.append({"ok_status": 200})
    assert upload(client, adapter)["checksum"] == CHECKSUM


@pytest.mark.parametrize("reply", [{"status": 503}, {"disconnect_after": 4096}])
def test_transient_failures_retry_the_same_bytes_then_stop(server, client, adapter, reply):
    server.replies.extend([reply, {}])
    assert upload(client, adapter)["size_bytes"] == len(CONTENT)
    assert len(server.requests) == 2 and server.requests[1]["body"] == CONTENT
    assert server.requests[0]["path"] == server.requests[1]["path"]
    assert server.requests[0]["headers"]["X-Checksum"] == server.requests[1]["headers"]["X-Checksum"]
    server.requests.clear()
    server.replies.extend([reply] * 3)
    code = failure(lambda: upload(client, adapter)).code
    assert code in ("unavailable", "transport_disconnected") and len(server.requests) == 3


@pytest.mark.parametrize("status,code", [(409, "conflict"), (400, "invalid_request"), (404, "not_found")])
def test_rejections_are_never_retried(server, client, adapter, status, code):
    server.replies.append({"status": status})
    assert failure(lambda: upload(client, adapter)).code == code
    assert len(server.requests) == 1 and client.expires_at is not None


def test_revoked_credential_is_dropped(server, client, adapter):
    server.replies.append({"status": 401})
    assert failure(lambda: upload(client, adapter)).code == "auth_required"
    assert len(server.requests) == 1 and client.expires_at is None


def test_receipt_must_echo_the_uploaded_bytes(server, client, adapter):
    server.replies.append({"receipt": {"checksum": "sha256:" + "0" * 64}})
    assert failure(lambda: upload(client, adapter)).code == "invalid_response"


def test_changed_missing_or_linked_files_are_never_sent(server, client, adapter, tmp_path):
    assert failure(lambda: upload(client, adapter, checksum="sha256:" + "1" * 64)).code == "artifact_changed"
    assert failure(lambda: upload(client, adapter, size_bytes=len(CONTENT) - 1)).code == "artifact_changed"
    assert failure(lambda: upload(client, tmp_path / "absent")).code == "artifact_changed"
    link = tmp_path / "link.safetensors"
    link.symlink_to(adapter)
    assert failure(lambda: upload(client, link)).code == "artifact_changed"
    assert failure(lambda: upload(client, tmp_path)).code == "artifact_changed"
    assert server.requests == []


def test_bounds_and_identifiers_are_checked_before_sending(server, client, adapter, monkeypatch):
    for changes in ({"name": "../escape"}, {"name": ".hidden"}, {"artifact_id": "a/b"}, {"checksum": "md5:1"},
                    {"size_bytes": -1}, {"size_bytes": True}):
        assert failure(lambda: upload(client, adapter, **changes)).code == "invalid_job_upload"
    monkeypatch.setattr(connection, "MAX_ARTIFACT_BYTES", len(CONTENT) - 1)
    assert failure(lambda: upload(client, adapter)).code == "job_upload_too_large"
    assert server.requests == []


def test_body_is_streamed_in_bounded_blocks(server, client, adapter, monkeypatch):
    reads = []
    original = connection._HashingReader.read

    def read(self, amount=-1):
        chunk = original(self, amount)
        reads.append(len(chunk))
        return chunk

    monkeypatch.setattr(connection._HashingReader, "read", read)
    upload(client, adapter)
    assert sum(reads) == len(CONTENT) and max(reads) <= connection._BLOCK_BYTES and len(reads) > 1
