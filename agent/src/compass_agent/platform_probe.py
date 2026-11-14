"""Standard-library/psutil inventory used only when Fastfetch cannot run.

It keeps the CPU path usable (OS, architecture, CPU, RAM) and never guesses a
GPU or a disk medium; those keep the Fastfetch failure as their unknown reason.
"""
from __future__ import annotations

import sys

from .probe import parse_json, run_probe


# The child emits Fastfetch-shaped module results so one normalizer applies the
# same allowlists, WSL detection and privacy rules to both sources.
PLATFORM_SCRIPT = r'''
import json
import os
import platform
import re
import subprocess


def text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def brand(value):
    """Drop trademark marks, the clock and an integrated-GPU suffix, as Fastfetch does."""
    value = text(value)
    if value is None:
        return None
    value = re.sub(r"\((?:R|r|TM|tm)\)", "", value)
    value = re.split(r"\s+(?:w/|with)\s+|\s*@", value)[0]
    value = re.sub(r"\s+(?:\d+-Core\s+)?Processor$|\s+CPU$", "", " ".join(value.split()))
    return value if re.search(r"[A-Za-z0-9]", value) else None


def lscpu_models():
    # ARM kernels list part numbers instead of a model name; lscpu decodes them per cluster.
    done = subprocess.run(["lscpu"], capture_output=True, text=True, timeout=5,
                          stdin=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C"))
    if done.returncode:
        return None
    names = []
    for line in done.stdout.splitlines():
        label, _, value = line.partition(":")
        name = brand(value) if label.strip() == "Model name" else None
        if name and name not in names:
            names.append(name)
    return " + ".join(names) or None


def os_release():
    fields = {}
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            with open(path, encoding="utf-8", errors="replace") as stream:
                lines = stream.read(65536).splitlines()
        except OSError:
            continue
        for line in lines:
            name, separator, value = line.partition("=")
            if separator and name in ("ID", "NAME", "VERSION_ID"):
                fields[name] = value.strip().strip('"').strip("'")
        break
    return fields


def cpu_model(system):
    if system == "Linux":
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as stream:
            for line in stream.read(1048576).splitlines():
                if line.lower().startswith("model name"):
                    return brand(line.partition(":")[2])
        return lscpu_models()
    if system == "Darwin":
        done = subprocess.run(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
                              capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        return brand(done.stdout) if done.returncode == 0 else None
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return brand(winreg.QueryValueEx(key, "ProcessorNameString")[0])


def collect():
    system = platform.system()
    if system not in ("Linux", "Darwin", "Windows"):
        return {"reason": "probe_not_implemented"}
    try:
        import psutil
    except ImportError:
        return {"reason": "command_unavailable"}
    if system == "Darwin":
        os_info = {"id": "macos", "name": "macOS", "versionID": text(platform.mac_ver()[0])}
    elif system == "Windows":
        os_info = {"id": "windows", "name": "Windows", "versionID": text(platform.version())}
    else:
        fields = os_release()
        os_info = {"id": text(fields.get("ID")), "name": text(fields.get("NAME")),
                   "versionID": text(fields.get("VERSION_ID"))}
    try:
        model = cpu_model(system)
    except Exception:
        model = None
    return {"modules": [
        {"type": "OS", "result": os_info},
        {"type": "Kernel", "result": {"name": system, "release": text(platform.release()),
                                      "architecture": text(platform.machine())}},
        {"type": "CPU", "result": {"cpu": model, "cores": {
            "physical": psutil.cpu_count(logical=False), "logical": psutil.cpu_count(logical=True)}}},
        {"type": "Memory", "result": {"total": psutil.virtual_memory().total}},
    ]}


if __name__ == "__main__":
    try:
        result = collect()
    except Exception:
        result = {"reason": "not_collected"}
    print(json.dumps(result, allow_nan=False))
'''


def fallback_inventory(run, timeout):
    """Return Fastfetch-shaped modules, or None when the fallback is unusable too."""
    text, reason = run_probe(run, sys.executable, ["-I", "-c", PLATFORM_SCRIPT], timeout)
    if reason is not None:
        return None
    try:
        data = parse_json(text)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or set(data) != {"modules"}
            or not isinstance(data["modules"], list) or not data["modules"]):
        return None
    return data["modules"]
