"""Private download-cache inventory and explicit deletion; never load cached code.

The persistent activity lock is shared by downloads and whole native jobs. Deletion
requires its exclusive, nonblocking side. Lock files are never unlinked: their inode
is the coordination identity, even after every payload has been removed. All sizes
are logical file lengths, not promises about reclaimed filesystem blocks.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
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
_JOB = ContextVar("cache_acquiring_job", default=None)


@contextmanager
def cache_job_origin(job_id):
    """Attribute acquisition to a checked lease, not to a model card or UI label."""
    token = _JOB.set(canonical_digest(job_id))
    try:
        yield
    finally:
        _JOB.reset(token)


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


def _download_pin(artifact):
    """One physical download pin shared by the lease, runner and plan representations."""
    source, checksum = artifact["source"], artifact["checksum"]
    size = artifact.get("size_bytes", artifact.get("download_bytes"))
    if (not isinstance(source, str) or not source.startswith("https://")
            or not isinstance(checksum, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum)
            or type(size) is not int or size <= 0):
        raise ValueError("invalid download pin")
    return canonical_digest([source, checksum, size]), checksum, size


def _write_metadata(directory, destination, record, *, replace):
    data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(prefix=".metadata-", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, destination)
        else:
            os.link(temporary, destination)  # only the first accessor may claim ownership
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _disown_metadata(directory, destination):
    # Even if metadata writes/fsync failed (e.g. ENOSPC), never leave a claim
    # behind for a different accessor. Publish a zero-length unowned tombstone.
    # Do not open/truncate the previous inode: it might be a hard link.
    try:
        fd, temporary = tempfile.mkstemp(prefix=".metadata-", dir=directory)
        os.close(fd)
        try:
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    except OSError:
        # A truly full volume may not have room for an empty inode. A published
        # payload already prevents future first-owner claims for this key.
        try:
            _private(directory.parent / destination.stem, directory=True)
            try:
                _private(destination, directory=False)
                destination.unlink()
            except FileNotFoundError:
                pass
        except OSError:
            raise PlanError("cache_io_failed") from None


def record_provenance(root, artifacts, *, kind, name, version, group_id):
    """Persist download pins and the first (and only) acquiring job, under cache_in_use.

    Requests without a leased job, previously present payloads, or any later use by
    another job cannot grant ownership. An exclusive record is published just once
    by no-replace link. Every replacement is UNOWNED, even for overlapping manifests.
    A legacy cache hit needs neither a new ownership claim nor a new download.
    """
    pins = {canonical_digest(item).removeprefix("sha256:"): _download_pin(item) for item in artifacts}
    directory = root / METADATA_NAME
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        _private(directory, directory=True)
    except OSError:
        # A legacy hit needs no free metadata space. Without the provenance
        # directory there are no claims to revoke for those existing files.
        if not directory.exists() and all((root / key).is_dir() for key in pins):
            return
        raise PlanError("cache_io_failed") from None
    members = sorted(pins)
    base = {"schema_version": "cache-provenance-v1", "kind": kind, "name": name,
            "version": version, "group_id": group_id, "members": members}
    for key, (pin, _, size) in pins.items():
        record = dict(base, pin=pin, size_bytes=size)
        destination = directory / (key + ".json")
        owner = _JOB.get()
        try:
            _private(destination, directory=False)
        except FileNotFoundError:
            new = not (root / key).exists() and not (root / f".{key}.partial").exists()
            try:
                _write_metadata(directory, destination, dict(record, owner=owner) if new and owner else record,
                                replace=False)
                continue
            except FileExistsError:
                pass  # a concurrent accessor won the claim; use the common downgrade path
            except OSError:
                _disown_metadata(directory, destination)
                continue
        except OSError:
            raise PlanError("cache_io_failed") from None
        try:
            current = _metadata(root, key)
            if current == record or (owner and current == dict(record, owner=owner)):
                continue
            _write_metadata(directory, destination, record, replace=True)
        except OSError:
            _disown_metadata(directory, destination)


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
    if root is None:
        return [], {}, {}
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
    return entries, paths, metadata


def inspect_cache(cache_root):
    """Return safe payload inventory, logical bytes, and current activity state.

    Reads only directory metadata and bounded provenance JSON, never model bytes.
    During exclusive deletion the empty busy snapshot asks the UI to retry later.
    Unsafe recognized entries fail closed, unrelated files are left out entirely.
    """
    try:
        with _activity(cache_root, exclusive=True, create=False) as root:
            entries, _, _ = _inventory(root)
            return {"entries": entries, "size_bytes": sum(item["size_bytes"] for item in entries), "busy": False}
    except PlanError as error:
        if error.code != "cache_busy":
            raise
    try:
        with _activity(cache_root, create=False) as root:
            entries, _, _ = _inventory(root)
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
        entries, paths, _ = _inventory(root)
        selected = list(paths) if list(entry_ids) == ["*"] else list(entry_ids)
        if any(key not in paths for key in selected):
            raise PlanError("cache_invalid_selection")
        sizes = {item["entry_id"]: item["size_bytes"] for item in entries}
        _remove_entries(root, paths, selected)
        remaining, _, _ = _inventory(root)
        return {"deleted": selected, "removed_bytes": sum(sizes[key] for key in selected),
                "remaining_bytes": sum(item["size_bytes"] for item in remaining)}


def _remove_entries(root, paths, selected):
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


@dataclass(frozen=True)
class _ComparisonSnapshot:
    identity: tuple
    keys: frozenset
    complete_pins: frozenset


@dataclass(frozen=True)
class _ComparisonEntry:
    entry_id: str
    name: str
    kind: str
    size_bytes: int
    fingerprint: tuple = field(repr=False)


@dataclass(frozen=True)
class _CleanupPreview:
    entries: tuple
    before: _ComparisonSnapshot = field(repr=False)
    allowed_groups: frozenset = field(repr=False)
    owner: str = field(repr=False)


def _cache_identity(root):
    if root is None:
        raise PlanError("cache_comparison_changed")
    directory, lock = _private(root, directory=True), _private(root / LOCK_NAME, directory=False)
    return root, directory.st_dev, directory.st_ino, lock.st_dev, lock.st_ino


def _plan_groups(plan):
    """Map a complete generated inference plan to physical downloads, not display names."""
    groups = []
    roles = []
    try:
        for change in plan["changes"]:
            if change["privilege"] != "user":
                raise ValueError
            role, = [key for key in ("model", "runtime", "speculative") if change.get(key) is not None]
            roles.append(role)
            item = change[role]
            if role == "runtime":
                if change["kind"] != "package" or not isinstance(item["extra_artifacts"], list):
                    raise ValueError
                group = [_download_pin(artifact) for artifact in [item, *item["extra_artifacts"]]]
                groups.extend(("runtime", (pin,)) for pin in group)
            else:
                model = item["draft_model"] if role == "speculative" else item
                if change["kind"] != "model" or model["format"] not in {"gguf", "mlx", "safetensors-snapshot"}:
                    raise ValueError
                files = model.get("files")
                if files is None and model["format"] == "gguf":
                    files = [model]
                if not isinstance(files, list) or not files:
                    raise ValueError
                group = [_download_pin(artifact) for artifact in files]
                if sum(pin[2] for pin in group) != model["size_bytes"]:
                    raise ValueError
                groups.append(("model", tuple(group)))
            if sum(pin[2] for pin in group) != change["download_bytes"]:
                raise ValueError
        if sorted(roles) not in (["model", "runtime"], ["model", "runtime", "speculative"]):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanError("cache_unpinned_plan") from None
    return groups


def _payload(root, key, record):
    """Return only a single, complete payload of the recorded type and size."""
    directory = root / key
    files = list(directory.iterdir())
    allowed = ("runtime.archive",) if record["kind"] == "runtime" else ("model.gguf", "model.file")
    if len(files) != 1 or files[0].name not in allowed:
        return None
    info = _private(files[0], directory=False)
    if type(record.get("size_bytes")) is not int or info.st_size != record["size_bytes"]:
        return None
    return info


def snapshot_comparison_cache(cache_root):
    """Take an idle, per-member baseline before either comparison job starts.

    Creates the private root/coordination lock if needed. Track actual members and
    their manifest siblings, not group IDs (which can change when a shard arrives).
    The token belongs to this cache inode and is for this in-memory UI workflow only.
    """
    with _activity(cache_root, exclusive=True) as root:
        entries, paths, records = _inventory(root)
        keys = set(records)
        pins = set()
        for entry in entries:
            for key, path in paths[entry["entry_id"]]:
                record = records[key]
                if record:
                    keys.update(record["members"])
                    pin = record.get("pin")
                    if (isinstance(pin, str) and path.name == key
                            and _payload(root, key, record) is not None):
                        pins.add(pin)
        return _ComparisonSnapshot(_cache_identity(root), frozenset(keys), frozenset(pins))


def comparison_download_bytes(before, *plans):
    """Unique planned pinned bytes not known complete; partials count at full size.

    Logical pin estimate, not installed size or a prediction of retries. Unknown
    legacy files aren't deducted. An incomplete plan/baseline gives no estimate.
    """
    if not isinstance(before, _ComparisonSnapshot) or not plans:
        return None
    try:
        pins = {pin: size for plan in plans for _, group in _plan_groups(plan)
                for pin, _, size in group if pin not in before.complete_pins}
    except PlanError:
        return None
    return sum(pins.values())


def _comparison_entries(root, before, allowed_groups, owner):
    if not isinstance(before, _ComparisonSnapshot) or _cache_identity(root) != before.identity:
        raise PlanError("cache_comparison_changed")
    entries, paths, records = _inventory(root)
    eligible = []
    for item in entries:
        entry_id = item["entry_id"]
        keys = {key for key, _ in paths[entry_id]}
        if (item["partial"] or keys & before.keys
                or not re.fullmatch(r"[\w .+@/()-]{1,256}", item["name"])):
            continue
        pins, fingerprint = set(), []
        for key in sorted(keys):
            record = records[key]
            if (record is None or record.get("owner") != owner or not isinstance(record.get("pin"), str)
                    or set(record["members"]) != keys or record["kind"] != item["kind"]):
                break
            info = _payload(root, key, record)
            if info is None or info.st_nlink != 1:
                break  # unexpected extra payload, replacement, or a link to another user's copy
            pins.add((record["pin"], info.st_size))
            fingerprint.append((key, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
                                canonical_digest(record)))
        else:
            if (item["kind"], frozenset(pins)) in allowed_groups:
                eligible.append(_ComparisonEntry(entry_id, item["name"], item["kind"],
                                                 item["size_bytes"], tuple(fingerprint)))
    return tuple(eligible), paths


def plan_checksums(plan):
    """Return the protected content identities of every file in a complete server plan."""
    return {checksum for _, group in _plan_groups(plan) for _, checksum, _ in group}


def preview_comparison_cleanup(cache_root, before, winning_plan, losing_plan, *, losing_job_id):
    """Preview only new private cache files recorded exclusively for the losing job.

    Pass the actual two approved server plans and the completed losing job's ID.
    A complete model manifest is indivisible: one preexisting, missing or shared
    member excludes the whole group. Source pins must match; shared checksums
    (even at different source URLs) are protected. Missing legacy provenance never
    establishes ownership. Busy caches raise cache_busy, never a best-effort guess.

    The leased runner removes its per-job extracted environment during normal
    cleanup. Its reusable compressed runtime archives/MLX wheels *remain* in the
    cache; their measured logical file sizes are reported individually here.
    Job workspaces, adapters, system installations and logs are never traversed.
    """
    winner = plan_checksums(winning_plan)
    return preview_lease_loser_cleanup(cache_root, before, losing_plan, losing_job_id=losing_job_id,
                                      protected_checksums=winner)


def preview_lease_loser_cleanup(cache_root, before, losing_plan, *, losing_job_id, protected_checksums):
    """Use a reviewed winner's pins even when its separate local runtime does not have a lease."""
    if (not isinstance(protected_checksums, (set, frozenset)) or not protected_checksums
            or not all(isinstance(s, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", s) for s in protected_checksums)):
        raise PlanError("cache_unpinned_plan")
    if not isinstance(losing_job_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", losing_job_id):
        raise PlanError("cache_invalid_selection")
    allowed = frozenset((kind, frozenset((pin, size) for pin, _, size in group))
                        for kind, group in _plan_groups(losing_plan)
                        if all(checksum not in protected_checksums for _, checksum, _ in group))
    owner = canonical_digest(losing_job_id)
    with _activity(cache_root, exclusive=True, create=False) as root:
        entries, _ = _comparison_entries(root, before, allowed, owner)
        return _CleanupPreview(entries, before, allowed, owner)


def delete_comparison_cleanup(cache_root, preview, entry_ids):
    """Confirm explicit previewed IDs; revalidate all under ONE exclusive lock."""
    if (not isinstance(preview, _CleanupPreview) or not isinstance(entry_ids, (list, tuple))
            or not entry_ids or not all(isinstance(item, str) for item in entry_ids)
            or len(set(entry_ids)) != len(entry_ids)):
        raise PlanError("cache_invalid_selection")
    shown = {item.entry_id: item for item in preview.entries}
    if any(key not in shown for key in entry_ids):
        raise PlanError("cache_invalid_selection")
    with _activity(cache_root, exclusive=True, create=False) as root:
        entries, paths = _comparison_entries(root, preview.before, preview.allowed_groups, preview.owner)
        current = {item.entry_id: item for item in entries}
        if any(current.get(key) != shown[key] for key in entry_ids):
            raise PlanError("cache_comparison_changed")
        _remove_entries(root, paths, entry_ids)
        return {"deleted": list(entry_ids), "removed_bytes": sum(shown[key].size_bytes for key in entry_ids)}
