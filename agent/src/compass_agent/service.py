"""Explicit user-service enrollment/resume; credentials never appear in argv or output."""
import json
import os
import signal
import stat
import sys
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace

from .connection import AgentClient, ConnectionFailure

# Transient failures (timeouts, dropped transports, 5xx) are retried 1, 2, 4 ... 60 s apart while the
# saved credential is unexpired; the service never re-enrolls on its own.
RECONNECT_BACKOFF = (1.0, 60.0)


def private(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("private_file_required")


def run(config_path, *, enroll=False):
    from .cli import _job_factory, write_report
    from .collect import collect
    from .session import run_session

    client = None
    previous = None
    try:
        parent = config_path.parent
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("private_directory_required")
        if config_path.exists() or config_path.is_symlink():
            private(config_path)
        if enroll:
            raw = sys.stdin.buffer.read(16385)
            if len(raw) > 16384:
                raise ValueError("invalid_configuration")
            value = json.loads(raw)
        else:
            private(config_path)
            value = json.loads(config_path.read_bytes())
        client = AgentClient(value["server_url"], value["host_id"], value["runner_id"],
                             allow_insecure_loopback=value["server_url"].startswith("http://"))
        if enroll:
            client.enroll(value.pop("enrollment_secret"))
            client.heartbeat()
            value["credential"] = client.credential()
            write_report(value, config_path, overwrite=True)
            print("Agent enrollment and heartbeat accepted; private credential saved.")
            return 0
        client.resume(value["credential"])
        persisted_expiry = client.expires_at

        def checkpoint_credential():
            nonlocal persisted_expiry
            expiry = client.expires_at
            if expiry is None:
                raise ConnectionFailure("auth_required")
            now = datetime.now(timezone.utc)
            if persisted_expiry <= now + (expiry - now) / 2:
                value["credential"] = client.credential()
                write_report(value, config_path, overwrite=True)
                persisted_expiry = expiry

        options = SimpleNamespace(job_workspace=parent / "jobs", job_timeout=3600,
                                  job_download_timeout=600.0, job_threads=None)
        jobs = _job_factory(options)
        stop = Event()
        previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
        return run_session(client, None, value["heartbeat_interval"], diagnose=lambda: collect("fastfetch", 10),
                           emit=lambda event: print(json.dumps(event), flush=True), jobs=jobs, stop=stop, resume=True,
                           credential_updated=checkpoint_credential, reconnect=RECONNECT_BACKOFF)
    except ConnectionFailure as error:
        print("Agent service stopped: " + error.code + "; owner must reconnect after expiry.", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError):
        print("Agent service stopped: invalid private configuration or I/O.", file=sys.stderr)
        return 2
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if client is not None:
            client.close()
