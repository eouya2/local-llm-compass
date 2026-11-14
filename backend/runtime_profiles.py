"""Fixed HW-04 runtime profile table (v2): one CPU profile per platform plus GPU and MLX profiles.

A profile applies only to exact observed HW-01 values; nothing is inferred from model names.
"""
import copy
import json
import re

from jsonschema import Draft202012Validator, FormatChecker

from contract import ROOT
import models as m

VENDOR = ROOT / "vendor/runtime-profiles"
# MLX first on Apple Silicon (measured faster than llama.cpp Metal on the same models), then the
# vendor-native llama.cpp GPU backends; the CPU profile is always last.
BACKEND_ORDER = ("mlx", "metal", "cuda", "vulkan", "cpu")
DRIVER = re.compile(r"[0-9]+(\.[0-9]+)*")


def engine(runtime):
    """(Configuration.backend, catalog model format) a Lease.runtime executes: MLX runs MLX snapshots,
    every llama.cpp build runs GGUF files. No other pairing is recommended, planned or leased."""
    return ("mlx", "mlx") if runtime["backend"] == "mlx" else ("llama.cpp", "gguf")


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
        # Exactly one CPU profile per platform; GPU profiles unique per backend and driver floor.
        key = platform + ((backend,) if backend == "cpu" else (backend, accelerator["min_driver_version"]))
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


def select_runtimes(report):
    """Applicable runtimes for one stored HW-01 report, GPU first then the platform's CPU profile.

    Each entry is {"runtime": Lease.runtime, "device_id": GPU device id or "cpu"}. A GPU profile
    binds the first inventory device it applies to; per backend only the profile with the highest
    applicable min_driver_version is kept (CUDA 13 over CUDA 12). Empty when the platform is unknown.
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
        if PLATFORMS[runtime["profile_id"]] != (os_name, architecture):
            continue
        accelerator = runtime["accelerator"]
        if accelerator is None:
            chosen["cpu"] = {"runtime": runtime, "device_id": "cpu"}
            continue
        device = next((item for item in devices if isinstance(item, dict)
                       and applies(accelerator, item, os_name, context)), None)
        if device is None:
            continue
        current = chosen.get(accelerator["backend"])
        if current is None or driver_at_least(accelerator["min_driver_version"] or "0",
                                              current["runtime"]["accelerator"]["min_driver_version"] or "0"):
            chosen[accelerator["backend"]] = {"runtime": runtime, "device_id": device["id"]}
    return [copy.deepcopy(chosen[backend]) for backend in BACKEND_ORDER if backend in chosen]
