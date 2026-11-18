"""Fixed HW-04 runtime profile table (v2): one CPU profile per platform plus GPU and MLX profiles.

A profile applies only to exact observed HW-01 values; nothing is inferred from model names.
"""
import copy
import json
import re
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker

from contract import ROOT
import models as m

VENDOR = ROOT / "vendor/runtime-profiles"
# MLX first on Apple Silicon (measured faster than llama.cpp Metal on the same models), then the
# vendor-native llama.cpp GPU backends; the CPU profile is always last.
BACKEND_ORDER = ("mlx", "metal", "cuda", "vulkan", "cpu")
DRIVER = re.compile(r"[0-9]+(\.[0-9]+)*")


def engine(runtime):
    """Configuration backend and actual model format, keyed by runtime family, never accelerator."""
    return {"mlx-lm": ("mlx", "mlx"), "llama.cpp": ("llama.cpp", "gguf"),
            "pytorch": ("pytorch", "safetensors-snapshot")}[runtime["name"]]


def lease_runtime(profile):
    """The D5 Lease.runtime object, copied from one profile without defaults or guesses."""
    runtime, artifact = profile["runtime"], profile["artifact"]
    return m.LeaseRuntime.model_validate({
        "profile_id": profile["id"], "name": runtime["name"], "version": runtime["version"],
        "backend": runtime["backend"], "source": artifact["source"], "checksum": artifact["checksum"],
        "download_bytes": artifact["download_bytes"], "installed_bytes": artifact["installed_bytes"],
        "format": artifact["format"], "entrypoint": profile["entrypoint"],
        "source_revision": runtime["source_revision"], "license": profile["license"]["spdx_id"],
        "accelerator": profile["accelerator"], "extra_artifacts": profile["extra_artifacts"],
    }).model_dump()


def load(table=None):
    """Validate the pinned table; an invalid or ambiguous table stops the import (fail closed)."""
    schema = json.loads((VENDOR / "runtime-profiles.schema.json").read_text(encoding="utf-8"))
    if table is None:
        table = json.loads((VENDOR / "runtime-profiles.json").read_text(encoding="utf-8"))
    if any(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(table)):
        raise ValueError("Runtime profile table does not match its schema")
    profiles, keys = [], set()
    for profile in table["profiles"]:
        platform = (profile["platform"]["os"], profile["platform"]["architecture"])
        backend, accelerator = profile["runtime"]["backend"], profile["accelerator"]
        if (backend == "cpu") != (accelerator is None) or (accelerator and accelerator["backend"] != backend):
            raise ValueError("Runtime profile backend and accelerator disagree")
        # CUDA inference and training are distinct families on the same platform/device.
        key = platform + (backend, profile["runtime"]["name"],
                          None if accelerator is None else accelerator["min_driver_version"])
        if key in keys:
            raise ValueError("Runtime profile table maps one platform to several profiles")
        keys.add(key)
        profiles.append(lease_runtime(profile))
    if {key[:2] for key in keys} != {key[:2] for key in keys if key[2] == "cpu"}:
        raise ValueError("Every platform needs exactly one CPU runtime profile")
    return profiles


TABLE = json.loads((VENDOR / "runtime-profiles.json").read_text(encoding="utf-8"))
PROFILES = load(TABLE)
PLATFORMS = {profile["id"]: (profile["platform"]["os"], profile["platform"]["architecture"])
             for profile in TABLE["profiles"]}
DESCRIPTIONS = {profile["id"]: profile["description"] for profile in TABLE["profiles"]}


def observed(field):
    if not isinstance(field, dict) or field.get("status") != "observed":
        return None
    value = field.get("value")
    return value if isinstance(value, str) else None


def driver_at_least(value, minimum):
    """Dot-separated integer comparison; a non-numeric observed driver never satisfies a minimum."""
    if minimum is None:
        return True
    if value is None or not DRIVER.fullmatch(value):
        return False
    have, need = [int(part) for part in value.split(".")], [int(part) for part in minimum.split(".")]
    width = max(len(have), len(need))
    return have + [0] * (width - len(have)) >= need + [0] * (width - len(need))


def applies(accelerator, device, os_name, context):
    vendor = observed(device.get("vendor"))
    if vendor not in accelerator["vendors"]:
        return False
    # An unobserved context counts as native_host only for Apple GPUs on macOS (no WSL/VM there).
    if context is None and os_name == "macos" and vendor == "apple":
        context = "native_host"
    return (context in accelerator["execution_contexts"]
            and driver_at_least(observed(device.get("driver_version")), accelerator["min_driver_version"]))


def select_runtimes(report, workload="inference"):
    """Fixed runtimes for this workload, GPU first. CUDA families never overwrite each other.

    Highest applicable driver floor wins within (runtime name, backend). PyTorch is training-only;
    llama.cpp is inference-only. MLX supports both. Unknown platform/context/driver fails closed.
    """
    try:
        system = report["system"]
        os_name, architecture = observed(system["os"]), observed(system["architecture"])
    except (KeyError, TypeError):
        return []
    if os_name is None or architecture is None:
        return []
    context = observed(system.get("execution_context"))
    inventory = report.get("gpu_inventory")
    devices = inventory.get("devices", []) if isinstance(inventory, dict) else []
    chosen = {}
    for runtime in PROFILES:
        if (runtime["name"] == "pytorch" and workload == "inference"
                or runtime["name"] == "llama.cpp" and workload != "inference"):
            continue
        if PLATFORMS[runtime["profile_id"]] != (os_name, architecture):
            continue
        if runtime["name"] == "mlx-lm" and not mlx_os_applies(runtime, observed(system.get("os_version"))):
            continue
        accelerator = runtime["accelerator"]
        if accelerator is None:
            chosen[(runtime["name"], "cpu")] = {"runtime": runtime, "device_id": "cpu"}
            continue
        device = next((item for item in devices if isinstance(item, dict)
                       and applies(accelerator, item, os_name, context)), None)
        if device is None:
            continue
        key = (runtime["name"], accelerator["backend"])
        current = chosen.get(key)
        if current is None or driver_at_least(accelerator["min_driver_version"] or "0",
                                              current["runtime"]["accelerator"]["min_driver_version"] or "0"):
            chosen[key] = {"runtime": runtime, "device_id": device["id"]}
    return [copy.deepcopy(selection) for _, selection in sorted(
        chosen.items(), key=lambda item: (BACKEND_ORDER.index(item[0][1]), item[0][0]))]


def mlx_os_applies(runtime, version):
    """Match the agent's floor: each wheel's oldest Apple tag, then the newest required floor."""
    floor = (11, 0)
    for artifact in runtime["extra_artifacts"]:
        filename = urlsplit(artifact["source"]).path.rsplit("/", 1)[-1]
        if not filename.endswith(".whl"):
            return False
        versions = []
        for tag in filename[:-4].rsplit("-", 1)[-1].split("."):
            match = re.fullmatch(r"macosx_([0-9]{1,2})_([0-9]{1,2})_(arm64|universal2)", tag)
            if match:
                versions.append((int(match[1]), int(match[2])))
            elif tag != "any":
                return False
        if versions:
            floor = max(floor, min(versions))
    return driver_at_least(version, ".".join(map(str, floor)))
