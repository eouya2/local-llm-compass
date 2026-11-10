"""Memory enrichment protocol tests; no host processes or host files are probed."""
import builtins
import importlib.util
import io
import json
import re
import subprocess
from copy import deepcopy
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.memory_probe import MEMORY_SCRIPT, enrich_memory
from compass_agent.normalize import normalize, now

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")
SPEC = importlib.util.spec_from_file_location(
    "memory_probe_semantics", ROOT / "tools/check_hardware_semantics.py"
)
SEMANTICS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SEMANTICS)


@pytest.fixture(scope="module")
def validator():
    schema = json.loads((ROOT / "contracts/hardware-capability.schema.json").read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


def report_for(name="linux-x86-nvidia", **kwargs):
    payload = json.loads((FIXTURES / f"{name}.json").read_text())
    return normalize(payload, version="2.61.0", **kwargs)


def observation(platform="linux", **changes):
    data = dict(platform=platform, version="7.2.2", scope_safe=True,
                total=16 * 1024**3, available=7 * 1024**3,
                source="kernel_memavailable" if platform == "linux" else "psutil_available")
    data.update(changes)
    return data


def apply(report, output, *, returncode=0, stderr=""):
    calls = []

    def run(executable, arguments, timeout):
        calls.append((executable, arguments, timeout))
        return subprocess.CompletedProcess([], returncode, output, stderr)

    assert enrich_memory(report, run=run, timeout=2.5) is None
    # Integration refreshes this only after all enrichment probes complete.
    report["created_at"] = now()
    return calls


def validate(report, validator):
    validator.validate(report)
    assert SEMANTICS.validate_report_semantics(report) == []
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    pool = next(pool for pool in report["memory"]["pools"] if pool["id"] == "environment-ram")
    assert pool["total_bytes"] == report["memory"]["environment_total_bytes"]
    assert pool["available_bytes"] == report["memory"]["environment_available_bytes"]


@pytest.mark.parametrize("name,platform", [
    ("linux-x86-nvidia", "linux"),
    ("wsl-x86-amd-igpu", "linux"),
    ("apple-m5-max-macos", "macos"),
    ("windows-nvidia-dxgi", "windows"),
])
@pytest.mark.parametrize("available", [0, 7 * 1024**3, 16 * 1024**3])
def test_supported_observations(name, platform, available, validator):
    report = report_for(name)
    cpu = deepcopy(report["cpu"])
    host = deepcopy(report["system"]["physical_host_os"])
    apply(report, json.dumps(observation(platform, available=available)))
    assert report["cpu"] == cpu
    assert report["system"]["physical_host_os"] == host
    assert report["memory"]["environment_total_bytes"]["value"] == 16 * 1024**3
    fact = report["memory"]["environment_available_bytes"]
    assert fact["value"] == available
    assert fact["confidence"] == "medium"
    evidence = next(item for item in report["evidence"] if item["id"] == fact["evidence_id"])
    assert evidence["scope"] == "execution_environment"
    validate(report, validator)


@pytest.mark.parametrize("reason", [
    "command_unavailable", "permission_denied", "not_collected", "parse_error",
    "missing_field", "version_not_checked", "probe_not_implemented",
])
def test_failed_probe_preserves_successful_total(reason, validator):
    report = report_for()
    total = deepcopy(report["memory"]["environment_total_bytes"])
    apply(report, json.dumps({"reason": reason, "private": "/home/private/token"}))
    assert report["memory"]["environment_total_bytes"] == total
    fact = report["memory"]["environment_available_bytes"]
    assert fact["reason"] == reason
    assert fact["value"] is None
    assert reason in {error["code"] for error in report["errors"]}
    assert "/home/private" not in json.dumps(report)
    validate(report, validator)


def test_missing_kernel_memavailable_never_uses_total_minus_used(validator):
    report = report_for()
    apply(report, json.dumps({"reason": "missing_field", "total": 100, "used": 20,
                              "available": 80, "source": "legacy_fallback"}))
    assert report["memory"]["environment_available_bytes"]["reason"] == "missing_field"
    validate(report, validator)


@pytest.mark.parametrize("changes", [
    {"total": True}, {"available": False}, {"total": -1}, {"available": -1},
    {"total": 0}, {"total": 100.0}, {"available": 1.5}, {"available": "100"},
    {"total": None}, {"available": None}, {"available": 17 * 1024**3},
    {"source": "legacy_fallback"}, {"source": "/private/token"},
    {"platform": "other"}, {"platform": "windows"}, {"platform": []},
])
def test_invalid_values_are_not_observations(changes, validator):
    report = report_for()
    total = deepcopy(report["memory"]["environment_total_bytes"])
    apply(report, json.dumps(observation(**changes)))
    assert report["memory"]["environment_total_bytes"] == total
    assert report["memory"]["environment_available_bytes"]["reason"] == "parse_error"
    assert "/private/token" not in json.dumps(report)
    validate(report, validator)


@pytest.mark.parametrize("version", [None, True, 7, "6.1.0", "8.0.0", "7", "7.2", "7.2.2rc1", "7.2.2/private"])
def test_version_must_be_psutil_seven(version, validator):
    report = report_for()
    apply(report, json.dumps(observation(version=version)))
    assert report["memory"]["environment_available_bytes"]["reason"] == "version_not_checked"
    validate(report, validator)


@pytest.mark.parametrize("output", [
    "not-json /home/private/token", "[]", "null", "true", "{", "[" * 2000,
    '{"total": NaN}', '{"available": Infinity}', '{"reason": []}',
    '{"reason": "private"}', '{}',
])
def test_malformed_output_is_sanitized(output, validator):
    report = report_for()
    apply(report, output)
    assert report["memory"]["environment_available_bytes"]["reason"] == "parse_error"
    assert "private" not in json.dumps(report)
    validate(report, validator)


@pytest.mark.parametrize("output", [
    {"reason": "virtualization_boundary"},  # Child found finite or unresolved hierarchy.
    observation(scope_safe=False),
    observation(scope_safe=None),
    observation(scope_safe=1),
])
def test_unproven_or_limited_scope_discards_host_ram(output, validator):
    report = report_for()
    apply(report, json.dumps(output))
    for field in ("environment_total_bytes", "environment_available_bytes"):
        assert report["memory"][field]["value"] is None
        assert report["memory"][field]["reason"] == "virtualization_boundary"
    validate(report, validator)


def test_known_container_skips_host_probe(validator):
    report = report_for(context_signals=("container",))
    calls = apply(report, json.dumps(observation()))
    assert calls == []
    for field in ("environment_total_bytes", "environment_available_bytes"):
        assert report["memory"][field]["reason"] == "virtualization_boundary"
    validate(report, validator)


@pytest.mark.parametrize("exception,reason", [
    (FileNotFoundError("/private/token"), "command_unavailable"),
    (PermissionError("/private/token"), "permission_denied"),
    (subprocess.TimeoutExpired("private", 1), "timeout"),
    (OSError("/private/token"), "not_collected"),
    (ValueError("/private/token"), "parse_error"),
])
def test_process_exceptions_are_sanitized(exception, reason, validator):
    report = report_for()

    def run(*args):
        raise exception

    enrich_memory(report, run=run, timeout=1)
    report["created_at"] = now()
    assert report["memory"]["environment_available_bytes"]["reason"] == reason
    assert "private" not in json.dumps(report)
    validate(report, validator)


def test_nonzero_exit_does_not_parse_stdout(validator):
    report = report_for()
    apply(report, json.dumps(observation()), returncode=1, stderr="permission denied /private/token")
    assert report["memory"]["environment_available_bytes"]["reason"] == "permission_denied"
    assert "private" not in json.dumps(report)
    validate(report, validator)


def child_output(*, files=None, platform="linux", markers=(), environment=None,
                 psutil_available=999, psutil_version="7.2.2", psutil_missing=False):
    """Execute the actual child code with only synthetic imports and file access."""
    filesystem = {
        "/proc/self/cgroup": "0::/user.slice/session.scope\n",
        "/proc/self/mountinfo": "31 20 0:28 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n",
        "/sys/fs/cgroup/cgroup.controllers": "cpu memory io\n",
        "/sys/fs/cgroup/user.slice/memory.max": "max\n",
        "/sys/fs/cgroup/user.slice/session.scope/memory.max": "max\n",
        "/proc/meminfo": "MemTotal: 16384 kB\nMemAvailable: 4096 kB\nMemFree: 100 kB\n",
    }
    filesystem.update(files or {})
    calls = []

    def fake_open(path, **kwargs):
        value = filesystem.get(str(path))
        if value is None:
            raise FileNotFoundError("private-path")
        if isinstance(value, Exception):
            raise value
        return io.StringIO(value)

    def fake_stat(path):
        if path not in markers:
            raise FileNotFoundError("private-path")
        return SimpleNamespace()

    def virtual_memory():
        calls.append("virtual_memory")
        return SimpleNamespace(total=16384 * 1024, available=psutil_available)

    modules = {
        "json": json, "re": re,
        "os": SimpleNamespace(stat=fake_stat, environ=environment or {}),
        "pathlib": SimpleNamespace(Path=PurePosixPath),
        "sys": SimpleNamespace(platform=platform),
        "psutil": SimpleNamespace(__version__=psutil_version, virtual_memory=virtual_memory),
    }

    def fake_import(name, *args, **kwargs):
        if name == "psutil" and psutil_missing:
            raise ImportError("private-path")
        # Unexpected imports fail rather than accidentally accessing the host.
        return modules[name]

    output = []
    scoped_builtins = dict(vars(builtins), __import__=fake_import,
                           open=fake_open, print=output.append)
    exec(MEMORY_SCRIPT, {"__builtins__": scoped_builtins})
    assert len(output) == 1
    assert "private" not in output[0]
    return json.loads(output[0]), calls


@pytest.mark.parametrize("kernel_available", [0, 4096])
def test_child_linux_uses_kernel_not_psutil_fallback(kernel_available):
    data, calls = child_output(files={
        "/proc/meminfo": f"MemTotal: 16384 kB\nMemAvailable: {kernel_available} kB\n",
    }, psutil_available=12345)
    assert calls == ["virtual_memory"]
    assert data["total"] == 16384 * 1024
    assert data["available"] == kernel_available * 1024
    assert data["scope_safe"] is True
    assert data["source"] == "kernel_memavailable"


def test_child_missing_memavailable_does_not_accept_psutil_fallback():
    data, calls = child_output(files={
        "/proc/meminfo": "MemTotal: 16384 kB\nMemFree: 1024 kB\nCached: 2048 kB\n",
    })
    assert calls == ["virtual_memory"]
    assert data == {"reason": "missing_field"}


@pytest.mark.parametrize("changes", [
    {"/sys/fs/cgroup/user.slice/session.scope/memory.max": "1048576\n"},
    {"/sys/fs/cgroup/user.slice/memory.max": "2097152\n"},
    {"/sys/fs/cgroup/memory.max": "4194304\n"},
    {"/sys/fs/cgroup/user.slice/memory.max": None},
    {"/sys/fs/cgroup/user.slice/memory.max": PermissionError("private-path")},
    {"/proc/self/cgroup": PermissionError("private-path")},
    {"/proc/self/mountinfo": PermissionError("private-path")},
    {"/sys/fs/cgroup/cgroup.controllers": PermissionError("private-path")},
    {"/sys/fs/cgroup/user.slice/memory.max": "invalid\n"},
    {"/proc/self/mountinfo": "31 20 0:28 /hidden /sys/fs/cgroup rw - cgroup2 cgroup rw\n"},
    {"/proc/self/mountinfo": ""},
    {"/proc/self/cgroup": "5:memory:/user.slice\n",
     "/proc/self/mountinfo": "31 20 0:28 / /sys/fs/cgroup/memory rw - cgroup cgroup rw,memory\n"},
    {"/proc/self/cgroup": "0::/user.slice\n5:memory:/user.slice\n"},
    {"/proc/self/mountinfo": "31 20 0:28 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n"
                             "32 20 0:29 / /sys/fs/cgroup/memory rw - cgroup cgroup rw,memory\n"},
    {"/proc/self/cgroup": "0::/../hidden\n"},
    {"/proc/self/cgroup": "0::/docker/private-container-id\n"},
], ids=[
    "finite-leaf", "finite-ancestor", "finite-root", "missing-ancestor", "denied-ancestor",
    "denied-membership", "denied-mounts", "denied-controllers", "malformed-limit",
    "rebased-hidden-ancestors", "missing-mount", "v1", "hybrid-membership",
    "hybrid-mounts", "unresolvable-member", "container-membership",
])
def test_child_unsafe_hierarchy_never_reads_host_ram(changes):
    data, calls = child_output(files=changes)
    assert data == {"reason": "virtualization_boundary"}
    assert calls == []


def test_child_unlimited_ancestor_chain_and_native_root():
    nested, nested_calls = child_output()
    root, root_calls = child_output(files={"/proc/self/cgroup": "0::/\n"})
    assert nested["scope_safe"] is root["scope_safe"] is True
    assert nested["available"] == root["available"] == 4096 * 1024
    assert nested_calls == root_calls == ["virtual_memory"]


def test_namespaced_root_with_unlimited_leaf_does_not_publish_host_ram(validator):
    data, calls = child_output(files={
        "/proc/self/cgroup": "0::/\n",
        "/sys/fs/cgroup/memory.max": "max\n",
    })
    assert data == {"reason": "virtualization_boundary"}
    assert calls == []
    report = report_for()
    apply(report, json.dumps(data))
    for field in ("environment_total_bytes", "environment_available_bytes"):
        assert report["memory"][field]["value"] is None
        assert report["memory"][field]["reason"] == "virtualization_boundary"
    validate(report, validator)


@pytest.mark.parametrize("changes,extra_markers,safe", [
    ({}, (), True),
    ({"/sys/fs/cgroup/user.slice/memory.max": "1048576\n"}, (), False),
    ({"/sys/fs/cgroup/memory.max": "max\n"}, (), False),
    ({"/proc/sys/kernel/osrelease": "6.8.0-generic\n"}, (), False),
    ({"/proc/sys/kernel/osrelease": "4.4.0-Microsoft\n"}, (), False),
    ({"/run/systemd/container": "docker\n"}, (), False),
    ({"/run/systemd/container": PermissionError("private-path")}, (), False),
    ({}, ("/.dockerenv",), False),
])
def test_child_wsl2_marker_still_requires_unlimited_guest_scope(changes, extra_markers, safe):
    files = {
        "/run/systemd/container": "wsl\n",
        "/proc/sys/kernel/osrelease": "6.18.33.1-microsoft-standard-WSL2\n",
    }
    data, calls = child_output(files=files | changes,
                              markers=("/run/systemd/container", *extra_markers))
    if safe:
        assert data["scope_safe"] is True
        assert data["total"] == 16384 * 1024
        assert data["available"] == 4096 * 1024
    else:
        assert data == {"reason": "virtualization_boundary"}
        assert calls == []


@pytest.mark.parametrize("options", [
    {"markers": ("/.dockerenv",)},
    {"markers": ("/run/.containerenv",)},
    {"markers": ("/run/systemd/container",)},
    {"environment": {"container": "podman"}},
    {"environment": {"KUBERNETES_SERVICE_HOST": "private-host"}},
])
def test_child_immediate_container_signals_block_host_memory(options):
    data, calls = child_output(**options)
    assert data == {"reason": "virtualization_boundary"}
    assert calls == []


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_child_nonlinux_uses_psutil_available(platform):
    data, calls = child_output(platform=platform, psutil_available=8192)
    assert data["available"] == 8192
    assert data["scope_safe"] is True
    assert calls == ["virtual_memory"]


def test_child_missing_optional_dependency():
    data, calls = child_output(psutil_missing=True)
    assert data == {"reason": "command_unavailable"}
    assert calls == []
