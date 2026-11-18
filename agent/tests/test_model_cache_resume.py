"""Download resume against a real local HTTPS server that honours (or abuses) Range."""

import hashlib
import http.client
import os
import shutil
import ssl
import stat
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from compass_agent import model_cache
from compass_agent.artifact_io import CHUNK_BYTES
from compass_agent.planning_validation import PlanError, canonical_digest
from compass_agent.runner_contract import validate_request
from test_runner import request
from test_model_cache import cache_payloads

SIZE = 2 * CHUNK_BYTES + 123
DATA = bytes(range(256)) * (SIZE // 256) + bytes(range(SIZE % 256))
CUT = CHUNK_BYTES + 10


def checksum(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Server:
    """Serves ``files`` by URL path; ``mode`` picks the answer to a Range request.

    range: 206 with a correct Content-Range. ignore: 200 with the whole file.
    bad_range: 206 claiming the wrong range. corrupt: correct 206, wrong bytes.
    unsatisfiable: 416. ``cuts[path]`` lists, per request, how many body bytes
    to send before closing the connection (None = all); with ``stall`` set the
    handler waits on ``release`` after the cut instead of closing at once.
    """

    def __init__(self):
        self.files, self.cuts, self.log = {}, {}, []
        self.mode, self.stall = "range", False
        self.sent, self.release = threading.Event(), threading.Event()


@pytest.fixture
def server(tmp_path, monkeypatch):
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("openssl is needed to mint a throwaway test certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, capture_output=True, timeout=60)
    state = Server()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            data = state.files.get(path)
            rng = self.headers.get("Range")
            state.log.append((path, rng))
            if data is None:
                self.send_error(404)
                return
            start = int(rng.removeprefix("bytes=").removesuffix("-")) if rng else 0
            status, body, content_range = 200, data, None
            if rng and state.mode == "unsatisfiable":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if rng and state.mode in ("range", "bad_range", "corrupt"):
                status, body = 206, data[start:]
                content_range = f"bytes {start}-{len(data) - 1}/{len(data)}"
                if state.mode == "bad_range":
                    content_range = f"bytes 0-{len(data) - 1}/{len(data)}"
                elif state.mode == "corrupt":
                    body = bytes(byte ^ 0xFF for byte in body)
            cuts = state.cuts.get(path) or [None]
            cut = cuts.pop(0)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            if content_range:
                self.send_header("Content-Range", content_range)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(body if cut is None else body[:cut])
                self.wfile.flush()
                if cut is not None and state.stall:
                    state.sent.set()
                    state.release.wait(10)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass
            self.close_connection = True

    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    httpd.socket = server_context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    # Trust only the throwaway CA, and route every pinned host to the local server:
    # the request contracts pin real hostnames (example.org, huggingface.co).
    client_context = ssl.create_default_context(cafile=str(cert))
    client_context.check_hostname = False
    monkeypatch.setattr(model_cache.ssl, "create_default_context", lambda: client_context)
    real_connection, port = http.client.HTTPSConnection, httpd.server_port

    def local(host, **kwargs):
        return real_connection("127.0.0.1", port, **kwargs)

    # http.client itself must stay untouched (its classes look themselves up by name).
    routed = SimpleNamespace(client=SimpleNamespace(**{**vars(http.client), "HTTPSConnection": local}))
    monkeypatch.setattr(model_cache, "http", routed)
    yield state
    state.release.set()
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)


def gguf(tmp_path, server, data=DATA):
    spec, _, _ = request(tmp_path)
    spec["model_artifact"].update(checksum=checksum(data), download_bytes=len(data),
                                  installed_bytes=len(data))
    spec["model_layout"]["files"][0].update(checksum=checksum(data), size_bytes=len(data))
    server.files[urlsplit(spec["model_artifact"]["source"]).path] = data
    return spec, urlsplit(spec["model_artifact"]["source"]).path


def fetch(spec, root, **options):
    return model_cache.acquire_model(spec, root, approved_digest=validate_request(spec), **options)


def partial_of(root, artifact):
    return root / f".{canonical_digest(artifact).removeprefix('sha256:')}.partial"


def interrupted_first_call(tmp_path, server):
    """One failed single-attempt call that leaves a kept ``CUT``-byte (or shorter) partial."""
    spec, path = gguf(tmp_path, server)
    root = tmp_path / "cache"
    server.cuts[path] = [CUT]
    with pytest.raises(PlanError) as error:
        fetch(spec, root, max_attempts=1)
    assert error.value.code == "model_download_failed"
    partial = partial_of(root, spec["model_artifact"])
    kept = partial.read_bytes()
    assert 0 < len(kept) <= CUT and DATA.startswith(kept)
    # Never served as complete: no cache entry exists, only the hidden partial.
    assert cache_payloads(root) == [partial]
    if os.name == "posix":
        assert stat.S_IMODE(partial.stat().st_mode) == 0o600
    return spec, path, root, partial, len(kept)


def assert_published(result, root, data=DATA):
    assert result["model_path"].read_bytes() == data
    assert result["cache_hit"] is False
    assert [item.name for item in cache_payloads(root)] == [result["cache_key"]]


def test_disconnect_resumes_with_206_in_the_same_call(tmp_path, server):
    spec, path = gguf(tmp_path, server)
    root = tmp_path / "cache"
    server.cuts[path] = [CUT, None]
    result = fetch(spec, root)
    assert_published(result, root)
    assert result["attempts"] == 2
    assert server.log[0] == (path, None)
    held = int(server.log[1][1].removeprefix("bytes=").removesuffix("-"))
    assert 0 < held <= CUT


def test_a_later_call_resumes_the_kept_partial(tmp_path, server):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log[1] == (path, f"bytes={held}-")
    assert not partial.exists()


def test_server_without_range_support_restarts_from_zero(tmp_path, server):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    server.mode = "ignore"
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log[1] == (path, f"bytes={held}-")
    assert not partial.exists()


@pytest.mark.parametrize("mode", ["bad_range", "unsatisfiable"])
def test_wrong_range_answer_discards_the_partial_and_refetches_whole(tmp_path, server, mode):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    server.mode = mode
    with pytest.raises(PlanError) as error:
        fetch(spec, root, max_attempts=1)
    assert error.value.code == "model_download_failed"
    assert cache_payloads(root) == []  # the untrusted prefix is gone
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log[1:] == [(path, f"bytes={held}-"), (path, None)]


def test_wrong_range_answer_retries_from_zero_within_the_call(tmp_path, server):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    server.mode = "bad_range"
    result = fetch(spec, root, max_attempts=2)
    assert_published(result, root)
    assert result["attempts"] == 2
    assert server.log[1:] == [(path, f"bytes={held}-"), (path, None)]


def test_hash_mismatch_after_resume_deletes_everything(tmp_path, server):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    server.mode = "corrupt"
    with pytest.raises(PlanError) as error:
        fetch(spec, root)
    assert error.value.code == "artifact_checksum_mismatch"
    assert cache_payloads(root) == []
    server.mode = "range"
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log[-1] == (path, None)


def test_cancel_mid_resume_keeps_the_grown_prefix(tmp_path, server):
    spec, path, root, partial, held = interrupted_first_call(tmp_path, server)
    server.cuts[path] = [CHUNK_BYTES // 2]
    server.stall = True
    cancelled, errors = threading.Event(), []

    def run():
        try:
            fetch(spec, root, cancel_event=cancelled)
        except PlanError as error:
            errors.append(error.code)

    worker = threading.Thread(target=run)
    worker.start()
    assert server.sent.wait(10)
    time.sleep(0.3)  # let the client drain the bytes the server already sent
    cancelled.set()
    worker.join(10)
    assert not worker.is_alive() and errors == ["model_download_cancelled"]
    server.release.set()
    kept = partial.read_bytes()
    assert held < len(kept) <= held + CHUNK_BYTES // 2 and DATA.startswith(kept)
    assert cache_payloads(root) == [partial]
    server.stall = False
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log[-1] == (path, f"bytes={len(kept)}-")


@pytest.mark.parametrize("damage", ["oversize", "full_size_corrupt", "empty"])
def test_unusable_partial_is_discarded_and_fetched_whole(tmp_path, server, damage):
    spec, path = gguf(tmp_path, server)
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    partial = partial_of(root, spec["model_artifact"])
    partial.write_bytes({"oversize": DATA + b"extra", "full_size_corrupt": DATA[:-1] + b"\0",
                         "empty": b""}[damage])
    partial.chmod(0o600)
    result = fetch(spec, root)
    assert_published(result, root)
    assert server.log == [(path, None)]


def test_complete_verified_partial_publishes_without_network(tmp_path, server):
    spec, path = gguf(tmp_path, server)
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    partial = partial_of(root, spec["model_artifact"])
    partial.write_bytes(DATA)
    partial.chmod(0o600)
    assert_published(fetch(spec, root), root)
    assert server.log == []


@pytest.mark.skipif(os.name != "posix", reason="owner-only mode bits are a POSIX check")
def test_foreign_partial_is_never_adopted_or_touched(tmp_path, server):
    spec, path = gguf(tmp_path, server)
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    partial = partial_of(root, spec["model_artifact"])
    partial.write_bytes(DATA[:CUT])
    partial.chmod(0o644)
    result = fetch(spec, root)
    assert result["model_path"].read_bytes() == DATA
    assert server.log == [(path, None)]
    assert partial.read_bytes() == DATA[:CUT] and stat.S_IMODE(partial.stat().st_mode) == 0o644


def test_runtime_archive_resumes(tmp_path, server):
    spec, runtime, _ = request(tmp_path)
    data = runtime.read_bytes()
    path = urlsplit(spec["runtime_artifact"]["source"]).path
    server.files[path] = data
    server.cuts[path] = [len(data) // 2, None]
    result = model_cache.acquire_runtime(spec, tmp_path / "cache", approved_digest=validate_request(spec))
    assert result["runtime_path"].read_bytes() == data and result["attempts"] == 2
    assert server.log == [(path, None), (path, f"bytes={len(data) // 2}-")]


def test_mlx_model_files_resume(tmp_path, server, monkeypatch):
    from test_mlx_runner import inputs

    from compass_agent import runner_contract

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "arm64")
    spec, _, _, model_paths, _ = inputs(tmp_path)
    for item, local in zip(spec["model"]["files"], model_paths):
        server.files[urlsplit(item["source"]).path] = local.read_bytes()
    weights = next(item for item in spec["model"]["files"] if item["path"] == "model.safetensors")
    path = urlsplit(weights["source"]).path
    server.cuts[path] = [10, None]
    result = model_cache.acquire_model_files(spec, tmp_path / "cache", approved_digest=validate_request(spec))
    assert [item.read_bytes() for item in result["model_paths"]] == [p.read_bytes() for p in model_paths]
    assert (path, "bytes=10-") in server.log
