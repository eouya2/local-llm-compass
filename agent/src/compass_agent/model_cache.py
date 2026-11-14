"""Explicit acquisition of a request's pinned public model files (one GGUF or an MLX file set) or runtime archive.

A caller-supplied digest is not server consent, a signature, or a sandbox. HTTPS
and SHA-256 provide transport/content integrity, not model safety or publisher
trust. No credentials, cookies, environment proxies, extraction or execution are
used. Only complete, verified files are published, with a no-clobber hard link.
"""

from contextlib import contextmanager
from copy import deepcopy
import errno
import hashlib
import http.client
import math
import os
from pathlib import Path, PurePosixPath
import socket
import shutil
import ssl
import stat
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .artifact_io import CHUNK_BYTES, ReadBudget, open_regular
from .planning_validation import PlanError, canonical_digest
from .runner_contract import validate_request

# Free-space headroom kept beyond a download: other writers, filesystem metadata
# and the OS keep working while a multi-GB artifact lands.
STORAGE_MARGIN_MIN_BYTES = 1024 ** 3
STORAGE_MARGIN_FRACTION = 10


def required_free_bytes(size):
    """Bytes that must be available before downloading a ``size``-byte artifact."""
    return size + max(STORAGE_MARGIN_MIN_BYTES, size // STORAGE_MARGIN_FRACTION)


def _check_free_space(root, size):
    # Same measurement as the storage probe (space the current user can write),
    # taken in-process on the cache volume; only the comparison leaves here.
    try:
        available = shutil.disk_usage(root).free
    except OSError:
        raise PlanError("model_cache_io_failed") from None
    if available < required_free_bytes(size):
        raise PlanError("artifact_insufficient_storage")


def _write_failure(error):
    if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
        return PlanError("artifact_insufficient_storage")
    return PlanError("model_cache_io_failed")


def _remaining(deadline, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        raise PlanError("model_download_cancelled")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise PlanError("model_download_timeout")
    # Finite user timeouts can exceed socket/platform timer representations.
    return min(remaining, threading.TIMEOUT_MAX, 2 ** 31 - 1)


def _https_url(value, *, redirect=False):
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" and parsed.hostname
                 and "@" not in parsed.netloc and "\\" not in parsed.netloc
                 and "#" not in value and (redirect or not parsed.query)
                 and not any(ord(char) < 33 or ord(char) == 127 for char in value))
        # Accessing port also rejects malformed/out-of-range authority ports.
        parsed.port
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise PlanError("model_download_failed" if redirect else "invalid_provenance_url")


class _HTTPSRedirects(HTTPRedirectHandler):
    """Follow at most five HTTPS redirects without reading redirect bodies."""

    def __init__(self, deadline, cancel_event=None):
        self.deadline = deadline
        self.cancel_event = cancel_event
        self.followed = 0

    def http_error_302(self, request, response, code, message, headers):
        try:
            location = headers.get("Location") or headers.get("URI")
            if (not isinstance(location, str) or self.followed >= 5 or "#" in location
                    or any(ord(char) < 33 or ord(char) == 127 for char in location)):
                raise PlanError("model_download_failed")
            target = urljoin(request.full_url, location)
            _https_url(target, redirect=True)
            self.followed += 1
        finally:
            response.close()
        # Do not inherit Authorization, cookies, or headers from previous hops.
        redirected = Request(target, headers={"Accept-Encoding": "identity"}, method="GET")
        return self.parent.open(redirected, timeout=_remaining(self.deadline, self.cancel_event))

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _response_socket(response):
    # urllib's HTTPResponse owns the socket after HTTPSHandler.do_open returns.
    return getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)


@contextmanager
def _open_url(url, timeout, *, cancel_event=None):
    """Open HTTPS without ambient proxy/auth/cookie state; replaceable transport seam.

    A watchdog interrupts slow-trickling headers/chunk framing as well as body
    reads. OS DNS resolution cannot be forcibly interrupted by urllib; the
    deadline is checked immediately when that blocking operation returns.
    """
    _https_url(url)
    deadline = time.monotonic() + timeout
    connections = []
    responses = []
    context = ssl.create_default_context()
    handler = HTTPSHandler(context=context)

    def connection(host, **kwargs):
        kwargs["timeout"] = min(kwargs["timeout"], _remaining(deadline, cancel_event))
        result = http.client.HTTPSConnection(host, **kwargs)
        connections.append(result)
        return result

    def https_open(request):
        return handler.do_open(connection, request, context=context)

    def interrupt():
        sockets = [item.sock for item in connections]
        sockets.extend(_response_socket(item) for item in responses)
        for active_socket in sockets:
            if active_socket is not None:
                try:
                    active_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                if os.name == "nt":
                    # Windows receive may need native close despite HTTP's
                    # makefile references. Detach avoids a later reused-handle close.
                    descriptor = active_socket.detach()
                    if descriptor >= 0:
                        try:
                            socket.close(descriptor)
                        except OSError:
                            pass
                # POSIX shutdown wakes the reader; leave descriptor close to
                # that reader so a concurrent close cannot race its pending select.

    finished = threading.Event()

    def watch():
        while not finished.wait(.05):
            if time.monotonic() >= deadline or (cancel_event is not None and cancel_event.is_set()):
                # Keep watching until the owner unwinds: a socket may appear
                # after a blocking DNS operation or transfer into HTTPResponse.
                interrupt()

    handler.https_open = https_open
    opener = build_opener(ProxyHandler({}), handler, _HTTPSRedirects(deadline, cancel_event))
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        request = Request(url, headers={"Accept-Encoding": "identity"}, method="GET")
        response = opener.open(request, timeout=_remaining(deadline, cancel_event))
        responses.append(response)
        with response:
            _remaining(deadline, cancel_event)
            yield response
    finally:
        finished.set()
        # A running watchdog must not outlive sockets that might be reused.
        watcher.join()
        for item in connections:
            item.close()


def _identity(info):
    return info.st_dev, info.st_ino


def _private_info(path, *, directory):
    info = path.lstat()
    kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    reparse = getattr(info, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if not kind_ok or reparse:
        raise PlanError("model_cache_io_failed")
    if os.name == "posix" and (info.st_uid != os.getuid()
                               or stat.S_IMODE(info.st_mode) & 0o077):
        raise PlanError("model_cache_io_failed")
    return info


def _check_root(root, identity):
    if _identity(_private_info(root, directory=True)) != identity:
        raise PlanError("model_cache_io_failed")


def _prepare_root(cache_root, deadline, cancel_event):
    root = Path(os.path.abspath(os.path.expanduser(os.fspath(cache_root))))
    if os.name == "nt":
        # A per-user location is required; chmod is not a Windows ACL guarantee.
        try:
            root.relative_to(Path.home())
        except ValueError:
            raise PlanError("model_cache_io_failed") from None
    missing = []
    current = root
    while True:
        _remaining(deadline, cancel_event)
        try:
            info = current.lstat()
        except FileNotFoundError:
            missing.append(current)
            current = current.parent
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise PlanError("model_cache_io_failed")
        break
    for directory in reversed(missing):
        _remaining(deadline, cancel_event)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        _private_info(directory, directory=True)
    return root, _identity(_private_info(root, directory=True))


def _verify_entry(root, root_identity, entry, name, expected_size, checksum, deadline, cancel_event):
    _remaining(deadline, cancel_event)
    _check_root(root, root_identity)
    try:
        entry_info = _private_info(entry, directory=True)
    except FileNotFoundError:
        return False
    path = entry / name
    info = _private_info(path, directory=False)
    if info.st_size != expected_size:
        raise PlanError("artifact_size_mismatch")
    digest = hashlib.sha256()
    total = 0
    with open_regular(path, ReadBudget(expected_size)) as stream:
        while True:
            _remaining(deadline, cancel_event)
            chunk = stream.read(CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    _remaining(deadline, cancel_event)
    if total != expected_size:
        raise PlanError("artifact_size_mismatch")
    if "sha256:" + digest.hexdigest() != checksum:
        raise PlanError("artifact_checksum_mismatch")
    _check_root(root, root_identity)
    if _identity(_private_info(entry, directory=True)) != _identity(entry_info):
        raise PlanError("model_cache_io_failed")
    return True


def _network_failure(error, deadline, cancel_event):
    if isinstance(error, HTTPError):
        error.close()
    _remaining(deadline, cancel_event)
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(error, HTTPError):
        retry = error.code in (408, 429) or 500 <= error.code <= 599
    else:
        retry = (isinstance(reason, (TimeoutError, ConnectionError,
                                     http.client.IncompleteRead, http.client.RemoteDisconnected))
                 or isinstance(error, URLError)
                 or isinstance(reason, OSError) and reason.errno in {
                     errno.ECONNRESET, errno.ECONNABORTED, errno.ECONNREFUSED,
                     errno.ETIMEDOUT, errno.EPIPE, errno.ENETUNREACH, errno.EHOSTUNREACH,
                 })
        if isinstance(reason, ssl.SSLError):
            retry = False
    if retry and isinstance(reason, TimeoutError):
        raise PlanError("_model_download_retry_timeout") from None
    raise PlanError("_model_download_retry" if retry else "model_download_failed") from None


def _headers(response, expected_size):
    status = getattr(response, "status", None)
    if status is None:
        getcode = getattr(response, "getcode", None)
        status = getcode() if getcode is not None else 200
    if status != 200:
        retry = status in (408, 429) or isinstance(status, int) and 500 <= status <= 599
        raise PlanError("_model_download_retry" if retry else "model_download_failed")
    get_all = getattr(response.headers, "get_all", None)
    encodings = (get_all("Content-Encoding", []) if get_all is not None
                 else [response.headers.get("Content-Encoding", "identity")])
    if len(encodings) > 1 or any(value.strip().lower() != "identity" for value in encodings):
        raise PlanError("model_download_failed")
    lengths = (get_all("Content-Length", []) if get_all is not None
               else [response.headers["Content-Length"]] if "Content-Length" in response.headers
               else [])
    if lengths:
        if len(lengths) != 1:
            raise PlanError("model_download_failed")
        value = lengths[0].strip()
        if not value or not value.isascii() or not value.isdecimal() or len(value) > 20:
            raise PlanError("model_download_failed")
        if int(value) != expected_size:
            raise PlanError("artifact_size_mismatch")


def _download(source, destination, expected_size, checksum, deadline, cancel_event):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(destination, flags, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        if os.name == "posix":
            os.fchmod(output.fileno(), 0o600)
        digest = hashlib.sha256()
        total = 0
        try:
            with _open_url(source, _remaining(deadline, cancel_event),
                           cancel_event=cancel_event) as response:
                _remaining(deadline, cancel_event)
                _headers(response, expected_size)
                reader = getattr(response, "read1", None) or response.read
                while True:
                    remaining = _remaining(deadline, cancel_event)
                    active_socket = _response_socket(response)
                    if active_socket is not None:
                        active_socket.settimeout(remaining)
                    chunk = reader(min(CHUNK_BYTES, expected_size - total + 1))
                    _remaining(deadline, cancel_event)
                    if not isinstance(chunk, bytes):
                        raise PlanError("model_download_failed")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_size:
                        raise PlanError("artifact_size_mismatch")
                    try:
                        output.write(chunk)
                    except OSError as error:
                        raise _write_failure(error) from None
                    digest.update(chunk)
        except (OSError, URLError, http.client.HTTPException, ValueError) as error:
            if isinstance(error, PlanError):
                raise
            _network_failure(error, deadline, cancel_event)
        if total != expected_size:
            raise PlanError("artifact_size_mismatch")
        if "sha256:" + digest.hexdigest() != checksum:
            raise PlanError("artifact_checksum_mismatch")
        try:
            output.flush()
            os.fsync(output.fileno())
        except OSError as error:
            raise _write_failure(error) from None
    _remaining(deadline, cancel_event)


def _cleanup_staging(staging, identity, name):
    try:
        info = _private_info(staging, directory=True)
    except FileNotFoundError:
        return
    if _identity(info) != identity:
        raise PlanError("model_cache_io_failed")
    try:
        (staging / name).unlink()
    except FileNotFoundError:
        pass
    # Never walk/delete unknown contents or any other writer's partial directory.
    staging.rmdir()


def _remove_empty_entry(entry, identity):
    try:
        if _identity(_private_info(entry, directory=True)) != identity:
            raise PlanError("model_cache_io_failed")
        entry.rmdir()
    except FileNotFoundError:
        pass
    except OSError as error:
        if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
            raise


def _acquire(artifact, name, path_key, size, cache_root, deadline, cancel_event, max_attempts):
    checksum = artifact["checksum"]
    key = canonical_digest(artifact).removeprefix("sha256:")
    root, root_identity = _prepare_root(cache_root, deadline, cancel_event)
    entry = root / key
    result = {path_key: entry / name, "cache_key": key,
              "cache_hit": True, "attempts": 0, "checksum": checksum,
              "size_bytes": size, "server_consent_verified": False}
    # A complete, verified cached artifact needs no new space.
    if _verify_entry(root, root_identity, entry, name, size, checksum, deadline, cancel_event):
        return result
    for attempt in range(1, max_attempts + 1):
        _remaining(deadline, cancel_event)
        _check_root(root, root_identity)
        _check_free_space(root, size)
        staging = Path(tempfile.mkdtemp(prefix=".partial-", dir=root))
        staging_identity = _identity(_private_info(staging, directory=True))
        created_entry = None
        try:
            _download(artifact["source"], staging / name, size, checksum,
                      deadline, cancel_event)
            _check_root(root, root_identity)
            try:
                entry.mkdir(mode=0o700)
                created_entry = _identity(_private_info(entry, directory=True))
            except FileExistsError:
                _private_info(entry, directory=True)
            _remaining(deadline, cancel_event)
            try:
                # Same-volume hard links atomically refuse any existing destination.
                os.link(staging / name, entry / name)
                result.update(cache_hit=False, attempts=attempt)
            except FileExistsError:
                if not _verify_entry(root, root_identity, entry, name, size, checksum,
                                     deadline, cancel_event):
                    raise PlanError("model_cache_io_failed") from None
                result.update(cache_hit=True, attempts=attempt)
            return result
        except PlanError as error:
            if error.code not in ("_model_download_retry", "_model_download_retry_timeout"):
                raise
            _remaining(deadline, cancel_event)
            if attempt == max_attempts:
                code = ("model_download_timeout" if error.code == "_model_download_retry_timeout"
                        else "model_download_failed")
                raise PlanError(code) from None
        finally:
            try:
                _check_root(root, root_identity)
                _cleanup_staging(staging, staging_identity, name)
                if created_entry is not None:
                    _remove_empty_entry(entry, created_entry)
            except (OSError, PlanError):
                raise PlanError("model_cache_io_failed") from None
        delay = min(0.1 * 2 ** (attempt - 1), _remaining(deadline, cancel_event))
        if cancel_event is None:
            time.sleep(delay)
        else:
            cancel_event.wait(delay)
    raise PlanError("model_download_failed")


def acquire_model(spec, cache_root, *, approved_digest, cancel_event=None,
                  timeout_seconds=60, max_attempts=3, draft=False):
    """Acquire public pinned GGUF bytes, requiring approval even on cache hits.

    The full request is deep-copied and validated before any network or cache
    mutation. Its exact development digest must match ``approved_digest``. This
    is NOT product/server authorization; ``server_consent_verified`` is always
    False. The artifact digest selects a cache entry; every hit is rehashed.

    Returns model_path (Path), cache_key (64 hex characters), cache_hit (bool),
    attempts (network attempts, zero for a preexisting hit), checksum (sha256:
    digest), size_bytes (int), and server_consent_verified (False).

    HTTPS downloads have one monotonic deadline and at most three fresh attempts.
    Cancellation interrupts active sockets and is checked between bounded reads
    and during retry waits. Blocking OS DNS and filesystem calls cannot be forcibly
    interrupted. The real transport interrupts slow-trickling sockets at the deadline;
    replacement transports must honor timeout/cancellation. Signed redirect URLs
    and response bodies are never included in error messages.

    Cache directories/files are private (0700/0600 on POSIX). On Windows the root
    must be under the user's home; deployment must enforce per-user ACLs because
    chmod is not an ACL guarantee. The private root must not be concurrently
    modified by an untrusted same-user process; this is not sandbox containment.

    Publication requires same-volume hard-link support and atomically creates a
    complete FILE without replacing an existing file. An entry directory can
    briefly be empty; readers fail closed rather than trusting incomplete entries.
    Only this call's staging file/directory and its own empty entry are removed.
    SIGKILL/power loss can leave .partial-* directories or an empty entry; these
    are never automatically adopted or scavenged. Corrupt/foreign entries are
    preserved and require deliberate operator remediation. Cleanup failures are
    errors, never successful results. No model parsing or execution occurs here.

    Size is capped by the request contract (``MAX_ARTIFACT_BYTES``). Before each
    download attempt the cache volume must have ``required_free_bytes(size)``
    available (size plus max(1 GiB, 10%)), else ``artifact_insufficient_storage``
    with nothing fetched; a verified cache hit needs no space. A full disk while
    writing yields the same code and the partial file is removed. Bytes stream in
    ``CHUNK_BYTES`` pieces and are hashed as they arrive; nothing is buffered whole.

    ``draft`` selects the request's speculative draft GGUF instead. Its cache entry
    is keyed as if it were a target ``model_artifact`` (same pin, ``id`` "model"),
    so a GGUF already cached as some job's target is only re-verified.
    """
    snapshot, finite_timeout = _checked_request(spec, approved_digest, timeout_seconds, max_attempts)
    if draft:
        if "speculative" not in snapshot:
            raise PlanError("invalid_runner_request")
        artifact = dict(snapshot["speculative"]["draft"], id="model")
        if artifact["download_bytes"] != artifact["installed_bytes"]:
            raise PlanError("artifact_size_mismatch")
        _https_url(artifact["source"])
        return _acquire_checked(artifact, "model.gguf", "model_path", artifact["installed_bytes"], cache_root,
                                finite_timeout, cancel_event, max_attempts)
    artifact = snapshot["model_artifact"]
    model_file = snapshot["model_layout"]["files"][0]
    if (artifact["download_bytes"] != artifact["installed_bytes"]
            or model_file["size_bytes"] != artifact["installed_bytes"]):
        raise PlanError("artifact_size_mismatch")
    if model_file["checksum"] != artifact["checksum"]:
        raise PlanError("artifact_checksum_mismatch")
    name = model_file["path"]
    if (model_file["role"] != "weights" or PurePosixPath(name).is_absolute()
            or "\\" in name or ":" in name or "\x00" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
            or PurePosixPath(name).suffix.lower() != ".gguf"):
        raise PlanError("invalid_runner_request")
    _https_url(artifact["source"])
    return _acquire_checked(snapshot["model_artifact"], "model.gguf", "model_path",
                            artifact["installed_bytes"], cache_root, finite_timeout,
                            cancel_event, max_attempts)


def acquire_runtime(spec, cache_root, *, approved_digest, cancel_event=None,
                    timeout_seconds=60, max_attempts=3, extra_index=None):
    """Acquire the request's pinned runtime archive bytes under acquire_model's rules.

    The same approval, deadline, retry, cancellation, privacy, publication and
    rehash-on-hit boundaries apply (including the shared ``model_download_*``,
    ``artifact_insufficient_storage`` and ``model_cache_io_failed`` error codes,
    and the same free-space rule). The archive is cached unextracted as
    ``runtime.archive`` with exactly ``download_bytes`` bytes; the runner later
    snapshots, inspects and extracts it per job. Returns ``runtime_path`` instead
    of ``model_path``; nothing is extracted or executed here. ``extra_index``
    selects one ``runtime_extras`` archive of a GPU request instead (its own
    cache entry, keyed by that artifact's digest).
    """
    snapshot, finite_timeout = _checked_request(spec, approved_digest, timeout_seconds, max_attempts)
    if extra_index is None:
        artifact = snapshot["runtime_artifact"]
    else:
        extras = snapshot.get("runtime_extras", [])
        if type(extra_index) is not int or not 0 <= extra_index < len(extras):
            raise PlanError("invalid_runner_request")
        artifact = extras[extra_index]
    _https_url(artifact["source"])
    return _acquire_checked(artifact, "runtime.archive", "runtime_path", artifact["download_bytes"],
                            cache_root, finite_timeout, cancel_event, max_attempts)


def acquire_model_files(spec, cache_root, *, approved_digest, cancel_event=None,
                        timeout_seconds=60, max_attempts=3, draft=False):
    """Acquire every pinned file of an MLX request's model under acquire_model's rules.

    The request (whose validation already recomputed the model's canonical
    manifest digest from these files) is approved as a whole; each file then
    gets its own cache entry keyed by that file's pin, its own deadline of
    ``timeout_seconds`` and the same free-space, retry, rehash-on-hit and
    publication rules. Returns ``model_paths`` (one Path per file, in request
    order) and ``cache_hits`` (how many were already cached and re-verified).
    ``draft`` selects the speculative draft model instead; a file pinned
    identically for both (or for an earlier job's target) shares one cache entry.
    """
    snapshot, finite_timeout = _checked_request(spec, approved_digest, timeout_seconds, max_attempts)
    model = (snapshot.get("speculative") or {}).get("draft") if draft else snapshot.get("model")
    files = (model or {}).get("files")
    if not isinstance(files, list) or not files:
        raise PlanError("invalid_runner_request")
    paths, hits = [], 0
    for item in files:
        _https_url(item["source"])
        result = _acquire_checked(item, "model.file", "model_path", item["size_bytes"], cache_root,
                                  finite_timeout, cancel_event, max_attempts)
        paths.append(result["model_path"])
        hits += result["cache_hit"]
    return {"model_paths": paths, "cache_hits": hits, "checksum": model["checksum"],
            "size_bytes": model["size_bytes"], "server_consent_verified": False}


def _checked_request(spec, approved_digest, timeout_seconds, max_attempts):
    snapshot = deepcopy(spec)
    digest = validate_request(snapshot)
    if not isinstance(approved_digest, str) or digest != approved_digest:
        raise PlanError("development_approval_mismatch")
    if (type(timeout_seconds) not in (int, float) or timeout_seconds <= 0
            or type(max_attempts) is not int or not 1 <= max_attempts <= 3):
        raise PlanError("invalid_download_options")
    try:
        finite_timeout = float(timeout_seconds)
    except (OverflowError, ValueError):
        raise PlanError("invalid_download_options") from None
    if not math.isfinite(finite_timeout):
        raise PlanError("invalid_download_options")
    return snapshot, finite_timeout


# Slowest sustained link still served: a large artifact gets at least size / this rate seconds,
# so a 9 GB model on a slow home link is not cut off by a fixed per-artifact budget.
MIN_DOWNLOAD_BYTES_PER_SECOND = 512 * 1024


def download_budget(timeout, size):
    """Seconds allowed for one artifact: the configured timeout or the size at the minimum rate."""
    return max(timeout, size / MIN_DOWNLOAD_BYTES_PER_SECOND) if isinstance(size, int) and size > 0 else timeout


def _acquire_checked(artifact, name, path_key, size, cache_root, timeout, cancel_event, max_attempts):
    deadline = time.monotonic() + download_budget(timeout, size)
    try:
        return _acquire(artifact, name, path_key, size, cache_root, deadline, cancel_event, max_attempts)
    except (OSError, TypeError, ValueError) as error:
        if isinstance(error, PlanError):
            # Drop network exception chains that may contain signed redirect URLs.
            raise PlanError(error.code, error.field) from None
        raise PlanError("model_cache_io_failed") from None
