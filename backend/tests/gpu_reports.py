"""Test-only HW-01 observations for GPU hosts, derived from the synthetic capability fixture.

Each report passes the pinned HW-01 schema and semantics; values are synthetic test inputs,
never measurements of a real machine.
"""
import copy
from datetime import datetime, timezone
import json
from uuid import uuid4

from contract import ROOT

GIB = 2**30
BASE = json.loads((ROOT / "tests/fixtures/synthetic-capability.json").read_text(encoding="utf-8"))["report"]


def observed(value, evidence):
    return {"value": value, "status": "observed", "evidence_id": evidence, "confidence": "high", "reason": None}


def unknown(evidence, reason="not_collected"):
    return {"value": None, "status": "unknown", "evidence_id": evidence, "confidence": "unknown", "reason": reason}


def probe(identifier, scope, at):
    return {"id": identifier, "kind": "local_probe", "source": "test-only synthetic " + identifier,
            "recorded_at": at, "observed_at": at, "scope": scope, "reference_url": None}


def pool(identifier, kind, scope, total, available, evidence):
    return {"id": identifier, "kind": kind, "scope": scope, "total_bytes": observed(total, evidence),
            "available_bytes": observed(available, evidence) if available is not None else unknown(evidence),
            "evidence_ids": [evidence]}


def gpu(vendor, model, driver, pools, *, limit=None):
    return {"id": "gpu-0", "model": observed(model, "gpu-probe"), "vendor": observed(vendor, "gpu-probe"),
            "device_kind": unknown("gpu-probe"), "architecture": unknown("gpu-probe"),
            "driver_version": observed(driver, "gpu-probe") if driver is not None else unknown("gpu-probe"),
            "memory_pool_ids": pools,
            "addressable_memory_limit_bytes": observed(limit, "gpu-probe") if limit is not None
            else unknown("gpu-probe", "not_measured")}


def build(*, os_name, architecture, context, cpu_model, ram, ram_kind="system_ram", devices=(), extra_pools=()):
    """ram: (total, available) of the execution-environment RAM pool."""
    at = datetime.now(timezone.utc).isoformat()
    report = copy.deepcopy(BASE)
    report.update(report_id="r_" + uuid4().hex, created_at=at)
    for item in report["evidence"]:
        item.update(recorded_at=at, observed_at=at)
    report["evidence"] += [probe("gpu-probe", "execution_environment", at), probe("vram-probe", "device", at)]
    system = report["system"]
    system["os"]["value"], system["architecture"]["value"] = os_name, architecture
    system["execution_context"] = (observed(context, "fastfetch-kernel") if context is not None
                                   else unknown(None, "virtualization_boundary"))
    report["cpu"]["model"]["value"] = cpu_model
    total, available = ram
    report["memory"]["pools"] = [pool("environment-ram", ram_kind, "execution_environment", total, available,
                                      "fastfetch-memory"), *extra_pools]
    report["gpu_inventory"] = {"status": "partial", "evidence_ids": ["gpu-probe"], "devices": list(devices)}
    return report


def apple(available=64 * GIB):
    return build(os_name="macos", architecture="aarch64", context=None, cpu_model="Apple M5 Max",
                 ram=(128 * GIB, available), ram_kind="shared_system",
                 devices=[gpu("apple", "Apple M5 Max", "com.apple.AGXG17X 362.5.1", ["environment-ram"])])


def nvidia_dgpu(driver, *, context="native_host", vram_available=22 * GIB, with_pool=True, limit=None):
    vram = pool("gpu-0-vram", "dedicated_vram", "device", 24 * GIB, vram_available, "vram-probe")
    return build(os_name="linux", architecture="x86_64", context=context, cpu_model="AMD Ryzen 9 7950X",
                 ram=(64 * GIB, 32 * GIB), extra_pools=[vram] if with_pool else [],
                 devices=[gpu("nvidia", "NVIDIA GeForce RTX 4090", driver, ["gpu-0-vram"] if with_pool else [],
                              limit=limit)])


def gb10(driver="580.95.05", model="NVIDIA GB10"):
    return build(os_name="linux", architecture="aarch64", context="native_host",
                 cpu_model="Cortex-X925*10 + Cortex-A725*10", ram=(128 * GIB, 120 * GIB), ram_kind="shared_system",
                 devices=[gpu("nvidia", model, driver, ["environment-ram"])])


def amd_igpu_wsl():
    return build(os_name="linux", architecture="x86_64", context="wsl", cpu_model="AMD Ryzen 7 8745HS",
                 ram=(13 * GIB, 9 * GIB),
                 devices=[gpu("amd", "AMD Radeon 780M Graphics", "32.0.23017.1001", [])])
