"""Collect HW-01 observations or generate offline HW-03 installation plans."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path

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
        if args.command == "plan":
            try:
                same_file = args.input.resolve() == args.output.resolve()
            except RuntimeError:
                # Python <=3.12 reports symlink loops as RuntimeError, not OSError.
                raise OSError from None
            if same_file:
                raise PlanError("input_output_conflict")
            if args.output.exists() and not args.force:
                print("Output already exists; choose a new file or use --force.", file=sys.stderr)
                return 1
        value = load_json(args.input)
        if args.command == "check-plan":
            verify_plan(value, args.expected_digest)
            print("Plan integrity and local expiry verified; no installation permission granted.")
            return 0
        document = build_plan(value)
        # Never save a successful result that check-plan cannot read back.
        encoded_size = 1  # write_report's trailing newline
        encoder = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
        for chunk in encoder.iterencode(document):
            encoded_size += len(chunk.encode("utf-8"))
            if encoded_size > MAX_INPUT_BYTES:
                raise PlanError("plan_too_large")
        write_report(document, args.output, overwrite=args.force)
    except PlanError as error:
        print("HW-03: " + str(error), file=sys.stderr)
        return 2
    except OSError:
        print("Could not read or save the plan; check files and permissions.", file=sys.stderr)
        return 1
    print("HW-03 " + document["status"] + "; no installation or download executed.")
    if document["status"] == "planned":
        print("Local review digest: " + document["digest"])
        print("Backend submission and execution remain blocked; this is not consent.")
        return 0
    for issue in document["issues"]:
        print(issue["code"] + (" at " + issue["field"] if issue["field"] else ""))
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect hardware or prepare offline install plans")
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
    args = parser.parse_args(argv)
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
