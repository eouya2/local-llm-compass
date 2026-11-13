"""Bounded contract client; credentials live only in this process's memory."""
import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit


_MAX_RESPONSE_BYTES = 64 * 1024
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
    "connection_failed",
} | {pair[1] for pair in _STATUS_CODES.values()})


class ConnectionFailure(Exception):
    """Only fixed local codes and an HTTP status may escape the transport."""

    def __init__(self, code, http_status=None):
        self.code = code if isinstance(code, str) and code in _FAILURE_CODES else "connection_failed"
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        super().__init__(self.code)


def _text(value):
    return isinstance(value, str) and 1 <= len(value) <= 4096 and bool(value.strip())


def _utcnow():
    return datetime.now(timezone.utc)


def _expiry(value):
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.astimezone(timezone.utc)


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
    """One foreground enrollment session, with no redirects, retries, or persistence."""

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

    def enroll(self, secret):
        if self._enrollment_attempted:
            raise ConnectionFailure("enrollment_already_attempted")
        if not _text(secret):
            raise ConnectionFailure("invalid_secret")
        self._enrollment_attempted = True
        self.close()
        payload = self._post("enrollment", {"enrollment_secret": secret})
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
        if self._token is None:
            raise ConnectionFailure("auth_required")
        if self._expires_at <= _utcnow():
            self.close()
            raise ConnectionFailure("credential_expired")
        if not _text(version):
            raise ConnectionFailure("invalid_version")
        try:
            payload = self._post("heartbeat", {"version": version}, authenticated=True)
            if (not isinstance(payload, dict) or
                    payload.keys() != {"runner_id", "host_id", "kind", "state"} or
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
            if self._expires_at <= _utcnow():
                raise ConnectionFailure("credential_expired", 200)
            return payload
        except ConnectionFailure:
            # A rejected/uncertain heartbeat is never a connected session.
            self.close()
            raise

    def _post(self, operation, payload, authenticated=False):
        request_id = str(uuid.uuid4())
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "X-Request-ID": request_id}
        if authenticated:
            headers["Authorization"] = "Bearer " + self._token
            headers["Idempotency-Key"] = str(uuid.uuid4())
        body = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        connection = None
        response = None
        response_socket = None
        timer = None
        timed_out = threading.Event()
        status = None
        deadline = time.monotonic() + self._timeout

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
                                                        context=ssl.create_default_context())
            else:
                connection = http.client.HTTPConnection(self._hostname, self._port, timeout=self._timeout)
            # Interrupt trickling headers as well as body reads. No request is
            # sent if name resolution/connection returns after the deadline.
            timer = threading.Timer(max(0, deadline - time.monotonic()), interrupt)
            timer.daemon = True
            timer.start()
            connection.connect()
            if timed_out.is_set() or time.monotonic() >= deadline:
                raise ConnectionFailure("timeout")
            connection.sock.settimeout(max(0.000001, deadline - time.monotonic()))
            connection.request("POST", "/api/v1/runners/" + self._runner_id + "/" + operation,
                               body=body, headers=headers)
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
            if status != 200 and status not in _STATUS_CODES:
                raise ConnectionFailure("unexpected_status", status)
            content_types = response.headers.get_all("Content-Type", [])
            if len(content_types) != 1 or not re.fullmatch(
                    r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?\s*',
                    content_types[0], re.IGNORECASE):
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
                if len(lengths[0].lstrip("0")) > 5:
                    raise ConnectionFailure("response_too_large", status)
                expected = int(lengths[0].lstrip("0") or "0")
                if expected > _MAX_RESPONSE_BYTES:
                    raise ConnectionFailure("response_too_large", status)
            if transfers and transfers[0].lower() != "chunked":
                raise ConnectionFailure("invalid_response", status)
            data = bytearray()
            # Keep a socket reference: getresponse may detach a Connection: close socket.
            sock = response.fp.raw._sock
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ConnectionFailure("timeout", status)
                sock.settimeout(remaining)
                chunk = response.read1(min(8192, _MAX_RESPONSE_BYTES + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _MAX_RESPONSE_BYTES:
                    raise ConnectionFailure("response_too_large", status)
                if response.isclosed():
                    break
            if time.monotonic() >= deadline:
                raise ConnectionFailure("timeout", status)
            if expected is not None and len(data) != expected:
                raise ConnectionFailure("transport_disconnected", status)
            try:
                result = _strict_json(data)
            except (ValueError, UnicodeError, RecursionError, OverflowError):
                raise ConnectionFailure("invalid_response", status) from None
            if status != 200:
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
