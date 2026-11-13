"""Write one local HW-01 JSON report. API integration belongs to a later slice."""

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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect local hardware in the HW-01 JSON contract")
    commands = parser.add_subparsers(dest="command", required=True)
    detect = commands.add_parser("detect", help="Read Fastfetch inventory and save a report")
    detect.add_argument("--output", required=True, type=Path)
    detect.add_argument("--fastfetch", default="fastfetch", help="Installed Fastfetch executable")
    detect.add_argument("--timeout", default=10.0, type=positive_timeout,
                        help="Seconds per subprocess (default: 10)")
    detect.add_argument("--force", action="store_true", help="Replace the existing output atomically")
    detect.add_argument("--inventory-only", action="store_true",
                        help="Use only Fastfetch; skip optional memory, GPU and runtime probes")
    args = parser.parse_args(argv)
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
