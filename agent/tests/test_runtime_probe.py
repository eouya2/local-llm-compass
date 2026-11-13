"""Runtime inventory fixtures do not import frameworks or execute processes."""
import importlib.metadata
import json
import subprocess
import sys

import pytest

from compass_agent.normalize import observed
from compass_agent.runtime_probe import _METADATA_SCRIPT, enrich_runtimes


def report(os_name="linux", vendors=()):
    return dict(system={"os": observed(os_name, "os")},
                gpu_inventory={"devices": [dict(vendor=observed(vendor, "gpu")) for vendor in vendors]},
                runtimes=[], evidence=[], errors=[])


def result(text):
    return subprocess.CompletedProcess([], 0, text, "")


def runner(packages=None, commands=None, metadata=None):
    calls = []
    def run(executable, arguments, timeout):
        calls.append((executable, arguments, timeout))
        if executable == sys.executable:
            if isinstance(metadata, Exception):
                raise metadata
            if metadata is not None:
                return result(metadata)
            names = json.loads(arguments[-1])
            return result(json.dumps({name: (packages or {}).get(name, {"installed": False}) for name in names}))
        response = (commands or {}).get(executable, FileNotFoundError("/private/missing"))
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, subprocess.CompletedProcess) else result(response)
    return run, calls


def entries(data):
    return {item["id"]: item for item in data["runtimes"]}


def test_cpu_metadata_scope_and_missing_path_are_distinct():
    data = report()
    run, calls = runner({"torch": {"installed": True, "version": "2.7.1+cu128"}})
    assert enrich_runtimes(data, run=run, timeout=1.25) is None
    found = entries(data)
    assert found["runtime-python-torch"]["installed"]["value"] is True
    assert found["runtime-python-torch"]["backend"] == "other"
    assert found["runtime-python-llama-cpp-python"]["installed"]["value"] is False
    assert found["runtime-command-llama-cli"]["installed"]["status"] == "unknown"
    assert found["runtime-command-llama-cli"]["installed"]["reason"] == "command_unavailable"
    assert not {"nvcc", "hipconfig", "vulkaninfo", "nvidia-smi"} & {call[0] for call in calls}
    assert all(item["scope"] == "execution_environment" for item in data["evidence"])
    assert all(item["device_ids"] == [] for item in data["runtimes"])
    for item in data["runtimes"]:
        for execution in item["execution"].values():
            assert execution["status"] == "NOT_TESTED"
            assert execution["reason"]
            for key in ("tested_at", "evidence_ref", "evidence_id", "model_revision", "configuration_id"):
                assert execution[key] is None


@pytest.mark.parametrize("failure,reason", [
    (FileNotFoundError("private"), "command_unavailable"),
    (PermissionError("private"), "permission_denied"),
    (subprocess.TimeoutExpired("private", 1), "timeout"),
    (OSError("private"), "not_collected"),
    ("private unparsable", "parse_error"),
])
def test_command_failure_is_unknown_not_absent(failure, reason):
    data = report()
    run, _ = runner(commands={"llama-cli": failure})
    enrich_runtimes(data, run=run, timeout=1)
    item = entries(data)["runtime-command-llama-cli"]
    assert item["installed"]["value"] is None
    assert item["installed"]["reason"] == reason
    assert "private" not in json.dumps(data)


@pytest.mark.parametrize("metadata,reason", [
    (PermissionError("private"), "permission_denied"),
    (subprocess.TimeoutExpired("private", 1), "timeout"),
    ("[]", "parse_error"), ("{\"torch\": NaN}", "parse_error"),
    ("{}", "parse_error"), ("{\"torch\": {\"error\": []}}", "parse_error"),
    ("not json /private", "parse_error"),
])
def test_metadata_failure_is_not_distribution_absence(metadata, reason):
    data = report()
    run, _ = runner(metadata=metadata)
    enrich_runtimes(data, run=run, timeout=1)
    item = entries(data)["runtime-python-torch"]
    assert item["installed"]["status"] == "unknown"
    assert item["installed"]["reason"] == reason
    assert "private" not in json.dumps(data)


@pytest.mark.parametrize("version", ["/Users/private/pkg", "1.2.3 /private", "1.2\nsecret", "1.2@secret",
                                     "1.0+550e8400-e29b-41d4-a716-446655440000", "deadbeef" * 5, None])
def test_private_distribution_version_does_not_leak(version):
    data = report()
    run, _ = runner({"torch": {"installed": True, "version": version}})
    enrich_runtimes(data, run=run, timeout=1)
    item = entries(data)["runtime-python-torch"]
    assert item["installed"]["value"] is True
    assert item["version"]["reason"] == "parse_error"
    assert "private" not in json.dumps(data)
    assert "550e8400" not in json.dumps(data)


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_cuda_compiler_is_not_runtime_or_driver_probe(os_name):
    data = report(os_name, ["nvidia"])
    run, calls = runner(commands={
        "nvcc": "nvcc: NVIDIA (R) Cuda compiler driver\nCuda compilation tools, release 12.8, V12.8.93\n",
        "vulkaninfo": "Vulkan Instance Version: 1.3.280\nGPU UUID = private\n",
        "llama-cli": "version: 5678 (deadbeef)\nbuilt with private compiler path\n",
    })
    enrich_runtimes(data, run=run, timeout=1)
    found = entries(data)
    assert found["runtime-command-nvcc"]["version"]["value"] == "12.8.93"
    assert found["runtime-python-nvidia-cuda-runtime-cu12"]["installed"]["value"] is False
    assert found["runtime-command-vulkaninfo"]["version"]["value"] == "1.3.280"
    assert found["runtime-command-llama-cli"]["backend"] == "other"
    assert "nvidia-smi" not in {call[0] for call in calls}
    assert "private" not in json.dumps(data)


def test_cuda_runtime_metadata_is_only_an_installation_observation():
    data = report("linux", ["nvidia"])
    run, _ = runner({"nvidia-cuda-runtime-cu12": {"installed": True, "version": "12.8.90"}})
    enrich_runtimes(data, run=run, timeout=1)
    item = entries(data)["runtime-python-nvidia-cuda-runtime-cu12"]
    assert item["backend"] == "cuda"
    assert item["installed"]["value"] is True
    assert item["execution"]["device_access"]["status"] == "NOT_TESTED"


def test_mac_mlx_metadata_does_not_infer_generic_package_gpu_build():
    data = report("macos", ["apple"])
    run, calls = runner({name: {"installed": True, "version": "0.30.0"} for name in ("mlx", "mlx-lm", "mlx-metal")})
    enrich_runtimes(data, run=run, timeout=1)
    found = entries(data)
    assert found["runtime-python-mlx"]["backend"] == "other"
    assert found["runtime-python-mlx-lm"]["backend"] == "other"
    assert found["runtime-python-mlx-metal"]["backend"] == "metal"
    assert not {"nvcc", "hipconfig", "vulkaninfo"} & {call[0] for call in calls}


def test_windows_directml_and_amd_hip_are_scoped_and_untested():
    data = report("windows", ["amd"])
    run, calls = runner({"torch-directml": {"installed": True, "version": "0.2.5.dev240914"}},
                        {"hipconfig": subprocess.CompletedProcess(
                            [], 0, "6.2.41133-abcd\n", "warning: /private/toolchain\n",
                        )})
    enrich_runtimes(data, run=run, timeout=1)
    found = entries(data)
    assert found["runtime-python-torch-directml"]["installed"]["value"] is True
    assert found["runtime-python-torch-directml"]["backend"] == "directml"
    assert "nvcc" not in {call[0] for call in calls}
    assert found["runtime-command-hipconfig"]["version"]["value"] == "6.2.41133"
    assert found["runtime-python-torch-directml"]["version"]["value"] == "0.2.5.dev240914"
    assert "private" not in json.dumps(data)


def test_driver_compatibility_banner_is_not_cuda_toolkit_version():
    data = report("linux", ["nvidia"])
    run, _ = runner(commands={"nvcc": "NVIDIA-SMI 570.1 Driver Version: 570.1 CUDA Version: 12.8"})
    enrich_runtimes(data, run=run, timeout=1)
    assert entries(data)["runtime-command-nvcc"]["installed"]["status"] == "unknown"


@pytest.mark.parametrize("returncode", [0, 1])
def test_llama_version_on_stderr_preserves_success_failure_and_privacy(returncode):
    data = report()
    run, _ = runner(commands={"llama-cli": subprocess.CompletedProcess(
        [], returncode, "", "version: 7375 (public-build)\nbuilt at /private/build/path\n",
    )})
    enrich_runtimes(data, run=run, timeout=1)
    item = entries(data)["runtime-command-llama-cli"]
    if returncode == 0:
        assert item["installed"]["value"] is True
        assert item["version"]["value"] == "7375"
    else:
        assert item["installed"]["status"] == "unknown"
        assert item["version"]["value"] is None
    assert item["execution"]["inference"]["status"] == "NOT_TESTED"
    assert "private" not in json.dumps(data)


def test_metadata_script_handles_distribution_results(monkeypatch, capsys):
    def version(name):
        if name == "installed":
            return "2.7.1"
        if name == "absent":
            raise importlib.metadata.PackageNotFoundError(name)
        if name == "denied":
            raise PermissionError("/private/distribution")
        raise OSError("/private/filesystem")

    monkeypatch.setattr(importlib.metadata, "version", version)
    monkeypatch.setattr(sys, "argv", ["-c", json.dumps(["installed", "absent", "denied", "broken"])])
    exec(compile(_METADATA_SCRIPT, "<metadata-probe>", "exec"), {})
    output = capsys.readouterr().out
    assert json.loads(output) == {
        "installed": {"installed": True, "version": "2.7.1"},
        "absent": {"installed": False},
        "denied": {"error": "permission_denied"},
        "broken": {"error": "not_collected"},
    }
    assert "private" not in output
