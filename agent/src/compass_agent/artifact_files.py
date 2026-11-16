"""Read-only inspection of pinned files, archives and wheels; never a loader."""

import base64
import bz2
import csv
import gzip
import hashlib
import io
import lzma
import re
import posixpath
import stat
import struct
import tarfile
import tempfile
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
from .plan_contracts.cuda_training_contract import PROFILE_BY_ARCHITECTURE, PROFILES, RUNTIME_PROJECTION

_CHUNK = 1024 * 1024
_BODY_LIMIT = 4 * _CHUNK
_ENTRY_LIMIT = 4096
# Default marker: the shared _ENTRY_LIMIT is read at call time, so every reader (inspection and
# runner extraction) enforces one limit; an explicit None stays an invalid value.
_DEFAULT_ENTRY_LIMIT = object()


def _entry_limit(value):
    """The validated archive entry limit for ``value`` (the shared default or an explicit int)."""
    value = _ENTRY_LIMIT if value is _DEFAULT_ENTRY_LIMIT else value
    if type(value) is not int or not 1 <= value <= 32768:
        _fail("invalid_archive_entry_limit")
    return value
_FAT = {b"\xca\xfe\xba\xbe": (">", False), b"\xbe\xba\xfe\xca": ("<", False),
        b"\xca\xfe\xba\xbf": (">", True), b"\xbf\xba\xfe\xca": ("<", True)}


def _fail(code):
    raise PlanError(code)


def _cuda_training_rules(artifact, code):
    """The fixed profile rules of this Linux artifact's architecture; never another profile's."""
    profile_id = PROFILE_BY_ARCHITECTURE.get(artifact.get("architecture"))
    if artifact.get("os") != "linux" or profile_id is None:
        _fail(code)
    return profile_id, PROFILES[profile_id]


def _check_cuda_training_python(artifact):
    """No configurable pruning: only the immutable product CUDA CPython archive of this architecture."""
    from .cuda_training_contract import _profile_runtime, python_architecture, python_version

    profile_id, rules = _cuda_training_rules(artifact, "invalid_cuda_training_python_projection")
    runtime = _profile_runtime(profile_id)
    expected = {"name": "cpython", "version": python_version(runtime["source"]), "role": "runtime",
                "format": "archive", **{key: runtime[key] for key in (
                    "source", "checksum", "download_bytes", "installed_bytes")}}
    if (python_architecture(runtime["source"]) != rules["architecture"]
            or any(artifact.get(key) != value for key, value in expected.items())):
        _fail("invalid_cuda_training_python_projection")


def _check_cuda_training_wheel(artifact):
    from .cuda_training_contract import _profile_runtime, wheel_identity

    profile_id, _ = _cuda_training_rules(artifact, "invalid_cuda_training_wheel_projection")
    runtime = _profile_runtime(profile_id)
    pinned = next((item for item in runtime["extra_artifacts"] if item["source"] == artifact.get("source")), None)
    if (pinned is None or any(artifact.get(key) != pinned[key] for key in (
            "source", "checksum", "download_bytes", "installed_bytes"))
            or artifact.get("format") != "wheel" or artifact.get("role") != "dependency"):
        _fail("invalid_cuda_training_wheel_projection")
    name, version, _ = wheel_identity(pinned["source"])
    if (artifact.get("name"), artifact.get("version")) != (name, version):
        _fail("invalid_cuda_training_wheel_projection")


def _cuda_training_wheel_excluded_member(artifact, name):
    _, rules = _cuda_training_rules(artifact, "invalid_cuda_training_wheel_projection")
    if name not in rules["excluded_wheel_paths"]:
        return False
    identity = (artifact.get("name"), artifact.get("version"))
    return any(name.startswith(prefix) and identity == owner
               for prefix, owner in rules["excluded_wheel_owners"].items())


def _cuda_training_python_excluded_member(artifact, name):
    _, rules = _cuda_training_rules(artifact, "invalid_cuda_training_python_projection")
    return name in rules["excluded_paths"] or any(
        name == root or name.startswith(root + "/") for root in rules["excluded_roots"])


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


def _cuda_training_terminfo_member(name):
    return name == "python/share/terminfo" or name.startswith("python/share/terminfo/")


def _cuda_training_terminfo_link(name, target):
    if (not isinstance(target, str) or not target or len(target) > 1024
            or target.startswith("/") or "\\" in target):
        _fail("unsupported_archive_entry")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
    if not resolved.startswith("python/share/terminfo/"):
        _fail("unsupported_archive_entry")
    return _safe_name(resolved, False)


class _Inventory:
    def __init__(self, entry_limit=_DEFAULT_ENTRY_LIMIT):
        self.entry_limit = _entry_limit(entry_limit)
        self.explicit = set()
        self.nodes = {}
        self.files = {}
        self.links = {}
        self.total = 0
        self.discarded_terminfo = set()
        self.discarded_terminfo_nodes = {}
        self.discarded_terminfo_links = {}

    def add(self, name, directory, size):
        name = _safe_name(name, directory)
        if len(self.explicit) + len(self.discarded_terminfo) >= self.entry_limit:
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
            discarded = self.discarded_terminfo_nodes.get(path)
            if discarded is not None and discarded != is_dir:
                _fail("archive_path_collision")
        if not directory:
            if size < 0:
                _fail("invalid_archive_size")
            self.total += size
        return name

    def add_discarded_terminfo(self, name, directory, size):
        """Count fixed, never-materialized Linux terminfo data with case-sensitive names."""
        name = _safe_name(name, directory)
        if not _cuda_training_terminfo_member(name):
            _fail("unsupported_archive_entry")
        if len(self.explicit) + len(self.discarded_terminfo) >= self.entry_limit:
            _fail("archive_entry_limit")
        if name in self.discarded_terminfo:
            _fail("duplicate_archive_path")
        self.discarded_terminfo.add(name)
        parts = name.split("/")
        for index in range(1, len(parts) + 1):
            path = "/".join(parts[:index])
            is_dir = index < len(parts) or directory
            old = self.discarded_terminfo_nodes.get(path)
            if old is not None and old != is_dir:
                _fail("archive_path_collision")
            retained = self.nodes.get(path.casefold())
            if retained is not None and retained != (path, is_dir):
                _fail("archive_path_collision")
            self.discarded_terminfo_nodes[path] = is_dir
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

def _linux_wheel_tags(tags, environment):
    """Check target tags without consulting the inspection host."""
    major, minor = map(int, environment["python_version"].split(".")[:2])
    interpreter = f"cp{major}{minor}"
    target = environment["platform_tag"]
    match = re.fullmatch(r"manylinux_2_(\d+)_(x86_64|aarch64)", target)
    if match is None or int(match[1]) > 28:
        _fail("wheel_platform_mismatch")
    floor, machine = int(match[1]), match[2]
    # PEP 600 legacy aliases: x86_64 manylinux1/2010/2014 = glibc 2.5/2.12/2.17; aarch64 only 2014.
    legacy = ({"manylinux1_x86_64": 5, "manylinux2010_x86_64": 12, "manylinux2014_x86_64": 17}
              if machine == "x86_64" else {"manylinux2014_aarch64": 17})
    for tag in tags:
        python_ok = tag.interpreter in {interpreter, f"py{major}", f"py{major}{minor}"}
        if tag.abi == "abi3":
            abi_match = re.fullmatch(r"cp3(\d+)", tag.interpreter)
            python_ok = major == 3 and abi_match is not None and int(abi_match[1]) <= minor
        elif tag.abi not in {"none", interpreter}:
            continue
        if not python_ok:
            continue
        platform = tag.platform
        manylinux = re.fullmatch(r"manylinux_2_(\d+)_" + machine, platform)
        if (platform == "any" and tag.abi == "none"
                or platform == "linux_" + machine
                or manylinux is not None and min(legacy.values()) <= int(manylinux[1]) <= floor
                or platform in legacy and floor >= legacy[platform]):
            return
    _fail("wheel_platform_mismatch")


def _elf_metadata(stream, size, artifact, budget, *, cuda_training_wheel_member=None,
                  cuda_training_cwd_member=None):
    """Read ELF dynamic metadata, never invoking a loader or platform tools."""
    def read_at(offset, length):
        if offset < 0 or length < 0 or length > 64 * _CHUNK or offset + length > size:
            _fail("invalid_binary_header")
        position = stream.tell()
        # ZipExtFile seeks decompress the intervening bytes, including on rewind.
        if budget is not None:
            budget.charge(max(0, offset - position) if offset >= position else offset)
        stream.seek(offset)
        data = bytearray()
        while len(data) < length:
            block = _read_content(stream, min(_CHUNK, length - len(data)))
            if not block:
                _fail("invalid_binary_header")
            if budget is not None:
                budget.charge(len(block))
            data.extend(block)
        return bytes(data)

    header = read_at(0, min(size, 64))
    if header[:4] != b"\x7fELF":
        _fail("unsupported_binary_format")
    _binary_platform(header, size, artifact)
    if header[5] != 1:
        _fail("unsupported_binary_platform")
    offset = struct.unpack_from("<Q", header, 32)[0]
    width, count = struct.unpack_from("<HH", header, 54)
    if width != 56 or not 1 <= count <= 4096:
        _fail("invalid_binary_header")
    programs = read_at(offset, width * count)
    loads, dynamic = [], None
    for index in range(count):
        kind, _, start, address, _, length, memory, _ = struct.unpack_from("<IIQQQQQQ", programs, index * width)
        if start + length > size or length > memory:
            _fail("invalid_binary_header")
        if kind == 1:
            loads.append((address, start, length))
        elif kind == 2:
            if dynamic is not None:
                _fail("invalid_binary_header")
            dynamic = (start, length)
        elif kind == 3:
            loader = read_at(start, length)
            if loader != _cuda_training_rules(artifact, "unsupported_native_dependency")[1][
                    "interpreter"].encode("ascii") + b"\0":
                _fail("unsupported_native_dependency")
    if dynamic is None:
        return {"needed": [], "soname": None, "rpath": [], "runpath": []}
    data = read_at(*dynamic)
    if len(data) % 16:
        _fail("invalid_binary_header")
    values = {}
    for position in range(0, len(data), 16):
        tag, value = struct.unpack_from("<qQ", data, position)
        if tag == 0:
            break
        values.setdefault(tag, []).append(value)
    else:
        _fail("invalid_binary_header")
    if any(len(values.get(tag, [])) != 1 for tag in (5, 10)):
        _fail("invalid_binary_header")
    address, length = values[5][0], values[10][0]
    mappings = [start + address - base for base, start, count in loads
                if base <= address and address + length <= base + count]
    if len(mappings) != 1:
        _fail("invalid_binary_header")
    strings = read_at(mappings[0], length)
    for value in re.findall(rb"(?:^|(?<=\0))GLIBC_(\d+)\.(\d+)(?:\.(\d+))?(?=\0)", strings):
        version = tuple(int(part or b"0") for part in value)
        if version > (2, 28, 0):
            _fail("native_glibc_mismatch")
    for name, floor in ((b"GLIBCXX", (3, 4, 25)), (b"CXXABI", (1, 3, 11))):
        pattern = rb"(?:^|(?<=\0))" + name + rb"_(\d+)\.(\d+)(?:\.(\d+))?(?=\0)"
        if any(tuple(int(part or b"0") for part in value) > floor
               for value in re.findall(pattern, strings)):
            _fail("native_cxxabi_mismatch")

    def text(index):
        end = strings.find(b"\0", index)
        if index >= len(strings) or end < 0:
            _fail("invalid_binary_header")
        return strings[index:end].decode("utf-8")

    result = {"needed": [], "soname": None, "rpath": [], "runpath": []}
    for tag, key in ((1, "needed"), (14, "soname"), (15, "rpath"), (29, "runpath")):
        entries = values.get(tag, [])
        if tag != 1 and len(entries) > 1:
            _fail("invalid_binary_header")
        for value in entries:
            item = text(value)
            if tag in (1, 14):
                bare = re.fullmatch(r"[A-Za-z0-9_.+-]+", item) and item not in {".", ".."}
                origin_relative = tag == 1 and re.fullmatch(r"\$ORIGIN(?:/[A-Za-z0-9_.+-]+)+", item)
                if not bare and not origin_relative:
                    _fail("unsupported_native_dependency")
                if tag == 14:
                    result[key] = item
                else:
                    result[key].append(item)
            else:
                rules = _cuda_training_rules(artifact, "unsafe_native_library_path")[1] if (
                    cuda_training_wheel_member or cuda_training_cwd_member) else {}
                rule = rules.get("wheel_runpath_rewrites", {}).get(cuda_training_wheel_member)
                if rule is not None:
                    if tag != rule["tag"] or item != rule["original"]:
                        _fail("unsafe_native_library_path")
                    item = rule["replacement"]
                    result.setdefault("projection_rewrites", []).append(dict(rule))
                cwd_rule = rules.get("unchanged_wheel_cwd_normalizations", {}).get(cuda_training_cwd_member)
                if cwd_rule is not None:
                    if tag != cwd_rule["tag"] or item != cwd_rule["original"]:
                        _fail("unsafe_native_library_path")
                    item = cwd_rule["normalized"]
                    result.setdefault("cwd_normalizations", []).append(dict(cwd_rule))
                for path in item.split(":"):
                    path = path.replace("${ORIGIN}", "$ORIGIN")
                    if not re.fullmatch(r"\$ORIGIN(?:/[A-Za-z0-9_.+-]+)*", path):
                        _fail("unsafe_native_library_path")
                    result[key].append(path)
    return result


def verify_linux_native_closure(facts, python_version, architecture):
    """Resolve selected CUDA13 ELF dependencies from inspected paths or a fixed OS ABI.

    Call once over the runtime and every wheel inspection, before installation.
    All ELF metadata is inspected. Only unselected, exact bitsandbytes CUDA
    variant filenames are excluded from resolution; the launcher fixes CUDA130.
    libgomp is deliberately absent: Torch must supply its bundled copy.
    Wheel paths are mapped into the private CPython site-packages directory;
    origin-relative lookups may leave that directory, never the runtime root.
    """
    if (not isinstance(python_version, str)
            or re.fullmatch(r"3\.(0|[1-9][0-9]?)\.(0|[1-9][0-9]{0,2})", python_version) is None):
        _fail("invalid_python_runtime")
    interpreter = _cuda_training_rules({"os": "linux", "architecture": architecture},
                                       "unsupported_binary_platform")[1]["interpreter"]
    major, minor = python_version.split(".")[:2]
    site = f"runtime/python/lib/python{major}.{minor}/site-packages"

    def canonical_path(path):
        if not isinstance(path, str):
            _fail("unsafe_native_library_path")
        if path.startswith("wheel/"):
            return site + "/" + _safe_name(path[len("wheel/"):], False)
        if path.startswith("runtime/"):
            return "runtime/" + _safe_name(path[len("runtime/"):], False)
        _fail("unsafe_native_library_path")

    def origin_path(origin, path):
        if (not isinstance(path, str)
                or re.fullmatch(r"\$ORIGIN(?:/[A-Za-z0-9_.+-]+)*", path) is None):
            _fail("unsafe_native_library_path")
        resolved = posixpath.normpath(origin + path[len("$ORIGIN"):])
        if not resolved.startswith("runtime/"):
            _fail("unsafe_native_library_path")
        return resolved

    libraries = {}
    entries = []
    search = {site + "/torch/lib"}
    for fact in facts:
        for entry in fact.get("native_libraries", []):
            source_path = entry["path"]
            path = canonical_path(source_path)
            if path in libraries:
                _fail("native_library_collision")
            libraries[path] = entry
            entries.append((entry, path))
            if path.startswith(site + "/nvidia/") and posixpath.basename(posixpath.dirname(path)) == "lib":
                search.add(posixpath.dirname(path))
            if source_path.startswith("runtime/") and re.search(r"/lib/[^/]+$", path):
                search.add(posixpath.dirname(path))
    system = {"libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1",
              "libutil.so.1", "libresolv.so.2", posixpath.basename(interpreter),
              "libz.so.1",
              "libstdc++.so.6", "libgcc_s.so.1", "libcuda.so.1"}
    excluded_variants = False
    for entry, path in entries:
        origin = posixpath.dirname(path)
        paths = [origin_path(origin, value) for value in entry["rpath"] + entry["runpath"]]
        needed_paths = {}
        for needed in entry["needed"]:
            if needed.startswith("$ORIGIN/"):
                needed_paths[needed] = origin_path(origin, needed)
        variant = re.fullmatch(re.escape(site) + r"/bitsandbytes/libbitsandbytes_cuda(\d{3})\.so", path)
        if variant is not None and variant[1] != "130":
            excluded_variants = True
            continue
        for needed in entry["needed"]:
            name = posixpath.basename(needed)
            if name.startswith("libpython") and not name.startswith(
                    "libpython" + ".".join(python_version.split(".")[:2]) + "."):
                _fail("native_dependency_missing")
            if needed in needed_paths:
                if needed_paths[needed] not in libraries:
                    _fail("native_dependency_missing")
                continue
            if needed in system:
                continue
            if not any(posixpath.join(directory, needed) in libraries for directory in [*paths, *search]):
                _fail("native_dependency_missing")
    checks = ["linux_native_dependency_closure_verified"]
    if excluded_variants:
        checks.append("bitsandbytes_unused_cuda_variants_excluded")
    return checks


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


def _archive(stream, artifact, layout, environment, budget, libraries=False, linux_native=False,
             archive_entry_limit=_DEFAULT_ENTRY_LIMIT, cuda_training_python=False, cuda_training_wheels=False):
    inventory = _Inventory(archive_entry_limit)
    roles = {item["path"]: item["role"] for item in (layout or {}).get("files", [])}
    entrypoint = (environment or {}).get("entrypoint")

    retained_metadata = 0

    def visit(name, size, handle, member_budget):
        nonlocal retained_metadata
        if ((cuda_training_python and _cuda_training_python_excluded_member(artifact, name))
                or (cuda_training_wheels and _cuda_training_wheel_excluded_member(artifact, name))):
            entry = _measure_member(handle, size, member_budget)
            entry["projected_out"] = True
            inventory.files[name] = entry
            return
        capture = (artifact["format"] == "wheel" and name.endswith(("/METADATA", "/WHEEL", "/RECORD")))
        capture = capture or roles.get(name) in {"configuration", "tokenizer_configuration", "weights_index"}
        if capture:
            retained_metadata += size
            if retained_metadata > 16 * _CHUNK:
                _fail("archive_metadata_limit")
        if linux_native:
            # Neither tar streams nor ZipExtFile seeks provide bounded native
            # random access. Spool in chunks to a private unlinked file first.
            with tempfile.TemporaryFile() as copied:
                count = 0
                while block := _read_content(handle, _CHUNK):
                    count += len(block)
                    if count > size:
                        _fail("archive_member_size_mismatch")
                    if member_budget is not None:
                        member_budget.charge(len(block))
                    copied.write(block)
                copied.seek(0)
                entry = _measure_member(copied, size, None, capture=capture, binary=True)
                if entry["body"].startswith(b"\x7fELF") or re.search(r"\.so(?:\.[A-Za-z0-9_.+-]+)?$", name):
                    entry["native"] = _elf_metadata(copied, size, artifact, None,
                        cuda_training_wheel_member=name if cuda_training_wheels else None,
                        cuda_training_cwd_member=name if cuda_training_wheels else None)
                inventory.files[name] = entry
        else:
            entry = _measure_member(handle, size, member_budget, capture=capture,
                                    binary=libraries or name == entrypoint)
            inventory.files[name] = entry
        if linux_native:
            magic = inventory.files[name]["body"][:4]
            if magic[:2] == b"MZ" or magic in _FAT or magic in {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf"}:
                _fail("binary_platform_mismatch")
        if linux_native and not capture and name != entrypoint and not libraries:
            inventory.files[name]["body"] = b""

    magic = stream.read(6)
    stream.seek(0)
    if magic[:2] == b"PK":
        with zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) > inventory.entry_limit:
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
                    if cuda_training_python and _cuda_training_terminfo_member(member.name):
                        if member.size:
                            _fail("unsupported_archive_entry")
                        name = inventory.add_discarded_terminfo(member.name, False, 0)
                        inventory.discarded_terminfo_links[name] = _cuda_training_terminfo_link(name, member.linkname)
                        continue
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
                add = (inventory.add_discarded_terminfo
                       if cuda_training_python and _cuda_training_terminfo_member(member.name) else inventory.add)
                name = add(member.name, member.isdir(), member.size)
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


def _wheel(inventory, artifact, environment, artifacts, closure=False, cuda_training=False):
    if environment is None or environment.get("kind") != "python_wheels" or not environment.get("dependencies_complete"):
        _fail("artifact_metadata_missing")
    filename = unquote(urlsplit(artifact["source"]).path).rsplit("/", 1)[-1]
    name, version, _, filename_tags = parse_wheel_filename(filename)
    directories = set()
    for path in inventory.files:
        components = path.split("/")
        # Vendored nested .dist-info trees are ordinary RECORD-hashed payload.
        # Only a root directory identifies the distribution being installed.
        if components[0].endswith(".dist-info"):
            if len(components) < 2:
                _fail("invalid_wheel_metadata")
            directories.add(components[0])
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
        # Only an exact pinned CUDA-profile wheel may carry its declared non-standard WHEEL tags;
        # installers select by filename tags, so those are the ones checked against the target.
        exception = (_cuda_training_rules(artifact, "wheel_tag_mismatch")[1].get("wheel_tag_exceptions", {})
                     .get(filename) if cuda_training else None)
        if (exception is None or artifact["checksum"] != exception["checksum"]
                or tags != {tag for text in exception["declared_tags"] for tag in parse_tag(text)}):
            _fail("wheel_tag_mismatch")
        tags = filename_tags
    if artifact["os"] == "linux" and artifact["architecture"] in PROFILE_BY_ARCHITECTURE:
        _linux_wheel_tags(tags, environment)
        if (any("native" in entry for entry in inventory.files.values())
                and not any(tag.platform != "any" for tag in tags)):
            _fail("wheel_platform_mismatch")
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
                          shared_libraries=False, wheel_closure=False, linux_native=False,
                          archive_entry_limit=_DEFAULT_ENTRY_LIMIT, cuda_training_python=False,
                          cuda_training_wheels=False):
    """Return measured, path-free facts or a sanitized PlanError; execute nothing.

    ``shared_libraries`` inspects a ``dependency`` archive that is extracted beside a
    runtime (e.g. CUDA runtime libraries): every member must be a regular file whose
    binary header matches the artifact's os/architecture. No entrypoint is required.
    ``wheel_closure`` checks a wheel's dependencies against ``artifacts`` as a complete
    closure instead of its declared ``requires`` edges (see ``_dependencies``).
    ``linux_native`` also inspects every runtime ELF and returns archive-relative
    native metadata; Linux x86_64/aarch64 wheels enable it automatically. The caller must
    pass the runtime and complete wheel facts to ``verify_linux_native_closure``
    before installation. This is metadata validation, never dynamic loading.
    ``archive_entry_limit`` defaults to 4096; callers validating a pinned product
    profile can explicitly raise it, never beyond the hard ceiling of 32768.
    ``cuda_training_python`` applies the fixed GUI/unused-PE-data projection only
    to the exact pinned CUDA CPython archive. All original entries and payload
    bytes are validated; excluded members never enter the runtime ELF closure.
    ``cuda_training_wheels`` admits only this profile's exact pinned wheels.
    Unused fixed native variants are measured but excluded; two declared RUNPATH
    slots are represented as rewritten values. The unchanged cuSPARSELt slot has
    a metadata-only view bound to the mandatory private empty 0500 process cwd.
    Installed files and cwd must be verified before any framework import.
    """
    archive_entry_limit = _entry_limit(archive_entry_limit)
    if shared_libraries and (artifact["role"] != "dependency" or artifact["format"] != "archive"):
        _fail("unsupported_artifact_format")
    linux_native = linux_native or (
        artifact["format"] == "wheel" and artifact["os"] == "linux"
        and artifact["architecture"] in PROFILE_BY_ARCHITECTURE)
    if linux_native and (artifact["os"] != "linux" or artifact["architecture"] not in PROFILE_BY_ARCHITECTURE):
        _fail("unsupported_binary_platform")
    if cuda_training_python:
        _check_cuda_training_python(artifact)
        if not linux_native:
            _fail("invalid_cuda_training_python_projection")
    if cuda_training_wheels:
        _check_cuda_training_wheel(artifact)
        if not linux_native:
            _fail("invalid_cuda_training_wheel_projection")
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
                                 libraries=shared_libraries, linux_native=linux_native,
                                 archive_entry_limit=archive_entry_limit, cuda_training_python=cuda_training_python,
                                 cuda_training_wheels=cuda_training_wheels)
            result["file_count"] = len(inventory.files)
            result["checks"].extend(["archive_inventory_safe", "artifact_installed_size_verified"])
            if cuda_training_python or cuda_training_wheels:
                excluded = [entry for entry in inventory.files.values() if entry.get("projected_out")]
                result["runtime_projection"] = {
                    "id": RUNTIME_PROJECTION, "excluded_file_count": len(excluded),
                    "excluded_payload_bytes": sum(entry["size_bytes"] for entry in excluded),
                    "excluded_symlink_count": len(inventory.discarded_terminfo_links),
                    "discarded_terminfo_entry_count": len(inventory.discarded_terminfo),
                }
                result["runtime_projection"]["runpath_rewrite_count"] = sum(
                    len(entry.get("native", {}).get("projection_rewrites", []))
                    for entry in inventory.files.values())
                result["runtime_projection"]["unchanged_cwd_normalization_count"] = sum(
                    len(entry.get("native", {}).get("cwd_normalizations", []))
                    for entry in inventory.files.values())
                result["checks"].append("cuda_training_python_fixed_projection_verified"
                                        if cuda_training_python else "cuda_training_wheel_projection_verified")
            if linux_native:
                namespace = "wheel" if artifact["format"] == "wheel" else "runtime"
                result["native_libraries"] = [
                    dict(entry["native"], path=namespace + "/" + name)
                    for name, entry in inventory.files.items() if "native" in entry]
                for name, target in inventory.links.items():
                    while target in inventory.links:
                        target = inventory.links[target]
                    if "native" in inventory.files[target]:
                        result["native_libraries"].append(
                            dict(inventory.files[target]["native"], path=namespace + "/" + name))
                result["checks"].append("linux_native_metadata_verified")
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
                _wheel(inventory, artifact, runtime_environment, artifacts, wheel_closure,
                       cuda_training=cuda_training_wheels)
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
