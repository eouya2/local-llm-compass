"""Bounded reads of GGUF metadata (chat template, tokenizer identity); never loads tensors.

GGUF v2/v3 header: magic "GGUF", u32 version, u64 tensor count, u64 key/value count,
then key/value pairs (u64-length UTF-8 key, u32 type, value). Arrays (e.g. the
tokenizer vocabulary) are skipped element by element within a fixed byte budget.
Reference: https://github.com/ggml-org/ggml/blob/master/docs/gguf.md
"""
import hashlib
import struct

# GGUF value type -> fixed byte width (None: variable, handled explicitly).
_WIDTH = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_STRING, _ARRAY = 8, 9
_MAX_KEYS = 65536
_MAX_STRING = 1024 * 1024
DEFAULT_BUDGET = 128 * 1024 * 1024
# The keys that define how text maps to token ids (BPE/SentencePiece kind, vocabulary, merge rules).
TOKENIZER_KEYS = ("tokenizer.ggml.model", "tokenizer.ggml.tokens", "tokenizer.ggml.merges")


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

    def raw_string(self):
        size = self.u64()
        if size > _MAX_STRING:
            raise ValueError("gguf_string_too_long")
        return self.take(size)

    def string(self, keep=True):
        if not keep:
            self.skip(self.u64())
            return None
        return self.raw_string().decode("utf-8")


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


def _pairs(stream, budget):
    """Yield (key, type, reader) per metadata pair; the consumer reads the value or leaves it to be skipped."""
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
        before = reader.left
        yield key, kind, reader
        if reader.left == before:
            _skip_value(reader, kind)


def chat_template(path, budget=DEFAULT_BUDGET):
    """The model's ``tokenizer.chat_template`` string, or None when it has none.

    Raises ValueError for a malformed header or when the key/value section does not
    fit in ``budget`` bytes; OSError for I/O failures.
    """
    with open(path, "rb") as stream:
        for key, kind, reader in _pairs(stream, budget):
            if key == "tokenizer.chat_template":
                if kind != _STRING:
                    raise ValueError("gguf_chat_template_type")
                return reader.string()
    return None


def tokenizer_identity(path, budget=DEFAULT_BUDGET):
    """``{"model", "tokens", "merges", "digest"}`` of the GGUF's tokenizer, never loading tensors.

    ``digest`` is the sha256 over ``tokenizer.ggml.model`` and every vocabulary and
    merge string in order (each key name, element count and length-prefixed bytes), so
    two GGUFs with equal digests map text to the same token ids; ``merges`` is None for
    a tokenizer without merge rules. Raises ValueError for malformed metadata, a
    missing model/vocabulary, or a section beyond ``budget`` bytes; OSError for I/O.
    """
    digest = hashlib.sha256()
    found = {}
    with open(path, "rb") as stream:
        for key, kind, reader in _pairs(stream, budget):
            if key not in TOKENIZER_KEYS:
                continue
            if key in found:
                raise ValueError("gguf_duplicate_key")
            if key == "tokenizer.ggml.model":
                if kind != _STRING:
                    raise ValueError("gguf_tokenizer_type")
                found[key] = reader.raw_string()
                continue
            if kind != _ARRAY or reader.u32() != _STRING:
                raise ValueError("gguf_tokenizer_type")
            count = reader.u64()
            part = hashlib.sha256()
            for _ in range(count):
                value = reader.raw_string()
                part.update(struct.pack("<Q", len(value)) + value)
            found[key] = (count, part.digest())
    if "tokenizer.ggml.model" not in found or "tokenizer.ggml.tokens" not in found:
        raise ValueError("gguf_tokenizer_missing")
    for key in TOKENIZER_KEYS:
        value = found.get(key)
        digest.update(struct.pack("<Q", len(key)) + key.encode())
        if value is None:
            digest.update(b"\x00")
        elif isinstance(value, bytes):
            digest.update(b"\x01" + struct.pack("<Q", len(value)) + value)
        else:
            digest.update(b"\x02" + struct.pack("<Q", value[0]) + value[1])
    merges = found.get("tokenizer.ggml.merges")
    return {"model": found["tokenizer.ggml.model"].decode("utf-8"), "tokens": found["tokenizer.ggml.tokens"][0],
            "merges": None if merges is None else merges[0], "digest": "sha256:" + digest.hexdigest()}
