"""Bounded read of one GGUF metadata string (the embedded chat template); never loads tensors.

GGUF v2/v3 header: magic "GGUF", u32 version, u64 tensor count, u64 key/value count,
then key/value pairs (u64-length UTF-8 key, u32 type, value). Arrays (e.g. the
tokenizer vocabulary) are skipped element by element within a fixed byte budget.
Reference: https://github.com/ggml-org/ggml/blob/master/docs/gguf.md
"""
import struct

# GGUF value type -> fixed byte width (None: variable, handled explicitly).
_WIDTH = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_STRING, _ARRAY = 8, 9
_MAX_KEYS = 65536
_MAX_STRING = 1024 * 1024
DEFAULT_BUDGET = 128 * 1024 * 1024


class _Reader:
    def __init__(self, stream, budget):
        self.stream = stream
        self.left = budget

    def take(self, size):
        if size > self.left:
            raise ValueError("gguf_metadata_budget")
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("gguf_truncated")
        self.left -= size
        return data

    def skip(self, size):
        while size:
            size -= len(self.take(min(size, 1 << 20)))

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.take(8))[0]

    def string(self, keep=True):
        size = self.u64()
        if not keep:
            self.skip(size)
            return None
        if size > _MAX_STRING:
            raise ValueError("gguf_string_too_long")
        return self.take(size).decode("utf-8")


def _skip_value(reader, kind):
    if kind in _WIDTH:
        reader.skip(_WIDTH[kind])
    elif kind == _STRING:
        reader.string(keep=False)
    elif kind == _ARRAY:
        inner, count = reader.u32(), reader.u64()
        if inner in _WIDTH:
            reader.skip(_WIDTH[inner] * count)
        elif inner == _STRING:
            for _ in range(count):
                reader.string(keep=False)
        else:
            raise ValueError("gguf_unsupported_array")
    else:
        raise ValueError("gguf_unknown_type")


def chat_template(path, budget=DEFAULT_BUDGET):
    """The model's ``tokenizer.chat_template`` string, or None when it has none.

    Raises ValueError for a malformed header or when the key/value section does not
    fit in ``budget`` bytes; OSError for I/O failures.
    """
    with open(path, "rb") as stream:
        reader = _Reader(stream, budget)
        if reader.take(4) != b"GGUF" or reader.u32() not in (2, 3):
            raise ValueError("gguf_header")
        reader.u64()
        count = reader.u64()
        if count > _MAX_KEYS:
            raise ValueError("gguf_key_count")
        for _ in range(count):
            key = reader.string()
            kind = reader.u32()
            if key == "tokenizer.chat_template":
                if kind != _STRING:
                    raise ValueError("gguf_chat_template_type")
                return reader.string()
            _skip_value(reader, kind)
    return None
