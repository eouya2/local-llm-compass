"""Synthetic host facts test measurement admission, not a CUDA run."""
import copy
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent.planning_validation import PlanError
from compass_agent.cuda_training_contract import LOCAL_CUDA_TRAINING_REQUEST
from compass_agent.runner_contract import validate_request
from test_cuda_training_product import lease

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("measure_cuda_training_product", ROOT / "tools/measure_cuda_training_product.py")
measure = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(measure)


def fact(value):
    return {"status": "observed", "value": value}


def hardware():
    return {"system": {"os": fact("linux"), "architecture": fact("x86_64"), "execution_context": fact("wsl")},
        "cpu": {"model": fact("Synthetic test CPU")}, "gpu_inventory": {"devices": [{
            "vendor": fact("nvidia"), "model": fact("Synthetic discrete GPU"), "driver_version": fact("610.88"),
            "device_kind": fact("discrete"), "memory_pool_ids": ["vram"]}]},
        "memory": {"pools": [{"id": "vram", "kind": "dedicated_vram", "total_bytes": fact(16 * 1024**3)}]}}


def evidence():
    return {"device": "Synthetic discrete GPU", "total_memory_bytes": 16 * 1024**3,
            "compute_capability": [8, 9], "driver_version": "610.88"}


def test_measurement_records_only_matching_dedicated_cuda_device():
    platform = measure.hardware_platform(hardware(), evidence())
    assert platform["device_kind"] == "discrete" and platform["compute_capability"] == "8.9"
    assert platform["execution_context"] == "wsl"


@pytest.mark.parametrize("changed", ["shared", "size", "model", "driver", "unknown_cpu", "container", "duplicate"])
def test_measurement_refuses_borrowed_or_unknown_hardware(changed):
    report = hardware()
    if changed == "shared":
        report["memory"]["pools"][0]["kind"] = "shared_system"
    elif changed == "size":
        report["memory"]["pools"][0]["total_bytes"] = fact(24 * 1024**3)
    elif changed == "model":
        report["gpu_inventory"]["devices"][0]["model"] = fact("Other GPU")
    elif changed == "driver":
        report["gpu_inventory"]["devices"][0]["driver_version"] = fact("611.0")
    elif changed == "unknown_cpu":
        report["cpu"]["model"] = {"status": "unknown", "value": None}
    elif changed == "container":
        report["system"]["execution_context"] = fact("container")
    else:
        report["gpu_inventory"]["devices"].append(copy.deepcopy(report["gpu_inventory"]["devices"][0]))
    with pytest.raises(PlanError):
        measure.hardware_platform(report, evidence())


def test_product_measurement_binds_the_active_real_dataset_manifest():
    dataset, grant = measure.dataset_grant(ROOT / "datasets/compass-ko-sample-v1")
    assert dataset["revision"] == "8b8c774e0110466b88b4af04fe79f179c06ca612"
    assert {item["path"] for item in grant["files"]} == {"train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"}
    assert grant["manifest_checksum"].startswith("sha256:")


def measurement_setup(monkeypatch, tmp_path, *, yes):
    value = lease()
    monkeypatch.setattr(measure, "native_platform", lambda: ("linux", "x86_64"))
    monkeypatch.setattr(measure, "accelerator_available", lambda *args: True)
    monkeypatch.setattr(measure, "pinned_model", lambda path: value["model"])
    monkeypatch.setattr(measure, "dataset_grant", lambda path: (
        value["job"]["dataset"], value["dataset_manifest"]))
    def forbidden_executor(*args):
        raise AssertionError("No acquisition is allowed before explicit approval and request validation")
    monkeypatch.setattr(measure, "LocalExecutor", forbidden_executor)
    return SimpleNamespace(model_manifest=tmp_path / "synthetic.json", dataset=tmp_path, workspace=tmp_path,
        workload="lora", timeout_seconds=600, output=tmp_path / "result.json", yes=yes), value


def test_measurement_downloads_require_explicit_yes_before_executor(monkeypatch, tmp_path, capsys):
    args, value = measurement_setup(monkeypatch, tmp_path, yes=False)
    previous = os.umask(0o077)
    try:
        with pytest.raises(PlanError, match="measurement_approval_required"):
            measure.measure(args)
    finally:
        os.umask(previous)
    notice = json.loads(capsys.readouterr().err)
    runtime = value["runtime"]
    assert notice["maximum_download_bytes"] == runtime["download_bytes"] + sum(
        item["download_bytes"] for item in runtime["extra_artifacts"]) + value["model"]["size_bytes"]
    assert notice["server_consent_verified"] is False


def test_approved_measurement_builds_only_local_request_without_fake_lease(monkeypatch, tmp_path):
    args, _ = measurement_setup(monkeypatch, tmp_path, yes=True)
    requests = []
    def checked(spec):
        assert validate_request(spec)
        requests.append(spec)
        raise PlanError("stop_after_request_validation")
    monkeypatch.setattr(measure, "validate_request", checked)
    previous = os.umask(0o077)
    try:
        with pytest.raises(PlanError, match="stop_after_request_validation"):
            measure.measure(args)
    finally:
        os.umask(previous)
    assert requests[0]["schema_version"] == LOCAL_CUDA_TRAINING_REQUEST
    assert requests[0]["scope"] == "local_measurement"
