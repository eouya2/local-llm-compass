"""CPU run requests: explicit local developer smoke runs or agent-checked server job leases.

A request never carries consent itself. A development request is authorized by
a reviewed digest; a job request is built by the agent only after its own
checks of a server lease (see job_worker), never from HW-03 previews.
"""

import platform
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from .planning_validation import (
    CONTRACTS, PlanError, StrictValidator, canonical_digest, load_json,
)

ADAPTER = "llama-completion-cpu-b12110"
SOURCE_REVISION = "cd959bae99ff4bed22bef2604f45241c09bbb8c8"
# Absolute per-artifact ceiling, independent of this machine's disk and memory
# (acquisition checks free space; recommendation checks memory). 48 GiB admits
# single-file CPU GGUF models up to a 70B Q4_K_M (~40 GiB) while the runner's
# staging read budget (2x model + 10x runtime archive, runner_artifacts._budget)
# stays under its fixed 128 GiB limit for runtime archives below 3 GiB.
MAX_ARTIFACT_BYTES = 48 * 1024 ** 3
DEVELOPMENT_REQUEST = "development-cpu-run-v1"
JOB_REQUEST = "agent-job-cpu-run-v1"
# request schema_version -> (scope, execution manifest schema_version, authorization)
REQUEST_KINDS = {
    DEVELOPMENT_REQUEST: ("local_development_only", "development-cpu-execution-v1",
                          "explicit_local_development_digest"),
    JOB_REQUEST: ("server_job_lease", "agent-job-cpu-execution-v1", "agent_checked_server_lease"),
}


def _object(properties):
    return {"type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}


def request_schema():
    """Reuse the packaged HW-03 artifact definitions instead of copying them."""
    definitions = load_json(CONTRACTS / "request.json")["$defs"]
    schema = _object({
        "schema_version": {"enum": list(REQUEST_KINDS)},
        "scope": {"enum": [kind[0] for kind in REQUEST_KINDS.values()]},
        "adapter": {"const": ADAPTER},
        "runtime_artifact": {"allOf": [
            {"$ref": "#/$defs/artifact"},
            {"properties": {"role": {"const": "runtime"}, "kind": {"const": "package"},
                            "name": {"const": "llama.cpp"}, "version": {"const": "b12110"},
                            "format": {"const": "archive"}, "gated": {"const": False},
                            "access_conditions": {"type": "null"},
                            "requires": {"maxItems": 0}}}]},
        "model_artifact": {"allOf": [
            {"$ref": "#/$defs/artifact"},
            {"properties": {"role": {"const": "model"}, "kind": {"const": "model"},
                            "format": {"const": "file"}, "gated": {"const": False},
                            "access_conditions": {"type": "null"},
                            "version": {"pattern": "^[a-f0-9]{40}([a-f0-9]{24})?$"},
                            "requires": {"maxItems": 0}}}]},
        "runtime_environment": {"allOf": [
            {"$ref": "#/$defs/prebuilt_archive"},
            {"properties": {"prebuilt": {"const": True}}}]},
        "model_layout": {"allOf": [
            {"$ref": "#/$defs/model_layout"},
            {"properties": {"kind": {"const": "single_file"}, "complete": {"const": True},
                            "files": {"minItems": 1, "maxItems": 1},
                            "weight_map": {"type": "null"}}}]},
        "build": _object({
            "source_revision": {"const": SOURCE_REVISION},
            "options": {"anyOf": [{"type": "null"}, {"type": "array", "maxItems": 64,
                        "items": {"type": "string", "minLength": 1, "maxLength": 256}}]},
            "provenance_url": {"type": "string", "maxLength": 4096},
        }),
        "parameters": _object({
            "prompt": {"type": "string", "minLength": 1, "maxLength": 4096},
            "max_tokens": {"type": "integer", "minimum": 1, "maximum": 1024},
            "context_tokens": {"type": "integer", "minimum": 256, "maximum": 32768,
                               "multipleOf": 256},
            "threads": {"type": "integer", "minimum": 1, "maximum": 256},
            "seed": {"type": "integer", "minimum": 0, "maximum": 2 ** 32 - 2},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600},
            "log_limit_bytes": {"type": "integer", "minimum": 1024, "maximum": 64 * 1024 ** 2},
        }),
    })
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$defs"] = definitions
    return schema


def validate_request(spec):
    """Return a digest binding every parameter, byte pin and provenance claim."""
    digest = canonical_digest(spec)
    error = next(StrictValidator(request_schema(), format_checker=FormatChecker())
                 .iter_errors(spec), None)
    if error is not None or REQUEST_KINDS[spec["schema_version"]][0] != spec["scope"]:
        raise PlanError("invalid_runner_request")
    runtime, model = spec["runtime_artifact"], spec["model_artifact"]
    if runtime["id"] == model["id"]:
        raise PlanError("duplicate_artifact_id")
    if (runtime["os"], runtime["architecture"]) != (model["os"], model["architecture"]):
        raise PlanError("artifact_platform_mismatch")
    for artifact in (runtime, model):
        if not 0 < artifact["installed_bytes"] <= MAX_ARTIFACT_BYTES:
            raise PlanError("artifact_size_limit")
        if artifact["download_bytes"] > MAX_ARTIFACT_BYTES:
            raise PlanError("artifact_size_limit")
    for source in (runtime["source"], model["source"], spec["build"]["provenance_url"]):
        try:
            url = urlsplit(source)
            valid = (url.scheme == "https" and url.hostname and not url.username
                     and not url.password and not url.query and not url.fragment
                     and not any(ord(c) < 32 or ord(c) == 127 for c in source))
        except ValueError:
            valid = False
        if not valid:
            raise PlanError("invalid_provenance_url")
    entry = spec["runtime_environment"]["entrypoint"]
    path = PurePosixPath(entry)
    if (path.is_absolute() or "\\" in entry or ":" in entry
            or any(part in ("", ".", "..") for part in entry.split("/"))
            or path.name not in {"llama-completion", "llama-completion.exe"}):
        raise PlanError("invalid_runner_entrypoint")
    if "\x00" in spec["parameters"]["prompt"]:
        raise PlanError("invalid_prompt")
    if spec["parameters"]["max_tokens"] >= spec["parameters"]["context_tokens"]:
        raise PlanError("generation_exceeds_context")
    return digest


def native_platform():
    os_name = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    architecture = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64",
                    "x86_64": "x86_64"}.get(platform.machine().lower())
    if os_name is None or architecture is None:
        raise PlanError("unsupported_process_platform")
    return os_name, architecture


def check_native_target(spec):
    target = native_platform()
    if target[0] not in {"macos", "linux"}:
        raise PlanError("unsupported_process_platform")
    runtime = spec["runtime_artifact"]
    if target != (runtime["os"], runtime["architecture"]):
        raise PlanError("runner_host_mismatch")
    return target
