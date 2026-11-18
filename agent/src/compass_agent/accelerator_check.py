"""Pre-run re-check of a GPU runtime profile against this agent's own detection.

A server lease names a GPU profile because a hardware report said the GPU was
usable. Before anything is downloaded the agent asks the machine again, with the
same probes that produced the report and the same rule the server applies
(runtime-profiles-v2 ``accelerator``): an observed vendor from ``vendors``, the
execution context in ``execution_contexts`` (an unknown context counts as
``native_host`` only for Apple on macOS) and, when ``min_driver_version`` is set,
an observed driver version that is numerically at least that version. Any
mismatch is ``GPU_UNAVAILABLE``; nothing falls back to the CPU.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .collect import _run, context_signals, host_signal
from .gpu_probe import _SCRIPTS, query_nvidia_smi
from .probe import parse_json, run_probe

# PCI vendor ids under /sys/class/drm/card*/device/vendor (Linux DRM).
_PCI_VENDORS = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}
_VERSION = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){1,3}")


def driver_at_least(observed, minimum):
    """Numeric dot-separated comparison; a non-numeric observation never satisfies a floor."""
    if minimum is None:
        return True
    if not isinstance(observed, str):
        return False
    match = re.match(r"([0-9]{1,6}(?:\.[0-9]{1,6}){1,3})(?![0-9.])", observed.strip())
    if match is None or not _VERSION.fullmatch(minimum):
        return False
    have = [int(part) for part in match[1].split(".")]
    need = [int(part) for part in minimum.split(".")]
    width = max(len(have), len(need))
    return have + [0] * (width - len(have)) >= need + [0] * (width - len(need))


def execution_context(*, run=_run, timeout=10.0, root=Path("/")):
    """This process's HW-01 execution_context using the report's own rules, or None (unknown).

    Same evidence and precedence as collect()/normalize(): the WSL kernel marker,
    positive container/VM markers, then the OS's own statement (host_signal).
    """
    platform = sys.platform
    if not (platform == "darwin" or platform.startswith("linux")):
        return None
    wsl = False
    signals = set()
    if platform.startswith("linux"):
        try:
            release = (root / "proc/sys/kernel/osrelease").read_text(encoding="utf-8", errors="replace")
        except OSError:
            release = ""
        wsl = "microsoft" in release.lower()
        signals |= set(context_signals(root))
    host = host_signal(run, timeout, platform=platform)
    if host:
        signals.add(host)
    if "container" in signals:
        return "container"
    if wsl:
        return "wsl"
    if "vm" in signals:
        return "vm"
    return "native_host" if "native_host" in signals else None


def _apple_gpu(run, timeout):
    text, reason = run_probe(run, sys.executable, ["-I", "-c", _SCRIPTS["apple"]], timeout)
    if reason is not None:
        return False
    try:
        data = parse_json(text)
    except (ValueError, TypeError, RecursionError):
        return False
    rows = data.get("devices") if isinstance(data, dict) else None
    return isinstance(rows, list) and any(
        isinstance(row, dict) and row.get("vendor") == "apple" and row.get("unified") is True for row in rows)


def _nvidia_gpu(run, timeout, minimum):
    rows, reason = query_nvidia_smi(run, timeout)
    return reason is None and any(driver_at_least(row["driver"], minimum) for row in rows)


def _drm_vendors(root):
    vendors = set()
    for path in sorted((root / "sys/class/drm").glob("card[0-9]*/device/vendor"))[:64]:
        try:
            vendors.add(_PCI_VENDORS.get(path.read_text(encoding="ascii", errors="replace").strip().lower()))
        except OSError:
            continue
    vendors.discard(None)
    return vendors


def accelerator_available(accelerator, platform, *, run=_run, timeout=10.0, root=Path("/")):
    """True when this machine, observed now, satisfies the profile's accelerator rule."""
    if platform is None:
        return False
    context = execution_context(run=run, timeout=timeout, root=root)
    vendors = set(accelerator["vendors"])
    if context is None:
        if not (platform[0] == "macos" and "apple" in vendors and "native_host" in accelerator["execution_contexts"]):
            return False
    elif context not in accelerator["execution_contexts"]:
        return False
    minimum = accelerator["min_driver_version"]
    if "apple" in vendors and platform[0] == "macos" and minimum is None and _apple_gpu(run, timeout):
        return True
    if "nvidia" in vendors and _nvidia_gpu(run, timeout, minimum):
        return True
    # AMD/Intel (Vulkan) profiles carry no driver floor; the DRM vendor id is the observation.
    return minimum is None and platform[0] == "linux" and bool(vendors & {"amd", "intel"} & _drm_vendors(root))
