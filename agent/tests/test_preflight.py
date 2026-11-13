"""Synthetic local artifact fixtures; these are not model/runtime execution proof."""

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
import struct
from types import SimpleNamespace
import zipfile

import pytest

from compass_agent import cli
from compass_agent.artifact_io import ReadBudget, hash_stream, open_regular
from compass_agent.planning import build_plan
from compass_agent.planning_validation import PlanError
from compass_agent.preflight import preflight
from test_planning import NOW, make_request


def local_request(tmp_path, *, now=NOW):
    request = make_request(now=now)
    runtime, model = request["catalog"]["artifacts"]
    executable = (b"\x7fELF\x02\x01\x01" + b"\0" * 9
                  + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, 0, 0, 64, 0, 0, 0, 0, 0))
    runtime_path = tmp_path / "runtime.zip"
    entrypoint = "bin/llama-cli"
    with zipfile.ZipFile(runtime_path, "w") as archive:
        member = zipfile.ZipInfo(entrypoint)
        member.create_system = 3
        member.external_attr = (0o100755 << 16)
        archive.writestr(member, executable)
    runtime.update(checksum="sha256:" + hashlib.sha256(runtime_path.read_bytes()).hexdigest(),
                   download_bytes=runtime_path.stat().st_size, installed_bytes=len(executable))
    request["catalog"]["runtime_environment"]["entrypoint"] = entrypoint
    model_path = tmp_path / "model.gguf"
    model_bytes = struct.pack("<4sIQQ", b"GGUF", 3, 0, 0)
    model_path.write_bytes(model_bytes)
    checksum = "sha256:" + hashlib.sha256(model_bytes).hexdigest()
    model.update(checksum=checksum, download_bytes=len(model_bytes), installed_bytes=len(model_bytes))
    request["catalog"]["model"].update(checksum=checksum, size_bytes=len(model_bytes))
    request["catalog"]["model_layout"]["files"][0].update(checksum=checksum, size_bytes=len(model_bytes))
    return request, {runtime["id"]: str(runtime_path), model["id"]: str(model_path)}


def test_preflight_binds_actual_artifact_checks_to_reviewed_plan_without_installing(tmp_path):
    request, paths = local_request(tmp_path)
    plan = build_plan(request, now=NOW)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    result = preflight(request, paths, tmp_path, plan=plan, expected_digest=plan["digest"], now=NOW)
    assert result["status"] == "verified", result
    assert result["plan_digest"] == plan["digest"]
    assert result["execution_authorized"] is False
    assert {item["status"] for item in result["artifacts"]} == {"verified"}
    assert result["workspace"]["target_host_attested"] is False
    assert str(tmp_path) not in json.dumps(result)
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_missing_reviewed_plan_does_not_hide_successful_content_inspection(tmp_path):
    request, paths = local_request(tmp_path)
    result = preflight(request, paths, tmp_path, now=NOW)
    assert result["status"] == "needs_information"
    assert result["plan_digest"] is None
    assert {item["status"] for item in result["artifacts"]} == {"verified"}
    assert "reviewed_plan_missing" in {issue["code"] for issue in result["issues"]}


def test_unknown_target_remains_unknown_after_artifact_verification(tmp_path):
    request, paths = local_request(tmp_path)
    request["hardware"]["runtimes"][0]["device_ids"] = []
    result = preflight(request, paths, tmp_path, now=NOW)
    assert result["status"] == result["planning_status"] == "needs_information"
    assert {item["status"] for item in result["artifacts"]} == {"verified"}
    assert "runtime_device_binding_missing" in {issue["code"] for issue in result["issues"]}
    assert result["execution_authorized"] is False


def test_changed_artifact_blocks_preflight_even_with_original_plan(tmp_path):
    request, paths = local_request(tmp_path)
    plan = build_plan(request, now=NOW)
    from pathlib import Path
    Path(paths["model"]).write_bytes(b"changed" * 4)
    result = preflight(request, paths, tmp_path, plan=plan, expected_digest=plan["digest"], now=NOW)
    assert result["status"] == "blocked"
    assert next(item for item in result["artifacts"] if item["artifact_id"] == "model")["status"] == "blocked"


def test_changed_request_cannot_reuse_reviewed_plan_digest(tmp_path):
    request, paths = local_request(tmp_path)
    plan = build_plan(request, now=NOW)
    request["version"] += 1
    with pytest.raises(PlanError, match="preflight_request_mismatch"):
        preflight(request, paths, tmp_path, plan=plan, expected_digest=plan["digest"], now=NOW)


def test_freshness_rechecked_without_rewriting_reviewed_plan(tmp_path):
    request, paths = local_request(tmp_path)
    plan = build_plan(request, now=NOW)
    result = preflight(request, paths, tmp_path, plan=plan, expected_digest=plan["digest"],
                       now=NOW + timedelta(seconds=601))
    assert result["status"] == "needs_information"
    assert "hardware_stale" in {issue["code"] for issue in result["issues"]}
    assert result["plan_digest"] == plan["digest"]


def test_missing_artifact_and_budget_exhaustion_are_not_verification_success(tmp_path):
    request, paths = local_request(tmp_path)
    paths.pop("runtime")
    result = preflight(request, paths, tmp_path, now=NOW, max_bytes=1)
    assert result["status"] == "needs_information"
    assert {issue["code"] for issue in result["issues"]} >= {
        "artifact_missing", "inspection_budget_exceeded",
    }
    assert result["bytes_read"] <= 1


def test_unrecognized_runtime_binary_is_not_content_verification_success(tmp_path):
    request, paths = local_request(tmp_path)
    content = b"#!/bin/sh\nexit 0\n"
    with zipfile.ZipFile(paths["runtime"], "w") as archive:
        member = zipfile.ZipInfo("bin/llama-cli")
        member.create_system = 3
        member.external_attr = 0o100755 << 16
        archive.writestr(member, content)
    data = (tmp_path / "runtime.zip").read_bytes()
    request["catalog"]["artifacts"][0].update(
        checksum="sha256:" + hashlib.sha256(data).hexdigest(),
        download_bytes=len(data), installed_bytes=len(content),
    )
    result = preflight(request, paths, tmp_path, now=NOW)
    runtime = next(item for item in result["artifacts"] if item["artifact_id"] == "runtime")
    assert runtime["status"] == "needs_information"
    assert runtime["code"] == "unsupported_binary_format"
    assert result["execution_authorized"] is False


def test_insufficient_workspace_space_blocks_handoff(tmp_path, monkeypatch):
    request, paths = local_request(tmp_path)
    monkeypatch.setattr("compass_agent.preflight.shutil.disk_usage", lambda path: SimpleNamespace(free=0))
    result = preflight(request, paths, tmp_path, now=NOW)
    assert result["status"] == "blocked"
    assert "insufficient_workspace_disk" in {issue["code"] for issue in result["issues"]}


def test_unknown_workspace_does_not_invent_available_space(tmp_path):
    request, paths = local_request(tmp_path)
    result = preflight(request, paths, tmp_path / "missing", now=NOW)
    assert result["workspace"]["free_bytes"] is None
    assert result["status"] == "needs_information"


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, 2 ** 63])
def test_invalid_budget_refused(limit):
    with pytest.raises(PlanError):
        ReadBudget(limit)


def test_regular_file_changed_before_inspection_is_readable(tmp_path):
    path = tmp_path / "rewritten"
    path.write_bytes(b"before")
    expected = b"updated content"
    path.write_bytes(expected)
    os.utime(path, (1_000_000, 1_000_000))
    with open_regular(path, ReadBudget()) as stream:
        checksum, size = hash_stream(stream, expected_size=len(expected))
    assert checksum == "sha256:" + hashlib.sha256(expected).hexdigest()
    assert size == len(expected)


def test_file_mutation_during_inspection_refused(tmp_path):
    path = tmp_path / "artifact"
    path.write_bytes(b"old")
    with pytest.raises(PlanError, match="artifact_changed"):
        with open_regular(path, ReadBudget()) as stream:
            hash_stream(stream, expected_size=3)
            path.write_bytes(b"new-content")


def test_local_artifact_symlink_refused(tmp_path):
    path, link = tmp_path / "target", tmp_path / "link"
    path.write_bytes(b"payload")
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("Symlinks need privileges on this platform")
    with pytest.raises(PlanError, match="artifact_not_regular"):
        with open_regular(link, ReadBudget()):
            pytest.fail("symlink was accepted")


def test_real_cli_preflight_uses_map_relative_paths_and_preserves_inputs(tmp_path):
    request, paths = local_request(tmp_path, now=datetime.now(timezone.utc))
    source, mapping, plan_path = tmp_path / "request.json", tmp_path / "paths.json", tmp_path / "plan.json"
    source.write_text(json.dumps(request), encoding="utf-8")
    from pathlib import Path
    mapping.write_text(json.dumps({key: Path(path).name for key, path in paths.items()}), encoding="utf-8")
    assert cli.main(["plan", "--input", str(source), "--output", str(plan_path)]) == 0
    plan = json.loads(plan_path.read_text())
    output = tmp_path / "inspection.json"
    args = ["preflight", "--input", str(source), "--artifacts", str(mapping),
            "--workspace", str(tmp_path), "--plan", str(plan_path), "--expected-digest", plan["digest"]]
    assert cli.main([*args, "--output", str(output)]) == 0
    result = json.loads(output.read_text())
    assert result["plan_digest"] == plan["digest"] and not result["execution_authorized"]
    for protected in (source, mapping, plan_path, *(Path(path) for path in paths.values())):
        before = protected.read_bytes()
        assert cli.main([*args, "--output", str(protected), "--force"]) == 2
        assert protected.read_bytes() == before
