"""MLX job requests: the pinned profile + manifests map onto one digest-bound, fully checked request."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent.job_worker import lease_runtime, load_profiles
from compass_agent.mlx_contract import (
    JOB_MLX_REQUEST, MLX_ADAPTER, MLX_SOURCE_REVISION, build_mlx_request, check_model_files, gguf_repo,
    minimum_macos, model_checksum, model_repo, validate_mlx_request,
)
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import validate_request
from test_mlx_model_manifests import CATALOG

ROOT = Path(__file__).resolve().parents[2]
PROFILE = next(p for p in load_profiles() if p["runtime"]["backend"] == "mlx")
MANIFESTS = {m["model_id"]: m for m in json.loads(
    (ROOT / "contracts/mlx-model-manifests.json").read_text(encoding="utf-8"))["manifests"]}
SETTINGS = SimpleNamespace(seed=1, run_timeout_seconds=600, log_limit_bytes=1024 * 1024)


def lease_model(model_id="qwen3-0-6b-mlx"):
    entry = MANIFESTS[model_id]
    return {"model_id": model_id, "revision": entry["revision"],
            "source": "https://huggingface.co/{}/tree/{}".format(entry["repo"], entry["revision"]),
            "checksum": model_checksum(entry["repo"], entry["revision"], entry["files"]),
            "size_bytes": sum(item["size_bytes"] for item in entry["files"]), "format": "mlx",
            "license": "apache-2.0", "gated": False, "files": copy.deepcopy(entry["files"])}


def request(**parameters):
    supplied = {"prompt": "Explain a GPU.", "max_tokens": 64, **parameters}
    return build_mlx_request(lease_runtime(PROFILE), lease_model(), supplied, 2048, ("macos", "aarch64"), SETTINGS)


def test_agent_checksum_rule_matches_the_catalog_records():
    for model_id, repo, revision, _, checksum, size in CATALOG:
        entry = MANIFESTS[model_id]
        assert (entry["repo"], entry["revision"]) == (repo, revision)
        assert model_checksum(repo, revision, entry["files"]) == checksum
        check_model_files(repo, revision, entry["files"], size, checksum)


def test_a_self_consistent_file_list_must_still_be_loadable_by_mlx_lm():
    """config.json plus top-level weights; a discovered list without them is refused before any download."""
    repo, revision = "test-only/discovered-8bit", "d" * 40
    for paths in (["model.safetensors", "tokenizer.json"], ["config.json", "tokenizer.json"],
                  ["config.json", "weights/model.safetensors"]):
        files = [{"path": path, "source": f"https://huggingface.co/{repo}/resolve/{revision}/{path}",
                  "checksum": "sha256:" + "a" * 64, "size_bytes": 1} for path in paths]
        with pytest.raises(PlanError, match="^invalid_model_files$"):
            check_model_files(repo, revision, files, len(files), model_checksum(repo, revision, files))


@pytest.mark.parametrize("source,repo", [
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/qwen2.5-0.5b-instruct-q8_0.gguf",
     "Qwen/Qwen2.5-0.5B-Instruct-GGUF"),
    ("https://huggingface.co/ggml-org/models/resolve/" + "a" * 40 + "/tinyllamas/stories260K.gguf", "ggml-org/models"),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/q8_0.gguf", None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "b" * 40 + "/q8_0.gguf", None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/" + "a" * 40, None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/q8_0.safetensors", None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/../q8_0.gguf", None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/.hidden.gguf", None),
    ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/q8_0.gguf?download=1", None),
    ("https://hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/" + "a" * 40 + "/q8_0.gguf", None),
    ("https://huggingface.co/Qwen/resolve/" + "a" * 40 + "/q8_0.gguf", None),
    (None, None),
])
def test_gguf_source_is_a_revision_pinned_huggingface_file(source, repo):
    assert gguf_repo(source, "a" * 40) == repo


def test_profile_maps_to_a_valid_mlx_request_bound_by_its_digest():
    spec = request()
    digest = validate_request(spec)
    assert digest == validate_mlx_request(spec)
    assert (spec["schema_version"], spec["adapter"], spec["scope"]) == (JOB_MLX_REQUEST, MLX_ADAPTER, "server_job_lease")
    assert spec["runtime_artifact"]["name"] == "cpython" and spec["runtime_artifact"]["version"] == "3.13.18"
    assert spec["runtime_artifact"]["checksum"] == PROFILE["artifact"]["checksum"]
    assert spec["runtime_environment"]["entrypoint"] == "python/bin/python3.13"
    assert spec["python_environment"] == {"kind": "python_wheels", "python_version": "3.13.18", "abi": "cp313",
                                          "platform_tag": "macosx_26_0_arm64", "dependencies_complete": True}
    assert spec["accelerator"] == PROFILE["accelerator"]
    assert spec["build"]["source_revision"] == MLX_SOURCE_REVISION == PROFILE["runtime"]["source_revision"]
    names = [wheel["name"] for wheel in spec["runtime_extras"]]
    assert len(names) == 38 and len(set(names)) == 38 and {"mlx", "mlx-lm", "mlx-metal"} <= set(names)
    for wheel, pinned in zip(spec["runtime_extras"], PROFILE["extra_artifacts"]):
        assert (wheel["source"], wheel["checksum"], wheel["download_bytes"]) == (
            pinned["source"], pinned["checksum"], pinned["download_bytes"])
    assert spec["model"]["repo"] == "mlx-community/Qwen3-0.6B-8bit" and len(spec["model"]["files"]) == 9
    assert "threads" not in spec["parameters"]
    changed = copy.deepcopy(spec)
    changed["parameters"]["prompt"] = "Something else"
    assert validate_request(changed) != digest


def test_wheel_platform_tags_set_the_macos_floor():
    assert minimum_macos(item["source"] for item in PROFILE["extra_artifacts"]) == (26, 0)
    assert minimum_macos([]) == (11, 0)


def _set(spec, path, value):
    node = spec
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value


@pytest.mark.parametrize("path,value,code", [
    (("model", "files", 0, "checksum"), "sha256:" + "0" * 64, "model_checksum_mismatch"),
    (("model", "files", 0, "size_bytes"), 708, "model_size_mismatch"),
    (("model", "files", 0, "path"), "zzz.json", "invalid_model_files"),  # order broken
    (("model", "files", 0, "path"), "../added_tokens.json", "invalid_model_files"),
    (("model", "files", 0, "source"), "https://huggingface.co/other/repo/resolve/" + "a" * 40 + "/added_tokens.json",
     "invalid_model_files"),
    (("model", "source"), "https://huggingface.co/mlx-community/Qwen3-0.6B-8bit/tree/main", "invalid_model_source"),
    (("model", "repo"), "mlx-community/Other", "invalid_model_source"),
    (("runtime_artifact", "version"), "3.12.1", "invalid_python_runtime"),
    (("runtime_environment", "entrypoint"), "python/bin/python3", "invalid_python_runtime"),
    (("python_environment", "platform_tag"), "macosx_14_0_arm64", "wheel_platform_mismatch"),
    (("runtime_extras", 0, "name"), "annotated-types", "invalid_wheel_artifact"),
    (("runtime_extras", 0, "installed_bytes"), 1, "invalid_wheel_artifact"),
    (("runtime_extras", 1, "source"), "https://example.org/annotated_types-0.8.0-py3-none-any.whl",
     "invalid_wheel_source"),
    (("accelerator", "device"), "MTL0", "invalid_runner_request"),
    (("accelerator", "backend"), "metal", "invalid_runner_request"),
    (("build", "source_revision"), "0" * 40, "invalid_runner_request"),
    (("parameters", "max_tokens"), 2048, "invalid_runner_request"),
    (("parameters", "threads"), 4, "invalid_runner_request"),
    (("model", "gated"), True, "invalid_runner_request"),
])
def test_unpinned_or_inconsistent_requests_are_rejected(path, value, code):
    spec = request()
    _set(spec, path, value)
    with pytest.raises(PlanError) as caught:
        validate_request(spec)
    assert caught.value.code == code


def test_generation_must_fit_the_context_and_prompt_has_no_nul():
    with pytest.raises(PlanError, match="generation_exceeds_context"):
        validate_request(build_mlx_request(lease_runtime(PROFILE), lease_model(), {"prompt": "x", "max_tokens": 1024},
                                           1024, ("macos", "aarch64"), SETTINGS))
    with pytest.raises(PlanError, match="invalid_prompt"):
        validate_request(request(prompt="a\x00b"))


def test_linux_wheels_or_a_duplicate_or_missing_mlx_lm_are_rejected():
    spec = request()
    linux = spec["runtime_extras"][7]
    assert linux["name"] == "hf-xet"
    linux["source"] = linux["source"].replace("macosx_11_0_arm64", "manylinux_2_28_x86_64")
    with pytest.raises(PlanError, match="unsupported_wheel_platform"):
        validate_request(spec)
    spec = request()
    spec["runtime_extras"][1] = dict(spec["runtime_extras"][0], id="wheel-1")
    with pytest.raises(PlanError, match="duplicate_wheel"):
        validate_request(spec)
    spec = request()
    spec["runtime_extras"] = [dict(wheel, id=f"wheel-{index}") for index, wheel in enumerate(
        item for item in spec["runtime_extras"] if item["name"] != "mlx-lm")]
    with pytest.raises(PlanError, match="invalid_wheel_artifact"):
        validate_request(spec)


def test_model_repo_needs_the_pinned_tree_url():
    assert model_repo("https://huggingface.co/a/b/tree/" + "c" * 40, "c" * 40) == "a/b"
    assert model_repo("https://huggingface.co/a/b/tree/" + "c" * 40, "d" * 40) is None
    assert model_repo("https://huggingface.co/a/b/resolve/" + "c" * 40, "c" * 40) is None
    assert model_repo(None, "c" * 40) is None
