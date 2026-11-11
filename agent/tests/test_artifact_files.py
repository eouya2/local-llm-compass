"""Synthetic local bytes only: no downloaded artifacts, execution, or installation."""

import base64
import csv
import hashlib
import io
import stat
import struct
import tarfile
import zipfile

import pytest

from compass_agent.artifact_files import inspect_file_artifact
from compass_agent.artifact_io import ReadBudget
from compass_agent.planning_validation import PlanError


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def artifact_for(path, *, role="runtime", format="archive", os="linux", architecture="x86_64",
                 installed=0):
    data = path.read_bytes()
    return {"id": "synthetic", "kind": "model" if role == "model" else "package",
            "role": role, "name": "synthetic", "version": "1.0", "format": format,
            "source": "https://artifacts.example.org/" + path.name,
            "checksum": digest(data), "download_bytes": len(data), "installed_bytes": installed,
            "os": os, "architecture": architecture, "requires": [], "license": "MIT",
            "gated": False, "access_conditions": None}


def inspect(artifact, path, *, layout=None, environment=None, artifacts=None, budget=None):
    return inspect_file_artifact(artifact, path, model_layout=layout,
                                 runtime_environment=environment,
                                 artifacts=artifacts or [artifact],
                                 budget=budget or ReadBudget())


def rejected(code, artifact, path, **kwargs):
    with pytest.raises(PlanError) as caught:
        inspect(artifact, path, **kwargs)
    assert caught.value.code == code
    assert str(path) not in str(caught.value)


def elf(architecture="x86_64"):
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHI", header, 16, 2, 62 if architecture == "x86_64" else 183, 1)
    struct.pack_into("<H", header, 52, 64)
    return bytes(header)


def macho(architecture="aarch64", platform=1):
    cpu = 0x100000c if architecture == "aarch64" else 0x1000007
    return struct.pack("<IIIIIIII", 0xfeedfacf, cpu, 0, 2, 1, 24, 0, 0) + struct.pack("<IIIIII", 0x32, 24, platform, 0, 0, 0)


def pe(architecture="x86_64"):
    header = bytearray(64 + 24 + 112)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 64)
    header[64:68] = b"PE\0\0"
    struct.pack_into("<H", header, 68, 0x8664 if architecture == "x86_64" else 0xaa64)
    struct.pack_into("<HHH", header, 84, 112, 2, 0x20b)
    return bytes(header)


def archive_file(tmp_path, files, format="zip", extras=()):
    path = tmp_path / ("runtime." + format)
    if format == "zip":
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in files.items():
                # Preserve hostile wire names; ZipInfo(name) normalizes Windows
                # separators before writing, silently removing this test input.
                member = zipfile.ZipInfo()
                member.filename = member.orig_filename = name
                member.compress_type = archive.compression
                archive.writestr(member, data)
            for info, data in extras:
                archive.writestr(info, data)
    else:
        mode = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}[format]
        with tarfile.open(path, mode) as archive:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            for info, data in extras:
                archive.addfile(info, io.BytesIO(data))
    return path


def runtime(tmp_path, *, format="zip", binary=None, os="linux", architecture="x86_64", extras=()):
    files = {"bin/runner": elf() if binary is None else binary, "LICENSE": b"synthetic"}
    path = archive_file(tmp_path, files, format, extras)
    artifact = artifact_for(path, installed=sum(map(len, files.values())), os=os, architecture=architecture)
    environment = {"kind": "prebuilt_archive", "prebuilt": True, "entrypoint": "bin/runner",
                   "system_requirements": []}
    return artifact, path, environment


@pytest.mark.parametrize("version", [2, 3])
def test_gguf_header_and_pinned_bytes(tmp_path, version):
    path = tmp_path / "synthetic.gguf"
    data = struct.pack("<4sIQQ", b"GGUF", version, 0, 0)
    path.write_bytes(data)
    artifact = artifact_for(path, role="model", format="file", installed=len(data))
    layout = {"kind": "single_file", "complete": True, "weight_map": None,
              "files": [{"path": path.name, "role": "weights", "checksum": digest(data), "size_bytes": len(data)}]}
    result = inspect(artifact, path, layout=layout)
    assert result["checksum"] == digest(data)
    assert "gguf_header_verified" in result["checks"]
    assert "tensor" not in str(result)
    artifact["download_bytes"] += 1
    rejected("artifact_download_size_mismatch", artifact, path, layout=layout)


@pytest.mark.parametrize("data,code", [(b"not a model", "invalid_gguf_header"),
                                        (struct.pack("<4sIQQ", b"GGUF", 99, 0, 0), "unsupported_gguf_version")])
def test_invalid_gguf_bytes(tmp_path, data, code):
    path = tmp_path / "synthetic.gguf"
    path.write_bytes(data)
    artifact = artifact_for(path, role="model", format="file", installed=len(data))
    layout = {"kind": "single_file", "complete": True, "files": [
        {"path": path.name, "role": "weights", "checksum": digest(data), "size_bytes": len(data)}]}
    rejected(code, artifact, path, layout=layout)


@pytest.mark.parametrize("format", ["zip", "tar", "tar.gz", "tar.bz2", "tar.xz"])
def test_runtime_archive_variants(tmp_path, format):
    artifact, path, environment = runtime(tmp_path, format=format)
    before = set(tmp_path.iterdir())
    result = inspect(artifact, path, environment=environment)
    assert result["file_count"] == 2
    assert "runtime_binary_platform_header_verified" in result["checks"]
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize("os,architecture,binary", [
    ("linux", "aarch64", elf("aarch64")),
    ("macos", "aarch64", macho()), ("macos", "x86_64", macho("x86_64")),
    ("windows", "x86_64", pe()), ("windows", "aarch64", pe("aarch64")),
])
def test_runtime_platform_headers(tmp_path, os, architecture, binary):
    artifact, path, environment = runtime(tmp_path, os=os, architecture=architecture, binary=binary)
    inspect(artifact, path, environment=environment)


def test_fat_macho_streamed_distant_slice(tmp_path):
    first, second = macho("x86_64"), macho("aarch64")
    offset = 2 * 1024 * 1024
    header = struct.pack(">II", 0xcafebabe, 2)
    header += struct.pack(">IIIII", 0x1000007, 0, 48, len(first), 0)
    header += struct.pack(">IIIII", 0x100000c, 0, offset, len(second), 0)
    binary = header + first + b"\0" * (offset - 48 - len(first)) + second
    artifact, path, environment = runtime(tmp_path, os="macos", architecture="aarch64", binary=binary)
    inspect(artifact, path, environment=environment)


@pytest.mark.parametrize("binary,code", [(elf("aarch64"), "binary_platform_mismatch"),
                                         (b"#!/bin/sh\necho no\n", "unsupported_binary_format"),
                                         (b"MZ", "invalid_binary_header")])
def test_runtime_binary_rejections(tmp_path, binary, code):
    artifact, path, environment = runtime(tmp_path, binary=binary)
    rejected(code, artifact, path, environment=environment)


def test_ios_macho_is_not_macos(tmp_path):
    artifact, path, environment = runtime(tmp_path, os="macos", architecture="aarch64", binary=macho(platform=2))
    rejected("binary_platform_mismatch", artifact, path, environment=environment)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/drive", "dir\\name", "a/./b", "a//b", "a/../b", "bad\x01name", "nul.txt"])
@pytest.mark.parametrize("format", ["zip", "tar"])
def test_archive_unsafe_member_names(tmp_path, name, format):
    artifact, path, environment = runtime(tmp_path, format=format)
    files = {"bin/runner": elf(), name: b"payload"}
    path = archive_file(tmp_path, files, format)
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    rejected("unsafe_archive_path", artifact, path, environment=environment)


@pytest.mark.parametrize("names", [("A/file", "a/other"), ("bin", "bin/runner"), ("bin/runner/child", "bin/runner")])
def test_archive_case_and_file_directory_collisions(tmp_path, names):
    files = dict.fromkeys(names, b"payload")
    path = archive_file(tmp_path, files)
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    rejected("archive_path_collision", artifact, path)


def test_zip_symlink_rejected(tmp_path):
    member = zipfile.ZipInfo("link")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    artifact, path, environment = runtime(tmp_path, extras=[(member, b"target")])
    rejected("unsupported_archive_entry", artifact, path, environment=environment)


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE])
def test_tar_nonregular_entries_rejected(tmp_path, kind):
    member = tarfile.TarInfo("link")
    member.type = kind
    member.linkname = "bin/runner"
    artifact, path, environment = runtime(tmp_path, format="tar", extras=[(member, b"")])
    rejected("unsupported_archive_entry", artifact, path, environment=environment)


def tar_link(name, target):
    member = tarfile.TarInfo(name)
    member.type = tarfile.SYMTYPE
    member.linkname = target
    return member, b""


def test_runtime_same_directory_file_alias_chain_without_extraction(tmp_path):
    links = [tar_link("bin/alias", "runner"), tar_link("bin/alias2", "alias")]
    artifact, path, environment = runtime(tmp_path, format="tar.gz", extras=links)
    before = path.read_bytes()
    result = inspect(artifact, path, environment=environment)
    assert result["internal_symlink_count"] == 2
    assert "same_directory_file_symlinks_verified" in result["checks"]
    assert path.read_bytes() == before
    assert not (tmp_path / "bin").exists()


@pytest.mark.parametrize("links", [
    [("bin/alias", "missing")],
    [("bin/alias", "alias")],
    [("bin/a", "b"), ("bin/b", "a")],
    [("alias", "bin")],
])
def test_runtime_dangling_cyclic_and_directory_links_rejected(tmp_path, links):
    artifact, path, environment = runtime(
        tmp_path, format="tar", extras=[tar_link(*link) for link in links],
    )
    rejected("invalid_archive_link", artifact, path, environment=environment)


@pytest.mark.parametrize("target", ["../runner", "/runner", "dir/runner", "C:runner", "runner\\x00"])
def test_runtime_link_escape_and_unsafe_targets_rejected(tmp_path, target):
    artifact, path, environment = runtime(
        tmp_path, format="tar", extras=[tar_link("bin/alias", target)],
    )
    with pytest.raises(PlanError):
        inspect(artifact, path, environment=environment)


def test_model_archives_still_reject_file_aliases(tmp_path):
    artifact, path, environment = runtime(
        tmp_path, format="tar", extras=[tar_link("bin/alias", "runner")],
    )
    artifact["role"] = "model"
    rejected("unsupported_archive_entry", artifact, path, environment=environment)


def test_missing_entrypoint_and_bad_installed_size(tmp_path):
    artifact, path, environment = runtime(tmp_path)
    environment["entrypoint"] = "not-present"
    rejected("runtime_entrypoint_missing", artifact, path, environment=environment)
    artifact["installed_bytes"] += 1
    rejected("artifact_installed_size_mismatch", artifact, path, environment=environment)


def test_checksum_before_content_and_bounded_budget(tmp_path):
    artifact, path, environment = runtime(tmp_path)
    artifact["checksum"] = "sha256:" + "0" * 64
    rejected("artifact_checksum_mismatch", artifact, path, environment=environment)
    artifact["checksum"] = digest(path.read_bytes())
    rejected("inspection_budget_exceeded", artifact, path, environment=environment, budget=ReadBudget(limit_bytes=8))


def model_archive(tmp_path, *, files=None, format="zip"):
    files = files or {"config.json": b"{}", "tokenizer_config.json": b"{}", "tokenizer.json": b"{}",
                      "one.safetensors": b"synthetic shard one", "two.safetensors": b"synthetic shard two",
                      "model.safetensors.index.json": b'{"weight_map":{"a":"one.safetensors","b":"two.safetensors"}}'}
    roles = {"config.json": "configuration", "tokenizer_config.json": "tokenizer_configuration",
             "tokenizer.json": "tokenizer", "model.safetensors.index.json": "weights_index"}
    layout = {"kind": "snapshot_archive", "complete": True,
              "weight_map": {"a": "one.safetensors", "b": "two.safetensors"},
              "files": [{"path": name, "role": roles.get(name, "weights"), "checksum": digest(body), "size_bytes": len(body)}
                        for name, body in files.items()]}
    path = archive_file(tmp_path, files, format)
    return artifact_for(path, role="model", installed=sum(map(len, files.values()))), path, layout


@pytest.mark.parametrize("format", ["zip", "tar.gz"])
def test_model_snapshot_exact_inventory_hashes_and_index(tmp_path, format):
    artifact, path, layout = model_archive(tmp_path, format=format)
    result = inspect(artifact, path, layout=layout)
    assert result["file_count"] == 6
    assert "model_member_sha256_verified" in result["checks"]
    assert "safetensors_valid" not in result["checks"]


@pytest.mark.parametrize("mutation,code", [("hash", "model_member_mismatch"), ("missing", "model_inventory_mismatch"),
                                           ("map", "model_weight_map_mismatch")])
def test_model_manifest_mismatch(tmp_path, mutation, code):
    artifact, path, layout = model_archive(tmp_path)
    if mutation == "hash":
        layout["files"][0]["checksum"] = "sha256:" + "0" * 64
    elif mutation == "missing":
        layout["files"].pop()
    else:
        layout["weight_map"]["a"] = "two.safetensors"
    rejected(code, artifact, path, layout=layout)


@pytest.mark.parametrize("body,code", [(b"[]", "model_json_not_object"), (b'{"x":1,"x":2}', "duplicate_json_key")])
def test_model_config_json_must_be_strict_object(tmp_path, body, code):
    artifact, path, layout = model_archive(tmp_path, files={"config.json": body})
    rejected(code, artifact, path, layout=layout)


def wheel_fixture(tmp_path, *, dependencies=(), python=">=3.10", changes=None, omit=(), record_change=None):
    root = "synthetic-1.0.dist-info/"
    metadata = "Metadata-Version: 2.1\nName: synthetic\nVersion: 1.0\nRequires-Python: " + python + "\n"
    metadata += "".join("Requires-Dist: " + item + "\n" for item in dependencies)
    files = {"synthetic/__init__.py": b"raise RuntimeError('MUST NEVER IMPORT')\n",
             root + "METADATA": (metadata + "\n").encode(),
             root + "WHEEL": b"Wheel-Version: 1.0\nGenerator: synthetic\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"}
    files.update(changes or {})
    for path in omit:
        files.pop(path, None)
    rows = []
    for name, body in files.items():
        encoded = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b"=").decode()
        rows.append([name, "sha256=" + encoded, str(len(body))])
    rows.append([root + "RECORD", "", ""])
    if record_change:
        record_change(rows)
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    files[root + "RECORD"] = output.getvalue().encode()
    path = tmp_path / "synthetic-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    artifact = artifact_for(path, format="wheel", os="macos", architecture="aarch64", installed=sum(map(len, files.values())))
    environment = {"kind": "python_wheels", "python_version": "3.13.1", "abi": "cp313",
                   "platform_tag": "macosx_15_0_arm64", "dependencies_complete": True}
    return artifact, path, environment


def test_wheel_metadata_record_and_target_markers(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, dependencies=[
        'dependency>=2; sys_platform == "darwin" and platform_machine == "arm64"',
        'not-on-target==9; sys_platform == "linux"',
        'not-python==1; python_version < "3.12"',
    ])
    artifact["requires"] = [{"name": "dependency", "version": "2.1"}]
    dependency = dict(artifact, id="dependency", name="dependency", version="2.1", requires=[])
    result = inspect(artifact, path, environment=environment, artifacts=[artifact, dependency])
    assert "wheel_dependencies_verified" in result["checks"]
    assert "wheel_record_verified" in result["checks"]


@pytest.mark.parametrize("requires,code", [
    (["dependency>=2"], "wheel_dependency_mismatch"),
    (["dependency @ https://example.org/package.whl"], "unsupported_wheel_dependency"),
    (["dependency[extra]>=2"], "unsupported_wheel_dependency"),
    (['dependency; extra == "feature"'], "unsupported_wheel_marker"),
    (['dependency; platform_release == "test"'], "unsupported_wheel_marker"),
])
def test_wheel_dependency_rejections(tmp_path, requires, code):
    artifact, path, environment = wheel_fixture(tmp_path, dependencies=requires)
    rejected(code, artifact, path, environment=environment)


def test_wheel_requires_python_target_not_host(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, python="<3.13")
    rejected("wheel_python_mismatch", artifact, path, environment=environment)


@pytest.mark.parametrize("change", [lambda rows: rows.pop(0),
                                    lambda rows: rows.append(rows[0]),
                                    lambda rows: rows[0].__setitem__(1, "sha256=wrong"),
                                    lambda rows: rows[0].__setitem__(2, "999"),
                                    lambda rows: rows.append(["unknown", "", ""])])
def test_wheel_record_corruption(tmp_path, change):
    artifact, path, environment = wheel_fixture(tmp_path, record_change=change)
    rejected("wheel_record_mismatch", artifact, path, environment=environment)


@pytest.mark.parametrize("changes,code", [
    ({"synthetic-1.0.dist-info/METADATA": b"Name: other\nVersion: 1.0\n\n"}, "wheel_metadata_mismatch"),
    ({"synthetic-1.0.dist-info/METADATA": b"Name: synthetic\nVersion: 2.0\n\n"}, "wheel_metadata_mismatch"),
    ({"synthetic-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: cp313-none-any\n\n"}, "wheel_tag_mismatch"),
    ({"other-1.0.dist-info/METADATA": b"Name: other\nVersion: 1.0\n\n"}, "invalid_wheel_metadata"),
])
def test_wheel_content_metadata_mismatch(tmp_path, changes, code):
    artifact, path, environment = wheel_fixture(tmp_path, changes=changes)
    rejected(code, artifact, path, environment=environment)


def test_wheel_missing_metadata(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, omit=["synthetic-1.0.dist-info/METADATA"])
    rejected("wheel_metadata_missing", artifact, path, environment=environment)


def test_wheel_pinned_dependency_version_must_satisfy_specifier(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, dependencies=["dependency>=3"])
    artifact["requires"] = [{"name": "dependency", "version": "2.1"}]
    dependency = dict(artifact, name="dependency", version="2.1", requires=[])
    rejected("wheel_dependency_mismatch", artifact, path, environment=environment, artifacts=[artifact, dependency])


def test_decompression_is_charged(tmp_path):
    files = {"bin/runner": elf(), "large": b"x" * (2 * 1024 * 1024)}
    path = archive_file(tmp_path, files)
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    environment = {"kind": "prebuilt_archive", "entrypoint": "bin/runner"}
    rejected("inspection_budget_exceeded", artifact, path, environment=environment,
             budget=ReadBudget(limit_bytes=1024 * 1024))


def test_archive_entry_count_bounded(tmp_path):
    files = {f"f{index}": b"" for index in range(4097)}
    path = archive_file(tmp_path, files)
    artifact = artifact_for(path)
    rejected("archive_entry_limit", artifact, path)


def test_metadata_capture_bounded(tmp_path):
    artifact, path, layout = model_archive(tmp_path, files={"config.json": b" " * (4 * 1024 * 1024 + 1)})
    rejected("archive_metadata_limit", artifact, path, layout=layout)


def test_missing_metadata_stays_unknown(tmp_path):
    artifact, path, environment = runtime(tmp_path)
    rejected("artifact_metadata_missing", artifact, path)
    artifact, path, environment = wheel_fixture(tmp_path)
    rejected("artifact_metadata_missing", artifact, path)


def test_tar_compression_trailer_is_checked(tmp_path):
    artifact, path, environment = runtime(tmp_path, format="tar.gz")
    path.write_bytes(path.read_bytes()[:-8])
    artifact["checksum"] = digest(path.read_bytes())
    artifact["download_bytes"] = path.stat().st_size
    rejected("invalid_artifact_content", artifact, path, environment=environment)


def test_zip_duplicate_member_rejected(tmp_path):
    member = zipfile.ZipInfo("bin/runner")
    with pytest.warns(UserWarning, match="Duplicate name"):
        artifact, path, environment = runtime(tmp_path, extras=[(member, elf())])
    rejected("duplicate_archive_path", artifact, path, environment=environment)


@pytest.mark.parametrize("format", ["zip", "tar"])
def test_explicit_directory_after_implicit_directory_is_safe(tmp_path, format):
    if format == "zip":
        member = zipfile.ZipInfo("bin/")
    else:
        member = tarfile.TarInfo("bin")
        member.type = tarfile.DIRTYPE
    artifact, path, environment = runtime(tmp_path, format=format, extras=[(member, b"")])
    assert inspect(artifact, path, environment=environment)["file_count"] == 2


def test_wheel_inactive_dependency_cannot_remain_in_pinned_closure(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, dependencies=['dependency; sys_platform == "linux"'])
    artifact["requires"] = [{"name": "dependency", "version": "1.0"}]
    dependency = dict(artifact, name="dependency", requires=[])
    rejected("wheel_dependency_mismatch", artifact, path, environment=environment,
             artifacts=[artifact, dependency])


def test_wheel_record_with_non_sha256_hash_rejected(tmp_path):
    def alter(rows):
        rows[0][1] = "md5=not-sha256"
    artifact, path, environment = wheel_fixture(tmp_path, record_change=alter)
    rejected("wheel_record_mismatch", artifact, path, environment=environment)


def test_fat_macho_overlapping_slices_rejected(tmp_path):
    header = struct.pack(">II", 0xcafebabe, 2)
    header += struct.pack(">IIIII", 0x1000007, 0, 48, 56, 0)
    header += struct.pack(">IIIII", 0x100000c, 0, 48, 56, 0)
    artifact, path, environment = runtime(tmp_path, os="macos", architecture="aarch64",
                                          binary=header + macho("x86_64"))
    rejected("invalid_binary_header", artifact, path, environment=environment)


def test_report_does_not_claim_json_inspection_without_json_members(tmp_path):
    artifact, path, layout = model_archive(tmp_path, files={"one.safetensors": b"hash-only"})
    result = inspect(artifact, path, layout=layout)
    assert "model_member_sha256_verified" in result["checks"]
    assert "model_json_verified" not in result["checks"]
    assert "model_weight_map_verified" not in result["checks"]
