"""Product CUDA lease/lifecycle regressions; synthetic child results are not GPU evidence."""
import copy
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from compass_agent import runner_contract
from compass_agent.cuda_training import CudaTrainingRunner, cleanup_cuda_training_run
from compass_agent.cuda_training_contract import (
    CUDA_REQUEST_KINDS, LOCAL_CUDA_TRAINING_REQUEST, PROFILE_ID, build_cuda_training_request,
    is_cuda_training_request, request_schema, runtime_bundle_checksum, wheel_identity,
)
from compass_agent.job_worker import JobRefused, JobSettings, JobWorker, authorize, lease_runtime, load_profiles
from compass_agent.mlx_contract import model_checksum
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import validate_request
from test_training import dataset_bytes

ROOT = Path(__file__).resolve().parents[2]


def lease():
    profile = next(item for item in load_profiles() if item["id"] == PROFILE_ID)
    repo, revision = "Qwen/Qwen3-0.6B", "c1899de289a04d12100db370d81485cdf75e47ca"
    # Deliberately synthetic bytes: no framework or GPU execution is asserted here.
    files = [{"path": name, "source": f"https://huggingface.co/{repo}/resolve/{revision}/{name}",
              "checksum": "sha256:" + "a" * 64, "size_bytes": 1}
             for name in ("config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json")]
    _, metadata = dataset_bytes()
    metadata["revision"] = "8b8c774e0110466b88b4af04fe79f179c06ca612"
    dataset = {key: metadata[key] for key in ("dataset_id", "revision", "license", "checksum")}
    model = {"model_id": "qwen3-0-6b-cuda-training", "revision": revision,
        "source": f"https://huggingface.co/{repo}/tree/{revision}", "files": files,
        "checksum": model_checksum(repo, revision, files), "size_bytes": 4,
        "license": "Apache-2.0", "gated": False, "format": "safetensors-snapshot"}
    configuration = {"schema_version": "config-v1", "backend": "pytorch", "backend_version": "2.9.1+cu130",
        "model_id": model["model_id"], "model_revision": revision, "workload": "lora", "context_length": 512,
        "batch_size": 2, "quantization": "bf16", "training": {"dataset_revision": dataset["revision"],
        "lora_rank": 8, "num_layers": 8, "iters": 120, "max_seq_length": 512}}
    return {"runtime": lease_runtime(profile), "model": model,
        "dataset_manifest": {key: metadata[key] for key in ("manifest_checksum", "manifest_size_bytes", "files")},
        "job": {"configuration": configuration, "dataset": dataset, "input": None}}


def request(monkeypatch):
    monkeypatch.setattr(runner_contract, "native_platform", lambda: ("linux", "x86_64"))
    return authorize(lease(), load_profiles(), ("linux", "x86_64"), JobSettings())


def test_cuda_profile_request_uses_pytorch_not_mlx(monkeypatch):
    spec, digest = request(monkeypatch)
    assert is_cuda_training_request(spec)
    assert "mlx" not in spec["schema_version"] and "mlx" not in spec["adapter"]
    assert spec["build"]["runtime"] == "pytorch"
    assert spec["runtime_environment"]["entrypoint"] == "python/bin/python3.13"
    assert spec["python_environment"]["platform_tag"] == "manylinux_2_28_x86_64"
    assert validate_request(spec) == digest
    assert spec["bundle_checksum"] == runtime_bundle_checksum(lease()["runtime"])


@pytest.mark.parametrize("change", ["rank", "quantization", "seed", "profile", "wheel", "dataset", "mlx", "prompt"])
def test_cuda_recipe_and_all_runtime_pins_are_strict(monkeypatch, change):
    spec, _ = request(monkeypatch)
    if change == "rank":
        spec["training"]["lora_rank"] = 16
    elif change == "quantization":
        spec["quantization"] = "nf4"
    elif change == "seed":
        spec["parameters"]["seed"] = 2
    elif change == "profile":
        spec["profile_id"] = "other"
    elif change == "wheel":
        spec["runtime_extras"][0]["checksum"] = "sha256:" + "f" * 64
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


def test_cuda_schema_artifacts_have_strict_linux_x86_64_constants():
    for kind in CUDA_REQUEST_KINDS:
        schema = request_schema(kind)
        properties = schema["properties"]
        for artifact in (properties["runtime_artifact"], properties["runtime_extras"]["items"]):
            rules = artifact["allOf"][1]["properties"]
            assert rules["os"] == {"const": "linux"}
            assert rules["architecture"] == {"const": "x86_64"}


@pytest.mark.parametrize("artifact,key,value", [
    ("runtime_artifact", "os", "macos"), ("runtime_artifact", "architecture", "aarch64"),
    ("wheel", "os", "macos"), ("wheel", "architecture", "aarch64"),
])
def test_cuda_request_rejects_non_linux_artifact_platforms(monkeypatch, artifact, key, value):
    spec, _ = request(monkeypatch)
    target = spec["runtime_extras"][0] if artifact == "wheel" else spec[artifact]
    target[key] = value
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(spec)


def test_cuda_request_and_bundle_bind_the_fixed_runtime_projection(monkeypatch):
    from compass_agent.plan_contracts import cuda_training_contract as bundle

    spec, _ = request(monkeypatch)
    assert spec["runtime_projection"] == bundle.RUNTIME_PROJECTION
    runtime = lease()["runtime"]
    original = runtime_bundle_checksum(runtime)
    changed_rules = copy.deepcopy(bundle.CUDA_TRAINING_WHEEL_RUNPATH_REWRITES)
    changed_rules["bitsandbytes/libbitsandbytes_cuda130.so"]["replacement"] = "$ORIGIN/other"
    monkeypatch.setattr(bundle, "CUDA_TRAINING_WHEEL_RUNPATH_REWRITES", changed_rules)
    assert runtime_bundle_checksum(runtime) != original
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
