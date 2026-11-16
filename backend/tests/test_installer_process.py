"""Process-mode reconnection must not require deleting an expired installation."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest


CHECK_PROCESS = runpy.run_path(str(Path(__file__).parents[1] / "agent-install.py"))["check_existing_process"]
CHECK_SERVICE = CHECK_PROCESS.__globals__["check_existing_service"]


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

    script = Path(__file__).parents[1] / "agent-install.py"
    result = subprocess.run([sys.executable, str(script), "http://127.0.0.1:1", str(tmp_path), "--check-stopped"],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 1

    assert pidfile.read_text() == str(os.getpid())


@pytest.mark.parametrize("pid", ["0", "-1", "not-a-pid", "999999999999999999999"])
def test_invalid_recorded_pid_is_preserved_without_process_group_probe(tmp_path, pid):
    pidfile = tmp_path / "service.pid"
    pidfile.write_text(pid)

    with pytest.raises(ValueError, match="Invalid recorded service PID"):
        CHECK_PROCESS(tmp_path)

    assert pidfile.read_text() == pid


@pytest.mark.parametrize("active,sub,main,control,allowed", [
    ("activating", "start", "12", "0", False),
    ("deactivating", "stop-sigterm", "12", "0", False),
    ("inactive", "dead", "12", "0", False),
    ("inactive", "dead", "0", "12", False),
    ("inactive", "dead", "0", "0", True),
    ("failed", "failed", "0", "0", True),
])
def test_linux_update_requires_stopped_state_and_zero_processes(tmp_path, monkeypatch,
                                                              active, sub, main, control, allowed):
    data = tmp_path / "training-data"
    data.write_bytes(b"preserve existing data")
    monkeypatch.setattr(CHECK_SERVICE.__globals__["platform"], "system", lambda: "Linux")
    monkeypatch.setattr(CHECK_SERVICE.__globals__["shutil"], "which", lambda _: "/bin/systemctl")
    output = f"LoadState=loaded\nActiveState={active}\nSubState={sub}\nMainPID={main}\nControlPID={control}\n"
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=output))
    if allowed:
        CHECK_SERVICE(tmp_path)
    else:
        with pytest.raises(ValueError):
            CHECK_SERVICE(tmp_path)
    assert data.read_bytes() == b"preserve existing data"


def test_loaded_launch_agent_without_plist_still_blocks_update(tmp_path, monkeypatch):
    data = tmp_path / "training-data"
    data.write_bytes(b"preserve existing data")
    monkeypatch.setattr(CHECK_SERVICE.__globals__["platform"], "system", lambda: "Darwin")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    with pytest.raises(ValueError):
        CHECK_SERVICE(tmp_path)
    assert data.read_bytes() == b"preserve existing data"
