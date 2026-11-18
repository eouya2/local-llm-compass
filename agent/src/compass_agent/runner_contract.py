"""Run requests: explicit local developer smoke runs or agent-checked server job leases.

A request never carries consent itself. A development request is authorized by
a reviewed digest; a job request is built by the agent only after its own
checks of a server lease (see job_worker), never from HW-03 previews.

CPU requests (``*-cpu-run-v1``) keep their original shape and digests. GPU
requests (``*-gpu-run-v1``) add the profile's ``accelerator`` and the
``runtime_extras`` archives (e.g. CUDA runtime libraries) that are extracted
into the same runtime directory as the main runtime archive.
"""

import platform
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from jsonschema import FormatChecker

from .planning_validation import (
    CONTRACTS, PlanError, StrictValidator, canonical_digest, load_json,
)

ADAPTER = "llama-completion-cpu-b12110"
GPU_ADAPTER = "llama-completion-gpu-b12110"
# A request with ``speculative`` runs llama-server from the same archive (target + draft model).
SERVER_ADAPTER = "llama-server-cpu-b12110"
GPU_SERVER_ADAPTER = "llama-server-gpu-b12110"
COMPLETION, SERVER = "llama-completion", "llama-server"
MIN_DRAFT_TOKENS, MAX_DRAFT_TOKENS = 1, 8
# A chat request (``session``) keeps llama-server running for one conversation (chat_session).
MIN_IDLE_SECONDS, MAX_IDLE_SECONDS = 60, 3600
MAX_SESSION_SECONDS = 24 * 3600
SOURCE_REVISION = "cd959bae99ff4bed22bef2604f45241c09bbb8c8"
# Absolute per-artifact ceiling, independent of this machine's disk and memory
# (acquisition checks free space; recommendation checks memory). 48 GiB admits
# single-file CPU GGUF models up to a 70B Q4_K_M (~40 GiB) while the runner's
# staging read budget (2x model + 10x runtime archive, runner_artifacts._budget)
# stays under its fixed 128 GiB limit for runtime archives below 3 GiB.
MAX_ARTIFACT_BYTES = 48 * 1024 ** 3
DEVELOPMENT_REQUEST = "development-cpu-run-v1"
JOB_REQUEST = "agent-job-cpu-run-v1"
DEVELOPMENT_GPU_REQUEST = "development-gpu-run-v1"
JOB_GPU_REQUEST = "agent-job-gpu-run-v1"
DEVELOPMENT_REQUESTS = frozenset({DEVELOPMENT_REQUEST, DEVELOPMENT_GPU_REQUEST})
GPU_REQUESTS = frozenset({DEVELOPMENT_GPU_REQUEST, JOB_GPU_REQUEST})
# request schema_version -> (scope, execution manifest schema_version, authorization)
REQUEST_KINDS = {
    DEVELOPMENT_REQUEST: ("local_development_only", "development-cpu-execution-v1",
                          "explicit_local_development_digest"),
    JOB_REQUEST: ("server_job_lease", "agent-job-cpu-execution-v1", "agent_checked_server_lease"),
    DEVELOPMENT_GPU_REQUEST: ("local_development_only", "development-gpu-execution-v1",
                              "explicit_local_development_digest"),
    JOB_GPU_REQUEST: ("server_job_lease", "agent-job-gpu-execution-v1", "agent_checked_server_lease"),
}
# accelerator backend -> (llama.cpp device name prefix, the only OS its release build runs on)
GPU_BACKENDS = {"metal": ("MTL", "macos"), "cuda": ("CUDA", "linux"), "vulkan": ("Vulkan", "linux")}
MAX_RUNTIME_EXTRAS = 4


def _object(properties):
    return {"type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}


def accelerator_schema():
    """The runtime-profiles-v2 ``accelerator`` object (non-null form)."""
    return _object({
        "backend": {"enum": list(GPU_BACKENDS)},
        "vendors": {"type": "array", "minItems": 1, "maxItems": 4, "uniqueItems": True,
                    "items": {"enum": ["apple", "nvidia", "amd", "intel"]}},
        "execution_contexts": {"type": "array", "minItems": 1, "maxItems": 4, "uniqueItems": True,
                               "items": {"enum": ["native_host", "wsl", "vm", "container"]}},
        "min_driver_version": {"anyOf": [{"type": "null"},
                                         {"type": "string", "pattern": "^[0-9]{1,6}(\\.[0-9]{1,6}){1,3}$"}]},
        "device": {"type": "string", "pattern": "^(MTL|CUDA|Vulkan)[0-9]{1,2}$"},
    })


def _model_artifact():
    return {"allOf": [
        {"$ref": "#/$defs/artifact"},
        {"properties": {"role": {"const": "model"}, "kind": {"const": "model"},
                        "format": {"const": "file"}, "gated": {"const": False},
                        "access_conditions": {"type": "null"},
                        "version": {"pattern": "^[a-f0-9]{40}([a-f0-9]{24})?$"},
                        "requires": {"maxItems": 0}}}]}


def request_schema(gpu=False):
    """Reuse the packaged HW-03 artifact definitions instead of copying them."""
    definitions = load_json(CONTRACTS / "request.json")["$defs"]
    kinds = [kind for kind in REQUEST_KINDS if (kind in GPU_REQUESTS) == gpu]
    properties = {
        "schema_version": {"enum": kinds},
        "scope": {"enum": sorted({REQUEST_KINDS[kind][0] for kind in kinds})},
        "adapter": {"enum": [GPU_ADAPTER, GPU_SERVER_ADAPTER] if gpu else [ADAPTER, SERVER_ADAPTER]},
        "runtime_artifact": {"allOf": [
            {"$ref": "#/$defs/artifact"},
            {"properties": {"role": {"const": "runtime"}, "kind": {"const": "package"},
                            "name": {"const": "llama.cpp"}, "version": {"const": "b12110"},
                            "format": {"const": "archive"}, "gated": {"const": False},
                            "access_conditions": {"type": "null"},
                            "requires": {"maxItems": 0}}}]},
    }
    if gpu:
        properties["accelerator"] = accelerator_schema()
        properties["runtime_extras"] = {"type": "array", "maxItems": MAX_RUNTIME_EXTRAS, "items": {"allOf": [
            {"$ref": "#/$defs/artifact"},
            {"properties": {"role": {"const": "dependency"}, "kind": {"const": "package"},
                            "name": {"const": "cuda-runtime"}, "version": {"const": "b12110"},
                            "format": {"const": "archive"}, "gated": {"const": False},
                            "access_conditions": {"type": "null"},
                            "requires": {"maxItems": 0}}}]}}
    properties.update({
        "model_artifact": _model_artifact(),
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
    schema = _object(properties)
    # Optional: speculative decoding with a pinned GGUF draft model (absent = none; llama-server).
    schema["properties"]["speculative"] = _object({
        "draft": {"allOf": [_model_artifact(), {"properties": {"id": {"const": "draft-model"}}}]},
        "num_draft_tokens": {"type": "integer", "minimum": MIN_DRAFT_TOKENS, "maximum": MAX_DRAFT_TOKENS},
    })
    # Optional: a chat session (absent = one generation); always llama-server.
    schema["properties"]["session"] = session_schema()
    schema["properties"]["generation_defaults"] = generation_defaults_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$defs"] = definitions
    return schema


def generation_defaults_schema():
    """Source-linked published sampling values (optional on job requests)."""
    return {"type": "object", "additionalProperties": False, "required": ["temperature", "top_p", "source"],
            "properties": {
                "temperature": {"type": "number", "minimum": 0},
                "top_p": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
                "top_k": {"type": "integer", "minimum": 0},
                "min_p": {"type": "number", "minimum": 0, "maximum": 1},
                "repetition_penalty": {"type": "number", "exclusiveMinimum": 0},
                "presence_penalty": {"type": "number", "minimum": -2, "maximum": 2},
                "max_new_tokens_hint": {"type": "integer", "minimum": 1, "maximum": 32768},
                "source": {"type": "string", "pattern": r"^https://[^\s]+$"},
            }}


def session_schema():
    """``session`` of a chat request: idle end and hard session cap; ``timeout_seconds`` bounds each reply."""
    return _object({
        "mode": {"const": "chat"},
        "idle_timeout_seconds": {"type": "integer", "minimum": MIN_IDLE_SECONDS, "maximum": MAX_IDLE_SECONDS},
        "max_session_seconds": {"type": "integer", "minimum": MIN_IDLE_SECONDS, "maximum": MAX_SESSION_SECONDS},
    })


def is_gpu_request(spec):
    return isinstance(spec, dict) and spec.get("schema_version") in GPU_REQUESTS


def is_chat_request(spec):
    """A chat request keeps its runtime serving one conversation (chat_session), never one generation."""
    return isinstance(spec, dict) and "session" in spec


def is_server_request(spec):
    """A request with a draft model or a chat session runs llama-server instead of llama-completion."""
    return isinstance(spec, dict) and ("speculative" in spec or "session" in spec)


def runtime_archives(spec):
    """The main runtime archive followed by every extra archive extracted beside it."""
    return [spec["runtime_artifact"], *spec.get("runtime_extras", ())]


def model_artifacts(spec):
    """The target model artifact, then the speculative draft model artifact if any."""
    return [spec["model_artifact"], *([spec["speculative"]["draft"]] if "speculative" in spec else [])]


def validate_request(spec):
    """Return a digest binding every parameter, byte pin and provenance claim.

    MLX job requests (``agent-job-mlx-run-v1``) are validated by mlx_contract.
    """
    if isinstance(spec, dict) and spec.get("schema_version") in (
            "agent-job-cuda-training-run-v1", "local-cuda-training-measurement-run-v1"):
        from .cuda_training_contract import validate_cuda_training_request

        return validate_cuda_training_request(spec)
    if isinstance(spec, dict) and spec.get("schema_version") == "agent-job-mlx-run-v1":
        from .mlx_contract import validate_mlx_request

        return validate_mlx_request(spec)
    digest = canonical_digest(spec)
    gpu = is_gpu_request(spec)
    error = next(StrictValidator(request_schema(gpu), format_checker=FormatChecker())
                 .iter_errors(spec), None)
    if error is not None or REQUEST_KINDS[spec["schema_version"]][0] != spec["scope"]:
        raise PlanError("invalid_runner_request")
    archives, models = runtime_archives(spec), model_artifacts(spec)
    model = models[0]
    if len({artifact["id"] for artifact in (*archives, *models)}) != len(archives) + len(models):
        raise PlanError("duplicate_artifact_id")
    if any((item["os"], item["architecture"]) != (model["os"], model["architecture"])
           for item in (*archives, *models)):
        raise PlanError("artifact_platform_mismatch")
    server = is_server_request(spec)
    if spec["adapter"] != ((GPU_SERVER_ADAPTER if gpu else SERVER_ADAPTER) if server
                           else (GPU_ADAPTER if gpu else ADAPTER)):
        raise PlanError("invalid_runner_request")
    if gpu:
        prefix, os_name = GPU_BACKENDS[spec["accelerator"]["backend"]]
        if not spec["accelerator"]["device"].startswith(prefix) or model["os"] != os_name:
            raise PlanError("invalid_runner_accelerator")
    for artifact in (*archives, *models):
        if not 0 < artifact["installed_bytes"] <= MAX_ARTIFACT_BYTES:
            raise PlanError("artifact_size_limit")
        if artifact["download_bytes"] > MAX_ARTIFACT_BYTES:
            raise PlanError("artifact_size_limit")
    for source in (*(item["source"] for item in archives), *(item["source"] for item in models),
                   spec["build"]["provenance_url"]):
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
    program = SERVER if server else COMPLETION
    if (path.is_absolute() or "\\" in entry or ":" in entry
            or any(part in ("", ".", "..") for part in entry.split("/"))
            or path.name not in {program, program + ".exe"}):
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
