"""Private, bounded staging of pinned local developer runtime/model bytes.

The runtime archive is always copied into a private snapshot before inspection
and extraction. The model is hard-linked when the job directory shares the
source's filesystem (no second multi-GB copy) and copied otherwise; either way
the staged file is fully re-hashed, and its identity is pinned for the runner.
Archive and binary inspection is not dependency compatibility or a sandbox.
Nothing in this module downloads, installs, or executes an artifact.
"""

from contextlib import ExitStack
import bz2
import errno
import gzip
import lzma
import os
from pathlib import Path
import platform
import shutil
import stat
import tarfile
import zipfile
import zlib

from .artifact_files import (
    _DEFAULT_ENTRY_LIMIT, _ChargedReader, _Inventory, _TarInfo, _check_cuda_training_python,
    _cuda_training_python_excluded_member,
    _measure_member, _safe_name, inspect_file_artifact,
    _cuda_training_terminfo_link, _cuda_training_terminfo_member,
)
from .artifact_io import CHUNK_BYTES, ReadBudget, open_regular
from .model_cache import required_free_bytes
from .planning_validation import PlanError
from .runner_contract import model_artifacts, runtime_archives

_MAX_READ_BYTES = 128 * 1024 ** 3
_DISK_FULL = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})
# os.link failures meaning "this placement cannot share an inode": copy instead.
_LINK_UNAVAILABLE = frozenset({
    errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK, errno.ENOSYS,
    getattr(errno, "ENOTSUP", errno.ENOSYS), getattr(errno, "EOPNOTSUPP", errno.ENOSYS),
})


def _native_platform(spec):
    system = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}.get(platform.system())
    architecture = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64",
                    "amd64": "x86_64"}.get(platform.machine().lower())
    if system is None or architecture is None:
        raise PlanError("runner_platform_unsupported")
    for artifact in (*runtime_archives(spec), *model_artifacts(spec)):
        if (artifact["os"], artifact["architecture"]) != (system, architecture):
            raise PlanError("artifact_platform_mismatch")
    if system != "windows" and spec["runtime_environment"]["entrypoint"].lower().endswith(".exe"):
        raise PlanError("runtime_entrypoint_platform_mismatch")


def _budget(spec):
    archives, models = runtime_archives(spec), model_artifacts(spec)
    sizes = [item[key] for item in (*archives, *models) for key in ("download_bytes", "installed_bytes")]
    if any(type(size) is not int or size < 0 for size in sizes):
        raise PlanError("invalid_artifact_size")
    # Snapshot + hash + two archive passes, including decoded tar metadata.
    # Padding/metadata is bounded too, rather than trusting an expansion ratio.
    limit = sum(6 * item["download_bytes"] + 4 * item["installed_bytes"] for item in archives)
    limit += sum(2 * model["download_bytes"] for model in models) + 16 * CHUNK_BYTES * len(archives)
    if limit > _MAX_READ_BYTES:
        raise PlanError("inspection_budget_exceeded")
    return ReadBudget(limit)


def _copy(stream, destination, expected_size, budget=None):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    total = 0
    with os.fdopen(os.open(destination, flags, 0o600), "wb") as output:
        while True:
            block = stream.read(CHUNK_BYTES)
            if not block:
                break
            if budget is not None:
                budget.charge(len(block))
            total += len(block)
            if total > expected_size:
                raise PlanError("artifact_size_mismatch")
            try:
                output.write(block)
            except OSError as error:
                if error.errno in _DISK_FULL:
                    raise PlanError("insufficient_workspace") from None
                raise
    if total != expected_size:
        raise PlanError("artifact_size_mismatch")


def _snapshot(source, destination, artifact, budget):
    with open_regular(source, budget) as stream:
        if stream.size != artifact["download_bytes"]:
            raise PlanError("artifact_download_size_mismatch")
        _copy(stream, destination, stream.size)
    destination.chmod(0o400)


def model_identity(path):
    """(device, inode, size, mtime_ns) of a staged model file.

    ctime and the link count are excluded: another job linking or unlinking the
    same cached inode changes them without changing the bytes.
    """
    info = Path(path).lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _stage_model(source, destination, artifact, budget):
    """Hard-link ``source`` to ``destination`` when possible, else copy; return the method.

    A link never changes the source's mode or bytes. The copy fallback first
    requires free space for it on the job volume (``insufficient_workspace``).
    """
    source = Path(source)
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise PlanError("artifact_not_regular")
    if before.st_size != artifact["download_bytes"]:
        raise PlanError("artifact_download_size_mismatch")
    try:
        os.link(source, destination, follow_symlinks=False)
    except NotImplementedError:
        pass
    except OSError as error:
        if error.errno not in _LINK_UNAVAILABLE:
            raise
    else:
        linked = destination.lstat()
        if (not stat.S_ISREG(linked.st_mode)
                or (linked.st_dev, linked.st_ino) != (before.st_dev, before.st_ino)):
            raise PlanError("artifact_changed")
        return "hard_link"
    try:
        available = shutil.disk_usage(destination.parent).free
    except OSError:
        raise PlanError("runner_io_failed") from None
    if available < required_free_bytes(artifact["download_bytes"]):
        raise PlanError("insufficient_workspace")
    _snapshot(source, destination, artifact, budget)
    return "copy"


def _directories(root, name):
    current = root
    for part in name.split("/"):
        current = current / part
        if not current.exists():
            current.mkdir(mode=0o700)
        elif not current.is_dir() or current.is_symlink():
            raise PlanError("archive_path_collision")


def _extract(snapshot, root, artifact, budget, *, archive_entry_limit=_DEFAULT_ENTRY_LIMIT,
             cuda_training_python=False):
    """Extract into ``root`` (which may already hold another archive); return file directories.

    A member that would replace anything already present is ``archive_path_collision``.
    """
    # inspect_file_artifact already validated this private immutable snapshot.
    # Reuse its inventory rules as a second boundary on destination creation.
    if cuda_training_python:
        _check_cuda_training_python(artifact)
    inventory = _Inventory(archive_entry_limit)

    def member(name, directory, size, handle=None):
        add = (inventory.add_discarded_terminfo
               if cuda_training_python and _cuda_training_terminfo_member(name) else inventory.add)
        name = add(name, directory, size)
        if inventory.total > artifact["installed_bytes"]:
            raise PlanError("artifact_installed_size_mismatch")
        if cuda_training_python and _cuda_training_python_excluded_member(artifact, name):
            if not directory:
                _measure_member(handle, size, budget)
                inventory.files[name] = False
            return
        if directory:
            _directories(root, name)
        else:
            parent = name.rpartition("/")[0]
            if parent:
                _directories(root, parent)
            destination = root / name
            if os.path.lexists(destination):
                raise PlanError("archive_path_collision")
            _copy(handle, destination, size, budget)
            destination.chmod(0o500)
            inventory.files[name] = True

    with open_regular(snapshot, budget) as stream:
        magic = stream.read(6)
        stream.seek(0)
        if magic[:2] == b"PK":
            with zipfile.ZipFile(stream) as archive:
                for entry in archive.infolist():
                    directory = entry.is_dir()
                    mode = stat.S_IFMT(entry.external_attr >> 16)
                    if (entry.flag_bits & 1 or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                            or entry.orig_filename != entry.filename or (directory and entry.file_size)
                            or (entry.external_attr & 0x10 and not directory)):
                        raise PlanError("unsupported_archive_entry")
                    if directory:
                        member(entry.filename, True, 0)
                    else:
                        with archive.open(entry) as handle:
                            member(entry.filename, False, entry.file_size, handle)
        else:
            with ExitStack() as stack:
                if magic[:2] == b"\x1f\x8b":
                    decoded = stack.enter_context(gzip.GzipFile(fileobj=stream))
                elif magic[:3] == b"BZh":
                    decoded = stack.enter_context(bz2.BZ2File(stream))
                elif magic == b"\xfd7zXZ\x00":
                    decoded = stack.enter_context(lzma.LZMAFile(stream))
                else:
                    decoded = stream
                reader = _ChargedReader(decoded, budget) if decoded is not stream else stream
                archive = stack.enter_context(tarfile.open(fileobj=reader, mode="r|", tarinfo=_TarInfo))
                for entry in archive:
                    if entry.issym():
                        if cuda_training_python and _cuda_training_terminfo_member(entry.name):
                            if entry.size:
                                raise PlanError("unsupported_archive_entry")
                            name = inventory.add_discarded_terminfo(entry.name, False, 0)
                            inventory.discarded_terminfo_links[name] = _cuda_training_terminfo_link(name, entry.linkname)
                            continue
                        if entry.size or "/" in entry.linkname:
                            raise PlanError("unsupported_archive_entry")
                        target = _safe_name(entry.linkname, False)
                        name = inventory.add(entry.name, False, 0)
                        parent = name.rpartition("/")[0]
                        inventory.links[name] = (parent + "/" if parent else "") + target
                    elif (not (entry.isfile() or entry.isdir()) or entry.sparse is not None
                          or any(key.startswith("GNU.sparse") for key in entry.pax_headers)
                          or (entry.isdir() and entry.size)):
                        raise PlanError("unsupported_archive_entry")
                    elif entry.isdir():
                        member(entry.name, True, 0)
                    else:
                        with archive.extractfile(entry) as handle:
                            member(entry.name, False, entry.size, handle)
                while reader.read(CHUNK_BYTES):
                    pass
    inventory.verify_links()
    if inventory.total != artifact["installed_bytes"]:
        raise PlanError("artifact_installed_size_mismatch")
    # No links exist while directories/files are being written. The shared
    # inventory rejects aliases as parents, cycles, and non-file destinations.
    for name, target in inventory.links.items():
        if cuda_training_python and (
                _cuda_training_python_excluded_member(artifact, name)
                or _cuda_training_python_excluded_member(artifact, target)):
            if (_cuda_training_python_excluded_member(artifact, name)
                    != _cuda_training_python_excluded_member(artifact, target)):
                raise PlanError("invalid_cuda_training_python_projection")
            continue
        if os.path.lexists(root / name):
            raise PlanError("archive_path_collision")
        (root / name).symlink_to(target.rsplit("/", 1)[-1])
    return sorted({name.rpartition("/")[0] for name, materialized in inventory.files.items() if materialized})


def _single_file_layout(artifact, path):
    return {"kind": "single_file", "complete": True, "weight_map": None,
            "files": [{"path": path, "role": "weights", "checksum": artifact["checksum"],
                       "size_bytes": artifact["installed_bytes"]}]}


def stage_artifacts(spec, runtime_path, model_path, job_dir, extra_paths=(), draft_path=None):
    """Stage checked snapshot bytes into a new caller-owned private directory.

    ``extra_paths`` are the local archives for ``spec["runtime_extras"]`` (GPU
    requests), in order. Each is snapshotted, inspected as a shared-library
    archive and extracted into the same ``runtime`` directory as the runtime
    archive; nothing may overwrite another archive's member.

    On failure only this call's newly created subdirectories (and links in
    them, never the linked source) are removed. Measurement facts contain no
    caller paths; ``measurements["model_staging"]`` is ``hard_link`` or ``copy``.
    ``model_identity`` is the staged model's pinned (device, inode, size,
    mtime_ns), taken before its full re-hash; it is for in-process checks only
    and is not recorded. ``library_dirs`` lists the entrypoint's directory, then
    every directory holding extra-archive files (for the Linux loader path).
    A request with ``speculative`` also stages its draft GGUF from ``draft_path``
    (same link-or-copy, re-hash and identity pin: ``draft``/``draft_identity``,
    ``measurements["draft_model"]`` and ``["draft_model_staging"]``).
    Returned Path refs are private execution inputs, not proof of dependency
    compatibility or containment.
    """
    created = []
    try:
        _native_platform(spec)
        extras = list(spec.get("runtime_extras", ()))
        extra_paths = list(extra_paths)
        if len(extra_paths) != len(extras):
            raise PlanError("runtime_extra_paths_mismatch")
        draft = spec["speculative"]["draft"] if "speculative" in spec else None
        if (draft is None) != (draft_path is None):
            raise PlanError("draft_model_path_mismatch")
        budget = _budget(spec)
        job = Path(job_dir)
        info = job.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())
                or any(job.iterdir())):
            raise PlanError("runner_job_directory_not_private_empty")
        for name in ("runtime", "model", "staging"):
            directory = job / name
            directory.mkdir(mode=0o700)
            created.append(directory)
        runtime, model, staging = created
        artifacts = [spec["runtime_artifact"], spec["model_artifact"]]
        runtime_snapshot, model_snapshot = staging / "runtime.archive", staging / "model.gguf"
        _snapshot(runtime_path, runtime_snapshot, artifacts[0], budget)
        extra_snapshots = [staging / f"runtime-extra-{index}.archive" for index in range(len(extras))]
        for source, snapshot, artifact in zip(extra_paths, extra_snapshots, extras):
            _snapshot(source, snapshot, artifact, budget)
        method = _stage_model(model_path, model_snapshot, artifacts[1], budget)
        # Pinned before hashing: the hash below then covers exactly these bytes.
        pinned = model_identity(model_snapshot)
        if draft is not None:
            draft_snapshot = staging / "draft.gguf"
            draft_method = _stage_model(draft_path, draft_snapshot, draft, budget)
            draft_pinned = model_identity(draft_snapshot)
        measurements = {}
        for name, artifact, snapshot in zip(("runtime", "model"), artifacts,
                                            (runtime_snapshot, model_snapshot)):
            measurements[name] = inspect_file_artifact(
                artifact, snapshot, model_layout=spec["model_layout"],
                runtime_environment=spec["runtime_environment"], artifacts=artifacts, budget=budget,
            )
        if extras:
            measurements["runtime_extras"] = [inspect_file_artifact(
                artifact, snapshot, model_layout=None, runtime_environment=None,
                artifacts=[*artifacts, *extras], budget=budget, shared_libraries=True,
            ) for artifact, snapshot in zip(extras, extra_snapshots)]
        if draft is not None:
            measurements["draft_model"] = inspect_file_artifact(
                draft, draft_snapshot, model_layout=_single_file_layout(draft, "draft.gguf"),
                runtime_environment=None, artifacts=[*artifacts, draft], budget=budget)
        _extract(runtime_snapshot, runtime, artifacts[0], budget)
        entrypoint = spec["runtime_environment"]["entrypoint"]
        library_dirs = [entrypoint.rpartition("/")[0]]
        for artifact, snapshot in zip(extras, extra_snapshots):
            library_dirs.extend(item for item in _extract(snapshot, runtime, artifact, budget)
                                if item not in library_dirs)
        executable = runtime / entrypoint
        staged_model = model / "model.gguf"
        model_snapshot.rename(staged_model)
        if model_identity(staged_model) != pinned:
            raise PlanError("artifact_changed")
        measurements["model_staging"] = method
        staged = {"draft": None, "draft_identity": None}
        if draft is not None:
            staged["draft"] = model / "draft.gguf"
            draft_snapshot.rename(staged["draft"])
            if model_identity(staged["draft"]) != draft_pinned:
                raise PlanError("artifact_changed")
            staged["draft_identity"] = draft_pinned
            measurements["draft_model_staging"] = draft_method
        shutil.rmtree(staging)
        measurements.update(read_bytes=budget.consumed, read_limit_bytes=budget.limit)
        return {"executable": executable, "model": staged_model, "measurements": measurements,
                "model_identity": pinned, **staged,
                "library_dirs": [runtime / name if name else runtime for name in library_dirs]}
    except BaseException as error:
        cleanup_failed = False
        for directory in reversed(created):
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_failed = True
        if cleanup_failed:
            raise PlanError("runner_staging_cleanup_failed") from None
        if isinstance(error, PlanError):
            raise
        if isinstance(error, (OSError, tarfile.TarError, zipfile.BadZipFile, EOFError,
                              lzma.LZMAError, zlib.error, UnicodeError, ValueError, NotImplementedError)):
            raise PlanError("runner_artifact_staging_failed") from None
        raise
