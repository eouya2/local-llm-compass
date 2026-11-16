"""D4 runtime table v2: schema, runner pin parity, cited evidence and exact platform selection."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.job_worker import build_request, lease_runtime, select_profile
from compass_agent.planning_validation import StrictValidator, load_json
from compass_agent.runner_contract import SOURCE_REVISION, request_schema, validate_request

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "contracts/runtime-profiles.json"
SCHEMA = ROOT / "contracts/runtime-profiles.schema.json"
CPU_INDEX, METAL_INDEX, CUDA_INDEX, MLX_INDEX = 2, 3, 5, 9
TRAINING_PROFILE_ID = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64"
AARCH64_TRAINING_PROFILE_ID = "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64"


def table():
    return load_json(TABLE)


def schema_errors(document):
    schema = load_json(SCHEMA)
    Draft202012Validator.check_schema(schema)
    return list(StrictValidator(schema, format_checker=FormatChecker()).iter_errors(document))


def hw01_enum(definition):
    hardware = load_json(ROOT / "contracts/hardware-capability.schema.json")
    return set(hardware["$defs"][definition]["allOf"][1]["properties"]["value"]["enum"])


def select(profiles, report):
    """Reference CPU selection: exact HW-01 values; no wildcard, nearest-match or default profile."""
    key = {"os": report["system"]["os"]["value"],
           "architecture": report["system"]["architecture"]["value"]}
    matches = [profile for profile in profiles if profile["platform"] == key and profile["accelerator"] is None]
    return matches[0] if matches else None


def plan_change(profile):
    """Reference projection of one profile into a backend PlanChange item."""
    # A python-wheels runtime is still one user-level package install in a plan.
    kind = "package" if profile["runtime"]["kind"] == "python-wheels" else profile["runtime"]["kind"]
    return {"kind": kind, "name": profile["runtime"]["name"],
            "version": profile["runtime"]["version"],
            "download_bytes": profile["artifact"]["download_bytes"]
            + sum(item["download_bytes"] for item in profile["extra_artifacts"]),
            "privilege": profile["privilege"], "description": profile["description"]}


def resolve(document, pointer):
    node = document
    for part in pointer.split("/")[1:]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def objects(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from objects(value)


def test_table_is_schema_valid_with_format_checking():
    checker = FormatChecker()
    assert {"uri", "date-time", "json-pointer"} <= checker.checkers.keys()
    assert not checker.conforms("not a uri", "uri")
    assert not checker.conforms("hosts/x", "json-pointer")
    document = table()
    assert document["schema_version"] == "runtime-profiles-v2"
    assert schema_errors(document) == []


def test_profile_indexes_used_below():
    profiles = table()["profiles"]
    assert profiles[CPU_INDEX]["accelerator"] is None
    assert profiles[METAL_INDEX]["accelerator"]["backend"] == "metal"
    assert profiles[CUDA_INDEX]["extra_artifacts"]
    assert profiles[MLX_INDEX]["accelerator"]["backend"] == "mlx"


@pytest.mark.parametrize("index, path, value", [
    (CPU_INDEX, ("artifact", "source"),
     "http://github.com/ggml-org/llama.cpp/releases/download/b12110/x.tar.gz"),
    (CPU_INDEX, ("artifact", "source"), "https://example.com/llama-b12110-bin-macos-arm64.tar.gz"),
    (CPU_INDEX, ("artifact", "checksum"), "sha256:" + "A" * 64),
    (CPU_INDEX, ("artifact", "download_bytes"), 1.0),
    (CPU_INDEX, ("artifact", "installed_bytes"), 0),
    (CPU_INDEX, ("platform", "os"), "windows"),
    (CPU_INDEX, ("platform", "os"), None),
    (CPU_INDEX, ("platform", "architecture"), "any"),
    (CPU_INDEX, ("runtime", "backend"), "metal"),
    (CPU_INDEX, ("runtime", "backend"), "rocm"),
    (CPU_INDEX, ("accelerator",), {"backend": "cuda", "vendors": ["nvidia"], "execution_contexts": ["native_host"],
                                   "min_driver_version": None, "device": "CUDA0"}),
    (CPU_INDEX, ("extra_artifacts",), [{"role": "cuda_runtime", "source": "https://github.com/ggml-org/llama.cpp/"
                                        "releases/download/b12110/cudart-x.tar.gz", "checksum": "sha256:" + "a" * 64,
                                        "download_bytes": 1, "installed_bytes": 1, "format": "tar.gz"}]),
    (CPU_INDEX, ("privilege",), "administrator"),
    (CPU_INDEX, ("entrypoint",), "/llama-b12110/llama-completion"),
    (CPU_INDEX, ("entrypoint",), "llama-b12110/../llama-completion"),
    (CPU_INDEX, ("description",), " "),
    (CPU_INDEX, ("license", "spdx_id"), "BSD-3-Clause"),
    (CPU_INDEX, ("license", "url"), "not a uri"),
    (CPU_INDEX, ("verified", 0, "pointer"), "hosts/dgx_spark_linux_aarch64"),
    (CPU_INDEX, ("verified", 0, "recorded_at"), "2026-11-13T03:31:22"),
    (CPU_INDEX, ("verified", 0, "evidence"), "/tmp/evidence.json"),
    (CPU_INDEX, ("verified", 0, "kind"), "developer_gpu_smoke"),
    (CPU_INDEX, ("unexpected",), True),
    (METAL_INDEX, ("accelerator",), None),
    (METAL_INDEX, ("accelerator", "backend"), "cuda"),
    (METAL_INDEX, ("accelerator", "device"), "CUDA0"),
    (METAL_INDEX, ("accelerator", "vendors"), []),
    (METAL_INDEX, ("accelerator", "vendors"), ["apple", "apple"]),
    (METAL_INDEX, ("accelerator", "execution_contexts"), ["bare_metal"]),
    (METAL_INDEX, ("accelerator", "min_driver_version"), "latest"),
    (METAL_INDEX, ("platform", "os"), "linux"),
    (METAL_INDEX, ("accelerator", "unexpected"), True),
    (CUDA_INDEX, ("accelerator", "device"), "Vulkan0"),
    (CUDA_INDEX, ("platform", "os"), "macos"),
    (CUDA_INDEX, ("extra_artifacts", 0, "role"), "driver"),
    (CUDA_INDEX, ("extra_artifacts", 0, "source"), "https://developer.download.nvidia.com/cudart.tar.gz"),
    (CUDA_INDEX, ("extra_artifacts", 0, "installed_bytes"), 0),
    (CUDA_INDEX, ("extra_artifacts", 0, "format"), "zip"),
    (CUDA_INDEX, ("extra_artifacts", 0), {"role": "python_wheel", "source": "https://files.pythonhosted.org/packages/"
                                          "aa/bb/" + "c" * 60 + "/x-1.0-py3-none-any.whl",
                                          "checksum": "sha256:" + "a" * 64, "download_bytes": 1,
                                          "installed_bytes": 1, "format": "wheel"}),
    (MLX_INDEX, ("platform", "os"), "linux"),
    (MLX_INDEX, ("runtime", "kind"), "package"),
    (MLX_INDEX, ("license", "spdx_id"), "BSD-3-Clause"),
    (MLX_INDEX, ("runtime", "name"), "llama.cpp"),
    (MLX_INDEX, ("runtime", "version"), "b12110"),
    (MLX_INDEX, ("accelerator", "device"), "MTL0"),
    (MLX_INDEX, ("accelerator", "backend"), "metal"),
    (MLX_INDEX, ("artifact", "source"),
     "https://github.com/ggml-org/llama.cpp/releases/download/b12110/llama-b12110-bin-macos-arm64.tar.gz"),
    (MLX_INDEX, ("extra_artifacts",), []),
    (MLX_INDEX, ("extra_artifacts", 0, "role"), "cuda_runtime"),
    (MLX_INDEX, ("extra_artifacts", 0, "format"), "tar.gz"),
    (MLX_INDEX, ("extra_artifacts", 0, "source"), "https://files.pythonhosted.org/packages/source/m/mlx-lm/"
                                                  "mlx_lm-0.32.2.tar.gz"),
    (MLX_INDEX, ("extra_artifacts", 0, "source"), "https://example.org/mlx_lm-0.32.2-py3-none-any.whl"),
    (MLX_INDEX, ("entrypoint",), "python/bin/pip"),
])
def test_schema_rejects_invalid_profiles(index, path, value):
    document = deepcopy(table())
    node = document["profiles"][index]
    if path[0] == "verified" and not node["verified"]:
        node["verified"] = deepcopy(table()["profiles"][0]["verified"])
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert schema_errors(document)


def test_ids_platforms_and_gpu_keys_are_unique_hw01_values():
    profiles = table()["profiles"]
    assert len({profile["id"] for profile in profiles}) == len(profiles)
    platforms = [(p["platform"]["os"], p["platform"]["architecture"]) for p in profiles]
    cpu = [key for key, p in zip(platforms, profiles) if p["accelerator"] is None]
    assert len(set(cpu)) == len(cpu) == len(set(platforms))  # exactly one CPU profile per platform
    gpu = [(*key, p["runtime"]["name"], p["runtime"]["backend"], p["accelerator"]["min_driver_version"])
           for key, p in zip(platforms, profiles) if p["accelerator"] is not None]
    assert len(set(gpu)) == len(gpu)
    assert {os_name for os_name, _ in platforms} <= hw01_enum("osFact")
    assert {arch for _, arch in platforms} <= hw01_enum("archFact")
    contexts = {item["execution_context"] for p in profiles for item in p["verified"]}
    contexts |= {context for p in profiles if p["accelerator"] for context in p["accelerator"]["execution_contexts"]}
    assert contexts <= hw01_enum("contextFact")
    vendors = {vendor for p in profiles if p["accelerator"] for vendor in p["accelerator"]["vendors"]}
    assert vendors <= hw01_enum("vendorFact")
    for profile in profiles:
        assert profile["runtime"]["backend"] == (profile["accelerator"] or {"backend": "cpu"})["backend"]


def test_gpu_profiles_cover_the_planned_platforms():
    gpu = {p["id"]: p for p in table()["profiles"] if p["accelerator"]}
    assert set(gpu) == {
        "llama-cpp-b12110-metal-macos-aarch64", "llama-cpp-b12110-cuda13-linux-aarch64",
        "llama-cpp-b12110-cuda13-linux-x86-64", "llama-cpp-b12110-cuda12-linux-x86-64",
        "llama-cpp-b12110-vulkan-linux-x86-64", "llama-cpp-b12110-vulkan-linux-aarch64",
        "mlx-lm-0-32-2-macos-aarch64", TRAINING_PROFILE_ID, AARCH64_TRAINING_PROFILE_ID}
    metal = gpu["llama-cpp-b12110-metal-macos-aarch64"]
    cpu = table()["profiles"][0]
    assert metal["artifact"] == cpu["artifact"]  # one macOS build serves CPU and Metal
    for profile in gpu.values():
        backend = profile["accelerator"]["backend"]
        assert bool(profile["extra_artifacts"]) == (backend in ("cuda", "mlx"))
        if backend == "cuda" and profile["runtime"]["name"] == "llama.cpp":
            assert all("/cudart-llama-b12110-bin-" in item["source"] for item in profile["extra_artifacts"])


def training_profile(profile_id=TRAINING_PROFILE_ID):
    return next(p for p in table()["profiles"] if p["id"] == profile_id)


def test_packaged_runtime_table_is_byte_identical():
    assert TABLE.read_bytes() == (ROOT / "agent/src/compass_agent/plan_contracts/runtime-profiles.json").read_bytes()


def test_training_profile_has_fixed_identity_and_wheel_roles():
    profile = training_profile()
    assert profile["runtime"] == {
        "kind": "python-wheels", "name": "pytorch", "backend": "cuda",
        "version": "2.9.1+cu130", "source_revision": "d38164a545b4a4e4e0cf73ce67173f70574890b6",
    }
    assert profile["platform"] == {"os": "linux", "architecture": "x86_64"}
    assert profile["license"]["spdx_id"] == "BSD-3-Clause"
    assert profile["accelerator"] == {
        "backend": "cuda", "vendors": ["nvidia"], "execution_contexts": ["native_host", "wsl"],
        "min_driver_version": "580.65.06", "device": "CUDA0",
    }
    assert "-x86_64-unknown-linux-gnu-install_only.tar.gz" in profile["artifact"]["source"]
    assert profile["extra_artifacts"]
    assert len(profile["extra_artifacts"]) == 58
    assert all(item["role"] == "python_wheel" and item["format"] == "wheel"
               for item in profile["extra_artifacts"])
    assert sum(item["download_bytes"] for item in profile["extra_artifacts"]) == 2_827_989_649
    assert sum(item["installed_bytes"] for item in profile["extra_artifacts"]) == 4_915_235_344
    assert profile["verified"] == []  # no product GPU training measurements yet
    llama_cuda = table()["profiles"][CUDA_INDEX]
    assert llama_cuda["runtime"]["backend"] == profile["runtime"]["backend"]
    assert llama_cuda["runtime"]["name"] != profile["runtime"]["name"]


def test_aarch64_training_profile_is_the_same_recipe_with_its_own_closure():
    x86, arm = training_profile(), training_profile(AARCH64_TRAINING_PROFILE_ID)
    assert arm["runtime"] == x86["runtime"] and arm["license"] == x86["license"]
    assert arm["platform"] == {"os": "linux", "architecture": "aarch64"}
    assert arm["accelerator"] == {**x86["accelerator"], "execution_contexts": ["native_host"]}
    assert arm["artifact"]["source"].endswith("-aarch64-unknown-linux-gnu-install_only.tar.gz")
    assert arm["artifact"]["checksum"] == (
        "sha256:d25a65036d5e149db902fa52ad65878d0c00e9301360ec197832f99063087e9e")
    assert len(arm["extra_artifacts"]) == 58
    assert sum(item["download_bytes"] for item in arm["extra_artifacts"]) == 2_898_682_568
    assert sum(item["installed_bytes"] for item in arm["extra_artifacts"]) == 4_653_039_033
    # Same distributions and versions; only platform-specific files differ, never an x86_64 wheel.
    def names(profile):
        return sorted(item["source"].rsplit("/", 1)[-1].split("-")[:2] for item in profile["extra_artifacts"])
    assert names(arm) == names(x86)
    assert not any("x86_64" in item["source"] for item in arm["extra_artifacts"])
    assert not set(item["checksum"] for item in arm["extra_artifacts"] if not item["source"].endswith("any.whl")) & set(
        item["checksum"] for item in x86["extra_artifacts"])
    assert arm["verified"] == []


@pytest.mark.parametrize("change", ["x86_python", "x86_torch", "wsl", "platform"])
def test_schema_never_mixes_the_two_training_profiles(change):
    x86, profile = training_profile(), deepcopy(training_profile(AARCH64_TRAINING_PROFILE_ID))
    if change == "x86_python":
        profile["artifact"] = x86["artifact"]
    elif change == "x86_torch":
        index = next(i for i, item in enumerate(profile["extra_artifacts"]) if "/torch-2.9.1" in item["source"])
        profile["extra_artifacts"][index] = next(item for item in x86["extra_artifacts"]
                                                 if "/torch-2.9.1" in item["source"])
    elif change == "wsl":
        profile["accelerator"]["execution_contexts"] = ["native_host", "wsl"]
    else:
        profile["platform"]["architecture"] = "x86_64"
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [deepcopy(training_profile(
        AARCH64_TRAINING_PROFILE_ID))]}) == []
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]})


@pytest.mark.parametrize("path, value", [
    (("runtime", "source_revision"), "a" * 40),
    (("id",), "pytorch-unpinned"),
    (("runtime", "kind"), "package"),
    (("runtime", "name"), "torch"),
    (("runtime", "version"), "2.9.1"),
    (("runtime", "version"), "2.9.1+cu128"),
    (("runtime", "backend"), "cpu"),
    (("platform", "os"), "macos"),
    (("platform", "architecture"), "aarch64"),
    (("accelerator", "vendors"), ["amd"]),
    (("accelerator", "execution_contexts"), ["container"]),
    (("accelerator", "min_driver_version"), "570.26"),
    (("accelerator", "device"), "gpu"),
    (("license", "spdx_id"), "MIT"),
    (("entrypoint",), "python/bin/pip"),
    (("artifact", "source"), "https://example.org/python.tar.gz"),
    (("extra_artifacts",), []),
    (("extra_artifacts", 0, "role"), "cuda_runtime"),
    (("extra_artifacts", 0, "format"), "tar.gz"),
    (("extra_artifacts", 0, "source"), "https://download.pytorch.org/whl/cu128/torch.whl"),
    (("extra_artifacts", 0, "source"), "https://example.org/torch-2.9.1.whl"),
])
def test_schema_rejects_invalid_training_profile(path, value):
    profile = deepcopy(training_profile())
    node = profile
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]})


@pytest.mark.parametrize("host", ["download.pytorch.org", "download-r2.pytorch.org"])
@pytest.mark.parametrize("encoded_plus", ["%2B", "%2b"])
def test_schema_accepts_official_encoded_torch_wheel(host, encoded_plus):
    profile = deepcopy(training_profile())
    torch = next(item for item in profile["extra_artifacts"] if "/torch-2.9.1" in item["source"])
    torch["source"] = (
        f"https://{host}/whl/cu130/torch-2.9.1{encoded_plus}cu130-cp313-cp313-manylinux_2_28_x86_64.whl"
    )
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]}) == []


@pytest.mark.parametrize("replacement", [
    "https://download.pytorch.org/whl/cu130/torch-2.9.1+cu130-cp313-cp313-manylinux_2_28_x86_64.whl",
    "https://download.pytorch.org/whl/cu129/torch-2.9.1%2Bcu130-cp313-cp313-manylinux_2_28_x86_64.whl",
    "https://download.pytorch.org/whl/cu130/torch-2.9.2%2Bcu130-cp313-cp313-manylinux_2_28_x86_64.whl",
    "https://download.pytorch.org/whl/cu130/torch-2.9.1%2Bcu130-cp313-cp313-manylinux_2_28_aarch64.whl",
    "https://download.pytorch.org.evil.example/whl/cu130/torch-2.9.1%2Bcu130-cp313-cp313-manylinux_2_28_x86_64.whl",
])
def test_schema_rejects_unpinned_torch_wheel_source(replacement):
    profile = deepcopy(training_profile())
    torch = next(item for item in profile["extra_artifacts"] if "/torch-2.9.1" in item["source"])
    torch["source"] = replacement
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]})


def test_schema_requires_exactly_one_official_torch_wheel():
    profile = deepcopy(training_profile())
    torch = next(item for item in profile["extra_artifacts"] if "/torch-2.9.1" in item["source"])
    profile["extra_artifacts"].remove(torch)
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]})
    profile["extra_artifacts"].extend([torch, deepcopy(torch)])
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]})


@pytest.mark.parametrize("separator", ["+", "%2B", "%2b"])
def test_schema_accepts_standalone_linux_interpreter_version(separator):
    profile = deepcopy(training_profile())
    profile["artifact"]["source"] = (
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
        f"cpython-3.13.18{separator}20261110-x86_64-unknown-linux-gnu-install_only.tar.gz"
    )
    assert schema_errors({"schema_version": "runtime-profiles-v2", "profiles": [profile]}) == []


def llama_profiles():
    return [p for p in table()["profiles"] if p["runtime"]["kind"] == "package"]


def examples():
    found = {}
    for path in sorted((ROOT / "agent/examples").glob("*-smoke-*.json")):
        request = load_json(path)
        validate_request(request)
        runtime = request["runtime_artifact"]
        backend = request["accelerator"]["backend"] if "accelerator" in request else "cpu"
        key = (runtime["os"], runtime["architecture"], backend, runtime["checksum"])
        assert key not in found
        found[key] = path, request
    return found


def test_profiles_and_runner_pins_agree():
    found = examples()
    profiles = {(p["platform"]["os"], p["platform"]["architecture"], p["runtime"]["backend"],
                 p["artifact"]["checksum"]): p for p in llama_profiles()}
    assert profiles.keys() == found.keys()
    for key, profile in profiles.items():
        path, request = found[key]
        gpu = profile["accelerator"] is not None
        runtime_rules = request_schema(gpu)["properties"]["runtime_artifact"]["allOf"][1]["properties"]
        runtime = request["runtime_artifact"]
        assert request["schema_version"] == ("development-gpu-run-v1" if gpu else "development-cpu-run-v1")
        assert profile["runtime"]["kind"] == runtime["kind"] == runtime_rules["kind"]["const"]
        assert profile["runtime"]["name"] == runtime["name"] == runtime_rules["name"]["const"]
        assert profile["runtime"]["version"] == runtime["version"] == runtime_rules["version"]["const"]
        assert profile["runtime"]["source_revision"] == SOURCE_REVISION
        assert request["build"]["source_revision"] == SOURCE_REVISION
        for field in ("source", "checksum", "download_bytes", "installed_bytes"):
            assert profile["artifact"][field] == runtime[field], (key, field)
        extras = request.get("runtime_extras", [])
        assert len(extras) == len(profile["extra_artifacts"])
        for extra, pinned in zip(extras, profile["extra_artifacts"]):
            for field in ("source", "checksum", "download_bytes", "installed_bytes"):
                assert pinned[field] == extra[field], (key, field)
        if gpu:
            assert request["accelerator"] == profile["accelerator"]
        assert runtime["format"] == "archive"
        assert profile["entrypoint"] == request["runtime_environment"]["entrypoint"]
        assert request["runtime_environment"]["prebuilt"] is True
        assert profile["license"]["spdx_id"] == runtime["license"]
        assert profile["license"]["url"].endswith("/blob/" + runtime["version"] + "/LICENSE")
        cited = {item["request"] for item in profile["verified"]}
        assert cited <= {path.relative_to(ROOT).as_posix()}


def test_job_requests_built_from_every_profile_are_valid_runner_requests():
    settings = type("Settings", (), {"threads": 4, "seed": 1, "run_timeout_seconds": 60,
                                     "log_limit_bytes": 1024 * 1024})()
    model = {"model_id": "m", "revision": "a" * 40, "source": "https://example.org/m.gguf",
             "checksum": "sha256:" + "b" * 64, "size_bytes": 1024, "format": "gguf", "license": "MIT",
             "gated": False}
    for profile in llama_profiles():
        platform = (profile["platform"]["os"], profile["platform"]["architecture"])
        spec = build_request(lease_runtime(profile), model, {"prompt": "hi", "max_tokens": 8}, 256, platform,
                             settings)
        validate_request(spec)
        assert ("accelerator" in spec) == (profile["accelerator"] is not None)
        assert len(spec.get("runtime_extras", [])) == len(profile["extra_artifacts"])


def test_verified_entries_cite_matching_repository_evidence():
    for profile in table()["profiles"]:
        platform = profile["platform"]
        for item in profile["verified"]:
            request = load_json(ROOT / item["request"])
            assert request["runtime_artifact"]["checksum"] == profile["artifact"]["checksum"]
            assert (item["kind"] == "developer_gpu_smoke") == (profile["accelerator"] is not None)
            if profile["accelerator"] is not None:
                assert request["accelerator"] == profile["accelerator"]
            document = load_json(ROOT / item["evidence"])
            assert document["recorded_at"] == item["recorded_at"]
            record = resolve(document, item["pointer"])
            nodes = list(objects(record))
            values = {json.dumps(value) for node in nodes for value in node.values()}
            assert json.dumps(item["request"]) in values
            assert json.dumps(profile["artifact"]["checksum"]) in values
            assert any(node.get("os") == platform["os"]
                       and node.get("architecture") == platform["architecture"] for node in nodes)
            assert any(node.get("state") == "succeeded" and node.get("returncode") == 0
                       for node in nodes)
            if profile["accelerator"] is not None:
                device = profile["accelerator"]["device"]
                assert any(node.get("device") == device and node.get("offloaded_layers") is not None
                           and node.get("offloaded_layers") == node.get("total_layers") for node in nodes)
            contexts = {node["execution_context"] for node in nodes if "execution_context" in node}
            if item["execution_context"] is None:
                assert contexts == set()
            else:
                assert contexts == {item["execution_context"]}


@pytest.mark.parametrize("report, expected", [
    ("apple-m5-max", "llama-cpp-b12110-cpu-macos-aarch64"),
    ("wsl-x86-64-amd-igpu", "llama-cpp-b12110-cpu-linux-x86-64"),
    ("dgx-spark", None),
])
def test_hw01_examples_select_exact_cpu_profile_or_none(report, expected):
    document = load_json(ROOT / "contracts/examples/hardware" / (report + ".json"))
    profile = select(table()["profiles"], document)
    assert (profile and profile["id"]) == expected
    platform = (document["system"]["os"]["value"], document["system"]["architecture"]["value"])
    agent = select_profile(table()["profiles"], platform)
    assert (agent and agent["id"]) == expected


@pytest.mark.parametrize("os_name, architecture", [
    (None, "aarch64"), ("linux", None), (None, None), ("windows", "x86_64"),
    ("other", "aarch64"), ("macos", "x86_64"), ("linux", "x86"), ("linux", "armv7l"),
    ("linux", "other"), ("Linux", "x86_64"), ("linux", "arm64"),
])
def test_unknown_or_unlisted_platform_has_no_profile(os_name, architecture):
    document = load_json(ROOT / "contracts/examples/hardware/apple-m5-max.json")
    document["system"]["os"]["value"] = os_name
    document["system"]["architecture"]["value"] = architecture
    assert select(table()["profiles"], document) is None
    assert not [p for p in table()["profiles"]
                if p["platform"] == {"os": os_name, "architecture": architecture}]
