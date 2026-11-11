"""Local diagnosis, prerequisite checks and explicit authenticated connection."""

from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import signal
import sys
import tempfile
import warnings
from pathlib import Path
from threading import Event

from .collect import collect


def write_report(report, destination, *, overwrite=False):
    """Publish a complete UTF-8 JSON file without exposing a partial write.

    Same-directory temporary files are private (0600). A hard link publishes
    without clobbering an existing path; --force uses atomic replacement instead.
    The destination's parent must already exist.
    """
    destination = Path(destination)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         prefix=".hardware-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(temporary, destination)
        else:
            os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def positive_timeout(value):
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a positive number") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("timeout must be finite and positive")
    return seconds


def _read_enrollment_secret(from_stdin):
    if from_stdin:
        value = sys.stdin.readline(4098)
        if len(value) > 4097:
            raise ValueError("invalid_secret")
        return value.rstrip("\r\n")
    if not sys.stdin.isatty():
        raise ValueError("secret_input_required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("One-time enrollment secret (not saved): ")


def _connect(args):
    from .connection import AgentClient, ConnectionFailure
    from .session import connection_event, run_session

    def emit(event):
        print(json.dumps(event, ensure_ascii=False, allow_nan=False), flush=True)

    client = None
    stop = Event()
    terminated = []
    previous = None
    try:
        client = AgentClient(args.server_url, args.host_id, args.runner_id,
                             timeout=args.timeout,
                             allow_insecure_loopback=args.allow_insecure_loopback)
        def terminate(signum, frame):
            terminated.append(signum)
            stop.set()
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGTERM, terminate)
        result = run_session(client, _read_enrollment_secret(args.enrollment_secret_stdin),
                             args.heartbeat_interval, emit=emit, once=args.once, stop=stop)
        return 128 + terminated[-1] if terminated else result
    except ConnectionFailure as exc:
        emit(connection_event("connection_failed", reason=exc.code, http_status=exc.http_status))
        return 2
    except BrokenPipeError:
        return 1
    except (ValueError, EOFError, OSError, getpass.GetPassWarning):
        emit(connection_event("connection_failed", reason="invalid_input_or_io"))
        return 2
    except KeyboardInterrupt:
        emit(connection_event("closed", reason="interrupted"))
        return 130
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        if client is not None:
            client.close()


def _doctor(args):
    from .readiness import readiness

    try:
        if args.output and args.output.exists() and not args.force:
            print("Output already exists; choose a new file or use --force.", file=sys.stderr)
            return 1
        report = readiness(args.fastfetch, args.timeout)
        if args.output:
            write_report(report, args.output, overwrite=args.force)
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        return 2 if report["readiness"] == "blocked" else 0
    except (OSError, ValueError):
        print("Could not check or save local prerequisites.", file=sys.stderr)
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local hardware diagnosis and agent connection")
    commands = parser.add_subparsers(dest="command", required=True)
    detect = commands.add_parser("detect", help="Read Fastfetch inventory and save a report")
    detect.add_argument("--output", required=True, type=Path)
    detect.add_argument("--fastfetch", default="fastfetch", help="Installed Fastfetch executable")
    detect.add_argument("--timeout", default=10.0, type=positive_timeout,
                        help="Seconds per subprocess (default: 10)")
    detect.add_argument("--force", action="store_true", help="Replace the existing output atomically")
    detect.add_argument("--inventory-only", action="store_true",
                        help="Use only Fastfetch; skip optional memory, GPU and runtime probes")
    doctor = commands.add_parser("doctor", help="Check installed diagnostic prerequisites; never install")
    doctor.add_argument("--fastfetch", default="fastfetch")
    doctor.add_argument("--timeout", default=10.0, type=positive_timeout)
    doctor.add_argument("--output", type=Path, help="Save JSON instead of printing it")
    doctor.add_argument("--force", action="store_true")
    connect = commands.add_parser("connect", help="Enroll and maintain an authenticated foreground connection")
    connect.add_argument("--server-url", required=True, help="Trusted HTTPS API origin")
    connect.add_argument("--host-id", required=True)
    connect.add_argument("--runner-id", required=True)
    connect.add_argument("--heartbeat-interval", required=True, type=positive_timeout,
                         help="Seconds from the agreed server lifecycle policy; no implicit default")
    connect.add_argument("--timeout", default=10.0, type=positive_timeout)
    connect.add_argument("--enrollment-secret-stdin", action="store_true",
                         help="Read a one-time secret from stdin, not argv; otherwise prompt securely")
    connect.add_argument("--once", action="store_true",
                         help="Check one enrollment and heartbeat, then forget the credential and exit")
    connect.add_argument("--allow-insecure-loopback", action="store_true",
                         help="Explicit development-only HTTP on literal loopback addresses")
    args = parser.parse_args(argv)
    if args.command == "doctor":
        return _doctor(args)
    if args.command == "connect":
        return _connect(args)
    try:
        if args.output.exists() and not args.force:
            print("Output already exists; choose a new file or use --force.", file=sys.stderr)
            return 1
        report = collect(args.fastfetch, args.timeout, inventory_only=args.inventory_only)
        write_report(report, args.output, overwrite=args.force)
    except (OSError, ValueError):
        print("Could not save the report; check the output directory and permissions.", file=sys.stderr)
        return 1
    count = len(report["errors"])
    print(f"HW-01 report saved; {count} collection error(s). Unknown fields are not zero or unsupported.")
    return 2 if count else 0
