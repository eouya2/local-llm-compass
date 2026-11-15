"""Bounded, read-only local probes. Never install dependencies or use a shell."""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .normalize import error_code, normalize, now
from .gpu_inventory import discover_gpus
from .gpu_probe import enrich_gpu
from .memory_probe import enrich_memory
from .platform_probe import fallback_inventory
from .runtime_probe import enrich_runtimes
from .storage_probe import enrich_storage


CONFIG = {
    "modules": ["OS", "Kernel", "CPU", "Memory", {
        "type": "GPU", "hideType": "none", "detectionMethod": "auto", "driverSpecific": True,
    }],
}
MAX_JSON_BYTES = 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024


class OutputLimitExceeded(ValueError):
    """A probe exceeded its bounded output budget; output must be discarded."""


def context_signals(root=Path("/")):
    """Positive Linux boundary signals only; absence never proves native host.

    Product names are used only to recognize a VM; raw contents are discarded.
    A container or guest without these markers remains unknown.
    """
    signals = []
    for marker in (".dockerenv", "run/.containerenv"):
        try:
            if (root / marker).is_file():
                signals.append("container")
                break
        except OSError:
            pass
    try:
        with (root / "sys/class/dmi/id/product_name").open(encoding="utf-8") as handle:
            name = handle.read(256).strip().lower()
        if any(value in name for value in (
            "kvm", "virtualbox", "vmware", "virtual machine", "qemu", "parallels",
        )):
            signals.append("vm")
    except (OSError, UnicodeError):
        pass
    return tuple(signals)


# systemd-detect-virt identifiers; "wsl" is left to the WSL kernel check.
_DETECT_VIRT = {
    "vm": {"kvm", "amazon", "qemu", "bochs", "xen", "uml", "vmware", "oracle", "microsoft",
           "zvm", "parallels", "bhyve", "qnx", "acrn", "powervm", "apple", "sre", "google", "vm-other"},
    "container": {"openvz", "lxc", "lxc-libvirt", "systemd-nspawn", "docker", "podman",
                  "rkt", "proot", "pouch", "container-other"},
}


def host_signal(run, timeout, platform=sys.platform):
    """The OS's own virtualization statement: native_host, vm, container or None.

    Only explicit answers count: macOS kern.hv_vmm_present and systemd-detect-virt.
    A missing tool, a failure or an unrecognised answer proves nothing.
    """
    if platform == "darwin":
        command, arguments = "/usr/sbin/sysctl", ["-n", "kern.hv_vmm_present"]
    elif platform.startswith("linux"):
        command, arguments = "systemd-detect-virt", []
    else:
        return None
    try:
        result = run(command, arguments, timeout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    answer = result.stdout.strip() if isinstance(result.stdout, str) else ""
    if platform == "darwin":
        return {"0": "native_host", "1": "vm"}.get(answer) if result.returncode == 0 else None
    if answer == "none" and result.returncode == 1:  # systemd's documented "not virtualized"
        return "native_host"
    if result.returncode == 0:
        return next((kind for kind, names in _DETECT_VIRT.items() if answer in names), None)
    return None


def _run(executable, arguments, timeout, *, config=None):
    command = [str(executable), *arguments]
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE if config is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, shell=False,
    )
    stdout, stderr = bytearray(), bytearray()
    exceeded = threading.Event()
    read_failed = threading.Event()

    def stop():
        try:
            process.kill()
        except ProcessLookupError:
            pass

    def drain(stream, buffer, limit):
        try:
            with stream:
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    if len(buffer) + len(chunk) > limit:
                        exceeded.set()
                        stop()
                        break
                    buffer.extend(chunk)
        except OSError:
            read_failed.set()

    readers = [threading.Thread(target=drain, args=(stream, buffer, limit), daemon=True)
               for stream, buffer, limit in (
                   (process.stdout, stdout, MAX_JSON_BYTES),
                   (process.stderr, stderr, MAX_STDERR_BYTES),
               )]
    for reader in readers:
        reader.start()
    try:
        if config is not None:
            # The fixed config is smaller than a pipe buffer and contains no user commands.
            try:
                process.stdin.write(config.encode("utf-8"))
            except BrokenPipeError:
                pass
            finally:
                process.stdin.close()
        process.wait(timeout=max(0, deadline - time.monotonic()))
        for reader in readers:
            reader.join(timeout=max(0, deadline - time.monotonic()))
        if any(reader.is_alive() for reader in readers):
            raise subprocess.TimeoutExpired(command, timeout)
        if exceeded.is_set():
            raise OutputLimitExceeded("Probe output limit exceeded")
        if read_failed.is_set():
            raise OSError("Probe output could not be read")
        return subprocess.CompletedProcess(command, process.returncode,
                                           stdout.decode("utf-8"), stderr.decode("utf-8"))
    finally:
        if process.poll() is None:
            stop()
        process.wait()
        for reader in readers:
            reader.join(timeout=0.1)


def collect(executable="fastfetch", timeout=10.0, *, inventory_only=False):
    """Collect a report; probe failures are data, not uncaught process exceptions.

    Timeout applies independently to each command. Neither raw output nor raw
    exception/diagnostic messages are included in a saved report. Optional probes
    only inspect installed components; inventory_only selects Fastfetch alone.
    When Fastfetch cannot run, a standard-library/psutil fallback still reports
    OS, CPU and RAM so the CPU path stays usable; GPUs stay unknown.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    signals = context_signals()
    if not inventory_only:
        host = host_signal(_run, timeout)
        signals = (*signals, host) if host else signals
    version = "unknown"
    try:
        result = _run(executable, ["--version-raw"], timeout)
        if result.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+.][a-zA-Z0-9.-]+)?", result.stdout.strip()):
            version = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    failure, payload = None, None
    try:
        result = _run(executable, ["--config", "-", "--format", "json"], timeout,
                      config=json.dumps(CONFIG))
        if result.returncode:
            failure = error_code(result.stderr)
        elif len(result.stdout.encode("utf-8")) > MAX_JSON_BYTES:
            failure = "parse_error"
        else:
            # Reject JavaScript NaN/Infinity, which Python otherwise accepts.
            def reject_constant(_):
                raise ValueError("non-finite JSON value")
            payload = json.loads(result.stdout, parse_constant=reject_constant)
    except FileNotFoundError:
        failure = "command_unavailable"
    except PermissionError:
        failure = "permission_denied"
    except subprocess.TimeoutExpired:
        failure = "timeout"
    except (ValueError, UnicodeError, RecursionError):
        failure = "parse_error"
    except OSError:
        failure = "not_collected"
    source = "fastfetch"
    if failure is not None and not inventory_only:
        fallback = fallback_inventory(_run, timeout)
        if fallback is not None:
            payload, source = fallback, "platform"
    report = normalize(payload, version=version, observed_at=now(),
                       context_signals=signals, failure=failure, source=source)
    if version == "unknown" and source == "fastfetch":
        report["errors"].append(dict(
            code="version_not_checked", field_paths=["/evidence"],
            message="Fastfetch version could not be checked; parsed fields require review.",
        ))
    if not inventory_only:
        # Fastfetch-free GPU enumeration when Fastfetch is absent or listed no GPU.
        discover_gpus(report, run=_run, timeout=timeout)
        enrich_memory(report, run=_run, timeout=timeout)
        enrich_storage(report, run=_run, timeout=timeout)
        enrich_gpu(report, run=_run, timeout=timeout)
        enrich_runtimes(report, run=_run, timeout=timeout)
        report["created_at"] = now()
    return report
