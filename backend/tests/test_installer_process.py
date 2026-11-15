"""Process-mode reconnection must not require deleting an expired installation."""
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


CHECK_PROCESS = runpy.run_path(str(Path(__file__).parents[1] / "agent-install.py"))["check_existing_process"]


def test_reaped_service_pid_no_longer_blocks_reconnection(tmp_path):
    with subprocess.Popen([sys.executable, "-c", "pass"]) as process:
        process.wait(timeout=10)
    pidfile = tmp_path / "service.pid"
    pidfile.write_text(str(process.pid))

    CHECK_PROCESS(tmp_path)

    assert not pidfile.exists()


def test_live_process_is_preserved_before_reenrollment(tmp_path):
    pidfile = tmp_path / "service.pid"
    pidfile.write_text(str(os.getpid()))

    with pytest.raises(ValueError, match="Existing process-mode service preserved"):
        CHECK_PROCESS(tmp_path)

    assert pidfile.read_text() == str(os.getpid())


@pytest.mark.parametrize("pid", ["0", "-1", "not-a-pid", "999999999999999999999"])
def test_invalid_recorded_pid_is_preserved_without_process_group_probe(tmp_path, pid):
    pidfile = tmp_path / "service.pid"
    pidfile.write_text(pid)

    with pytest.raises(ValueError, match="Invalid recorded service PID"):
        CHECK_PROCESS(tmp_path)

    assert pidfile.read_text() == pid
