"""Data-only installation plans; neither a host installer nor server consent."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import unquote, urlsplit

from packaging.tags import compatible_tags, cpython_tags, mac_platforms
from packaging.utils import InvalidName, InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from .planning_validation import PlanError, canonical_digest, validate, validate_hardware


CONTRACT_REVISIONS = {
    "backend": "94f9523334e7d3911d9bf4177807f8cf882c6829",
    "recommendation": "3f572ba8ae898672ff3170ed3eff82a86effa883",
    "hardware": "1f99b3140979c8366a1d49ef9c9ad976bfd35919",
}
_FLOATING = {"latest", "main", "master", "stable", "nightly", "demo", "placeholder"}
_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_IMAGE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::[0-9]{1,5})?"
    r"/(?:[a-z0-9]+(?:[._-][a-z0-9]+)*/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[a-f0-9]{64}"
)


def _clock(now):
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise PlanError("invalid_clock", "/now")
    return now.astimezone(timezone.utc)


def _timestamp(value, field):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise PlanError("invalid_timestamp", field) from None


def _stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def _issue(issues, code, field):
    item = {"code": code, "field": field}
    if item not in issues:
        issues.append(item)


def _result(status, issues, plan=None, preview=None):
    return {
        "schema_version": "hw03-result-v1",
        "status": status,
        "execution_authorized": False,
        "issues": issues,
        "plan": plan,
        "digest": canonical_digest(plan) if plan is not None else None,
        "backend_preview": preview,
    }


def _https(source, field):
    # urlsplit strips some control characters; reject them before parsing.
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127
           for character in source) or "\\" in source:
        raise PlanError("unsafe_artifact_source", field)
    try:
        url = urlsplit(source)
        port = url.port
    except ValueError:
        raise PlanError("unsafe_artifact_source", field) from None
    decoded = unquote(source)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment
            or "?" in source or "#" in source or port == 0
            or any(ord(character) < 32 or ord(character) == 127 for character in decoded)
            or "\\" in decoded or any(part in {".", ".."} for part in unquote(url.path).split("/"))):
        raise PlanError("unsafe_artifact_source", field)


def _artifacts(request):
    artifacts = request["catalog"]["artifacts"]
    ids = set()
    for index, artifact in enumerate(artifacts):
        field = "/catalog/artifacts/" + str(index)
        for key in ("name", "version"):
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+\-]*", artifact[key]) is None:
                raise PlanError("unsafe_artifact_token", field + "/" + key)
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", artifact["id"]) is None:
            raise PlanError("unsafe_artifact_id", field + "/id")
        if _DIGEST.fullmatch(artifact["checksum"]) is None:
            raise PlanError("invalid_artifact_checksum", field + "/checksum")
        if artifact["id"] in ids:
            raise PlanError("duplicate_artifact_id", field + "/id")
        ids.add(artifact["id"])
        if _FLOATING.intersection(re.split(r"[^a-z0-9]+", artifact["version"].lower())):
            raise PlanError("unpinned_artifact_version", field + "/version")
        if artifact["format"] == "oci":
            if (artifact["kind"] != "image" or artifact["role"] != "runtime"
                    or _IMAGE.fullmatch(artifact["source"]) is None
                    or artifact["source"].rsplit("@", 1)[-1] != artifact["checksum"]):
                raise PlanError("invalid_image_reference", field + "/source")
            try:
                registry = urlsplit("//" + artifact["source"].split("/", 1)[0])
                port = registry.port
            except ValueError:
                raise PlanError("invalid_image_reference", field + "/source") from None
            if port == 0 or len(registry.hostname) > 253:
                raise PlanError("invalid_image_reference", field + "/source")
        else:
            _https(artifact["source"], field + "/source")
            if artifact["kind"] == "image":
                raise PlanError("invalid_artifact_format", field + "/format")
        if artifact["role"] == "model":
            if artifact["kind"] != "model" or artifact["format"] not in {"file", "archive"}:
                raise PlanError("invalid_model_artifact", field)
        elif artifact["kind"] == "model":
            raise PlanError("invalid_artifact_role", field + "/role")
        if artifact["role"] == "dependency" and (
                artifact["kind"] != "package" or artifact["format"] != "wheel"):
            raise PlanError("invalid_dependency_artifact", field)
        if artifact["format"] != "wheel" and artifact["requires"]:
            raise PlanError("nonwheel_dependencies", field + "/requires")
    for role in ("runtime", "model"):
        if sum(artifact["role"] == role for artifact in artifacts) != 1:
            raise PlanError("invalid_artifact_count", "/catalog/artifacts")
    _https(request["catalog"]["model"]["source"], "/catalog/model/source")
    _wheel_metadata(artifacts)
    return artifacts


def _wheel_metadata(artifacts):
    wheels = {}
    for index, artifact in enumerate(artifacts):
        if artifact["format"] != "wheel":
            continue
        field = "/catalog/artifacts/" + str(index)
        filename = unquote(urlsplit(artifact["source"]).path).rsplit("/", 1)[-1]
        if filename.endswith(".whl"):
            combinations = 1
            for component in filename[:-4].rsplit("-", 3)[-3:]:
                combinations *= component.count(".") + 1
            if combinations > 256:
                raise PlanError("wheel_tag_expansion_limit", field + "/source")
        try:
            name, version, _, tags = parse_wheel_filename(filename)
            declared_name = canonicalize_name(artifact["name"], validate=True)
            declared_version = Version(artifact["version"])
        except (InvalidName, InvalidVersion, InvalidWheelFilename):
            raise PlanError("invalid_wheel_metadata", field) from None
        if name != declared_name or version != declared_version:
            raise PlanError("wheel_metadata_mismatch", field)
        if name in wheels:
            raise PlanError("duplicate_wheel_distribution", field + "/name")
        wheels[name] = (version, tags)
    for index, artifact in enumerate(artifacts):
        for dependency in artifact["requires"]:
            field = "/catalog/artifacts/" + str(index) + "/requires"
            try:
                name = canonicalize_name(dependency["name"], validate=True)
                version = Version(dependency["version"])
            except (InvalidName, InvalidVersion):
                raise PlanError("invalid_wheel_dependency", field) from None
            if name not in wheels or wheels[name][0] != version:
                raise PlanError("unresolved_wheel_dependency", field)
    return wheels


def _safe_relative_path(path, field):
    # Conservative portable names also avoid Windows devices and alternate streams.
    for component in path.split("/"):
        if (len(path) > 1024 or len(component) > 255
                or re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", component) is None
                or component.endswith(".")
                or component.split(".", 1)[0].upper() in
                {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}):
            raise PlanError("unsafe_relative_path", field)


def _model_layout(request, selected, blocked, missing):
    catalog = request["catalog"]
    layout = catalog["model_layout"]
    field = "/catalog/model_layout"
    model = catalog["model"]
    artifact = next(item for item in catalog["artifacts"] if item["role"] == "model")
    single = selected["backend"] == "llama.cpp"
    if model["format"] != ("gguf" if single else "safetensors"):
        _issue(blocked, "model_format_mismatch", "/catalog/model/format")
    if artifact["format"] != ("file" if single else "archive"):
        _issue(blocked, "model_layout_artifact_mismatch", "/catalog/artifacts")
    if layout is None:
        _issue(missing, "model_layout_missing", field)
        return
    if not layout["complete"]:
        _issue(missing, "model_layout_incomplete", field + "/complete")
    if layout["kind"] != ("single_file" if single else "snapshot_archive"):
        _issue(blocked, "model_layout_kind_mismatch", field + "/kind")
    paths = set()
    files = layout["files"]
    for index, item in enumerate(files):
        prefix = field + "/files/" + str(index)
        _safe_relative_path(item["path"], prefix + "/path")
        if any(item["path"].casefold() == path
               or item["path"].casefold().startswith(path + "/")
               or path.startswith(item["path"].casefold() + "/") for path in paths):
            raise PlanError("duplicate_model_path", prefix + "/path")
        paths.add(item["path"].casefold())
        if _DIGEST.fullmatch(item["checksum"]) is None:
            raise PlanError("invalid_model_checksum", prefix + "/checksum")
    weights = {item["path"] for item in files if item["role"] == "weights"}
    if not weights:
        _issue(missing, "model_weights_missing", field + "/files")
    if single:
        if files and (len(files) != 1 or len(weights) != 1 or not files[0]["path"].endswith(".gguf")):
            _issue(blocked, "invalid_gguf_layout", field + "/files")
        if files and (files[0]["checksum"] != model["checksum"] or files[0]["size_bytes"] != model["size_bytes"]):
            _issue(blocked, "model_file_metadata_mismatch", field + "/files")
        if layout["weight_map"] is not None:
            _issue(blocked, "unexpected_weight_map", field + "/weight_map")
    else:
        required = {
            "configuration": {"config.json"},
            "tokenizer_configuration": {"tokenizer_config.json"},
            "tokenizer": {"tokenizer.json", "tokenizer.model"},
        }
        for role, names in required.items():
            if not any(item["role"] == role and item["path"] in names for item in files):
                _issue(missing, "model_" + role + "_missing", field + "/files")
        if any(not path.endswith(".safetensors") for path in weights):
            _issue(blocked, "invalid_weights_format", field + "/files")
        indexes = [item["path"] for item in files if item["role"] == "weights_index"]
        weight_map = layout["weight_map"]
        if len(weights) > 1:
            if not indexes:
                _issue(missing, "weights_index_missing", field + "/files")
            elif indexes != ["model.safetensors.index.json"]:
                _issue(blocked, "invalid_weights_index", field + "/files")
            if not weight_map:
                _issue(missing, "weight_map_missing", field + "/weight_map")
            else:
                for tensor, path in weight_map.items():
                    if not tensor.strip():
                        raise PlanError("invalid_tensor_name", field + "/weight_map")
                    _safe_relative_path(path, field + "/weight_map")
                if set(weight_map.values()) != weights:
                    _issue(blocked, "weight_map_shards_mismatch", field + "/weight_map")
        elif indexes or weight_map is not None:
            _issue(blocked, "unexpected_weight_index", field)
    if files and sum(item["size_bytes"] for item in files) != artifact["installed_bytes"]:
        _issue(blocked, "model_installed_size_mismatch", "/catalog/artifacts")


def _runtime_environment(request, selected, architecture, blocked, missing, now):
    environment = request["catalog"]["runtime_environment"]
    field = "/catalog/runtime_environment"
    if environment is None:
        _issue(missing, "runtime_environment_missing", field)
        return
    expected = {"cpu-native": "prebuilt_archive", "metal-native": "prebuilt_archive",
                "mlx-native": "python_wheels", "cuda-worker": "oci_image"}[selected["runner"]]
    if environment["kind"] != expected:
        _issue(blocked, "runtime_environment_mismatch", field + "/kind")
        return
    if expected == "prebuilt_archive":
        _safe_relative_path(environment["entrypoint"], field + "/entrypoint")
        if not environment["prebuilt"]:
            _issue(blocked, "source_build_not_planned", field + "/prebuilt")
    elif expected == "oci_image":
        platform = {"x86_64": "linux/amd64", "aarch64": "linux/arm64"}.get(architecture)
        if platform is not None and environment["platform"] != platform:
            _issue(blocked, "oci_platform_mismatch", field + "/platform")
    else:
        if not environment["dependencies_complete"]:
            _issue(missing, "wheel_dependencies_incomplete", field + "/dependencies_complete")
        version = re.fullmatch(r"(3)\.(0|[1-9][0-9]?)\.(0|[1-9][0-9]{0,2})",
                               environment["python_version"])
        if version is None:
            raise PlanError("invalid_python_version", field + "/python_version")
        major, minor, _ = map(int, version.groups())
        interpreter = f"cp{major}{minor}"
        if environment["abi"] != interpreter:
            _issue(blocked, "python_abi_mismatch", field + "/abi")
            return
        deployment = re.fullmatch(r"macosx_(1[1-9]|[2-9][0-9])_(0|[1-9][0-9]?)_arm64", environment["platform_tag"])
        if deployment is None:
            raise PlanError("invalid_wheel_platform", field + "/platform_tag")
        minimum = tuple(map(int, deployment.groups()))
        report = request["hardware"]
        observed = _fact(report["system"]["os_version"], "/hardware/system/os_version",
                         {item["id"]: item for item in report["evidence"]},
                         {"execution_environment"}, blocked, missing, now)
        parsed = re.fullmatch(r"([0-9]{1,2})(?:\.([0-9]{1,2}))?(?:\.[0-9]{1,3}){0,2}", observed or "")
        if parsed is None:
            _issue(missing, "macos_version_unknown", "/hardware/system/os_version")
            return
        elif minimum > (int(parsed[1]), int(parsed[2] or 0)):
            _issue(blocked, "macos_deployment_mismatch", field + "/platform_tag")
            return
        platforms = tuple(mac_platforms(version=minimum, arch="arm64"))
        compatible = set(cpython_tags((major, minor), [environment["abi"]], platforms))
        compatible.update(compatible_tags((major, minor), interpreter, platforms))
        for name, (_, tags) in _wheel_metadata(request["catalog"]["artifacts"]).items():
            if not tags.intersection(compatible):
                _issue(blocked, "wheel_tag_mismatch", "/catalog/artifacts")


def _fact(fact, field, evidence, scopes, blocked, missing, now):
    if fact["value"] is None:
        _issue(missing, "required_observation_missing", field)
        return None
    source = evidence.get(fact["evidence_id"])
    if fact["status"] != "observed" or source is None or source["kind"] != "local_probe":
        _issue(blocked, "unobserved_basis", field)
        return None
    if source["scope"] not in scopes:
        _issue(blocked, "observation_scope_mismatch", field)
        return None
    age = (now - _timestamp(source["observed_at"], field)).total_seconds()
    if age > 600 or age < -60:
        _issue(missing, "observation_stale" if age > 600 else "observation_in_future", field)
        return None
    return fact["value"]


def _target(report, rec, selected, blocked, missing, now,
            choice_field="/recommendation_response/selected"):
    evidence = {item["id"]: item for item in report["evidence"]}
    operating_system = _fact(report["system"]["os"], "/hardware/system/os", evidence,
                             {"execution_environment"}, blocked, missing, now)
    architecture = _fact(report["system"]["architecture"], "/hardware/system/architecture",
                         evidence, {"execution_environment"}, blocked, missing, now)
    if operating_system is not None and selected["os"] != operating_system:
        _issue(blocked, "operating_system_mismatch", choice_field + "/os")
    if operating_system is not None and operating_system not in {"linux", "macos", "windows"}:
        _issue(blocked, "unsupported_platform", "/hardware/system/os")
    if architecture is not None and architecture not in {"aarch64", "x86_64"}:
        _issue(blocked, "unsupported_platform", "/hardware/system/architecture")

    runtime = next((item for item in report["runtimes"] if item["id"] == rec["runtime_id"]), None)
    if runtime is None:
        _issue(missing, "runtime_binding_missing", "/recommendation_request/runtime_id")
    elif rec["device_id"] not in runtime["device_ids"]:
        _issue(missing, "runtime_device_binding_missing", "/recommendation_request/device_id")

    cpu = rec["device_id"] == "cpu"
    device = report["cpu"] if cpu else next(
        (item for item in report["gpu_inventory"]["devices"] if item["id"] == rec["device_id"]), None)
    if device is None:
        _issue(missing, "device_binding_missing", "/recommendation_request/device_id")
    pool = next((item for item in report["memory"]["pools"]
                 if item["id"] == rec["memory_pool_id"]), None)
    if pool is None:
        _issue(missing, "memory_pool_binding_missing", "/recommendation_request/memory_pool_id")
    elif device is not None:
        if pool["id"] not in device["memory_pool_ids"]:
            _issue(blocked, "device_pool_mismatch", "/recommendation_request/memory_pool_id")
        scopes = {"execution_environment"} if pool["kind"] in {"system_ram", "shared_system"} else {"device"}
        if pool["kind"] == "unknown" or (cpu and pool["kind"] not in {"system_ram", "shared_system"}):
            _issue(missing, "memory_topology_unknown", "/hardware/memory/pools")
        available = _fact(pool["available_bytes"], "/hardware/memory/pools/" +
                          str(report["memory"]["pools"].index(pool)) + "/available_bytes",
                          evidence, scopes, blocked, missing, now)
        if available is not None and available != rec["available_bytes"]:
            _issue(blocked, "available_memory_mismatch", "/recommendation_request/available_bytes")
        if not any(evidence[key]["kind"] == "local_probe" and evidence[key]["scope"] in scopes
                   for key in pool["evidence_ids"]):
            _issue(missing, "memory_topology_evidence_missing", "/hardware/memory/pools")

    vendor = None
    if not cpu and device is not None:
        index = report["gpu_inventory"]["devices"].index(device)
        prefix = "/hardware/gpu_inventory/devices/" + str(index)
        vendor = _fact(device["vendor"], prefix + "/vendor", evidence,
                       {"device", "execution_environment"}, blocked, missing, now)
        limit = _fact(device["addressable_memory_limit_bytes"], prefix + "/addressable_memory_limit_bytes",
                      evidence, {"device", "execution_environment"}, blocked, missing, now)
        if limit is not None and limit != rec["addressable_memory_limit_bytes"]:
            _issue(blocked, "allocation_limit_mismatch", "/recommendation_request/addressable_memory_limit_bytes")

    runner = selected["runner"]
    expected_backend = {"cpu-native": "cpu", "metal-native": "metal", "mlx-native": "metal",
                        "cuda-worker": "cuda"}[runner]
    if runtime is not None and runtime["backend"] != expected_backend:
        _issue(blocked, "runtime_backend_mismatch", "/recommendation_request/runtime_id")
    if (runner == "cpu-native") != cpu:
        _issue(blocked, "runner_device_mismatch", choice_field + "/runner")
    if runner in {"cpu-native", "metal-native"} and selected["backend"] != "llama.cpp":
        _issue(blocked, "profile_backend_mismatch", choice_field + "/backend")
    if runner in {"mlx-native", "metal-native"}:
        if (runner == "mlx-native" and selected["backend"] != "mlx") or (
                operating_system is not None and operating_system != "macos") or (
                architecture is not None and architecture != "aarch64"):
            _issue(blocked, "profile_platform_mismatch", choice_field + "/runner")
        if vendor is not None and vendor != "apple":
            _issue(blocked, "profile_vendor_mismatch", "/recommendation_request/device_id")
    if runner == "cuda-worker":
        if selected["backend"] not in {"pytorch", "llama.cpp"} or (
                operating_system is not None and operating_system != "linux"):
            _issue(blocked, "profile_platform_mismatch", choice_field + "/runner")
        if vendor is not None and vendor != "nvidia":
            _issue(blocked, "accelerator_mapping_unagreed" if vendor == "amd" else "profile_vendor_mismatch",
                   "/recommendation_request/device_id")
    return operating_system, architecture


def _choices(rec, response, blocked, missing):
    available = rec["available_bytes"]
    limit = rec["addressable_memory_limit_bytes"]
    budget = None if available is None else available - rec["reserved_bytes"]
    if rec["device_id"] != "cpu":
        budget = None if budget is None or limit is None else min(budget, limit)
    if budget is None:
        _issue(missing, "memory_budget_unknown", "/recommendation_request")
    seen = set()
    for index, choice in enumerate([response["selected"]] + response["alternatives"]):
        prefix = "/recommendation_response/selected" if index == 0 else "/recommendation_response/alternatives/" + str(index - 1)
        if choice["candidate_id"] not in rec["candidate_ids"]:
            _issue(blocked, "candidate_not_requested", prefix + "/candidate_id")
        if choice["candidate_id"] in seen:
            _issue(blocked, "duplicate_candidate", prefix + "/candidate_id")
        seen.add(choice["candidate_id"])
        if choice["workload"] != rec["workload"]:
            _issue(blocked, "workload_mismatch", prefix + "/workload")
        if choice["context_tokens"] < rec["min_context_tokens"]:
            _issue(blocked, "context_below_minimum", prefix + "/context_tokens")
        if budget is not None and choice["estimated_memory_bytes"] > budget:
            _issue(blocked, "memory_budget_exceeded", prefix + "/estimated_memory_bytes")
        if choice["training"] is not None and choice["training"]["dataset_revision"] != rec.get("dataset_revision"):
            _issue(blocked, "dataset_revision_mismatch", prefix + "/training/dataset_revision")
        # REC has no configuration_id or complete execution-evidence linkage.
        if choice["execution_validation"] == "PASSED":
            _issue(blocked, "execution_configuration_binding_unagreed", prefix + "/execution_validation")


def _manifest(request, selected, operating_system, architecture, blocked, missing):
    model = request["catalog"]["model"]
    artifacts = request["catalog"]["artifacts"]
    for field, choice_field in (("model_id", "model_id"), ("revision", "model_revision"),
                                ("license", "license"), ("quantization", "quantization")):
        if model[field] != selected[choice_field]:
            _issue(blocked, "model_metadata_mismatch", "/catalog/model/" + field)
    runtime = next(item for item in artifacts if item["role"] == "runtime")
    model_artifact = next(item for item in artifacts if item["role"] == "model")
    model_index = artifacts.index(model_artifact)
    for field, model_field in (("name", "model_id"), ("version", "revision"), ("source", "source"),
                               ("checksum", "checksum"), ("download_bytes", "size_bytes"),
                               ("license", "license"), ("gated", "gated"), ("access_conditions", "access_conditions")):
        if model_artifact[field] != model[model_field]:
            _issue(blocked, "model_artifact_mismatch", "/catalog/artifacts/" + str(model_index) + "/" + field)
    for index, artifact in enumerate(artifacts):
        prefix = "/catalog/artifacts/" + str(index)
        if operating_system is not None and artifact["os"] != operating_system:
            _issue(blocked, "artifact_platform_mismatch", prefix + "/os")
        if architecture is not None and artifact["architecture"] != architecture:
            _issue(blocked, "artifact_platform_mismatch", prefix + "/architecture")
        if artifact["gated"] and artifact["access_conditions"] is None:
            _issue(missing, "gated_access_conditions_missing", prefix + "/access_conditions")
    if runtime["name"] != selected["backend"] or runtime["version"] != selected["backend_version"]:
        _issue(blocked, "runtime_artifact_mismatch", "/catalog/artifacts/" + str(artifacts.index(runtime)))
    expected_format = {"cpu-native": "archive", "metal-native": "archive", "mlx-native": "wheel",
                       "cuda-worker": "oci"}[selected["runner"]]
    expected_kind = "image" if expected_format == "oci" else "package"
    if runtime["format"] != expected_format or runtime["kind"] != expected_kind:
        _issue(blocked, "runtime_artifact_format_mismatch", "/catalog/artifacts")
    if selected["runner"] != "mlx-native" and any(item["role"] == "dependency" for item in artifacts):
        _issue(blocked, "dependency_profile_mismatch", "/catalog/artifacts")


def _operation(name, ids, purpose, rollback):
    return {"operation": name, "artifact_ids": ids, "purpose": purpose,
            "privilege": "user", "rollback": rollback}


def _recipe(request, selected):
    artifacts = request["catalog"]["artifacts"]
    runtime = next(item for item in artifacts if item["role"] == "runtime")
    model = next(item for item in artifacts if item["role"] == "model")
    environment = request["catalog"]["runtime_environment"]
    owned = "Remove only files created by this plan in its isolated workspace; preserve pre-existing files and shared caches."
    operations = [_operation("create_workspace", [], "Create an isolated, plan-owned user workspace.", owned)]
    for artifact in artifacts:
        if artifact["format"] != "oci":
            operations.append(_operation("download", [artifact["id"]],
                                         "Download the exact manifest source to a plan-owned staging file.",
                                         "Remove only this plan's partial download or staged file; retain shared caches."))
            operations.append(_operation("verify_checksum", [artifact["id"]],
                                         "Verify the complete staged file against its manifest SHA-256 before any use.",
                                         "No host change; remove only this plan's rejected staged file."))
    prerequisites = [
        "Review the complete local plan digest; it is not the backend preview digest or server consent.",
        "Recheck report freshness, the target binding, and available memory immediately before execution; allocation is not guaranteed.",
        "Measure free disk space before execution; the estimate includes downloads and installed files, not unknown toolchain or container overhead.",
        "Review all supplied licenses and access conditions; obtain required access through an approved channel without embedding credentials.",
        "Executor must confine writes and archive members to the plan-owned workspace, reject traversal and escaping links, and retain pre-existing files.",
        "Catalog metadata is an external claim, not proof that assets, interpreters, or system requirements are installed; verify all claims before installation.",
    ]
    if selected["runner"] in {"cpu-native", "metal-native"}:
        prerequisites.append("An approved archive extractor for the target execution environment must already be available; no system packages are installed.")
        if selected["runner"] == "metal-native":
            prerequisites.append("Before execution, recheck that the Apple GPU is present and offload every layer to the Metal device; a run that does not prove a full offload is a failure, never a CPU fallback.")
        prerequisites.append("Verify the declared prebuilt runtime entrypoint " + environment["entrypoint"] +
                             " exists within the extracted archive and is compatible with the target; no source build is planned.")
        prerequisites.append("Verify satisfaction of catalog.runtime_environment.system_requirements before use; an empty list is only the catalog's claim of no additional libraries, not host detection.")
        operations.append(_operation("extract_archive", [runtime["id"]],
                                     "Extract the verified runtime archive into the isolated workspace without executing archive contents.", owned))
    elif selected["runner"] == "mlx-native":
        prerequisites.append("Verify an existing CPython " + environment["python_version"] +
                             " interpreter with ABI " + environment["abi"] + " and platform " +
                             environment["platform_tag"] + " has venv and wheel-install tooling; its presence has not been detected.")
        prerequisites.append("Before installation, verify every wheel's actual METADATA name, version, and resolved dependencies against Artifact.requires, including environment markers and enabled extras; reject undeclared or unresolved dependencies. Catalog dependency closure is only a claim.")
        wheels = [item["id"] for item in artifacts if item["format"] == "wheel"]
        operations.append(_operation("create_venv", [], "Create a plan-owned virtual environment without changing the system interpreter.", owned))
        operations.append(_operation("install_wheels", wheels,
                                     "Install only the checksum- and METADATA-verified pinned wheel set into the plan-owned environment with index access and dependency resolution disabled.", owned))
    else:
        prerequisites.append("A user-accessible container engine and compatible NVIDIA driver/device integration must already be configured in the execution environment; no daemon, driver, or host setup is performed.")
        operations.append(_operation("pull_image", [runtime["id"]],
                                     "Pull only the manifest OCI digest for " + environment["platform"] +
                                     "; verify registry content digests before use; do not run a container.",
                                     "Retain the shared container image and layer cache; remove only plan-owned partial staging data."))
        operations.append(_operation("create_volumes", [model["id"]],
                                     "Create isolated, plan-owned model/work volumes without mounting host paths or starting a workload.",
                                     "Remove only empty volumes created by this plan; retain shared volumes, images, and caches."))
    if request["catalog"]["model_layout"]["kind"] == "snapshot_archive":
        prerequisites.append("An approved confined model archive inspector/extractor must already be available; reject links, special files, duplicate entries, and missing or extra files before extraction.")
        operations.append(_operation("verify_model_snapshot", [model["id"]],
                                     "Verify exact archive inventory, each file's size and SHA-256, and config/tokenizer/weights roles against catalog.model_layout; verify the actual safetensors index weight_map equals the declared mapping and references exactly the declared shards.",
                                     "No host change; remove only this plan's rejected staged archive."))
        operations.append(_operation("extract_model_snapshot", [model["id"]],
                                     "Extract only the checked model snapshot entries into the isolated workspace with confined paths and no links; recheck per-file hashes before staging.", owned))
    operations.append(_operation("stage_model", [model["id"]],
                                 "Stage the checksum-verified model in the plan-owned workspace or volume; do not execute it.", owned))
    return operations, prerequisites


def _preview(request, selected):
    configuration = {
        "schema_version": selected["config_version"], "backend": selected["backend"],
        "backend_version": selected["backend_version"], "model_id": selected["model_id"],
        "model_revision": selected["model_revision"], "workload": selected["workload"],
        "context_length": selected["context_tokens"], "batch_size": selected["batch_size"],
        "quantization": selected["quantization"],
    }
    projection = {
        "host_id": request["host_id"], "recommendation_id": request["recommendation_id"],
        "candidate_id": selected["candidate_id"], "configuration": configuration,
        "version": request["version"],
        "changes": [{"kind": artifact["kind"], "name": artifact["name"], "version": artifact["version"],
                     "download_bytes": artifact["download_bytes"], "privilege": "user",
                     "description": "Stage the selected " + artifact["role"] + " artifact in an isolated user workspace."}
                    for artifact in request["catalog"]["artifacts"]],
    }
    validate(projection, "backend", "PlanCreate")
    return {"submission_allowed": False,
            "reasons": ["artifact_manifest_binding_unagreed", "target_binding_unagreed"],
            "plan_create": projection, "digest": canonical_digest(projection)}


def build_plan(request, *, now=None):
    """Validate a complete input snapshot and produce a non-executable local plan."""
    now = _clock(now)
    validate(request, "request")
    validate_hardware(request["hardware"])
    validate(request["recommendation_request"], "recommendation_request")
    validate(request["recommendation_response"], "recommendation_response")
    validate(request["catalog"]["model"], "backend", "Model")
    if request["catalog"]["dataset"] is not None:
        validate(request["catalog"]["dataset"], "backend", "Dataset")
    artifacts = _artifacts(request)
    report, rec, response = (request[key] for key in ("hardware", "recommendation_request", "recommendation_response"))
    blocked, missing = [], []
    if report["report_kind"] != "observation":
        _issue(blocked, "example_hardware", "/hardware/report_kind")
    if rec["placeholder"] or response["placeholder"]:
        _issue(blocked, "placeholder_recommendation", "/recommendation_request/placeholder")
    for field in ("contract_version", "catalog_revision", "algorithm_revision", "report_id", "placeholder"):
        if rec[field] != response[field]:
            _issue(blocked, "recommendation_identity_mismatch", "/recommendation_response/" + field)
    if rec["report_id"] != report["report_id"]:
        _issue(blocked, "report_identity_mismatch", "/recommendation_request/report_id")
    if rec["catalog_revision"] != request["catalog"]["revision"]:
        _issue(blocked, "catalog_revision_mismatch", "/catalog/revision")
    age = (now - _timestamp(report["created_at"], "/hardware/created_at")).total_seconds()
    if age > 600 or age < -60:
        _issue(missing, "hardware_stale" if age > 600 else "hardware_in_future", "/hardware/created_at")
    dataset = request["catalog"]["dataset"]
    if rec["workload"] != "inference":
        _issue(blocked, "training_mapping_unagreed", "/recommendation_request/workload")
        if dataset is None:
            _issue(missing, "dataset_missing", "/catalog/dataset")
        elif dataset["revision"] != rec.get("dataset_revision"):
            _issue(blocked, "dataset_revision_mismatch", "/catalog/dataset/revision")
    elif dataset is not None:
        _issue(blocked, "inference_dataset_not_allowed", "/catalog/dataset")
    if response["status"] != "ready":
        collection = missing if response["status"] == "needs_information" else blocked
        _issue(collection, "recommendation_" + response["status"], "/recommendation_response/status")
    else:
        selected = response["selected"]
        _choices(rec, response, blocked, missing)
        operating_system, architecture = _target(report, rec, selected, blocked, missing, now)
        for index, alternative in enumerate(response["alternatives"]):
            _target(report, rec, alternative, blocked, missing, now,
                    choice_field="/recommendation_response/alternatives/" + str(index))
        _manifest(request, selected, operating_system, architecture, blocked, missing)
        _model_layout(request, selected, blocked, missing)
        _runtime_environment(request, selected, architecture, blocked, missing, now)
    if blocked or missing:
        return _result("blocked" if blocked else "needs_information", blocked + missing)
    operations, prerequisites = _recipe(request, selected)
    preview = _preview(request, selected)
    plan = {
        "schema_version": "hw03-plan-v1", "created_at": _stamp(now),
        "expires_at": _stamp(now + timedelta(seconds=1800)),
        "request": deepcopy(request), "profile": selected["runner"], "operations": operations,
        "download_bytes": sum(item["download_bytes"] for item in artifacts),
        "disk_estimate_bytes": sum(item["download_bytes"] + item["installed_bytes"] for item in artifacts),
        "free_disk_checked": False, "restart_required": False, "prerequisites": prerequisites,
        "contract_revisions": dict(CONTRACT_REVISIONS),
    }
    return _result("planned", [], plan, preview)


def verify_plan(document, expected_digest, *, now=None):
    """Check integrity and local review expiry, not authorization or current hardware."""
    now = _clock(now)
    if not isinstance(expected_digest, str) or _DIGEST.fullmatch(expected_digest) is None:
        raise PlanError("invalid_expected_digest", "/expected_digest")
    if not isinstance(document, dict) or document.get("status") != "planned" or not isinstance(document.get("plan"), dict):
        raise PlanError("invalid_plan", "/plan")
    plan = document["plan"]
    actual = canonical_digest(plan)
    if document.get("digest") != expected_digest or actual != expected_digest:
        raise PlanError("plan_digest_mismatch", "/digest")
    created = _timestamp(plan.get("created_at"), "/plan/created_at")
    expires = _timestamp(plan.get("expires_at"), "/plan/expires_at")
    if now >= expires:
        raise PlanError("plan_expired", "/plan/expires_at")
    if created > now + timedelta(seconds=60):
        raise PlanError("plan_in_future", "/plan/created_at")
    if "request" not in plan:
        raise PlanError("invalid_plan", "/plan/request")
    rebuilt = build_plan(plan["request"], now=created)
    if canonical_digest(rebuilt) != canonical_digest(document):
        raise PlanError("plan_rebuild_mismatch", "/plan")
