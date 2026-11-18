"""Offline Hugging Face for discovery tests: recorded API responses + synthetic file bytes.

`fixtures/hf/recorded-api.json` holds real huggingface.co API responses (list_models and
model_info?blobs=true, trimmed to the fields huggingface_hub's ModelInfo reads), recorded on
2026-11-15. File contents (GGUF headers, safetensors headers, small MLX files) are synthetic: tests
build them with the writers below and serve them at the real resolve URLs with Range support.
"""
from contextlib import contextmanager
import copy
import hashlib
import json
import math
from pathlib import Path
import struct
from types import SimpleNamespace

import httpx2
from huggingface_hub import close_session
from huggingface_hub.utils import _http as hf_http

import model_discovery

RECORDED = json.loads((Path(__file__).parent / "fixtures/hf/recorded-api.json").read_text(encoding="utf-8"))
POLICY = model_discovery.load_policy(model_discovery.POLICY_DEFAULT)


def info(repo, revision=None):
    """A recorded model_info JSON body (deep copy) by repo id."""
    path = f"/api/models/{repo}" + (f"/revision/{revision}" if revision else "")
    return copy.deepcopy(next(item["json"] for item in RECORDED if item["path"] == path))


def listing(author, model_format):
    return copy.deepcopy(next(item["json"] for item in RECORDED if item["path"] == "/api/models"
                              and ["author", author] in item["query"] and ["filter", model_format] in item["query"]))


def sibling(body, path):
    return next(item for item in body["siblings"] if item["rfilename"] == path)


def policy(**changes):
    """The committed policy with selected top-level fields replaced (e.g. fewer publishers)."""
    return POLICY.model_copy(update=changes)


# ---------------------------------------------------------------- GGUF writer

def gguf_string(value):
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def gguf_kv(key, value):
    if isinstance(value, bool):
        body = struct.pack("<I?", 7, value)
    elif isinstance(value, int):
        body = struct.pack("<II", 4, value)
    elif isinstance(value, float):
        body = struct.pack("<If", 6, value)
    elif isinstance(value, str):
        body = struct.pack("<I", 8) + gguf_string(value)
    elif isinstance(value, list) and value and isinstance(value[0], str):
        body = struct.pack("<IIQ", 9, 8, len(value)) + b"".join(gguf_string(item) for item in value)
    elif isinstance(value, list):
        body = struct.pack("<IIQ", 9, 5, len(value)) + struct.pack(f"<{len(value)}i", *value)
    else:
        raise TypeError(key)
    return gguf_string(key) + body


def gguf(architecture="qwen3", parameters=8190735360, layers=36, heads=32, kv_heads=8, key_length=128,
         context=40960, template=True, vocabulary=200, extra=None, version=3):
    """A GGUF header (no tensor data): metadata like llama.cpp's converter writes, a string vocabulary
    and float scores (skipped arrays), the chat template, and tensor infos adding up to `parameters`."""
    metadata = {"general.architecture": architecture, "general.name": "Synthetic",
                f"{architecture}.block_count": layers, f"{architecture}.context_length": context,
                f"{architecture}.embedding_length": heads * (key_length or 128),
                f"{architecture}.attention.head_count": heads,
                f"{architecture}.attention.head_count_kv": kv_heads, f"{architecture}.attention.key_length": key_length,
                "tokenizer.ggml.model": "gpt2", "tokenizer.ggml.tokens": [f"tok{i}" for i in range(vocabulary)],
                "tokenizer.ggml.token_type": [1] * vocabulary}
    if template:
        metadata["tokenizer.chat_template"] = "{% for message in messages %}{{ message.content }}{% endfor %}"
    metadata |= extra or {}
    metadata = {key: value for key, value in metadata.items() if value is not None}
    side = 1024
    tensors = [("token_embd.weight", (side, parameters // side)), ("output_norm.weight", (parameters % side or side,))]
    if parameters % side == 0:
        tensors = tensors[:1]
    infos = b"".join(gguf_string(name) + struct.pack("<I", len(dims)) + struct.pack(f"<{len(dims)}Q", *dims)
                     + struct.pack("<IQ", 0, 0) for name, dims in tensors)
    assert sum(math.prod(dims) for _, dims in tensors) == parameters
    return (b"GGUF" + struct.pack("<IQQ", version, len(tensors), len(metadata))
            + b"".join(gguf_kv(key, value) for key, value in metadata.items()) + infos)


# ---------------------------------------------------------------- MLX writers

def safetensors(tensors):
    """A safetensors header (no data) for {name: (dtype, shape)}."""
    header = {name: {"dtype": dtype, "shape": list(shape), "data_offsets": [0, 0]}
              for name, (dtype, shape) in tensors.items()} | {"__metadata__": {"format": "mlx"}}
    raw = json.dumps(header).encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def mlx_snapshot(body, *, model_type="qwen3", bits=4, layers=36, kv_heads=8, head_dim=128, hidden=4096,
                 experts=0, template=True, weights=8_000_000_000):
    """(files, parameters) for a recorded MLX repo: synthetic config/tokenizer JSON bodies padded to the
    recorded sibling sizes, and safetensors headers of packed `bits` weights (+ scales/biases) whose
    unpacked element count is `parameters` (≈ weights)."""
    config = {"model_type": model_type, "num_hidden_layers": layers, "num_attention_heads": hidden // head_dim,
              "num_key_value_heads": kv_heads, "head_dim": head_dim, "hidden_size": hidden,
              "max_position_embeddings": 40960, "quantization": {"group_size": 64, "bits": bits}}
    if experts:
        config["num_experts"] = experts
    tokenizer = {"chat_template": "{{ messages }}"} if template else {}
    files, parameters = {}, 0
    safetensor_files = [s["rfilename"] for s in body["siblings"] if s["rfilename"].endswith(".safetensors")]
    for item in body["siblings"]:
        path = item["rfilename"]
        if path.endswith(".safetensors"):
            index = safetensor_files.index(path)
            packed = weights * bits // 32 // len(safetensor_files)
            files[path] = safetensors({f"model.layers.{index}.mlp.weight": ("U32", (packed,)),
                                       f"model.layers.{index}.mlp.scales": ("BF16", (packed // 8,)),
                                       f"model.layers.{index}.mlp.biases": ("BF16", (packed // 8,)),
                                       f"model.layers.{index}.norm.weight": ("BF16", (hidden,))})
            parameters += packed * 32 // bits + hidden
        elif item.get("lfs") is None:
            content = {"config.json": config, "tokenizer_config.json": tokenizer}.get(path, {"file": path})
            raw = json.dumps(content).encode("utf-8")
            if len(raw) > item["size"]:
                raise ValueError(f"{path}: synthetic content larger than the recorded size")
            files[path] = raw + b" " * (item["size"] - len(raw))
    return files, parameters


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------- transport

class FakeHub:
    """Serves recorded API bodies and synthetic files; `api`, `lists` and `files` can be edited per test."""

    def __init__(self):
        self.api = {item["path"]: copy.deepcopy(item["json"]) for item in RECORDED if item["path"] != "/api/models"}
        self.lists = {}
        for item in RECORDED:
            if item["path"] == "/api/models":
                query = dict(item["query"])
                self.lists[(query["author"], query["filter"])] = copy.deepcopy(item["json"])
        self.files = {}  # (repo, path) -> bytes, served at /<repo>/resolve/<sha>/<path>
        self.fail = None  # callable(request) -> httpx2.Response | None, checked first
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        if self.fail is not None:
            failed = self.fail(request)
            if failed is not None:
                return failed
        path = request.url.path
        if path == "/api/models":
            params = request.url.params
            return httpx2.Response(200, json=self.lists.get((params["author"], params["filter"]), []))
        if path.startswith("/api/models/"):
            body = self.api.get(path)
            return httpx2.Response(200, json=body) if body is not None else httpx2.Response(
                404, json={"error": "Repository not found"}, headers={"x-error-code": "RepoNotFound"})
        if "/resolve/" in path:
            repo, rest = path.lstrip("/").split("/resolve/", 1)
            content = self.files.get((repo, rest.split("/", 1)[1]))
            if content is None:
                return httpx2.Response(404)
            start, end = request.headers["Range"].removeprefix("bytes=").split("-")
            start, end = int(start), min(int(end), len(content) - 1)
            if start >= len(content):
                return httpx2.Response(416)
            return httpx2.Response(206, content=content[start:end + 1],
                                   headers={"Content-Range": f"bytes {start}-{end}/{len(content)}"})
        return httpx2.Response(404)


@contextmanager
def serving(hub=None):
    """Route huggingface_hub's shared session to a FakeHub for the duration; its retry backoff on
    429/5xx (http_backoff, up to ~23 s) does not sleep meanwhile."""
    hub = hub or FakeHub()
    model_discovery.TRANSPORT = httpx2.MockTransport(hub.handle)
    close_session()
    clock = hf_http.time
    hf_http.time = SimpleNamespace(sleep=lambda seconds: None)
    try:
        yield hub
    finally:
        hf_http.time = clock
        model_discovery.TRANSPORT = None
        close_session()
