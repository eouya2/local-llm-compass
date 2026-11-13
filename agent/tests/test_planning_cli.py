"""Real planner CLI boundaries; all recommendation/catalog data is synthetic."""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from compass_agent import cli
from test_planning import make_request


def request_file(tmp_path):
    request = make_request(now=datetime.now(timezone.utc))
    source = tmp_path / "request.json"
    source.write_text(json.dumps(request), encoding="utf-8")
    return source, request


def test_plan_cli_preserves_full_scope_and_checks_external_digest(tmp_path, capsys):
    source, request = request_file(tmp_path)
    output = tmp_path / "plan.json"
    assert cli.main(["plan", "--input", str(source), "--output", str(output)]) == 0
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["plan"]["request"] == request
    assert saved["backend_preview"]["submission_allowed"] is False
    assert saved["execution_authorized"] is False
    assert cli.main(["check-plan", "--input", str(output),
                     "--expected-digest", saved["digest"]]) == 0
    saved["plan"]["request"]["version"] += 1
    output.write_text(json.dumps(saved), encoding="utf-8")
    assert cli.main(["check-plan", "--input", str(output),
                     "--expected-digest", saved["digest"]]) == 2
    assert "sha256:" not in capsys.readouterr().err


def test_plan_cli_cannot_overwrite_its_input_even_with_force(tmp_path):
    source, _ = request_file(tmp_path)
    before = source.read_bytes()
    assert cli.main(["plan", "--input", str(source), "--output", str(source), "--force"]) == 2
    assert source.read_bytes() == before


def test_placeholder_cli_records_block_without_execution_plan(tmp_path):
    source, request = request_file(tmp_path)
    request["recommendation_request"]["placeholder"] = True
    request["recommendation_response"]["placeholder"] = True
    source.write_text(json.dumps(request), encoding="utf-8")
    output = tmp_path / "blocked.json"
    assert cli.main(["plan", "--input", str(source), "--output", str(output)]) == 2
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["status"] != "planned"
    assert saved["plan"] is None and saved["digest"] is None
    assert saved["execution_authorized"] is False


def test_duplicate_json_does_not_save_or_disclose_input(tmp_path, capsys):
    source = tmp_path / "private-input.json"
    source.write_text('{"private-secret": 1, "private-secret": 2}', encoding="utf-8")
    output = tmp_path / "plan.json"
    assert cli.main(["plan", "--input", str(source), "--output", str(output)]) == 2
    assert not output.exists()
    captured = capsys.readouterr()
    assert "private-secret" not in captured.err
    assert str(source) not in captured.err
    assert "duplicate_json_key" in captured.err


def test_expanded_plan_cannot_replace_output_with_an_unreadable_document(tmp_path, capsys):
    from compass_agent.planning_validation import MAX_INPUT_BYTES

    source, request = request_file(tmp_path)
    request["recommendation_response"]["selected"]["reasons"] = [""]
    base_size = len(json.dumps(request, separators=(",", ":")).encode("utf-8"))
    request["recommendation_response"]["selected"]["reasons"] = [
        "x" * (MAX_INPUT_BYTES - base_size - 128)
    ]
    source.write_text(json.dumps(request, separators=(",", ":")), encoding="utf-8")
    assert source.stat().st_size < MAX_INPUT_BYTES
    output = tmp_path / "plan.json"
    output.write_text("previous-reviewed-plan", encoding="utf-8")
    assert cli.main(["plan", "--input", str(source), "--output", str(output), "--force"]) == 2
    assert output.read_text(encoding="utf-8") == "previous-reviewed-plan"
    assert "plan_too_large" in capsys.readouterr().err


def test_symlink_loop_is_a_sanitized_file_error(tmp_path, capsys):
    first, second = tmp_path / "private-a", tmp_path / "private-b"
    try:
        first.symlink_to(second.name)
        second.symlink_to(first.name)
    except OSError:
        pytest.skip("Creating symlinks requires privileges on this platform")
    assert cli.main(["plan", "--input", str(first),
                     "--output", str(tmp_path / "plan.json")]) == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert str(tmp_path) not in captured.err
    assert not (tmp_path / "plan.json").exists()


@pytest.mark.parametrize("case", [
    "python_digits", "abi_digits", "deployment_major", "deployment_minor", "tag_product",
])
def test_untrusted_tag_metadata_is_rejected_without_hanging(tmp_path, case):
    request = make_request("mlx-native", now=datetime.now(timezone.utc))
    environment = request["catalog"]["runtime_environment"]
    if case == "python_digits":
        environment["python_version"] = "3.13." + "9" * 5000
    elif case == "abi_digits":
        environment["abi"] = "cp" + "9" * 5000
    elif case == "deployment_major":
        environment["platform_tag"] = "macosx_1000000000_0_arm64"
    elif case == "deployment_minor":
        environment["platform_tag"] = "macosx_15_1000000000_arm64"
    else:
        tags = [".".join(prefix + str(i) for i in range(250)) for prefix in "pax"]
        request["catalog"]["artifacts"][0]["source"] = (
            "https://artifacts.example.org/mlx-1.2.3-" + "-".join(tags) + ".whl"
        )
    source, output = tmp_path / "request.json", tmp_path / "plan.json"
    source.write_text(json.dumps(request), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "compass_agent", "plan",
         "--input", str(source), "--output", str(output)],
        env=dict(os.environ, PYTHONPATH=str(Path(cli.__file__).parents[1])),
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
    if case == "tag_product":
        assert "wheel_tag_expansion_limit" in result.stderr
