"""Real cache bytes and cleanup with an isolated, deterministic transport seam."""

import errno
import hashlib
import http.client
import io
import os
import socket
import stat
import threading
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent import model_cache
from compass_agent.cache_manager import LOCK_NAME, METADATA_NAME
from compass_agent.artifact_io import CHUNK_BYTES
from compass_agent.planning_validation import PlanError, canonical_digest
from compass_agent.runner_contract import MAX_ARTIFACT_BYTES, MAX_MODEL_BYTES, validate_request
from test_runner import request


class Response(io.BytesIO):
    """A context-managed binary HTTP response, without a live socket."""

    def __init__(self, data, *, on_read=None, fail_after=None, headers=None):
        super().__init__(data)
        self.headers = {} if headers is None else headers
        self.status = 200
        self.on_read = on_read
        self.fail_after = fail_after
        self.read_count = 0

    def getcode(self):
        return self.status

    def read(self, size=-1):
        self.read_count += 1
        if self.fail_after is not None and self.read_count > self.fail_after:
            raise ConnectionResetError("disconnect https://signed.example/model?token=PRIVATE")
        # Force multiple streaming iterations even for the small GGUF fixture.
        result = super().read(min(size, 7) if size >= 0 else 7)
        if self.on_read is not None:
            self.on_read()
        return result

    def read1(self, size=-1):
        return self.read(size)


@pytest.fixture
def acquisition(tmp_path, monkeypatch):
    spec, runtime, model = request(tmp_path)
    data = model.read_bytes()
    root = tmp_path / "cache"
    calls = []

    def forbidden(url, timeout, *, cancel_event=None, start=0):
        pytest.fail("unexpected outbound request")

    monkeypatch.setattr(model_cache, "_open_url", forbidden)
    return spec, data, root, calls


def transport(monkeypatch, acquisition, *responses):
    spec, _, _, calls = acquisition
    pending = iter(responses)

    def open_url(url, timeout, *, cancel_event=None, start=0):
        assert url == spec["model_artifact"]["source"]
        assert 0 < timeout <= 60
        calls.append((url, timeout))
        response = next(pending)
        if isinstance(response, BaseException):
            raise response
        return response

    monkeypatch.setattr(model_cache, "_open_url", open_url)


def acquire(acquisition, **options):
    spec, _, root, _ = acquisition
    options.setdefault("approved_digest", validate_request(spec))
    return model_cache.acquire_model(spec, root, **options)


def expected_path(acquisition):
    spec, _, root, _ = acquisition
    key = canonical_digest(spec["model_artifact"]).removeprefix("sha256:")
    return root / key / "model.gguf"


def partial_path(acquisition):
    path = expected_path(acquisition)
    return path.parent.parent / f".{path.parent.name}.partial"


def assert_failure(code, acquisition, **options):
    with pytest.raises(PlanError) as error:
        acquire(acquisition, **options)
    assert error.value.code == code
    assert "PRIVATE" not in str(error.value)
    assert "signed.example" not in str(error.value)
    return error.value


def cache_payloads(root):
    """Persistent coordination/provenance are not download payloads."""
    return [path for path in root.iterdir() if path.name not in (LOCK_NAME, METADATA_NAME)]


def assert_empty_cache(acquisition):
    root = acquisition[2]
    assert not root.exists() or cache_payloads(root) == []


def test_approval_mismatch_has_no_network_or_directory_side_effects(acquisition):
    assert_failure("development_approval_mismatch", acquisition,
                   approved_digest="sha256:" + "0" * 64)
    assert not acquisition[2].exists()


@pytest.mark.parametrize("field", ["prompt", "seed", "runtime_checksum", "model_version"])
def test_approval_binds_complete_request(acquisition, field):
    spec = acquisition[0]
    approval = validate_request(spec)
    if field == "runtime_checksum":
        spec["runtime_artifact"]["checksum"] = "sha256:" + "0" * 64
    elif field == "model_version":
        spec["model_artifact"]["version"] = "b" * 40
    elif field == "prompt":
        spec["parameters"]["prompt"] += " changed"
    else:
        spec["parameters"]["seed"] += 1
    assert_failure("development_approval_mismatch", acquisition, approved_digest=approval)
    assert not acquisition[2].exists()


def test_acquisition_publishes_verified_bytes_and_hit_needs_no_network(acquisition, monkeypatch):
    spec, data, root, calls = acquisition
    response = Response(data)
    transport(monkeypatch, acquisition, response)
    result = acquire(acquisition)
    path = expected_path(acquisition)
    assert isinstance(result["model_path"], Path)
    assert result["model_path"] == path
    assert path.read_bytes() == data
    assert result["cache_key"] == path.parent.name
    assert result["checksum"] == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["checksum"] == spec["model_artifact"]["checksum"]
    assert result["size_bytes"] == len(data)
    assert result["cache_hit"] is False
    assert result["attempts"] == 1
    assert result["server_consent_verified"] is False
    assert response.closed
    assert cache_payloads(root) == [path.parent]
    if os.name == "posix":
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    hit = acquire(acquisition)
    assert hit["cache_hit"] is True
    assert hit["attempts"] == 0
    assert hit["model_path"] == path
    assert hit["checksum"] == result["checksum"]
    assert hit["size_bytes"] == len(data)
    assert hit["server_consent_verified"] is False
    assert len(calls) == 1


def test_cache_hit_still_requires_full_current_approval(acquisition, monkeypatch):
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    approval = validate_request(acquisition[0])
    acquire(acquisition)
    acquisition[0]["parameters"]["prompt"] += " changed"
    assert_failure("development_approval_mismatch", acquisition, approved_digest=approval)
    assert expected_path(acquisition).read_bytes() == acquisition[1]
    assert len(acquisition[3]) == 1


@pytest.mark.parametrize("field,value", [("id", "other-model"), ("version", "b" * 40)])
def test_model_identity_and_revision_have_separate_entries(acquisition, monkeypatch, field, value):
    transport(monkeypatch, acquisition, Response(acquisition[1]), Response(acquisition[1]))
    first = acquire(acquisition)
    acquisition[0]["model_artifact"][field] = value
    second = acquire(acquisition)
    assert first["model_path"] != second["model_path"]
    assert first["cache_key"] != second["cache_key"]
    assert first["model_path"].read_bytes() == second["model_path"].read_bytes() == acquisition[1]
    assert second["cache_hit"] is False
    assert len(acquisition[3]) == 2


@pytest.mark.parametrize("damage,code", [
    ("checksum", "artifact_checksum_mismatch"),
    ("oversized", "artifact_size_mismatch"),
    ("truncated", "artifact_size_mismatch"),
])
def test_integrity_failure_never_retries_or_publishes(acquisition, monkeypatch, damage, code):
    data = acquisition[1]
    damaged = {"checksum": data[:-1] + bytes([data[-1] ^ 1]),
               "oversized": data + b"extra", "truncated": data[:-1]}[damage]
    response = Response(damaged)
    transport(monkeypatch, acquisition, response)
    assert_failure(code, acquisition)
    assert len(acquisition[3]) == 1
    assert response.closed
    assert_empty_cache(acquisition)


def test_inconsistent_single_file_sizes_rejected_before_network(acquisition, monkeypatch):
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    acquisition[0]["model_artifact"]["download_bytes"] += 1
    with pytest.raises(PlanError):
        acquire(acquisition)
    assert not acquisition[3]


def test_transient_read_disconnect_restarts_from_zero(acquisition, monkeypatch):
    data = acquisition[1]
    failed = Response(data, fail_after=1)
    complete = Response(data)
    transport(monkeypatch, acquisition, failed, complete)
    result = acquire(acquisition)
    assert result["attempts"] == 2
    assert result["model_path"].read_bytes() == data
    assert result["size_bytes"] == len(data)
    assert failed.closed and complete.closed
    assert cache_payloads(acquisition[2]) == [result["model_path"].parent]


def test_midstream_cancel_cleans_up_and_next_run_is_clean(acquisition, monkeypatch):
    cancelled = threading.Event()
    interrupted = Response(acquisition[1], on_read=cancelled.set)
    transport(monkeypatch, acquisition, interrupted, Response(acquisition[1]))
    assert_failure("model_download_cancelled", acquisition, cancel_event=cancelled)
    assert interrupted.closed
    assert_empty_cache(acquisition)
    cancelled.clear()
    result = acquire(acquisition, cancel_event=cancelled)
    assert result["attempts"] == 1
    assert result["cache_hit"] is False
    assert result["model_path"].read_bytes() == acquisition[1]
    assert len(acquisition[3]) == 2


def test_precancelled_request_never_downloads(acquisition):
    cancelled = threading.Event()
    cancelled.set()
    assert_failure("model_download_cancelled", acquisition, cancel_event=cancelled)
    assert_empty_cache(acquisition)


@pytest.mark.parametrize("attempts", [1, 2, 3])
def test_exhausted_transient_failures_are_sanitized_and_keep_only_a_private_partial(
        acquisition, monkeypatch, attempts):
    responses = [Response(acquisition[1], fail_after=1) for _ in range(attempts)]
    transport(monkeypatch, acquisition, *responses)
    assert_failure("model_download_failed", acquisition, max_attempts=attempts)
    assert len(acquisition[3]) == attempts
    assert all(response.closed for response in responses)
    # Each attempt got a 200 (no range support), so the kept prefix is the last 7-byte read.
    partial = partial_path(acquisition)
    assert cache_payloads(acquisition[2]) == [partial]
    assert partial.read_bytes() == acquisition[1][:7]
    if os.name == "posix":
        assert stat.S_IMODE(partial.stat().st_mode) == 0o600


def test_timed_out_download_keeps_its_prefix_for_resume(acquisition, monkeypatch):
    class Stalled(Response):
        def read(self, size=-1):
            if self.read_count:
                raise TimeoutError("read timed out")
            return super().read(size)

    transport(monkeypatch, acquisition, Stalled(acquisition[1]))
    assert_failure("model_download_timeout", acquisition, max_attempts=1)
    assert cache_payloads(acquisition[2]) == [partial_path(acquisition)]
    assert partial_path(acquisition).read_bytes() == acquisition[1][:7]


def test_open_failure_does_not_expose_signed_url(acquisition, monkeypatch):
    transport(monkeypatch, acquisition,
              ConnectionResetError("https://signed.example/model?token=PRIVATE"))
    assert_failure("model_download_failed", acquisition, max_attempts=1)
    assert_empty_cache(acquisition)


@pytest.mark.parametrize("options", [
    {"timeout_seconds": 0}, {"timeout_seconds": -1}, {"timeout_seconds": True},
    {"timeout_seconds": float("nan")}, {"timeout_seconds": float("inf")},
    {"timeout_seconds": "10"}, {"timeout_seconds": None},
    {"max_attempts": 0}, {"max_attempts": 4}, {"max_attempts": True},
    {"max_attempts": 1.5}, {"max_attempts": "2"}, {"max_attempts": None},
])
def test_invalid_options_have_no_side_effects(acquisition, options):
    assert_failure("invalid_download_options", acquisition, **options)
    assert not acquisition[2].exists()


def test_expired_total_deadline_cleans_up(acquisition, monkeypatch):
    # Smaller than a monotonic clock tick: no sleep or wall-clock race required.
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    assert_failure("model_download_timeout", acquisition, timeout_seconds=1e-12)
    assert_empty_cache(acquisition)


@pytest.mark.parametrize("damage", ["same_size", "short", "long"])
def test_corrupt_existing_cache_fails_closed_without_deletion(acquisition, monkeypatch, damage):
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    result = acquire(acquisition)
    path = result["model_path"]
    data = acquisition[1]
    damaged = {"same_size": data[:-1] + bytes([data[-1] ^ 1]),
               "short": data[:-1], "long": data + b"extra"}[damage]
    path.write_bytes(damaged)
    sentinel = path.parent / "unrelated.txt"
    sentinel.write_bytes(b"keep")
    with pytest.raises(PlanError):
        acquire(acquisition)
    assert path.read_bytes() == damaged
    assert sentinel.read_bytes() == b"keep"
    assert len(acquisition[3]) == 1
    assert cache_payloads(acquisition[2]) == [path.parent]


def symlink_or_skip(path, target, *, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except NotImplementedError:
        pytest.skip("symlink creation unsupported")
    except OSError as error:
        if error.errno not in {errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.ENOSYS}:
            raise
        pytest.skip("symlink creation unavailable on this filesystem or account")


@pytest.mark.parametrize("kind", ["root", "entry", "model"])
def test_symlink_cache_components_are_not_followed_or_deleted(acquisition, kind):
    _, data, root, _ = acquisition
    outside = root.parent / "outside"
    outside.mkdir(mode=0o700)
    foreign = outside / "model.gguf"
    foreign.write_bytes(data)
    path = expected_path(acquisition)
    if kind == "root":
        symlink_or_skip(root, outside, directory=True)
        link = root
    elif kind == "entry":
        root.mkdir(mode=0o700)
        symlink_or_skip(path.parent, outside, directory=True)
        link = path.parent
    else:
        path.parent.mkdir(parents=True, mode=0o700)
        root.chmod(0o700)
        symlink_or_skip(path, foreign)
        link = path
    with pytest.raises(PlanError):
        acquire(acquisition)
    assert link.is_symlink()
    assert foreign.read_bytes() == data
    assert list(outside.iterdir()) == [foreign]


def test_foreign_partial_and_unrelated_files_survive_failure(acquisition, monkeypatch):
    root = acquisition[2]
    root.mkdir(mode=0o700)
    foreign = root / ".partial-someone-else"
    foreign.mkdir(mode=0o700)
    marker = foreign / "model.gguf"
    marker.write_bytes(b"foreign partial")
    unrelated = root / "notes.txt"
    unrelated.write_bytes(b"keep")
    transport(monkeypatch, acquisition, Response(acquisition[1][:-1]))
    assert_failure("artifact_size_mismatch", acquisition)
    assert marker.read_bytes() == b"foreign partial"
    assert unrelated.read_bytes() == b"keep"
    assert set(cache_payloads(root)) == {foreign, unrelated}


def test_keyboard_interrupt_removes_only_owned_staging(acquisition, monkeypatch):
    def interrupt():
        raise KeyboardInterrupt

    response = Response(acquisition[1], on_read=interrupt)
    transport(monkeypatch, acquisition, response)
    with pytest.raises(KeyboardInterrupt):
        acquire(acquisition)
    assert response.closed
    assert_empty_cache(acquisition)


@pytest.mark.parametrize("change", ["gated", "http", "userinfo", "fragment", "source_query",
                                   "unpinned_revision", "invalid_prompt"])
def test_request_validation_cannot_be_bypassed_with_a_matching_digest(acquisition, change):
    spec = acquisition[0]
    artifact = spec["model_artifact"]
    if change == "gated":
        artifact["gated"] = True
    elif change == "http":
        artifact["source"] = "http://example.org/model"
    elif change == "userinfo":
        artifact["source"] = "https://user:password@example.org/model"
    elif change == "fragment":
        artifact["source"] = "https://example.org/model#fragment"
    elif change == "source_query":
        artifact["source"] = "https://example.org/model?token=PRIVATE"
    elif change == "unpinned_revision":
        artifact["version"] = "main"
    else:
        spec["parameters"]["prompt"] = "invalid\x00prompt"
    with pytest.raises(PlanError):
        acquire(acquisition, approved_digest=canonical_digest(spec))
    assert not acquisition[2].exists()


@pytest.mark.parametrize("kind", ["partial_response", "encoded_response"])
def test_transport_cannot_publish_partial_or_encoded_response(acquisition, monkeypatch, kind):
    response = Response(acquisition[1])
    if kind == "partial_response":
        response.status = 206
    else:
        response.headers["Content-Encoding"] = "gzip"
    transport(monkeypatch, acquisition, response)
    with pytest.raises(PlanError):
        acquire(acquisition, max_attempts=1)
    assert len(acquisition[3]) == 1
    assert_empty_cache(acquisition)


def test_cancelled_cache_verification_does_not_remove_existing_entry(acquisition, monkeypatch):
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    result = acquire(acquisition)
    cancelled = threading.Event()
    cancelled.set()
    assert_failure("model_download_cancelled", acquisition, cancel_event=cancelled)
    assert result["model_path"].read_bytes() == acquisition[1]
    assert len(acquisition[3]) == 1


def test_caller_mutation_cannot_change_approved_download(acquisition, monkeypatch):
    spec, data, _, _ = acquisition
    path = expected_path(acquisition)
    checksum = spec["model_artifact"]["checksum"]

    def mutate_caller():
        spec["model_artifact"]["checksum"] = "sha256:" + "0" * 64
        spec["model_artifact"]["source"] = "https://different.example/model"
        spec["parameters"]["prompt"] = "changed after approval"

    transport(monkeypatch, acquisition, Response(data, on_read=mutate_caller))
    result = acquire(acquisition)
    assert result["model_path"] == path
    assert path.read_bytes() == data
    assert result["checksum"] == checksum


def test_publication_does_not_replace_a_concurrent_winner(acquisition, monkeypatch):
    data = acquisition[1]
    path = expected_path(acquisition)
    winner = {}

    def publish_winner():
        if winner:
            return
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        (path.parent / "notes.txt").write_text("keep winner metadata")
        winner["inode"] = path.stat().st_ino

    transport(monkeypatch, acquisition, Response(data, on_read=publish_winner))
    result = acquire(acquisition)
    assert result["model_path"] == path
    assert path.read_bytes() == data
    assert path.stat().st_ino == winner["inode"]
    assert (path.parent / "notes.txt").read_text() == "keep winner metadata"
    assert not list(acquisition[2].glob(".partial-*"))


def test_cancel_interrupts_a_socket_waiting_for_headers(tmp_path, monkeypatch):
    spec, _, _ = request(tmp_path)
    root = tmp_path / "cache"
    cancelled, entered, finished = threading.Event(), threading.Event(), threading.Event()
    # Match HTTPSConnection: TCP with a finite socket timeout, not an
    # indefinitely blocking socketpair whose shutdown semantics vary by OS.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)
        receiving = socket.create_connection(listener.getsockname(), timeout=5)
        peer, _ = listener.accept()
    errors = []

    def blocked_headers(handler, connection_class, request, **kwargs):
        connection = connection_class(request.host, timeout=request.timeout, **kwargs)
        receiving.settimeout(request.timeout)
        connection.sock = receiving
        entered.set()
        with receiving.makefile("rb") as response_body:
            response_body.read(1)
        raise http.client.RemoteDisconnected("closed while waiting for headers")

    def acquire_in_thread():
        try:
            model_cache.acquire_model(spec, root, approved_digest=validate_request(spec),
                                      cancel_event=cancelled, timeout_seconds=15)
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    monkeypatch.setattr(model_cache.HTTPSHandler, "do_open", blocked_headers)
    worker = threading.Thread(target=acquire_in_thread)
    worker.start()
    try:
        assert entered.wait(5)
        cancelled.set()
        assert finished.wait(3), "Cancellation must interrupt the socket, not wait for timeout"
        assert len(errors) == 1 and isinstance(errors[0], PlanError)
        assert errors[0].code == "model_download_cancelled"
        assert cache_payloads(root) == []
    finally:
        cancelled.set()
        peer.close()
        worker.join(timeout=5)
        receiving.close()


def test_runtime_archive_uses_the_same_verified_cache(tmp_path, monkeypatch):
    spec, runtime, _ = request(tmp_path)
    data = runtime.read_bytes()
    root = tmp_path / "cache"
    calls = []

    def open_url(url, timeout, *, cancel_event=None, start=0):
        calls.append(url)
        assert url == spec["runtime_artifact"]["source"]
        return Response(data)

    monkeypatch.setattr(model_cache, "_open_url", open_url)
    approval = validate_request(spec)
    first = model_cache.acquire_runtime(spec, root, approved_digest=approval)
    key = canonical_digest(spec["runtime_artifact"]).removeprefix("sha256:")
    assert first["runtime_path"] == root / key / "runtime.archive"
    assert first["runtime_path"].read_bytes() == data and first["size_bytes"] == len(data)
    if os.name == "posix":  # Windows reports 0o666 for any writable file
        assert stat.S_IMODE(first["runtime_path"].stat().st_mode) == 0o600
    assert (first["cache_hit"], first["attempts"]) == (False, 1)
    second = model_cache.acquire_runtime(spec, root, approved_digest=approval)
    assert (second["cache_hit"], second["attempts"], len(calls)) == (True, 0, 1)
    with pytest.raises(PlanError) as error:
        model_cache.acquire_runtime(spec, root, approved_digest="sha256:" + "0" * 64)
    assert error.value.code == "development_approval_mismatch"


def test_corrupt_runtime_download_is_never_published(tmp_path, monkeypatch):
    spec, runtime, _ = request(tmp_path)
    data = bytearray(runtime.read_bytes())
    data[-1] ^= 1
    monkeypatch.setattr(model_cache, "_open_url",
                        lambda url, timeout, *, cancel_event=None, start=0: Response(bytes(data)))
    with pytest.raises(PlanError) as error:
        model_cache.acquire_runtime(spec, tmp_path / "cache", approved_digest=validate_request(spec))
    assert error.value.code == "artifact_checksum_mismatch"
    assert cache_payloads(tmp_path / "cache") == []


def disk(monkeypatch, free):
    seen = []

    def usage(path):
        seen.append(Path(path))
        return SimpleNamespace(total=free + 1, used=1, free=free)

    monkeypatch.setattr(model_cache.shutil, "disk_usage", usage)
    return seen


def test_required_free_bytes_margin_is_one_gib_or_ten_percent():
    gib = 1024 ** 3
    assert model_cache.required_free_bytes(1) == 1 + gib
    assert model_cache.required_free_bytes(10 * gib) == 11 * gib
    assert model_cache.required_free_bytes(20 * gib) == 22 * gib
    assert model_cache.required_free_bytes(MAX_ARTIFACT_BYTES) == MAX_ARTIFACT_BYTES * 11 // 10


def test_insufficient_storage_refuses_before_any_download(acquisition, monkeypatch):
    size = len(acquisition[1])
    seen = disk(monkeypatch, model_cache.required_free_bytes(size) - 1)
    assert_failure("artifact_insufficient_storage", acquisition)
    assert acquisition[3] == []
    assert seen == [acquisition[2]]
    assert_empty_cache(acquisition)


def test_exactly_the_required_free_space_downloads(acquisition, monkeypatch):
    disk(monkeypatch, model_cache.required_free_bytes(len(acquisition[1])))
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    result = acquire(acquisition)
    assert (result["cache_hit"], result["attempts"]) == (False, 1)


def test_complete_cached_artifact_needs_no_free_space(acquisition, monkeypatch):
    transport(monkeypatch, acquisition, Response(acquisition[1]))
    first = acquire(acquisition)
    seen = disk(monkeypatch, 0)
    second = acquire(acquisition)
    assert (second["cache_hit"], second["attempts"]) == (True, 0)
    assert second["model_path"] == first["model_path"] and seen == []
    assert len(acquisition[3]) == 1


def test_runtime_archive_has_the_same_free_space_rule(tmp_path, monkeypatch):
    spec, runtime, _ = request(tmp_path)
    monkeypatch.setattr(model_cache, "_open_url", lambda *args, **kwargs: pytest.fail("downloaded"))
    disk(monkeypatch, model_cache.required_free_bytes(runtime.stat().st_size) - 1)
    with pytest.raises(PlanError) as error:
        model_cache.acquire_runtime(spec, tmp_path / "cache", approved_digest=validate_request(spec))
    assert error.value.code == "artifact_insufficient_storage"
    assert cache_payloads(tmp_path / "cache") == []


@pytest.mark.parametrize("stage", ["write", "fsync"])
def test_disk_full_while_writing_removes_the_partial_file(acquisition, monkeypatch, stage):
    response = Response(acquisition[1])
    transport(monkeypatch, acquisition, response)
    full = OSError(errno.ENOSPC, "No space left on device")
    if stage == "fsync":
        monkeypatch.setattr(model_cache.os, "fsync", lambda descriptor: (_ for _ in ()).throw(full))
    else:
        real_fdopen = os.fdopen

        class Full:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()

            def fileno(self):
                return self.handle.fileno()

            def write(self, chunk):
                raise full

        monkeypatch.setattr(model_cache.os, "fdopen", lambda *args: Full(real_fdopen(*args)))
    assert_failure("artifact_insufficient_storage", acquisition)
    assert len(acquisition[3]) == 1 and response.closed
    assert_empty_cache(acquisition)


class Generated:
    """A multi-chunk HTTP body produced on demand, never held in memory whole."""

    headers = {}
    status = 200

    def __init__(self, size):
        self.size, self.offset, self.largest_read = size, 0, 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def read1(self, size):
        self.largest_read = max(self.largest_read, size)
        count = min(size, self.size - self.offset)
        chunk = bytes([(self.offset // CHUNK_BYTES + 1) % 256]) * count
        self.offset += count
        return chunk


def generated_digest(size):
    digest, offset = hashlib.sha256(), 0
    while offset < size:
        count = min(CHUNK_BYTES, size - offset)
        digest.update(bytes([(offset // CHUNK_BYTES + 1) % 256]) * count)
        offset += count
    return "sha256:" + digest.hexdigest()


def test_multi_chunk_download_and_rehash_stream_in_bounded_memory(tmp_path, monkeypatch):
    size = 48 * CHUNK_BYTES + 5
    spec, _, _ = request(tmp_path)
    checksum = generated_digest(size)
    spec["model_artifact"].update(checksum=checksum, download_bytes=size, installed_bytes=size)
    spec["model_layout"]["files"][0].update(checksum=checksum, size_bytes=size)
    body = Generated(size)
    monkeypatch.setattr(model_cache, "_open_url", lambda *args, **kwargs: body)
    approval = validate_request(spec)
    tracemalloc.start()
    try:
        first = model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=approval)
        _, download_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        second = model_cache.acquire_model(spec, tmp_path / "cache", approved_digest=approval)
        _, rehash_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert first["model_path"].stat().st_size == size and body.closed
    assert body.largest_read <= CHUNK_BYTES
    assert (second["cache_hit"], second["attempts"]) == (True, 0)
    # A buffered implementation would hold ~48 MiB; streaming keeps a few chunks.
    assert download_peak < 8 * CHUNK_BYTES and rehash_peak < 8 * CHUNK_BYTES


@pytest.mark.parametrize("key", ["model_artifact", "runtime_artifact"])
def test_artifact_size_ceiling_boundary(tmp_path, key):
    spec, _, _ = request(tmp_path)

    def sized(size):
        spec[key].update(download_bytes=size, installed_bytes=size)
        if key == "model_artifact":
            spec["model_layout"]["files"][0]["size_bytes"] = size
        return spec

    maximum = MAX_MODEL_BYTES if key == "model_artifact" else MAX_ARTIFACT_BYTES
    validate_request(sized(maximum))
    with pytest.raises(PlanError) as error:
        validate_request(sized(maximum + 1))
    assert error.value.code == "artifact_size_limit"


@pytest.mark.parametrize(("timeout", "size", "expected"), [
    (600.0, 1024, 600.0),                         # small file: the configured budget
    (600.0, 9001753376, 9001753376 / (512 * 1024)),  # 9 GB at the 512 KiB/s floor: ~4.8 h
    (600.0, None, 600.0),
])
def test_download_budget_grows_with_artifact_size(timeout, size, expected):
    assert model_cache.download_budget(timeout, size) == expected


def test_draft_model_shares_the_cache_entry_of_the_same_pinned_target(tmp_path, monkeypatch):
    from test_runner import server_request

    spec, runtime, model, draft, extras = server_request(tmp_path, gpu=False)
    data = draft.read_bytes()
    target_use = dict(spec["speculative"]["draft"], id="model")
    calls = []

    def open_url(url, timeout, *, cancel_event=None, start=0):
        calls.append(url)
        return Response(data)

    monkeypatch.setattr(model_cache, "_open_url", open_url)
    root = tmp_path / "cache"
    first = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec), draft=True)
    assert first["model_path"] == root / canonical_digest(target_use).removeprefix("sha256:") / "model.gguf"
    assert first["model_path"].read_bytes() == data and first["cache_hit"] is False
    again = model_cache.acquire_model(spec, root, approved_digest=validate_request(spec), draft=True)
    assert again["cache_hit"] is True and calls == [spec["speculative"]["draft"]["source"]]
    (tmp_path / "plain").mkdir()
    plain, _, _ = request(tmp_path / "plain")  # a llama-completion request has no draft to acquire
    with pytest.raises(PlanError, match="^invalid_runner_request$"):
        model_cache.acquire_model(plain, root, approved_digest=validate_request(plain), draft=True)


def test_transfers_are_reported_to_this_threads_observer_and_never_depend_on_it(acquisition, monkeypatch):
    _, data, _, _ = acquisition
    seen = []
    transport(monkeypatch, acquisition, Response(data))
    with model_cache.observe_transfers(lambda phase, done, total: seen.append((phase, done, total))):
        acquire(acquisition)
        downloaded, seen[:] = list(seen), []
        acquire(acquisition)  # the cache hit is re-hashed, not fetched
    assert [phase for phase, _, _ in downloaded] == ["download"] * len(downloaded)
    assert [done for _, done, _ in downloaded] == sorted({done for _, done, _ in downloaded})
    assert downloaded[-1] == ("download", len(data), len(data))
    assert seen[-1] == ("verify", len(data), len(data)) and {phase for phase, _, _ in seen} == {"verify"}
    # Outside the block nothing is observed, and an observer that fails changes nothing.
    seen.clear()
    acquire(acquisition)
    assert not seen

    def broken(phase, done, total):
        raise OSError("observer bug")

    with model_cache.observe_transfers(broken):
        assert acquire(acquisition)["cache_hit"] is True
