"""Product CUDA lease/lifecycle regressions; synthetic child results are not GPU evidence."""
import copy
import json
from pathlib import Path
import stat
import threading
from types import SimpleNamespace

import pytest

from compass_agent import runner_contract
from compass_agent.cuda_training import JOB_PREFIX, CudaTrainingRunner, cleanup_cuda_training_run
from compass_agent.cuda_training_contract import (
    CUDA_REQUEST_KINDS, LOCAL_CUDA_TRAINING_REQUEST, build_cuda_training_request,
    is_cuda_training_request, request_schema, runtime_bundle_checksum, wheel_identity,
)
from compass_agent.job_worker import JobRefused, JobSettings, JobWorker, authorize, lease_runtime, load_profiles
from compass_agent.mlx_contract import model_checksum
from compass_agent.plan_contracts.cuda_training_contract import PROFILE_AARCH64, PROFILE_X86_64, PROFILES
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import validate_request
from test_training import dataset_bytes

ROOT = Path(__file__).resolve().parents[2]


def lease(profile_id=PROFILE_X86_64, model_id="qwen3-0-6b-cuda-training"):
    profile = next(item for item in load_profiles() if item["id"] == profile_id)
    manifests = json.loads((ROOT / "contracts/torch-model-manifests.json").read_text())["manifests"]
    pinned = next(entry for entry in manifests if entry["model_id"] == model_id)
    repo, revision, files = pinned["repo"], pinned["revision"], pinned["files"]
    _, metadata = dataset_bytes()
    metadata["revision"] = "8b8c774e0110466b88b4af04fe79f179c06ca612"
    dataset = {key: metadata[key] for key in ("dataset_id", "revision", "license", "checksum")}
    model = {"model_id": model_id, "revision": revision,
        "source": f"https://huggingface.co/{repo}/tree/{revision}", "files": files,
        "checksum": model_checksum(repo, revision, files), "size_bytes": sum(f["size_bytes"] for f in files),
        "license": "Apache-2.0", "gated": False, "format": "safetensors-snapshot"}
    configuration = {"schema_version": "config-v1", "backend": "pytorch", "backend_version": "2.9.1+cu130",
        "model_id": model["model_id"], "model_revision": revision, "workload": "lora", "context_length": 512,
        "batch_size": 2, "quantization": "bf16", "training": {"dataset_revision": dataset["revision"],
        "lora_rank": 8, "num_layers": 8, "iters": 120, "max_seq_length": 512}}
    return {"runtime": lease_runtime(profile), "model": model,
        "dataset_manifest": {key: metadata[key] for key in ("manifest_checksum", "manifest_size_bytes", "files")},
        "job": {"configuration": configuration, "dataset": dataset, "input": None}}


def request(monkeypatch, profile_id=PROFILE_X86_64):
    platform = ("linux", PROFILES[profile_id]["architecture"])
    monkeypatch.setattr(runner_contract, "native_platform", lambda: platform)
    return authorize(lease(profile_id), load_profiles(), platform, JobSettings())


@pytest.mark.parametrize("size", ["1-7b", "4b", "8b"])
@pytest.mark.parametrize("workload,quantization", [("lora", "bf16"), ("qlora", "nf4")])
def test_spark_models_only_allow_the_pinned_shards_on_arm(monkeypatch, size, workload, quantization):
    value = lease(PROFILE_AARCH64, f"qwen3-{size}-cuda-training")
    value["job"]["configuration"].update(workload=workload, quantization=quantization)
    platform = ("linux", "aarch64")
    monkeypatch.setattr(runner_contract, "native_platform", lambda: platform)
    spec, digest = authorize(value, load_profiles(), platform, JobSettings())
    assert validate_request(spec) == digest
    altered = copy.deepcopy(spec)
    altered["model"]["files"][0]["checksum"] = "sha256:" + "0" * 64
    with pytest.raises(PlanError, match="invalid_model_source"):
        validate_request(altered)
    cross = build_cuda_training_request(lease()["runtime"], value["model"], spec["training"], 512,
                                        ("linux", "x86_64"), JobSettings(), quantization)
    with pytest.raises(PlanError, match="invalid_model_source"):
        validate_request(cross)


@pytest.mark.parametrize("profile_id", [PROFILE_X86_64, PROFILE_AARCH64])
def test_cuda_profile_request_uses_pytorch_not_mlx(monkeypatch, profile_id):
    architecture = PROFILES[profile_id]["architecture"]
    spec, digest = request(monkeypatch, profile_id)
    assert is_cuda_training_request(spec)
    assert spec["profile_id"] == profile_id
    assert "mlx" not in spec["schema_version"] and "mlx" not in spec["adapter"]
    assert spec["build"]["runtime"] == "pytorch"
    assert spec["runtime_environment"]["entrypoint"] == "python/bin/python3.13"
    assert spec["python_environment"]["platform_tag"] == "manylinux_2_28_" + architecture
    assert spec["runtime_artifact"]["architecture"] == architecture
    assert all(item["architecture"] == architecture and item["source"].endswith(("any.whl", architecture + ".whl"))
               for item in spec["runtime_extras"])
    # WSL exists only for x86_64; aarch64 (DGX Spark) is native host only.
    assert spec["accelerator"]["execution_contexts"] == (
        ["native_host", "wsl"] if architecture == "x86_64" else ["native_host"])
    assert validate_request(spec) == digest
    assert spec["bundle_checksum"] == runtime_bundle_checksum(lease(profile_id)["runtime"])


def test_profile_bundles_are_distinct_and_x86_64_identity_is_unchanged():
    x86, arm = (runtime_bundle_checksum(lease(item)["runtime"]) for item in (PROFILE_X86_64, PROFILE_AARCH64))
    # The x86_64 identity predates the aarch64 profile; generalizing must not re-pin it.
    assert x86 == "sha256:e19eb3e6e5c10f8ed932480a2abd920dc8cd810434c416dc3b112e0f22fb65ca"
    assert arm != x86
    with pytest.raises(KeyError):
        runtime_bundle_checksum(lease()["runtime"] | {"profile_id": "pytorch-unapproved"})


@pytest.mark.parametrize("profile_id", [PROFILE_X86_64, PROFILE_AARCH64])
def test_request_built_for_another_architecture_is_refused(monkeypatch, profile_id):
    other = "x86_64" if PROFILES[profile_id]["architecture"] == "aarch64" else "aarch64"
    value = lease(profile_id)
    spec = build_cuda_training_request(value["runtime"], value["model"], request(monkeypatch, profile_id)[0]["training"],
        512, ("linux", other), JobSettings(), "bf16", request_kind=LOCAL_CUDA_TRAINING_REQUEST)
    with pytest.raises(PlanError, match="runtime_bundle_mismatch"):
        validate_request(spec)


def test_runtime_of_one_profile_cannot_claim_the_other_profile_id():
    runtime = lease(PROFILE_X86_64)["runtime"] | {"profile_id": PROFILE_AARCH64}
    with pytest.raises(PlanError, match="invalid_python_runtime"):
        build_cuda_training_request(runtime, lease()["model"], {}, 512, ("linux", "aarch64"), JobSettings(), "bf16")


@pytest.mark.parametrize("profile_id", [PROFILE_X86_64, PROFILE_AARCH64])
@pytest.mark.parametrize("change", ["rank", "quantization", "seed", "profile", "cross_profile", "wheel",
                                    "cross_wheel", "dataset", "mlx", "prompt", "wsl"])
def test_cuda_recipe_and_all_runtime_pins_are_strict(monkeypatch, change, profile_id):
    spec, _ = request(monkeypatch, profile_id)
    other = PROFILE_AARCH64 if profile_id == PROFILE_X86_64 else PROFILE_X86_64
    if change == "rank":
        spec["training"]["lora_rank"] = 16
    elif change == "quantization":
        spec["quantization"] = "nf4"
    elif change == "seed":
        spec["parameters"]["seed"] = 2
    elif change == "profile":
        spec["profile_id"] = "other"
    elif change == "cross_profile":
        spec["profile_id"] = other
    elif change == "wheel":
        spec["runtime_extras"][0]["checksum"] = "sha256:" + "f" * 64
    elif change == "cross_wheel":
        # Swap in the other architecture's exact pinned torch wheel.
        pinned = next(item for item in lease(other)["runtime"]["extra_artifacts"]
                      if wheel_identity(item["source"])[0] == "torch")
        target = next(item for item in spec["runtime_extras"] if item["name"] == "torch")
        target.update({key: pinned[key] for key in ("source", "checksum", "download_bytes", "installed_bytes")})
    elif change == "wsl":
        spec["accelerator"]["execution_contexts"] = (
            ["native_host"] if profile_id == PROFILE_X86_64 else ["native_host", "wsl"])
    elif change == "dataset":
        spec["training"]["dataset"]["checksum"] = "sha256:" + "f" * 64
    elif change == "mlx":
        spec["schema_version"] = "agent-job-mlx-run-v1"
    else:
        spec["parameters"]["prompt"] = "do not run"
    with pytest.raises(PlanError):
        validate_request(spec)


def test_runtime_bundle_identity_includes_every_wheel_and_recipe():
    runtime = lease()["runtime"]
    original = runtime_bundle_checksum(runtime)
    for mutation in ("profile_id", "entrypoint", "accelerator", "extra_artifacts", "checksum"):
        value = copy.deepcopy(runtime)
        if mutation == "extra_artifacts":
            value[mutation][0]["checksum"] = "sha256:" + "b" * 64
        elif mutation == "profile_id":
            value[mutation] = PROFILE_AARCH64  # same bytes under the other profile's projection rules
        elif mutation == "accelerator":
            value[mutation]["min_driver_version"] = "999.0"
        else:
            value[mutation] += "changed"
        assert runtime_bundle_checksum(value) != original


def test_official_torch_wheel_source_has_encoded_local_version():
    source = "https://download-r2.pytorch.org/whl/cu130/torch-2.9.1%2Bcu130-cp313-cp313-manylinux_2_28_x86_64.whl"
    assert wheel_identity(source)[:2] == ("torch", "2.9.1+cu130")
    with pytest.raises(PlanError):
        wheel_identity(source.replace("download-r2.pytorch.org", "example.com"))


def test_wrong_runtime_family_cannot_borrow_llamacpp_cuda(monkeypatch):
    monkeypatch.setattr(runner_contract, "native_platform", lambda: ("linux", "x86_64"))
    value = lease()
    profile = next(item for item in load_profiles() if item["runtime"]["name"] == "llama.cpp"
                   and item["runtime"]["backend"] == "cuda" and item["platform"]["architecture"] == "x86_64")
    value["runtime"] = lease_runtime(profile)
    with pytest.raises(JobRefused, match="JOB_BACKEND_UNSUPPORTED"):
        authorize(value, load_profiles(), ("linux", "x86_64"), JobSettings())


def runner(monkeypatch, tmp_path):
    spec, digest = request(monkeypatch)
    instance = CudaTrainingRunner(spec, "runtime", ["wheel"] * len(spec["runtime_extras"]),
        ["model"] * len(spec["model"]["files"]), tmp_path, lambda name, limit: (404, {}, b""), approved_digest=digest)
    return instance


def test_cancel_before_start_never_stages_or_installs(monkeypatch, tmp_path):
    instance = runner(monkeypatch, tmp_path)
    instance.cancel()
    instance.start()
    assert instance.wait()["state"] == "cancelled"
    assert not (instance.job_dir / "runtime").exists()
    instance.close()
    cleanup_cuda_training_run(instance.job_dir)
    assert json.loads((instance.job_dir / "manifest.json").read_text())["runtime_retained"] is False


def test_cuda_environment_does_not_inherit_loader_or_credentials(monkeypatch, tmp_path):
    instance = runner(monkeypatch, tmp_path)
    instance.job_dir = tmp_path
    monkeypatch.setenv("LD_LIBRARY_PATH", "/untrusted")
    monkeypatch.setenv("HF_TOKEN", "secret")
    environment = instance._environment()
    assert "/untrusted" not in environment["LD_LIBRARY_PATH"]
    assert "HF_TOKEN" not in environment
    assert environment["BNB_CUDA_VERSION"] == "130"
    assert environment["CUDA_VISIBLE_DEVICES"] == "0"


def test_jit_cache_outlives_jobs_and_is_private_per_bundle(monkeypatch, tmp_path):
    tmp_path.chmod(0o700)
    instance = runner(monkeypatch, tmp_path)
    instance.job_dir = tmp_path / (JOB_PREFIX + "a")
    first = Path(instance._environment()["CUDA_CACHE_PATH"])
    # Outside the job directory that cleanup deletes, named by the exact bundle, owner-only.
    assert first.parent == tmp_path / "cuda-jit-cache" and not first.is_relative_to(instance.job_dir)
    assert first.name == instance.spec["bundle_checksum"].removeprefix("sha256:")
    assert stat.S_IMODE(first.stat().st_mode) == 0o700
    (first / "compiled").write_bytes(b"sass")
    instance.job_dir = tmp_path / (JOB_PREFIX + "b")
    assert Path(instance._environment()["CUDA_CACHE_PATH"]) == first and (first / "compiled").exists()
    assert int(instance._environment()["CUDA_CACHE_MAXSIZE"]) == 4 * 1024**3
    first.chmod(0o755)
    with pytest.raises(PlanError, match="invalid_workspace"):
        instance._environment()


def test_adapter_result_paths_cannot_escape_job(monkeypatch, tmp_path):
    instance = runner(monkeypatch, tmp_path)
    instance.job_dir = tmp_path
    instance._manifest = {}
    (tmp_path / "training.json").write_text(json.dumps({"metrics": {},
        "artifacts": [{"path": "../escape", "checksum": "sha256:" + "a" * 64, "size_bytes": 1}],
        "evidence": {"adapter_reload_exact_greedy_match": True}}))
    with pytest.raises(PlanError, match="training_output_invalid"):
        instance._result()


def test_shared_bundle_helper_is_packaged_byte_identically():
    assert (ROOT / "contracts/cuda_training_contract.py").read_bytes() == (
        ROOT / "agent/src/compass_agent/plan_contracts/cuda_training_contract.py").read_bytes()


def test_worker_dispatches_cuda_training_and_dataset_grant_without_mlx(monkeypatch, tmp_path):
    spec, digest = request(monkeypatch)
    calls = []
    class SyntheticCudaRunner:
        job_dir = tmp_path
        def __init__(self, request, runtime, wheels, model, jobs, fetch, *, approved_digest):
            assert request is spec and approved_digest == digest
            assert (runtime, wheels, model) == ("python", ["wheel"], ["model"])
            self.fetch = fetch
        def start(self):
            calls.append("start")
            assert self.fetch("train.jsonl", 100) == (200, {}, b"synthetic")
        def wait(self):
            calls.append("wait")
            return {"state": "succeeded"}
        def close(self):
            calls.append("close")
    monkeypatch.setattr("compass_agent.cuda_training.CudaTrainingRunner", SyntheticCudaRunner)
    worker = JobWorker.__new__(JobWorker)
    worker._executor = SimpleNamespace(jobs=tmp_path)
    worker._acquire = lambda run, request, digest: ("python", ["wheel"], ["model"], None)
    worker._progress = lambda *args: None
    worker._note = lambda run, **fields: None
    worker._attach = lambda run, runner: calls.append("attach")
    worker._client = SimpleNamespace(fetch_dataset_file=lambda *args: (
        calls.append(args) or (200, {}, b"synthetic")))
    run = SimpleNamespace(abort=threading.Event(), job_id="job", lease_id="lease")
    manifest, error, instance = worker._training(run, spec, digest)
    assert manifest["state"] == "succeeded" and error is None
    assert calls == ["attach", "start", ("job", "lease", "train.jsonl", 100), "wait", "close"]
    assert isinstance(instance, SyntheticCudaRunner)


def test_step_cancellation_reaches_process_before_install_start(monkeypatch, tmp_path):
    instance = runner(monkeypatch, tmp_path)
    calls = []
    class SyntheticProcess:
        def cancel(self):
            calls.append("cancel")
        def start(self):
            calls.append("start")
    instance.cancel()
    instance._launch(SyntheticProcess())
    assert calls == ["cancel", "start"]


def test_local_measurement_request_is_not_a_server_lease(monkeypatch, tmp_path):
    job_spec, job_digest = request(monkeypatch)
    value = lease()
    local = build_cuda_training_request(value["runtime"], value["model"], job_spec["training"], 512,
        ("linux", "x86_64"), JobSettings(), "bf16", request_kind=LOCAL_CUDA_TRAINING_REQUEST)
    local_digest = validate_request(local)
    assert local["scope"] == "local_measurement" and local_digest != job_digest
    assert CUDA_REQUEST_KINDS[local["schema_version"]][2] == "explicit_local_measurement_approval"
    instance = CudaTrainingRunner(local, "runtime", ["wheel"] * len(local["runtime_extras"]),
        ["model"] * len(local["model"]["files"]), tmp_path, lambda *args: None, approved_digest=local_digest)
    instance.cancel()
    instance.start()
    manifest = instance.wait()
    assert manifest["schema_version"] == "local-cuda-training-measurement-execution-v1"
    assert manifest["authorization"] == "explicit_local_measurement_approval"
    assert manifest["server_consent_verified"] is False
    cleanup_cuda_training_run(instance.job_dir)
    changed = copy.deepcopy(local)
    changed["scope"] = "server_job_lease"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(changed)


def test_cuda_schema_artifacts_admit_only_the_two_linux_profile_architectures():
    for kind in CUDA_REQUEST_KINDS:
        schema = request_schema(kind)
        properties = schema["properties"]
        assert properties["profile_id"] == {"enum": sorted([PROFILE_AARCH64, PROFILE_X86_64])}
        for artifact in (properties["runtime_artifact"], properties["runtime_extras"]["items"]):
            rules = artifact["allOf"][1]["properties"]
            assert rules["os"] == {"const": "linux"}
            assert rules["architecture"] == {"enum": ["aarch64", "x86_64"]}


@pytest.mark.parametrize("artifact,key,value,code", [
    ("runtime_artifact", "os", "macos", "invalid_runner_request"),
    ("runtime_artifact", "architecture", "aarch64", "runtime_bundle_mismatch"),
    ("runtime_artifact", "architecture", "riscv64", "invalid_runner_request"),
    ("wheel", "os", "macos", "invalid_runner_request"),
    ("wheel", "architecture", "aarch64", "runtime_bundle_mismatch"),
])
def test_cuda_request_rejects_non_profile_artifact_platforms(monkeypatch, artifact, key, value, code):
    spec, _ = request(monkeypatch)
    target = spec["runtime_extras"][0] if artifact == "wheel" else spec[artifact]
    target[key] = value
    with pytest.raises(PlanError, match=code):
        validate_request(spec)


def test_cuda_request_and_bundle_bind_the_fixed_runtime_projection(monkeypatch):
    from compass_agent.plan_contracts import cuda_training_contract as bundle

    spec, _ = request(monkeypatch)
    assert spec["runtime_projection"] == bundle.RUNTIME_PROJECTION
    runtime = lease()["runtime"]
    original = runtime_bundle_checksum(runtime)
    arm = lease(PROFILE_AARCH64)["runtime"]
    arm_original = runtime_bundle_checksum(arm)
    changed_rules = copy.deepcopy(bundle.PROFILES)
    changed_rules[PROFILE_X86_64]["wheel_runpath_rewrites"]["bitsandbytes/libbitsandbytes_cuda130.so"][
        "replacement"] = "$ORIGIN/other"
    monkeypatch.setattr(bundle, "PROFILES", changed_rules)
    assert runtime_bundle_checksum(runtime) != original
    # One profile's projection rules never move the other profile's identity.
    assert runtime_bundle_checksum(arm) == arm_original
    changed_rules[PROFILE_AARCH64]["wheel_tag_exceptions"] = {}
    assert runtime_bundle_checksum(arm) != arm_original
    spec["runtime_projection"] = "unapproved-projection"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(spec)


def test_cuda_framework_step_verifies_empty_cwd_before_launch(monkeypatch, tmp_path):
    import time
    from compass_agent import cuda_runtime_projection, cuda_training

    instance = runner(monkeypatch, tmp_path)
    instance.job_dir = tmp_path
    instance._deadline = time.monotonic() + 30
    instance._manifest = {}
    empty = tmp_path / "empty-cwd"
    empty.mkdir(mode=0o500)
    calls = []
    def checked(root):
        assert root == tmp_path / "runtime"
        calls.append("verify_cwd")
        return empty
    class SyntheticProcess:
        def __init__(self, argv, log_directory, environment, **options):
            assert log_directory == tmp_path
            assert options["process_cwd"] == empty
            calls.append("construct")
        def start(self):
            calls.append("start")
        def wait(self):
            return {"state": "succeeded"}
    monkeypatch.setattr(cuda_runtime_projection, "verify_cuda_training_cwd", checked)
    monkeypatch.setattr(cuda_training, "ProcessRunner", SyntheticProcess)
    assert instance._step(["synthetic"], "train-")
    assert calls == ["verify_cwd", "construct", "start"]


def test_cuda_request_rejects_an_unapproved_cwd_policy(monkeypatch):
    spec, _ = request(monkeypatch)
    spec["process_cwd_policy"] = "use-current-working-directory"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(spec)
