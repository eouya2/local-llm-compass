"""Foreground, memory-only connection; no installs, job execution or local server."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from threading import Event, TIMEOUT_MAX

from .connection import ConnectionFailure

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


def run_session(client, secret, heartbeat_interval, *, diagnose, emit, once=False, stop=None):
    """Enroll once; maintain heartbeats and serve diagnostics until stopped, expired or rejected.

    The interval must be supplied from an agreed deployment policy. After each
    accepted heartbeat, queued diagnostics for this host are run with
    ``diagnose`` (returns one HW-01 report) and uploaded. A network
    failure ends this session; it never silently consumes the enrollment secret
    a second time or fabricates a server-side disconnect acknowledgement.
    """
    stop = Event() if stop is None else stop
    attempted = set()
    try:
        if (isinstance(heartbeat_interval, bool)
                or not isinstance(heartbeat_interval, (int, float))
                or not math.isfinite(heartbeat_interval)
                or not 0 < heartbeat_interval <= TIMEOUT_MAX):
            raise ConnectionFailure("invalid_configuration")
        emit(connection_event("connecting"))
        if stop.is_set():
            emit(connection_event("closed", reason="user_stop"))
            return 0
        client.enroll(secret)
        secret = None
        while not stop.is_set():
            client.heartbeat()
            emit(connection_event("connected"))
            if once:
                emit(connection_event("closed", reason="check_complete"))
                return 0
            if not stop.is_set():
                serve_diagnostics(client, diagnose, emit, attempted, stop)
            remaining = (client.expires_at - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                raise ConnectionFailure("credential_expired")
            stop.wait(min(heartbeat_interval, remaining))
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
        client.close()
