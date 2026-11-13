"""Foreground, memory-only connection; no installs, job execution or local server."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from threading import Event, TIMEOUT_MAX

from .connection import ConnectionFailure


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


def run_session(client, secret, heartbeat_interval, *, emit, once=False, stop=None):
    """Enroll once; maintain heartbeats until stopped, expired or rejected.

    The interval must be supplied from an agreed deployment policy. A network
    failure ends this session; it never silently consumes the enrollment secret
    a second time or fabricates a server-side disconnect acknowledgement.
    """
    stop = Event() if stop is None else stop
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
