"""Scoped installation observations, never runtime execution capability claims."""
from __future__ import annotations

import json
import re
import sys

from .normalize import observed, safe_text, unknown
from .probe import add_error, add_evidence, parse_json, run_probe


# No framework is imported. Isolated Python excludes PYTHONPATH and user site;
# metadata lookup (including filesystem access) shares the process deadline.
_METADATA_SCRIPT = """import importlib.metadata as metadata, json, sys
result = {}
for name in json.loads(sys.argv[1]):
    try:
        result[name] = {'installed': True, 'version': metadata.version(name)}
    except metadata.PackageNotFoundError:
        result[name] = {'installed': False}
    except PermissionError:
        result[name] = {'error': 'permission_denied'}
    except Exception:
        result[name] = {'error': 'not_collected'}
print(json.dumps(result))
"""
_VERSION = re.compile(
    r"[0-9]{1,8}(?:\.[0-9]{1,8}){0,3}"
    r"(?:(?:a|b|rc|\.dev|\.post)[0-9]{1,8})?"
    r"(?:\+(?:cpu|cu[0-9]{2,3}|rocm[0-9]{1,2}(?:\.[0-9]{1,2}){0,2}))?"
)


def _version(value):
    value = safe_text(value)
    return value if value and _VERSION.fullmatch(value) else None


def _entry(identifier, name, backend):
    return dict(
        id=identifier, name=name, backend=backend, device_ids=[],
        installed=unknown("not_collected"), version=unknown("not_collected"),
        execution={key: dict(
            status="NOT_TESTED", tested_at=None, evidence_ref=None,
            evidence_id=None, model_revision=None, configuration_id=None,
            reason="Installation inventory only; execution was not tested.",
        ) for key in ("device_access", "inference", "lora", "qlora")},
    )


def _failure(report, entry, reason, evidence_id):
    entry["installed"] = unknown(reason, evidence_id)
    entry["version"] = unknown(reason, evidence_id)
    index = len(report["runtimes"]) - 1
    add_error(report, reason, [f"/runtimes/{index}/installed", f"/runtimes/{index}/version"],
              "Scoped runtime inventory probe did not yield a usable observation.")


def enrich_runtimes(report, *, run, timeout):
    """Append isolated current-Python and relevant PATH observations in place.

    Python absence means absent only from this isolated interpreter's metadata search.
    A missing PATH command is unknown, never system-wide installation absence.
    Generic MLX, PyTorch and llama.cpp packages do not identify a build backend.
    """
    os_name = report["system"]["os"]["value"]
    vendors = {device["vendor"]["value"] for device in report["gpu_inventory"]["devices"]}
    packages = [("llama-cpp-python", "other"), ("torch", "other")]
    commands = [("llama-cli", "llama.cpp CLI (build backend unidentified)", "other",
                 ["--version"], r"(?m)^\s*(?:llama-cli )?version:\s*(\d{1,8}(?:\.\d{1,4}){0,3})(?=\s|$)")]
    if os_name == "macos":
        packages.extend([("mlx", "other"), ("mlx-lm", "other"), ("mlx-metal", "metal")])
    if os_name in {"linux", "windows"} and "nvidia" in vendors:
        packages.extend((f"nvidia-cuda-runtime-cu{major}", "cuda") for major in (11, 12, 13))
        commands.append(("nvcc", "CUDA toolkit compiler (not a runtime installation check)", "cuda",
                         ["--version"], r"(?m)^Cuda compilation tools, release [^\r\n,]+, V(\d+(?:\.\d+){1,3})\s*$"))
    if os_name in {"linux", "windows"} and "amd" in vendors:
        commands.append(("hipconfig", "HIP toolkit", "rocm", ["--version"],
                         r"^\s*(\d+(?:\.\d+){1,3})(?:-[A-Za-z0-9.-]+)?\s*$"))
    if os_name in {"linux", "windows"} and vendors & {"nvidia", "amd", "intel"}:
        commands.append(("vulkaninfo", "Vulkan instance API", "vulkan", ["--summary"],
                         r"(?m)^Vulkan Instance Version:\s*(\d+(?:\.\d+){1,3})\s*$"))
    if os_name == "windows":
        packages.append(("torch-directml", "directml"))

    text, reason = run_probe(run, sys.executable,
                             ["-I", "-c", _METADATA_SCRIPT, json.dumps([name for name, _ in packages])], timeout)
    metadata = {}
    if reason is None:
        try:
            metadata = parse_json(text)
            if not isinstance(metadata, dict):
                raise ValueError("Expected metadata mapping")
        except (ValueError, TypeError, RecursionError):
            reason = "parse_error"
            metadata = {}
    evidence_id = add_evidence(
        report, "runtime-python-metadata",
        "Isolated current Python interpreter: importlib.metadata distribution search; "
        "excludes PYTHONPATH and user site; not other virtual environments or system-wide inventory; no framework imports.",
    )
    for name, backend in packages:
        entry = _entry("runtime-python-" + name, name + " (isolated current Python environment)", backend)
        report["runtimes"].append(entry)
        item = metadata.get(name)
        if reason:
            _failure(report, entry, reason, evidence_id)
        elif not isinstance(item, dict):
            _failure(report, entry, "parse_error", evidence_id)
        elif item.get("error") in ("permission_denied", "not_collected"):
            _failure(report, entry, item["error"], evidence_id)
        elif item.get("installed") is False:
            entry["installed"] = observed(False, evidence_id)
            entry["version"] = unknown("not_collected", evidence_id)
        elif item.get("installed") is True:
            entry["installed"] = observed(True, evidence_id)
            version = _version(item.get("version"))
            entry["version"] = observed(version, evidence_id) if version else unknown("parse_error", evidence_id)
            if version is None:
                add_error(report, "parse_error", [f"/runtimes/{len(report['runtimes']) - 1}/version"],
                          "Distribution version did not match the public version grammar.")
        else:
            _failure(report, entry, "parse_error", evidence_id)

    for executable, name, backend, arguments, pattern in commands:
        entry = _entry("runtime-command-" + executable, name, backend)
        report["runtimes"].append(entry)
        evidence_id = add_evidence(
            report, "runtime-command-" + executable,
            f"Execution environment PATH command: {executable} {' '.join(arguments)}; "
            "version observation only, not a device binding or inference test.",
        )
        # llama.cpp sends build info to stderr; other tools' warnings are not versions.
        text, reason = run_probe(run, executable, arguments, timeout,
                                 include_stderr=executable == "llama-cli")
        if reason:
            _failure(report, entry, reason, evidence_id)
            continue
        match = re.search(pattern, text)
        version = _version(match.group(1)) if match else None
        if version is None:
            _failure(report, entry, "parse_error", evidence_id)
            continue
        entry["installed"] = observed(True, evidence_id)
        entry["version"] = observed(version, evidence_id)
