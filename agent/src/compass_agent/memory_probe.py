"""Scope-conservative optional psutil 7.x memory observations.

API semantics: https://github.com/giampaolo/psutil/blob/release-7.0.0/docs/index.rst
Linux deliberately bypasses psutil's legacy MemAvailable fallback.
"""
from __future__ import annotations

import re
import sys

from .normalize import observed, unknown
from .probe import add_error, add_evidence, parse_json, run_probe


# Only allowlisted scalars leave the isolated child; neither paths nor exceptions
# become report data. The caller supplies the bounded process runner.
MEMORY_SCRIPT = r'''
import json
import os
import pathlib
import re
import sys


def read(path):
    with open(path, encoding="utf-8") as stream:
        value = stream.read(1048577)
    if len(value) > 1048576:
        raise ValueError()
    return value


def linux_scope_safe():
    try:
        for marker in ("/.dockerenv", "/run/.containerenv", "/run/systemd/container"):
            try:
                os.stat(marker)
            except FileNotFoundError:
                continue
            if marker == "/run/systemd/container" and read(marker).strip() == "wsl":
                release = read("/proc/sys/kernel/osrelease").lower()
                if "microsoft" in release and "wsl2" in release:
                    # WSL2 identifies the guest; it does not prove unlimited RAM.
                    # Continue through every cgroup check below, never use host RAM.
                    continue
            return False
        if os.environ.get("container") or os.environ.get("KUBERNETES_SERVICE_HOST"):
            return False
        groups = read("/proc/self/cgroup").splitlines()
        mounts = read("/proc/self/mountinfo").splitlines()
        # v1 and hybrid hierarchies are intentionally unresolved, not guessed.
        if len(groups) != 1 or not groups[0].startswith("0::/"):
            return False
        member = groups[0][3:]
        if any(part in {".", ".."} for part in member.split("/")):
            return False
        if any(token in member.lower() for token in ("docker", "kubepods", "lxc", "libpod", "containerd")):
            return False
        candidates = []
        for line in mounts:
            before, after = line.split(" - ", 1)
            if after.split()[0] == "cgroup":
                return False
            if after.split()[0] == "cgroup2":
                fields = before.split()
                # A rebased mount hides ancestor limits; escaped paths unresolved.
                if fields[3] != "/" or "\\" in fields[4]:
                    return False
                candidates.append(pathlib.Path(fields[4]))
        if len(candidates) != 1:
            return False
        root = candidates[0]
        if "memory" not in read(root / "cgroup.controllers").split():
            return False
        current = root.joinpath(member.lstrip("/"))
        while current != root:
            # Missing, finite or malformed limits cannot prove host-RAM scope.
            if read(current / "memory.max").strip() != "max":
                return False
            current = current.parent
        # The genuine v2 root has no memory.max. A visible root limit is unsafe.
        try:
            read(root / "memory.max")
        except FileNotFoundError:
            return True
        return False
    except (OSError, ValueError, IndexError):
        return False


def collect():
    platform = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    if platform is None:
        return {"reason": "probe_not_implemented"}
    if platform == "linux" and not linux_scope_safe():
        return {"reason": "virtualization_boundary"}
    try:
        import psutil
    except ImportError:
        return {"reason": "command_unavailable"}
    version = psutil.__version__
    if not isinstance(version, str) or not re.fullmatch(r"7\.[0-9]+\.[0-9]+", version):
        return {"reason": "version_not_checked"}
    memory = psutil.virtual_memory()
    available = memory.available
    source = "psutil_available"
    if platform == "linux":
        source = "kernel_memavailable"
        available = None
        for line in read("/proc/meminfo").splitlines():
            if line.startswith("MemAvailable:"):
                if available is not None:
                    raise ValueError()
                match = re.fullmatch(r"MemAvailable:\s+(\d+)\s+kB\s*", line)
                if match is None:
                    raise ValueError()
                available = int(match[1]) * 1024
        if available is None:
            return {"reason": "missing_field"}
    return {"platform": platform, "version": version, "scope_safe": True,
            "total": memory.total, "available": available, "source": source}


try:
    result = collect()
except PermissionError:
    result = {"reason": "permission_denied"}
except (ValueError, TypeError, AttributeError):
    result = {"reason": "parse_error"}
except Exception:
    result = {"reason": "not_collected"}
print(json.dumps(result, allow_nan=False))
'''

_REASONS = {
    "command_unavailable", "permission_denied", "not_collected", "parse_error",
    "missing_field", "virtualization_boundary", "version_not_checked",
    "probe_not_implemented",
}


def enrich_memory(report, *, run, timeout):
    """Update environment RAM and its pool atomically, without changing CPU refs."""
    memory = report["memory"]
    pool_index = next(i for i, pool in enumerate(memory["pools"])
                      if pool["id"] == "environment-ram")
    pool = memory["pools"][pool_index]
    source = "Optional psutil 7.x memory probe; diagnostics discarded"
    reason = None
    data = None
    if report["system"]["execution_context"]["value"] == "container":
        reason = "virtualization_boundary"
    else:
        text, reason = run_probe(run, sys.executable, ["-I", "-c", MEMORY_SCRIPT], timeout)
        if reason is None:
            try:
                data = parse_json(text)
                if not isinstance(data, dict):
                    raise ValueError()
                if "reason" in data:
                    reason = data["reason"]
                    if not isinstance(reason, str) or reason not in _REASONS:
                        raise ValueError()
                else:
                    platform = data.get("platform")
                    if platform not in {"linux", "macos", "windows"}:
                        raise ValueError()
                    report_os = report["system"]["os"]["value"]
                    if report_os is not None and platform != report_os:
                        raise ValueError()
                    version = data.get("version")
                    if not isinstance(version, str) or not re.fullmatch(r"7\.[0-9]+\.[0-9]+", version):
                        reason = "version_not_checked"
                    elif data.get("scope_safe") is not True:
                        reason = "virtualization_boundary"
                    elif (type(data.get("total")) is not int or type(data.get("available")) is not int
                          or not 0 <= data["available"] <= data["total"] or data["total"] <= 0):
                        raise ValueError()
                    elif data.get("source") != ("kernel_memavailable" if platform == "linux" else "psutil_available"):
                        raise ValueError()
                    else:
                        measurement = ("kernel MemAvailable (no legacy fallback)" if platform == "linux"
                                       else "virtual_memory available OS estimate")
                        source = f"psutil {version} virtual_memory total; {measurement}; not an allocation guarantee"
            except (ValueError, TypeError, RecursionError):
                reason = "parse_error"
    evidence_id = add_evidence(report, "memory-psutil", source)
    if reason:
        available = unknown(reason, evidence_id)
        total = (unknown(reason, evidence_id) if reason == "virtualization_boundary"
                 else memory["environment_total_bytes"].copy())
        paths = ["/memory/environment_available_bytes", f"/memory/pools/{pool_index}/available_bytes"]
        if reason == "virtualization_boundary":
            paths.extend(["/memory/environment_total_bytes", f"/memory/pools/{pool_index}/total_bytes"])
        add_error(report, reason, paths, "Optional memory observation unavailable; no allocation budget inferred")
    else:
        total = observed(data["total"], evidence_id)
        available = observed(data["available"], evidence_id, "medium")
    memory["environment_total_bytes"] = total
    memory["environment_available_bytes"] = available
    pool["total_bytes"] = total.copy()
    pool["available_bytes"] = available.copy()
    pool["evidence_ids"] = list(dict.fromkeys(
        fact["evidence_id"] for fact in (total, available) if fact["evidence_id"] is not None
    ))
