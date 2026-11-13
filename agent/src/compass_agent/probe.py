"""Small shared helpers for optional, bounded, read-only enrichment probes."""
from __future__ import annotations

import json
import subprocess

from .normalize import error_code, now


def run_probe(run, executable, arguments, timeout, *, include_stderr=False):
    """Return bounded parser input or a public reason; callers allowlist facts."""
    try:
        result = run(executable, arguments, timeout)
        if result.returncode:
            return None, error_code(result.stderr)
        if not isinstance(result.stdout, str):
            return None, "parse_error"
        if include_stderr:
            if not isinstance(result.stderr, str):
                return None, "parse_error"
            return result.stdout + "\n" + result.stderr, None
        return result.stdout, None
    except FileNotFoundError:
        return None, "command_unavailable"
    except PermissionError:
        return None, "permission_denied"
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (ValueError, UnicodeError, RecursionError):
        return None, "parse_error"
    except OSError:
        return None, "not_collected"


def parse_json(text):
    """Strict JSON; NaN and Infinity are never observations."""
    def reject_constant(_):
        raise ValueError("Non-finite probe value")
    return json.loads(text, parse_constant=reject_constant)


def add_evidence(report, identifier, source, scope="execution_environment"):
    stamp = now()
    report["evidence"].append(dict(
        id=identifier, kind="local_probe", source=source, scope=scope,
        observed_at=stamp, recorded_at=stamp, reference_url=None,
    ))
    return identifier


def add_error(report, code, paths, message):
    report["errors"].append(dict(code=code, field_paths=list(paths), message=message))
