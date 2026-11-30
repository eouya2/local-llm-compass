"""Installer continuation; enrollment code is read privately, never from arguments."""
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
import uuid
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


def check_existing_service(root):
    check_existing_process(root)
    record = root / "service-mode"
    if record.is_symlink():
        raise ValueError("Symlink service-mode record refused.")
    mode = record.read_text(encoding="ascii").strip() if record.exists() else None
    if mode not in {None, "process", "launchd", "systemd"}:
        raise ValueError("Invalid service-mode record.")
    if mode == "process":
        return
    label = "org.llm-compass.agent." + hashlib.sha256(str(root).encode()).hexdigest()[:12]
    if platform.system() == "Darwin":
        domain = f"gui/{os.getuid()}"
        state = subprocess.run(["launchctl", "print", domain + "/" + label],
                               capture_output=True, text=True, timeout=10)
        if state.returncode == 0:
            # KeepAlive is off, so a LaunchAgent whose agent exited (expired credential, server away) stays
            # loaded. Like an inactive systemd unit without a PID it is stopped: install() boots it out.
            lines = [line.strip() for line in (getattr(state, "stdout", None) or "").splitlines()]
            plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
            if ("state = not running" in lines and not any(line.startswith("pid = ") for line in lines)
                    and plist.is_file() and not plist.is_symlink()):
                return
            raise ValueError("Existing LaunchAgent preserved; boot it out before updating or reconnecting.")
        available = subprocess.run(["launchctl", "print", domain],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        if state.returncode != 113 or available.returncode != 0:
            raise ValueError("Could not confirm the existing LaunchAgent is absent; installation preserved.")
    elif platform.system() == "Linux":
        if not shutil.which("systemctl"):
            raise ValueError("Cannot verify the legacy service manager; installation preserved.")
        state = subprocess.run(
            ["systemctl", "--user", "show", label + ".service", "--no-pager",
             "--property=LoadState,ActiveState,SubState,MainPID,ControlPID"],
            capture_output=True, text=True, timeout=10)
        properties = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
        if (state.returncode != 0 or properties.get("LoadState") not in {"loaded", "not-found", "masked"}
                or properties.get("ActiveState") not in {"inactive", "failed"}
                or properties.get("SubState") not in {"dead", "failed"}
                or properties.get("MainPID") != "0" or properties.get("ControlPID") != "0"):
            raise ValueError("Existing user service is not confirmed stopped; installation preserved.")


def owner_post(server, path, body):
    """POST as the local owner: the web proxy authorizes header-less loopback requests exactly as it
    does for the browser UI on this PC (single local owner); no owner token is held here."""
    parsed = urlsplit(server)
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parsed.hostname, parsed.port, timeout=20)
    try:
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json",
                           "Accept": "application/json", "Idempotency-Key": uuid.uuid4().hex})
        response = connection.getresponse()
        data = response.read(65537)
        if response.status not in (200, 201) or len(data) > 65536:
            raise ValueError(f"Local server refused {path.rsplit('/', 1)[-1]} (HTTP {response.status}); "
                             "use the install command from the web page instead.")
        return json.loads(data)
    finally:
        connection.close()


def self_enroll(server, root):
    """App mode: issue this PC's one-time install code here instead of asking the user to copy it.

    A previous installation's host is reused so its job history stays with this PC."""
    host_id = None
    config = root / "credential.json"
    if config.is_file() and not config.is_symlink():
        try:
            saved = json.loads(config.read_text(encoding="utf-8"))
            if saved.get("server_url") == server and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", saved["host_id"]):
                host_id = saved["host_id"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            host_id = None
    if host_id is not None:
        try:
            return owner_post(server, f"/api/v1/hosts/{host_id}/install-command", {})["install_code"]
        except ValueError:
            pass  # The host is gone (or not this owner's): register this PC again.
    name = (os.environ.get("COMPASS_HOST_NAME") or platform.node().split(".")[0]).strip() or "this-pc"
    host_id = owner_post(server, "/api/v1/hosts", {"name": name[:128]})["host_id"]
    return owner_post(server, f"/api/v1/hosts/{host_id}/install-command", {})["install_code"]


def main():
    server, root = sys.argv[1], Path(sys.argv[2])
    if sys.argv[3:] == ["--check-stopped"]:
        check_existing_service(root)
        return
    check_existing_process(root)
    if os.environ.get("COMPASS_INSTALL_SELF_ENROLL") == "1":
        code = self_enroll(server, root)
    elif os.environ.get("COMPASS_INSTALL_CODE_STDIN") == "1":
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
    record = root / "service-mode"
    if record.is_symlink():
        raise ValueError("Symlink service-mode record refused.")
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
        record.write_text("launchd\n", encoding="ascii")
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(destination)], check=True)
        print("User launchd service installed; active heartbeats renew the scoped credential.")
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
        record.write_text("systemd\n", encoding="ascii")
        subprocess.run(["systemctl", "--user", "enable", "--now", label], check=True)
        print("User systemd service installed; runs only while the user manager is available.")
    else:
        pidfile = root / "service.pid"
        if pidfile.exists():
            raise ValueError("Existing process-mode service preserved; stop its recorded process before reconnecting.")
        record.write_text("process\n", encoding="ascii")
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
