"""Local prerequisites only: no inventory, installation, connection, or consent."""
from __future__ import annotations

import math
import re
import sys

from .collect import _run
from .normalize import now
from .probe import parse_json, run_probe


# Import in an isolated, time/output-bounded child, never in the agent process.
# A missing dependency inside psutil is not evidence that psutil itself is absent.
PSUTIL_SCRIPT = r'''
import json
try:
    import psutil
    version = psutil.__version__
except ModuleNotFoundError as exc:
    result = {"status": "missing", "version": None, "reason": "module_unavailable"} if exc.name == "psutil" else {"status": "failed", "version": None, "reason": "import_failed"}
except PermissionError:
    result = {"status": "failed", "version": None, "reason": "permission_denied"}
except Exception:
    result = {"status": "failed", "version": None, "reason": "import_failed"}
else:
    if isinstance(version, str) and len(version) <= 64:
        result = {"status": "checked", "version": version, "reason": None}
    else:
        result = {"status": "failed", "version": None, "reason": "parse_error"}
print(json.dumps(result))
'''

_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", re.ASCII)


def _check(identifier, required, status, reason, version=None):
    return dict(id=identifier, required=required, status=status, version=version, reason=reason)


def _version_check(identifier, required, version, pinned):
    if not isinstance(version, str) or len(version) > 64 or not _VERSION.fullmatch(version):
        return _check(identifier, required, "failed", "parse_error")
    matched = version == pinned
    return _check(identifier, required, "version_match" if matched else "version_mismatch",
                  "pinned_version_match" if matched else "pinned_version_mismatch", version)


def readiness(fastfetch="fastfetch", timeout=10.0):
    """Check each prerequisite with a separate timeout; never authorize execution.

    psutil 7.2.2 is required: without it available RAM, and therefore any memory
    budget, stays unknown. Fastfetch 2.61.0 adds GPU and disk-medium inventory; when
    it is missing the fallback still reports OS, CPU and RAM, so that only needs
    attention. Missing/failed required checks block; other non-matches need attention.
    GPU package applicability and driver usability are deliberately not inferred.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be a finite positive number")

    text, reason = run_probe(_run, fastfetch, ["--version-raw"], timeout)
    if reason:
        checks = [_check("fastfetch", False, "missing" if reason == "command_unavailable" else "failed", reason)]
    else:
        checks = [_version_check("fastfetch", False, text.strip(), "2.61.0")]

    text, reason = run_probe(_run, sys.executable, ["-I", "-c", PSUTIL_SCRIPT], timeout)
    if reason:
        # The supplied Python runtime failing to start is not a missing psutil module.
        checks.append(_check("psutil", True, "failed", reason))
    else:
        try:
            data = parse_json(text)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict) or set(data) != {"status", "version", "reason"}:
            checks.append(_check("psutil", True, "failed", "parse_error"))
        elif data["status"] == "checked" and data["reason"] is None:
            checks.append(_version_check("psutil", True, data["version"], "7.2.2"))
        elif data["version"] is None and (
            (data["status"] == "missing" and data["reason"] == "module_unavailable")
            or (data["status"] == "failed" and data["reason"] in ("import_failed", "permission_denied", "parse_error"))
        ):
            checks.append(_check("psutil", True, data["status"], data["reason"]))
        else:
            checks.append(_check("psutil", True, "failed", "parse_error"))

    if any(check["required"] and check["status"] in ("missing", "failed") for check in checks):
        state = "blocked"
    elif any(check["status"] != "version_match" for check in checks):
        state = "needs_attention"
    else:
        state = "ready"
    return dict(schema_version="agent-readiness-v1", agent_version="0.1.0", checked_at=now(),
                readiness=state, checks=checks, connection="not_checked", execution_authorized=False)
