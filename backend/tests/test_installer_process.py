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


@pytest.mark.parametrize("output,plist,allowed", [
    ("gui/501/x = {\n\tstate = not running\n\tlast exit code = 2\n\tendpoints = {\n\t\tstate = active\n\t}\n}\n", True, True),
    ("gui/501/x = {\n\tstate = running\n\tpid = 4242\n}\n", True, False),
    ("gui/501/x = {\n\tstate = not running\n\tpid = 4242\n}\n", True, False),
    ("gui/501/x = {\n\tstate = not running\n}\n", False, False),
])
def test_exited_launch_agent_can_be_reconnected_but_a_live_one_is_preserved(tmp_path, monkeypatch,
                                                                            output, plist, allowed):
    root = tmp_path / "agent"
    root.mkdir()
    label = "org.llm-compass.agent." + CHECK_SERVICE.__globals__["hashlib"].sha256(str(root).encode()).hexdigest()[:12]
    if plist:
        (tmp_path / "Library/LaunchAgents").mkdir(parents=True)
        (tmp_path / "Library/LaunchAgents" / (label + ".plist")).write_bytes(b"plist")
    monkeypatch.setattr(CHECK_SERVICE.__globals__["platform"], "system", lambda: "Darwin")
    monkeypatch.setattr(CHECK_SERVICE.__globals__["Path"], "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=output))
    if allowed:
        CHECK_SERVICE(root)
    else:
        with pytest.raises(ValueError, match="LaunchAgent preserved"):
            CHECK_SERVICE(root)


SELF_ENROLL = CHECK_PROCESS.__globals__["self_enroll"]


@pytest.fixture
def owner_server():
    """Stand-in for the local web proxy: records owner POSTs; host 'host_gone' no longer exists."""
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body, bool(self.headers.get("Idempotency-Key")), self.headers.get("Authorization")))
            if self.path == "/api/v1/hosts":
                status, value = 201, {"host_id": "host_new"}
            elif self.path == "/api/v1/hosts/host_gone/install-command":
                status, value = 404, {"message": "Host not found"}
            else:
                status, value = 201, {"install_code": "lc_install_" + self.path.split("/")[4]}
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", calls
    server.shutdown()


def test_app_mode_reuses_this_pcs_host_and_never_sends_a_token(tmp_path, owner_server):
    server, calls = owner_server
    (tmp_path / "credential.json").write_text(f'{{"server_url": "{server}", "host_id": "host_saved", "credential": "x"}}')
    assert SELF_ENROLL(server, tmp_path) == "lc_install_host_saved"
    assert calls == [("/api/v1/hosts/host_saved/install-command", {}, True, None)]


def test_app_mode_registers_this_pc_when_its_host_is_gone_or_unknown(tmp_path, owner_server, monkeypatch):
    server, calls = owner_server
    monkeypatch.setenv("COMPASS_HOST_NAME", "studio")
    (tmp_path / "credential.json").write_text(f'{{"server_url": "{server}", "host_id": "host_gone"}}')
    assert SELF_ENROLL(server, tmp_path) == "lc_install_host_new"
    # A config saved for another server is ignored.
    (tmp_path / "credential.json").write_text('{"server_url": "http://127.0.0.1:1", "host_id": "host_saved"}')
    assert SELF_ENROLL(server, tmp_path) == "lc_install_host_new"
    assert [(path, body) for path, body, _, _ in calls] == [
        ("/api/v1/hosts/host_gone/install-command", {}), ("/api/v1/hosts", {"name": "studio"}),
        ("/api/v1/hosts/host_new/install-command", {}),
        ("/api/v1/hosts", {"name": "studio"}), ("/api/v1/hosts/host_new/install-command", {})]
