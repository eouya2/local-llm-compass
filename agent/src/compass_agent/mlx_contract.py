"""MLX (mlx-lm) job requests: a standalone CPython, its pinned wheel closure and a pinned model file set.

An ``agent-job-mlx-run-v1`` request is built only by the agent from a checked
server lease (job_worker), like the llama.cpp job requests. Its digest binds the
interpreter archive, every wheel, every model file, the accelerator and all
generation parameters. The model's catalog checksum is the SHA-256 of its
canonical manifest entry (contracts/mlx-model-manifests.schema.json); the agent
recomputes it from the leased file list, so a lease cannot swap one file. The
same rule covers curated models (contracts/mlx-model-manifests.json) and models
the server discovered on Hugging Face: the lease's file list is the manifest.
"""

import hashlib
import json
import re
from urllib.parse import unquote, urlsplit

from jsonschema import FormatChecker

from .connection import ADAPTER_FILES, MAX_ARTIFACT_BYTES as MAX_ADAPTER_FILE_BYTES
from .planning_validation import CONTRACTS, PlanError, StrictValidator, canonical_digest, load_json
from .runner_contract import (
    MAX_ARTIFACT_BYTES, MAX_MODEL_BYTES, MAX_MODEL_FILES, MAX_DRAFT_TOKENS, MIN_DRAFT_TOKENS, session_schema,
)

MLX_ADAPTER = "mlx-lm-generate-0.32.2"
# A chat request (``session``) serves one conversation with mlx-lm's own HTTP server (chat_session).
MLX_SERVER_ADAPTER = "mlx-lm-server-0.32.2"
# A training request runs mlx_lm.lora (LoRA) or the same on a quantized snapshot (QLoRA).
MLX_TRAIN_ADAPTER = "mlx-lm-lora-0.32.2"
MLX_RUNTIME = "mlx-lm"
MLX_VERSION = "0.32.2"
# Commit of the ml-explore/mlx-lm tag v0.32.2 (GitHub ref API, lightweight tag).
MLX_SOURCE_REVISION = "93e6d4a6447b3080861985947f0820e76fcb957d"
JOB_MLX_REQUEST = "agent-job-mlx-run-v1"
# request schema_version -> (scope, execution manifest schema_version, authorization)
MLX_REQUEST_KINDS = {
    JOB_MLX_REQUEST: ("server_job_lease", "agent-job-mlx-execution-v1", "agent_checked_server_lease"),
}
MAX_WHEELS = 64
PYTHON_LICENSE = "PSF-2.0"
# Each wheel declares its own licence in its METADATA; the agent does not restate it.
WHEEL_LICENSE = "LicenseRef-PyPI-wheel-METADATA"
_PYTHON_ARCHIVE = re.compile(
    r"https://github\.com/astral-sh/python-build-standalone/releases/download/[0-9]{8}/"
    r"cpython-(3\.(?:0|[1-9][0-9]?)\.(?:0|[1-9][0-9]{0,2}))\+[0-9]{8}-aarch64-apple-darwin-install_only\.tar\.gz\Z")
_PYPI_WHEEL = re.compile(r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/"
                         r"[A-Za-z0-9._+-]+\.whl\Z")
_HF_REPO = r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*"
_HF_TREE = re.compile(r"https://huggingface\.co/(" + _HF_REPO + r")/tree/([a-f0-9]{40}(?:[a-f0-9]{24})?)\Z")
_HF_GGUF = re.compile(r"https://huggingface\.co/(" + _HF_REPO + r")/resolve/([a-f0-9]{40})/(.{1,256}\.gguf)\Z")
_MODEL_PATH = re.compile(r"(?!.*(^|/)\.{1,2}(/|$))[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*\Z")
_CHECKSUM = re.compile(r"sha256:[a-f0-9]{64}\Z")
_JOB_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_FILE_KEYS = frozenset({"path", "source", "checksum", "size_bytes"})
# Files that define the token vocabulary: a draft model must share them byte for byte.
TOKENIZER_FILES = frozenset({"tokenizer.json", "vocab.json", "merges.txt", "tokenizer.model"})


def check_adapter(adapter):
    """Raise ``invalid_adapter_grant`` unless ``adapter`` is exactly a lease's adapter grant.

    ``{"job_id": <training job>, "files": [{name, checksum, size_bytes}, ...]}`` with the two
    ADAPTER_FILES in that order, each within the server's per-file store limit.
    """
    if (not isinstance(adapter, dict) or adapter.keys() != {"job_id", "files"}
            or not isinstance(adapter["job_id"], str) or not _JOB_ID.fullmatch(adapter["job_id"])
            or not isinstance(adapter["files"], list) or len(adapter["files"]) != len(ADAPTER_FILES)):
        raise PlanError("invalid_adapter_grant")
    for name, item in zip(ADAPTER_FILES, adapter["files"]):
        if (not isinstance(item, dict) or item.keys() != {"name", "checksum", "size_bytes"} or item["name"] != name
                or not isinstance(item["checksum"], str) or not _CHECKSUM.fullmatch(item["checksum"])
                or type(item["size_bytes"]) is not int or not 0 < item["size_bytes"] <= MAX_ADAPTER_FILE_BYTES):
            raise PlanError("invalid_adapter_grant")


def check_draft_tokenizer(model_files, draft_files):
    """Raise ``draft_tokenizer_mismatch`` unless the draft ships exactly the target's tokenizer files.

    Speculative decoding verifies draft tokens with the target model, so both must
    tokenize identically; the pairing itself is the server's choice.
    """
    def tokenizer(files):
        return {item["path"]: item["checksum"] for item in files if item["path"] in TOKENIZER_FILES}

    target = tokenizer(model_files)
    if not target or tokenizer(draft_files) != target:
        raise PlanError("draft_tokenizer_mismatch")


def model_checksum(repo, revision, files):
    """``sha256:`` of the canonical manifest entry (files in the given order, sources excluded)."""
    entry = {"repo": repo, "revision": revision,
             "files": [{"path": item["path"], "checksum": item["checksum"], "size_bytes": item["size_bytes"]}
                       for item in files]}
    text = json.dumps(entry, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def model_repo(source, revision):
    """The Hugging Face repository of a ``https://huggingface.co/<repo>/tree/<revision>`` source, or None."""
    match = _HF_TREE.fullmatch(source) if isinstance(source, str) else None
    return match[1] if match and match[2] == revision else None


def gguf_repo(source, revision):
    """The repository of a ``https://huggingface.co/<repo>/resolve/<revision>/<path>.gguf`` source, or None.

    A leased GGUF (curated or discovered, target or draft) is one file of a Hugging Face
    repository at the leased commit; its checksum and size then pin the bytes.
    """
    match = _HF_GGUF.fullmatch(source) if isinstance(source, str) else None
    return match[1] if match and match[2] == revision and _MODEL_PATH.fullmatch(match[3]) else None


def check_model_files(repo, revision, files, size_bytes, checksum, *, gguf=False):
    """Raise PlanError unless ``files`` is the exact pinned manifest behind ``checksum``.

    Paths are unique, sorted and relative; each source is that repository's
    ``resolve/<revision>/<path>`` URL; sizes sum to ``size_bytes``; the
    canonical digest of the list equals the catalog ``checksum``; and the set is
    loadable by mlx-lm (``config.json`` plus top-level ``*.safetensors`` weights),
    so an incomplete discovered file list is refused before anything is fetched.
    """
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_MODEL_FILES:
        raise PlanError("invalid_model_files")
    previous = None
    total = 0
    for item in files:
        if (not isinstance(item, dict) or item.keys() != _FILE_KEYS
                or not isinstance(item["path"], str) or len(item["path"]) > (1024 if gguf else 256)
                or not _MODEL_PATH.fullmatch(item["path"])
                or (previous is not None and item["path"] <= previous)
                or item["source"] != f"https://huggingface.co/{repo}/resolve/{revision}/{item['path']}"
                or not isinstance(item["checksum"], str) or not _CHECKSUM.fullmatch(item["checksum"])
                or type(item["size_bytes"]) is not int or not 0 < item["size_bytes"] <= MAX_MODEL_BYTES):
            raise PlanError("invalid_model_files")
        previous = item["path"]
        total += item["size_bytes"]
    if total > MAX_MODEL_BYTES:
        raise PlanError("artifact_size_limit")
    if total != size_bytes:
        raise PlanError("model_size_mismatch")
    if model_checksum(repo, revision, files) != checksum:
        raise PlanError("model_checksum_mismatch")
    paths = {item["path"] for item in files}
    if len({path.casefold() for path in paths}) != len(paths):
        raise PlanError("invalid_model_files")
    if not gguf and ("config.json" not in paths
                     or not any("/" not in path and path.endswith(".safetensors") for path in paths)):
        raise PlanError("invalid_model_files")


def python_version(source):
    """CPython version of a pinned python-build-standalone aarch64 macOS archive URL, or None."""
    match = _PYTHON_ARCHIVE.fullmatch(source) if isinstance(source, str) else None
    return match[1] if match else None


def wheel_identity(source):
    """(canonical name, version string, tag set) of a pinned PyPI wheel URL; PlanError otherwise."""
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename

    if not isinstance(source, str) or not _PYPI_WHEEL.fullmatch(source):
        raise PlanError("invalid_wheel_source")
    try:
        name, version, _, tags = parse_wheel_filename(unquote(urlsplit(source).path).rsplit("/", 1)[-1])
    except InvalidWheelFilename:
        raise PlanError("invalid_wheel_source") from None
    return str(name), str(version), tags


def minimum_macos(sources):
    """The newest macOS (major, minor) any wheel requires: per wheel its lowest ``macosx_*`` tag.

    A wheel without a macOS platform tag (``any``) adds no floor; CPython builds
    for Apple Silicon start at macOS 11.
    """
    floor = (11, 0)
    for source in sources:
        versions = []
        for tag in wheel_identity(source)[2]:
            match = re.fullmatch(r"macosx_([0-9]{1,2})_([0-9]{1,2})_(arm64|universal2)", tag.platform)
            if match:
                versions.append((int(match[1]), int(match[2])))
            elif tag.platform != "any":
                raise PlanError("unsupported_wheel_platform")
        if versions:
            floor = max(floor, min(versions))
    return floor


def supported_tags(version, macos):
    from packaging.tags import compatible_tags, cpython_tags, mac_platforms

    major, minor = (int(part) for part in version.split(".")[:2])
    platforms = list(mac_platforms(macos, "arm64"))
    return set(cpython_tags((major, minor), platforms=platforms)) | set(
        compatible_tags((major, minor), f"cp{major}{minor}", platforms))


def interpreter(version):
    """Relative interpreter path inside an extracted install_only archive."""
    return "python/bin/python" + ".".join(version.split(".")[:2])


def _object(properties):
    return {"type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}


def _artifact(**constants):
    rules = {key: {"const": value} for key, value in constants.items()}
    rules.update({"gated": {"const": False}, "access_conditions": {"type": "null"}, "requires": {"maxItems": 0},
                  "os": {"const": "macos"}, "architecture": {"const": "aarch64"}})
    return {"allOf": [{"$ref": "#/$defs/artifact"}, {"properties": rules}]}


def request_schema():
    """Strict schema of ``agent-job-mlx-run-v1``, reusing the packaged HW-03 artifact definitions."""
    definitions = load_json(CONTRACTS / "request.json")["$defs"]
    checksum = {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"}
    model = _object({
        "name": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"},
        "revision": {"type": "string", "pattern": "^[a-f0-9]{40}$"},
        "repo": {"type": "string", "maxLength": 256},
        "source": {"type": "string", "maxLength": 4096},
        "checksum": checksum,
        "size_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_MODEL_BYTES},
        "license": {"$ref": "#/$defs/text"},
        "gated": {"const": False},
        "files": {"type": "array", "minItems": 1, "maxItems": MAX_MODEL_FILES, "items": _object({
            "path": {"type": "string", "maxLength": 256},
            "source": {"type": "string", "maxLength": 4096},
            "checksum": checksum,
            "size_bytes": {"type": "integer", "minimum": 1}})},
    })
    schema = _object({
        "schema_version": {"const": JOB_MLX_REQUEST},
        "scope": {"const": MLX_REQUEST_KINDS[JOB_MLX_REQUEST][0]},
        "adapter": {"enum": [MLX_ADAPTER, MLX_SERVER_ADAPTER, MLX_TRAIN_ADAPTER]},
        "runtime_artifact": _artifact(id="runtime", role="runtime", kind="package", name="cpython",
                                      format="archive", license=PYTHON_LICENSE),
        "runtime_extras": {"type": "array", "minItems": 1, "maxItems": MAX_WHEELS,
                           "items": _artifact(role="dependency", kind="package", format="wheel",
                                              license=WHEEL_LICENSE)},
        "accelerator": _object({
            "backend": {"const": "mlx"},
            "vendors": {"const": ["apple"]},
            "execution_contexts": {"const": ["native_host"]},
            "min_driver_version": {"type": "null"},
            "device": {"const": "gpu"},
        }),
        "runtime_environment": {"allOf": [{"$ref": "#/$defs/prebuilt_archive"},
                                          {"properties": {"prebuilt": {"const": True}}}]},
        "python_environment": {"allOf": [{"$ref": "#/$defs/python_wheels"},
                                         {"properties": {"dependencies_complete": {"const": True}}}]},
        "model": model,
        "build": _object({
            "runtime": {"const": MLX_RUNTIME},
            "version": {"const": MLX_VERSION},
            "source_revision": {"const": MLX_SOURCE_REVISION},
            "provenance_url": {"const": "https://github.com/ml-explore/mlx-lm/tree/" + MLX_SOURCE_REVISION},
        }),
        "parameters": _object({
            "prompt": {"type": ["string", "null"], "minLength": 1, "maxLength": 4096},
            "max_tokens": {"type": ["integer", "null"], "minimum": 1, "maximum": 1024},
            "context_tokens": {"type": "integer", "minimum": 256, "maximum": 32768, "multipleOf": 256},
            "seed": {"type": "integer", "minimum": 0, "maximum": 2 ** 32 - 2},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600},
            "log_limit_bytes": {"type": "integer", "minimum": 1024, "maximum": 64 * 1024 ** 2},
        }),
    })
    # Optional: speculative decoding with a pinned draft model (absent = none).
    schema["properties"]["speculative"] = _object({
        "draft": model,
        "num_draft_tokens": {"type": "integer", "minimum": MIN_DRAFT_TOKENS, "maximum": MAX_DRAFT_TOKENS},
    })
    # Optional: a chat session (absent = one generation); mlx-lm's server instead of ``generate``.
    schema["properties"]["session"] = session_schema()
    from .runner_contract import generation_defaults_schema

    schema["properties"]["generation_defaults"] = generation_defaults_schema()
    # Optional, chat only: the leased adapter of a finished training job, loaded with --adapter-path.
    # (Top-level ``adapter`` already names the runner adapter, so the lease's ``adapter`` object lives here.)
    schema["properties"]["lora_adapter"] = _object({
        "job_id": {"type": "string", "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"},
        "files": {"type": "array", "minItems": 2, "maxItems": 2, "items": _object({
            "name": {"enum": list(ADAPTER_FILES)},
            "checksum": checksum,
            "size_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_ADAPTER_FILE_BYTES},
        })},
    })
    # Optional: training (lora/qlora) with a pinned dataset fetched over the runner channel.
    schema["properties"]["training"] = _object({
        "workload": {"enum": ["lora", "qlora"]},
        "lora_rank": {"type": "integer", "minimum": 1, "maximum": 256},
        "num_layers": {"type": "integer", "minimum": 1, "maximum": 128},
        "batch_size": {"type": "integer", "minimum": 1, "maximum": 64},
        "iters": {"type": "integer", "minimum": 1, "maximum": 10000},
        "max_seq_length": {"type": "integer", "minimum": 1, "maximum": 32768},
        "dataset": _object({
            "dataset_id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"},
            "revision": {"type": "string", "pattern": "^[a-f0-9]{40}$"},
            "license": {"type": "string", "minLength": 1},
            "checksum": checksum,
            "manifest_checksum": checksum,
            "manifest_size_bytes": {"type": "integer", "minimum": 1, "maximum": 65536},
            "files": {"type": "array", "minItems": 4, "maxItems": 4, "items": _object({
                "path": {"enum": ["train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"]},
                "checksum": checksum,
                "size_bytes": {"type": "integer", "minimum": 1, "maximum": 64 * 1024 * 1024},
            })},
        }),
    })
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$defs"] = definitions
    return schema


def _https(source):
    try:
        url = urlsplit(source)
        return (url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
                and not url.query and not url.fragment and not any(ord(c) < 33 or ord(c) == 127 for c in source))
    except ValueError:
        return False


def validate_mlx_request(spec):
    """Return the digest binding every pin of an MLX request, or raise PlanError."""
    digest = canonical_digest(spec)
    if next(StrictValidator(request_schema(), format_checker=FormatChecker()).iter_errors(spec), None) is not None:
        raise PlanError("invalid_runner_request")
    training = spec.get("training")
    expected = MLX_TRAIN_ADAPTER if training else MLX_SERVER_ADAPTER if "session" in spec else MLX_ADAPTER
    if spec["adapter"] != expected:
        raise PlanError("invalid_runner_request")
    if training:
        if ("session" in spec or "speculative" in spec or spec["parameters"]["prompt"] is not None
                or spec["parameters"]["max_tokens"] is not None
                or training["max_seq_length"] != spec["parameters"]["context_tokens"]):
            raise PlanError("invalid_runner_request")
        files = training["dataset"]["files"]
        if (len({item["path"] for item in files}) != 4
                or next(item["checksum"] for item in files if item["path"] == "train.jsonl")
                != training["dataset"]["checksum"]):
            raise PlanError("invalid_runner_request")
    elif spec["parameters"]["prompt"] is None or spec["parameters"]["max_tokens"] is None:
        raise PlanError("invalid_runner_request")
    if "lora_adapter" in spec:
        if training or "session" not in spec:
            raise PlanError("invalid_runner_request")
        check_adapter(spec["lora_adapter"])
    runtime, wheels, model = spec["runtime_artifact"], spec["runtime_extras"], spec["model"]
    version = python_version(runtime["source"])
    if version is None or runtime["version"] != version:
        raise PlanError("invalid_python_runtime")
    environment = spec["python_environment"]
    major, minor = version.split(".")[:2]
    if (environment["python_version"] != version or environment["abi"] != f"cp{major}{minor}"
            or spec["runtime_environment"]["entrypoint"] != interpreter(version)):
        raise PlanError("invalid_python_runtime")
    macos = minimum_macos(item["source"] for item in wheels)
    if environment["platform_tag"] != "macosx_{}_{}_arm64".format(*macos):
        raise PlanError("wheel_platform_mismatch")
    supported = supported_tags(version, macos)
    names = set()
    for index, wheel in enumerate(wheels):
        name, wheel_version, tags = wheel_identity(wheel["source"])
        if (wheel["id"] != f"wheel-{index}" or wheel["name"] != name or wheel["version"] != wheel_version
                or wheel["download_bytes"] != wheel["installed_bytes"]):
            raise PlanError("invalid_wheel_artifact")
        if name in names:
            raise PlanError("duplicate_wheel")
        names.add(name)
        if not tags & supported:
            raise PlanError("wheel_platform_mismatch")
    if MLX_RUNTIME not in names:
        raise PlanError("invalid_wheel_artifact")
    for artifact in (runtime, *wheels):
        if not 0 < artifact["installed_bytes"] <= MAX_ARTIFACT_BYTES or artifact["download_bytes"] > MAX_ARTIFACT_BYTES:
            raise PlanError("artifact_size_limit")
    repo = model_repo(model["source"], model["revision"])
    if repo is None or model["repo"] != repo:
        raise PlanError("invalid_model_source")
    check_model_files(repo, model["revision"], model["files"], model["size_bytes"], model["checksum"])
    draft_files = []
    if "speculative" in spec:
        draft = spec["speculative"]["draft"]
        draft_repo = model_repo(draft["source"], draft["revision"])
        if draft_repo is None or draft["repo"] != draft_repo:
            raise PlanError("invalid_model_source")
        check_model_files(draft_repo, draft["revision"], draft["files"], draft["size_bytes"], draft["checksum"])
        check_draft_tokenizer(model["files"], draft["files"])
        draft_files = draft["files"]
    if not all(_https(source) for source in (runtime["source"], *(item["source"] for item in wheels),
                                             *(item["source"] for item in (*model["files"], *draft_files)))):
        raise PlanError("invalid_provenance_url")
    parameters = spec["parameters"]
    if parameters["prompt"] is not None:
        if "\x00" in parameters["prompt"]:
            raise PlanError("invalid_prompt")
    if parameters["max_tokens"] is not None and parameters["max_tokens"] >= parameters["context_tokens"]:
        raise PlanError("generation_exceeds_context")
    return digest


def macos_version():
    """This machine's macOS (major, minor) as the OS reports it, or None elsewhere/unreported."""
    import platform

    match = re.fullmatch(r"([0-9]{1,3})\.([0-9]{1,3})(?:\.[0-9]{1,3})?", platform.mac_ver()[0] or "")
    return (int(match[1]), int(match[2])) if match else None


def _request_model(model):
    return {"name": model["model_id"], "revision": model["revision"],
            "repo": model_repo(model["source"], model["revision"]) or "", "source": model["source"],
            "checksum": model["checksum"], "size_bytes": model["size_bytes"], "license": model["license"],
            "gated": False, "files": json.loads(json.dumps(model["files"]))}


def build_mlx_request(runtime, model, supplied, context, platform, settings, speculative=None, session=None,
                      training=None, adapter=None):
    """Map a checked MLX lease (runtime copied from the profile, model with ``files``) onto a request.

    ``speculative`` is the lease's ``{draft_model, num_draft_tokens}`` (None = no draft model);
    ``session`` (None = one generation) makes it a chat request served by mlx-lm's server;
    ``training`` (the lease's measured plan + dataset identity) makes it a LoRA/QLoRA request
    whose parameters carry no prompt (``None``) and no max_tokens; ``adapter`` (chat only) is the
    lease's adapter grant, copied to ``lora_adapter``.
    """
    version = python_version(runtime["source"])
    if version is None:
        raise PlanError("invalid_python_runtime")
    major, minor = version.split(".")[:2]
    sources = [extra["source"] for extra in runtime["extra_artifacts"]]
    macos = minimum_macos(sources)
    common = {"gated": False, "access_conditions": None, "os": platform[0],
              "architecture": platform[1], "requires": []}
    extras = []
    for index, extra in enumerate(runtime["extra_artifacts"]):
        name, wheel_version, _ = wheel_identity(extra["source"])
        extras.append({"id": f"wheel-{index}", "kind": "package", "role": "dependency", "name": name,
                       "version": wheel_version, "format": "wheel", "source": extra["source"],
                       "checksum": extra["checksum"], "download_bytes": extra["download_bytes"],
                       "installed_bytes": extra["installed_bytes"], "license": WHEEL_LICENSE, **common})
    request = {
        "schema_version": JOB_MLX_REQUEST, "scope": MLX_REQUEST_KINDS[JOB_MLX_REQUEST][0],
        "adapter": (MLX_TRAIN_ADAPTER if training is not None
                    else MLX_ADAPTER if session is None else MLX_SERVER_ADAPTER),
        "runtime_artifact": {
            "id": "runtime", "kind": "package", "role": "runtime", "name": "cpython", "version": version,
            "format": "archive", "source": runtime["source"], "checksum": runtime["checksum"],
            "download_bytes": runtime["download_bytes"], "installed_bytes": runtime["installed_bytes"],
            "license": PYTHON_LICENSE, **common},
        "runtime_extras": extras,
        "accelerator": json.loads(json.dumps(runtime["accelerator"])),
        "runtime_environment": {"kind": "prebuilt_archive", "prebuilt": True, "entrypoint": runtime["entrypoint"],
                                "system_requirements": ["macOS {}.{} or later (pinned wheel platform tags)".format(*macos)]},
        "python_environment": {"kind": "python_wheels", "python_version": version, "abi": f"cp{major}{minor}",
                               "platform_tag": "macosx_{}_{}_arm64".format(*macos), "dependencies_complete": True},
        "model": _request_model(model),
        "build": {"runtime": MLX_RUNTIME, "version": MLX_VERSION, "source_revision": MLX_SOURCE_REVISION,
                  "provenance_url": "https://github.com/ml-explore/mlx-lm/tree/" + MLX_SOURCE_REVISION},
        "parameters": {"prompt": None if training is not None else supplied["prompt"],
                       "max_tokens": None if training is not None else supplied["max_tokens"],
                       "context_tokens": context, "seed": settings.seed,
                       "timeout_seconds": settings.run_timeout_seconds,
                       "log_limit_bytes": settings.log_limit_bytes},
    }
    if training is not None:
        request["training"] = training
    if speculative is not None:
        request["speculative"] = {"draft": _request_model(speculative["draft_model"]),
                                  "num_draft_tokens": speculative["num_draft_tokens"]}
    if adapter is not None:
        request["lora_adapter"] = json.loads(json.dumps(adapter))
    if session is not None:
        request["session"] = dict(session)
        if model.get("generation_defaults") is not None:
            request["generation_defaults"] = json.loads(json.dumps(model["generation_defaults"]))
    return request


def is_mlx_request(spec):
    return isinstance(spec, dict) and spec.get("schema_version") in MLX_REQUEST_KINDS
