"""Synthetic private archive fixtures only; no executable or network is invoked."""

import errno
import hashlib
import io
import json
import os
import stat
import struct
import tarfile
import zipfile
from types import SimpleNamespace

import pytest

from compass_agent import artifact_files, runner_artifacts
from compass_agent.planning_validation import PlanError
from compass_agent.runner_artifacts import stage_artifacts

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Native runner staging is POSIX-only")


def checksum(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def binary():
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHI", header, 16, 2, 62, 1)
    struct.pack_into("<H", header, 52, 64)
    return bytes(header)


def artifact(path, role, installed):
    data = path.read_bytes()
    return {"id": role, "kind": "model" if role == "model" else "package",
            "role": role, "name": role, "version": "1", "format": "file" if role == "model" else "archive",
            "source": "https://example.org/" + role, "checksum": checksum(data),
            "download_bytes": len(data), "installed_bytes": installed,
            "os": "linux", "architecture": "x86_64", "requires": [], "license": "MIT",
            "gated": False, "access_conditions": None}


def archive(path, files, format, extras=()):
    if format == "zip":
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as output:
            directory = zipfile.ZipInfo("bin/")
            directory.external_attr = (stat.S_IFDIR | 0o7777) << 16
            output.writestr(directory, b"")
            for name, data in files.items():
                entry = zipfile.ZipInfo()
                entry.filename = entry.orig_filename = name
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o7777) << 16
                output.writestr(entry, data)
            for entry, data in extras:
                output.writestr(entry, data)
    else:
        mode = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}[format]
        with tarfile.open(path, mode) as output:
            directory = tarfile.TarInfo("bin/")
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o7777
            output.addfile(directory)
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                entry.mode = 0o7777
                entry.uid = entry.gid = 12345
                output.addfile(entry, io.BytesIO(data))
            for entry, data in extras:
                output.addfile(entry, io.BytesIO(data))


def inputs(tmp_path, *, format="tar.gz", files=None, extras=()):
    files = files if files is not None else {"bin/llama-cli": binary(), "bin/libggml.so.1": b"synthetic library"}
    runtime = tmp_path / ("input-runtime." + format)
    archive(runtime, files, format, extras)
    model = tmp_path / "input-model.gguf"
    model.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 0, 0))
    runtime_artifact = artifact(runtime, "runtime", sum(map(len, files.values())))
    model_artifact = artifact(model, "model", model.stat().st_size)
    spec = {"runtime_artifact": runtime_artifact, "model_artifact": model_artifact,
            "runtime_environment": {"kind": "prebuilt_archive", "prebuilt": True,
                                    "entrypoint": "bin/llama-cli", "system_requirements": []},
            "model_layout": {"kind": "single_file", "complete": True, "weight_map": None,
                             "files": [{"path": "model.gguf", "role": "weights",
                                        "checksum": model_artifact["checksum"],
                                        "size_bytes": model_artifact["installed_bytes"]}]}}
    job = tmp_path / "job"
    job.mkdir(mode=0o700)
    return spec, runtime, model, job


@pytest.fixture(autouse=True)
def native_linux(monkeypatch):
    monkeypatch.setattr(runner_artifacts.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_artifacts.platform, "machine", lambda: "x86_64")


def rejected(code, spec, runtime, model, job):
    before = (runtime.read_bytes(), model.read_bytes())
    with pytest.raises(PlanError) as caught:
        stage_artifacts(spec, runtime, model, job)
    assert caught.value.code == code
    assert str(job.parent) not in str(caught.value)
    assert list(job.iterdir()) == []
    assert (runtime.read_bytes(), model.read_bytes()) == before


@pytest.mark.parametrize("format", ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz"])
def test_stages_exact_bytes_private_modes_and_path_free_facts(tmp_path, format):
    spec, runtime, model, job = inputs(tmp_path, format=format)
    before = (runtime.read_bytes(), model.read_bytes())
    result = stage_artifacts(spec, runtime, model, job)
    assert result["executable"] == job / "runtime/bin/llama-cli"
    assert result["executable"].read_bytes() == binary()
    assert result["model"] == job / "model/model.gguf"
    assert result["model"].read_bytes() == before[1]
    assert (job / "runtime/bin/libggml.so.1").read_bytes() == b"synthetic library"
    assert (runtime.read_bytes(), model.read_bytes()) == before
    assert not (job / "staging").exists()
    for directory in (job / "runtime", job / "runtime/bin", job / "model"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    for path in (result["executable"], job / "runtime/bin/libggml.so.1"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o500
    # Same filesystem: the model shares the source inode; its mode is left untouched.
    staged, source = result["model"].stat(), model.stat()
    assert (staged.st_ino, staged.st_nlink) == (source.st_ino, 2)
    assert staged.st_mode == source.st_mode
    assert result["measurements"]["model_staging"] == "hard_link"
    assert result["measurements"]["runtime"]["checksum"] == spec["runtime_artifact"]["checksum"]
    assert result["measurements"]["model"]["checksum"] == spec["model_artifact"]["checksum"]
    assert "runtime_binary_platform_header_verified" in result["measurements"]["runtime"]["checks"]
    assert str(tmp_path) not in json.dumps(result["measurements"])
    assert 0 < result["measurements"]["read_bytes"] <= result["measurements"]["read_limit_bytes"]


def link(name, target, kind=tarfile.SYMTYPE):
    entry = tarfile.TarInfo(name)
    entry.type = kind
    entry.linkname = target
    return entry, b""


def test_same_directory_library_alias_chains(tmp_path):
    args = inputs(tmp_path, extras=[link("bin/libggml.so", "libggml.alias"),
                                   link("bin/libggml.alias", "libggml.so.1")])
    result = stage_artifacts(*args)
    root = args[3] / "runtime/bin"
    assert (root / "libggml.so").is_symlink()
    assert os.readlink(root / "libggml.so") == "libggml.alias"
    assert (root / "libggml.so").read_bytes() == b"synthetic library"
    assert result["measurements"]["runtime"]["internal_symlink_count"] == 2


@pytest.mark.parametrize("name", ["../outside", "/absolute", "dir/../outside", "dir\\outside", "C:/outside", "bad\x01name"])
@pytest.mark.parametrize("format", ["tar", "zip"])
def test_refuses_unsafe_archive_names_without_outside_writes(tmp_path, name, format):
    args = inputs(tmp_path, format=format, files={"bin/llama-cli": binary(), name: b"fixture"})
    original = set(tmp_path.iterdir())
    rejected("unsafe_archive_path", *args)
    assert set(tmp_path.iterdir()) == original


@pytest.mark.parametrize("extras,code", [
    ([link("bin/alias", "../outside")], "unsupported_archive_entry"),
    ([link("bin/alias", "/outside")], "unsupported_archive_entry"),
    ([link("bin/alias", "missing")], "invalid_archive_link"),
    ([link("bin/alias", "alias")], "invalid_archive_link"),
    ([link("bin/alias", "other"), link("bin/other", "alias")], "invalid_archive_link"),
    ([link("alias", "bin")], "invalid_archive_link"),
    ([link("bin/alias", "llama-cli", tarfile.LNKTYPE)], "unsupported_archive_entry"),
    ([link("bin/special", "", tarfile.FIFOTYPE)], "unsupported_archive_entry"),
    ([link("bin/special", "", tarfile.CHRTYPE)], "unsupported_archive_entry"),
    ([link("bin/special", "", tarfile.BLKTYPE)], "unsupported_archive_entry"),
    ([link("bin/alias", "libggml.so.1"), link("bin/alias/child", "llama-cli")], "archive_path_collision"),
])
def test_refuses_invalid_links_and_special_entries(tmp_path, extras, code):
    rejected(code, *inputs(tmp_path, extras=extras))


def test_zip_symlink_is_not_a_supported_alias(tmp_path):
    entry = zipfile.ZipInfo("bin/alias")
    entry.create_system = 3
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    rejected("unsupported_archive_entry", *inputs(tmp_path, format="zip", extras=[(entry, b"llama-cli")]))


@pytest.mark.parametrize("files,code", [
    ({"bin/llama-cli": binary(), "BIN/extra": b"x"}, "archive_path_collision"),
    ({"bin/llama-cli": binary(), "bin/llama-cli/child": b"x"}, "archive_path_collision"),
    ({"other": binary()}, "runtime_entrypoint_missing"),
    ({"bin/llama-cli": b"not native"}, "unsupported_binary_format"),
])
def test_reuses_archive_and_entrypoint_preflight(tmp_path, files, code):
    rejected(code, *inputs(tmp_path, files=files))


def test_duplicate_entry_refused(tmp_path):
    entry = tarfile.TarInfo("bin/llama-cli")
    entry.size = len(binary())
    rejected("duplicate_archive_path", *inputs(tmp_path, extras=[(entry, binary())]))


def test_entry_count_and_expanded_size_checks_are_reused(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    monkeypatch.setattr(artifact_files, "_ENTRY_LIMIT", 2)
    rejected("archive_entry_limit", *args)


def test_declared_expanded_size_must_match(tmp_path):
    args = inputs(tmp_path)
    args[0]["runtime_artifact"]["installed_bytes"] += 1
    rejected("artifact_installed_size_mismatch", *args)


@pytest.mark.parametrize("which", ["runtime", "model"])
def test_checksum_corruption_rolls_back_every_created_directory(tmp_path, which):
    args = inputs(tmp_path)
    args[0][which + "_artifact"]["checksum"] = "sha256:" + "0" * 64
    rejected("artifact_checksum_mismatch", *args)


def test_corrupt_compressed_snapshot_rejected(tmp_path):
    spec, runtime, model, job = inputs(tmp_path)
    data = bytearray(runtime.read_bytes())
    data[-8] ^= 1
    runtime.write_bytes(data)
    spec["runtime_artifact"]["checksum"] = checksum(data)
    rejected("invalid_artifact_content", spec, runtime, model, job)


def test_invalid_model_header_with_matching_pin_refused(tmp_path):
    spec, runtime, model, job = inputs(tmp_path)
    data = b"BAD!" + model.read_bytes()[4:]
    model.write_bytes(data)
    spec["model_artifact"]["checksum"] = checksum(data)
    spec["model_layout"]["files"][0]["checksum"] = checksum(data)
    rejected("invalid_gguf_header", spec, runtime, model, job)


@pytest.mark.parametrize("which", ["runtime", "model"])
def test_symlink_inputs_never_followed(tmp_path, which):
    spec, runtime, model, job = inputs(tmp_path)
    source = runtime if which == "runtime" else model
    original = source.read_bytes()
    alias = tmp_path / "source-alias"
    alias.symlink_to(source)
    with pytest.raises(PlanError, match="^artifact_not_regular$"):
        stage_artifacts(spec, alias if which == "runtime" else runtime,
                        alias if which == "model" else model, job)
    assert alias.is_symlink()
    assert source.read_bytes() == original
    assert list(job.iterdir()) == []


@pytest.mark.parametrize("source_kind", ["directory", "fifo"])
def test_nonregular_input_refused_before_read(tmp_path, source_kind):
    spec, runtime, model, job = inputs(tmp_path)
    source = tmp_path / "nonregular"
    if source_kind == "directory":
        source.mkdir()
    else:
        os.mkfifo(source, 0o600)
    with pytest.raises(PlanError, match="^artifact_not_regular$"):
        stage_artifacts(spec, source, model, job)
    assert source.lstat()
    assert list(job.iterdir()) == []


def no_link(monkeypatch, error=errno.EXDEV):
    calls = []

    def refuse(source, destination, **kwargs):
        calls.append(kwargs)
        raise OSError(error, os.strerror(error))

    monkeypatch.setattr(runner_artifacts.os, "link", refuse)
    return calls


def test_copied_model_is_isolated_from_later_source_changes(tmp_path, monkeypatch):
    spec, runtime, model, job = inputs(tmp_path)
    no_link(monkeypatch)
    original_model = model.read_bytes()
    inspect = runner_artifacts.inspect_file_artifact

    def inspect_then_change_sources(*args, **kwargs):
        result = inspect(*args, **kwargs)
        runtime.write_bytes(b"source replaced after snapshot")
        model.write_bytes(b"source replaced after snapshot")
        return result

    monkeypatch.setattr(runner_artifacts, "inspect_file_artifact", inspect_then_change_sources)
    result = stage_artifacts(spec, runtime, model, job)
    assert result["executable"].read_bytes() == binary()
    assert result["model"].read_bytes() == original_model
    assert result["measurements"]["runtime"]["checksum"] == spec["runtime_artifact"]["checksum"]
    assert result["measurements"]["model_staging"] == "copy"


@pytest.mark.parametrize("after,code", [
    ("runtime", "artifact_checksum_mismatch"),  # linked bytes change before their re-hash
    ("model", "artifact_changed"),  # change after the re-hash breaks the pinned identity
])
def test_linked_model_change_during_staging_is_detected(tmp_path, monkeypatch, after, code):
    spec, runtime, model, job = inputs(tmp_path)
    inspect = runner_artifacts.inspect_file_artifact

    def inspect_then_change_model(artifact, *args, **kwargs):
        result = inspect(artifact, *args, **kwargs)
        if artifact["role"] == after:
            with open(model, "ab") as stream:
                stream.write(b"tampered")
        return result

    monkeypatch.setattr(runner_artifacts, "inspect_file_artifact", inspect_then_change_model)
    with pytest.raises(PlanError) as caught:
        stage_artifacts(spec, runtime, model, job)
    assert caught.value.code == code
    assert list(job.iterdir()) == []
    assert model.stat().st_nlink == 1  # only the job's link was removed


@pytest.mark.parametrize("error", [errno.EXDEV, errno.EPERM, errno.EMLINK])
def test_unlinkable_model_falls_back_to_a_private_copy(tmp_path, monkeypatch, error):
    spec, runtime, model, job = inputs(tmp_path)
    calls = no_link(monkeypatch, error)
    result = stage_artifacts(spec, runtime, model, job)
    assert calls == [{"follow_symlinks": False}]
    staged = result["model"].stat()
    assert staged.st_ino != model.stat().st_ino and staged.st_nlink == 1
    assert stat.S_IMODE(staged.st_mode) == 0o400
    assert result["model"].read_bytes() == model.read_bytes()
    assert result["measurements"]["model_staging"] == "copy"


def test_unexpected_link_failure_is_not_masked_by_a_copy(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    no_link(monkeypatch, errno.EIO)
    rejected("runner_artifact_staging_failed", *args)


def test_copy_fallback_requires_job_volume_space_first(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    no_link(monkeypatch)
    size = args[0]["model_artifact"]["download_bytes"]
    free = runner_artifacts.required_free_bytes(size) - 1
    monkeypatch.setattr(runner_artifacts.shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=free, used=0, free=free))
    rejected("insufficient_workspace", *args)


def test_disk_full_while_copying_reports_insufficient_workspace(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    copy = runner_artifacts._copy

    class Full:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

        def write(self, block):
            raise OSError(errno.ENOSPC, "No space left on device")

    real_fdopen = os.fdopen

    def full_copy(stream, destination, expected_size, budget=None):
        runner_artifacts.os.fdopen = lambda *a: Full(real_fdopen(*a))
        try:
            copy(stream, destination, expected_size, budget)
        finally:
            runner_artifacts.os.fdopen = real_fdopen

    monkeypatch.setattr(runner_artifacts, "_copy", full_copy)
    rejected("insufficient_workspace", *args)


def test_partial_extraction_failure_cleans_up_without_touching_inputs(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    copy = runner_artifacts._copy

    def fail_during_runtime(stream, destination, expected_size, budget=None):
        if destination == args[3] / "runtime/bin/libggml.so.1":
            destination.write_bytes(b"partial")
            raise OSError("private path must not escape")
        copy(stream, destination, expected_size, budget)

    monkeypatch.setattr(runner_artifacts, "_copy", fail_during_runtime)
    rejected("runner_artifact_staging_failed", *args)


def test_partial_directory_creation_failure_preserves_caller_files(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    job = args[3]
    path_type = type(job)
    mkdir = path_type.mkdir

    def competing_file(path, *positional, **keywords):
        if path == job / "model":
            path.write_text("caller-owned")
            raise FileExistsError("caller-owned path")
        return mkdir(path, *positional, **keywords)

    monkeypatch.setattr(path_type, "mkdir", competing_file)
    with pytest.raises(PlanError, match="^runner_artifact_staging_failed$"):
        stage_artifacts(*args)
    assert list(job.iterdir()) == [job / "model"]
    assert (job / "model").read_text() == "caller-owned"


def test_nonempty_job_is_preserved(tmp_path):
    args = inputs(tmp_path)
    sentinel = args[3] / "caller-owned"
    sentinel.write_bytes(b"preserve")
    with pytest.raises(PlanError, match="^runner_job_directory_not_private_empty$"):
        stage_artifacts(*args)
    assert list(args[3].iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"preserve"


def test_job_must_be_private_and_not_a_symlink(tmp_path):
    spec, runtime, model, job = inputs(tmp_path)
    job.chmod(0o755)
    rejected("runner_job_directory_not_private_empty", spec, runtime, model, job)
    job.chmod(0o700)
    alias = tmp_path / "job-alias"
    alias.symlink_to(job, target_is_directory=True)
    with pytest.raises(PlanError, match="^runner_job_directory_not_private_empty$"):
        stage_artifacts(spec, runtime, model, alias)
    assert list(job.iterdir()) == []
    assert alias.is_symlink()


@pytest.mark.parametrize("artifact_name,field,value", [
    ("runtime_artifact", "os", "macos"), ("runtime_artifact", "architecture", "aarch64"),
    ("model_artifact", "os", "windows"), ("model_artifact", "architecture", "aarch64"),
])
def test_native_platform_checked_for_both_artifacts(tmp_path, artifact_name, field, value):
    args = inputs(tmp_path)
    args[0][artifact_name][field] = value
    rejected("artifact_platform_mismatch", *args)


def test_darwin_rejects_exe_entrypoint(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    monkeypatch.setattr(runner_artifacts.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_artifacts.platform, "machine", lambda: "arm64")
    for name in ("runtime_artifact", "model_artifact"):
        args[0][name].update(os="macos", architecture="aarch64")
    args[0]["runtime_environment"]["entrypoint"] = "bin/llama-cli.exe"
    rejected("runtime_entrypoint_platform_mismatch", *args)


def test_unknown_native_platform_refused(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    monkeypatch.setattr(runner_artifacts.platform, "system", lambda: "Unknown")
    rejected("runner_platform_unsupported", *args)


def test_bounded_budget_refuses_oversized_declarations_before_copy(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    monkeypatch.setattr(runner_artifacts, "_MAX_READ_BYTES", 1024)
    rejected("inspection_budget_exceeded", *args)


def test_source_size_mismatch_refused(tmp_path):
    args = inputs(tmp_path)
    args[0]["model_artifact"]["download_bytes"] += 1
    rejected("artifact_download_size_mismatch", *args)


def test_source_mutation_during_copy_is_detected(tmp_path, monkeypatch):
    spec, runtime, model, job = inputs(tmp_path)
    copy = runner_artifacts._copy

    def mutate_source(stream, destination, expected_size, budget=None):
        copy(stream, destination, expected_size, budget)
        if destination == job / "staging/runtime.archive":
            runtime.write_bytes(b"changed while source handle was open")

    monkeypatch.setattr(runner_artifacts, "_copy", mutate_source)
    with pytest.raises(PlanError, match="^artifact_changed$"):
        stage_artifacts(spec, runtime, model, job)
    assert list(job.iterdir()) == []
    assert runtime.read_bytes() == b"changed while source handle was open"
    assert model.exists()


def test_darwin_arm64_native_artifact_staging(tmp_path, monkeypatch):
    macho = struct.pack("<IIIIIIII", 0xfeedfacf, 0x100000c, 0, 2, 0, 0, 0, 0)
    args = inputs(tmp_path, files={"bin/llama-cli": macho})
    monkeypatch.setattr(runner_artifacts.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_artifacts.platform, "machine", lambda: "arm64")
    for name in ("runtime_artifact", "model_artifact"):
        args[0][name].update(os="macos", architecture="aarch64")
    result = stage_artifacts(*args)
    assert result["executable"].read_bytes() == macho


def test_native_declaration_does_not_override_binary_header(tmp_path, monkeypatch):
    args = inputs(tmp_path)
    monkeypatch.setattr(runner_artifacts.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_artifacts.platform, "machine", lambda: "arm64")
    for name in ("runtime_artifact", "model_artifact"):
        args[0][name].update(os="macos", architecture="aarch64")
    rejected("binary_platform_mismatch", *args)


def with_extra(tmp_path, files, extras=(), runtime_files=None):
    """inputs() plus one CUDA-runtime-style shared-library archive with its own top-level directory."""
    spec, runtime, model, job = inputs(tmp_path, files=runtime_files)
    path = tmp_path / "input-extra.tar.gz"
    with tarfile.open(path, "w:gz") as output:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o644
            output.addfile(entry, io.BytesIO(data))
        for entry, data in extras:
            output.addfile(entry, io.BytesIO(data))
    extra = artifact(path, "dependency", sum(map(len, files.values())))
    extra.update(id="runtime-extra-0", name="cuda-runtime", version="b12110")
    spec["runtime_extras"] = [extra]
    return spec, runtime, model, job, path


def test_extra_archive_is_extracted_beside_the_runtime_with_its_library_directory(tmp_path):
    files = {"cudart-x64/libcudart.so.13": binary(), "cudart-x64/libcublas.so.13": binary()}
    spec, runtime, model, job, extra = with_extra(tmp_path, files)
    before = extra.read_bytes()
    result = stage_artifacts(spec, runtime, model, job, [extra])
    assert (job / "runtime/cudart-x64/libcudart.so.13").read_bytes() == binary()
    assert stat.S_IMODE((job / "runtime/cudart-x64/libcublas.so.13").stat().st_mode) == 0o500
    assert (job / "runtime/bin/llama-cli").read_bytes() == binary()
    assert result["library_dirs"] == [job / "runtime/bin", job / "runtime/cudart-x64"]
    [facts] = result["measurements"]["runtime_extras"]
    assert facts["file_count"] == 2
    assert "runtime_library_platform_headers_verified" in facts["checks"]
    assert "artifact_sha256_verified" in facts["checks"]
    assert extra.read_bytes() == before and not (job / "staging").exists()
    assert str(tmp_path) not in json.dumps(result["measurements"])


@pytest.mark.parametrize("files,extras,code", [
    ({"bin/libggml.so.1": binary()}, (), "archive_path_collision"),  # would replace a runtime member
    ({"bin/llama-cli": binary()}, (), "archive_path_collision"),
    ({"cudart/README.txt": b"not a library"}, (), "unsupported_binary_format"),
    ({"cudart/libcudart.so.13": binary()[:16]}, (), "unsupported_binary_platform"),
    ({"cudart/libcudart.so.13": binary()},
     [(tarfile.TarInfo("cudart/libcudart.so"), b"")], None),
])
def test_extra_archive_rejections_leave_no_partial_job(tmp_path, files, extras, code):
    if extras:
        link = extras[0][0]
        link.type, link.linkname = tarfile.SYMTYPE, "libcudart.so.13"
        code = "unsupported_archive_entry"  # aliases are only accepted inside the runtime archive
    spec, runtime, model, job, extra = with_extra(tmp_path, files, extras)
    with pytest.raises(PlanError) as caught:
        stage_artifacts(spec, runtime, model, job, [extra])
    assert caught.value.code == code
    assert list(job.iterdir()) == []


def test_extra_archive_for_another_architecture_is_rejected(tmp_path):
    arm = bytearray(binary())
    struct.pack_into("<H", arm, 18, 183)
    spec, runtime, model, job, extra = with_extra(tmp_path, {"cudart/libcudart.so.13": bytes(arm)})
    with pytest.raises(PlanError, match="^binary_platform_mismatch$"):
        stage_artifacts(spec, runtime, model, job, [extra])


@pytest.mark.parametrize("paths", [[], ["one", "two"]])
def test_extra_paths_must_match_the_request(tmp_path, paths):
    spec, runtime, model, job, extra = with_extra(tmp_path, {"cudart/libcudart.so.13": binary()})
    with pytest.raises(PlanError, match="^runtime_extra_paths_mismatch$"):
        stage_artifacts(spec, runtime, model, job, [extra for _ in paths])
    assert list(job.iterdir()) == []


def test_extra_archive_bytes_are_verified_against_their_pin(tmp_path):
    spec, runtime, model, job, extra = with_extra(tmp_path, {"cudart/libcudart.so.13": binary()})
    spec["runtime_extras"][0]["checksum"] = "sha256:" + "0" * 64
    with pytest.raises(PlanError, match="^artifact_checksum_mismatch$"):
        stage_artifacts(spec, runtime, model, job, [extra])
    assert list(job.iterdir()) == []
