"""Private download-cache inventory and explicit deletion; never load cached code.

The persistent activity lock is shared by downloads and whole native jobs. Deletion
requires its exclusive, nonblocking side. Lock files are never unlinked: their inode
is the coordination identity, even after every payload has been removed. All sizes
are logical file lengths, not promises about reclaimed filesystem blocks.
"""

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .planning_validation import PlanError, canonical_digest

_KEY = re.compile(r"[0-9a-f]{64}\Z")
_PARTIAL = re.compile(r"\.([0-9a-f]{64})\.partial\Z")
_STAGING = re.compile(r"\.partial-[a-z0-9_]{8}\Z")
_PAYLOADS = frozenset({"model.gguf", "model.file", "runtime.archive"})
LOCK_NAME = ".activity.lock"
METADATA_NAME = ".provenance"


def _private(path, *, directory):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (not valid or getattr(info, "st_file_attributes", 0) &
            getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise PlanError("cache_unsafe_path")
    if os.name == "posix" and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise PlanError("cache_unsafe_path")
    return info


def _root(cache_root, *, create):
    root = Path(os.path.abspath(os.path.expanduser(os.fspath(cache_root))))
    # Resolve no symlinks, including ancestors. Ordinary system-owned ancestors
    # need not be private, but the actual cache and everything deleted must be.
    for ancestor in reversed((root, *root.parents)):
        try:
            info = ancestor.lstat()
        except FileNotFoundError:
            if not create:
                return None
            try:
                ancestor.mkdir(mode=0o700)
            except FileExistsError:
                pass
            info = ancestor.lstat()
        if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) &
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise PlanError("cache_unsafe_path")
    if os.name == "nt":
        try:
            root.relative_to(Path.home())
        except ValueError:
            raise PlanError("cache_unsafe_path") from None
    _private(root, directory=True)
    return root


def _file_descriptor(path):
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        before = _private(path, directory=False)
        opened = os.fstat(descriptor)
        if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
            raise PlanError("cache_unsafe_path")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _lock(descriptor, *, exclusive, unlock=False):
    if os.name == "posix":
        import fcntl
        operation = fcntl.LOCK_UN if unlock else (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
        try:
            fcntl.flock(descriptor, operation)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                raise PlanError("cache_busy") from None
            raise
    elif os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        class Overlapped(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                        ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                        ("hEvent", wintypes.HANDLE)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        function = kernel.UnlockFileEx if unlock else kernel.LockFileEx
        function.restype = wintypes.BOOL
        pointer = Overlapped()
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(descriptor))
        if unlock:
            result = function(handle, 0, 1, 0, ctypes.byref(pointer))
        else:
            result = function(handle, 1 | (2 if exclusive else 0), 0, 1, 0, ctypes.byref(pointer))
        if not result:
            if ctypes.get_last_error() in (32, 33):
                raise PlanError("cache_busy")
            raise PlanError("cache_io_failed")
    else:
        raise PlanError("cache_lock_unsupported")


@contextmanager
def _activity(cache_root, *, exclusive=False, create=True):
    descriptor = None
    held = False
    try:
        root = _root(cache_root, create=create)
        if root is None:
            yield None
            return
        identity = _private(root, directory=True)
        descriptor = _file_descriptor(root / LOCK_NAME)
        _lock(descriptor, exclusive=exclusive)
        held = True
        current = _private(root, directory=True)
        if (identity.st_dev, identity.st_ino) != (current.st_dev, current.st_ino):
            raise PlanError("cache_unsafe_path")
        yield root
    except OSError:
        raise PlanError("cache_io_failed") from None
    finally:
        if descriptor is not None:
            try:
                if held:
                    _lock(descriptor, exclusive=exclusive, unlock=True)
            finally:
                os.close(descriptor)


@contextmanager
def cache_in_use(cache_root):
    """Hold shared cross-process protection for a download or entire native job.

    Nested use is supported. If deletion already holds the exclusive side this
    fails immediately with ``cache_busy`` rather than waiting past a job deadline.
    The root must be a dedicated private cache, never an agent installation/home.
    """
    with _activity(cache_root) as root:
        yield root


def record_provenance(root, artifacts, *, kind, name, version, group_id):
    """Persist display/grouping pins while the caller holds ``cache_in_use``.

    No URLs, credentials, prompts or executable content are stored. Metadata is
    advisory: old payloads without it remain valid acquisition hits.
    """
    directory = root / METADATA_NAME
    directory.mkdir(mode=0o700, exist_ok=True)
    _private(directory, directory=True)
    members = sorted({canonical_digest(item).removeprefix("sha256:") for item in artifacts})
    record = {"schema_version": "cache-provenance-v1", "kind": kind,
              "name": name, "version": version, "group_id": group_id, "members": members}
    data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
    for key in members:
        destination = directory / (key + ".json")
        if destination.exists() or destination.is_symlink():
            _private(destination, directory=False)
            if _metadata(root, key) == record:
                continue
        descriptor, temporary = tempfile.mkstemp(prefix=".metadata-", dir=directory)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _metadata(root, key):
    directory = root / METADATA_NAME
    try:
        _private(directory, directory=True)
        path = directory / (key + ".json")
        info = _private(path, directory=False)
    except FileNotFoundError:
        return None
    if info.st_size > 1024 * 1024:
        return None
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            # Another shared-lock acquisition atomically refreshed advisory
            # metadata. Treat this snapshot as unknown, not a corrupt payload.
            return None
        try:
            value = json.loads(stream.read(1024 * 1024 + 1))
        except (ValueError, UnicodeError, RecursionError):
            return None
    if (not isinstance(value, dict) or value.get("schema_version") != "cache-provenance-v1"
            or value.get("kind") not in ("model", "runtime")
            or not isinstance(value.get("name"), str) or not value["name"]
            or not isinstance(value.get("group_id"), str) or not _KEY.fullmatch(value["group_id"])
            or not (value.get("version") is None or isinstance(value["version"], str))
            or not isinstance(value.get("members"), list) or not value["members"]
            or any(not isinstance(member, str) or not _KEY.fullmatch(member) for member in value["members"])
            or key not in value["members"]):
        return None
    return value


def _inventory(root):
    units = {}
    for path in sorted(root.iterdir()):
        # Acquisition may publish/claim/clean staging between directory reads.
        try:
            partial = _PARTIAL.fullmatch(path.name)
            if _KEY.fullmatch(path.name) or _STAGING.fullmatch(path.name):
                _private(path, directory=True)
                files = list(path.iterdir())
                if any(item.name not in _PAYLOADS for item in files):
                    raise PlanError("cache_unsafe_entry")
                size = sum(_private(item, directory=False).st_size for item in files)
                key = path.name
                complete = bool(files) and not key.startswith(".")
            elif partial:
                key = partial.group(1)
                size = _private(path, directory=False).st_size
                complete = False
            else:
                continue  # Never inventory arbitrary directories or agent state.
        except FileNotFoundError:
            continue
        unit = units.setdefault(key, {"paths": [], "size": 0, "complete": False})
        unit["complete"] = unit["complete"] or complete
        unit["paths"].append(path)
        unit["size"] += size
    # Union overlapping manifests: a shared model file must never appear in two
    # separately deletable entries. Missing members still mark a group partial.
    parents = {key: key for key in units}

    def find(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    metadata = {}
    for key in units:
        value = _metadata(root, key) if _KEY.fullmatch(key) else None
        metadata[key] = value
        if value is not None:
            for member in value["members"]:
                if member in parents:
                    left, right = find(key), find(member)
                    parents[max(left, right)] = min(left, right)
    groups = {}
    for key, unit in units.items():
        groups.setdefault(find(key), []).append((key, unit))
    entries, paths = [], {}
    for members in groups.values():
        keys = sorted(key for key, _ in members)
        records = [metadata[key] for key in keys if metadata[key] is not None]
        value = records[0] if records else None
        expected = {key for record in records for key in record["members"]}
        entry_id = ("group-" + canonical_digest(keys).removeprefix("sha256:")) if len(keys) > 1 else keys[0]
        entries.append({"entry_id": entry_id,
                        "name": value["name"] if value else "Unknown cache / " + keys[0],
                        "kind": value["kind"] if value else "unknown",
                        "version": value["version"] if value else None,
                        "size_bytes": sum(unit["size"] for _, unit in members),
                        "partial": any(not unit["complete"] for _, unit in members) or bool(expected - set(keys))
                                   or any(path.name.startswith(".") for _, unit in members for path in unit["paths"])})
        paths[entry_id] = [(key, path) for key, unit in members for path in unit["paths"]]
    return entries, paths


def inspect_cache(cache_root):
    """Return safe payload inventory, logical bytes, and current activity state.

    Reads only directory metadata and bounded provenance JSON, never model bytes.
    During exclusive deletion the empty busy snapshot asks the UI to retry later.
    Unsafe recognized entries fail closed, unrelated files are left out entirely.
    """
    try:
        with _activity(cache_root, exclusive=True, create=False) as root:
            entries, _ = _inventory(root) if root is not None else ([], {})
            return {"entries": entries, "size_bytes": sum(item["size_bytes"] for item in entries), "busy": False}
    except PlanError as error:
        if error.code != "cache_busy":
            raise
    try:
        with _activity(cache_root, create=False) as root:
            entries, _ = _inventory(root) if root is not None else ([], {})
            return {"entries": entries, "size_bytes": sum(item["size_bytes"] for item in entries), "busy": True}
    except PlanError as error:
        if error.code != "cache_busy":
            raise
        return {"entries": [], "size_bytes": 0, "busy": True}


def delete_cache(cache_root, entry_ids):
    """Delete explicit inventory IDs, or ['*'] for all currently safe entries.

    Validate the entire selection/inventory before any removal. Never recursively
    delete arbitrary directories; only owned regular cache payloads are unlinked.
    Lock identity and unrelated root contents remain intact after all-selection.
    Errors: cache_busy, cache_invalid_selection, cache_unsafe_path/entry,
    cache_io_failed, cache_lock_unsupported. No partial success is reported as success.
    """
    if (not isinstance(entry_ids, (list, tuple)) or not entry_ids
            or any(not isinstance(item, str) for item in entry_ids)
            or len(entry_ids) != len(set(entry_ids)) or ("*" in entry_ids and list(entry_ids) != ["*"])):
        raise PlanError("cache_invalid_selection")
    with _activity(cache_root, exclusive=True, create=False) as root:
        entries, paths = _inventory(root) if root is not None else ([], {})
        selected = list(paths) if list(entry_ids) == ["*"] else list(entry_ids)
        if any(key not in paths for key in selected):
            raise PlanError("cache_invalid_selection")
        sizes = {item["entry_id"]: item["size_bytes"] for item in entries}
        for entry_id in selected:
            for key, path in paths[entry_id]:
                if path.is_dir():
                    _private(path, directory=True)
                    for payload in path.iterdir():
                        if payload.name not in _PAYLOADS:
                            raise PlanError("cache_unsafe_entry")
                        _private(payload, directory=False)
                        payload.unlink()
                    path.rmdir()
                else:
                    _private(path, directory=False)
                    path.unlink()
                if _KEY.fullmatch(key):
                    metadata = root / METADATA_NAME / (key + ".json")
                    try:
                        _private(metadata, directory=False)
                    except FileNotFoundError:
                        pass
                    else:
                        metadata.unlink()
        remaining, _ = _inventory(root) if root is not None else ([], {})
        return {"deleted": selected, "removed_bytes": sum(sizes[key] for key in selected),
                "remaining_bytes": sum(item["size_bytes"] for item in remaining)}
