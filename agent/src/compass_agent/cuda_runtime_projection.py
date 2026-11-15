"""Immutable CUDA wheel projection on private installed bytes, without loading code."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import struct
import zipfile
import time

from .artifact_files import (
    _cuda_training_wheel_excluded_member, _elf_metadata, _safe_name, verify_linux_native_closure,
)
from .artifact_io import ReadBudget, hash_stream, open_regular
from .cuda_training_contract import is_cuda_training_request
from .plan_contracts.cuda_training_contract import (
    CUDA_TRAINING_CWD_POLICY,
    CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS,
    CUDA_TRAINING_WHEEL_EXCLUDED_PATHS,
    CUDA_TRAINING_WHEEL_RUNPATH_REWRITES,
    RUNTIME_PROJECTION,
)
from .planning_validation import PlanError
from .runner_contract import validate_request

_CHUNK = 1024 * 1024
_TABLE_LIMIT = 64 * _CHUNK


def _fail():
    raise PlanError("invalid_cuda_runtime_projection")


def _projection_lstat(path):
    try:
        return path.lstat()
    except OSError as error:
        raise PlanError("invalid_cuda_runtime_projection") from error


def _contained(root, relative):
    _safe_name(relative, False)
    path = root
    for part in relative.split("/"):
        path = path / part
        info = _projection_lstat(path)
        if stat.S_ISLNK(info.st_mode):
            _fail()
    if not path.is_relative_to(root):
        _fail()
    return path


def _private_root(value):
    root = Path(os.path.abspath(value))
    # Ancestors may be shared, but none may redirect this private runtime.
    for path in (root, *root.parents):
        if path.is_symlink():
            _fail()
    info = _projection_lstat(root)
    if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077
            or info.st_uid != os.getuid()):
        _fail()
    return root


def verify_cuda_training_cwd(runtime_root):
    """Recheck the immutable empty-cwd policy immediately before framework start."""
    root = _private_root(runtime_root)
    cwd = _contained(root, "empty-cwd")
    info = _projection_lstat(cwd)
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o500
            or info.st_uid != os.getuid() or any(cwd.iterdir())):
        _fail()
    return cwd


def _slot(stream, size, member):
    """Validate an exact immutable RUNPATH slot, including read-only cwd policy."""
    recipe = (CUDA_TRAINING_WHEEL_RUNPATH_REWRITES.get(member)
              or CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS[member])

    def read_at(offset, count):
        if offset < 0 or count < 0 or count > _TABLE_LIMIT or offset + count > size:
            _fail()
        stream.seek(offset)
        data = stream.read(count)
        if len(data) != count:
            _fail()
        return data

    header = read_at(0, 64)
    if (header[:7] != b"\x7fELF\x02\x01\x01"
            or struct.unpack_from("<H", header, 18)[0] != 62):
        _fail()
    offset = struct.unpack_from("<Q", header, 32)[0]
    width, count = struct.unpack_from("<HH", header, 54)
    if width != 56 or not 1 <= count <= 4096:
        _fail()
    table = read_at(offset, width * count)
    loads, dynamics = [], []
    protected = [(0, 64), (offset, offset + len(table))]
    for index in range(count):
        kind, _, start, address, _, length, memory, _ = struct.unpack_from("<IIQQQQQQ", table, index * width)
        if start + length > size or length > memory:
            _fail()
        if kind == 1:
            loads.append((address, start, length))
        elif kind == 2:
            dynamics.append((start, length))
    if len(dynamics) != 1:
        _fail()
    start, length = dynamics[0]
    protected.append((start, start + length))
    dynamic = read_at(start, length)
    if length % 16:
        _fail()
    values = {}
    for index in range(0, length, 16):
        tag, value = struct.unpack_from("<qQ", dynamic, index)
        if tag == 0:
            break
        values.setdefault(tag, []).append(value)
    else:
        _fail()
    if (recipe["tag"] != 29 or 15 in values
            or any(len(values.get(tag, [])) != 1 for tag in (5, 10, 29))):
        _fail()
    address, length = values[5][0], values[10][0]
    mappings = [start + address - base for base, start, count in loads
                if base <= address and address + length <= base + count]
    if len(mappings) != 1:
        _fail()
    strings = read_at(mappings[0], length)
    index = values[29][0]
    original = recipe["original"].encode("ascii") + b"\0"
    replacement = recipe.get("replacement", recipe.get("normalized")).encode("ascii") + b"\0"
    if (index >= length or (index and strings[index - 1] != 0)
            or strings[index:index + len(original)] != original
            or len(replacement) >= len(original)):
        _fail()
    # A shared suffix/alias would change another dynamic string as well.
    for tag in (1, 14):
        if any(index <= value < index + len(original) for value in values.get(tag, [])):
            _fail()
    position = mappings[0] + index
    if any(position < end and position + len(original) > start for start, end in protected):
        _fail()
    return position, original, replacement.ljust(len(original), b"\0")


def _installed_metadata(stream, size, artifact, member):
    if member in CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS:
        _slot(stream, size, member)
        return _elf_metadata(stream, size, artifact, None, cuda_training_cwd_member=member)
    return _elf_metadata(stream, size, artifact, None)


class _CheckedStream:
    def __init__(self, stream, check):
        self.stream, self.check = stream, check

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def read(self, count=-1):
        self.check()
        return self.stream.read(count)


class _ProjectedStream:
    """Small read-only overlay, so every planned change is validated before writes."""

    def __init__(self, stream, patch):
        self.stream, self.patch = stream, patch

    def tell(self):
        return self.stream.tell()

    def seek(self, offset):
        return self.stream.seek(offset)

    def read(self, count=-1):
        start = self.tell()
        data = self.stream.read(count)
        if self.patch is None:
            return data
        offset, _, replacement = self.patch
        left, right = max(start, offset), min(start + len(data), offset + len(replacement))
        if left < right:
            data = (data[:left - start] + replacement[left - offset:right - offset]
                    + data[right - start:])
        return data


def _measure(stream, size):
    stream.seek(0)
    checksum, size = hash_stream(stream, expected_size=size)
    return {"checksum": checksum, "size_bytes": size}


def _installed_member(name):
    parts = name.split("/")
    if len(parts) >= 3 and parts[0].endswith(".data"):
        if parts[1] not in {"purelib", "platlib"}:
            _fail()
        return "/".join(parts[2:])
    return name


def _inventory(root, site, expected, checked_open, check):
    """Include runtime ELF providers; reject unaccounted installed native bytes."""
    entries = []
    for directory, directories, files in os.walk(root, followlinks=False):
        check()
        if Path(directory) == root and "empty-cwd" in directories:
            verify_cuda_training_cwd(root)
            directories.remove("empty-cwd")
        directories.sort()
        files.sort()
        for name in directories:
            if (Path(directory) / name).is_symlink():
                _fail()
        for name in files:
            path = Path(directory) / name
            if path.is_symlink():
                # CPython ships same-directory aliases. No escaping or directory links.
                target = os.readlink(path)
                if (path.is_relative_to(site) or "/" in target or target in {".", ".."}
                        or not path.resolve().is_file()):
                    _fail()
                continue
            with checked_open(path) as stream:
                native = stream.read(4) == b"\x7fELF" or ".so" in path.name
            if not native:
                continue
            if path.is_relative_to(site):
                member = path.relative_to(site).as_posix()
                if member not in expected:
                    _fail()
                continue
            entries.append((path, "runtime/" + path.relative_to(root).as_posix()))
    return entries


def project_installed_cuda_runtime(spec, runtime_root, wheel_paths, *, stop_requested=None, deadline=None):
    """Validate, project, and revalidate private pip output before any Torch import.

    Source wheels and installed RECORD files remain untouched. Returned identities
    explicitly describe derivatives, not a new claim that wheel RECORD matches.
    """
    def check():
        if stop_requested is not None and stop_requested():
            raise PlanError("model_download_cancelled")
        if deadline is not None and time.monotonic() >= deadline:
            raise PlanError("training_timeout")

    @contextmanager
    def checked_open(path, expected_size=None):
        check()
        size = _projection_lstat(Path(path)).st_size
        if size < 0 or size > maximum_file_size:
            _fail()
        if expected_size is not None and size != expected_size:
            raise PlanError("artifact_size_mismatch")
        # Hash/overlay/ELF-table passes share a finite per-file budget, never None.
        budget = ReadBudget(8 * (size if expected_size is None else expected_size) + 8 * _CHUNK)
        with open_regular(path, budget) as stream:
            yield _CheckedStream(stream, check)

    check()
    validate_request(spec)
    if not is_cuda_training_request(spec) or spec.get("runtime_projection") != RUNTIME_PROJECTION:
        _fail()
    root = _private_root(runtime_root)
    version = spec["python_environment"]["python_version"]
    site = _contained(root, "python/lib/python" + ".".join(version.split(".")[:2]) + "/site-packages")
    wheels = list(wheel_paths)
    if len(wheels) != len(spec["runtime_extras"]):
        raise PlanError("runtime_extra_paths_mismatch")
    maximum_file_size = max(spec["runtime_artifact"]["installed_bytes"], *(
        size for artifact in spec["runtime_extras"]
        for size in (artifact["download_bytes"], artifact["installed_bytes"])))
    expected = {}
    sources = []
    license_notices = {}
    # Verify every source pin before looking at any installed projection candidate.
    for artifact, path in zip(spec["runtime_extras"], wheels):
        path = Path(path)
        if path.resolve().is_relative_to(root):
            _fail()
        with checked_open(path, artifact["download_bytes"]) as stream:
            measured = _measure(stream, artifact["download_bytes"])
        license_notices[artifact["id"]] = []
        if measured["checksum"] != artifact["checksum"]:
            raise PlanError("artifact_checksum_mismatch")
        sources.append({"id": artifact["id"], **measured})
    for artifact, path in zip(spec["runtime_extras"], wheels):
        with checked_open(path, artifact["download_bytes"]) as source:
            if _measure(source, artifact["download_bytes"])["checksum"] != artifact["checksum"]:
                raise PlanError("artifact_checksum_mismatch")
            source.seek(0)
            with zipfile.ZipFile(source) as archive:
                members = archive.infolist()
                if len(members) > 32768:
                    _fail()
                seen = set()
                for member in members:
                    check()
                    name = _safe_name(member.orig_filename, member.is_dir())
                    if name in seen or member.orig_filename != member.filename:
                        _fail()
                    seen.add(name)
                    if member.is_dir():
                        continue
                    mode = stat.S_IFMT(member.external_attr >> 16)
                    if mode not in (0, stat.S_IFREG) or member.flag_bits & 1:
                        _fail()
                    with archive.open(member) as stream:
                        magic = stream.read(4)
                    if (name.rsplit("/", 1)[-1].casefold()
                            in {"license", "license.txt", "license.md", "notice", "notice.txt",
                                "copying", "copying.txt"}):
                        if member.file_size > _TABLE_LIMIT:
                            _fail()
                        with archive.open(member) as stream:
                            notice = _measure(_CheckedStream(stream, check), member.file_size)
                        license_notices[artifact["id"]].append({"path": name, **notice})
                    installed = _installed_member(name) if magic == b"\x7fELF" else name
                    if (installed in CUDA_TRAINING_WHEEL_EXCLUDED_PATHS
                            and not _cuda_training_wheel_excluded_member(artifact, installed)):
                        _fail()
                    if magic != b"\x7fELF" and installed not in CUDA_TRAINING_WHEEL_EXCLUDED_PATHS:
                        continue
                    if installed in expected:
                        _fail()
                    with archive.open(member) as stream:
                        measured = _measure(_CheckedStream(stream, check), member.file_size)
                    expected[installed] = (artifact, measured)
    required = (set(CUDA_TRAINING_WHEEL_EXCLUDED_PATHS)
                | set(CUDA_TRAINING_WHEEL_RUNPATH_REWRITES)
                | set(CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS))
    if not required.issubset(expected):
        _fail()
    runtime_entries = _inventory(root, site, expected, checked_open, check)
    plans, native = [], []
    for member, (artifact, original) in sorted(expected.items()):
        if (member in CUDA_TRAINING_WHEEL_RUNPATH_REWRITES
                and not license_notices[artifact["id"]]):
            _fail()
        path = _contained(site, member)
        info = _projection_lstat(path)
        if info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o022:
            _fail()
        with checked_open(path, original["size_bytes"]) as stream:
            before = _measure(stream, info.st_size)
            if before != original:
                _fail()
            prune = member in CUDA_TRAINING_WHEEL_EXCLUDED_PATHS
            patch = _slot(stream, info.st_size, member) if member in CUDA_TRAINING_WHEEL_RUNPATH_REWRITES else None
            after = None
            if not prune:
                overlay = _ProjectedStream(stream, patch)
                metadata = _installed_metadata(overlay, info.st_size, artifact, member)
                native.append({"path": "wheel/" + member, **metadata})
                after = _measure(overlay, info.st_size)
        plans.append((path, member, before, after, patch, prune))
    runtime_records = []
    for path, name in runtime_entries:
        with checked_open(path) as stream:
            native.append({"path": name, **_elf_metadata(stream, path.stat().st_size, spec["runtime_artifact"], None)})
            before = _measure(stream, path.stat().st_size)
            runtime_records.append({"path": name, "before": before, "after": before})
    verify_linux_native_closure([{"native_libraries": native}], version)
    check()
    cwd = root / "empty-cwd"
    if not cwd.exists() and not cwd.is_symlink():
        cwd.mkdir(mode=0o500)
    verify_cuda_training_cwd(root)
    # No mutation occurs until the complete projected metadata and closure pass.
    for path, _, before, _, patch, prune in plans:
        with checked_open(path, before["size_bytes"]) as stream:
            if _measure(stream, before["size_bytes"]) != before:
                _fail()
        check()
        if prune:
            path.unlink()
        elif patch:
            descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "r+b") as stream:
                if (os.fstat(stream.fileno()).st_nlink != 1
                        or _measure(_CheckedStream(stream, check), before["size_bytes"]) != before):
                    _fail()
                offset, original, replacement = patch
                stream.seek(offset)
                if stream.read(len(original)) != original:
                    _fail()
                stream.seek(offset)
                stream.write(replacement)
    revalidated = []
    records, pruned = [], []
    for path, member, before, after, patch, prune in plans:
        record = {"path": member, "before": before, "after": after}
        if prune:
            if path.exists() or path.is_symlink():
                _fail()
            pruned.append(record)
            continue
        with checked_open(path, after["size_bytes"]) as stream:
            if _measure(stream, after["size_bytes"]) != after:
                _fail()
            artifact = expected[member][0]
            revalidated.append({"path": "wheel/" + member,
                                **_installed_metadata(stream, after["size_bytes"], artifact, member)})
        if patch:
            record["operation"] = "DT_RUNPATH_slot_rewrite"
            record["source_license"] = {
                "modified_component_spdx": "MIT" if member.startswith("bitsandbytes/") else "BSD-3-Clause",
                "wheel_id": expected[member][0]["id"],
                "wheel_checksum": expected[member][0]["checksum"],
                "original_notice_members": license_notices[expected[member][0]["id"]],
            }
            record["modification_notice"] = (
                "Private installed derivative: only the bound DT_RUNPATH string slot "
                "is shortened and NUL-padded; original source wheel and license notices are unchanged.")
        elif member in CUDA_TRAINING_WHEEL_CWD_NORMALIZATIONS:
            record["operation"] = "unchanged_binary_empty_cwd_policy"
            record["cwd_policy"] = CUDA_TRAINING_CWD_POLICY
        records.append(record)
    for (path, name), record in zip(runtime_entries, runtime_records):
        with checked_open(path, record["before"]["size_bytes"]) as stream:
            if _measure(stream, record["before"]["size_bytes"]) != record["before"]:
                _fail()
            revalidated.append({"path": name, **_elf_metadata(
                stream, record["before"]["size_bytes"], spec["runtime_artifact"], None)})
    checks = verify_linux_native_closure([{"native_libraries": revalidated}], version)
    check()
    verify_cuda_training_cwd(root)
    return {"id": RUNTIME_PROJECTION, "sources": sources, "files": records, "pruned": pruned,
            "runtime_files": runtime_records,
            "cwd_policy": {"id": CUDA_TRAINING_CWD_POLICY, "path": "empty-cwd",
                           "owner_only": True, "mode": "0500", "empty": True},
            "record_provenance": (
                "original_wheel_RECORD_preserved; rewritten_files_are_derivatives_and_original_RECORD_hashes_are_stale; "
                "unchanged_binary_RECORD_provenance_preserved"),
            "checks": ["source_wheel_sha256_and_size_verified", "installed_original_bytes_verified",
                       "installed_elf_metadata_revalidated_with_exact_empty_cwd_policy", *checks]}
