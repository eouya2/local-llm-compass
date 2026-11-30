"""Optional GPU memory observations; API memory regions are not fit budgets.

API references (no workload execution is performed):
https://docs.nvidia.com/deploy/nvidia-smi/index.html (--query-gpu fields, addressing_mode)
https://docs.nvidia.com/deploy/nvml-api/latest/api/group__nvmlDeviceQueries.html
https://rocm.docs.amd.com/projects/amdsmi/en/latest/reference/amdsmi-py-api.html
https://github.com/ROCm/amdsmi/blob/amd-staging/src/amd_smi/amd_smi.cc
https://developer.apple.com/documentation/metal/mtldevice/hasunifiedmemory

NVIDIA is read with nvidia-smi (installed with every driver, Linux/WSL/Windows);
the optional NVML Python binding is only a fallback when nvidia-smi is absent.
A numeric framebuffer ``memory.total`` becomes a per-GPU ``dedicated_vram`` pool
unless ``addressing_mode`` is ATS (a coherent CPU/GPU address space such as Grace
Hopper, where the figure's topology is not established). A GPU whose
``memory.total`` is unsupported ("[N/A]"/"[Not Supported]") while
``addressing_mode`` is ATS has no framebuffer and computes from system RAM
(DGX Spark GB10): it is linked to the environment RAM pool as ``shared_system``,
like Apple Silicon. Any other combination stays unknown.

AMD's memory_total returns the underlying RSMI byte count. Its vram_info size
is truncated to MiB in the implementation, despite documentation saying MB;
we deliberately use memory_total instead. Memory technology proves no topology.
"""
from __future__ import annotations

import csv
import io
import re
import sys
from collections import Counter
from pathlib import Path

from .normalize import observed, safe_text, unknown
from .probe import add_error, add_evidence, parse_json, run_probe

NVIDIA_SMI = "nvidia-smi"
# WSL2 ships the Windows driver's nvidia-smi here; it is not always on PATH.
WSL_NVIDIA_SMI = "/usr/lib/wsl/lib/nvidia-smi"
NVIDIA_SMI_MEMORY = ["--query-gpu=index,name,driver_version,memory.total,memory.free",
                     "--format=csv,noheader,nounits"]
# Separate query: drivers predating the field reject the whole command.
NVIDIA_SMI_ADDRESSING = ["--query-gpu=index,addressing_mode", "--format=csv,noheader"]
NVIDIA_SMI_CAPABILITY = ["--query-gpu=index,name,compute_cap", "--format=csv,noheader,nounits"]
_SMI_UNSUPPORTED = frozenset({"[N/A]", "[Not Supported]", "N/A", "Not Supported"})
_MIB = 1024 ** 2


def _smi_rows(text, width):
    rows = []
    for fields in csv.reader(io.StringIO(text), skipinitialspace=True):
        if not fields:
            continue
        fields = [field.strip() for field in fields]
        if len(fields) != width or not fields[0].isdecimal() or len(fields[0]) > 3:
            raise ValueError("unexpected nvidia-smi row")
        rows.append(fields)
    if len(rows) > 128 or len({fields[0] for fields in rows}) != len(rows):
        raise ValueError("unexpected nvidia-smi rows")
    return rows


def _smi_mib(value):
    """(bytes, unsupported) for a ``nounits`` MiB field."""
    if value in _SMI_UNSUPPORTED:
        return None, True
    if not value.isascii() or not value.isdecimal() or len(value) > 12:
        raise ValueError("unexpected nvidia-smi memory value")
    return int(value) * _MIB, False


def parse_nvidia_smi(memory_text, addressing_text=None):
    """Rows shaped like the native child's wire format, from nvidia-smi CSV.

    ``memory_text`` answers NVIDIA_SMI_MEMORY: index, name, driver_version,
    memory.total [MiB], memory.free [MiB]. ``addressing_text`` (optional) answers
    NVIDIA_SMI_ADDRESSING: index, addressing_mode in {ATS, HMM, None}. Raises
    ValueError on any unexpected shape so the caller reports parse_error.
    """
    addressing = {}
    if addressing_text is not None:
        for index, mode in _smi_rows(addressing_text, 2):
            addressing[index] = mode if mode in {"ATS", "HMM", "None"} else None
    rows = []
    for index, name, driver, total, free in _smi_rows(memory_text, 5):
        row = {"vendor": "nvidia", "name": name, "driver": driver if driver not in _SMI_UNSUPPORTED else None,
               "addressing": addressing.get(index)}
        reasons = {}
        for key, value in (("total", total), ("free", free)):
            row[key], unsupported = _smi_mib(value)
            if unsupported:
                reasons[key] = "not_measured"
        row["memory_unsupported"] = "total" in reasons
        if row["driver"] is None:
            reasons["driver"] = "not_measured"
        if reasons:
            row["reasons"] = reasons
        rows.append(row)
    return rows


def query_nvidia_smi(run, timeout):
    """(rows, None) or (None, public reason) from the installed nvidia-smi."""
    executable = NVIDIA_SMI
    text, reason = run_probe(run, executable, NVIDIA_SMI_MEMORY, timeout)
    if reason == "command_unavailable" and Path(WSL_NVIDIA_SMI).is_file():
        executable = WSL_NVIDIA_SMI
        text, reason = run_probe(run, executable, NVIDIA_SMI_MEMORY, timeout)
    if reason is not None:
        return None, reason
    addressing, addressing_reason = run_probe(run, executable, NVIDIA_SMI_ADDRESSING, timeout)
    try:
        try:
            return parse_nvidia_smi(text, addressing if addressing_reason is None else None), None
        except ValueError:
            if addressing_reason is not None:
                raise
            # An unparsable optional addressing answer must not discard the memory rows.
            return parse_nvidia_smi(text), None
    except (ValueError, csv.Error):
        return None, "parse_error"


def _nvidia_capabilities(run, timeout):
    """Match a nonidentifying SM observation only to a unique inventory model, never by ordinal."""
    executable = WSL_NVIDIA_SMI if Path(WSL_NVIDIA_SMI).is_file() else NVIDIA_SMI
    text, reason = run_probe(run, executable, NVIDIA_SMI_CAPABILITY, timeout)
    if reason:
        return {}
    try:
        rows = _smi_rows(text, 3)
    except (ValueError, csv.Error):
        return {}
    counts = Counter(name for _, name, _ in rows)
    return {name: cap for _, name, cap in rows if counts[name] == 1 and re.fullmatch(r"[1-9]\d?\.\d", cap)}


# Native calls and optional imports run only in a timeout/output-bounded child.
# The wire format contains allowlisted facts, never handles or diagnostics.
_COMMON = r'''
import json

def failure(exc):
    status = getattr(exc, "err_code", None)
    if isinstance(status, int) and status in globals().get("amd_reasons", {}):
        return amd_reasons[status]
    name = type(exc).__name__.lower()
    code = getattr(getattr(exc, "err_code", None), "name", "").lower()
    if isinstance(exc, PermissionError) or "permission" in name or code == "no_perm":
        return "permission_denied"
    if isinstance(exc, TimeoutError) or "timeout" in name or "timeout" in code:
        return "timeout"
    if isinstance(exc, (ImportError, FileNotFoundError)) or "librarynotfound" in name:
        return "command_unavailable"
    if isinstance(exc, (ValueError, TypeError, UnicodeError)):
        return "parse_error"
    return "not_collected"

def field(row, key, call):
    try:
        value = call()
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        if value is not None and type(value) not in (str, int, bool):
            raise TypeError()
        row[key] = value
    except Exception as exc:
        row.setdefault("reasons", {})[key] = failure(exc)

def count_ok(count):
    if type(count) is not int or not 0 <= count <= 128:
        raise ValueError()
    return count
'''

_NVIDIA = r'''
def probe():
    import pynvml as nv
    nv.nvmlInit()
    try:
        rows = []
        for index in range(count_ok(nv.nvmlDeviceGetCount())):
            row = {"vendor": "nvidia"}
            rows.append(row)
            try:
                handle = nv.nvmlDeviceGetHandleByIndex(index)
            except Exception as exc:
                row["reasons"] = {"name": failure(exc)}
                continue
            field(row, "name", lambda: nv.nvmlDeviceGetName(handle))
            field(row, "driver", nv.nvmlSystemGetDriverVersion)
            try:
                memory = nv.nvmlDeviceGetMemoryInfo(handle)
            except Exception as exc:
                row.setdefault("reasons", {}).update(total=failure(exc), free=failure(exc))
            else:
                field(row, "total", lambda: memory.total)
                field(row, "free", lambda: memory.free)
        return {"devices": rows}
    finally:
        try:
            nv.nvmlShutdown()
        except Exception:
            pass
'''

_AMD = r'''
def probe():
    import amdsmi as amd
    global amd_reasons
    status = getattr(amd, "AmdSmiStatus", None)
    amd_reasons = {getattr(status, name): reason for name, reason in (
        ("NO_PERM", "permission_denied"), ("TIMEOUT", "timeout"),
        ("HSMP_TIMEOUT", "timeout"), ("DRIVER_NOT_LOADED", "command_unavailable"),
        ("FAIL_LOAD_MODULE", "command_unavailable"),
    ) if hasattr(status, name)}
    amd.amdsmi_init()
    try:
        handles = amd.amdsmi_get_processor_handles()
        count_ok(len(handles))
        rows = []
        for handle in handles:
            row = {"vendor": "amd"}
            rows.append(row)
            field(row, "name", lambda: amd.amdsmi_get_gpu_asic_info(handle)["market_name"])
            field(row, "driver", lambda: amd.amdsmi_get_gpu_driver_info(handle)["driver_version"])
            field(row, "total", lambda: amd.amdsmi_get_gpu_memory_total(handle, amd.AmdSmiMemoryType.VRAM))
            field(row, "vram_type", lambda: amd.amdsmi_get_gpu_vram_info(handle)["vram_type"])
        return {"devices": rows}
    finally:
        try:
            amd.amdsmi_shut_down()
        except Exception:
            pass
'''

_METAL = r'''
def probe():
    import ctypes as c
    metal = c.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
    objc = c.CDLL("/usr/lib/libobjc.A.dylib")
    objc.sel_registerName.argtypes = [c.c_char_p]
    objc.sel_registerName.restype = c.c_void_p
    address = c.cast(objc.objc_msgSend, c.c_void_p).value
    # Each signature is independent: never mutate a shared objc_msgSend restype.
    def send(result, obj, selector, *args, argtypes=()):
        fn = c.CFUNCTYPE(result, c.c_void_p, c.c_void_p, *argtypes)(address)
        return fn(obj, objc.sel_registerName(selector), *args)
    metal.MTLCopyAllDevices.argtypes = []
    metal.MTLCopyAllDevices.restype = c.c_void_p
    devices = metal.MTLCopyAllDevices()
    if not devices:
        return {"devices": []}
    try:
        rows = []
        for index in range(count_ok(send(c.c_ulong, devices, b"count"))):
            device = send(c.c_void_p, devices, b"objectAtIndex:", index, argtypes=(c.c_ulong,))
            row = {}
            rows.append(row)
            def name():
                string = send(c.c_void_p, device, b"name")
                return send(c.c_char_p, string, b"UTF8String")
            field(row, "name", name)
            row["vendor"] = "apple" if isinstance(row.get("name"), str) and row["name"].startswith("Apple ") else "other"
            selector = objc.sel_registerName(b"hasUnifiedMemory")
            if send(c.c_bool, device, b"respondsToSelector:", selector, argtypes=(c.c_void_p,)):
                field(row, "unified", lambda: send(c.c_bool, device, b"hasUnifiedMemory"))
        return {"devices": rows}
    finally:
        send(None, devices, b"release")
'''

_FINISH = r'''
try:
    result = probe()
except Exception as exc:
    result = {"reason": failure(exc)}
print(json.dumps(result, allow_nan=False))
'''

_SCRIPTS = {"nvidia": _COMMON + _NVIDIA + _FINISH,
            "amd": _COMMON + _AMD + _FINISH,
            "apple": _COMMON + _METAL + _FINISH}
_SOURCES = {
    "nvidia": "NVML nvmlDeviceGetName, nvmlSystemGetDriverVersion, nvmlDeviceGetMemoryInfo total/free bytes; API device region, topology unverified; NUMA/WDDM accounting is not an allocation guarantee",
    "nvidia-smi": "nvidia-smi --query-gpu=index,name,driver_version,memory.total,memory.free --format=csv,noheader,nounits (MiB x 1048576) and --query-gpu=index,addressing_mode; numeric framebuffer total without ATS = dedicated VRAM, unsupported total with ATS = unified system memory; free is a point-in-time reading, not an allocation guarantee",
    "amd": "AMD SMI amdsmi_get_gpu_asic_info market_name, amdsmi_get_gpu_driver_info driver_version, amdsmi_get_gpu_memory_total(VRAM) bytes; API VRAM region, topology unverified; no free-memory measurement",
    "apple": "Metal MTLCopyAllDevices name/hasUnifiedMemory; shared CPU memory topology only; no allocation limit or free-memory measurement",
}
_REASONS = {"command_unavailable", "permission_denied", "timeout", "parse_error",
            "missing_field", "not_collected", "not_measured"}
_VRAM_TYPES = {1: "HBM", 2: "HBM2", 3: "HBM2E", 4: "HBM3", 5: "HBM3E",
               10: "DDR2", 11: "DDR3", 12: "DDR4", 13: "DDR5",
               17: "GDDR1", 18: "GDDR2", 19: "GDDR3", 20: "GDDR4",
               21: "GDDR5", 22: "GDDR6", 23: "GDDR7", 30: "LPDDR4", 31: "LPDDR5"}


def _reason(row, key):
    reasons = row.get("reasons", {})
    reason = reasons.get(key) if isinstance(reasons, dict) else None
    return reason if isinstance(reason, str) and reason in _REASONS else "missing_field"


def _bytes_fact(row, key, evidence):
    value = row.get(key)
    if value is None:
        return unknown(_reason(row, key), evidence)
    # UINT64_MAX is the common unavailable sentinel, not usable capacity.
    if type(value) is not int or not 0 <= value < 2**64 - 1:
        return unknown("parse_error", evidence)
    return observed(value, evidence)


def _unavailable(report, device, index, evidence, reason):
    for key in ("device_kind", "architecture", "driver_version", "addressable_memory_limit_bytes"):
        if device[key]["status"] == "unknown":
            device[key] = unknown(reason, evidence)
    add_error(report, reason, [f"/gpu_inventory/devices/{index}"],
              "GPU probe could not establish an unambiguous usable observation.")


def _link_shared(report, device, index, evidence):
    """Link a unified-memory GPU to the environment RAM pool, never across a VM/WSL/container boundary."""
    pool = next((p for p in report["memory"]["pools"] if p["id"] == "environment-ram"), None)
    context = report["system"]["execution_context"]["value"]
    if pool is None or context in {"wsl", "container", "vm"}:
        _unavailable(report, device, index, evidence, "virtualization_boundary")
        return
    pool["kind"] = "shared_system"
    if evidence not in pool["evidence_ids"]:
        pool["evidence_ids"].append(evidence)
    if pool["id"] not in device["memory_pool_ids"]:
        device["memory_pool_ids"].append(pool["id"])
    if pool["id"] not in report["cpu"]["memory_pool_ids"]:
        report["cpu"]["memory_pool_ids"].append(pool["id"])


def _native_rows(run, script, timeout):
    text, reason = run_probe(run, sys.executable, ["-I", "-c", script], timeout)
    data = None
    if reason is None:
        try:
            data = parse_json(text)
        except (ValueError, TypeError, RecursionError):
            reason = "parse_error"
    if reason is None:
        if not isinstance(data, dict):
            reason = "parse_error"
        elif "reason" in data:
            reason = data["reason"] if isinstance(data["reason"], str) and data["reason"] in _REASONS else "parse_error"
        elif not isinstance(data.get("devices"), list) or len(data["devices"]) > 128:
            reason = "parse_error"
    return (data["devices"] if reason is None else []), reason


def enrich_gpu(report, *, run, timeout):
    """Enrich existing devices in place, without asserting exhaustive discovery."""
    devices = report["gpu_inventory"]["devices"]
    os_name = report["system"]["os"]["value"]
    for vendor, script in _SCRIPTS.items():
        relevant = [(i, d) for i, d in enumerate(devices) if d["vendor"]["value"] == vendor]
        if not relevant or os_name not in ({"macos"} if vendor == "apple" else {"linux", "windows"}):
            continue
        source = vendor
        if vendor == "nvidia":
            rows, reason = query_nvidia_smi(run, timeout)
            if reason != "command_unavailable":
                source, rows = "nvidia-smi", rows or []
        if source == vendor:
            rows, reason = _native_rows(run, script, timeout)
        evidence = add_evidence(report, "gpu-probe-" + source, _SOURCES[source], "device")
        report["gpu_inventory"]["evidence_ids"].append(evidence)
        # An unnamed/inaccessible handle could be another copy of any name.
        # Do not claim uniqueness by dropping that handle before matching.
        if reason is None and any(not isinstance(r, dict) or safe_text(r.get("name")) is None
                                  or r.get("vendor") not in ("apple", "amd", "nvidia", "other") for r in rows):
            reason = "not_collected"
        counts = Counter(d["model"]["value"] for _, d in relevant)
        capabilities = None
        for index, device in relevant:
            name = device["model"]["value"]
            matches = [r for r in rows if isinstance(r, dict) and r.get("vendor") == vendor
                       and safe_text(r.get("name")) == name] if reason is None else []
            if reason or name is None or counts[name] != 1 or len(matches) != 1:
                _unavailable(report, device, index, evidence, reason or "not_collected")
                continue
            row = matches[0]
            device["device_kind"] = unknown("not_collected", evidence)
            device["addressable_memory_limit_bytes"] = unknown("not_measured", evidence)
            driver = safe_text(row.get("driver"))
            if driver and re.fullmatch(r"\d+(?:\.\d+)+(?:[-+ ][A-Za-z0-9._-]+)?", driver):
                device["driver_version"] = observed(driver, evidence)
            elif device["driver_version"]["status"] == "unknown":
                device["driver_version"] = unknown(
                    "parse_error" if row.get("driver") is not None else _reason(row, "driver"), evidence)
            if vendor == "apple":
                if type(row.get("unified")) is not bool:
                    _unavailable(report, device, index, evidence,
                                 "parse_error" if row.get("unified") is not None else _reason(row, "unified"))
                elif row["unified"]:
                    _link_shared(report, device, index, evidence)
                continue
            if source == "nvidia-smi" and row["memory_unsupported"]:
                if row["addressing"] == "ATS":
                    # No framebuffer; the GPU addresses system RAM (GB10-class).
                    _link_shared(report, device, index, evidence)
                else:
                    _unavailable(report, device, index, evidence, "not_measured")
                continue
            total = _bytes_fact(row, "total", evidence)
            available = _bytes_fact(row, "free", evidence) if vendor == "nvidia" else unknown("not_measured", evidence)
            if total["value"] is not None and available["value"] is not None and available["value"] > total["value"]:
                available = unknown("parse_error", evidence)
            if total["value"] is None and available["value"] is None:
                _unavailable(report, device, index, evidence, total["reason"])
                continue
            dedicated = source == "nvidia-smi" and row["addressing"] != "ATS"
            pool_id = device["id"] + ("-vram" if dedicated else "-api-memory")
            report["memory"]["pools"].append(dict(
                id=pool_id, kind="dedicated_vram" if dedicated else "unknown", scope="device",
                total_bytes=total, available_bytes=available, evidence_ids=[evidence],
            ))
            device["memory_pool_ids"].append(pool_id)
            if dedicated and os_name == "linux" and total["value"] and available["value"] is not None:
                if capabilities is None:
                    capabilities = _nvidia_capabilities(run, timeout)
                if name in capabilities:
                    detail = add_evidence(report, "gpu-probe-nvidia-sm-" + device["id"],
                                          "nvidia-smi compute_cap; matched unique GPU model", "device")
                    device["architecture"] = observed("sm_" + capabilities[name].replace(".", ""), detail)
            technology = row.get("vram_type")
            technology = _VRAM_TYPES.get(technology) if type(technology) is int else None
            if vendor == "amd" and technology:
                # Schema 0.1.0 has no memory-technology field; retain its provenance
                # without treating DDR/HBM/GDDR as evidence of dedicated memory.
                detail = add_evidence(report, "gpu-probe-amd-" + device["id"],
                                      "AMD SMI amdsmi_get_gpu_vram_info vram_type=" + technology, "device")
                report["memory"]["pools"][-1]["evidence_ids"].append(detail)
            for key, fact in (("total_bytes", total), ("available_bytes", available)):
                if fact["reason"] == "parse_error":
                    add_error(report, "parse_error", [f"/memory/pools/{len(report['memory']['pools']) - 1}/{key}"],
                              "GPU memory measurement has an invalid type or range.")
