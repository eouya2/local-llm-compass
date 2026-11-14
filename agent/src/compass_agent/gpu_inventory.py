"""GPU enumeration that does not depend on Fastfetch.

Fastfetch stays the primary inventory. When it is absent, fails, or lists no GPU,
the OS's own tools enumerate devices so the GPU path is still offered:

- NVIDIA (Linux, WSL, Windows): ``nvidia-smi --query-gpu=index,name,driver_version,
  memory.total,memory.free,pci.bus_id --format=csv,noheader,nounits``;
- Linux DRM: ``/sys/class/drm/card<N>/device/{vendor,class}`` (display-class PCI
  functions; 0x1002 amd, 0x8086 intel, 0x10de nvidia) with the model name from
  ``lspci -mm -D -s <bus>`` when lspci is installed, else unknown;
- macOS: ``system_profiler SPDisplaysDataType -json`` (``sppci_model`` and
  ``spdisplays_vendor`` only; display serials and everything else are discarded).

Devices get the report's usual ``gpu-<N>`` ids and only identity facts (model,
vendor, driver). Memory pools are left to enrich_gpu, which then applies the same
nvidia-smi / Metal rules to these devices. The same GPU seen by two sources (PCI
bus id, or NVIDIA DRM cards when nvidia-smi already listed devices) is kept once.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from .gpu_probe import NVIDIA_SMI, WSL_NVIDIA_SMI, _SMI_UNSUPPORTED, _smi_rows
from .normalize import observed, safe_text, unknown
from .probe import add_evidence, parse_json, run_probe

NVIDIA_SMI_INVENTORY = ["--query-gpu=index,name,driver_version,memory.total,memory.free,pci.bus_id",
                        "--format=csv,noheader,nounits"]
_PCI_VENDORS = {"0x1002": "amd", "0x8086": "intel", "0x10de": "nvidia"}
_BUS = re.compile(r"([0-9A-Fa-f]{1,8}):([0-9A-Fa-f]{1,2}):([0-9A-Fa-f]{1,2})\.([0-7])")
_DRIVER = re.compile(r"\d+(?:\.\d+)+(?:[-+ ][A-Za-z0-9._-]+)?")
_SOURCES = {
    "nvidia-smi": "nvidia-smi --query-gpu=index,name,driver_version,memory.total,memory.free,pci.bus_id "
                  "--format=csv,noheader,nounits; GPU enumeration used because Fastfetch listed no GPU",
    "drm": "Linux /sys/class/drm/card*/device vendor and display class; model from lspci -mm when installed; "
           "GPU enumeration used because Fastfetch listed no GPU",
    "system-profiler": "macOS system_profiler SPDisplaysDataType -json sppci_model/spdisplays_vendor only; "
                       "GPU enumeration used because Fastfetch listed no GPU",
}


def pci_bus(value):
    """(domain, bus, device, function) from an nvidia-smi or sysfs PCI address, or None."""
    match = _BUS.fullmatch(value.strip()) if isinstance(value, str) else None
    return tuple(int(part, 16) for part in match.groups()) if match else None


def _nvidia(run, timeout):
    executable = NVIDIA_SMI
    text, reason = run_probe(run, executable, NVIDIA_SMI_INVENTORY, timeout)
    if reason == "command_unavailable" and Path(WSL_NVIDIA_SMI).is_file():
        text, reason = run_probe(run, WSL_NVIDIA_SMI, NVIDIA_SMI_INVENTORY, timeout)
    if reason is not None:
        return []
    try:
        rows = _smi_rows(text, 6)
    except ValueError:
        return []
    devices = []
    for _, name, driver, _, _, bus in rows:
        name = safe_text(name) if name not in _SMI_UNSUPPORTED else None
        if name is None:
            return []  # an unnamed handle could be any GPU; claim nothing
        devices.append({"vendor": "nvidia", "model": name,
                        "driver": driver if _DRIVER.fullmatch(driver) else None, "bus": pci_bus(bus)})
    return devices


def _lspci_model(run, timeout, address):
    text, reason = run_probe(run, "lspci", ["-mm", "-D", "-s", address], timeout)
    if reason is not None:
        return None
    try:
        fields = shlex.split(text.splitlines()[0]) if text.strip() else []
    except ValueError:
        return None
    # Slot "Class" "Vendor" "Device" [...]: the fourth field is the device name.
    return safe_text(fields[3]) if len(fields) >= 4 and pci_bus(fields[0]) else None


def _drm(run, timeout, root, known):
    """Display-class DRM devices not already ``known(vendor, bus)`` from another source."""
    devices = []
    base = root / "sys/class/drm"
    try:
        cards = sorted(path for path in base.iterdir() if re.fullmatch(r"card[0-9]{1,3}", path.name))
    except OSError:
        return []
    for card in cards[:64]:
        device = card / "device"
        try:
            vendor = _PCI_VENDORS.get((device / "vendor").read_text(encoding="ascii").strip().lower())
            display = (device / "class").read_text(encoding="ascii").strip().lower().startswith("0x03")
            address = device.resolve().name
        except (OSError, UnicodeError):
            continue
        if vendor is None or not display:
            continue
        bus = pci_bus(address)
        if known(vendor, bus):
            continue
        devices.append({"vendor": vendor, "bus": bus, "driver": None,
                        "model": _lspci_model(run, timeout, address) if bus else None})
    return devices


def _system_profiler(run, timeout):
    text, reason = run_probe(run, "/usr/sbin/system_profiler", ["SPDisplaysDataType", "-json"], timeout)
    if reason is not None:
        return []
    try:
        entries = parse_json(text).get("SPDisplaysDataType")
    except (ValueError, TypeError, AttributeError, RecursionError):
        return []
    if not isinstance(entries, list):
        return []
    devices = []
    for entry in entries[:16]:
        if not isinstance(entry, dict) or entry.get("sppci_device_type") != "spdisplays_gpu":
            continue
        vendor = entry.get("spdisplays_vendor")
        vendor = {"sppci_vendor_apple": "apple", "sppci_vendor_amd": "amd", "sppci_vendor_intel": "intel",
                  "sppci_vendor_nvidia": "nvidia"}.get(vendor.lower() if isinstance(vendor, str) else None,
                                                      "other")
        devices.append({"vendor": vendor, "model": safe_text(entry.get("sppci_model")), "driver": None,
                        "bus": None})
    return devices


def discover_gpus(report, *, run, timeout, root=Path("/")):
    """Add OS-enumerated GPUs when the Fastfetch inventory has none; never duplicates."""
    inventory = report["gpu_inventory"]
    if inventory["devices"]:
        return
    os_name = report["system"]["os"]["value"]
    found = []
    if os_name in {"linux", "windows"}:
        nvidia = _nvidia(run, timeout)
        found += [("nvidia-smi", item) for item in nvidia]
        if os_name == "linux":
            buses = {item["bus"] for item in nvidia if item["bus"]}
            # nvidia-smi already named every NVIDIA GPU; a matching PCI bus id is the same device.
            found += [("drm", item) for item in _drm(run, timeout, root, lambda vendor, bus: (
                (bus is not None and bus in buses) or (vendor == "nvidia" and bool(nvidia))))]
    elif os_name == "macos":
        found += [("system-profiler", item) for item in _system_profiler(run, timeout)]
    evidence = {}
    for source, item in found:
        if source not in evidence:
            evidence[source] = add_evidence(report, "gpu-inventory-" + source, _SOURCES[source], "device")
            inventory["evidence_ids"].append(evidence[source])
        key = evidence[source]
        model = item["model"]
        inventory["devices"].append(dict(
            id=f"gpu-{len(inventory['devices'])}",
            model=observed(model, key) if model else unknown("not_collected", key),
            vendor=observed(item["vendor"], key),
            device_kind=unknown("probe_not_implemented", key),
            architecture=unknown("probe_not_implemented", key),
            driver_version=observed(item["driver"], key) if item["driver"] else unknown("not_collected", key),
            memory_pool_ids=[],
            addressable_memory_limit_bytes=unknown("probe_not_implemented", key),
        ))
    if inventory["devices"]:
        # Visible devices are identified; this does not prove exhaustive enumeration.
        inventory["status"] = "partial"
