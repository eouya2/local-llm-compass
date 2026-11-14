"""Approval and failed-run boundaries; real llama.cpp smoke is recorded separately."""

import copy
import json
import os

import pytest

from compass_agent import runner_contract
from compass_agent.planning_validation import PlanError
from compass_agent.runner import LlamaRunner, cleanup_run
from compass_agent.runner_contract import ADAPTER, GPU_ADAPTER, SOURCE_REVISION, validate_request
from test_runner_artifacts import binary, inputs, with_extra


def request(tmp_path):
    spec, runtime, model, unused = inputs(
        tmp_path, files={"bin/llama-completion": binary()})
    spec.update(schema_version="development-cpu-run-v1", scope="local_development_only",
                adapter=ADAPTER, build={"source_revision": SOURCE_REVISION, "options": None,
                                      "provenance_url": "https://github.com/ggml-org/llama.cpp"},
                parameters={"prompt": "Once upon a time", "max_tokens": 16,
                            "context_tokens": 256, "threads": 2, "seed": 1,
                            "timeout_seconds": 10, "log_limit_bytes": 65536})
    spec["runtime_artifact"].update(name="llama.cpp", version="b12110")
    spec["model_artifact"]["version"] = "a" * 40
    spec["runtime_environment"]["entrypoint"] = "bin/llama-completion"
    return spec, runtime, model


@pytest.mark.parametrize("field,value", [
    ("max_tokens", True), ("max_tokens", 0), ("max_tokens", 256),
    ("context_tokens", 0), ("context_tokens", 128), ("context_tokens", 257),
    ("threads", -1), ("timeout_seconds", 0),
    ("timeout_seconds", float("nan")), ("log_limit_bytes", 2 ** 40),
    ("prompt", "bad\x00prompt"),
])
def test_invalid_resource_or_prompt_input_is_rejected(tmp_path, field, value):
    spec, _, _ = request(tmp_path)
    spec["parameters"][field] = value
    with pytest.raises(PlanError):
        validate_request(spec)


def test_server_preview_cannot_be_used_as_developer_consent(tmp_path):
    spec, runtime, model = request(tmp_path)
    digest = validate_request(spec)
    with pytest.raises(PlanError, match="development_approval_mismatch"):
        LlamaRunner(spec, runtime, model, tmp_path, approved_digest="sha256:" + "0" * 64)
    altered = copy.deepcopy(spec)
    altered["parameters"]["prompt"] = "Changed after review"
    with pytest.raises(PlanError, match="development_approval_mismatch"):
        LlamaRunner(altered, runtime, model, tmp_path, approved_digest=digest)
    spec["scope"] = "server_approved"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(spec)
    with pytest.raises(PlanError):
        validate_request({"status": "planned", "execution_authorized": False})
    assert not list(tmp_path.glob("cpu-run-*"))


@pytest.mark.parametrize("mutation", ["gated", "source_secret", "unlocked_revision", "entry_escape",
                                      "duplicate_id", "wrong_arch", "extra_args"])
def test_unreviewable_artifact_or_command_is_rejected(tmp_path, mutation):
    spec, _, _ = request(tmp_path)
    if mutation == "gated":
        spec["model_artifact"]["gated"] = True
    elif mutation == "source_secret":
        spec["model_artifact"]["source"] = "https://example.org/model?token=private"
    elif mutation == "unlocked_revision":
        spec["model_artifact"]["version"] = "main"
    elif mutation == "entry_escape":
        spec["runtime_environment"]["entrypoint"] = "../llama-completion"
    elif mutation == "duplicate_id":
        spec["model_artifact"]["id"] = spec["runtime_artifact"]["id"]
    elif mutation == "wrong_arch":
        spec["model_artifact"]["architecture"] = "aarch64"
    else:
        spec["parameters"]["extra_args"] = ["--gpu-layers", "99"]
    with pytest.raises(PlanError):
        validate_request(spec)


def test_windows_is_rejected_before_staging(tmp_path, monkeypatch):
    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Windows")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "AMD64")
    with pytest.raises(PlanError, match="unsupported_process_platform"):
        LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    assert not list(tmp_path.glob("cpu-run-*"))


@pytest.mark.skipif(os.name != "posix", reason="Native runner is POSIX-only")
def test_failed_staging_preserves_evidence_and_sources(tmp_path, monkeypatch):
    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    # Validation fails on pinned bytes before any native executable can launch.
    spec["runtime_artifact"]["checksum"] = "sha256:" + "0" * 64
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    original = runtime.read_bytes(), model.read_bytes()
    with pytest.raises(PlanError, match="artifact_checksum_mismatch"):
        runner.start()
    manifest = json.loads((runner.job_dir / "manifest.json").read_text())
    assert manifest["state"] == "failed"
    assert manifest["error"] == "artifact_checksum_mismatch"
    assert manifest["server_consent_verified"] is False
    assert not (runner.job_dir / "runtime").exists()
    assert not (runner.job_dir / "model").exists()
    assert (runtime.read_bytes(), model.read_bytes()) == original
    foreign = runner.job_dir / "user-note.txt"
    foreign.write_text("keep")
    cleanup_run(runner.job_dir)
    assert foreign.read_text() == "keep"
    assert json.loads((runner.job_dir / "manifest.json").read_text())["state"] == "failed"
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native runner is POSIX-only")
@pytest.mark.parametrize("method,expected", [("stop", "stopped"), ("cancel", "cancelled")])
def test_stop_before_start_never_reads_missing_assets(tmp_path, monkeypatch, method, expected):
    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    runtime.unlink()
    model.unlink()
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    getattr(runner, method)()
    runner.start()
    result = runner.wait()
    assert result["state"] == expected
    assert result["process"] is None
    assert not (runner.job_dir / "runtime").exists()
    runner.close()


def test_cleanup_refuses_unowned_directory(tmp_path):
    protected = tmp_path / "keep.txt"
    protected.write_text("keep")
    with pytest.raises(PlanError, match="invalid_job_directory"):
        cleanup_run(tmp_path)
    assert protected.read_text() == "keep"


@pytest.mark.skipif(os.name != "posix", reason="Native runner is POSIX-only")
def test_uncertain_process_cleanup_retains_runtime_and_blocks_deletion(tmp_path, monkeypatch):
    from compass_agent.runner_process import ProcessRunner

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")

    def cleanup_failure(_self):
        raise PlanError("process_cleanup_failed")

    monkeypatch.setattr(ProcessRunner, "start", cleanup_failure)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    with pytest.raises(PlanError, match="process_cleanup_failed"):
        runner.start()
    manifest = json.loads((runner.job_dir / "manifest.json").read_text())
    assert manifest["state"] == "failed" and manifest["cleanup_confirmed"] is False
    assert manifest["runtime_retained"] is True
    assert (runner.job_dir / "runtime/bin/llama-completion").is_file()
    with pytest.raises(PlanError, match="job_not_finished"):
        cleanup_run(runner.job_dir)
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("process_state,observed_context,expected_state", [
    ("failed", None, "failed"),
    ("cancelled", None, "cancelled"),
    ("succeeded", 512, "failed"),
])
def test_terminal_cleanup_failure_is_persisted_and_not_retried(
        tmp_path, monkeypatch, process_state, observed_context, expected_state):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    process_result = {"state": process_state, "returncode": 0 if process_state == "succeeded" else 1,
                      "stdout_bytes": 0, "stderr_bytes": 0}
    monkeypatch.setattr(runner_module.ProcessRunner, "start", lambda self: self)
    monkeypatch.setattr(runner_module.ProcessRunner, "wait", lambda self: process_result)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    runner.logs()["stderr"].write_text(
        "" if observed_context is None else f"generate: n_ctx = {observed_context},\n")
    remove = runner_module.shutil.rmtree
    removed = []

    def deny_model_deletion(path):
        removed.append(path.name)
        if path.name == "model":
            raise PermissionError("injected model cleanup failure")
        remove(path)

    monkeypatch.setattr(runner_module.shutil, "rmtree", deny_model_deletion)
    with pytest.raises(PlanError, match="runner_cleanup_failed"):
        runner.wait()
    saved = json.loads((runner.job_dir / "manifest.json").read_text())
    assert saved["state"] == expected_state
    assert saved["process"] == process_result
    assert saved["error"] == "runner_cleanup_failed"
    assert saved["cleanup_confirmed"] is False and saved["runtime_retained"] is True
    assert saved["finished_at"] is not None
    assert saved["server_consent_verified"] is False and saved["hardware_report_updated"] is False
    if observed_context is not None:
        assert saved["observed_context_tokens"] == observed_context
    assert not (runner.job_dir / "runtime").exists()
    assert (runner.job_dir / "model/model.gguf").read_bytes() == model.read_bytes()
    assert runner.wait() == saved
    runner.close()
    assert runner.wait() == saved
    assert json.loads((runner.job_dir / "manifest.json").read_text()) == saved
    assert removed == ["runtime", "model"]
    with pytest.raises(PlanError, match="job_not_finished"):
        cleanup_run(runner.job_dir)


def _fail_terminal_saves(monkeypatch, runner_module, failures):
    write = runner_module.write_report
    attempts = []

    def flaky(manifest, path, **options):
        if manifest["finished_at"] is not None:
            attempts.append(manifest["state"])
            if failures is None or len(attempts) <= failures:
                raise OSError(28, "injected manifest write failure")
        write(manifest, path, **options)

    monkeypatch.setattr(runner_module, "write_report", flaky)
    return attempts


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("process_state,expected_state", [("succeeded", "succeeded"), ("failed", "failed")])
def test_failed_terminal_manifest_write_is_retried(tmp_path, monkeypatch, process_state, expected_state):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    process_result = {"state": process_state, "returncode": 0 if process_state == "succeeded" else 1,
                      "stdout_bytes": 0, "stderr_bytes": 0}
    monkeypatch.setattr(runner_module.ProcessRunner, "start", lambda self: self)
    monkeypatch.setattr(runner_module.ProcessRunner, "wait", lambda self: process_result)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    runner.logs()["stderr"].write_text("generate: n_ctx = 256,\n")
    attempts = _fail_terminal_saves(monkeypatch, runner_module, failures=2)
    manifest_path = runner.job_dir / "manifest.json"
    with pytest.raises(OSError):
        runner.wait()
    assert json.loads(manifest_path.read_text())["state"] == "running"
    with pytest.raises(PlanError, match="job_not_finished"):
        cleanup_run(runner.job_dir)
    with pytest.raises(OSError):
        runner.wait()
    assert json.loads(manifest_path.read_text())["state"] == "running"
    runner.close()
    saved = json.loads(manifest_path.read_text())
    assert saved == runner.wait()
    assert saved["state"] == expected_state and saved["process"] == process_result
    assert saved["finished_at"] is not None
    assert saved["runtime_retained"] is (expected_state == "succeeded")
    assert attempts == [expected_state] * 3
    cleanup_run(runner.job_dir)
    assert not (runner.job_dir / "runtime").exists()
    assert json.loads(manifest_path.read_text())["state"] == expected_state


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_cli_reports_persistent_manifest_write_failure_once(tmp_path, monkeypatch, capsys):
    from compass_agent import runner as runner_module
    from compass_agent import runner_cli

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(runner_module.ProcessRunner, "start", lambda self: self)
    monkeypatch.setattr(runner_module.ProcessRunner, "wait", lambda self: {
        "state": "failed", "returncode": 1, "stdout_bytes": 0, "stderr_bytes": 0})
    attempts = _fail_terminal_saves(monkeypatch, runner_module, failures=None)
    source = tmp_path / "request.json"
    source.write_text(json.dumps(spec), encoding="utf-8")
    workspace = tmp_path / "jobs"
    workspace.mkdir()
    code = runner_cli.main(["run", "--request", str(source), "--runtime", str(runtime),
                            "--model", str(model), "--workspace", str(workspace),
                            "--approve-development-digest", validate_request(spec)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.count("runner_io_failed") == 1 and "Traceback" not in captured.err
    assert attempts == ["failed", "failed"]
    job = next(workspace.iterdir())
    assert json.loads((job / "manifest.json").read_text())["state"] == "running"
    with pytest.raises(PlanError, match="job_not_finished"):
        cleanup_run(job)


def _fake_process(monkeypatch, runner_module, on_wait=None, state="succeeded"):
    result = {"state": state, "returncode": 0, "stdout_bytes": 0, "stderr_bytes": 0}
    launched = []

    def wait(self):
        if on_wait is not None:
            on_wait()
        return result

    monkeypatch.setattr(runner_module.ProcessRunner, "start", lambda self: launched.append(1) or self)
    monkeypatch.setattr(runner_module.ProcessRunner, "wait", wait)
    return launched


def _tamper(path):
    with open(path, "ab") as stream:
        stream.write(b"tampered")


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_linked_model_change_before_launch_never_starts_the_process(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    launched = _fake_process(monkeypatch, runner_module)
    stage = runner_module.stage_artifacts

    def stage_then_tamper(*args):
        staged = stage(*args)
        assert staged["measurements"]["model_staging"] == "hard_link"
        _tamper(model)  # the cache/source inode is the staged inode
        return staged

    monkeypatch.setattr(runner_module, "stage_artifacts", stage_then_tamper)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    with pytest.raises(PlanError, match="^staged_model_modified$"):
        runner.start()
    assert launched == []
    manifest = json.loads((runner.job_dir / "manifest.json").read_text())
    assert (manifest["state"], manifest["error"]) == ("failed", "staged_model_modified")
    assert not (runner.job_dir / "model").exists() and model.stat().st_nlink == 1
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_linked_model_change_during_the_run_fails_it(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    _fake_process(monkeypatch, runner_module, on_wait=lambda: _tamper(model))
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    assert (runner.job_dir / "model/model.gguf").stat().st_ino == model.stat().st_ino
    runner.logs()["stderr"].write_text("generate: n_ctx = 256,\n")
    manifest = runner.wait()
    assert (manifest["state"], manifest["error"]) == ("failed", "staged_model_modified")
    assert manifest["runtime_retained"] is False
    assert not (runner.job_dir / "model").exists()
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_unchanged_linked_model_succeeds_and_cleanup_keeps_the_source(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    _fake_process(monkeypatch, runner_module)
    original = model.read_bytes()
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    runner.logs()["stderr"].write_text("generate: n_ctx = 256,\n")
    manifest = runner.wait()
    assert manifest["state"] == "succeeded" and manifest["artifacts"]["model_staging"] == "hard_link"
    assert model.stat().st_nlink == 2
    cleanup_run(runner.job_dir)
    assert model.stat().st_nlink == 1 and model.read_bytes() == original
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_workspace_check_no_longer_reserves_space_for_the_model(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    _fake_process(monkeypatch, runner_module)
    artifact = spec["runtime_artifact"]
    needed = (artifact["download_bytes"] + artifact["installed_bytes"]
              + spec["parameters"]["log_limit_bytes"] + 1024 * 1024)
    usage = runner_module.shutil.disk_usage
    seen = []

    def runtime_only(path):
        seen.append(path)
        return SimpleNamespace(total=needed, used=0, free=needed) if len(seen) == 1 else usage(path)

    monkeypatch.setattr(runner_module.shutil, "disk_usage", runtime_only)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    assert len(seen) == 1  # linked: no second (copy) check
    runner.logs()["stderr"].write_text("generate: n_ctx = 256,\n")
    assert runner.wait()["state"] == "succeeded"


CUDA = {"backend": "cuda", "vendors": ["nvidia"], "execution_contexts": ["native_host", "wsl"],
        "min_driver_version": "580.65.06", "device": "CUDA0"}
GPU_LOG = ("llama_prepare_model_devices: using device CUDA0 (NVIDIA GeForce RTX 4090) (0000:01:00.0) - 23012 MiB free\n"
           "load_tensors: offloaded 29/29 layers to GPU\ngenerate: n_ctx = 256, n_batch = 256\n")


def gpu_request(tmp_path):
    spec, runtime, model, unused, extra = with_extra(
        tmp_path, {"cudart-x64/libcudart.so.13": binary()}, runtime_files={"bin/llama-completion": binary()})
    spec["runtime_environment"]["entrypoint"] = "bin/llama-completion"
    spec.update(schema_version="development-gpu-run-v1", scope="local_development_only",
                adapter=GPU_ADAPTER, accelerator=dict(CUDA),
                build={"source_revision": SOURCE_REVISION, "options": None,
                       "provenance_url": "https://github.com/ggml-org/llama.cpp"},
                parameters={"prompt": "Once upon a time", "max_tokens": 16,
                            "context_tokens": 256, "threads": 2, "seed": 1,
                            "timeout_seconds": 10, "log_limit_bytes": 65536})
    spec["runtime_artifact"].update(name="llama.cpp", version="b12110")
    spec["model_artifact"]["version"] = "a" * 40
    return spec, runtime, model, extra


def _linux(monkeypatch, runner_module):
    from types import SimpleNamespace

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(runner_module, "sys", SimpleNamespace(platform="linux"))


@pytest.mark.parametrize("change,code", [
    (lambda spec: spec["accelerator"].update(device="MTL0"), "invalid_runner_accelerator"),
    (lambda spec: spec["accelerator"].update(backend="metal", device="MTL0"), "invalid_runner_accelerator"),
    (lambda spec: spec["accelerator"].update(device="cuda0"), "invalid_runner_request"),
    (lambda spec: spec.update(adapter=ADAPTER), "invalid_runner_request"),
    (lambda spec: spec.pop("accelerator"), "invalid_runner_request"),
    (lambda spec: spec["runtime_extras"][0].update(id="model"), "duplicate_artifact_id"),
    (lambda spec: spec["runtime_extras"][0].update(architecture="aarch64"), "artifact_platform_mismatch"),
    (lambda spec: spec["runtime_extras"][0].update(source="https://example.org/x?token=1"),
     "invalid_provenance_url"),
    (lambda spec: spec["runtime_extras"][0].update(name="anything"), "invalid_runner_request"),
    (lambda spec: spec.update(schema_version="development-cpu-run-v1"), "invalid_runner_request"),
])
def test_gpu_request_contract_rejections(tmp_path, change, code):
    spec, _, _, _ = gpu_request(tmp_path)
    validate_request(spec)
    change(spec)
    with pytest.raises(PlanError) as caught:
        validate_request(spec)
    assert caught.value.code == code


def test_cpu_request_cannot_carry_gpu_fields(tmp_path):
    spec, _, _ = request(tmp_path)
    spec["accelerator"] = dict(CUDA)
    with pytest.raises(PlanError, match="^invalid_runner_request$"):
        validate_request(spec)


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_gpu_run_offloads_every_layer_with_only_job_library_paths(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model, extra = gpu_request(tmp_path)
    _linux(monkeypatch, runner_module)
    _fake_process(monkeypatch, runner_module)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec),
                         extra_paths=[extra])
    runner.start()
    assert runner.job_dir.name.startswith("gpu-run-")
    argv, env = runner._process._argv, runner._process._env
    assert argv[argv.index("--device") + 1] == "CUDA0" and argv[argv.index("--gpu-layers") + 1] == "999"
    assert "--no-op-offload" not in argv and "none" not in argv
    assert env["LD_LIBRARY_PATH"].split(os.pathsep) == [
        str(runner.job_dir / "runtime/bin"), str(runner.job_dir / "runtime/cudart-x64")]
    assert set(env) == {"PATH", "HOME", "TMPDIR", "LANG", "XDG_CACHE_HOME", "LD_LIBRARY_PATH"}
    runner.logs()["stderr"].write_text(GPU_LOG)
    manifest = runner.wait()
    assert manifest["state"] == "succeeded" and manifest["error"] is None
    assert manifest["schema_version"] == "development-gpu-execution-v1" and manifest["adapter"] == GPU_ADAPTER
    assert manifest["target"]["backend"] == "cuda"
    assert manifest["gpu_offload"] == {"device": "CUDA0", "offloaded_layers": 29, "total_layers": 29}
    assert manifest["artifacts"]["runtime_extras"][0]["file_count"] == 1
    cleanup_run(runner.job_dir)
    assert not (runner.job_dir / "runtime").exists()
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("state,log,error", [
    ("succeeded", GPU_LOG.replace("29/29", "20/29"), "gpu_offload_incomplete"),
    ("succeeded", GPU_LOG.replace("using device CUDA0", "using device CPU"), "gpu_unavailable"),
    ("succeeded", GPU_LOG.replace("load_tensors: offloaded 29/29 layers to GPU\n", ""), "gpu_unavailable"),
    ("succeeded", GPU_LOG.replace("29/29", "0/0"), "gpu_offload_incomplete"),
    ("failed", "error while handling argument \"--device\": invalid device: CUDA0\n", "gpu_unavailable"),
    ("failed", "libggml-cuda.so: cannot open shared object file\n", "gpu_unavailable"),
    ("failed", GPU_LOG, None),  # proved the GPU, then exited non-zero: an ordinary process failure
])
def test_gpu_run_never_succeeds_without_proof_of_full_offload(tmp_path, monkeypatch, state, log, error):
    from compass_agent import runner as runner_module

    spec, runtime, model, extra = gpu_request(tmp_path)
    _linux(monkeypatch, runner_module)
    _fake_process(monkeypatch, runner_module, state=state)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec),
                         extra_paths=[extra])
    runner.start()
    runner.logs()["stderr"].write_text(log)
    manifest = runner.wait()
    assert manifest["state"] == "failed" and manifest["error"] == error
    assert not (runner.job_dir / "runtime").exists()
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_cpu_run_keeps_cpu_only_flags_and_no_loader_path(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    _linux(monkeypatch, runner_module)
    _fake_process(monkeypatch, runner_module)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    runner.start()
    argv, env = runner._process._argv, runner._process._env
    index = argv.index("--device")
    assert argv[index:index + 5] == ["--device", "none", "--gpu-layers", "0", "--no-op-offload"]
    assert "LD_LIBRARY_PATH" not in env and runner.job_dir.name.startswith("cpu-run-")
    runner.logs()["stderr"].write_text(GPU_LOG)  # a CPU run ignores GPU log lines entirely
    manifest = runner.wait()
    assert manifest["state"] == "succeeded" and "gpu_offload" not in manifest
    runner.close()


def test_extra_archives_are_required_for_a_gpu_request(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")
    spec, runtime, model, _ = gpu_request(tmp_path)
    with pytest.raises(PlanError, match="^runtime_extra_paths_mismatch$"):
        LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("gpu", [False, True])
def test_chat_model_runs_one_templated_turn_without_thinking_on_cpu_and_gpu(tmp_path, monkeypatch, gpu):
    import hashlib

    from compass_agent import runner as runner_module
    from test_gguf_metadata import QWEN3_LIKE, _string, gguf

    spec, runtime, model, *extra = gpu_request(tmp_path) if gpu else request(tmp_path)
    data = gguf([("tokenizer.chat_template", 8, _string(QWEN3_LIKE))])
    model.write_bytes(data)
    checksum = "sha256:" + hashlib.sha256(data).hexdigest()
    spec["model_artifact"].update(checksum=checksum, download_bytes=len(data), installed_bytes=len(data))
    spec["model_layout"]["files"][0].update(checksum=checksum, size_bytes=len(data))
    _linux(monkeypatch, runner_module)
    _fake_process(monkeypatch, runner_module)
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec),
                         extra_paths=extra)
    runner.start()
    argv = runner._process._argv
    assert "--no-conversation" not in argv
    index = argv.index("--conversation")
    assert argv[index:index + 5] == ["--conversation", "--single-turn", "--jinja", "--system-prompt", "/no_think"]
    assert argv[argv.index("--seed") + 1] == "1"
    runner.logs()["stderr"].write_text(GPU_LOG if gpu else "generate: n_ctx = 256, n_batch = 256\n")
    manifest = runner.wait()
    assert manifest["state"] == "succeeded"
    assert manifest["prompt_format"] == {"mode": "chat_template", "thinking": "disabled"}
    runner.close()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_unreadable_model_metadata_never_starts_the_process(tmp_path, monkeypatch):
    from compass_agent import runner as runner_module

    spec, runtime, model = request(tmp_path)
    _linux(monkeypatch, runner_module)
    launched = _fake_process(monkeypatch, runner_module)
    monkeypatch.setattr(runner_module, "chat_template", lambda path: (_ for _ in ()).throw(ValueError("x")))
    runner = LlamaRunner(spec, runtime, model, tmp_path, approved_digest=validate_request(spec))
    with pytest.raises(PlanError, match="^model_metadata_invalid$"):
        runner.start()
    assert launched == []


@pytest.mark.parametrize("log,expected", [
    ("using device MTL0 (Apple M5 Max) (unknown id) - 1 MiB free\noffloaded 29/29 layers to GPU\n",
     (None, {"device": "MTL0", "offloaded_layers": 29, "total_layers": 29})),
    ("using device MTL0 (Apple M5 Max)\noffloaded 1/2 layers to GPU\noffloaded 2/2 layers to GPU\n",
     (None, {"device": "MTL0", "offloaded_layers": 2, "total_layers": 2})),
    ("using device MTL1 (Other)\noffloaded 2/2 layers to GPU\n",
     ("gpu_unavailable", {"device": None, "offloaded_layers": 2, "total_layers": 2})),
    ("", ("gpu_unavailable", {"device": None, "offloaded_layers": None, "total_layers": None})),
])
def test_gpu_offload_log_proof(log, expected):
    from compass_agent.runner import gpu_offload

    assert gpu_offload(log, "MTL0") == expected
