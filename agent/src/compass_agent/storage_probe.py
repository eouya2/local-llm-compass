"""Capacity of the volume holding the user's home directory, and of the system volume.

Free space is what the reporting user could write at observation time; it is not
a reservation. The disk medium comes from the inventory, not from this probe.
"""
from __future__ import annotations

import sys

from .normalize import observed, unknown
from .probe import add_error, add_evidence, parse_json, run_probe


# Only byte counts leave the isolated child. Paths, labels and device numbers do
# not, and a hung network home directory is bounded by the caller's timeout.
STORAGE_SCRIPT = r'''
import json
import os
import shutil
import sys


def volume(path):
    usage = shutil.disk_usage(path)
    return os.stat(path).st_dev, {"total": usage.total, "available": usage.free}


def collect():
    platform = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    if platform is None:
        return {"reason": "probe_not_implemented"}
    home = os.path.expanduser("~")
    if not os.path.isabs(home):
        return {"reason": "missing_field"}
    home_device, user_data = volume(home)
    result = {"platform": platform, "user_data": user_data, "system": None}
    if platform == "macos":
        # APFS system and data volumes share one container's free space.
        return result
    root = (os.environ.get("SystemDrive") or "C:") + "\\" if platform == "windows" else "/"
    try:
        root_device, system = volume(root)
    except OSError:
        return result
    if root_device != home_device:
        result["system"] = system
    return result


try:
    result = collect()
except PermissionError:
    result = {"reason": "permission_denied"}
except (ValueError, TypeError, AttributeError):
    result = {"reason": "parse_error"}
except Exception:
    result = {"reason": "not_collected"}
print(json.dumps(result, allow_nan=False))
'''

_REASONS = {"permission_denied", "not_collected", "parse_error", "missing_field", "probe_not_implemented"}
_SOURCE = ("Python shutil.disk_usage of the user's home volume in an isolated child; "
           "paths and device identifiers discarded; free space is not a reservation")


def _capacity(value):
    if (not isinstance(value, dict) or set(value) != {"total", "available"}
            or type(value["total"]) is not int or type(value["available"]) is not int
            or not 0 <= value["available"] <= value["total"] or value["total"] <= 0):
        raise ValueError()
    return value


def enrich_storage(report, *, run, timeout):
    """Fill the user-data volume and add a distinct system volume when one exists."""
    storage = report["storage"]
    user_data = storage["volumes"][0]
    data = None
    text, reason = run_probe(run, sys.executable, ["-I", "-c", STORAGE_SCRIPT], timeout)
    if reason is None:
        try:
            data = parse_json(text)
            if not isinstance(data, dict):
                raise ValueError()
            if "reason" in data:
                reason = data["reason"]
                if not isinstance(reason, str) or reason not in _REASONS:
                    raise ValueError()
            else:
                if set(data) != {"platform", "user_data", "system"}:
                    raise ValueError()
                report_os = report["system"]["os"]["value"]
                if data["platform"] not in {"linux", "macos", "windows"} or (
                        report_os is not None and data["platform"] != report_os):
                    raise ValueError()
                _capacity(data["user_data"])
                if data["system"] is not None:
                    _capacity(data["system"])
        except (ValueError, TypeError, RecursionError):
            reason = "parse_error"
    evidence_id = add_evidence(report, "storage-probe", _SOURCE)
    storage["evidence_ids"].append(evidence_id)
    if reason:
        for field in ("total_bytes", "available_bytes"):
            user_data[field] = unknown(reason, evidence_id)
        add_error(report, reason,
                  ["/storage/volumes/0/total_bytes", "/storage/volumes/0/available_bytes"],
                  "Storage capacity observation unavailable; no free space inferred.")
        return

    def fill(volume, capacity):
        volume["total_bytes"] = observed(capacity["total"], evidence_id)
        volume["available_bytes"] = observed(capacity["available"], evidence_id, "medium")
        volume["evidence_ids"] = list(dict.fromkeys([*volume["evidence_ids"], evidence_id]))

    fill(user_data, data["user_data"])
    if data["system"] is not None:
        system = dict(id="system", role="system", scope="execution_environment",
                      medium=dict(user_data["medium"]), evidence_ids=list(user_data["evidence_ids"]))
        fill(system, data["system"])
        storage["volumes"].append(system)
