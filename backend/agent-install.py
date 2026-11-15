"""Installer continuation; enrollment code is read privately, never from arguments."""
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
import warnings


def check_existing_process(root):
    pidfile = root / "service.pid"
    if not pidfile.exists():
        return
    try:
        pid = int(pidfile.read_text())
        if not 0 < pid <= 2**31 - 1:
            raise ValueError
    except ValueError:
        raise ValueError("Invalid recorded service PID; inspect service.pid before reconnecting.") from None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pidfile.unlink()
        return
    raise ValueError("Existing process-mode service preserved; stop its recorded process before reconnecting.")


def main():
    server, root = sys.argv[1], Path(sys.argv[2])
    check_existing_process(root)
    if os.environ.get("COMPASS_INSTALL_CODE_STDIN") == "1":
        code = sys.stdin.readline(256).strip()
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            code = getpass.getpass("One-time install code (hidden, expires in 10 minutes): ")
    parsed = urlsplit(server)
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parsed.hostname, parsed.port, timeout=20)
    try:
        connection.request("POST", "/api/v1/agent/install-exchange", json.dumps({"install_code": code}),
                           {"Content-Type": "application/json"})
        code = None
        response = connection.getresponse()
        data = response.read(16385)
        if response.status != 200 or len(data) > 16384:
            raise ValueError("Install code rejected or exchange unavailable; issue a fresh code in the browser.")
        value = json.loads(data)
        if value["server_url"] != server:
            raise ValueError("Server origin changed; installation stopped.")
    finally:
        connection.close()
    python = str(root / "venv/bin/python")
    config = str(root / "credential.json")
    command = [python, "-m", "compass_agent", "service", "--config", config]
    # Secret exists only in memory and the child's stdin; service saves only the expiring scoped token.
    subprocess.run(command + ["--enroll"], input=json.dumps(value).encode(), check=True)
    value = None
    label = "org.llm-compass.agent." + hashlib.sha256(str(root).encode()).hexdigest()[:12]
    log = str(root / "service.log")
    mode = os.environ.get("COMPASS_INSTALL_SERVICE", "auto")
    if mode not in {"auto", "process"}:
        raise ValueError("Invalid service mode")
    if platform.system() == "Darwin" and mode == "auto":
        destination = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink():
            raise ValueError("Symlink service file refused")
        if destination.exists():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(destination)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        destination.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": command,
            "RunAtLoad": True, "KeepAlive": False, "WorkingDirectory": str(root),
            "StandardOutPath": log, "StandardErrorPath": log, "Umask": 0o077}))
        destination.chmod(0o600)
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(destination)], check=True)
        print("User launchd service installed; no automatic credential renewal.")
    elif platform.system() == "Linux" and mode == "auto" and shutil.which("systemctl") and subprocess.run(
            ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        destination = Path.home() / ".config/systemd/user" / (label + ".service")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink():
            raise ValueError("Symlink service file refused")
        # systemd argument quoting, not shell interpolation; percent specifiers must be escaped.
        quoted = " ".join('"' + part.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"' for part in command)
        if destination.exists():
            subprocess.run(["systemctl", "--user", "stop", label], check=True)
        destination.write_text("[Unit]\nDescription=LLM Compass agent (expiring owner credential)\n[Service]\n"
                               "Type=simple\nUMask=0077\nExecStart=" + quoted + "\nRestart=no\n"
                               "[Install]\nWantedBy=default.target\n")
        destination.chmod(0o600)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", label], check=True)
        print("User systemd service installed; runs only while the user manager is available.")
    else:
        pidfile = root / "service.pid"
        if pidfile.exists():
            raise ValueError("Existing process-mode service preserved; stop its recorded process before reconnecting.")
        with open(log, "ab") as output:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        pidfile.write_text(str(process.pid))
        print("No user service manager used: background process only; no restart after logout/reboot.")


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (OSError, KeyError, subprocess.SubprocessError, getpass.GetPassWarning):
        print("Installation did not complete. No system packages/drivers changed. Check code expiry and user-service availability.", file=sys.stderr)
        sys.exit(1)
