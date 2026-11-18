"""Exercise the service CLI against HTTP, including persisted renewed credentials."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import stat
import subprocess
import sys

import test_connection
from test_connection import credential, error_payload, runner

endpoint = test_connection.endpoint


def test_service_persists_renewal_before_later_authentication_failure(endpoint, tmp_path):
    initial = datetime.now(timezone.utc) + timedelta(minutes=1)
    renewed = initial + timedelta(hours=1)
    server = endpoint(
        {"payload": runner(credential_expires_at=renewed.isoformat())},
        {"payload": []},
        {"payload": None},
        {"status": 401, "payload": error_payload("UNAUTHENTICATED")},
    )
    tmp_path.chmod(0o700)
    (tmp_path / "jobs").mkdir(mode=0o700)
    path = tmp_path / "credential.json"
    original = {
        "server_url": server.url, "host_id": "host-1", "runner_id": "runner-1",
        "heartbeat_interval": 0.01, "credential": credential(expires_at=initial.isoformat()),
    }
    path.write_text(json.dumps(original), encoding="utf-8")
    path.chmod(0o600)
    source = Path(__file__).resolve().parents[1] / "src"
    process = subprocess.run(
        [sys.executable, "-m", "compass_agent", "service", "--config", str(path)],
        env=dict(os.environ, PYTHONPATH=str(source)), capture_output=True, text=True, timeout=20,
    )
    assert process.returncode == 2, process.stderr
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert datetime.fromisoformat(saved["credential"]["expires_at"]) == renewed
    assert saved["credential"]["access_token"] == original["credential"]["access_token"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert all(not item["path"].endswith("/enrollment") for item in server.requests)
    assert original["credential"]["access_token"] not in process.stdout + process.stderr
