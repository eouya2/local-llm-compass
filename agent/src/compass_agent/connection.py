"""Bounded contract client; credentials live only in this process's memory."""
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import stat
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit


_MAX_RESPONSE_BYTES = 64 * 1024
# Only lease grants carry complete target/draft model manifests (up to 512 files each).
_MAX_LEASE_RESPONSE_BYTES = 8 * 1024 * 1024
# Backend body limit (catalog.body); the upload response echoes the report.
_MAX_UPLOAD_BYTES = 1024 * 1024
_PAGE_SIZE = 100
_MAX_PAGES = 100
_MAX_JSON_DEPTH = 16
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9\-._~+/]+=*\Z")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)\Z")
_STATUS_CODES = {
    400: ("INVALID_REQUEST", "invalid_request"),
    401: ("UNAUTHENTICATED", "auth_required"),
    403: ("FORBIDDEN", "forbidden"),
    404: ("NOT_FOUND", "not_found"),
    409: ("CONFLICT", "conflict"),
    501: ("NOT_IMPLEMENTED", "not_implemented"),
    503: ("UNAVAILABLE", "unavailable"),
}
_FAILURE_CODES = frozenset({
    "invalid_configuration", "invalid_secret", "invalid_version", "invalid_response",
    "response_too_large", "redirect_refused", "unexpected_status", "timeout",
    "transport_disconnected", "tls_error", "auth_required", "credential_expired",
    "enrollment_already_attempted", "runner_mismatch", "runner_inactive", "runner_revoked",
    "connection_failed", "invalid_report", "report_too_large", "invalid_job_upload",
    "job_upload_too_large", "artifact_changed", "artifact_write_failed",
} | {pair[1] for pair in _STATUS_CODES.values()})
_DIAGNOSTIC_STATES = frozenset({"queued", "running", "succeeded", "failed", "cancelled", "timed_out"})
_JOB_STATES = _DIAGNOSTIC_STATES
_JOB_KEYS = frozenset({"job_id", "owner_id", "host_id", "recommendation_id", "candidate_id", "plan_id",
                       "consent_id", "configuration", "dataset", "input", "status", "cancel_requested",
                       "retry_of_job_id"})
_LEASE_KEYS = frozenset({"job", "lease_id", "expires_at"})
_LEASE_GRANT_KEYS = _LEASE_KEYS | {"runtime", "model"}
_LEASE_OPTIONAL_KEYS = frozenset({"speculative", "dataset_manifest", "adapter"})
_LOG_KEYS = frozenset({"log_id", "sequence", "recorded_at", "level", "message"})
_JOB_FAILURE = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_MAX_SEQUENCE = 2 ** 63 - 1
# Job POST bodies stay far below the backend body limit; logs are previews, not transcripts.
_MAX_JOB_UPLOAD_BYTES = 64 * 1024
_MAX_LOG_ENTRIES = 100
_MAX_MESSAGE_CHARS = 4096
# C3 chat: a reply may carry 32000 characters (ensure_ascii JSON: up to 6 bytes each), and a
# chat/next answer carries the whole answered history; both stay far below these bounds.
MAX_CHAT_CONTENT_CHARS = 32000
MAX_CHAT_MESSAGE_CHARS = 8000
_MAX_CHAT_UPLOAD_BYTES = 256 * 1024
_MAX_CHAT_RESPONSE_BYTES = 8 * 1024 * 1024
_CHAT_ROLES = frozenset({"user", "assistant"})
# Transient outcomes of a job POST are retried with the SAME Idempotency-Key and body,
# so the server replays its stored response instead of applying the change twice.
_RETRYABLE = frozenset({"timeout", "transport_disconnected", "unavailable"})
JOB_ATTEMPTS = 3
# Adapter files stream from disk (never buffered whole); the server's per-file bound.
MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
# The two files of a leased MLX adapter (Lease.adapter), downloaded for a chat job.
ADAPTER_FILES = ("adapter_config.json", "adapters.safetensors")
_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}\Z")
_STORED_KEYS = frozenset({"artifact_id", "job_id", "file_name", "checksum", "size_bytes", "media_type", "uploaded_at"})
# Upload deadline: the request timeout plus this slowest accepted transfer rate.
_MIN_UPLOAD_BYTES_PER_SECOND = 512 * 1024
_BLOCK_BYTES = 64 * 1024


class _HashingReader:
    """File body for http.client: sends at most ``size`` bytes and hashes exactly what was sent."""

    def __init__(self, handle, size):
        self._handle = handle
        self._remaining = size
        self.digest = hashlib.sha256()
        self.sent = 0

    def read(self, amount=-1):
        if amount is None or amount < 0:
            amount = self._remaining
        chunk = self._handle.read(min(amount, self._remaining))
        self._remaining -= len(chunk)
        self.sent += len(chunk)
        self.digest.update(chunk)
        return chunk


def _file_digest(handle):
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    return "sha256:" + digest.hexdigest()


class ConnectionFailure(Exception):
    """Only fixed local codes and an HTTP status may escape the transport."""

    def __init__(self, code, http_status=None):
        self.code = code if isinstance(code, str) and code in _FAILURE_CODES else "connection_failed"
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        super().__init__(self.code)


def transient(error):
    """A failure that says nothing about the credential: timeouts, dropped transports and 5xx replies
    (a stopped API behind the web proxy answers 502/503/504). The same request may succeed later."""
    return error.code in _RETRYABLE or (error.code in ("unexpected_status", "invalid_response")
                                        and error.http_status is not None and 500 <= error.http_status <= 599)


def _text(value):
    return isinstance(value, str) and 1 <= len(value) <= 4096 and bool(value.strip())


def _utcnow():
    return datetime.now(timezone.utc)


def _rate(value):
    return type(value) is float and math.isfinite(value) and value >= 0


def _performance_ok(value):
    """C3 ChatMessage ``performance``: null or the runtime's rates for one reply."""
    return value is None or (
        isinstance(value, dict)
        and value.keys() == {"generation_tokens_per_second", "prompt_tokens_per_second", "generated_tokens"}
        and _rate(value["generation_tokens_per_second"])
        and (value["prompt_tokens_per_second"] is None or _rate(value["prompt_tokens_per_second"]))
        and type(value["generated_tokens"]) is int and value["generated_tokens"] >= 0)



def _expiry(value):
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.astimezone(timezone.utc)


def _json(payload):
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _strict_json(raw):
    text = raw.decode("utf-8", errors="strict")
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_JSON_DEPTH:
                raise ValueError
        elif char in "]}":
            depth -= 1

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError
        return result

    return json.loads(text, object_pairs_hook=pairs, parse_constant=reject_constant,
                      parse_float=finite_float)


def _valid_error(payload, status):
    if not isinstance(payload, dict) or not {"code", "message", "request_id"} <= payload.keys():
        return False
    if payload.keys() - {"code", "message", "request_id", "details"}:
        return False
    if payload["code"] != _STATUS_CODES[status][0] or not _text(payload["message"]):
        return False
    try:
        uuid.UUID(payload["request_id"])
    except (ValueError, TypeError, AttributeError):
        return False
    details = payload.get("details", [])
    return isinstance(details, list) and all(
        isinstance(detail, dict) and detail.keys() == {"field", "code"}
        and isinstance(detail["field"], str)
        and (not detail["field"] or detail["field"].startswith("/"))
        and _text(detail["code"])
        for detail in details
    )


class AgentClient:
    """One foreground enrollment session: no redirects or persistence, and no retries except
    bounded same-Idempotency-Key replays of job POSTs after transient transport failures.

    Job requests may run on a worker thread beside heartbeats; a 401 on either
    drops the shared credential, which then ends the whole session.
    """

    def __init__(self, base_url, host_id, runner_id, *, timeout=10.0,
                 allow_insecure_loopback=False):
        try:
            if (not isinstance(base_url, str) or not base_url or
                    any(ord(char) <= 32 or ord(char) >= 127 for char in base_url) or
                    any(char in base_url for char in "\\?#")):
                raise ValueError
            origin = urlsplit(base_url)
            if (origin.scheme not in {"http", "https"} or not origin.netloc or
                    origin.username is not None or origin.password is not None or
                    origin.path not in {"", "/"}):
                raise ValueError
            hostname = origin.hostname
            if not hostname:
                raise ValueError
            authority = (r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?" if ":" in hostname
                         else r"[A-Za-z0-9.-]+(?::[0-9]+)?")
            if not re.fullmatch(authority, origin.netloc) or len(hostname) > 253:
                raise ValueError
            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                           for label in (hostname[:-1] if hostname.endswith(".") else hostname).split(".")):
                    raise ValueError
            if "%" in hostname or (origin.scheme == "http" and not (
                    allow_insecure_loopback is True and hostname in {"127.0.0.1", "::1"})):
                raise ValueError
            port = origin.port
            if port is not None and not 1 <= port <= 65535:
                raise ValueError
            if (not isinstance(host_id, str) or not _ID.fullmatch(host_id) or
                    not isinstance(runner_id, str) or not _ID.fullmatch(runner_id)):
                raise ValueError
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError
            if not math.isfinite(timeout) or not 0 < timeout <= threading.TIMEOUT_MAX:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_configuration") from None
        self._hostname = hostname
        self._port = port
        self._secure = origin.scheme == "https"
        self._timeout = float(timeout)
        self._host_id = host_id
        self._runner_id = runner_id
        self._token = None
        self._expires_at = None
        self._enrollment_attempted = False

    @property
    def expires_at(self):
        """Timezone-aware UTC expiry, or None when no credential is held."""
        return self._expires_at

    def close(self):
        self._token = None
        self._expires_at = None
    def credential(self):
        """Export only for an explicitly consented owner-only service credential file."""
        self._require_credential()
        return {"access_token": self._token, "token_type": "Bearer",
                "expires_at": self._expires_at.isoformat()}

    def resume(self, credential):
        """Restore an unexpired scoped credential; never enroll or renew it implicitly."""
        self.close()
        try:
            if (credential.keys() != {"access_token", "token_type", "expires_at"}
                    or not isinstance(credential["access_token"], str)
                    or not _TOKEN.fullmatch(credential["access_token"])
                    or credential["token_type"] != "Bearer"):
                raise ValueError
            expires = _expiry(credential["expires_at"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ConnectionFailure("invalid_configuration") from None
        if expires <= _utcnow():
            raise ConnectionFailure("credential_expired")
        self._token = credential["access_token"]
        self._expires_at = expires


    def enroll(self, secret):
        if self._enrollment_attempted:
            raise ConnectionFailure("enrollment_already_attempted")
        if not _text(secret):
            raise ConnectionFailure("invalid_secret")
        self._enrollment_attempted = True
        self.close()
        payload = self._request("POST", self._runner_path("enrollment"), _json({"enrollment_secret": secret}))
        try:
            if not isinstance(payload, dict) or payload.keys() != {"access_token", "token_type", "expires_at"}:
                raise ValueError
            token = payload["access_token"]
            if not _text(token) or not _TOKEN.fullmatch(token) or payload["token_type"] != "Bearer":
                raise ValueError
            expires_at = _expiry(payload["expires_at"])
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_response", 200) from None
        if expires_at <= _utcnow():
            raise ConnectionFailure("credential_expired", 200)
        self._token = token
        self._expires_at = expires_at

    def heartbeat(self, version="0.1.0"):
        self._require_credential()
        if not _text(version):
            raise ConnectionFailure("invalid_version")
        try:
            payload = self._request("POST", self._runner_path("heartbeat"), _json({"version": version}),
                                    authenticated=True)
            if (not isinstance(payload, dict) or
                    payload.keys() != {"runner_id", "host_id", "kind", "state", "credential_expires_at"} or
                    not isinstance(payload["runner_id"], str) or not _ID.fullmatch(payload["runner_id"]) or
                    not isinstance(payload["host_id"], str) or not _ID.fullmatch(payload["host_id"]) or
                    payload["kind"] not in ("agent", "worker") or
                    payload["state"] not in ("pending", "active", "revoked", "offline")):
                raise ConnectionFailure("invalid_response", 200)
            if (payload["runner_id"] != self._runner_id or payload["host_id"] != self._host_id or
                    payload["kind"] != "agent"):
                raise ConnectionFailure("runner_mismatch", 200)
            if payload["state"] != "active":
                raise ConnectionFailure("runner_revoked" if payload["state"] == "revoked" else "runner_inactive", 200)
            try:
                renewed_expiry = _expiry(payload["credential_expires_at"])
            except (ValueError, TypeError, OverflowError):
                raise ConnectionFailure("invalid_response", 200) from None
            if self._token is None or self._expires_at is None:
                # A concurrent job request was rejected while the heartbeat was in flight.
                raise ConnectionFailure("auth_required")
            if renewed_expiry <= _utcnow():
                raise ConnectionFailure("credential_expired", 200)
            self._expires_at = renewed_expiry
            return payload
        except ConnectionFailure as error:
            # A rejected/uncertain heartbeat is never a connected session. Only a transient
            # transport/5xx failure keeps the credential, so a service may reconnect with it.
            if not transient(error):
                self.close()
            raise

    def pending_diagnostics(self):
        """IDs of this host's queued diagnostics, read through bounded ID-ordered pages."""
        base = "/api/v1/hosts/" + self._host_id + "/diagnostics?status=queued&limit=" + str(_PAGE_SIZE)
        pending, seen, after = [], set(), None
        for _ in range(_MAX_PAGES):
            page = self._authenticated("GET", base if after is None else base + "&after_id=" + after)
            if not isinstance(page, list) or len(page) > _PAGE_SIZE:
                raise ConnectionFailure("invalid_response", 200)
            for item in page:
                after = self._diagnostic(item)["diagnostic_id"]
                if after in seen:
                    raise ConnectionFailure("invalid_response", 200)
                seen.add(after)
                if item["status"] == "queued":
                    pending.append(after)
            if len(page) < _PAGE_SIZE:
                return pending
        raise ConnectionFailure("response_too_large", 200)

    def diagnostic_event(self, diagnostic_id, status, error_code=None):
        """Post running, or failed with a fixed upper-case code; never raw exception text."""
        payload = self._authenticated(
            "POST", "/api/v1/hosts/" + self._host_id + "/diagnostics/" + diagnostic_id + "/events",
            _json({"status": status, "error_code": error_code}))
        if self._diagnostic(payload, diagnostic_id)["status"] != status:
            raise ConnectionFailure("invalid_response", 200)

    def upload_report(self, diagnostic_id, report):
        """Upload one HW-01 report; the server stores it and marks the diagnostic succeeded."""
        try:
            report_id = report["report_id"]
            if not isinstance(report_id, str) or not _ID.fullmatch(report_id):
                raise ValueError
            body = _json({"diagnostic_id": diagnostic_id, "report": report})
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise ConnectionFailure("invalid_report") from None
        if len(body) > _MAX_UPLOAD_BYTES:
            raise ConnectionFailure("report_too_large")
        payload = self._authenticated("POST", "/api/v1/hosts/" + self._host_id + "/capabilities?response=receipt",
                                      body, success=201)
        try:
            if (not isinstance(payload, dict) or
                    payload.keys() != {"diagnostic_id", "report_id", "host_id", "received_at"} or
                    payload["diagnostic_id"] != diagnostic_id or payload["host_id"] != self._host_id or
                    payload["report_id"] != report_id):
                raise ValueError
            _expiry(payload["received_at"])
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_response", 201) from None
        return report_id

    def claim_job(self, attempts=JOB_ATTEMPTS):
        """Claim at most one job; None when the server has nothing for this runner.

        A granted lease is returned as {job, lease_id, expires_at (aware UTC),
        runtime, model}. Only the envelope is checked here; the job worker
        decides whether the job content may be executed.
        """
        return self._lease(self._replayable(
            self._runner_path("jobs/claim"), {}, attempts, limit=_MAX_LEASE_RESPONSE_BYTES))

    def renew_lease(self, job_id, lease_id, attempts=JOB_ATTEMPTS):
        """Extend the lease; the reply must be the same job and lease."""
        self._job_ids(job_id, lease_id)
        lease = self._lease(self._replayable("/api/v1/jobs/" + job_id + "/lease",
                                             {"lease_id": lease_id}, attempts, limit=_MAX_LEASE_RESPONSE_BYTES))
        if lease is None or lease["job"]["job_id"] != job_id or lease["lease_id"] != lease_id:
            raise ConnectionFailure("invalid_response", 200)
        return lease

    def job_event(self, job_id, lease_id, sequence, progress, message, attempts=JOB_ATTEMPTS):
        """Post a `running` progress event (fixed agent text, never local paths); returns the Job."""
        self._job_ids(job_id, lease_id)
        if (type(sequence) is not int or not 0 < sequence <= _MAX_SEQUENCE or type(progress) is not int
                or not 0 <= progress <= 100 or not (message is None or _text(message))):
            raise ConnectionFailure("invalid_job_upload")
        payload = self._replayable("/api/v1/jobs/" + job_id + "/events", {
            "lease_id": lease_id, "sequence": sequence, "status": "running",
            "progress": progress, "message": message}, attempts)
        return self._job(payload, job_id)

    def upload_logs(self, job_id, lease_id, entries, attempts=JOB_ATTEMPTS):
        """Upload 1..100 bounded, already-redacted log entries; the server acknowledges them."""
        self._job_ids(job_id, lease_id)
        try:
            if not isinstance(entries, list) or not 1 <= len(entries) <= _MAX_LOG_ENTRIES:
                raise ValueError
            for entry in entries:
                if (not isinstance(entry, dict) or entry.keys() != _LOG_KEYS
                        or not isinstance(entry["log_id"], str) or not _ID.fullmatch(entry["log_id"])
                        or type(entry["sequence"]) is not int
                        or not 0 < entry["sequence"] <= _MAX_SEQUENCE
                        or entry["level"] not in ("info", "warning", "error")
                        or not _text(entry["message"])):
                    raise ValueError
                _expiry(entry["recorded_at"])
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_job_upload") from None
        payload = self._replayable("/api/v1/jobs/" + job_id + "/logs",
                                   {"lease_id": lease_id, "entries": entries}, attempts, success=202)
        if not isinstance(payload, dict) or payload.keys() != {"accepted"} or payload["accepted"] is not True:
            raise ConnectionFailure("invalid_response", 202)

    def submit_result(self, job_id, lease_id, sequence, status, execution_validation, failure_code,
                      artifacts, attempts=JOB_ATTEMPTS, *, training_metrics=None):
        """Submit the terminal result; the server releases the lease and stores it atomically."""
        self._job_ids(job_id, lease_id)
        if (type(sequence) is not int or not 0 < sequence <= _MAX_SEQUENCE
                or status not in ("succeeded", "failed", "cancelled")
                or execution_validation not in ("PASSED", "FAILED", "NOT_TESTED")
                or (execution_validation == "PASSED") != (status == "succeeded")
                or not (failure_code is None or isinstance(failure_code, str)
                        and _JOB_FAILURE.fullmatch(failure_code))
                or not isinstance(artifacts, list)):
            raise ConnectionFailure("invalid_job_upload")
        value = {"job_id": job_id, "status": status, "execution_validation": execution_validation,
                 "failure_code": failure_code, "artifacts": artifacts, "lease_id": lease_id,
                 "sequence": sequence}
        if training_metrics is not None:
            value["training_metrics"] = training_metrics
        payload = self._replayable("/api/v1/jobs/" + job_id + "/result", value, attempts)
        if (not isinstance(payload, dict)
                or payload.keys() not in ({"job_id", "status", "execution_validation", "failure_code", "artifacts"},
                                         {"job_id", "status", "execution_validation", "failure_code", "artifacts", "training_metrics"})
                or payload["job_id"] != job_id or payload["status"] != status
                or payload["execution_validation"] != execution_validation
                or not isinstance(payload["artifacts"], list)):
            raise ConnectionFailure("invalid_response", 200)
        return payload

    def confirm_stop(self, job_id, lease_id, attempts=JOB_ATTEMPTS):
        """Report that this runner stopped the job after losing ``lease_id``; returns the stop record.

        The server accepts it only from this runner's live credential, only once the lease has
        expired or been released; the reply is {job_id, status, stopped_at (aware UTC)}.
        """
        self._job_ids(job_id, lease_id)
        payload = self._replayable("/api/v1/jobs/" + job_id + "/stop-confirmation", {"lease_id": lease_id}, attempts)
        try:
            if (not isinstance(payload, dict) or payload.keys() != {"job_id", "status", "stopped_at"}
                    or payload["job_id"] != job_id
                    or payload["status"] not in ("succeeded", "failed", "cancelled", "timed_out")):
                raise ValueError
            stopped_at = _expiry(payload["stopped_at"])
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_response", 200) from None
        return {"job_id": job_id, "status": payload["status"], "stopped_at": stopped_at}

    def fetch_dataset_file(self, job_id, lease_id, name, max_bytes):
        """Bounded authenticated raw dataset download, without redirects or retries."""
        self._job_ids(job_id, lease_id)
        if (name not in {"manifest.json", "train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"}
                or type(max_bytes) is not int or not 1 <= max_bytes <= 1024 * 1024):
            raise ConnectionFailure("invalid_configuration")
        self._require_credential()
        try:
            return self._request("GET", "/api/v1/jobs/" + job_id + "/dataset/files/" + name
                                 + "?lease_id=" + lease_id, authenticated=True, limit=max_bytes, raw=True)
        except ConnectionFailure as error:
            if error.http_status == 401:
                self.close()
            raise

    def fetch_adapter_file(self, job_id, lease_id, name, destination, checksum, size_bytes,
                           attempts=JOB_ATTEMPTS):
        """Stream one leased adapter file of chat job ``job_id`` into the new owner-only ``destination``.

        Size and SHA-256 are enforced while the bytes arrive (``artifact_changed`` on any difference);
        a failed attempt leaves no file. Transient failures retry the idempotent GET from the start.
        """
        self._job_ids(job_id, lease_id)
        if (name not in ADAPTER_FILES or not isinstance(checksum, str) or not _DIGEST.fullmatch(checksum)
                or type(size_bytes) is not int or not 1 <= size_bytes <= MAX_ARTIFACT_BYTES
                or type(attempts) is not int or not 1 <= attempts <= JOB_ATTEMPTS):
            raise ConnectionFailure("invalid_configuration")
        target = "/api/v1/jobs/" + job_id + "/adapter/files/" + name + "?lease_id=" + lease_id
        timeout = self._timeout + size_bytes / _MIN_UPLOAD_BYTES_PER_SECOND
        for attempt in range(1, attempts + 1):
            try:
                descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except (OSError, TypeError, ValueError):
                raise ConnectionFailure("artifact_write_failed") from None
            digest, complete = hashlib.sha256(), False

            def sink(chunk):
                digest.update(chunk)
                try:
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(descriptor, view):]
                except OSError:
                    raise ConnectionFailure("artifact_write_failed") from None

            try:
                self._require_credential()
                try:
                    status, headers, _ = self._request("GET", target, authenticated=True, limit=size_bytes,
                                                       raw=True, sink=sink, timeout=timeout)
                except ConnectionFailure as error:
                    # A body longer than the leased size is a mismatch, not a transport limit.
                    raise ConnectionFailure("artifact_changed" if error.code == "response_too_large"
                                            else error.code, error.http_status) from None
                if status != 200:
                    raise ConnectionFailure(_STATUS_CODES[status][1], status)
                if (os.fstat(descriptor).st_size != size_bytes or "sha256:" + digest.hexdigest() != checksum
                        or headers.get("x-checksum") != checksum):
                    raise ConnectionFailure("artifact_changed")
                complete = True
                return
            except ConnectionFailure as exc:
                if exc.code not in _RETRYABLE or attempt == attempts:
                    raise
            finally:
                os.close(descriptor)
                if not complete:
                    try:
                        os.unlink(destination)
                    except OSError:
                        pass
            time.sleep(0.2 * attempt)

    def upload_artifact(self, job_id, lease_id, artifact_id, name, path, checksum, size_bytes,
                        attempts=JOB_ATTEMPTS):
        """Stream one local adapter file to the server under the live lease; returns the receipt.

        The file is re-hashed before sending and hashed again as it is sent, so the server only
        ever records bytes this agent verified. A PUT of identical bytes is idempotent, so
        transient failures are retried with the same artifact id and the same bytes only.
        """
        self._job_ids(job_id, lease_id)
        if (not isinstance(artifact_id, str) or not _ID.fullmatch(artifact_id)
                or not isinstance(name, str) or not _ARTIFACT_NAME.fullmatch(name)
                or not isinstance(checksum, str) or not _DIGEST.fullmatch(checksum)
                or type(size_bytes) is not int or not 0 <= size_bytes):
            raise ConnectionFailure("invalid_job_upload")
        if size_bytes > MAX_ARTIFACT_BYTES:
            raise ConnectionFailure("job_upload_too_large")
        if type(attempts) is not int or not 1 <= attempts <= JOB_ATTEMPTS:
            raise ConnectionFailure("invalid_configuration")
        target = "/api/v1/jobs/" + job_id + "/artifacts/" + artifact_id + "?lease_id=" + lease_id + "&name=" + name
        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(size_bytes),
                   "X-Checksum": checksum}
        timeout = self._timeout + size_bytes / _MIN_UPLOAD_BYTES_PER_SECOND
        for attempt in range(1, attempts + 1):
            try:
                with self._artifact(path, checksum, size_bytes) as handle:
                    body = _HashingReader(handle, size_bytes)
                    self._require_credential()
                    try:
                        payload = self._request("PUT", target, body, authenticated=True, success=(201, 200),
                                                upload_headers=headers, timeout=timeout)
                    except ConnectionFailure as exc:
                        if exc.code == "auth_required":
                            self.close()
                        raise
                    if body.sent != size_bytes or "sha256:" + body.digest.hexdigest() != checksum:
                        raise ConnectionFailure("artifact_changed")
                if (not isinstance(payload, dict) or payload.keys() != _STORED_KEYS
                        or (payload["artifact_id"], payload["job_id"], payload["file_name"], payload["checksum"],
                            payload["size_bytes"], payload["media_type"]) != (
                            artifact_id, job_id, name, checksum, size_bytes, "application/octet-stream")):
                    raise ConnectionFailure("invalid_response", 200)
                return payload
            except ConnectionFailure as exc:
                if exc.code not in _RETRYABLE or attempt == attempts:
                    raise
            time.sleep(0.2 * attempt)

    @staticmethod
    def _artifact(path, checksum, size_bytes):
        """Open a regular, non-symlink file whose current bytes still match the runner's record."""
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except (OSError, TypeError, ValueError):
            raise ConnectionFailure("artifact_changed") from None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size != size_bytes:
                raise ConnectionFailure("artifact_changed")
            handle = os.fdopen(descriptor, "rb")
        except BaseException as error:
            os.close(descriptor)
            if isinstance(error, OSError):
                raise ConnectionFailure("artifact_changed") from None
            raise
        try:
            if _file_digest(handle) != checksum:
                raise ConnectionFailure("artifact_changed")
            handle.seek(0)
        except OSError:
            handle.close()
            raise ConnectionFailure("artifact_changed") from None
        except BaseException:
            handle.close()
            raise
        return handle

    def chat_next(self, job_id, lease_id, attempts=1):
        """The oldest pending chat message with the answered history before it, or None (204).

        Returns {"message_id", "content", "max_tokens" (int or None = job default), "history":
        [{"role", "content"}...]}. Content is owner data: it never reaches logs or events.
        """
        self._job_ids(job_id, lease_id)
        payload = self._replayable("/api/v1/jobs/" + job_id + "/chat/next", {"lease_id": lease_id}, attempts,
                                   limit=_MAX_CHAT_RESPONSE_BYTES, no_content=True)
        if payload is None:
            return None
        try:
            message, history = payload["message"], payload["history"]
            if (payload.keys() != {"message", "history"} or not isinstance(message, dict)
                    or message.keys() != {"message_id", "content", "max_tokens"}
                    or not isinstance(message["message_id"], str) or not _ID.fullmatch(message["message_id"])
                    or not isinstance(message["content"], str)
                    or not 1 <= len(message["content"]) <= MAX_CHAT_MESSAGE_CHARS
                    or not (message["max_tokens"] is None or type(message["max_tokens"]) is int
                            and 1 <= message["max_tokens"] <= 1024)
                    or not isinstance(history, list)
                    or any(not isinstance(item, dict) or item.keys() != {"role", "content"}
                           or item["role"] not in _CHAT_ROLES or not isinstance(item["content"], str)
                           or len(item["content"]) > MAX_CHAT_CONTENT_CHARS for item in history)):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ConnectionFailure("invalid_response", 200) from None
        return {"message_id": message["message_id"], "content": message["content"],
                "max_tokens": message["max_tokens"],
                "history": [{"role": item["role"], "content": item["content"]} for item in history]}

    def chat_reply(self, job_id, lease_id, message_id, content, status, performance, attempts=JOB_ATTEMPTS):
        """Post the assistant reply (``answered`` or ``failed``) to one chat message; returns its id."""
        self._job_ids(job_id, lease_id)
        if (not isinstance(message_id, str) or not _ID.fullmatch(message_id)
                or not isinstance(content, str) or len(content) > MAX_CHAT_CONTENT_CHARS or "\x00" in content
                or status not in ("answered", "failed") or not _performance_ok(performance)):
            raise ConnectionFailure("invalid_job_upload")
        payload = self._replayable(
            "/api/v1/jobs/" + job_id + "/chat/messages/" + message_id + "/reply",
            {"lease_id": lease_id, "content": content, "status": status, "performance": performance}, attempts,
            success=201, upload_limit=_MAX_CHAT_UPLOAD_BYTES, limit=_MAX_CHAT_RESPONSE_BYTES)
        if (not isinstance(payload, dict) or payload.get("job_id") != job_id or payload.get("role") != "assistant"
                or payload.get("status") != status or not isinstance(payload.get("message_id"), str)
                or not _ID.fullmatch(payload["message_id"])):
            raise ConnectionFailure("invalid_response", 201)
        return payload["message_id"]

    def _replayable(self, path, value, attempts, *, success=200, upload_limit=_MAX_JOB_UPLOAD_BYTES,
                    limit=_MAX_RESPONSE_BYTES, no_content=False):
        if type(attempts) is not int or not 1 <= attempts <= JOB_ATTEMPTS:
            raise ConnectionFailure("invalid_configuration")
        try:
            body = _json(value)
        except (ValueError, TypeError, RecursionError):
            raise ConnectionFailure("invalid_job_upload") from None
        if len(body) > upload_limit:
            raise ConnectionFailure("job_upload_too_large")
        key = str(uuid.uuid4())
        for attempt in range(1, attempts + 1):
            try:
                return self._authenticated("POST", path, body, success=success, idempotency_key=key, limit=limit,
                                           no_content=no_content)
            except ConnectionFailure as exc:
                if exc.code not in _RETRYABLE or attempt == attempts:
                    raise
            time.sleep(0.2 * attempt)

    def _job_ids(self, job_id, lease_id):
        if (not isinstance(job_id, str) or not _ID.fullmatch(job_id)
                or not isinstance(lease_id, str) or not _ID.fullmatch(lease_id)):
            raise ConnectionFailure("invalid_job_upload")

    def _job(self, payload, job_id=None):
        if (not isinstance(payload, dict) or payload.keys() != _JOB_KEYS
                or any(not isinstance(payload[key], str) or not _ID.fullmatch(payload[key])
                       for key in ("job_id", "owner_id", "host_id", "recommendation_id",
                                   "candidate_id", "plan_id", "consent_id"))
                or payload["host_id"] != self._host_id
                or job_id not in (None, payload["job_id"])
                or not isinstance(payload["status"], str) or payload["status"] not in _JOB_STATES
                or not isinstance(payload["cancel_requested"], bool)
                or not (payload["retry_of_job_id"] is None or isinstance(payload["retry_of_job_id"], str)
                        and _ID.fullmatch(payload["retry_of_job_id"]))
                or not isinstance(payload["configuration"], dict)
                or not (payload["dataset"] is None or isinstance(payload["dataset"], dict))
                or not (payload["input"] is None or isinstance(payload["input"], dict))):
            raise ConnectionFailure("invalid_response", 200)
        return payload

    def _lease(self, payload):
        try:
            if not isinstance(payload, dict):
                raise ValueError
            if payload.get("job") is None:
                # D5: runtime/model accompany a job only; an empty lease is all null.
                keys = payload.keys() - _LEASE_OPTIONAL_KEYS
                if (keys not in (_LEASE_KEYS, _LEASE_GRANT_KEYS)
                        or any(value is not None for value in payload.values())):
                    raise ValueError
                return None
            # Optional execution grants are checked deeply by the worker before any acquisition.
            if (payload.keys() - _LEASE_OPTIONAL_KEYS != _LEASE_GRANT_KEYS
                    or not isinstance(payload["lease_id"], str) or not _ID.fullmatch(payload["lease_id"])
                    or not isinstance(payload["runtime"], dict) or not isinstance(payload["model"], dict)
                    or any(payload.get(name) is not None and not isinstance(payload[name], dict)
                           for name in _LEASE_OPTIONAL_KEYS)):
                raise ValueError
            expires_at = _expiry(payload["expires_at"])
        except (ValueError, TypeError, OverflowError):
            raise ConnectionFailure("invalid_response", 200) from None
        lease = {"job": self._job(payload["job"]), "lease_id": payload["lease_id"],
                 "expires_at": expires_at, "runtime": payload["runtime"], "model": payload["model"],
                 "speculative": payload.get("speculative")}
        for name in ("dataset_manifest", "adapter"):
            if payload.get(name) is not None:
                lease[name] = payload[name]
        return lease

    def _require_credential(self):
        expires_at = self._expires_at
        if self._token is None or expires_at is None:
            raise ConnectionFailure("auth_required")
        if expires_at <= _utcnow():
            self.close()
            raise ConnectionFailure("credential_expired")

    def _authenticated(self, method, path, body=None, *, success=200, limit=_MAX_RESPONSE_BYTES,
                       idempotency_key=None, no_content=False):
        self._require_credential()
        try:
            return self._request(method, path, body, authenticated=True, success=success, limit=limit,
                                 idempotency_key=idempotency_key, no_content=no_content)
        except ConnectionFailure as exc:
            if exc.code == "auth_required":
                # Revoked or expired server-side: forget it, as a rejected heartbeat does.
                self.close()
            raise

    def _diagnostic(self, payload, diagnostic_id=None):
        if (not isinstance(payload, dict) or
                payload.keys() != {"diagnostic_id", "host_id", "status", "report_id"} or
                not isinstance(payload["diagnostic_id"], str) or not _ID.fullmatch(payload["diagnostic_id"]) or
                payload["host_id"] != self._host_id or
                not isinstance(payload["status"], str) or payload["status"] not in _DIAGNOSTIC_STATES or
                not (payload["report_id"] is None or
                     isinstance(payload["report_id"], str) and _ID.fullmatch(payload["report_id"])) or
                diagnostic_id not in (None, payload["diagnostic_id"])):
            raise ConnectionFailure("invalid_response", 200)
        return payload

    def _runner_path(self, operation):
        return "/api/v1/runners/" + self._runner_id + "/" + operation

    def _request(self, method, path, body=None, *, authenticated=False, success=200,
                 limit=_MAX_RESPONSE_BYTES, idempotency_key=None, no_content=False, raw=False,
                 upload_headers=None, timeout=None, sink=None):
        """``no_content``: a 204 reply (no body) is also a success and returns None.

        ``success`` may be a tuple of accepted statuses. ``upload_headers`` marks a streamed
        (file-like) body with its own Content-Type/Length; ``timeout`` overrides the deadline.
        ``sink`` receives a success body chunk by chunk (never buffered; ``limit`` still bounds it).
        """
        successes = success if isinstance(success, tuple) else (success,)
        request_id = str(uuid.uuid4())
        headers = {"Accept": "application/json", "X-Request-ID": request_id}
        if upload_headers is not None:
            headers.update(upload_headers)
        elif body is not None:
            headers["Content-Type"] = "application/json"
        if authenticated:
            # Another session thread may have dropped a rejected credential.
            token = self._token
            if token is None:
                raise ConnectionFailure("auth_required")
            headers["Authorization"] = "Bearer " + token
            if method == "POST":
                headers["Idempotency-Key"] = idempotency_key or str(uuid.uuid4())
        connection = None
        response = None
        response_socket = None
        timer = None
        timed_out = threading.Event()
        status = None
        deadline = time.monotonic() + (self._timeout if timeout is None else timeout)

        def interrupt():
            timed_out.set()
            sock = response_socket or (connection.sock if connection is not None else None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        try:
            if self._secure:
                connection = http.client.HTTPSConnection(self._hostname, self._port, timeout=self._timeout,
                                                        context=ssl.create_default_context(),
                                                        blocksize=_BLOCK_BYTES)
            else:
                connection = http.client.HTTPConnection(self._hostname, self._port, timeout=self._timeout,
                                                       blocksize=_BLOCK_BYTES)
            # Interrupt trickling headers as well as body reads. No request is
            # sent if name resolution/connection returns after the deadline.
            timer = threading.Timer(max(0, deadline - time.monotonic()), interrupt)
            timer.daemon = True
            timer.start()
            connection.connect()
            if timed_out.is_set() or time.monotonic() >= deadline:
                raise ConnectionFailure("timeout")
            connection.sock.settimeout(max(0.000001, deadline - time.monotonic()))
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            if timed_out.is_set() or time.monotonic() >= deadline:
                raise ConnectionFailure("timeout", status)
            response_socket = response.fp.raw._sock
            response_ids = response.headers.get_all("X-Request-ID", [])
            if response_ids:
                try:
                    if len(response_ids) != 1:
                        raise ValueError
                    uuid.UUID(response_ids[0])
                except (ValueError, AttributeError):
                    raise ConnectionFailure("invalid_response", status) from None
            if 300 <= status < 400:
                raise ConnectionFailure("redirect_refused", status)
            if no_content and status == 204:
                if response.headers.get_all("Transfer-Encoding", []) or response.getheader(
                        "Content-Length", "0").strip() not in ("", "0"):
                    raise ConnectionFailure("invalid_response", status)
                return None
            if status not in successes and status not in _STATUS_CODES:
                raise ConnectionFailure("unexpected_status", status)
            streamed = sink is not None and status in successes
            if sink is not None and not streamed:
                limit = _MAX_RESPONSE_BYTES
            content_types = response.headers.get_all("Content-Type", [])
            if not raw and (len(content_types) != 1 or not re.fullmatch(
                    r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?\s*',
                    content_types[0], re.IGNORECASE)):
                raise ConnectionFailure("invalid_response", status)
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ConnectionFailure("invalid_response", status)
            lengths = response.headers.get_all("Content-Length", [])
            transfers = response.headers.get_all("Transfer-Encoding", [])
            if len(lengths) > 1 or len(transfers) > 1 or (lengths and transfers):
                raise ConnectionFailure("invalid_response", status)
            expected = None
            if lengths:
                if not re.fullmatch(r"[0-9]+", lengths[0]):
                    raise ConnectionFailure("invalid_response", status)
                if len(lengths[0].lstrip("0")) > len(str(limit)):
                    raise ConnectionFailure("response_too_large", status)
                expected = int(lengths[0].lstrip("0") or "0")
                if expected > limit:
                    raise ConnectionFailure("response_too_large", status)
            if transfers and transfers[0].lower() != "chunked":
                raise ConnectionFailure("invalid_response", status)
            data, received = bytearray(), 0
            # Keep a socket reference: getresponse may detach a Connection: close socket.
            sock = response.fp.raw._sock
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectionFailure("timeout", status)
                sock.settimeout(remaining)
                chunk = response.read1(min(_BLOCK_BYTES if streamed else 8192, limit + 1 - received))
                if not chunk:
                    break
                received += len(chunk)
                if received > limit:
                    raise ConnectionFailure("response_too_large", status)
                if streamed:
                    sink(chunk)
                else:
                    data.extend(chunk)
                if response.isclosed():
                    break
            if time.monotonic() >= deadline:
                raise ConnectionFailure("timeout", status)
            if expected is not None and received != expected:
                raise ConnectionFailure("transport_disconnected", status)
            if raw:
                if status == 401:
                    self.close()
                    raise ConnectionFailure("auth_required", status)
                return status, {key.lower(): value for key, value in response.getheaders()}, bytes(data)
            try:
                result = _strict_json(data)
            except (ValueError, UnicodeError, RecursionError, OverflowError):
                raise ConnectionFailure("invalid_response", status) from None
            if status not in successes:
                if not _valid_error(result, status):
                    raise ConnectionFailure("invalid_response", status)
                raise ConnectionFailure(_STATUS_CODES[status][1], status)
            return result
        except (socket.timeout, TimeoutError):
            raise ConnectionFailure("timeout", status) from None
        except ssl.SSLError:
            raise ConnectionFailure("tls_error", status) from None
        except (OSError, http.client.HTTPException):
            code = "timeout" if timed_out.is_set() else "transport_disconnected"
            raise ConnectionFailure(code, status) from None
        finally:
            if timer is not None:
                timer.cancel()
            if response is not None:
                response.close()
            if connection is not None:
                connection.close()
