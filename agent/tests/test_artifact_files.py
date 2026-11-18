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

from compass_agent.artifact_files import inspect_file_artifact, verify_linux_native_closure
from compass_agent.artifact_io import ReadBudget
from compass_agent.plan_contracts.cuda_training_contract import PROFILE_AARCH64, PROFILE_X86_64, PROFILES
from compass_agent.planning_validation import PlanError

LINUX = {arch: {"os": "linux", "architecture": arch} for arch in ("x86_64", "aarch64")}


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


def wheel_fixture(tmp_path, *, dependencies=(), python=">=3.10", changes=None, omit=(), record_change=None,
                  tag=None, target_os="macos", compression=zipfile.ZIP_DEFLATED, architecture="x86_64"):
    tag = tag or (f"cp313-cp313-manylinux_2_28_{architecture}" if target_os == "linux" else "py3-none-any")
    root = "synthetic-1.0.dist-info/"
    metadata = "Metadata-Version: 2.1\nName: synthetic\nVersion: 1.0\nRequires-Python: " + python + "\n"
    metadata += "".join("Requires-Dist: " + item + "\n" for item in dependencies)
    files = {"synthetic/__init__.py": b"raise RuntimeError('MUST NEVER IMPORT')\n",
             root + "METADATA": (metadata + "\n").encode(),
             root + "WHEEL": f"Wheel-Version: 1.0\nGenerator: synthetic\nRoot-Is-Purelib: true\nTag: {tag}\n\n".encode()}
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
    path = tmp_path / f"synthetic-1.0-{tag}.whl"
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    artifact = artifact_for(path, format="wheel", os=target_os,
                            architecture=architecture if target_os == "linux" else "aarch64",
                            installed=sum(map(len, files.values())))
    environment = {"kind": "python_wheels", "python_version": "3.13.1", "abi": "cp313",
                   "platform_tag": "macosx_15_0_arm64", "dependencies_complete": True}
    if target_os == "linux":
        environment["platform_tag"] = "manylinux_2_28_" + architecture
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


def dynamic_elf(*, needed=(), soname=None, rpath=None, runpath=None, glibc=None, architecture="x86_64"):
    """Small ELF64 with one mapped string table and a dynamic segment."""
    strings = bytearray(b"\0")
    dynamic = []
    for tag, items in ((1, needed), (14, [soname] if soname else []),
                       (15, [rpath] if rpath else []), (29, [runpath] if runpath else [])):
        for item in items:
            dynamic.append((tag, len(strings)))
            strings.extend(item.encode() + b"\0")
    if glibc:
        strings.extend(glibc.encode() + b"\0")
    string_offset = 64 + 2 * 56
    dynamic_offset = string_offset + len(strings)
    dynamic.extend([(5, 0x1000 + string_offset), (10, len(strings)), (0, 0)])
    data = bytearray(elf(architecture))
    struct.pack_into("<Q", data, 32, 64)
    struct.pack_into("<HH", data, 54, 56, 2)
    length = dynamic_offset + 16 * len(dynamic)
    data.extend(struct.pack("<IIQQQQQQ", 1, 4, 0, 0x1000, 0, length, length, 1))
    data.extend(struct.pack("<IIQQQQQQ", 2, 4, dynamic_offset, 0x1000 + dynamic_offset,
                            0, 16 * len(dynamic), 16 * len(dynamic), 1))
    data.extend(strings)
    data.extend(b"".join(struct.pack("<qQ", *item) for item in dynamic))
    return bytes(data)


@pytest.mark.parametrize("tag", [
    "cp313-cp313-linux_x86_64", "cp313-cp313-manylinux_2_28_x86_64",
    "cp39-abi3-manylinux_2_17_x86_64", "py3-none-any",
])
def test_linux_wheel_compatible_target_tags(tmp_path, tag):
    artifact, path, environment = wheel_fixture(tmp_path, tag=tag, target_os="linux")
    result = inspect(artifact, path, environment=environment)
    assert "linux_native_metadata_verified" in result["checks"]


@pytest.mark.parametrize("tag", [
    "cp312-cp312-linux_x86_64", "cp313-cp313-manylinux_2_29_x86_64",
    "cp313-cp313-manylinux_2_28_aarch64", "cp313-cp313-musllinux_1_2_x86_64",
    "cp314-abi3-manylinux_2_28_x86_64",
])
def test_linux_wheel_incompatible_target_tags(tmp_path, tag):
    artifact, path, environment = wheel_fixture(tmp_path, tag=tag, target_os="linux")
    rejected("wheel_platform_mismatch", artifact, path, environment=environment)


def test_linux_native_torch_nvidia_and_bundled_libgomp_closure(tmp_path):
    files = {
        "torch/lib/libtorch.so": dynamic_elf(needed=["libcudart.so.13", "libgomp.so.1", "libc.so.6"]),
        "torch/lib/libgomp.so.1": dynamic_elf(needed=["libpthread.so.0"]),
        "nvidia/cuda_runtime/lib/libcudart.so.13": dynamic_elf(needed=["libcuda.so.1", "libdl.so.2"]),
    }
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", tag="cp313-cp313-linux_x86_64", changes=files)
    facts = inspect(artifact, path, environment=environment)
    assert verify_linux_native_closure([facts], "3.13.1", "x86_64") == ["linux_native_dependency_closure_verified"]
    facts["native_libraries"] = [item for item in facts["native_libraries"]
                                 if not item["path"].endswith("/libgomp.so.1")]
    with pytest.raises(PlanError, match="native_dependency_missing"):
        verify_linux_native_closure([facts], "3.13.1", "x86_64")


@pytest.mark.parametrize("rpath", ["/usr/lib", "$ORIGIN:/tmp", "$LIB", "$ORIGIN/../../../../../../outside"])
def test_linux_native_library_paths_cannot_escape(tmp_path, rpath):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", changes={"synthetic/native.so": dynamic_elf(rpath=rpath)})
    with pytest.raises(PlanError, match="unsafe_native_library_path"):
        facts = inspect(artifact, path, environment=environment)
        verify_linux_native_closure([facts], "3.13.1", "x86_64")


@pytest.mark.parametrize("binary,code", [
    (dynamic_elf(glibc="GLIBC_2.29"), "native_glibc_mismatch"),
    (b"not ELF", "unsupported_binary_format"),
    (elf("aarch64"), "binary_platform_mismatch"),
])
def test_linux_native_wheel_rejects_wrong_binary_and_new_glibc(tmp_path, binary, code):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", changes={"synthetic/native.so": binary})
    rejected(code, artifact, path, environment=environment)


def test_linux_native_runtime_streamed_archive_and_alias(tmp_path):
    files = {"python/bin/python3": dynamic_elf(needed=["libpython3.13.so.1.0"], rpath="$ORIGIN/../lib"),
             "python/lib/libpython3.13.so.1.0": dynamic_elf(needed=["libc.so.6"])}
    path = archive_file(tmp_path, files, "tar.gz",
                        [tar_link("python/lib/libpython3.13.so", "libpython3.13.so.1.0")])
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    facts = inspect_file_artifact(
        artifact, path, model_layout=None,
        runtime_environment={"kind": "prebuilt_archive", "entrypoint": "python/bin/python3"},
        artifacts=[artifact], budget=ReadBudget(), linux_native=True)
    assert len(facts["native_libraries"]) == 3
    verify_linux_native_closure([facts], "3.13.1", "x86_64")


def test_linux_native_origin_resolution_and_fixed_bitsandbytes_selection(tmp_path):
    files = {
        "synthetic/native.so": dynamic_elf(needed=["libprivate.so"], rpath="$ORIGIN/../private"),
        "private/libprivate.so": dynamic_elf(),
        "bitsandbytes/libbitsandbytes_cuda129.so": dynamic_elf(needed=["libcudart.so.12"]),
        "bitsandbytes/libbitsandbytes_cuda130.so": dynamic_elf(needed=["libc.so.6"]),
        "bitsandbytes/libbitsandbytes_cpu.so": dynamic_elf(needed=["libc.so.6"]),
    }
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", changes=files)
    facts = inspect(artifact, path, environment=environment)
    checks = verify_linux_native_closure([facts], "3.13.1", "x86_64")
    assert "bitsandbytes_unused_cuda_variants_excluded" in checks
    facts["native_libraries"][-1]["needed"] = ["libunexpected.so"]
    with pytest.raises(PlanError, match="native_dependency_missing"):
        verify_linux_native_closure([facts], "3.13.1", "x86_64")


def test_linux_native_needed_must_not_be_absolute(tmp_path):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux",
        changes={"synthetic/native.so": dynamic_elf(needed=["/tmp/libbad.so"])})
    rejected("unsupported_native_dependency", artifact, path, environment=environment)


@pytest.mark.parametrize("glibc", ["GLIBCXX_3.4.26", "CXXABI_1.3.12"])
def test_linux_native_cxxabi_floor_is_not_system_escape(tmp_path, glibc):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", changes={"synthetic/native.so": dynamic_elf(glibc=glibc)})
    rejected("native_cxxabi_mismatch", artifact, path, environment=environment)


def test_tar_archive_entry_count_bounded(tmp_path):
    files = {f"f{index}": b"" for index in range(4097)}
    path = archive_file(tmp_path, files, "tar")
    rejected("archive_entry_limit", artifact_for(path), path)


def test_linux_wheel_official_pytorch_origin_preserves_filename_inspection(tmp_path):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", tag="cp313-cp313-linux_x86_64")
    artifact["source"] = "https://download.pytorch.org/whl/cu130/" + path.name
    assert "wheel_record_verified" in inspect(artifact, path, environment=environment)["checks"]


def test_linux_native_payload_cannot_claim_platform_independent_wheel(tmp_path):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", tag="py3-none-any",
        changes={"synthetic/native.so": dynamic_elf()})
    rejected("wheel_platform_mismatch", artifact, path, environment=environment)


@pytest.mark.parametrize("name", [
    "bitsandbytes/libbitsandbytes_cuda130.so",
    "bitsandbytes/libbitsandbytes_cpu.so",
    "other/libbitsandbytes_cuda129.so",
])
def test_linux_native_variant_exclusion_is_not_permissive(tmp_path, name):
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", changes={name: dynamic_elf(needed=["libunprovided.so"])})
    facts = inspect(artifact, path, environment=environment)
    with pytest.raises(PlanError, match="native_dependency_missing"):
        verify_linux_native_closure([facts], "3.13.1", "x86_64")


def test_linux_native_malformed_program_table_is_rejected(tmp_path):
    binary = bytearray(dynamic_elf())
    struct.pack_into("<Q", binary, 32, len(binary))
    artifact, path, environment = wheel_fixture(
        tmp_path, target_os="linux", changes={"synthetic/native.so": bytes(binary)})
    rejected("invalid_binary_header", artifact, path, environment=environment)


@pytest.mark.parametrize("format", ["zip", "tar.gz"])
def test_explicit_archive_entry_limit_preserves_default_bound(tmp_path, format):
    files = {"bin/runner": elf(), **{f"f{index}": b"" for index in range(4096)}}
    path = archive_file(tmp_path, files, format)
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    environment = {"kind": "prebuilt_archive", "entrypoint": "bin/runner"}
    rejected("archive_entry_limit", artifact, path, environment=environment)
    result = inspect_file_artifact(
        artifact, path, model_layout=None, runtime_environment=environment,
        artifacts=[artifact], budget=ReadBudget(), archive_entry_limit=8192)
    assert result["file_count"] == 4097


@pytest.mark.parametrize("limit", [0, -1, 32769, True, 8192.0, "8192", None])
def test_explicit_archive_entry_limit_rejects_invalid_values(tmp_path, limit):
    artifact, path, environment = runtime(tmp_path)
    with pytest.raises(PlanError, match="invalid_archive_entry_limit"):
        inspect_file_artifact(
            artifact, path, model_layout=None, runtime_environment=environment,
            artifacts=[artifact], budget=ReadBudget(), archive_entry_limit=limit)


def test_inventory_entry_limit_hard_ceiling_and_exact_boundary():
    from compass_agent.artifact_files import _Inventory

    inventory = _Inventory(entry_limit=32768)
    for index in range(32768):
        inventory.add(f"f{index}", False, 0)
    with pytest.raises(PlanError, match="archive_entry_limit"):
        inventory.add("overflow", False, 0)
    for limit in (0, 32769, True):
        with pytest.raises(PlanError, match="invalid_archive_entry_limit"):
            _Inventory(entry_limit=limit)


def test_python_standalone_origin_relative_needed_resolves_inside_runtime(tmp_path):
    """Synthetic form of the official CPython libpython3.so DT_NEEDED, not a runtime smoke."""
    files = {
        "python/bin/python3": dynamic_elf(needed=["libpython3.13.so.1.0"], rpath="$ORIGIN/../lib"),
        "python/lib/libpython3.so": dynamic_elf(
            needed=["$ORIGIN/../lib/libpython3.13.so.1.0"], soname="libpython3.so"),
        "python/lib/libpython3.13.so.1.0": dynamic_elf(needed=["libc.so.6"]),
    }
    path = archive_file(tmp_path, files, "tar.gz")
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    facts = inspect_file_artifact(artifact, path, model_layout=None,
        runtime_environment={"kind": "prebuilt_archive", "entrypoint": "python/bin/python3"},
        artifacts=[artifact], budget=ReadBudget(), linux_native=True)
    assert "linux_native_dependency_closure_verified" in verify_linux_native_closure([facts], "3.13.18", "x86_64")
    facts["native_libraries"] = [item for item in facts["native_libraries"]
                                if not item["path"].endswith("/libpython3.13.so.1.0")]
    with pytest.raises(PlanError, match="native_dependency_missing"):
        verify_linux_native_closure([facts], "3.13.18", "x86_64")


@pytest.mark.parametrize("needed,code", [
    ("$ORIGIN/../../../../../../libbad.so", "unsafe_native_library_path"),
    ("$ORIGIN/../../../../../../../runtime/libbad.so", "unsafe_native_library_path"),
    ("/tmp/libbad.so", "unsupported_native_dependency"),
    ("$LIB/libbad.so", "unsupported_native_dependency"),
    ("$ORIGIN/$UNKNOWN/libbad.so", "unsupported_native_dependency"),
])
def test_native_origin_needed_never_escapes_or_uses_unknown_variables(tmp_path, needed, code):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={"synthetic/native.so": dynamic_elf(needed=[needed])})
    with pytest.raises(PlanError, match=code):
        facts = inspect(artifact, path, environment=environment)
        verify_linux_native_closure([facts], "3.13.18", "x86_64")


def test_native_soname_remains_a_bare_identity(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={"synthetic/native.so": dynamic_elf(soname="$ORIGIN/libprivate.so")})
    rejected("unsupported_native_dependency", artifact, path, environment=environment)


def test_cuda_python_projection_identity_is_exact():
    from compass_agent.artifact_files import _check_cuda_training_python
    from compass_agent.job_worker import lease_runtime, load_profiles

    artifacts = {}
    for profile_id in (PROFILE_X86_64, PROFILE_AARCH64):
        runtime = lease_runtime(next(item for item in load_profiles() if item["id"] == profile_id))
        artifact = {**runtime, "name": "cpython", "version": "3.13.18", "role": "runtime", "format": "archive",
                    **LINUX[PROFILES[profile_id]["architecture"]]}
        _check_cuda_training_python(artifact)
        artifacts[profile_id] = artifact
        for key in ("checksum", "source", "name", "version", "role", "format", "os", "architecture",
                    "download_bytes", "installed_bytes"):
            changed = {**artifact, key: "not-the-pinned-archive"}
            with pytest.raises(PlanError, match="invalid_cuda_training_python_projection"):
                _check_cuda_training_python(changed)
    # Each architecture admits only its own pinned CPython bytes, never the other profile's.
    for profile_id, other in ((PROFILE_X86_64, "aarch64"), (PROFILE_AARCH64, "x86_64")):
        with pytest.raises(PlanError, match="invalid_cuda_training_python_projection"):
            _check_cuda_training_python({**artifacts[profile_id], "architecture": other})


@pytest.mark.parametrize("architecture,other", [("x86_64", "aarch64"), ("aarch64", "x86_64")])
def test_cuda_python_projection_excludes_only_proven_gui_paths(architecture, other):
    from compass_agent.artifact_files import _cuda_training_python_excluded_member

    target = LINUX[architecture]
    for path in ("python/lib/libtcl9.0.so", "python/lib/libtcl9tk9.0.so",
                 "python/lib/itcl4.3.8/libtcl9itcl4.3.8.so",
                 "python/lib/thread3.0.6/libtcl9thread3.0.6.so",
                 f"python/lib/python3.13/lib-dynload/_tkinter.cpython-313-{architecture}-linux-gnu.so",
                 "python/lib/tcl9.0/init.tcl", "python/lib/tcl9/pkgIndex.tcl",
                 "python/lib/tk9.0/tk.tcl", "python/lib/python3.13/tkinter/__init__.py"):
        assert _cuda_training_python_excluded_member(target, path)
    assert _cuda_training_python_excluded_member(target, "python/share/terminfo/t/tkterm")
    for path in ("python/lib/python3.13/idlelib/Icons/tk.gif",
                 "python/lib/tcl9.0-other/keep", "python/lib/python3.13/tkinter-extra/keep",
                 f"python/lib/python3.13/lib-dynload/_ssl.cpython-313-{architecture}-linux-gnu.so",
                 # Another architecture's extension name is not this archive's proven GUI member.
                 f"python/lib/python3.13/lib-dynload/_tkinter.cpython-313-{other}-linux-gnu.so"):
        assert not _cuda_training_python_excluded_member(target, path)
    with pytest.raises(PlanError, match="invalid_cuda_training_python_projection"):
        _cuda_training_python_excluded_member({"os": "macos", "architecture": architecture}, "python/lib/tk9.0/x")


def test_cuda_python_projection_validates_all_bytes_without_materializing_gui(tmp_path, monkeypatch):
    from compass_agent import artifact_files, runner_artifacts

    files = {
        "python/bin/python3.13": dynamic_elf(needed=["libc.so.6"]),
        "python/lib/libtcl9.0.so": dynamic_elf(runpath="/tools/deps/lib"),
        "python/lib/libtcl9tk9.0.so": dynamic_elf(runpath="/tools/deps/lib:/tools/deps/lib"),
        "python/lib/python3.13/lib-dynload/_tkinter.cpython-313-x86_64-linux-gnu.so": dynamic_elf(
            needed=["libtcl9.0.so"]),
        "python/lib/python3.13/tkinter/__init__.py": b"synthetic tkinter",
        "python/lib/tcl9.0/init.tcl": b"synthetic Tcl data",
        "python/lib/itcl4.3.8/pkgIndex.tcl": b"synthetic itcl",
        "python/lib/thread3.0.6/pkgIndex.tcl": b"synthetic thread",
        "python/lib/python3.13/idlelib/Icons/tk.gif": b"keep icon",
        "python/share/terminfo/t/tt": b"keep terminal",
    }
    path = archive_file(tmp_path, files, "tar.gz",
                        [tar_link("python/share/terminfo/t/tkterm", "tt")])
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    environment = {"kind": "prebuilt_archive", "entrypoint": "python/bin/python3.13"}
    kwargs = {"model_layout": None, "runtime_environment": environment, "artifacts": [artifact],
              "linux_native": True}
    # Only this synthetic-mechanics test substitutes the pin gate; exact real pin admission is tested above.
    monkeypatch.setattr(artifact_files, "_check_cuda_training_python", lambda value: None)
    monkeypatch.setattr(runner_artifacts, "_check_cuda_training_python", lambda value: None)
    with pytest.raises(PlanError, match="unsafe_native_library_path"):
        inspect_file_artifact(artifact, path, budget=ReadBudget(), **kwargs)
    facts = inspect_file_artifact(artifact, path, budget=ReadBudget(), cuda_training_python=True, **kwargs)
    assert facts["file_count"] == len(files)
    excluded = {name for name in files if artifact_files._cuda_training_python_excluded_member(artifact, name)}
    assert facts["runtime_projection"]["excluded_payload_bytes"] == sum(len(files[name]) for name in excluded)
    assert facts["runtime_projection"]["excluded_file_count"] == len(excluded)
    verify_linux_native_closure([facts], "3.13.18", "x86_64")
    root = tmp_path / "projected"
    root.mkdir(mode=0o700)
    runner_artifacts._extract(path, root, artifact, ReadBudget(), cuda_training_python=True)
    for name, raw in files.items():
        if name in excluded:
            assert not (root / name).exists()
        else:
            assert (root / name).read_bytes() == raw
    assert not (root / "python/share/terminfo").exists()
    with pytest.raises(PlanError, match="artifact_installed_size_mismatch"):
        inspect_file_artifact({**artifact, "installed_bytes": artifact["installed_bytes"] + 1},
                              path, budget=ReadBudget(), cuda_training_python=True, **kwargs)
    with pytest.raises(PlanError, match="artifact_checksum_mismatch"):
        inspect_file_artifact({**artifact, "checksum": "sha256:" + "0" * 64},
                              path, budget=ReadBudget(), cuda_training_python=True, **kwargs)


def test_cuda_wheel_projection_requires_an_exact_registered_wheel():
    from compass_agent.artifact_files import _check_cuda_training_wheel
    from compass_agent.cuda_training_contract import wheel_identity
    from compass_agent.job_worker import lease_runtime, load_profiles

    for profile_id in (PROFILE_X86_64, PROFILE_AARCH64):
        architecture = PROFILES[profile_id]["architecture"]
        runtime = lease_runtime(next(item for item in load_profiles() if item["id"] == profile_id))
        pinned = next(item for item in runtime["extra_artifacts"]
                      if wheel_identity(item["source"])[0] == "bitsandbytes")
        assert pinned["source"].endswith(f"_{architecture}.whl")
        name, version, _ = wheel_identity(pinned["source"])
        artifact = {**pinned, "name": name, "version": version, "role": "dependency",
                    "format": "wheel", **LINUX[architecture]}
        _check_cuda_training_wheel(artifact)
        for key in ("source", "checksum", "download_bytes", "installed_bytes", "name", "version", "format", "os",
                    "architecture"):
            with pytest.raises(PlanError, match="invalid_cuda_training_wheel_projection"):
                _check_cuda_training_wheel({**artifact, key: "not-a-pinned-wheel"})
        # The same pinned wheel presented as the other architecture is not in that profile's closure.
        other = "x86_64" if architecture == "aarch64" else "aarch64"
        with pytest.raises(PlanError, match="invalid_cuda_training_wheel_projection"):
            _check_cuda_training_wheel({**artifact, "architecture": other})


def test_cuda_source_wheel_projection_preserves_record_and_original_bytes(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    selected = "bitsandbytes/libbitsandbytes_cuda130.so"
    files = {
        selected: dynamic_elf(needed=["libc.so.6"], runpath="/usr/local/cuda-13.0/targets/x86_64-linux/lib"),
        "bitsandbytes/libbitsandbytes_xpu2025.so": dynamic_elf(glibc="GLIBC_2.32"),
        "bitsandbytes/libbitsandbytes_rocm64.so": dynamic_elf(runpath="/opt/rocm/lib"),
    }
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", changes=files)
    original = path.read_bytes()
    # Synthetic mechanics only; real projection pin admission is checked separately.
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    monkeypatch.setattr(artifact_files, "_cuda_training_wheel_excluded_member",
        lambda artifact, member: member in PROFILES[PROFILE_X86_64]["excluded_wheel_paths"])
    with pytest.raises(PlanError):
        inspect(artifact, path, environment=environment)
    facts = inspect_file_artifact(artifact, path, model_layout=None, runtime_environment=environment,
        artifacts=[artifact], budget=ReadBudget(), cuda_training_wheels=True)
    assert path.read_bytes() == original
    assert "wheel_record_verified" in facts["checks"]
    assert facts["runtime_projection"]["excluded_file_count"] == 2
    assert facts["runtime_projection"]["runpath_rewrite_count"] == 1
    assert [entry["path"] for entry in facts["native_libraries"]] == ["wheel/" + selected]
    assert facts["native_libraries"][0]["runpath"] == ["$ORIGIN"]
    verify_linux_native_closure([facts], "3.13.18", "x86_64")


@pytest.mark.parametrize("member,runpath", [
    ("bitsandbytes/libbitsandbytes_cuda130.so", "/usr/local/cuda-14/lib"),
    ("other/libforeign.so", "/usr/local/cuda-13.0/targets/x86_64-linux/lib"),
    ("bitsandbytes/libbitsandbytes_cuda130.so", "$ORIGIN:"),
])
def test_cuda_source_projection_does_not_allow_other_runpath_slots(tmp_path, monkeypatch, member, runpath):
    from compass_agent import artifact_files

    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={member: dynamic_elf(runpath=runpath)})
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    with pytest.raises(PlanError, match="unsafe_native_library_path"):
        inspect_file_artifact(artifact, path, model_layout=None, runtime_environment=environment,
            artifacts=[artifact], budget=ReadBudget(), cuda_training_wheels=True)


def test_cuda_projection_never_excludes_an_unknown_native_variant(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={"bitsandbytes/libbitsandbytes_xpu2027.so": dynamic_elf(glibc="GLIBC_2.32")})
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    with pytest.raises(PlanError, match="native_glibc_mismatch"):
        inspect_file_artifact(artifact, path, model_layout=None, runtime_environment=environment,
            artifacts=[artifact], budget=ReadBudget(), cuda_training_wheels=True)


def test_cusparselt_only_has_an_unchanged_empty_cwd_metadata_view(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    member = "nvidia/cusparselt/lib/libcusparseLt.so.0"
    assert all(member not in rules["wheel_runpath_rewrites"] for rules in PROFILES.values())
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={member: dynamic_elf(needed=["libc.so.6"], runpath="$ORIGIN:")})
    original = path.read_bytes()
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    with pytest.raises(PlanError, match="unsafe_native_library_path"):
        inspect(artifact, path, environment=environment)
    facts = inspect_file_artifact(artifact, path, model_layout=None, runtime_environment=environment,
        artifacts=[artifact], budget=ReadBudget(), cuda_training_wheels=True)
    assert path.read_bytes() == original
    assert facts["runtime_projection"]["runpath_rewrite_count"] == 0
    assert facts["runtime_projection"]["unchanged_cwd_normalization_count"] == 1
    assert facts["native_libraries"][0]["runpath"] == ["$ORIGIN"]


def test_fixed_python_projection_omits_only_the_six_proven_distlib_launchers(tmp_path, monkeypatch):
    from compass_agent import artifact_files, runner_artifacts

    launchers = [name for name in PROFILES[PROFILE_X86_64]["excluded_paths"] if name.endswith(".exe")]
    assert len(launchers) == 6
    files = {"python/bin/python3.13": dynamic_elf()}
    files.update({name: b"MZ" + b"\0" * 62 for name in launchers})
    path = archive_file(tmp_path, files, "tar.gz")
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    kwargs = {"model_layout": None, "runtime_environment": {
        "kind": "prebuilt_archive", "entrypoint": "python/bin/python3.13"},
        "artifacts": [artifact], "linux_native": True}
    monkeypatch.setattr(artifact_files, "_check_cuda_training_python", lambda value: None)
    monkeypatch.setattr(runner_artifacts, "_check_cuda_training_python", lambda value: None)
    with pytest.raises(PlanError, match="binary_platform_mismatch"):
        inspect_file_artifact(artifact, path, budget=ReadBudget(), **kwargs)
    facts = inspect_file_artifact(artifact, path, budget=ReadBudget(), cuda_training_python=True, **kwargs)
    assert facts["file_count"] == 7 and facts["runtime_projection"]["excluded_file_count"] == 6
    root = tmp_path / "projected"
    root.mkdir(mode=0o700)
    runner_artifacts._extract(path, root, artifact, ReadBudget(), cuda_training_python=True)
    assert (root / "python/bin/python3.13").is_file()
    assert all(not (root / name).exists() for name in launchers)
    files["python/lib/python3.13/site-packages/pip/_vendor/distlib/unexpected.exe"] = b"MZ" + b"\0" * 62
    path = archive_file(tmp_path, files, "tar.gz")
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    kwargs["artifacts"] = [artifact]
    with pytest.raises(PlanError, match="binary_platform_mismatch"):
        inspect_file_artifact(artifact, path, budget=ReadBudget(), cuda_training_python=True, **kwargs)


def test_setuptools_launcher_projection_requires_exact_pinned_source_and_owner():
    from compass_agent.artifact_files import _check_cuda_training_wheel, _cuda_training_wheel_excluded_member
    from compass_agent.cuda_training_contract import wheel_identity
    from compass_agent.job_worker import lease_runtime, load_profiles

    runtime = lease_runtime(next(item for item in load_profiles() if item["id"] == PROFILE_X86_64))
    pinned = next(item for item in runtime["extra_artifacts"] if wheel_identity(item["source"])[0] == "setuptools")
    artifact = {**pinned, "name": "setuptools", "version": "84.2.1", "role": "dependency",
                "format": "wheel", "os": "linux", "architecture": "x86_64"}
    _check_cuda_training_wheel(artifact)
    for leaf in ("cli-32.exe", "cli-64.exe", "cli-arm64.exe", "cli.exe",
                 "gui-32.exe", "gui-64.exe", "gui-arm64.exe", "gui.exe"):
        member = "setuptools/" + leaf
        assert _cuda_training_wheel_excluded_member(artifact, member)
        assert not _cuda_training_wheel_excluded_member({**artifact, "name": "other"}, member)
        assert not _cuda_training_wheel_excluded_member({**artifact, "version": "84.2.0"}, member)
    assert not _cuda_training_wheel_excluded_member(artifact, "setuptools/unexpected.exe")
    with pytest.raises(PlanError, match="invalid_cuda_training_wheel_projection"):
        _check_cuda_training_wheel({**artifact, "checksum": "sha256:" + "0" * 64})


def test_setuptools_proven_pe_data_projection_retains_all_record_checks(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    members = ["setuptools/" + leaf for leaf in (
        "cli-32.exe", "cli-64.exe", "cli-arm64.exe", "cli.exe",
        "gui-32.exe", "gui-64.exe", "gui-arm64.exe", "gui.exe")]
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", tag="py3-none-any",
        changes={name: b"MZ" + b"\0" * 62 for name in members})
    original = path.read_bytes()
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    predicate = artifact_files._cuda_training_wheel_excluded_member
    monkeypatch.setattr(artifact_files, "_cuda_training_wheel_excluded_member",
        lambda artifact, member: predicate({**artifact, "name": "setuptools", "version": "84.2.1"}, member))
    with pytest.raises(PlanError, match="binary_platform_mismatch"):
        inspect(artifact, path, environment=environment)
    facts = inspect_file_artifact(artifact, path, model_layout=None, runtime_environment=environment,
        artifacts=[artifact], budget=ReadBudget(), cuda_training_wheels=True)
    assert facts["runtime_projection"]["excluded_file_count"] == 8
    assert "wheel_record_verified" in facts["checks"]
    assert path.read_bytes() == original


def test_fixed_terminfo_projection_counts_case_distinct_and_relative_alias_data(tmp_path, monkeypatch):
    from compass_agent import artifact_files, runner_artifacts

    files = {"python/bin/python3.13": dynamic_elf(),
             "python/share/terminfo/a/adm1178": b"synthetic terminfo"}
    aliases = [tar_link("python/share/terminfo/1/1178", "../a/adm1178"),
               tar_link("python/share/terminfo/2/2621A", "../a/adm1178"),
               tar_link("python/share/terminfo/2/2621a", "../a/adm1178")]
    path = archive_file(tmp_path, files, "tar.gz", aliases)
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    options = {"model_layout": None, "runtime_environment": {
        "kind": "prebuilt_archive", "entrypoint": "python/bin/python3.13"},
        "artifacts": [artifact], "linux_native": True}
    monkeypatch.setattr(artifact_files, "_check_cuda_training_python", lambda value: None)
    monkeypatch.setattr(runner_artifacts, "_check_cuda_training_python", lambda value: None)
    with pytest.raises(PlanError, match="unsupported_archive_entry"):
        inspect_file_artifact(artifact, path, budget=ReadBudget(), **options)
    facts = inspect_file_artifact(artifact, path, budget=ReadBudget(), cuda_training_python=True, **options)
    assert facts["file_count"] == 2
    assert facts["runtime_projection"]["excluded_symlink_count"] == 3
    assert facts["runtime_projection"]["discarded_terminfo_entry_count"] == 4
    with pytest.raises(PlanError, match="archive_entry_limit"):
        inspect_file_artifact(artifact, path, budget=ReadBudget(), cuda_training_python=True,
                              archive_entry_limit=4, **options)
    root = tmp_path / "projected"
    root.mkdir(mode=0o700)
    runner_artifacts._extract(path, root, artifact, ReadBudget(), cuda_training_python=True)
    assert (root / "python/bin/python3.13").is_file()
    assert not (root / "python/share/terminfo").exists()


@pytest.mark.parametrize("name,target", [
    ("python/share/terminfo/a/bad", "/outside"),
    ("python/share/terminfo/a/bad", "../../../../outside"),
    ("python/bin/unsafe", "../lib/provider.so"),
])
def test_fixed_terminfo_projection_does_not_broaden_link_escape_rules(tmp_path, monkeypatch, name, target):
    from compass_agent import artifact_files

    files = {"python/bin/python3.13": dynamic_elf()}
    path = archive_file(tmp_path, files, "tar.gz", [tar_link(name, target)])
    artifact = artifact_for(path, installed=sum(map(len, files.values())))
    monkeypatch.setattr(artifact_files, "_check_cuda_training_python", lambda value: None)
    with pytest.raises(PlanError, match="unsupported_archive_entry"):
        inspect_file_artifact(artifact, path, model_layout=None, runtime_environment={
            "kind": "prebuilt_archive", "entrypoint": "python/bin/python3.13"},
            artifacts=[artifact], budget=ReadBudget(), linux_native=True, cuda_training_python=True)


def test_discarded_terminfo_still_rejects_exact_duplicates_and_retained_case_collisions():
    from compass_agent.artifact_files import _Inventory

    inventory = _Inventory()
    inventory.add_discarded_terminfo("python/share/terminfo/2/2621A", False, 0)
    inventory.add_discarded_terminfo("python/share/terminfo/2/2621a", False, 0)
    with pytest.raises(PlanError, match="duplicate_archive_path"):
        inventory.add_discarded_terminfo("python/share/terminfo/2/2621A", False, 0)
    inventory.add("bin/Keep", False, 1)
    with pytest.raises(PlanError):
        inventory.add("bin/keep", False, 1)


def test_stored_linux_wheel_spools_large_dynamic_offset_before_native_seeks(tmp_path):
    # Real ZIP_STORED reads: the old ZipExtFile.seek requested > MAX_READ_BYTES at once.
    original = dynamic_elf(needed=["libc.so.6"], runpath="$ORIGIN")
    dynamic_offset = struct.unpack_from("<Q", original, 64 + 56 + 8)[0]
    dynamic_size = struct.unpack_from("<Q", original, 64 + 56 + 32)[0]
    relocated_offset = 12 * 1024 * 1024
    binary = bytearray(original[:dynamic_offset])
    binary.extend(b"\0" * (relocated_offset - len(binary)))
    binary.extend(original[dynamic_offset:dynamic_offset + dynamic_size])
    struct.pack_into("<QQ", binary, 64 + 32, len(binary), len(binary))
    struct.pack_into("<Q", binary, 64 + 56 + 8, relocated_offset)
    struct.pack_into("<Q", binary, 64 + 56 + 16, 0x1000 + relocated_offset)
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        compression=zipfile.ZIP_STORED, changes={"synthetic/large.so": bytes(binary)})
    budget = ReadBudget()
    facts = inspect(artifact, path, environment=environment, budget=budget)
    assert facts["native_libraries"][0]["needed"] == ["libc.so.6"]
    assert facts["native_libraries"][0]["runpath"] == ["$ORIGIN"]
    assert "wheel_record_verified" in facts["checks"]
    assert budget.consumed <= budget.limit


@pytest.mark.parametrize("corrupt_record", [False, True])
def test_real_wheel_archive_accepts_record_hashed_vendored_dist_info(tmp_path, corrupt_record):
    # Actual setuptools-style nested metadata: not another installed distribution.
    nested = ("autocommand-2.2.2", "backports.tarfile-1.2.0", "importlib_metadata-8.7.1",
              "jaraco.text-4.0.0", "jaraco_context-6.1.0", "jaraco_functools-4.4.0",
              "more_itertools-10.8.0", "packaging-26.3", "platformdirs-4.4.0",
              "tomli-2.4.0", "wheel-0.46.3", "zipp-3.23.0")
    changes = {}
    for distribution in nested:
        name, version = distribution.rsplit("-", 1)
        prefix = "synthetic/_vendor/" + distribution + ".dist-info/"
        changes[prefix + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\n".encode()
        changes[prefix + "WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"
        changes[prefix + "RECORD"] = b"original vendored provenance is payload,not recursively parsed\n"
    def edit_record(rows):
        if corrupt_record:
            next(row for row in rows if row[0].startswith("synthetic/_vendor/"))[1] = "sha256:invalid"
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes=changes, record_change=edit_record)
    if corrupt_record:
        rejected("wheel_record_mismatch", artifact, path, environment=environment)
    else:
        facts = inspect(artifact, path, environment=environment)
        assert facts["file_count"] == 4 + 3 * len(nested)
        assert "wheel_metadata_verified" in facts["checks"]
        assert "wheel_record_verified" in facts["checks"]


def test_torch_parent_rpaths_resolve_within_the_actual_private_runtime(tmp_path):
    observed_rpath = ":".join([
        "$ORIGIN/../../nvidia/cudnn/lib", "$ORIGIN/../../nvidia/nvshmem/lib",
        "$ORIGIN/../../nvidia/nccl/lib", "$ORIGIN/../../nvidia/cusparselt/lib",
        "$ORIGIN/../../nvidia/cu13/lib", "$ORIGIN", "$ORIGIN/lib",
    ])
    files = {
        "torch/_C.cpython-313-x86_64-linux-gnu.so": dynamic_elf(
            needed=["libtorch_python.so", "libpthread.so.0", "libc.so.6"], rpath=observed_rpath),
        "torch/lib/libtorch_python.so": dynamic_elf(needed=["libc.so.6"]),
        "nvidia/cudnn/lib/libcudnn.so.9": dynamic_elf(needed=["libc.so.6"]),
    }
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", changes=files)
    facts = inspect(artifact, path, environment=environment)
    assert "linux_native_dependency_closure_verified" in verify_linux_native_closure([facts], "3.13.18", "x86_64")
    assert all(entry["path"].startswith("wheel/") for entry in facts["native_libraries"])
    provider = next(entry for entry in facts["native_libraries"]
                    if entry["path"] == "wheel/torch/lib/libtorch_python.so")
    installed_alias = {**provider,
        "path": "runtime/python/lib/python3.13/site-packages/torch/lib/libtorch_python.so"}
    with pytest.raises(PlanError, match="native_library_collision"):
        verify_linux_native_closure([facts, {"native_libraries": [installed_alias]}], "3.13.18", "x86_64")


def test_native_parent_needed_can_use_a_verified_private_runtime_library(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux",
        changes={"synthetic/native.so": dynamic_elf(needed=["$ORIGIN/../../../libprivate.so"])})
    wheel = inspect(artifact, path, environment=environment)
    runtime_path = archive_file(tmp_path, {
        "python/bin/python3.13": dynamic_elf(),
        "python/lib/libprivate.so": dynamic_elf(needed=["libc.so.6"]),
    }, "tar.gz")
    runtime = artifact_for(runtime_path, installed=len(dynamic_elf()) + len(dynamic_elf(needed=["libc.so.6"])))
    runtime_facts = inspect_file_artifact(runtime, runtime_path, model_layout=None, runtime_environment={
        "kind": "prebuilt_archive", "entrypoint": "python/bin/python3.13"},
        artifacts=[runtime], budget=ReadBudget(), linux_native=True)
    assert "linux_native_dependency_closure_verified" in verify_linux_native_closure([wheel, runtime_facts], "3.13.18", "x86_64")


def test_torch_rpath_still_cannot_escape_the_actual_runtime_root(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", changes={
        "torch/_C.cpython-313-x86_64-linux-gnu.so": dynamic_elf(
            needed=["libc.so.6"], rpath="$ORIGIN/../../../../../../outside"),
    })
    facts = inspect(artifact, path, environment=environment)
    with pytest.raises(PlanError, match="unsafe_native_library_path"):
        verify_linux_native_closure([facts], "3.13.18", "x86_64")


@pytest.mark.parametrize("version", ["3.13.18/../../outside", "3.013.18", "3.13.1000", "9.13.18", None])
def test_native_physical_layout_rejects_unbounded_or_invalid_python_versions(version):
    with pytest.raises(PlanError, match="invalid_python_runtime"):
        verify_linux_native_closure([], version, "x86_64")


@pytest.mark.parametrize("tag", [
    "cp313-cp313-linux_aarch64", "cp313-cp313-manylinux_2_28_aarch64", "cp313-cp313-manylinux_2_17_aarch64",
    "cp39-abi3-manylinux2014_aarch64", "py3-none-any",
])
def test_aarch64_linux_wheel_compatible_target_tags(tmp_path, tag):
    artifact, path, environment = wheel_fixture(tmp_path, tag=tag, target_os="linux", architecture="aarch64")
    assert "linux_native_metadata_verified" in inspect(artifact, path, environment=environment)["checks"]


@pytest.mark.parametrize("tag", [
    "cp313-cp313-manylinux_2_28_x86_64", "cp313-cp313-manylinux_2_29_aarch64",
    # glibc 2.16 predates every aarch64 manylinux floor; manylinux2010 never existed for aarch64.
    "cp313-cp313-manylinux_2_16_aarch64", "cp313-cp313-manylinux2010_aarch64",
    "cp313-cp313-musllinux_1_2_aarch64", "cp313-cp313-linux_x86_64",
])
def test_aarch64_linux_wheel_incompatible_target_tags(tmp_path, tag):
    artifact, path, environment = wheel_fixture(tmp_path, tag=tag, target_os="linux", architecture="aarch64")
    rejected("wheel_platform_mismatch", artifact, path, environment=environment)


def interpreter_elf(architecture, interpreter):
    """ELF64 executable with only a PT_INTERP segment naming ``interpreter``."""
    loader = interpreter.encode() + b"\0"
    data = bytearray(elf(architecture))
    struct.pack_into("<Q", data, 32, 64)
    struct.pack_into("<HH", data, 54, 56, 1)
    data.extend(struct.pack("<IIQQQQQQ", 3, 4, 64 + 56, 64 + 56, 0, len(loader), len(loader), 1))
    return bytes(data + loader)


@pytest.mark.parametrize("architecture,loader,code", [
    ("aarch64", "/lib/ld-linux-aarch64.so.1", None),
    ("aarch64", "/lib64/ld-linux-x86-64.so.2", "unsupported_native_dependency"),
    ("x86_64", "/lib64/ld-linux-x86-64.so.2", None),
    ("x86_64", "/lib/ld-linux-aarch64.so.1", "unsupported_native_dependency"),
])
def test_native_executable_interpreter_is_the_target_architecture_loader(tmp_path, architecture, loader, code):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", architecture=architecture,
        changes={"torch/bin/tool": interpreter_elf(architecture, loader)})
    if code is None:
        assert "linux_native_metadata_verified" in inspect(artifact, path, environment=environment)["checks"]
    else:
        rejected(code, artifact, path, environment=environment)


def test_aarch64_wheel_rejects_x86_64_elf_members(tmp_path):
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", architecture="aarch64",
        changes={"synthetic/native.so": dynamic_elf(needed=["libc.so.6"])})
    rejected("binary_platform_mismatch", artifact, path, environment=environment)


@pytest.mark.parametrize("architecture,other", [("aarch64", "x86_64"), ("x86_64", "aarch64")])
def test_native_closure_system_loader_follows_the_target_architecture(architecture, other):
    loaders = {"x86_64": "ld-linux-x86-64.so.2", "aarch64": "ld-linux-aarch64.so.1"}
    facts = {"native_libraries": [{"path": "wheel/torch/lib/libtorch.so", "needed": [loaders[architecture]],
                                   "soname": None, "rpath": [], "runpath": []}]}
    assert verify_linux_native_closure([facts], "3.13.18", architecture) == [
        "linux_native_dependency_closure_verified"]
    with pytest.raises(PlanError, match="native_dependency_missing"):
        verify_linux_native_closure([facts], "3.13.18", other)
    with pytest.raises(PlanError, match="unsupported_binary_platform"):
        verify_linux_native_closure([facts], "3.13.18", "riscv64")


def test_aarch64_bitsandbytes_sbsa_runpath_slot_is_the_only_admitted_rewrite(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    selected = "bitsandbytes/libbitsandbytes_cuda130.so"
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    for architecture, runpath, accepted in (
            ("aarch64", "/usr/local/cuda-13.0/targets/sbsa-linux/lib", True),
            ("aarch64", "/usr/local/cuda-13.0/targets/x86_64-linux/lib", False),
            ("x86_64", "/usr/local/cuda-13.0/targets/sbsa-linux/lib", False)):
        folder = tmp_path / f"{architecture}-{accepted}"
        folder.mkdir()
        artifact, path, environment = wheel_fixture(folder, target_os="linux", architecture=architecture,
            changes={selected: dynamic_elf(needed=["libc.so.6"], runpath=runpath, architecture=architecture)})
        original = path.read_bytes()
        kwargs = {"model_layout": None, "runtime_environment": environment, "artifacts": [artifact],
                  "budget": ReadBudget(), "cuda_training_wheels": True}
        if not accepted:
            with pytest.raises(PlanError, match="unsafe_native_library_path"):
                inspect_file_artifact(artifact, path, **kwargs)
            continue
        facts = inspect_file_artifact(artifact, path, **kwargs)
        assert path.read_bytes() == original
        assert facts["runtime_projection"]["runpath_rewrite_count"] == 1
        assert facts["native_libraries"][0]["runpath"] == ["$ORIGIN"]
        verify_linux_native_closure([facts], "3.13.18", "aarch64")


def test_wheel_member_exclusions_are_scoped_to_the_artifact_architecture():
    from compass_agent.artifact_files import _cuda_training_wheel_excluded_member

    owner = {"name": "bitsandbytes", "version": "0.50.2"}
    x86, arm = {**owner, **LINUX["x86_64"]}, {**owner, **LINUX["aarch64"]}
    assert _cuda_training_wheel_excluded_member(x86, "bitsandbytes/libbitsandbytes_cuda118.so")
    assert _cuda_training_wheel_excluded_member(arm, "bitsandbytes/libbitsandbytes_cuda118.so")
    # The aarch64 wheel has no ROCm/XPU variants; that x86_64 rule is never borrowed.
    assert _cuda_training_wheel_excluded_member(x86, "bitsandbytes/libbitsandbytes_rocm64.so")
    assert not _cuda_training_wheel_excluded_member(arm, "bitsandbytes/libbitsandbytes_rocm64.so")
    assert not _cuda_training_wheel_excluded_member(arm, "bitsandbytes/libbitsandbytes_cuda130.so")
    with pytest.raises(PlanError, match="invalid_cuda_training_wheel_projection"):
        _cuda_training_wheel_excluded_member({**owner, "os": "linux", "architecture": "riscv64"},
                                             "bitsandbytes/libbitsandbytes_cuda118.so")


def test_nonstandard_declared_wheel_tag_is_admitted_only_for_the_exact_pinned_profile_wheel(tmp_path, monkeypatch):
    from compass_agent import artifact_files

    tag = "py3-none-manylinux2014_aarch64"
    declared = b"Wheel-Version: 1.0\nGenerator: synthetic\nRoot-Is-Purelib: false\nTag: py3-none-manylinux2014_sbsa\n\n"
    artifact, path, environment = wheel_fixture(tmp_path, target_os="linux", architecture="aarch64", tag=tag,
                                                changes={"synthetic-1.0.dist-info/WHEEL": declared})
    monkeypatch.setattr(artifact_files, "_check_cuda_training_wheel", lambda value: None)
    kwargs = {"model_layout": None, "runtime_environment": environment, "artifacts": [artifact],
              "budget": ReadBudget()}
    # Without the CUDA profile gate, and with the gate but no pinned exception, the mismatch is refused.
    rejected("wheel_tag_mismatch", artifact, path, environment=environment)
    with pytest.raises(PlanError, match="wheel_tag_mismatch"):
        inspect_file_artifact(artifact, path, cuda_training_wheels=True, **kwargs)
    exception = {"checksum": artifact["checksum"], "declared_tags": ("py3-none-manylinux2014_sbsa",)}
    monkeypatch.setitem(PROFILES[PROFILE_AARCH64], "wheel_tag_exceptions", {path.name: exception})
    facts = inspect_file_artifact(artifact, path, cuda_training_wheels=True, **kwargs)
    assert "wheel_metadata_verified" in facts["checks"]
    # Bound to the exact bytes and to that profile: another checksum or architecture is refused.
    monkeypatch.setitem(PROFILES[PROFILE_AARCH64], "wheel_tag_exceptions",
                        {path.name: exception | {"checksum": "sha256:" + "0" * 64}})
    with pytest.raises(PlanError, match="wheel_tag_mismatch"):
        inspect_file_artifact(artifact, path, cuda_training_wheels=True, **kwargs)


def test_pinned_aarch64_cusparselt_exception_is_the_profile_wheel():
    from compass_agent.job_worker import load_profiles

    [(name, exception)] = PROFILES[PROFILE_AARCH64]["wheel_tag_exceptions"].items()
    profile = next(item for item in load_profiles() if item["id"] == PROFILE_AARCH64)
    pinned = next(item for item in profile["extra_artifacts"] if item["source"].endswith("/" + name))
    assert pinned["checksum"] == exception["checksum"]
    assert "wheel_tag_exceptions" not in PROFILES[PROFILE_X86_64]
