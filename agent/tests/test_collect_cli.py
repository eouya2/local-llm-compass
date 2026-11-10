"""Process failures, fixed probe configuration and atomic CLI output."""

import errno
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from compass_agent import cli
from compass_agent.collect import CONFIG, OutputLimitExceeded, _run, context_signals
from compass_agent.normalize import normalize

collector = importlib.import_module("compass_agent.collect")


def result(stdout="[]", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@pytest.mark.parametrize("exc,code", [
    (FileNotFoundError("/Users/private/secret"), "command_unavailable"),
    (PermissionError("/home/private/token"), "permission_denied"),
    (subprocess.TimeoutExpired("private-token", 1, stderr="secret"), "timeout"),
    (OSError("private-token"), "not_collected"),
    (UnicodeDecodeError("utf8", b"\xff", 0, 1, "private"), "parse_error"),
])
def test_process_failure_is_report_data(monkeypatch, exc, code):
    def fail(*args, **kwargs):
        raise exc
    monkeypatch.setattr(collector, "_run", fail)
    report = collector.collect()
    assert code in {item["code"] for item in report["errors"]}
    assert report["cpu"]["model"]["value"] is None
    assert report["gpu_inventory"]["status"] == "unknown"
    assert "private" not in json.dumps(report)
    assert "secret" not in json.dumps(report)


@pytest.mark.parametrize("probe,code", [
    (result("not json", "private"), "parse_error"),
    (result("[NaN]"), "parse_error"),
    (result("[Infinity]"), "parse_error"),
    (result("[" * 2000), "parse_error"),
    (result("x" * (1024 * 1024 + 1)), "parse_error"),
    (result(stderr="permission denied /home/private", returncode=1), "permission_denied"),
    (result(stderr="timed out private-token", returncode=1), "timeout"),
    (result(stderr="detection failed private-token", returncode=1), "not_collected"),
])
def test_unusable_output_is_sanitized(monkeypatch, probe, code):
    responses = iter([result("2.61.0\n"), probe])
    monkeypatch.setattr(collector, "_run", lambda *args, **kwargs: next(responses))
    report = collector.collect()
    assert code in {item["code"] for item in report["errors"]}
    assert "private" not in json.dumps(report)


def test_fixed_config_ignores_user_configuration(monkeypatch):
    calls = []
    def run(executable, args, timeout, *, config=None):
        calls.append((executable, args, timeout, config))
        return result("2.61.0\n") if args == ["--version-raw"] else result()
    monkeypatch.setattr(collector, "_run", run)
    collector.collect("/chosen/fastfetch", timeout=2.5)
    assert calls[1][:3] == ("/chosen/fastfetch", ["--config", "-", "--format", "json"], 2.5)
    assert json.loads(calls[1][3]) == CONFIG
    assert CONFIG["modules"][-1]["hideType"] == "none"
    assert CONFIG["modules"][:4] == ["OS", "Kernel", "CPU", "Memory"]


def test_actual_subprocess_timeout():
    with pytest.raises(subprocess.TimeoutExpired):
        _run(sys.executable, ["-c", "import time; time.sleep(5)"], 0.1)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_noisy_process_is_stopped_while_capturing(stream):
    code = f"import sys; stream=sys.{stream}.buffer\nwhile True: stream.write(b'x'*8192); stream.flush()"
    with pytest.raises(OutputLimitExceeded):
        _run(sys.executable, ["-c", code], 5)


def test_both_pipes_are_drained_without_deadlock():
    code = "import sys; sys.stdout.write('x'*40000); sys.stderr.write('y'*40000)"
    completed = _run(sys.executable, ["-c", code], 5)
    assert completed.returncode == 0
    assert completed.stdout == "x" * 40000
    assert completed.stderr == "y" * 40000


def test_actual_process_uses_arguments_without_shell(tmp_path):
    marker = tmp_path / "must-not-exist"
    text = "$(touch " + str(marker) + ")"
    completed = _run(sys.executable, ["-c", "import sys; print(sys.argv[1])", text], 5)
    assert completed.stdout.strip() == text
    assert not marker.exists()


def test_positive_context_markers_only(tmp_path):
    assert context_signals(tmp_path) == ()
    (tmp_path / ".dockerenv").touch()
    assert context_signals(tmp_path) == ("container",)
    product = tmp_path / "sys/class/dmi/id/product_name"
    product.parent.mkdir(parents=True)
    product.write_text("KVM", encoding="utf-8")
    assert context_signals(tmp_path) == ("container", "vm")


def test_atomic_output_does_not_clobber_existing_file(tmp_path):
    path = tmp_path / "report.json"
    cli.write_report({"a": 1}, path)
    with pytest.raises(FileExistsError):
        cli.write_report({"a": 2}, path)
    assert json.loads(path.read_text()) == {"a": 1}
    cli.write_report({"a": 2}, path, overwrite=True)
    assert json.loads(path.read_text()) == {"a": 2}
    assert not list(tmp_path.glob(".hardware-*"))
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_failed_serialization_preserves_existing_file(tmp_path):
    path = tmp_path / "report.json"
    path.write_text("original", encoding="utf-8")
    with pytest.raises(ValueError):
        cli.write_report({"a": float("nan")}, path, overwrite=True)
    assert path.read_text() == "original"
    assert not list(tmp_path.glob(".hardware-*"))


def test_output_symlink_cannot_overwrite_target(tmp_path):
    target = tmp_path / "original.json"
    target.write_text("original", encoding="utf-8")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation is not permitted on this runner")
    with pytest.raises(FileExistsError):
        cli.write_report({}, link)
    cli.write_report({}, link, overwrite=True)
    assert target.read_text() == "original"
    assert not link.is_symlink()


def test_cli_failure_saves_json_and_returns_two(tmp_path, capsys):
    output = tmp_path / "report.json"
    assert cli.main(["detect", "--output", str(output), "--fastfetch", str(tmp_path / "missing")]) == 2
    report = json.loads(output.read_text())
    assert report["schema_version"] == "0.1.0"
    assert "command_unavailable" in {x["code"] for x in report["errors"]}
    assert str(tmp_path) not in json.dumps(report)
    assert "report saved" in capsys.readouterr().out


def test_cli_success_and_refuses_overwrite_before_collection(tmp_path, monkeypatch):
    report = normalize([])
    report["errors"] = []
    calls = []
    def collect(*args):
        calls.append(args)
        return report
    monkeypatch.setattr(cli, "collect", collect)
    output = tmp_path / "report.json"
    command = ["detect", "--output", str(output)]
    assert cli.main(command) == 0
    assert cli.main(command) == 1
    assert len(calls) == 1
    assert cli.main(command + ["--force"]) == 0


def test_cli_preserves_debian_distribution_without_collection_error(
    tmp_path, monkeypatch, capsys
):
    inventory = (Path(__file__).with_name("fixtures") / "linux-intel-gpu.json").read_text(
        encoding="utf-8"
    )
    responses = iter([result("2.61.0\n"), result(inventory)])
    monkeypatch.setattr(collector, "_run", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(collector, "context_signals", lambda: ())
    output = tmp_path / "report.json"
    assert cli.main(["detect", "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["system"]["distribution"]["value"] == "Debian GNU/Linux"
    assert report["system"]["distribution"]["status"] == "observed"
    assert report["errors"] == []
    assert capsys.readouterr().err == ""


def test_cli_invalid_output_directory_is_safe(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "collect", lambda *args: normalize([]))
    assert cli.main(["detect", "--output", str(tmp_path / "missing" / "result")]) == 1
    assert str(tmp_path) not in capsys.readouterr().err


@pytest.mark.parametrize("error", [errno.ENAMETOOLONG, errno.EACCES])
def test_output_preflight_errors_are_sanitized_before_collection(
    tmp_path, monkeypatch, capsys, error
):
    output = tmp_path / "private-sentinel.json"

    def fail_exists(path):
        raise OSError(error, os.strerror(error), str(path))

    def unexpected_collection(*args):
        pytest.fail("Output preflight failure must not collect hardware")

    monkeypatch.setattr(cli.Path, "exists", fail_exists)
    monkeypatch.setattr(cli, "collect", unexpected_collection)
    assert cli.main(["detect", "--output", str(output)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "Could not save the report; check the output directory and permissions.\n"
    )


def test_module_cli_overlong_output_filename_is_sanitized(tmp_path):
    output = tmp_path / ("private-sentinel-" + "x" * 300 + ".json")
    completed = subprocess.run(
        [sys.executable, "-m", "compass_agent", "detect", "--output", str(output),
         "--fastfetch", str(tmp_path / "missing-fastfetch")],
        capture_output=True, text=True, timeout=5,
    )
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr == (
        "Could not save the report; check the output directory and permissions.\n"
    )
    assert not list(tmp_path.glob(".hardware-*"))


@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf", "wrong"])
def test_invalid_timeout_rejected_before_collection(tmp_path, timeout):
    with pytest.raises(SystemExit) as exc:
        cli.main(["detect", "--output", str(tmp_path / "result"), "--timeout", timeout])
    assert exc.value.code == 2


def test_python_module_cli_is_installed():
    completed = subprocess.run([sys.executable, "-m", "compass_agent", "--help"],
                               capture_output=True, text=True, timeout=5)
    assert completed.returncode == 0
    assert "detect" in completed.stdout
