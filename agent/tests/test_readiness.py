"""Readiness is local evidence, not inventory, connectivity, or authorization."""
import builtins
import contextlib
from datetime import datetime
import importlib
import io
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from compass_agent.collect import OutputLimitExceeded

module = importlib.import_module("compass_agent.readiness")


def result(stdout, stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def psutil_result(version="7.2.2", status="checked", reason=None):
    return result(json.dumps(dict(status=status, version=version, reason=reason)))


def responses(monkeypatch, fastfetch=None, psutil=None):
    queue = iter([result("2.61.0\n") if fastfetch is None else fastfetch,
                  psutil_result() if psutil is None else psutil])
    calls = []

    def run(executable, arguments, timeout):
        calls.append((executable, arguments, timeout))
        item = next(queue)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(module, "_run", run)
    return calls


def test_pinned_prerequisites_are_ready_without_inventory_or_authorization(monkeypatch):
    calls = responses(monkeypatch)
    report = module.readiness("/private/tool", 0.5)
    assert set(report) == {"schema_version", "agent_version", "checked_at", "readiness", "checks",
                           "connection", "execution_authorized"}
    assert report["schema_version"] == "agent-readiness-v1"
    assert report["agent_version"] == "0.1.0"
    assert datetime.fromisoformat(report["checked_at"].replace("Z", "+00:00")).utcoffset().total_seconds() == 0
    assert report["readiness"] == "ready"
    assert report["connection"] == "not_checked"
    assert report["execution_authorized"] is False
    assert report["checks"] == [
        dict(id="fastfetch", required=False, status="version_match", version="2.61.0", reason="pinned_version_match"),
        dict(id="psutil", required=True, status="version_match", version="7.2.2", reason="pinned_version_match"),
    ]
    assert calls == [("/private/tool", ["--version-raw"], 0.5),
                     (sys.executable, ["-I", "-c", module.PSUTIL_SCRIPT], 0.5)]
    assert "private" not in json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("failure,status,reason", [
    (FileNotFoundError("/private/secret"), "missing", "command_unavailable"),
    (PermissionError("/private/secret"), "failed", "permission_denied"),
    (subprocess.TimeoutExpired("/private/secret", 1, output="secret"), "failed", "timeout"),
    (OutputLimitExceeded("secret"), "failed", "parse_error"),
    (OSError("/private/secret"), "failed", "not_collected"),
    (result("secret", "permission denied /private/secret", 1), "failed", "permission_denied"),
])
def test_fastfetch_failures_need_attention_and_discard_diagnostics(monkeypatch, failure, status, reason):
    # The fallback inventory keeps the CPU path usable, so this is not a blocker.
    responses(monkeypatch, fastfetch=failure)
    report = module.readiness()
    assert report["readiness"] == "needs_attention"
    assert report["checks"][0] == dict(id="fastfetch", required=False, status=status, version=None, reason=reason)
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize("text", ["", "fastfetch 2.61.0", "2.61.0\n/private/secret", "2.61.0-secret",
                                  "2.61.0\x00", "２.61.0", "9" * 1000, "2.61", None])
def test_bad_fastfetch_version_is_not_presence_evidence(monkeypatch, text):
    responses(monkeypatch, fastfetch=result(text))
    report = module.readiness()
    assert report["readiness"] == "needs_attention"
    assert report["checks"][0]["reason"] == "parse_error"
    assert report["checks"][0]["version"] is None
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize("identifier", ["fastfetch", "psutil"])
def test_mismatch_retains_only_checked_version_and_needs_attention(monkeypatch, identifier):
    responses(monkeypatch, fastfetch=result("2.60.0") if identifier == "fastfetch" else None,
              psutil=psutil_result("7.2.1") if identifier == "psutil" else None)
    report = module.readiness()
    assert report["readiness"] == "needs_attention"
    check = next(check for check in report["checks"] if check["id"] == identifier)
    assert check["status"] == "version_mismatch"
    assert check["reason"] == "pinned_version_mismatch"
    assert check["version"] == ("2.60.0" if identifier == "fastfetch" else "7.2.1")


@pytest.mark.parametrize("probe,reason", [
    (psutil_result(None, "missing", "module_unavailable"), "module_unavailable"),
    (psutil_result(None, "failed", "import_failed"), "import_failed"),
    (PermissionError("/private/secret"), "permission_denied"),
    (subprocess.TimeoutExpired("/private/secret", 1), "timeout"),
    (FileNotFoundError("/private/secret"), "command_unavailable"),
    (result('{"status":"failed","version":null,"reason":"/private/secret"}'), "parse_error"),
    (result('{"status":"checked","version":"/private/secret","reason":null}'), "parse_error"),
    (result('{"status":"checked","version":NaN,"reason":null}'), "parse_error"),
    (result('[]'), "parse_error"),
    (result('secret'), "parse_error"),
    (psutil_result(["secret"]), "parse_error"),
    (result('{"status":[],"version":null,"reason":{}}'), "parse_error"),
])
def test_psutil_failures_block_recommendations_without_leaking(monkeypatch, probe, reason):
    # Without psutil available RAM is unknown, so no memory budget can be computed.
    responses(monkeypatch, psutil=probe)
    report = module.readiness()
    assert report["readiness"] == "blocked"
    assert report["checks"][0]["status"] == "version_match"
    assert report["checks"][1]["reason"] == reason
    assert report["checks"][1]["version"] is None
    assert report["checks"][1]["required"] is True
    assert report["checks"][1]["status"] == ("missing" if reason == "module_unavailable" else "failed")
    assert "secret" not in json.dumps(report, allow_nan=False)


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), True, "secret"])
def test_invalid_timeout_never_starts_process(monkeypatch, value):
    calls = responses(monkeypatch)
    with pytest.raises(ValueError, match="Timeout must be a finite positive number"):
        module.readiness(timeout=value)
    assert calls == []


@pytest.mark.parametrize("imported,status,reason", [
    (SimpleNamespace(__version__="7.2.2"), "checked", None),
    (ModuleNotFoundError("/private/secret", name="psutil"), "missing", "module_unavailable"),
    (ModuleNotFoundError("/private/secret", name="_psutil_native"), "failed", "import_failed"),
    (PermissionError("/private/secret"), "failed", "permission_denied"),
    (RuntimeError("/private/secret"), "failed", "import_failed"),
    (SimpleNamespace(__version__=object()), "failed", "parse_error"),
])
def test_child_distinguishes_missing_module_from_broken_import(imported, status, reason):
    def isolated_import(name, *args, **kwargs):
        if name == "psutil":
            if isinstance(imported, Exception):
                raise imported
            return imported
        assert name == "json"  # No native GPU or hardware APIs are imported.
        return json

    child_builtins = dict(vars(builtins), __import__=isolated_import)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exec(module.PSUTIL_SCRIPT, {"__builtins__": child_builtins})
    data = json.loads(output.getvalue())
    assert data["status"] == status
    assert data["reason"] == reason
    assert data["version"] == ("7.2.2" if status == "checked" else None)
    assert "secret" not in output.getvalue()
