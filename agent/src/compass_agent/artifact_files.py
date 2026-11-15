"""Read-only inspection of pinned files, archives and wheels; never a loader."""

import base64
import bz2
import csv
import gzip
import hashlib
import io
import lzma
import re
import stat
import struct
import tarfile
import unicodedata
import zipfile
import zlib
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
from urllib.parse import unquote, urlsplit

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import parse_tag
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from .artifact_io import hash_stream, open_regular
from .planning_validation import PlanError, decode_json

_CHUNK = 1024 * 1024
_BODY_LIMIT = 4 * _CHUNK
_ENTRY_LIMIT = 4096
_FAT = {b"\xca\xfe\xba\xbe": (">", False), b"\xbe\xba\xfe\xca": ("<", False),
        b"\xca\xfe\xba\xbf": (">", True), b"\xbf\xba\xfe\xca": ("<", True)}


def _fail(code):
    raise PlanError(code)


def _safe_name(name, directory):
    if not isinstance(name, str) or not name or len(name) > 1024:
        _fail("unsafe_archive_path")
    if directory and name.endswith("/"):
        name = name[:-1]
    parts = name.split("/")
    devices = {"CON", "PRN", "AUX", "NUL"}
    devices.update(f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(1, 10))
    if ("\\" in name or ":" in name or any(unicodedata.category(c).startswith("C") for c in name)
            or any(not p or p in {".", ".."} or len(p) > 255 or p.endswith((".", " "))
                   or p.split(".", 1)[0].upper() in devices for p in parts)):
        _fail("unsafe_archive_path")
    return name


class _Inventory:
    def __init__(self):
        self.explicit = set()
        self.nodes = {}
        self.files = {}
        self.links = {}
        self.total = 0

    def add(self, name, directory, size):
        name = _safe_name(name, directory)
        if len(self.explicit) >= _ENTRY_LIMIT:
            _fail("archive_entry_limit")
        folded = name.casefold()
        if folded in self.explicit:
            _fail("duplicate_archive_path")
        self.explicit.add(folded)
        parts = name.split("/")
        for index in range(1, len(parts) + 1):
            path = "/".join(parts[:index])
            key = path.casefold()
            is_dir = index < len(parts) or directory
            old = self.nodes.get(key)
            if old is not None and old != (path, is_dir):
                _fail("archive_path_collision")
            self.nodes[key] = (path, is_dir)
        if not directory:
            if size < 0:
                _fail("invalid_archive_size")
            self.total += size
        return name

    def verify_links(self):
        for name in self.links:
            target = name
            visited = set()
            while target in self.links:
                if target in visited or len(visited) >= 32:
                    _fail("invalid_archive_link")
                visited.add(target)
                target = self.links[target]
            if target not in self.files:
                _fail("invalid_archive_link")


class _TarInfo(tarfile.TarInfo):
    @classmethod
    def frombuf(cls, buf, encoding, errors):
        member = super().frombuf(buf, encoding, errors)
        if member.type in (tarfile.XHDTYPE, tarfile.XGLTYPE,
                           tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
            if member.size > _BODY_LIMIT:
                _fail("archive_metadata_limit")
        if member.type == tarfile.GNUTYPE_SPARSE:
            _fail("unsupported_archive_entry")
        return member


def _read_content(stream, size):
    try:
        return stream.read(size)
    except OSError as error:
        # bz2 reports malformed compressed bytes as an errno-less OSError.
        # Real filesystem failures remain the caller's needs-information issue.
        if error.errno is None:
            raise PlanError("invalid_artifact_content") from None
        raise


class _ChargedReader:
    def __init__(self, stream, budget):
        self.stream = stream
        self.budget = budget

    def read(self, size):
        if size < 0 or size > _CHUNK:
            _fail("inspection_read_limit")
        data = _read_content(self.stream, size)
        self.budget.charge(len(data))
        return data


def _fat_ranges(header, size):
    endian, wide = _FAT[bytes(header[:4])]
    if len(header) < 8:
        _fail("invalid_binary_header")
    count = struct.unpack_from(endian + "I", header, 4)[0]
    width = 32 if wide else 20
    if not 1 <= count <= 64 or len(header) < 8 + count * width:
        _fail("invalid_binary_header")
    ranges = []
    for index in range(count):
        position = 8 + index * width
        cpu = struct.unpack_from(endian + "I", header, position)[0]
        offset, length = struct.unpack_from(endian + ("QQ" if wide else "II"),
                                            header, position + 8)
        if (offset < 8 + count * width or length < 32 or offset + length > size
                or any(offset < end and start < offset + length for _, start, end in ranges)):
            _fail("invalid_binary_header")
        ranges.append((cpu, offset, offset + length))
    return ranges


def _binary_platform(header, size, artifact, slices=None):
    target = (artifact["os"], artifact["architecture"])
    magic = bytes(header[:4])
    if magic in _FAT:
        ranges = _fat_ranges(header, size)
        found = set()
        for cpu, start, end in ranges:
            child = slices[start]
            if bytes(child[:4]) not in {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf"}:
                _fail("invalid_binary_header")
            endian = "<" if child[:4] == b"\xcf\xfa\xed\xfe" else ">"
            if len(child) < 8 or struct.unpack_from(endian + "I", child, 4)[0] != cpu:
                _fail("invalid_binary_header")
            arch = {0x1000007: "x86_64", 0x100000c: "aarch64"}.get(cpu)
            if arch is None or arch in found:
                _fail("unsupported_binary_platform")
            found.add(arch)
            _binary_platform(child, end - start, {"os": "macos", "architecture": arch})
        if target[0] != "macos" or target[1] not in found:
            _fail("binary_platform_mismatch")
        return
    if magic == b"\x7fELF":
        if (len(header) < 64 or header[4] != 2 or header[5] not in (1, 2)
                or header[6] != 1 or header[7] not in (0, 3)):
            _fail("unsupported_binary_platform")
        endian = "<" if header[5] == 1 else ">"
        kind, machine, version = struct.unpack_from(endian + "HHI", header, 16)
        if kind not in (2, 3) or version != 1 or struct.unpack_from(endian + "H", header, 52)[0] != 64:
            _fail("invalid_binary_header")
        actual = ("linux", {62: "x86_64", 183: "aarch64"}.get(machine))
    elif magic in {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf"}:
        if len(header) < 32:
            _fail("invalid_binary_header")
        endian = "<" if magic == b"\xcf\xfa\xed\xfe" else ">"
        cpu, _, kind, commands, command_bytes = struct.unpack_from(endian + "IIIII", header, 4)
        if kind != 2 or commands > 4096 or command_bytes > len(header) - 32:
            _fail("invalid_binary_header")
        offset = 32
        for _ in range(commands):
            if offset + 8 > 32 + command_bytes:
                _fail("invalid_binary_header")
            command, length = struct.unpack_from(endian + "II", header, offset)
            if length < 8 or offset + length > 32 + command_bytes:
                _fail("invalid_binary_header")
            if command in (0x25, 0x2f, 0x30):
                _fail("binary_platform_mismatch")
            if command == 0x32 and (length < 24 or struct.unpack_from(endian + "I", header, offset + 8)[0] != 1):
                _fail("binary_platform_mismatch")
            offset += length
        if offset != 32 + command_bytes:
            _fail("invalid_binary_header")
        actual = ("macos", {0x1000007: "x86_64", 0x100000c: "aarch64"}.get(cpu))
    elif header[:2] == b"MZ":
        if len(header) < 64:
            _fail("invalid_binary_header")
        offset = struct.unpack_from("<I", header, 60)[0]
        if offset < 64 or offset + 26 > len(header) or header[offset:offset + 4] != b"PE\0\0":
            _fail("invalid_binary_header")
        machine = struct.unpack_from("<H", header, offset + 4)[0]
        optional, flags = struct.unpack_from("<HH", header, offset + 20)
        if (optional < 112 or offset + 24 + optional > size
                or struct.unpack_from("<H", header, offset + 24)[0] != 0x20b
                or not flags & 2 or flags & 0x2000):
            _fail("invalid_binary_header")
        actual = ("windows", {0x8664: "x86_64", 0xaa64: "aarch64"}.get(machine))
    else:
        _fail("unsupported_binary_format")
    if actual != target:
        _fail("binary_platform_mismatch")


def _measure_member(stream, size, budget, *, capture=False, binary=False):
    if capture and size > _BODY_LIMIT:
        _fail("archive_metadata_limit")
    digest = hashlib.sha256()
    count = 0
    body = bytearray()
    slices = {}
    ranges = []
    while True:
        block = _read_content(stream, _CHUNK)
        if not block:
            break
        if budget is not None:
            budget.charge(len(block))
        if count + len(block) > size:
            _fail("archive_member_size_mismatch")
        digest.update(block)
        if capture:
            body.extend(block)
        elif binary:
            if not count and block[:4] in _FAT:
                ranges = _fat_ranges(block, size)
                slices = {start: bytearray() for _, start, _ in ranges}
            if count < _CHUNK:
                body.extend(block[:_CHUNK - count])
            for _, start, end in ranges:
                left, right = max(count, start), min(count + len(block), end, start + 65536)
                if left < right:
                    slices[start].extend(block[left - count:right - count])
        count += len(block)
    if count != size:
        _fail("archive_member_size_mismatch")
    return {"checksum": "sha256:" + digest.hexdigest(), "size_bytes": count,
            "body": bytes(body), "slices": slices}


def _archive(stream, artifact, layout, environment, budget, libraries=False):
    inventory = _Inventory()
    roles = {item["path"]: item["role"] for item in (layout or {}).get("files", [])}
    entrypoint = (environment or {}).get("entrypoint")

    retained_metadata = 0

    def visit(name, size, handle, member_budget):
        nonlocal retained_metadata
        capture = (artifact["format"] == "wheel" and name.endswith(("/METADATA", "/WHEEL", "/RECORD")))
        capture = capture or roles.get(name) in {"configuration", "tokenizer_configuration", "weights_index"}
        if capture:
            retained_metadata += size
            if retained_metadata > 16 * _CHUNK:
                _fail("archive_metadata_limit")
        inventory.files[name] = _measure_member(handle, size, member_budget, capture=capture,
                                                binary=libraries or name == entrypoint)

    magic = stream.read(6)
    stream.seek(0)
    if magic[:2] == b"PK":
        with zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) > _ENTRY_LIMIT:
                _fail("archive_entry_limit")
            for member in archive.infolist():
                directory = member.is_dir()
                _safe_name(member.orig_filename, directory)
                mode = member.external_attr >> 16
                filetype = stat.S_IFMT(mode)
                if (member.flag_bits & 1 or filetype not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                        or member.orig_filename != member.filename or (directory and member.file_size)
                        or (member.external_attr & 0x10 and not directory)):
                    _fail("unsupported_archive_entry")
                name = inventory.add(member.filename, directory, member.file_size)
                if not directory:
                    with archive.open(member) as handle:
                        visit(name, member.file_size, handle, budget)
    else:
        if artifact["format"] == "wheel":
            _fail("invalid_wheel_archive")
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
            for member in archive:
                if member.issym() and artifact["role"] == "runtime":
                    # Only same-directory regular-file aliases are inspected.
                    # Never follow filesystem links or allow directory aliases.
                    if member.size or "/" in member.linkname:
                        _fail("unsupported_archive_entry")
                    target = _safe_name(member.linkname, False)
                    name = inventory.add(member.name, False, 0)
                    parent = name.rpartition("/")[0]
                    inventory.links[name] = (parent + "/" if parent else "") + target
                    continue
                if (not (member.isfile() or member.isdir()) or member.sparse is not None
                        or any(key.startswith("GNU.sparse") for key in member.pax_headers)
                        or (member.isdir() and member.size)):
                    _fail("unsupported_archive_entry")
                name = inventory.add(member.name, member.isdir(), member.size)
                if member.isfile():
                    with archive.extractfile(member) as handle:
                        visit(name, member.size, handle, None)
            # tar stops at its end marker, potentially before a compression
            # trailer. Consume the decoder to EOF so its CRC/truncation checks
            # run, while charging padding and concatenated streams as well.
            while _read_content(reader, _CHUNK):
                pass
    inventory.verify_links()
    if inventory.total != artifact["installed_bytes"]:
        _fail("artifact_installed_size_mismatch")
    return inventory


def _model(inventory, layout):
    if layout is None or not layout.get("complete"):
        _fail("artifact_metadata_missing")
    if layout["kind"] != "snapshot_archive":
        _fail("model_layout_kind_mismatch")
    expected = {item["path"]: item for item in layout["files"]}
    if len(expected) != len(layout["files"]) or expected.keys() != inventory.files.keys():
        _fail("model_inventory_mismatch")
    checks = ["model_inventory_verified"]
    if expected:
        checks.append("model_member_sha256_verified")
    for name, declared in expected.items():
        measured = inventory.files[name]
        if measured["size_bytes"] != declared["size_bytes"] or measured["checksum"] != declared["checksum"]:
            _fail("model_member_mismatch")
        if declared["role"] in {"configuration", "tokenizer_configuration", "weights_index"}:
            document = decode_json(measured["body"])
            if not isinstance(document, dict):
                _fail("model_json_not_object")
            if declared["role"] == "weights_index" and document.get("weight_map") != layout["weight_map"]:
                _fail("model_weight_map_mismatch")
            if "model_json_verified" not in checks:
                checks.append("model_json_verified")
            if declared["role"] == "weights_index" and "model_weight_map_verified" not in checks:
                checks.append("model_weight_map_verified")
    return checks


def _message(body):
    try:
        body.decode("utf-8")
    except UnicodeError:
        _fail("invalid_wheel_metadata")
    message = BytesParser(policy=policy.default).parsebytes(body)
    if message.defects:
        _fail("invalid_wheel_metadata")
    return message


def _one(message, key, required=True):
    values = message.get_all(key, [])
    if len(values) > 1 or (required and len(values) != 1):
        _fail("invalid_wheel_metadata")
    return str(values[0]) if values else None


def _marker_environment(artifact, environment):
    version = environment["python_version"]
    os_name, sys_platform, system = {
        "macos": ("posix", "darwin", "Darwin"), "linux": ("posix", "linux", "Linux"),
        "windows": ("nt", "win32", "Windows"),
    }[artifact["os"]]
    machine = {"macos": {"aarch64": "arm64", "x86_64": "x86_64"},
               "linux": {"aarch64": "aarch64", "x86_64": "x86_64"},
               "windows": {"aarch64": "ARM64", "x86_64": "AMD64"}}[artifact["os"]][artifact["architecture"]]
    return {"implementation_name": "cpython", "implementation_version": version,
            "os_name": os_name, "platform_machine": machine, "platform_system": system,
            "platform_python_implementation": "CPython", "python_full_version": version,
            "python_version": ".".join(version.split(".")[:2]), "sys_platform": sys_platform,
            "platform_release": "", "platform_version": "", "extra": ""}


def _dependencies(message, artifact, environment, artifacts, closure=False):
    """Check Requires-Dist against the request's wheels.

    Default: the active requirements must equal ``artifact["requires"]`` exactly.
    ``closure``: the artifact declares no edges; every requirement active for the
    target (no extras requested, so ``extra`` markers evaluate against "") must be
    satisfied by a wheel of ``artifacts`` - a complete, install-with-no-deps set.
    """
    python = _one(message, "Requires-Python", required=False)
    if python is not None and not SpecifierSet(python).contains(environment["python_version"], prereleases=True):
        _fail("wheel_python_mismatch")
    declared = {}
    for item in artifact["requires"]:
        name = canonicalize_name(item["name"])
        if name in declared:
            _fail("wheel_dependency_mismatch")
        declared[name] = Version(item["version"])
    if closure and declared:
        _fail("wheel_dependency_mismatch")
    available = {canonicalize_name(item["name"]): Version(item["version"])
                 for item in artifacts if item["format"] == "wheel"}
    active = set()
    target = _marker_environment(artifact, environment)
    unsupported = {"extras", "dependency_groups", "platform_release", "platform_version"}
    if not closure:
        unsupported.add("extra")
    for text in message.get_all("Requires-Dist", []):
        requirement = Requirement(str(text))
        if requirement.url or (requirement.extras and not closure):
            _fail("unsupported_wheel_dependency")
        if requirement.marker is not None:
            # Strip quoted literals before identifying variables; never ask packaging
            # to fill an unknown target fact using this inspection host's facts.
            expression = re.sub(r"'[^']*'|\"[^\"]*\"", "", str(requirement.marker))
            variables = set(re.findall(r"[A-Za-z_]+", expression))
            if variables.intersection(unsupported):
                _fail("unsupported_wheel_marker")
            if not requirement.marker.evaluate(environment=target):
                continue
        if requirement.extras:
            _fail("unsupported_wheel_dependency")
        name = canonicalize_name(requirement.name)
        active.add(name)
        version = available.get(name) if closure else declared.get(name)
        if (version is None or available.get(name) != version
                or not requirement.specifier.contains(version, prereleases=True)):
            _fail("wheel_dependency_mismatch")
    if not closure and active != declared.keys():
        _fail("wheel_dependency_mismatch")


def _wheel(inventory, artifact, environment, artifacts, closure=False):
    if environment is None or environment.get("kind") != "python_wheels" or not environment.get("dependencies_complete"):
        _fail("artifact_metadata_missing")
    filename = unquote(urlsplit(artifact["source"]).path).rsplit("/", 1)[-1]
    name, version, _, filename_tags = parse_wheel_filename(filename)
    directories = set()
    for path in inventory.files:
        components = path.split("/")
        for index, component in enumerate(components):
            if component.endswith(".dist-info"):
                if index != 0 or len(components) < 2:
                    _fail("invalid_wheel_metadata")
                directories.add(component)
    if len(directories) != 1:
        _fail("invalid_wheel_metadata")
    directory = directories.pop()
    prefix = directory[:-10]
    if "-" not in prefix:
        _fail("invalid_wheel_metadata")
    dist_name, dist_version = prefix.rsplit("-", 1)
    required = [directory + "/" + leaf for leaf in ("METADATA", "WHEEL", "RECORD")]
    if any(path not in inventory.files for path in required):
        _fail("wheel_metadata_missing")
    metadata = _message(inventory.files[required[0]]["body"])
    if (canonicalize_name(_one(metadata, "Name")) != name or Version(_one(metadata, "Version")) != version
            or canonicalize_name(artifact["name"]) != name or Version(artifact["version"]) != version
            or canonicalize_name(dist_name) != name or Version(dist_version) != version):
        _fail("wheel_metadata_mismatch")
    wheel = _message(inventory.files[required[1]]["body"])
    if _one(wheel, "Wheel-Version") != "1.0" or _one(wheel, "Root-Is-Purelib") not in {"true", "false"}:
        _fail("unsupported_wheel_version")
    tags = set()
    for tag in wheel.get_all("Tag", []):
        text = str(tag)
        components = text.split("-")
        if len(components) != 3 or any(not c for c in components):
            _fail("wheel_tag_mismatch")
        combinations = 1
        for component in components:
            combinations *= component.count(".") + 1
        if combinations > 256:
            _fail("wheel_tag_expansion_limit")
        tags.update(parse_tag(text))
    if tags != filename_tags:
        _fail("wheel_tag_mismatch")
    _dependencies(metadata, artifact, environment, artifacts, closure)
    rows = csv.reader(io.StringIO(inventory.files[required[2]]["body"].decode("utf-8"), newline=""), strict=True)
    recorded = set()
    for row in rows:
        if len(row) != 3 or row[0] in recorded or row[0] not in inventory.files:
            _fail("wheel_record_mismatch")
        path, digest, size = row
        recorded.add(path)
        if path == required[2] and digest == size == "":
            continue
        measured = inventory.files[path]
        expected = base64.urlsafe_b64encode(bytes.fromhex(measured["checksum"][7:])).rstrip(b"=").decode("ascii")
        if digest != "sha256=" + expected or size != str(measured["size_bytes"]):
            _fail("wheel_record_mismatch")
    if recorded != inventory.files.keys():
        _fail("wheel_record_mismatch")


def inspect_file_artifact(artifact, path, *, model_layout, runtime_environment, artifacts, budget,
                          shared_libraries=False, wheel_closure=False):
    """Return measured, path-free facts or a sanitized PlanError; execute nothing.

    ``shared_libraries`` inspects a ``dependency`` archive that is extracted beside a
    runtime (e.g. CUDA runtime libraries): every member must be a regular file whose
    binary header matches the artifact's os/architecture. No entrypoint is required.
    ``wheel_closure`` checks a wheel's dependencies against ``artifacts`` as a complete
    closure instead of its declared ``requires`` edges (see ``_dependencies``).
    """
    if shared_libraries and (artifact["role"] != "dependency" or artifact["format"] != "archive"):
        _fail("unsupported_artifact_format")
    try:
        with open_regular(path, budget) as stream:
            checksum, size = hash_stream(stream)
            if checksum != artifact["checksum"]:
                _fail("artifact_checksum_mismatch")
            if size != artifact["download_bytes"]:
                _fail("artifact_download_size_mismatch")
            result = {"checksum": checksum, "size_bytes": size,
                      "checks": ["artifact_sha256_verified", "artifact_download_size_verified"]}
            stream.seek(0)
            if artifact["format"] == "file" and artifact["role"] == "model":
                if model_layout is None or not model_layout.get("complete"):
                    _fail("artifact_metadata_missing")
                files = model_layout["files"]
                if (model_layout["kind"] != "single_file" or len(files) != 1
                        or files[0]["checksum"] != checksum or files[0]["size_bytes"] != size
                        or artifact["installed_bytes"] != size):
                    _fail("model_member_mismatch")
                header = stream.read(24)
                if len(header) < 24 or header[:4] != b"GGUF":
                    _fail("invalid_gguf_header")
                if struct.unpack_from("<I", header, 4)[0] not in (2, 3):
                    _fail("unsupported_gguf_version")
                result["checks"].extend(["gguf_header_verified", "model_file_verified"])
                return result
            if artifact["format"] not in {"archive", "wheel"}:
                _fail("unsupported_artifact_format")
            inventory = _archive(stream, artifact, model_layout, runtime_environment, budget,
                                 libraries=shared_libraries)
            result["file_count"] = len(inventory.files)
            result["checks"].extend(["archive_inventory_safe", "artifact_installed_size_verified"])
            if inventory.links:
                result["internal_symlink_count"] = len(inventory.links)
                result["checks"].append("same_directory_file_symlinks_verified")
            if shared_libraries:
                if not inventory.files:
                    _fail("runtime_library_missing")
                for entry in inventory.files.values():
                    _binary_platform(entry["body"], entry["size_bytes"], artifact, entry["slices"])
                result["checks"].append("runtime_library_platform_headers_verified")
            elif artifact["format"] == "wheel":
                _wheel(inventory, artifact, runtime_environment, artifacts, wheel_closure)
                result["checks"].extend(["wheel_metadata_verified",
                                         "wheel_closure_verified" if wheel_closure else "wheel_dependencies_verified",
                                         "wheel_record_verified"])
            elif artifact["role"] == "model":
                result["checks"].extend(_model(inventory, model_layout))
            else:
                if runtime_environment is None or runtime_environment.get("kind") != "prebuilt_archive":
                    _fail("artifact_metadata_missing")
                entry = inventory.files.get(runtime_environment["entrypoint"])
                if entry is None:
                    _fail("runtime_entrypoint_missing")
                _binary_platform(entry["body"], entry["size_bytes"], artifact, entry["slices"])
                result["checks"].append("runtime_binary_platform_header_verified")
            return result
    except PlanError:
        raise
    except (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, EOFError, lzma.LZMAError, zlib.error,
            UnicodeError, csv.Error, struct.error, InvalidRequirement, InvalidSpecifier,
            InvalidVersion, InvalidWheelFilename, ValueError, NotImplementedError):
        raise PlanError("invalid_artifact_content") from None
