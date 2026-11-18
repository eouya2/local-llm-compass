"""Narrow install API checks plus opt-in real wheel/runtime install under a temporary HOME."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import signal
import socket
import subprocess
from threading import Thread
import time
from uuid import uuid4

import pytest
import uvicorn

from app import app
import agent_install
import test_runner_lifecycle_database
from test_runner_lifecycle_database import ALICE, BOB, add_host, post

db = test_runner_lifecycle_database.db
http = test_runner_lifecycle_database.http

pytestmark = pytest.mark.database


@pytest.fixture
def bundle(monkeypatch, tmp_path):
    wheel = tmp_path / "example-0-py3-none-any.whl"
    wheel.write_bytes(b"test-only non-installable asset")
    (tmp_path / "manifest.json").write_text(json.dumps({"macos-arm64": [{"path": wheel.name,
        "checksum": "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()}]}))
    monkeypatch.setenv("AGENT_INSTALL_ASSETS", str(tmp_path))
    monkeypatch.setenv("AGENT_INSTALL_ORIGIN", "http://127.0.0.1:8080")


def test_install_owner_code_expiry_replay_and_exchange_once(http, bundle):
    client, engine = http
    host = add_host(client).host_id
    path = f"/hosts/{host}/install-command"
    assert post(client, path, {}, auth=BOB).status_code == 404
    key = uuid4().hex
    issued = post(client, path, {}, key=key)
    assert issued.status_code == 201
    value = issued.json()
    assert issued.headers["Cache-Control"] == "no-store"
    assert post(client, path, {}, key=key).json() == value
    assert all(value["install_code"] not in command for command in value["commands"].values())
    assert all("?" not in download for download in value["downloads"].values())
    with ThreadPoolExecutor(max_workers=2) as workers:
        replies = list(workers.map(lambda _: client.post("/api/v1/agent/install-exchange",
                            json={"install_code": value["install_code"]}), range(2)))
    assert sorted(reply.status_code for reply in replies) == [200, 401]
    accepted = next(reply.json() for reply in replies if reply.status_code == 200)
    assert accepted["host_id"] == host
    assert post(client, path, {}, key=key).status_code == 409
    expired = agent_install.PREFIX + "E" * 43
    with engine.begin() as connection:
        from test_database import sql
        sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,created_at,expires_at)
            VALUES (:id,:runner,'enrollment',:digest,clock_timestamp()-interval '2 hours',clock_timestamp()-interval '1 hour')""",
            id=uuid4().hex, runner=accepted["runner_id"], digest=agent_install.c.secret_digest(expired))
        remaining = sql(connection, "SELECT EXTRACT(EPOCH FROM expires_at-created_at) FROM credentials WHERE secret_hash=:digest",
                        digest=agent_install.c.secret_digest(value["install_code"])).scalar_one()
        assert 599 < remaining <= 600
    assert client.post("/api/v1/agent/install-exchange", json={"install_code": expired}).status_code == 401
    response = client.post("/api/v1/runners/" + accepted["runner_id"] + "/enrollment",
                           json={"enrollment_secret": accepted["enrollment_secret"]})
    assert response.status_code == 200
    auth = {"Authorization": "Bearer " + response.json()["access_token"]}
    assert post(client, "/runners/" + accepted["runner_id"] + "/heartbeat", {"version": "0.1.0"}, auth=auth).status_code == 200
    assert client.get("/api/v1/hosts/" + host, headers=ALICE).json()["connection"] == "online"


def test_script_has_no_query_code_or_untrusted_origin(http, bundle, monkeypatch):
    client, _ = http
    response = client.get("/agent/install.command", headers={"Host": "untrusted.invalid"})
    assert response.status_code == 200
    assert "untrusted.invalid" not in response.text
    assert "@@" not in response.text
    assert "1afd3983237c2a10277345f235be730e9cb49a123e0574ed252dbf3a841a24e4" in response.text
    assert "getpass.getpass" in response.text
    assert client.get("/agent/install.sh?code=never-in-url").status_code == 400
    assert client.get("/agent/wheels/not-allowlisted.whl").status_code == 404
    for origin in ("http://example.com", "https://example.com/other", "https://user:secret@example.com", "https://example.com;echo"):
        monkeypatch.setenv("AGENT_INSTALL_ORIGIN", origin)
        assert client.get("/agent/install.sh").status_code == 503


def test_app_script_is_the_same_pinned_installer_in_self_enrolling_mode(http, bundle):
    client, _ = http
    install, app_script = client.get("/agent/install.sh").text, client.get("/agent/app.sh").text
    assert "mode='install'" in install and "mode='app'" in app_script and "@@" not in app_script
    # Only the mode differs: same runtime pin, wheels and continuation (self-enrolment is in the latter).
    assert app_script.replace("mode='app'", "mode='install'") == install
    assert "def self_enroll" in app_script and "compass_agent tui" in app_script
    assert client.get("/agent/app.sh?code=x").status_code == 400


@pytest.mark.parametrize("upgrade", [False, True])
def test_real_install_temporary_home_heartbeat_and_cleanup(http, monkeypatch, tmp_path, upgrade):
    if os.environ.get("AGENT_INSTALL_SMOKE") != "1":
        pytest.skip("Set AGENT_INSTALL_SMOKE=1 with a built AGENT_INSTALL_ASSETS bundle")
    previous = os.environ.get("AGENT_INSTALL_PREVIOUS_WHEEL")
    if upgrade and not previous:
        pytest.skip("Set AGENT_INSTALL_PREVIOUS_WHEEL to exercise the same-version upgrade")
    client, _ = http
    host = add_host(client).host_id
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server_url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("AGENT_INSTALL_ORIGIN", server_url)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
    thread = Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    script = tmp_path / "install.sh"
    process_pid = None

    def stop_service():
        nonlocal process_pid
        if process_pid is None:
            return
        try:
            os.kill(process_pid, signal.SIGTERM)
            for _ in range(100):
                try:
                    os.kill(process_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                os.kill(process_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process_pid = None

    try:
        issued = post(client, f"/hosts/{host}/install-command", {})
        assert issued.status_code == 201, issued.text
        value = issued.json()
        script.write_text(client.get(value["downloads"]["macos"]).text)
        environment = {**os.environ, "HOME": str(home), "COMPASS_INSTALL_CODE_STDIN": "1", "COMPASS_INSTALL_SERVICE": "process"}
        result = subprocess.run(["sh", str(script)], input=value["install_code"] + "\n", text=True,
                                env=environment, capture_output=True, timeout=180)
        root = home / ".local/share/llm-compass/agent"
        pidfile = root / "service.pid"
        if pidfile.exists():
            process_pid = int(pidfile.read_text())
        assert result.returncode == 0, result.stdout + result.stderr
        assert process_pid is not None
        private = root / "credential.json"
        assert private.stat().st_mode & 0o777 == 0o600
        config = json.loads(private.read_text())
        assert "enrollment_secret" not in config
        assert value["install_code"] not in result.stdout + result.stderr
        assert config["credential"]["access_token"] not in result.stdout + result.stderr
        for _ in range(100):
            if (root / "service.log").exists() and '"state": "connected"' in (root / "service.log").read_text():
                break
            time.sleep(0.1)
        assert '"state": "connected"' in (root / "service.log").read_text()
        assert client.get("/api/v1/hosts/" + host, headers=ALICE).json()["connection"] == "online"
        if upgrade:
            preserved = root / "jobs" / "preserved-training-data.json"
            preserved.write_text('{"keep":true}\n')
            reconnect = post(client, f"/hosts/{host}/install-command", {}).json()
            blocked = subprocess.run(["sh", str(script)], input=reconnect["install_code"] + "\n",
                                     text=True, env=environment, capture_output=True, timeout=30)
            assert blocked.returncode != 0
            assert preserved.read_text() == '{"keep":true}\n'
            stop_service()
            subprocess.run([str(root / "venv/bin/python"), "-m", "pip", "--isolated", "install",
                            "--no-index", "--no-deps", "--force-reinstall", previous],
                           check=True, capture_output=True, text=True, timeout=60)
            refreshed = subprocess.run(["sh", str(script)], input=reconnect["install_code"] + "\n",
                                       text=True, env=environment, capture_output=True, timeout=180)
            if pidfile.exists():
                process_pid = int(pidfile.read_text())
            assert refreshed.returncode == 0, refreshed.stdout + refreshed.stderr
            assert process_pid is not None
            assert preserved.read_text() == '{"keep":true}\n'
            assert reconnect["install_code"] not in refreshed.stdout + refreshed.stderr
            assert client.get("/api/v1/hosts/" + host, headers=ALICE).json()["connection"] == "online"
        print("REAL_INSTALL: pinned CPython+venv+served wheel, secret-free stdout, service heartbeat online, temporary HOME only")
    finally:
        stop_service()
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        import shutil
        shutil.rmtree(home)
        assert not home.exists()
