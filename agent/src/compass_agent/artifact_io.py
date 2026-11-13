"""Bounded, read-only local artifact IO; no extraction or executable loading."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat

from .planning_validation import MAX_INPUT_BYTES, PlanError, decode_json

CHUNK_BYTES = 1024 * 1024
MAX_READ_BYTES = 8 * CHUNK_BYTES
DEFAULT_INSPECTION_BYTES = 1024 ** 3


class ReadBudget:
    def __init__(self, limit_bytes=DEFAULT_INSPECTION_BYTES):
        if type(limit_bytes) is not int or not 0 < limit_bytes <= 2 ** 63 - 1:
            raise PlanError("invalid_inspection_budget")
        self.limit = limit_bytes
        self.consumed = 0

    @property
    def remaining(self):
        return self.limit - self.consumed

    def charge(self, size):
        if type(size) is not int or size < 0:
            raise PlanError("invalid_read_size")
        if size > self.remaining:
            raise PlanError("inspection_budget_exceeded")
        self.consumed += size


class _Reader:
    def __init__(self, handle, size, budget):
        self._handle = handle
        self.size = size
        self._budget = budget

    def read(self, size=-1):
        remaining_file = max(0, self.size - self.tell())
        if size is None or size < 0:
            size = remaining_file
        size = min(size, remaining_file)
        if size > MAX_READ_BYTES:
            raise PlanError("inspection_read_limit")
        if size > self._budget.remaining:
            raise PlanError("inspection_budget_exceeded")
        data = self._handle.read(size)
        self._budget.charge(len(data))
        return data

    def seek(self, offset, whence=os.SEEK_SET):
        return self._handle.seek(offset, whence)

    def tell(self):
        return self._handle.tell()

    def readable(self):
        return True

    def seekable(self):
        return True


def _identity(info, *, include_ctime=True):
    value = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    return value + (info.st_ctime_ns,) if include_ctime else value


@contextmanager
def open_regular(path, budget):
    path = Path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise PlanError("artifact_not_regular")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        # Windows path stat can expose creation time as ctime while fstat uses
        # change time. Compare ctime only within the same API, not across them.
        if (not stat.S_ISREG(opened.st_mode)
                or _identity(before, include_ctime=False) != _identity(opened, include_ctime=False)):
            raise PlanError("artifact_changed")
        yield _Reader(handle, opened.st_size, budget)
        if (_identity(opened) != _identity(os.fstat(handle.fileno()))
                or _identity(before) != _identity(path.lstat())):
            raise PlanError("artifact_changed")


def hash_stream(stream, *, budget=None, expected_size=None):
    digest = hashlib.sha256()
    total = 0
    while True:
        data = stream.read(CHUNK_BYTES)
        if not data:
            break
        if budget is not None:
            budget.charge(len(data))
        total += len(data)
        if expected_size is not None and total > expected_size:
            raise PlanError("artifact_size_mismatch")
        digest.update(data)
    if expected_size is not None and total != expected_size:
        raise PlanError("artifact_size_mismatch")
    return "sha256:" + digest.hexdigest(), total


def json_stream(stream, *, budget=None):
    data = bytearray()
    while len(data) <= MAX_INPUT_BYTES:
        chunk = stream.read(min(CHUNK_BYTES, MAX_INPUT_BYTES + 1 - len(data)))
        if not chunk:
            break
        if budget is not None:
            budget.charge(len(chunk))
        data.extend(chunk)
    return decode_json(bytes(data))
