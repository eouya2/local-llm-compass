"""MLX staging and run boundaries on synthetic pinned bytes; the real mlx-lm run is recorded as evidence."""

import base64
import hashlib
import io
import json
import os
import struct
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from compass_agent import mlx_runner, runner_contract
from compass_agent.mlx_contract import build_mlx_request, model_checksum
from compass_agent.mlx_runner import MlxRunner, chat_format, cleanup_mlx_run, parse_generation, stage_mlx
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import validate_request

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Native runner staging is POSIX-only")

PYTHON_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
              "cpython-3.13.18+20261110-aarch64-apple-darwin-install_only.tar.gz")
REPO, REVISION = "mlx-community/Tiny-4bit", "a" * 40
TEMPLATE = "{% if enable_thinking is defined and enable_thinking is false %}<think></think>{% endif %}"
STDOUT = ("==========\nA GPU is a parallel processor.\n==========\n"
          "Prompt: 22 tokens, 72.788 tokens-per-sec\nGeneration: 9 tokens, 393.927 tokens-per-sec\n"
          "Peak memory: 0.673 GB\n")
SETTINGS = SimpleNamespace(seed=1, run_timeout_seconds=30, log_limit_bytes=65536)


def checksum(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def macho():
    """Minimal arm64 Mach-O executable header (no load commands)."""
    return struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 0, 0, 0, 0)


def wheel(name, version, tag="py3-none-any", requires=()):
    module = name.replace("-", "_")
    dist = f"{module}-{version}.dist-info"
    files = {f"{module}/__init__.py": b"VALUE = 1\n",
             dist + "/METADATA": ("Metadata-Version: 2.1\nName: {}\nVersion: {}\n{}".format(
                 name, version, "".join(f"Requires-Dist: {item}\n" for item in requires))).encode(),
             dist + "/WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {tag}\n".encode()}
    rows = ["{},sha256={},{}".format(path, base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
                                     .decode(), len(data)) for path, data in files.items()]
    files[dist + "/RECORD"] = ("\n".join(rows + [dist + "/RECORD,,"]) + "\n").encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return f"{module}-{version}-{tag}.whl", buffer.getvalue()


def python_archive():
    files = {"python/bin/python3.13": macho(), "python/lib/python3.13/os.py": b"# stdlib\n"}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as output:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), 0o755
            output.addfile(entry, io.BytesIO(data))
    return buffer.getvalue(), sum(map(len, files.values()))


def inputs(tmp_path, *, wheels=None, model_files=None, template=TEMPLATE):
    """(spec, runtime path, wheel paths, model paths, job dir) for a synthetic pinned MLX run."""
    source = tmp_path / "source"
    source.mkdir()
    data, installed = python_archive()
    (source / "python.tar.gz").write_bytes(data)
    wheels = wheels if wheels is not None else [
        wheel("mlx", "0.32.4", "cp313-cp313-macosx_26_0_arm64"),
        wheel("mlx-lm", "0.32.2", requires=['mlx>=0.32.2; platform_system == "Darwin"',
                                            'pytest; extra == "test"'])]
    extras, wheel_paths = [], []
    for name, body in wheels:
        (source / name).write_bytes(body)
        wheel_paths.append(source / name)
        extras.append({"role": "python_wheel", "format": "wheel", "checksum": checksum(body),
                       "source": "https://files.pythonhosted.org/packages/aa/bb/" + "c" * 60 + "/" + name,
                       "download_bytes": len(body), "installed_bytes": len(body)})
    model_files = model_files if model_files is not None else {
        "config.json": b'{"model_type": "qwen3"}', "model.safetensors": b"\0" * 64,
        "tokenizer_config.json": json.dumps({"chat_template": template}).encode() if template else b"{}"}
    files, model_paths = [], []
    for path, body in sorted(model_files.items()):
        (source / path).write_bytes(body)
        model_paths.append(source / path)
        files.append({"path": path, "source": f"https://huggingface.co/{REPO}/resolve/{REVISION}/{path}",
                      "checksum": checksum(body), "size_bytes": len(body)})
    runtime = {"source": PYTHON_URL, "checksum": checksum(data), "download_bytes": len(data),
               "installed_bytes": installed, "entrypoint": "python/bin/python3.13", "extra_artifacts": extras,
               "accelerator": {"backend": "mlx", "vendors": ["apple"], "execution_contexts": ["native_host"],
                               "min_driver_version": None, "device": "gpu"}}
    model = {"model_id": "tiny-mlx", "revision": REVISION, "source": f"https://huggingface.co/{REPO}/tree/{REVISION}",
             "checksum": model_checksum(REPO, REVISION, files), "size_bytes": sum(f["size_bytes"] for f in files),
             "license": "apache-2.0", "files": files}
    spec = build_mlx_request(runtime, model, {"prompt": "Explain a GPU.", "max_tokens": 16}, 256,
                             ("macos", "aarch64"), SETTINGS)
    job = tmp_path / "job"
    job.mkdir(mode=0o700)
    return spec, source / "python.tar.gz", wheel_paths, model_paths, job


@pytest.fixture(autouse=True)
def native_macos(monkeypatch):
    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "arm64")


def test_parse_generation_reads_the_answer_and_mlx_statistics():
    answer, facts = parse_generation(STDOUT)
    assert answer == "A GPU is a parallel processor."
    assert (facts["prompt_tokens"], facts["prompt_tokens_per_second"]) == (22, 72.788)
    assert (facts["generated_tokens"], facts["generation_tokens_per_second"]) == (9, 393.927)
    assert facts["peak_memory_gb"] == 0.673
    assert facts["load_ms"] is None and facts["offloaded_layers"] is None
    # An answer that itself contains the separator line keeps it; statistics come from the end.
    answer, _ = parse_generation("==========\nx\n==========\ny\n==========\nPrompt: 1 tokens, 1.0 tokens-per-sec\n")
    assert answer == "x\n==========\ny"


def test_parse_generation_without_output_is_unknown():
    answer, facts = parse_generation("==========\n\n==========\nNo text generated for this prompt\n")
    assert answer == "" and facts["generated_tokens"] is None
    assert parse_generation("Traceback (most recent call last):\n")[0] is None


def test_chat_format_follows_the_model_template(tmp_path):
    (tmp_path / "tokenizer_config.json").write_text(json.dumps({"chat_template": TEMPLATE}))
    assert chat_format(tmp_path) == {"mode": "chat_template", "thinking": "disabled"}
    (tmp_path / "tokenizer_config.json").write_text(json.dumps({"chat_template": [{"name": "default",
                                                                                     "template": "{{ x }}"}]}))
    assert chat_format(tmp_path) == {"mode": "chat_template", "thinking": "not_applicable"}
    (tmp_path / "tokenizer_config.json").write_text("{}")
    assert chat_format(tmp_path) == {"mode": "raw", "thinking": "not_applicable"}
    (tmp_path / "chat_template.jinja").write_text(TEMPLATE)
    assert chat_format(tmp_path) == {"mode": "chat_template", "thinking": "disabled"}


def test_staging_verifies_and_places_interpreter_wheels_and_model(tmp_path):
    spec, runtime, wheels, models, job = inputs(tmp_path)
    staged = stage_mlx(spec, runtime, wheels, models, job)
    assert staged["python"] == job / "runtime/python/bin/python3.13" and staged["python"].read_bytes() == macho()
    assert [path.name for path in staged["wheels"]] == [path.name for path in wheels]
    assert staged["model"] == job / "model"
    assert sorted(path.name for path in (job / "model").iterdir()) == [p.name for p in models]
    facts = staged["measurements"]
    assert "runtime_binary_platform_header_verified" in facts["runtime"]["checks"]
    assert {"wheel_closure_verified", "wheel_record_verified", "wheel_metadata_verified"} <= set(
        facts["wheels"]["checks"])
    assert facts["model"]["file_count"] == 3 and facts["model_staging"] == "hard_link"
    assert not (job / "staging").exists()
    assert str(tmp_path) not in json.dumps(facts)


@pytest.mark.parametrize("case,code", [
    ("wheel_bytes", "artifact_checksum_mismatch"),
    ("model_bytes", "artifact_checksum_mismatch"),
    ("missing_dependency", "wheel_dependency_mismatch"),
    ("python_bytes", "artifact_checksum_mismatch"),
])
def test_staging_refuses_unpinned_bytes_or_an_incomplete_closure(tmp_path, case, code):
    if case == "missing_dependency":
        spec, runtime, wheels, models, job = inputs(tmp_path, wheels=[
            wheel("mlx-lm", "0.32.2", requires=["mlx>=0.32.2"]), wheel("numpy", "2.5.4")])
    else:
        spec, runtime, wheels, models, job = inputs(tmp_path)
        target = {"wheel_bytes": wheels[0], "model_bytes": models[1], "python_bytes": runtime}[case]
        data = bytearray(target.read_bytes())
        data[-1] ^= 1
        target.write_bytes(bytes(data))
    with pytest.raises(PlanError) as caught:
        stage_mlx(spec, runtime, wheels, models, job)
    assert caught.value.code == code
    assert list(job.iterdir()) == []


class FakeProcess:
    """Stands in for ProcessRunner: pip 'installs', mlx_lm 'generates' the configured stdout."""

    calls = []
    install_state, stdout, stderr, state = "succeeded", STDOUT, "", "succeeded"
    on_generate = None

    def __init__(self, argv, cwd, env, *, timeout_seconds, log_limit_bytes, stdin_path=None, log_prefix=""):
        self.argv, self.cwd, self.env, self.stdin_path, self.prefix = argv, cwd, env, stdin_path, log_prefix
        self.requested = None
        self.started = False
        FakeProcess.calls.append(self)

    def start(self):
        self.started = True
        if self.prefix == "" and FakeProcess.on_generate is not None:
            FakeProcess.on_generate(self)
        return self

    def wait(self):
        install = self.prefix == "install-"
        stdout = "Successfully installed\n" if install else self.stdout
        (self.cwd / (self.prefix + "stdout.log")).write_text(stdout)
        (self.cwd / (self.prefix + "stderr.log")).write_text("" if install else self.stderr)
        state = self.requested or (self.install_state if install else self.state)
        return {"state": state, "returncode": 0 if state == "succeeded" else 1,
                "stdout_bytes": len(stdout), "stderr_bytes": 0}

    def cancel(self):
        self.requested = self.requested or "cancelled"

    def stop(self):
        self.requested = self.requested or "stopped"


@pytest.fixture
def process(monkeypatch):
    FakeProcess.calls = []
    for key, value in {"install_state": "succeeded", "stdout": STDOUT, "stderr": "", "state": "succeeded",
                       "on_generate": None}.items():
        setattr(FakeProcess, key, value)
    monkeypatch.setattr(mlx_runner, "ProcessRunner", FakeProcess)
    return FakeProcess


def runner(tmp_path, **kwargs):
    spec, runtime, wheels, models, job = inputs(tmp_path, **kwargs)
    workspace = tmp_path / "jobs"
    workspace.mkdir(mode=0o700)
    return MlxRunner(spec, runtime, wheels, models, workspace, approved_digest=validate_request(spec)), spec


def test_run_installs_offline_then_generates_on_stdin_with_the_kv_cache_at_the_context(tmp_path, process):
    mlx, spec = runner(tmp_path)
    mlx.start()
    manifest = mlx.wait()
    assert manifest["state"] == "succeeded" and manifest["error"] is None
    assert manifest["schema_version"] == "agent-job-mlx-execution-v1" and manifest["target"]["backend"] == "mlx"
    install, generate = process.calls
    assert install.argv[1:5] == ["-I", "-m", "pip", "install"]
    assert {"--isolated", "--no-index", "--no-deps", "--require-hashes", "--no-cache-dir"} <= set(install.argv)
    lines = (mlx.job_dir / "requirements.txt").read_text().splitlines()
    assert [line.rsplit("--hash=sha256:", 1)[1] for line in lines] == [
        item["checksum"].removeprefix("sha256:") for item in spec["runtime_extras"]]
    assert generate.argv[1:5] == ["-I", "-m", "mlx_lm", "generate"]
    argv = generate.argv
    assert argv[argv.index("--model") + 1] == str(mlx.job_dir / "model")
    assert argv[argv.index("--prompt") + 1] == "-" and spec["parameters"]["prompt"] not in argv
    assert generate.stdin_path == mlx.job_dir / "prompt.txt"
    assert (argv[argv.index("--max-kv-size") + 1], argv[argv.index("--temp") + 1]) == ("256", "0")
    assert json.loads(argv[argv.index("--chat-template-config") + 1]) == {"enable_thinking": False}
    assert generate.env["HF_HUB_OFFLINE"] == "1" and "HTTPS_PROXY" not in generate.env
    assert manifest["prompt_format"] == {"mode": "chat_template", "thinking": "disabled"}
    assert manifest["performance"]["generation_tokens_per_second"] == 393.927
    assert manifest["observed_context_tokens"] is None
    assert manifest["context"]["requested_tokens"] == manifest["context"]["max_kv_size"] == 256
    assert mlx.output_path().read_text() == "A GPU is a parallel processor."
    assert manifest["runtime_retained"] is True
    cleanup_mlx_run(mlx.job_dir)
    assert not (mlx.job_dir / "runtime").exists() and not (mlx.job_dir / "model").exists()
    assert (mlx.job_dir / "manifest.json").exists() and all(path.exists() for path in mlx.model_paths)


def test_model_without_thinking_switch_runs_without_template_config(tmp_path, process):
    mlx, _ = runner(tmp_path, template="{{ messages }}")
    mlx.start()
    assert mlx.wait()["prompt_format"] == {"mode": "chat_template", "thinking": "not_applicable"}
    assert "--chat-template-config" not in process.calls[1].argv


def test_failed_offline_install_is_a_runtime_install_failure_and_removes_the_runtime(tmp_path, process):
    process.install_state = "failed"
    mlx, _ = runner(tmp_path)
    with pytest.raises(PlanError, match="runtime_install_failed"):
        mlx.start()
    manifest = json.loads((mlx.job_dir / "manifest.json").read_text())
    assert (manifest["state"], manifest["error"], manifest["install"]["state"]) == (
        "failed", "runtime_install_failed", "failed")
    assert len(process.calls) == 1 and not (mlx.job_dir / "runtime").exists()


@pytest.mark.parametrize("stdout,stderr,state,error", [
    ("==========\n\n==========\nNo text generated for this prompt\n", "", "succeeded", "generation_missing"),
    (STDOUT.replace("Prompt: 22", "Prompt: 250"), "", "succeeded", "runtime_configuration_mismatch"),
    ("", "RuntimeError: [metal::Device] Unable to load kernel", "failed", "gpu_unavailable"),
    ("", "Traceback (most recent call last):", "failed", None),
])
def test_runs_without_a_proven_answer_in_context_fail(tmp_path, process, stdout, stderr, state, error):
    process.stdout, process.stderr, process.state = stdout, stderr, state
    mlx, _ = runner(tmp_path)
    mlx.start()
    manifest = mlx.wait()
    assert (manifest["state"], manifest["error"]) == ("failed", error)
    assert not (mlx.job_dir / "runtime").exists()


def test_model_changed_through_its_link_before_launch_never_generates(tmp_path, process, monkeypatch):
    staged = []
    original = mlx_runner.stage_mlx

    def stage_then_tamper(*args):
        result = original(*args)
        path = result["model_identities"][0][0]
        staged.append(path)
        os.utime(path, ns=(1, 1))
        return result

    monkeypatch.setattr(mlx_runner, "stage_mlx", stage_then_tamper)
    mlx, _ = runner(tmp_path)
    with pytest.raises(PlanError, match="staged_model_modified"):
        mlx.start()
    install, generate = process.calls
    assert install.started and not generate.started  # the install ran; generate never started


def test_model_changed_during_the_run_fails_it(tmp_path, process):
    process.on_generate = lambda proc: os.utime(proc.cwd / "model" / "config.json", ns=(2, 2))
    mlx, _ = runner(tmp_path)
    mlx.start()
    assert (mlx.wait()["state"], mlx._manifest["error"]) == ("failed", "staged_model_modified")


@pytest.mark.parametrize("method,state", [("stop", "stopped"), ("cancel", "cancelled")])
def test_stop_before_start_never_stages(tmp_path, process, method, state):
    mlx, _ = runner(tmp_path)
    getattr(mlx, method)()
    mlx.start()
    manifest = mlx.wait()
    assert (manifest["state"], manifest["artifacts"]) == (state, None) and process.calls == []
    mlx.close()


def test_digest_approval_and_paths_must_match(tmp_path):
    spec, runtime, wheels, models, _ = inputs(tmp_path)
    with pytest.raises(PlanError, match="development_approval_mismatch"):
        MlxRunner(spec, runtime, wheels, models, tmp_path, approved_digest="sha256:" + "0" * 64)
    with pytest.raises(PlanError, match="runtime_extra_paths_mismatch"):
        MlxRunner(spec, runtime, wheels[:1], models, tmp_path, approved_digest=validate_request(spec))


def test_cleanup_refuses_unfinished_or_foreign_directories(tmp_path):
    foreign = tmp_path / "mlx-run-x"
    foreign.mkdir()
    with pytest.raises(PlanError, match="invalid_job_directory"):
        cleanup_mlx_run(foreign)
    with pytest.raises(PlanError, match="invalid_job_directory"):
        cleanup_mlx_run(tmp_path)
