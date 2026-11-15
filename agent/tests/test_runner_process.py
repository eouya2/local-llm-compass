"""Real bounded processes; no network, downloaded runtimes, or shell execution."""
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

from compass_agent.planning_validation import PlanError
from compass_agent.runner_process import ProcessRunner


SUPPORTED = os.name == "posix" and sys.platform in {"linux", "darwin"}
requires_posix = pytest.mark.skipif(not SUPPORTED, reason="Linux/macOS process containment")


def runner(tmp_path, script, *, timeout=5, cap=1024 * 1024, env=None):
    return ProcessRunner([sys.executable, "-I", "-u", "-c", script], tmp_path,
                         os.environ.copy() if env is None else env,
                         timeout_seconds=timeout, log_limit_bytes=cap)


def await_file(path, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size:
            return path.read_text()
        time.sleep(0.01)
    pytest.fail("child did not publish its ready marker")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # An orphan zombie is not running; some Linux container PID 1s never reap.
    if sys.platform == "linux":
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                            capture_output=True, text=True, timeout=2, check=False)
    return bool(result.stdout.strip()) and not result.stdout.strip().startswith("Z")


def assert_dead(pid):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not alive(pid):
            return
        time.sleep(0.02)
    pytest.fail("owned descendant remains alive")


@requires_posix
def test_output_nonzero_exit_and_private_logs(tmp_path):
    process = runner(tmp_path, "import sys; print('hello'); print('bad', file=sys.stderr); sys.exit(7)")
    assert process.start() is process
    result = process.wait()
    assert result == dict(state="failed", returncode=7, stdout_bytes=6, stderr_bytes=4)
    paths = process.logs()
    assert paths["stdout"].read_bytes() == b"hello\n"
    assert paths["stderr"].read_bytes() == b"bad\n"
    for path in paths.values():
        assert path.parent == tmp_path
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    result["state"] = "changed"
    assert process.wait()["state"] == "failed"


@requires_posix
def test_drains_both_pipes_beyond_pipe_capacity(tmp_path):
    process = runner(tmp_path, """
import os, threading
threads = [threading.Thread(target=os.write, args=(fd, bytes([64 + fd]) * 1048576))
           for fd in (1, 2)]
for thread in threads: thread.start()
for thread in threads: thread.join()
""", cap=3 * 1024 * 1024)
    result = process.start().wait()
    assert result == dict(state="succeeded", returncode=0,
                          stdout_bytes=1048576, stderr_bytes=1048576)
    assert process.logs()["stdout"].read_bytes() == b"A" * 1048576
    assert process.logs()["stderr"].read_bytes() == b"B" * 1048576


@requires_posix
def test_no_shell_stdin_eof_cwd_and_explicit_environment(tmp_path):
    argv = [sys.executable, "-I", "-c",
            "import os,sys; assert sys.stdin.read() == ''; "
            "assert os.environ['RUNNER_TEST'] == 'explicit'; "
            "open('relative-marker', 'w').write(sys.argv[1])", "$(touch unexpected)"]
    process = ProcessRunner(argv, tmp_path, {"RUNNER_TEST": "explicit"},
                            timeout_seconds=3, log_limit_bytes=100)
    assert process.start().wait()["state"] == "succeeded"
    assert (tmp_path / "relative-marker").read_text() == "$(touch unexpected)"
    assert not (tmp_path / "unexpected").exists()


@requires_posix
def test_monotonic_timeout_kills_term_ignoring_process(tmp_path):
    process = runner(tmp_path, """
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open('ready', 'w').write(str(os.getpid()))
while True: time.sleep(1)
""", timeout=0.6)
    started = time.monotonic()
    process.start()
    pid = int(await_file(tmp_path / "ready"))
    result = process.wait()
    assert result["state"] == "timed_out"
    assert result["returncode"] == -signal.SIGKILL
    assert time.monotonic() - started < 3
    assert_dead(pid)


@requires_posix
def test_timeout_runs_without_wait_call(tmp_path):
    process = runner(tmp_path, "import time; time.sleep(30)", timeout=0.1).start()
    time.sleep(0.8)
    started = time.monotonic()
    assert process.wait()["state"] == "timed_out"
    assert time.monotonic() - started < 0.5


@requires_posix
@pytest.mark.parametrize("action,state", [("stop", "stopped"), ("cancel", "cancelled")])
def test_requested_termination_during_concurrent_wait(tmp_path, action, state):
    process = runner(tmp_path, "import time; open('ready', 'w').write('yes'); time.sleep(30)")
    process.start()
    await_file(tmp_path / "ready")
    results = []
    waiter = threading.Thread(target=lambda: results.append(process.wait()))
    waiter.start()
    getattr(process, action)()
    getattr(process, action)()
    waiter.join(timeout=3)
    assert not waiter.is_alive()
    assert results[0]["state"] == state
    assert results[0]["returncode"] < 0
    process.stop()
    process.cancel()
    assert process.start() is process
    assert process.wait() == results[0]


@pytest.mark.parametrize("action,state", [("stop", "stopped"), ("cancel", "cancelled")])
def test_request_before_start_is_idempotent_and_prevents_launch(tmp_path, action, state):
    process = runner(tmp_path, "open('must-not-run', 'w').write('bad')")
    getattr(process, action)()
    process.stop()
    process.cancel()
    assert process.start() is process
    assert process.wait() == dict(state=state, returncode=None, stdout_bytes=0, stderr_bytes=0)
    assert not (tmp_path / "must-not-run").exists()
    assert not any(path.exists() for path in process.logs().values())


@requires_posix
def test_normal_completion_is_stable_after_stop_cancel_and_restart(tmp_path):
    process = runner(tmp_path, "print('once')")
    process.start()
    process.start()
    expected = process.wait()
    process.stop()
    process.cancel()
    process.start()
    assert expected["state"] == "succeeded"
    assert process.wait() == expected
    assert process.logs()["stdout"].read_bytes() == b"once\n"


@requires_posix
@pytest.mark.parametrize("action", ["complete", "stop", "cancel", "timeout"])
def test_descendants_and_inherited_pipes_are_cleaned(tmp_path, action):
    descendant = """
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open('descendant-ready', 'w').write(str(os.getpid()))
while True: time.sleep(1)
"""
    script = f"""
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-I', '-u', '-c', {descendant!r}])
while not os.path.exists('descendant-ready'): time.sleep(0.01)
open('ready', 'w').write(str(child.pid))
{'pass' if action == 'complete' else 'time.sleep(30)'}
"""
    process = runner(tmp_path, script, timeout=0.8 if action == "timeout" else 5)
    started = time.monotonic()
    process.start()
    pid = int(await_file(tmp_path / "ready"))
    try:
        if action in {"stop", "cancel"}:
            getattr(process, action)()
        result = process.wait()
        assert result["state"] == {"complete": "succeeded", "stop": "stopped",
                                   "cancel": "cancelled", "timeout": "timed_out"}[action]
        assert time.monotonic() - started < 3
        assert_dead(pid)
    finally:
        # Keep a failing cleanup regression from leaking its test descendant.
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


@requires_posix
@pytest.mark.parametrize("cap", [0, 100, 65537])
def test_combined_output_limit_never_exceeded(tmp_path, cap):
    process = runner(tmp_path, """
import os
while True:
    os.write(1, b'a' * 8192)
    os.write(2, b'b' * 8192)
""", cap=cap)
    started = time.monotonic()
    result = process.start().wait()
    assert result["state"] == "output_limit"
    assert result["stdout_bytes"] + result["stderr_bytes"] == cap
    assert sum(path.stat().st_size for path in process.logs().values()) == cap
    assert time.monotonic() - started < 3


@requires_posix
def test_exact_output_limit_is_success(tmp_path):
    process = runner(tmp_path, "import os; os.write(1, b'12345'); os.write(2, b'67890')", cap=10)
    assert process.start().wait() == dict(state="succeeded", returncode=0,
                                        stdout_bytes=5, stderr_bytes=5)


def test_wait_before_start_has_sanitized_error(tmp_path):
    with pytest.raises(PlanError, match="^process_not_started$"):
        runner(tmp_path, "pass").wait()


@requires_posix
def test_spawn_failure_is_sanitized_and_stable(tmp_path):
    process = ProcessRunner([str(tmp_path / "secret-nonexistent-executable")], tmp_path, {},
                            timeout_seconds=1, log_limit_bytes=100)
    for call in (process.start, process.wait, process.start):
        with pytest.raises(PlanError, match="^process_start_failed$"):
            call()
    process.stop()
    process.cancel()


@requires_posix
def test_existing_log_symlink_is_not_followed(tmp_path):
    target = tmp_path / "private-target"
    target.write_text("unchanged")
    (tmp_path / "stdout.log").symlink_to(target)
    process = runner(tmp_path, "open('must-not-run', 'w').write('bad')")
    with pytest.raises(PlanError, match="^process_start_failed$"):
        process.start()
    assert target.read_text() == "unchanged"
    assert not (tmp_path / "must-not-run").exists()


def test_windows_is_explicitly_unsupported_before_launch(tmp_path, monkeypatch):
    process = runner(tmp_path, "open('must-not-run', 'w').write('bad')")
    monkeypatch.setattr("compass_agent.runner_process.sys.platform", "win32")
    with pytest.raises(PlanError, match="^unsupported_process_platform$"):
        process.start()
    assert not (tmp_path / "must-not-run").exists()
    assert not any(path.exists() for path in process.logs().values())


@pytest.mark.parametrize("timeout,cap", [(0, 1), (-1, 1), (float('inf'), 1),
                                         (float('nan'), 1), (True, 1), (1, -1), (1, True)])
def test_invalid_limits_fail_before_launch(tmp_path, timeout, cap):
    with pytest.raises(PlanError, match="^invalid_process_limits$"):
        runner(tmp_path, "pass", timeout=timeout, cap=cap)


@requires_posix
def test_signal_handler_can_cancel_reentrantly(tmp_path):
    process = runner(tmp_path, "import time; time.sleep(30)").start()
    previous = signal.signal(signal.SIGUSR1, lambda _signum, _frame: process.cancel())
    try:
        # A CLI signal can interrupt start() while it holds its lifecycle lock.
        with process._lock:
            signal.raise_signal(signal.SIGUSR1)
        assert process.wait()["state"] == "cancelled"
    finally:
        signal.signal(signal.SIGUSR1, previous)
        process.cancel()
        process.wait()


@pytest.mark.parametrize("stdout,stderr,code,expected", [
    ("42 Z\n7 S\n", "", 0, True),
    ("42 Z\n42 S\n", "", 0, False),
    ("42 R+\n", "", 0, False),
    ("42\n", "", 0, False),
    ("", "", 0, False),
    ("42 Z\n", "warning", 0, False),
    ("42 Z\n", "", 1, False),
])
def test_darwin_permission_fallback_requires_complete_zombie_only_snapshot(
        monkeypatch, stdout, stderr, code, expected):
    from compass_agent import collect, runner_process

    def system_snapshot(*args, **kwargs):
        return subprocess.CompletedProcess([], code, stdout, stderr)

    monkeypatch.setattr(collect, "_run", system_snapshot)
    assert runner_process._darwin_group_has_no_live_members(42) is expected


@requires_posix
def test_stdin_file_feeds_the_child_and_logs_take_the_prefix(tmp_path):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("private prompt\n")
    process = ProcessRunner([sys.executable, "-I", "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
                            tmp_path, os.environ.copy(), timeout_seconds=5, log_limit_bytes=4096,
                            stdin_path=prompt, log_prefix="install-")
    assert process.logs() == {"stdout": tmp_path / "install-stdout.log", "stderr": tmp_path / "install-stderr.log"}
    result = process.start().wait()
    assert result["state"] == "succeeded"
    assert (tmp_path / "install-stdout.log").read_text() == "PRIVATE PROMPT\n"
    assert not (tmp_path / "stdout.log").exists()


@requires_posix
def test_stdin_symlink_is_never_followed_and_bad_prefix_is_rejected(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("secret")
    (tmp_path / "link.txt").symlink_to(target)
    process = ProcessRunner([sys.executable, "-I", "-c", "pass"], tmp_path, os.environ.copy(), timeout_seconds=5,
                            log_limit_bytes=4096, stdin_path=tmp_path / "link.txt")
    with pytest.raises(PlanError, match="process_start_failed"):
        process.start()
    with pytest.raises(PlanError, match="invalid_process_arguments"):
        ProcessRunner(["true"], tmp_path, {}, timeout_seconds=5, log_limit_bytes=1, log_prefix="../x")


SERVER_SCRIPT = """
import signal, sys, time
def done(signum, frame):
    print("cleaning up before exit", flush=True)
    sys.exit({code})
signal.signal(signal.SIGTERM, done if {handles} else signal.SIG_IGN)
open({ready!r}, "w").write("ready")
while True:
    time.sleep(0.05)
"""


@requires_posix
@pytest.mark.parametrize("code,handles,state,returncode", [
    (0, True, "succeeded", 0),  # a server that exits cleanly on SIGTERM
    (3, True, "failed", 3),
    (0, False, "failed", -signal.SIGKILL),  # ignores SIGTERM: killed after the grace period
])
def test_finish_ends_a_server_and_its_exit_status_decides(tmp_path, code, handles, state, returncode):
    ready = tmp_path / "ready"
    process = runner(tmp_path, SERVER_SCRIPT.format(code=code, handles=handles, ready=str(ready)))
    process.start()
    await_file(ready)
    assert process.finished() is False
    started = time.monotonic()
    process.finish(30 if handles else 0.5)  # an exited server does not wait out its grace
    result = process.wait()
    assert (result["state"], result["returncode"]) == (state, returncode)
    assert process.finished() is True and time.monotonic() - started < 3
    process.stop()  # after completion nothing changes
    assert process.wait()["state"] == state


@requires_posix
def test_finish_rejects_an_invalid_grace(tmp_path):
    process = runner(tmp_path, "pass")
    for grace in (0, -1, float("inf"), True, "1"):
        with pytest.raises(PlanError, match="invalid_process_limits"):
            process.finish(grace)


@requires_posix
def test_process_cwd_is_separate_from_private_log_directory(tmp_path):
    cwd = tmp_path / "empty-cwd"
    cwd.mkdir(mode=0o500)
    process = ProcessRunner([sys.executable, "-I", "-c", "import os; print(os.getcwd())"],
        tmp_path, os.environ.copy(), timeout_seconds=3, log_limit_bytes=4096, process_cwd=cwd)
    assert process.start().wait()["state"] == "succeeded"
    assert process.logs()["stdout"].parent == tmp_path
    assert process.logs()["stdout"].read_text().strip() == str(cwd.resolve())
    assert list(cwd.iterdir()) == []
    assert stat.S_IMODE(cwd.stat().st_mode) == 0o500
