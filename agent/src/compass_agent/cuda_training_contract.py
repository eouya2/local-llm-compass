"""Strict product PyTorch CUDA training requests, independent of MLX execution."""
import copy
import re
from urllib.parse import unquote, urlsplit

from jsonschema import FormatChecker
from packaging.tags import compatible_tags, cpython_tags, Tag
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from .mlx_contract import (
    PYTHON_LICENSE, WHEEL_LICENSE, _request_model, check_model_files, model_repo,
    request_schema as snapshot_request_schema,
)
from .plan_contracts.cuda_training_contract import (
    CUDA_TRAINING_CWD_POLICY, PROFILE_BY_ARCHITECTURE, PROFILES, RUNTIME_PROJECTION, runtime_bundle_checksum,
)
from .planning_validation import CONTRACTS, PlanError, StrictValidator, canonical_digest, load_json

JOB_CUDA_TRAINING_REQUEST = "agent-job-cuda-training-run-v1"
LOCAL_CUDA_TRAINING_REQUEST = "local-cuda-training-measurement-run-v1"
CUDA_TRAIN_ADAPTER = "pytorch-peft-cu130-qwen3-training-v1"
CUDA_REQUEST_KINDS = {
    JOB_CUDA_TRAINING_REQUEST: ("server_job_lease", "agent-job-cuda-training-execution-v1", "agent_checked_server_lease"),
    LOCAL_CUDA_TRAINING_REQUEST: ("local_measurement", "local-cuda-training-measurement-execution-v1",
                                  "explicit_local_measurement_approval"),
}
PYTHON_SOURCE = re.compile(
    r"https://github\.com/astral-sh/python-build-standalone/releases/download/[0-9]{8}/"
    r"cpython-(3\.[0-9]{1,2}\.[0-9]{1,3})(?:\+|%2[Bb])[0-9]{8}-(x86_64|aarch64)-unknown-linux-gnu-install_only\.tar\.gz\Z")
PYPI_WHEEL = re.compile(
    r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/[A-Za-z0-9._+-]+\.whl\Z")
TORCH_WHEEL = re.compile(
    r"https://download(?:-r2)?\.pytorch\.org/whl/cu130/torch-2\.9\.1(?:%2[Bb]|\+)cu130-"
    r"cp313-cp313-manylinux_2_28_(x86_64|aarch64)\.whl\Z")
CORE_VERSIONS = {"torch": "2.9.1+cu130", "transformers": "5.17.0", "peft": "0.21.2",
                 "bitsandbytes": "0.50.2", "accelerate": "1.15.0", "safetensors": "0.8.0", "tokenizers": "0.23.2"}


def is_cuda_training_request(spec):
    return (isinstance(spec, dict) and isinstance(spec.get("schema_version"), str)
            and spec["schema_version"] in CUDA_REQUEST_KINDS)


def python_version(source):
    match = PYTHON_SOURCE.fullmatch(source) if isinstance(source, str) else None
    return match[1] if match else None


def python_architecture(source):
    match = PYTHON_SOURCE.fullmatch(source) if isinstance(source, str) else None
    return match[2] if match else None


def profile_rules(profile_id):
    """The fixed projection/ELF rules of one approved profile; anything else is refused."""
    if not isinstance(profile_id, str) or profile_id not in PROFILES:
        raise PlanError("invalid_cuda_training_profile")
    return PROFILES[profile_id]


def architecture_profile(architecture):
    """The single profile pinned for this Linux architecture (artifacts carry no profile id)."""
    profile_id = PROFILE_BY_ARCHITECTURE.get(architecture) if isinstance(architecture, str) else None
    if profile_id is None:
        raise PlanError("invalid_cuda_training_profile")
    return profile_id


def wheel_identity(source):
    if not isinstance(source, str) or not (PYPI_WHEEL.fullmatch(source) or TORCH_WHEEL.fullmatch(source)):
        raise PlanError("invalid_wheel_source")
    try:
        name, version, _, tags = parse_wheel_filename(unquote(urlsplit(source).path).rsplit("/", 1)[-1])
    except InvalidWheelFilename:
        raise PlanError("invalid_wheel_source") from None
    if str(name) == "torch" and (not TORCH_WHEEL.fullmatch(source) or str(version) != CORE_VERSIONS["torch"]):
        raise PlanError("invalid_wheel_source")
    return str(name), str(version), tags


def supported_linux_tags(version, architecture):
    major, minor = map(int, version.split(".")[:2])
    # aarch64 manylinux starts at glibc 2.17 (manylinux2014); x86_64 legacy aliases go back to 2.5.
    floor = {"x86_64": 5, "aarch64": 17}[architecture]
    platforms = [f"manylinux_2_{value}_{architecture}" for value in range(28, floor - 1, -1)]
    platforms += {"x86_64": ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64"],
                  "aarch64": ["manylinux2014_aarch64"]}[architecture] + [f"linux_{architecture}"]
    return set(cpython_tags((major, minor), platforms=platforms)) | set(
        compatible_tags((major, minor), f"cp{major}{minor}", platforms)) | {Tag("py3", "none", "any")}


def request_schema(request_kind=JOB_CUDA_TRAINING_REQUEST):
    # Reuse the file-set/dataset and artifact definitions, never an MLX request or adapter.
    schema = copy.deepcopy(snapshot_request_schema())
    properties = schema["properties"]
    for key in ("session", "speculative", "generation_defaults"):
        properties.pop(key)
    if not isinstance(request_kind, str) or request_kind not in CUDA_REQUEST_KINDS:
        raise PlanError("invalid_runner_request")
    properties["schema_version"] = {"const": request_kind}
    properties["scope"] = {"const": CUDA_REQUEST_KINDS[request_kind][0]}
    properties["adapter"] = {"const": CUDA_TRAIN_ADAPTER}
    properties["profile_id"] = {"enum": sorted(PROFILES)}
    properties["bundle_checksum"] = {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"}
    properties["quantization"] = {"enum": ["bf16", "nf4"]}
    properties["runtime_projection"] = {"const": RUNTIME_PROJECTION}
    properties["process_cwd_policy"] = {"const": CUDA_TRAINING_CWD_POLICY}
    schema["required"] += ["training", "profile_id", "bundle_checksum", "quantization",
                           "runtime_projection", "process_cwd_policy"]
    for artifact in (properties["runtime_artifact"], properties["runtime_extras"]["items"]):
        artifact["allOf"][1]["properties"].update({
            "os": {"const": "linux"}, "architecture": {"enum": sorted(PROFILE_BY_ARCHITECTURE)},
        })
    # Exact per-profile pairing (architecture, contexts, tags) is rebound from the packaged profile.
    properties["accelerator"] = {"type": "object", "additionalProperties": False, "required": [
        "backend", "vendors", "execution_contexts", "min_driver_version", "device"], "properties": {
        "backend": {"const": "cuda"}, "vendors": {"const": ["nvidia"]}, "device": {"const": "CUDA0"},
        "execution_contexts": {"enum": [["native_host", "wsl"], ["native_host"]]},
        "min_driver_version": {"const": "580.65.06"}}}
    properties["build"] = {"type": "object", "additionalProperties": False,
        "required": ["runtime", "version", "source_revision", "provenance_url"], "properties": {
            "runtime": {"const": "pytorch"}, "version": {"const": "2.9.1+cu130"},
            "source_revision": {"const": "d38164a545b4a4e4e0cf73ce67173f70574890b6"},
            "provenance_url": {"const": "https://github.com/pytorch/pytorch/tree/d38164a545b4a4e4e0cf73ce67173f70574890b6"}}}
    properties["parameters"]["properties"]["seed"] = {"const": 1}
    properties["parameters"]["properties"]["prompt"] = {"type": "null"}
    for key, value in {"lora_rank": 8, "num_layers": 8, "batch_size": 2,
                       "max_seq_length": 512, "iters": 120}.items():
        properties["training"]["properties"][key] = {"const": value}
    properties["parameters"]["properties"]["max_tokens"] = {"type": "null"}
    properties["training"]["properties"]["num_layers"]["maximum"] = 28
    properties["training"]["properties"]["dataset"]["properties"].update({
        "dataset_id": {"const": "compass-ko-sample-v1"},
        "revision": {"const": "8b8c774e0110466b88b4af04fe79f179c06ca612"},
        "license": {"const": "CC0-1.0"},
    })
    schema["$defs"]["python_wheels"]["properties"]["platform_tag"] = {
        "enum": ["manylinux_2_28_" + architecture for architecture in sorted(PROFILE_BY_ARCHITECTURE)]}
    return schema


def _profile_runtime(profile_id):
    profile_rules(profile_id)
    table = load_json(CONTRACTS / "runtime-profiles.json")
    profiles = [item for item in table["profiles"] if item["id"] == profile_id]
    if len(profiles) != 1:
        raise PlanError("invalid_cuda_training_profile")
    from .job_worker import lease_runtime
    return lease_runtime(profiles[0])


def build_cuda_training_request(runtime, model, training, context, platform, settings, quantization, *,
                                request_kind=JOB_CUDA_TRAINING_REQUEST):
    if not isinstance(request_kind, str) or request_kind not in CUDA_REQUEST_KINDS:
        raise PlanError("invalid_runner_request")
    version = python_version(runtime["source"])
    architecture = profile_rules(runtime.get("profile_id"))["architecture"]
    if version is None or python_architecture(runtime["source"]) != architecture:
        raise PlanError("invalid_python_runtime")
    common = {"gated": False, "access_conditions": None, "os": platform[0], "architecture": platform[1], "requires": []}
    extras = []
    for index, extra in enumerate(runtime["extra_artifacts"]):
        name, wheel_version, _ = wheel_identity(extra["source"])
        extras.append({"id": f"wheel-{index}", "kind": "package", "role": "dependency", "name": name,
            "version": wheel_version, "format": "wheel", "source": extra["source"], "checksum": extra["checksum"],
            "download_bytes": extra["download_bytes"], "installed_bytes": extra["installed_bytes"],
            "license": WHEEL_LICENSE, **common})
    return {"schema_version": request_kind, "scope": CUDA_REQUEST_KINDS[request_kind][0], "adapter": CUDA_TRAIN_ADAPTER,
        "profile_id": runtime["profile_id"], "runtime_projection": RUNTIME_PROJECTION,
        "process_cwd_policy": CUDA_TRAINING_CWD_POLICY,
        "bundle_checksum": runtime_bundle_checksum(runtime),
        "quantization": quantization, "runtime_artifact": {
            "id": "runtime", "kind": "package", "role": "runtime", "name": "cpython", "version": version,
            "format": "archive", "source": runtime["source"], "checksum": runtime["checksum"],
            "download_bytes": runtime["download_bytes"], "installed_bytes": runtime["installed_bytes"],
            "license": PYTHON_LICENSE, **common}, "runtime_extras": extras,
        "accelerator": copy.deepcopy(runtime["accelerator"]),
        "runtime_environment": {"kind": "prebuilt_archive", "prebuilt": True, "entrypoint": runtime["entrypoint"],
            "system_requirements": [f"Linux {architecture} glibc >= 2.28; libstdc++.so.6, libgcc_s.so.1, libz.so.1; NVIDIA driver >= 580.65.06; CUDA capability >= 8.0; BF16"]},
        "python_environment": {"kind": "python_wheels", "python_version": version, "abi": "cp313",
            "platform_tag": "manylinux_2_28_" + architecture, "dependencies_complete": True},
        "model": _request_model(model), "build": {"runtime": "pytorch", "version": runtime["version"],
            "source_revision": runtime["source_revision"],
            "provenance_url": "https://github.com/pytorch/pytorch/tree/" + runtime["source_revision"]},
        "parameters": {"prompt": None, "max_tokens": None, "context_tokens": context, "seed": settings.seed,
            "timeout_seconds": settings.run_timeout_seconds, "log_limit_bytes": settings.log_limit_bytes},
        "training": copy.deepcopy(training)}


def validate_cuda_training_request(spec):
    digest = canonical_digest(spec)
    kind = spec.get("schema_version") if isinstance(spec, dict) else None
    if next(StrictValidator(request_schema(kind), format_checker=FormatChecker()).iter_errors(spec), None):
        raise PlanError("invalid_runner_request")
    runtime = _profile_runtime(spec["profile_id"])
    architecture = profile_rules(spec["profile_id"])["architecture"]
    if spec["bundle_checksum"] != runtime_bundle_checksum(runtime):
        raise PlanError("runtime_bundle_mismatch")
    model, training = spec["model"], spec["training"]
    table = load_json(CONTRACTS / "torch-model-manifests.json")
    pinned = next((entry for entry in table["manifests"] if entry["model_id"] == model["name"]
                   and entry["revision"] == model["revision"] and entry["repo"] == model["repo"]), None)
    if (pinned is None or pinned["files"] != model["files"] or model["license"] != "Apache-2.0"
            or architecture == "x86_64" and model["name"] != "qwen3-0-6b-cuda-training"
            or model_repo(model["source"], model["revision"]) != model["repo"]):
        raise PlanError("invalid_model_source")
    check_model_files(model["repo"], model["revision"], model["files"], model["size_bytes"], model["checksum"])
    if (training["max_seq_length"] != spec["parameters"]["context_tokens"]
            or spec["quantization"] != ("bf16" if training["workload"] == "lora" else "nf4")):
        raise PlanError("invalid_runner_request")
    files = training["dataset"]["files"]
    if (len({item["path"] for item in files}) != 4
            or next(item["checksum"] for item in files if item["path"] == "train.jsonl") != training["dataset"]["checksum"]):
        raise PlanError("invalid_runner_request")
    # Rebuild from the authoritative packaged profile: every artifact/provenance/ABI pin must agree.
    class Settings:
        seed = spec["parameters"]["seed"]
        run_timeout_seconds = spec["parameters"]["timeout_seconds"]
        log_limit_bytes = spec["parameters"]["log_limit_bytes"]
    lease_model = {"model_id": model["name"], **{key: model[key] for key in (
        "revision", "source", "checksum", "size_bytes", "license", "files")}}
    expected = build_cuda_training_request(runtime, lease_model, training, spec["parameters"]["context_tokens"],
                                           ("linux", architecture), Settings(), spec["quantization"], request_kind=kind)
    if canonical_digest(expected) != digest:
        raise PlanError("runtime_bundle_mismatch")
    supported = supported_linux_tags(spec["python_environment"]["python_version"], architecture)
    names = {}
    for wheel in spec["runtime_extras"]:
        name, version, tags = wheel_identity(wheel["source"])
        if name in names or not tags.intersection(supported):
            raise PlanError("wheel_platform_mismatch")
        names[name] = version
    if any(names.get(name) != version for name, version in CORE_VERSIONS.items()):
        raise PlanError("invalid_wheel_artifact")
    return digest
