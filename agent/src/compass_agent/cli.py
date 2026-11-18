"""Local diagnosis, authenticated connection and offline HW-03 installation plans."""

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
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=destination.parent, prefix=".hardware-",
                                         suffix=".tmp", delete=False) as handle:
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


def positive_bytes(value):
    try:
        size = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("max-bytes must be a positive integer") from None
    if not 0 < size <= 2 ** 63 - 1:
        raise argparse.ArgumentTypeError("max-bytes must be in 1..2^63-1")
    return size


def _bounded_int(name, low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(name + " must be an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError("{} must be in {}..{}".format(name, low, high))
        return number

    return parse


def _resolved(path):
    try:
        return path.resolve()
    except (RuntimeError, ValueError):
        # Python <=3.12 uses RuntimeError for symlink loops; invalid paths vary.
        raise OSError from None


def _plan_command(args):
    try:
        from .planning import build_plan, verify_plan
        from .planning_validation import MAX_INPUT_BYTES, PlanError, load_json
    except ModuleNotFoundError as error:
        if error.name not in {"jsonschema", "packaging"}:
            raise
        print("Plan commands require the optional agent[plan] dependencies.", file=sys.stderr)
        return 2
    try:
        if args.command in {"plan", "preflight"}:
            output = _resolved(args.output)
            protected = [args.input]
            if args.command == "preflight":
                protected.extend(path for path in (args.artifacts, args.plan) if path is not None)
            if any(output == _resolved(path) for path in protected):
                raise PlanError("input_output_conflict")
            if args.output.exists() and not args.force:
                print("Output already exists; choose a new file or use --force.", file=sys.stderr)
                return 1
        value = load_json(args.input)
        if args.command == "check-plan":
            verify_plan(value, args.expected_digest)
            print("Plan integrity and local expiry verified; no installation permission granted.")
            return 0
        if args.command == "preflight":
            from .preflight import preflight

            mapping = load_json(args.artifacts)
            if (not isinstance(mapping, dict)
                    or any(not isinstance(path, str) or not path for path in mapping.values())):
                raise PlanError("invalid_artifact_map")
            paths = {key: str(args.artifacts.parent / path) for key, path in mapping.items()}
            for path in paths.values():
                source = _resolved(Path(path))
                if output == source or (source.is_dir() and output.is_relative_to(source)):
                    raise PlanError("artifact_output_conflict")
            reviewed = load_json(args.plan) if args.plan is not None else None
            document = preflight(value, paths, args.workspace, plan=reviewed,
                                 expected_digest=args.expected_digest, max_bytes=args.max_bytes)
        else:
            document = build_plan(value)
        # Never save a successful result that check-plan cannot read back.
        encoded_size = 1  # write_report's trailing newline
        encoder = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
        for chunk in encoder.iterencode(document):
            encoded_size += len(chunk.encode("utf-8"))
            if encoded_size > MAX_INPUT_BYTES:
                raise PlanError("preflight_too_large" if args.command == "preflight" else "plan_too_large")
        write_report(document, args.output, overwrite=args.force)
    except PlanError as error:
        print("HW-03: " + str(error), file=sys.stderr)
        return 2
    except OSError:
        print("Could not read or save the plan; check files and permissions.", file=sys.stderr)
        return 1
    print("HW-03 " + document["status"] + "; no installation or download executed.")
    if args.command == "preflight" and document["status"] == "verified":
        print("Artifact integrity and local workspace capacity verified; no execution permission granted.")
        return 0
    if document["status"] == "planned":
        print("Local review digest: " + document["digest"])
        print("Backend submission and execution remain blocked; this is not consent.")
        return 0
    for issue in document["issues"]:
        print(issue["code"] + (" at " + issue["field"] if issue["field"] else ""))
    return 2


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


def _job_factory(args):
    """Load the packaged runtime profiles before enrollment so a broken install consumes no secret."""
    from .job_worker import JobSettings, JobWorker, LocalExecutor, load_profiles

    workspace = args.job_workspace
    if workspace.is_symlink() or not workspace.is_dir():
        raise ValueError("invalid_job_workspace")
    options = {"run_timeout_seconds": args.job_timeout,
               "download_timeout_seconds": args.job_download_timeout}
    if args.job_threads is not None:
        options["threads"] = args.job_threads
    settings = JobSettings(**options)
    executor = LocalExecutor(workspace.resolve(), settings)
    profiles = load_profiles()
    # Stops the server is still owed survive an agent restart (job_worker.JobWorker._pending_stops).
    state_path = workspace.resolve() / "pending-stops.json"

    def create(client, emit, stop, renew_interval):
        return JobWorker(client, executor, settings, emit=emit, stop=stop,
                         renew_interval=renew_interval, profiles=profiles, state_path=state_path)

    return create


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
        jobs = None
        if args.job_workspace is not None and not args.once:
            try:
                jobs = _job_factory(args)
            except ModuleNotFoundError as error:
                if error.name not in {"jsonschema", "packaging"}:
                    raise
                emit(connection_event("connection_failed", reason="job_dependencies_missing"))
                return 2
        client = AgentClient(args.server_url, args.host_id, args.runner_id,
                             timeout=args.timeout,
                             allow_insecure_loopback=args.allow_insecure_loopback)
        def terminate(signum, frame):
            terminated.append(signum)
            stop.set()
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGTERM, terminate)
        result = run_session(client, _read_enrollment_secret(args.enrollment_secret_stdin),
                             args.heartbeat_interval,
                             diagnose=lambda: collect(args.fastfetch, args.detect_timeout),
                             emit=emit, once=args.once, stop=stop, jobs=jobs)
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
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["tui"]:
        # The terminal app owns its arguments (see compass_agent.tui.main).
        try:
            from .tui import main as tui_main
        except ModuleNotFoundError as error:
            if (error.name or "").split(".")[0] not in ("textual", "rich"):
                raise
            print("The terminal app needs the 'tui' extra (Textual); reinstall with the app installer.", file=sys.stderr)
            return 2
        return tui_main(argv[1:])
    parser = argparse.ArgumentParser(description="Diagnose hardware, connect the agent or prepare offline install plans")
    commands = parser.add_subparsers(dest="command", required=True)
    detect = commands.add_parser("detect", help="Read Fastfetch inventory and save a report")
    detect.add_argument("--output", required=True, type=Path)
    detect.add_argument("--fastfetch", default="fastfetch", help="Installed Fastfetch executable")
    detect.add_argument("--timeout", default=10.0, type=positive_timeout,
                        help="Seconds per subprocess (default: 10)")
    detect.add_argument("--force", action="store_true", help="Replace the existing output atomically")
    detect.add_argument("--inventory-only", action="store_true",
                        help="Use only Fastfetch; skip optional memory, GPU and runtime probes")
    plan = commands.add_parser("plan", help="Generate a plan without installing or downloading")
    plan.add_argument("--input", required=True, type=Path, help="HW-03 request JSON")
    plan.add_argument("--output", required=True, type=Path)
    plan.add_argument("--force", action="store_true", help="Replace the existing output atomically")
    check = commands.add_parser("check-plan", help="Check integrity and expiry, not authorization")
    check.add_argument("--input", required=True, type=Path, help="Previously generated plan JSON")
    check.add_argument("--expected-digest", required=True, help="Digest retained from plan review")
    preflight_parser = commands.add_parser(
        "preflight", help="Inspect local artifact bytes and workspace disk without installation"
    )
    preflight_parser.add_argument("--input", required=True, type=Path, help="HW-03 request JSON")
    preflight_parser.add_argument("--artifacts", required=True, type=Path,
                                  help="JSON artifact ID to local file/OCI-layout path map")
    preflight_parser.add_argument("--workspace", required=True, type=Path,
                                  help="Existing local inspection workspace; not executor attestation")
    preflight_parser.add_argument("--output", required=True, type=Path)
    preflight_parser.add_argument("--plan", type=Path, help="Optional previously reviewed plan JSON")
    preflight_parser.add_argument("--expected-digest", help="Required with --plan")
    preflight_parser.add_argument("--max-bytes", type=positive_bytes, default=1024 ** 3,
                                  help="Total raw and expanded bytes read (default: 1 GiB)")
    preflight_parser.add_argument("--force", action="store_true",
                                  help="Atomically replace output, never an input or artifact")
    doctor = commands.add_parser("doctor", help="Check installed diagnostic prerequisites; never install")
    doctor.add_argument("--fastfetch", default="fastfetch")
    doctor.add_argument("--timeout", default=10.0, type=positive_timeout)
    doctor.add_argument("--output", type=Path, help="Save JSON instead of printing it")
    doctor.add_argument("--force", action="store_true")
    connect = commands.add_parser("connect", help="Enroll, maintain a foreground connection, serve "
                                                  "server-requested hardware diagnostics and, with "
                                                  "--job-workspace, leased CPU inference jobs")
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
    connect.add_argument("--fastfetch", default="fastfetch",
                         help="Installed Fastfetch executable for requested diagnostics")
    connect.add_argument("--detect-timeout", default=10.0, type=positive_timeout,
                         help="Seconds per diagnostic subprocess (default: 10)")
    connect.add_argument("--job-workspace", type=Path,
                         help="Existing private directory; enables claiming leased CPU inference jobs "
                              "(verified downloads cached under cache/, runs under jobs/)")
    connect.add_argument("--job-timeout", default=600, type=_bounded_int("job-timeout", 1, 3600),
                         help="Seconds the inference process may run (1..3600, default: 600)")
    connect.add_argument("--job-download-timeout", default=600.0, type=positive_timeout,
                         help="Minimum seconds per pinned runtime/model acquisition; large files get "
                              "at least size / 512 KiB/s (default: 600)")
    connect.add_argument("--job-threads", type=_bounded_int("job-threads", 1, 256),
                         help="CPU threads for inference (default: physical cores of the fastest core tier, 'hw.perflevel0' on macOS, at most 256)")
    service = commands.add_parser("service", help="Run an explicitly installed user service until credential expiry")
    service.add_argument("--config", required=True, type=Path)
    service.add_argument("--enroll", action="store_true", help="Read enrollment JSON from stdin and save a private credential")
    commands.add_parser("tui", help="Terminal app: diagnose, recommend, consent, run and train on this PC",
                        add_help=False)
    args = parser.parse_args(argv)
    if args.command == "service":
        from .service import run
        return run(args.config, enroll=args.enroll)
    if args.command == "doctor":
        return _doctor(args)
    if args.command == "connect":
        return _connect(args)
    if args.command != "detect":
        return _plan_command(args)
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
