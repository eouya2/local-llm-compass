"""Capacity and medium of the volume holding the user's home directory, and of the system volume.

Free space is what the reporting user could write at observation time; it is not
a reservation. The medium is the OS flag of the device that holds that volume, so
a fixed SSD elsewhere in the machine never describes a home on another disk.
"""
from __future__ import annotations

import sys

from .normalize import observed, unknown
from .probe import add_error, add_evidence, parse_json, run_probe


# Only byte counts and ssd/hdd leave the isolated child. Paths, labels and device
# numbers do not, and a hung network home directory is bounded by the caller's timeout.
STORAGE_SCRIPT = r'''
import json
import os
import re
import shutil
import subprocess
import sys


def unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def mount_source(path, mountinfo):
    """/dev source of the innermost mount holding path, else None."""
    best, source = "", None
    for line in mountinfo.splitlines():
        fields = line.split()
        _, separator, tail = line.partition(" - ")
        if not separator or len(fields) < 5 or len(tail.split()) < 2:
            continue
        point = unescape(fields[4])
        inside = path == point or path.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):  # a later mount hides an earlier one
            best, source = point, tail.split()[1]
    return source if source and source.startswith("/dev/") else None


def block_flags(node, depth=0):
    """Rotational flags of every disk under a sysfs block node, through partitions and dm/md."""
    if depth > 8:
        return {None}
    if os.path.exists(os.path.join(node, "partition")):
        node = os.path.dirname(node)
    members = os.path.join(node, "slaves")
    names = sorted(os.listdir(members)) if os.path.isdir(members) else []
    if names:
        flags = set()
        for name in names:
            flags |= block_flags(os.path.realpath(os.path.join(members, name)), depth + 1)
        return flags
    if "/devices/virtual/" in node:
        return {None}  # loop, zram, nbd: the backing medium is not visible here
    try:
        with open(os.path.join(node, "queue", "rotational"), encoding="ascii") as stream:
            return {stream.read(8).strip()}
    except OSError:
        return {None}


def linux_medium(path):
    device = os.stat(path).st_dev
    if os.major(device) == 0:
        # btrfs, NFS, overlay and tmpfs use anonymous numbers; mountinfo names the source.
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as stream:
            source = mount_source(os.path.realpath(path), stream.read(4194304))
        if source is None:
            return None
        device = os.stat(source).st_rdev
    node = os.path.realpath("/sys/dev/block/%d:%d" % (os.major(device), os.minor(device)))
    if not os.path.isdir(node):
        return None
    return {frozenset({"0"}): "ssd", frozenset({"1"}): "hdd"}.get(frozenset(block_flags(node)))


def macos_medium(path):
    done = subprocess.run(["/bin/df", "-P", path], capture_output=True, text=True,
                          timeout=10, stdin=subprocess.DEVNULL)
    lines = done.stdout.splitlines() if done.returncode == 0 else []
    device = lines[-1].split()[0] if len(lines) == 2 and lines[-1].split() else ""
    if not re.fullmatch(r"/dev/disk[0-9]+(?:s[0-9]+)*", device):
        return None  # network or synthetic file system
    done = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", device], capture_output=True,
                          timeout=10, stdin=subprocess.DEVNULL)
    if done.returncode:
        return None
    import plistlib
    solid = plistlib.loads(done.stdout).get("SolidState")
    return ("ssd" if solid else "hdd") if isinstance(solid, bool) else None


def windows_volume_device(path, kernel32):
    """\\\\.\\Volume{GUID} of the volume that holds path, or None.

    A folder mount (e.g. an HDD mounted at C:\\Data) is its own volume, so the
    drive letter of path must not be used; the mount point is resolved instead.
    """
    import ctypes
    mount = ctypes.create_unicode_buffer(32768)
    if not kernel32.GetVolumePathNameW(os.path.abspath(path), mount, len(mount)):
        return None
    volume = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeNameForVolumeMountPointW(mount.value, volume, len(volume)):
        return None  # UNC/network or other non-volume mount
    name = volume.value
    if not re.fullmatch(r"\\\\\?\\Volume\{[0-9A-Fa-f-]{36}\}\\", name):
        return None
    if kernel32.GetDriveTypeW(name) not in (2, 3):  # removable or fixed only
        return None
    return "\\\\.\\" + name[4:-1]


def windows_medium(path):
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    kernel32.GetVolumePathNameW.restype = wintypes.BOOL
    kernel32.GetVolumeNameForVolumeMountPointW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    kernel32.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL
    kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    device = windows_volume_device(path, kernel32)
    if device is None:
        return None
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                         wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                         wintypes.LPVOID]
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    # Zero access rights suffice for a property query; no read access to the volume.
    handle = kernel32.CreateFileW(device, 0, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return None
    try:
        # STORAGE_PROPERTY_QUERY{StorageDeviceSeekPenaltyProperty, PropertyStandardQuery}
        query = (wintypes.DWORD * 3)(7, 0, 0)
        result = (ctypes.c_ubyte * 12)()  # DEVICE_SEEK_PENALTY_DESCRIPTOR
        size = wintypes.DWORD()
        ok = kernel32.DeviceIoControl(handle, 0x2D1400, query, ctypes.sizeof(query), result,
                                      ctypes.sizeof(result), ctypes.byref(size), None)
    finally:
        kernel32.CloseHandle(handle)
    if not ok or size.value < 9:
        return None  # e.g. a volume spanning several disks
    return "hdd" if result[8] else "ssd"


MEDIUM = {"linux": linux_medium, "macos": macos_medium, "windows": windows_medium}


def volume(path, platform):
    usage = shutil.disk_usage(path)
    try:
        medium = MEDIUM[platform](path)
    except Exception:
        medium = None  # an unmapped volume keeps its capacity but not a medium
    return os.stat(path).st_dev, {"total": usage.total, "available": usage.free, "medium": medium}


def collect():
    platform = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    if platform is None:
        return {"reason": "probe_not_implemented"}
    home = os.path.expanduser("~")
    if not os.path.isabs(home):
        return {"reason": "missing_field"}
    home_device, user_data = volume(home, platform)
    result = {"platform": platform, "user_data": user_data, "system": None}
    if platform == "macos":
        # APFS system and data volumes share one container's free space.
        return result
    root = (os.environ.get("SystemDrive") or "C:") + "\\" if platform == "windows" else "/"
    try:
        root_device, system = volume(root, platform)
    except OSError:
        return result
    if root_device != home_device:
        result["system"] = system
    return result


if __name__ == "__main__":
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
_FIELDS = ("total_bytes", "available_bytes", "medium")
_SOURCE = ("Python shutil.disk_usage of the user's home volume in an isolated child; medium from the OS "
           "flag of the device holding that volume (Linux sysfs rotational through partitions and "
           "device-mapper, macOS diskutil SolidState, Windows seek-penalty query); paths and device "
           "identifiers discarded; free space is not a reservation")


def _volume(value):
    if (not isinstance(value, dict) or set(value) != {"total", "available", "medium"}
            or type(value["total"]) is not int or type(value["available"]) is not int
            or not 0 <= value["available"] <= value["total"] or value["total"] <= 0
            or value["medium"] not in ("ssd", "hdd", None)):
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
                if not isinstance(reason, str) or reason not in _REASONS or len(data) != 1:
                    raise ValueError()
            else:
                if set(data) != {"platform", "user_data", "system"}:
                    raise ValueError()
                report_os = report["system"]["os"]["value"]
                if data["platform"] not in {"linux", "macos", "windows"} or (
                        report_os is not None and data["platform"] != report_os):
                    raise ValueError()
                _volume(data["user_data"])
                if data["system"] is not None:
                    _volume(data["system"])
        except (ValueError, TypeError, RecursionError):
            reason = "parse_error"
    evidence_id = add_evidence(report, "storage-probe", _SOURCE)
    storage["evidence_ids"].append(evidence_id)
    user_data["evidence_ids"] = [evidence_id]
    if reason:
        for field in _FIELDS:
            user_data[field] = unknown(reason, evidence_id)
        add_error(report, reason, [f"/storage/volumes/0/{field}" for field in _FIELDS],
                  "Storage observation unavailable; no free space or medium inferred.")
        return

    # A virtual disk's flag describes the emulated device, not the host's medium.
    virtual = report["system"]["execution_context"]["value"] in {"wsl", "vm", "container"}

    def fill(volume, observation):
        volume["total_bytes"] = observed(observation["total"], evidence_id)
        volume["available_bytes"] = observed(observation["available"], evidence_id, "medium")
        if virtual:
            volume["medium"] = unknown("virtualization_boundary", evidence_id)
        elif observation["medium"]:
            # Device-reported flags; USB bridges and some controllers can misreport them.
            volume["medium"] = observed(observation["medium"], evidence_id, "medium")
        else:
            volume["medium"] = unknown("not_measured", evidence_id)

    fill(user_data, data["user_data"])
    if data["system"] is not None:
        system = dict(id="system", role="system", scope="execution_environment",
                      evidence_ids=[evidence_id])
        fill(system, data["system"])
        storage["volumes"].append(system)
