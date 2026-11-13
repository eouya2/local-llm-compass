"""Translate a fixed Fastfetch inventory to HW-01 without inferring model support.

Only allowlisted fields are retained. Memory budgets, device topology and runtime
support require more specific probes; a device name is not evidence for them.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone


MODULE_PATHS = {
    "OS": "/system/os",
    "Kernel": "/system/kernel_version",
    "CPU": "/cpu",
    "Memory": "/memory",
    "GPU": "/gpu_inventory",
    "PhysicalDisk": "/storage",
}
LIST_MODULES = {"GPU", "PhysicalDisk"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def unknown(reason="missing_field", evidence_id=None):
    return dict(value=None, status="unknown", evidence_id=evidence_id,
                confidence="unknown", reason=reason)


def observed(value, evidence_id, confidence="high"):
    return dict(value=value, status="observed", evidence_id=evidence_id,
                confidence=confidence, reason=None)


def safe_text(value, *, display_name=False):
    # Only OS display names may contain slash punctuation. Other facts retain
    # the stricter grammar; raw diagnostics are never passed through here.
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    if re.search(r"[\x00-\x1f\x7f-\x9f\\:@]", value):
        return None
    if "/" in value:
        if not display_name or value.count("/") > 1 or value.rstrip().endswith("/"):
            return None
        # Reject rooted/home/dot-relative paths and multi-segment paths, even
        # inside a display label. A lone interior slash is ambiguous without
        # provenance, so accept it only in this designated display-name field.
        if re.search(r"""(?:^|[\s"'=(\[{])(?:/|~|\.\.?/)""", value):
            return None
    return value.strip()


def error_code(message):
    """Classify a diagnostic, but never preserve it (it can include private paths)."""
    text = message.lower() if isinstance(message, str) else ""
    if "permission" in text or "access denied" in text or "not permitted" in text:
        return "permission_denied"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    return "not_collected"


def normalize(payload, *, version="unknown", observed_at=None, context_signals=(), failure=None,
              source="fastfetch"):
    """Return an HW-01 report even when modules are absent or malformed.

    context_signals contains only positive local container/VM observations. The
    collector, not Fastfetch's user config, selects modules and enumeration flags.
    Fixtures passed by tests are not real-world evidence of device support.

    source="platform" marks a payload built by the standard-library fallback when
    Fastfetch could not run; modules it cannot provide keep the Fastfetch failure.
    """
    if source not in {"fastfetch", "platform"}:
        raise ValueError("unknown inventory source")
    stamp = observed_at or now()
    version = version if isinstance(version, str) and re.fullmatch(
        r"\d+\.\d+\.\d+(?:[-+.][a-zA-Z0-9.-]+)?", version
    ) else "unknown"
    errors, evidence, modules, reasons = [], [], {}, {}

    def fail(code, path, message):
        errors.append(dict(code=code, field_paths=[path], message=message))

    if failure and source == "fastfetch":
        reasons = dict.fromkeys(MODULE_PATHS, failure)
    elif not isinstance(payload, list):
        reasons = dict.fromkeys(MODULE_PATHS, "parse_error")
    else:
        for entry in payload:
            if not isinstance(entry, dict) or not isinstance(entry.get("type"), str):
                fail("parse_error", "/gpu_inventory", "Malformed inventory module was ignored.")
                continue
            name = entry["type"]
            if name not in MODULE_PATHS:
                continue
            if name in modules or name in reasons:
                modules.pop(name, None)
                reasons[name] = "parse_error"
            elif "error" in entry:
                reasons[name] = error_code(entry["error"])
            elif "result" not in entry or entry["result"] is None:
                reasons[name] = "missing_field"
            elif not isinstance(entry["result"], list if name in LIST_MODULES else dict):
                reasons[name] = "parse_error"
            else:
                modules[name] = entry["result"]

    def key(name):
        return source + "-" + name.lower()

    for name, path in MODULE_PATHS.items():
        description = (
            f"Fastfetch {version}; config=agent-owned stdin JSON; "
            f"modules=OS:Kernel:CPU:Memory:GPU:PhysicalDisk; "
            f"GPU hide-type=none; detection-method=auto; driver-specific=true; module={name}"
        ) if source == "fastfetch" else (
            f"Python platform/psutil fallback because Fastfetch did not run; module={name}; "
            "GPU and disk medium are not collected by this fallback"
        )
        evidence.append(dict(id=key(name), kind="local_probe", source=description,
                             recorded_at=stamp, observed_at=stamp,
                             scope="device" if name == "GPU" else "execution_environment",
                             reference_url=None))
        if name not in modules:
            reasons.setdefault(name, failure or "missing_field")
            fail(reasons[name], path, f"Inventory module {name} did not yield a usable result.")

    def fact(name, value, path, *, numeric=False, minimum=1, required=False, display_name=False):
        key = source + "-" + name.lower()
        if name in reasons:
            return unknown(reasons[name], key)
        if value is None or value == "":
            if required:
                fail("missing_field", path, "A required inventory value is absent.")
            return unknown("missing_field", key)
        valid = (type(value) is int and value >= minimum if numeric
                 else safe_text(value, display_name=display_name) is not None)
        if not valid:
            fail("parse_error", path, "An inventory value has an invalid type, range or content.")
            return unknown("parse_error", key)
        return observed(value if numeric else value.strip(), key)

    os_data, kernel, cpu, memory = (modules.get(n, {}) for n in ("OS", "Kernel", "CPU", "Memory"))
    kernel_name = safe_text(kernel.get("name"))
    os_name = {"Darwin": "macos", "Linux": "linux", "Windows_NT": "windows",
               "Windows NT": "windows", "Windows": "windows", "WIN32_NT": "windows"}.get(kernel_name)
    os_source = key("Kernel")
    if not os_name:
        os_id = safe_text(os_data.get("id"))
        os_name = {"macos": "macos", "windows": "windows"}.get(os_id)
        os_source = key("OS")
    system_os = (observed(os_name, os_source)
                 if os_name else unknown(reasons.get("OS", "missing_field")))
    raw_arch = fact("Kernel", kernel.get("architecture"), "/system/architecture", required=True)
    if raw_arch["value"]:
        raw_arch["value"] = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64",
                             "x86_64": "x86_64", "x64": "x86_64", "i386": "x86",
                             "i686": "x86", "x86": "x86", "armv7l": "armv7l"}.get(
                                 raw_arch["value"].lower(), "other")
    release = fact("Kernel", kernel.get("release"), "/system/kernel_version")
    context = unknown("virtualization_boundary")
    wsl_version = unknown("not_collected")
    if os_name in {"macos", "windows"}:
        wsl_version = dict(value=None, status="not_applicable", evidence_id=None,
                           confidence="high", reason="not_applicable")
    wsl_kernel = os_name == "linux" and "microsoft" in (release["value"] or "").lower()
    if wsl_kernel:
        context = observed("wsl", key("Kernel"), "medium")
        # WSL1 shares the Microsoft marker: do not guess a generation without WSL2.
        if "wsl2" in release["value"].lower():
            wsl_version = observed(2, key("Kernel"), "medium")
    signals = set(context_signals) & {"container", "vm"}
    if signals:
        evidence.append(dict(id="context-probe", kind="local_probe",
                             source="Positive container marker or known virtual DMI product; names discarded",
                             recorded_at=stamp, observed_at=stamp,
                             scope="execution_environment", reference_url=None))
        # A container may use a WSL kernel; report the immediate execution boundary.
        if "container" in signals:
            context = observed("container", "context-probe", "medium")
        elif not wsl_kernel:
            context = observed("vm", "context-probe", "medium")

    total = fact("Memory", memory.get("total"), "/memory/environment_total_bytes",
                 numeric=True, required=True)
    if context["value"] == "container" and total["value"] is not None:
        # /proc/meminfo may expose host RAM rather than a cgroup allocation.
        total = unknown("virtualization_boundary", key("Memory"))
    available = unknown("probe_not_implemented", key("Memory"))
    pools = [dict(id="environment-ram", kind="system_ram", scope="execution_environment",
                  total_bytes=total.copy(), available_bytes=available.copy(),
                  evidence_ids=[key("Memory")])]
    cores = cpu.get("cores", {})
    if not isinstance(cores, dict):
        cores = {}
        fail("parse_error", "/cpu", "CPU core counts have an invalid structure.")
    devices = []
    gpu_status = "unknown"
    if "GPU" in modules:
        for index, gpu in enumerate(modules["GPU"]):
            if not isinstance(gpu, dict):
                fail("parse_error", "/gpu_inventory", "Malformed GPU entry was ignored.")
                continue
            if not (safe_text(gpu.get("name")) or safe_text(gpu.get("vendor"))):
                fail("missing_field", "/gpu_inventory", "GPU entry has no usable identity fields.")
                continue
            root = f"/gpu_inventory/devices/{len(devices)}"
            model = fact("GPU", gpu.get("name"), root + "/model")
            vendor = fact("GPU", gpu.get("vendor"), root + "/vendor")
            if vendor["value"]:
                value = vendor["value"].lower()
                vendor["value"] = next((name for name, pattern in (
                    ("nvidia", r"\bnvidia\b"), ("apple", r"\bapple\b"),
                    ("amd", r"\bamd\b|advanced micro devices"), ("intel", r"\bintel\b"),
                ) if re.search(pattern, value)), "other")
            # Linux DRM/PCI classification is a name/bus heuristic upstream (a GB10 SoC is
            # reported as Discrete). Only the WSL path reads the OS adapter-type flags.
            kind = unknown("probe_not_implemented", key("GPU"))
            if (context["value"] == "wsl" and gpu.get("type") in ("Integrated", "Discrete")
                    and isinstance(gpu.get("platformApi"), str)
                    and re.fullmatch(r"WDDM \d{1,3}\.\d{1,3}", gpu["platformApi"])):
                kind = observed(gpu["type"].lower(), key("GPU"), "medium")
            devices.append(dict(
                id=f"gpu-{index}", model=model, vendor=vendor,
                device_kind=kind,
                architecture=unknown("probe_not_implemented", key("GPU")),
                driver_version=fact("GPU", gpu.get("driver"), root + "/driver_version"),
                memory_pool_ids=[],
                addressable_memory_limit_bytes=unknown("probe_not_implemented", key("GPU")),
            ))
        # Fastfetch may skip inaccessible adapters internally. A successful list
        # identifies visible devices, but does not prove exhaustive enumeration.
        gpu_status = "partial" if devices else "unknown"
        if not devices:
            fail("missing_field", "/gpu_inventory", "No usable GPU entries; absence of a GPU is unverified.")

    # Every fixed disk agreeing is the only cross-platform statement Fastfetch
    # supports; it does not map a volume to a disk, so mixed kinds stay unknown.
    medium = unknown(reasons.get("PhysicalDisk", "not_measured"), key("PhysicalDisk"))
    if "PhysicalDisk" in modules:
        kinds = set()
        for disk in modules["PhysicalDisk"]:
            if not isinstance(disk, dict) or type(disk.get("removable")) is not bool:
                fail("parse_error", "/storage", "Malformed disk entry; storage medium is unverified.")
                kinds = {None}
                break
            if not disk["removable"]:
                kinds.add({"SSD": "ssd", "HDD": "hdd"}.get(disk.get("kind")))
        if context["value"] in {"wsl", "vm", "container"}:
            # Virtual disks report an arbitrary rotational flag.
            medium = unknown("virtualization_boundary", key("PhysicalDisk"))
        elif len(kinds) == 1 and None not in kinds:
            medium = observed(kinds.pop(), key("PhysicalDisk"), "medium")
    storage = dict(evidence_ids=[key("PhysicalDisk")], volumes=[dict(
        id="user-data", role="user_data", scope="execution_environment",
        total_bytes=unknown("probe_not_implemented"), available_bytes=unknown("probe_not_implemented"),
        medium=medium, evidence_ids=[key("PhysicalDisk")])])

    return dict(
        schema_version="0.2.0", report_id="hw-" + uuid.uuid4().hex,
        report_kind="observation", created_at=stamp,
        system=dict(os=system_os,
                    os_version=fact("OS", os_data.get("versionID") or os_data.get("version"), "/system/os_version"),
                    architecture=raw_arch, execution_context=context,
                    physical_host_os=unknown("virtualization_boundary"),
                    physical_host_os_version=unknown("virtualization_boundary"),
                    wsl_version=wsl_version, kernel_version=release,
                    distribution=fact("OS", os_data.get("name"), "/system/distribution",
                                      display_name=True)),
        cpu=dict(model=fact("CPU", cpu.get("cpu"), "/cpu/model", required=True),
                 physical_cores=fact("CPU", cores.get("physical"), "/cpu/physical_cores", numeric=True),
                 logical_cores=fact("CPU", cores.get("logical"), "/cpu/logical_cores", numeric=True),
                 memory_pool_ids=["environment-ram"]),
        memory=dict(environment_total_bytes=total, environment_available_bytes=available, pools=pools),
        gpu_inventory=dict(status=gpu_status, evidence_ids=[key("GPU")], devices=devices),
        storage=storage,
        runtimes=[], evidence=evidence, errors=errors,
    )
