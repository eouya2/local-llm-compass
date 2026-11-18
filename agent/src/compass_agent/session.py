"""Foreground, memory-only connection; serves diagnostics and, when enabled, leased CPU jobs."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from threading import Event, Lock, TIMEOUT_MAX

from .connection import ConnectionFailure, transient

# The credential is gone or rejected; diagnostics cannot be reported and the session ends.
_SESSION_ENDING = frozenset({"auth_required", "credential_expired"})
# Upload failures are sent as fixed upper-case codes, never raw exception or response text.
_UPLOAD_ERROR_CODES = {"invalid_report": "REPORT_INVALID", "report_too_large": "REPORT_TOO_LARGE",
                       "invalid_request": "REPORT_REJECTED", "conflict": "REPORT_CONFLICT"}


def connection_event(state, *, reason=None, http_status=None):
    """Local UI event, not the server's authoritative host/runner state."""
    return {
        "schema_version": "agent-connection-v1",
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "state": state,
        "reason": reason,
        "http_status": http_status,
        "server_offline_confirmed": False,
        "execution_authorized": False,
    }


def diagnostic_event(diagnostic_id, state, *, reason=None, http_status=None):
    """Local UI event for one server-requested diagnostic; the server status is authoritative."""
    return {
        "schema_version": "agent-diagnostic-v1",
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "diagnostic_id": diagnostic_id,
        "state": state,
        "reason": reason,
        "http_status": http_status,
    }


def _report_failure(client, diagnostic_id, error_code, reason, http_status, emit):
    try:
        client.diagnostic_event(diagnostic_id, "failed", error_code)
    except ConnectionFailure as exc:
        if exc.code in _SESSION_ENDING:
            raise
        emit(diagnostic_event(diagnostic_id, "failure_unreported", reason=exc.code, http_status=exc.http_status))
        return
    emit(diagnostic_event(diagnostic_id, "failed", reason=reason, http_status=http_status))


def _run_diagnostic(client, diagnostic_id, diagnose, emit):
    try:
        client.diagnostic_event(diagnostic_id, "running")
    except ConnectionFailure as exc:
        if exc.code in _SESSION_ENDING:
            raise
        # Cancelled or otherwise refused before detection started: do not detect.
        emit(diagnostic_event(diagnostic_id, "skipped", reason=exc.code, http_status=exc.http_status))
        return
    emit(diagnostic_event(diagnostic_id, "running"))
    try:
        report = diagnose()
    except Exception:
        # Detector internals (paths, command output) never leave the process.
        _report_failure(client, diagnostic_id, "DETECTOR_FAILED", "detector_failed", None, emit)
        return
    try:
        client.upload_report(diagnostic_id, report)
    except ConnectionFailure as exc:
        if exc.code in _SESSION_ENDING:
            raise
        _report_failure(client, diagnostic_id, _UPLOAD_ERROR_CODES.get(exc.code, "UPLOAD_FAILED"),
                        exc.code, exc.http_status, emit)
        return
    emit(diagnostic_event(diagnostic_id, "uploaded"))


def serve_diagnostics(client, diagnose, emit, attempted, stop):
    """Run the detector once per queued diagnostic not yet attempted in this session.

    A failed listing ends the session like a failed heartbeat; a failure of one
    diagnostic is reported to the server and the session continues.
    """
    for diagnostic_id in client.pending_diagnostics():
        if stop.is_set():
            return
        if diagnostic_id in attempted:
            continue
        attempted.add(diagnostic_id)
        _run_diagnostic(client, diagnostic_id, diagnose, emit)


def _serialized(emit):
    """Job and session threads share one line-oriented event stream."""
    lock = Lock()

    def write(event):
        with lock:
            emit(event)

    return write


def _reconnect_policy(reconnect):
    """(initial, maximum) backoff seconds, both finite and positive with initial <= maximum."""
    if reconnect is None:
        return None
    try:
        initial, maximum = reconnect
        if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in (initial, maximum)) or not 0 < initial <= maximum <= TIMEOUT_MAX):
            raise ValueError
    except (TypeError, ValueError):
        raise ConnectionFailure("invalid_configuration") from None
    return float(initial), float(maximum)


def _credential_seconds(client):
    expires_at = client.expires_at
    if expires_at is None:
        # A job request was rejected with 401 and dropped the credential.
        raise ConnectionFailure("auth_required")
    remaining = (expires_at - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        raise ConnectionFailure("credential_expired")
    return remaining


def run_session(client, secret, heartbeat_interval, *, diagnose, emit, once=False, stop=None, jobs=None,
                resume=False, credential_updated=None, reconnect=None):
    """Enroll once; maintain heartbeats, serve diagnostics and leased jobs until stopped or rejected.

    The interval must be supplied from an agreed deployment policy. After each
    accepted heartbeat, queued diagnostics for this host are run with
    ``diagnose`` (returns one HW-01 report) and uploaded. When ``jobs`` is given
    (``jobs(client, emit, stop, renew_interval)`` returns a job_worker.JobWorker),
    at most one job is claimed per cycle while none is running; the job runs on
    a worker thread so heartbeats keep this cadence, and diagnostics wait until
    it ends. Each accepted heartbeat also retries the worker's pending stop
    confirmations. Without ``reconnect`` any network failure ends this session.
    With ``reconnect=(initial, maximum)`` seconds, a transient failure (timeout,
    dropped transport, 5xx) is retried with exponential backoff capped at
    ``maximum`` while the held credential is unexpired; a running job keeps
    running and renews its own lease meanwhile. Rejections (401, expired or
    revoked credential, other 4xx) still end the session. The enrollment secret
    is never consumed a second time and a server-side disconnect is never
    fabricated. Ending the session stops a running job's process group before
    the credential is forgotten; success is never reported for it.
    """
    stop = Event() if stop is None else stop
    emit = _serialized(emit)
    attempted = set()
    worker = None
    try:
        if (isinstance(heartbeat_interval, bool)
                or not isinstance(heartbeat_interval, (int, float))
                or not math.isfinite(heartbeat_interval)
                or not 0 < heartbeat_interval <= TIMEOUT_MAX):
            raise ConnectionFailure("invalid_configuration")
        backoff = None if once else _reconnect_policy(reconnect)
        emit(connection_event("connecting"))
        if stop.is_set():
            emit(connection_event("closed", reason="user_stop"))
            return 0
        if not resume:
            client.enroll(secret)
        secret = None
        if jobs is not None and not once:
            worker = jobs(client, emit, stop, heartbeat_interval)
        delay = None
        while not stop.is_set():
            try:
                client.heartbeat()
                if credential_updated is not None:
                    credential_updated()
                emit(connection_event("connected", reason=None if delay is None else "reconnected"))
                delay = None
                if once:
                    emit(connection_event("closed", reason="check_complete"))
                    return 0
                if worker is not None:
                    worker.confirm_stops()
                if not stop.is_set() and not (worker is not None and worker.busy):
                    serve_diagnostics(client, diagnose, emit, attempted, stop)
                if worker is not None and not stop.is_set() and not worker.busy:
                    lease = client.claim_job()
                    if lease is not None:
                        worker.start(lease)
            except ConnectionFailure as exc:
                if backoff is None or not transient(exc):
                    raise
                # Never wait past the credential: an expired one cannot be renewed by a heartbeat.
                remaining = _credential_seconds(client)
                delay = backoff[0] if delay is None else min(delay * 2, backoff[1])
                emit(connection_event("reconnecting", reason=exc.code, http_status=exc.http_status))
                stop.wait(min(delay, remaining))
                continue
            stop.wait(min(heartbeat_interval, _credential_seconds(client)))
        if worker is not None and worker.failure is not None:
            raise worker.failure
        emit(connection_event("closed", reason="user_stop"))
        return 0
    except ConnectionFailure as exc:
        emit(connection_event("connection_failed", reason=exc.code, http_status=exc.http_status))
        return 2
    except KeyboardInterrupt:
        emit(connection_event("closed", reason="interrupted"))
        return 130
    finally:
        secret = None
        if worker is not None:
            # Stop and reap the job process group while the credential can still report it.
            worker.shutdown()
        client.close()
