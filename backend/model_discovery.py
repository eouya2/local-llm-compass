"""Hugging Face model discovery (HF_PLAN C7): search trusted publishers, read each candidate's
architecture from its own files, and import selected records into the catalog as `origin: discovered`.

Only metadata is read: GGUF headers with HTTP Range requests (capped), MLX config/tokenizer files and
safetensors headers. Nothing is executed or downloaded in full except small non-LFS files, whose
sha256 the MLX manifest digest needs. Every rule comes from the policy file
(`config/model-discovery.json`, `MODEL_DISCOVERY_POLICY`).
"""
import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import time
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
import httpx2
from huggingface_hub import HfApi, get_session, set_client_factory
from huggingface_hub.errors import HfHubHTTPError
from huggingface_hub.hf_api import ModelInfo
from huggingface_hub.utils import build_hf_headers
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from starlette.exceptions import HTTPException

import catalog as c
from contract import ROOT
import models as m
from model_manifests import RESOLVE, TREE, digest
from recommendation_adapter import estimate_record

router = APIRouter(prefix="/api/v1", include_in_schema=False)

HF = "https://huggingface.co"
POLICY_DEFAULT = ROOT.parent / "config/model-discovery.json"
DISCOVERY_TTL = timedelta(hours=24)
TIMEOUT_SECONDS = 20
DISCOVERY_SECONDS = 90
WORKERS = 8
FIRST_CHUNK = 4 * 1024 * 1024  # most GGUF metadata (vocabulary included) fits in one or two reads
HEADER_CAP = 16 * 1024 * 1024  # GGUF metadata + tensor infos / one safetensors header
SAFETENSORS_FIRST = 256 * 1024
SMALL_FILE_CAP = 16 * 1024 * 1024  # non-LFS files downloaded to hash (config, tokenizer, vocab)
MAX_MODEL_FILES = 512
PATH = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
SPLIT = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
# Match the pinned loader's root model*.safetensors glob; never load nested checkpoints or adapters.
MLX_WEIGHTS = re.compile(r"^model[^/]*\.safetensors$")
MLX_SUFFIXES = (".json", ".jinja", ".txt", ".model", ".tiktoken")
MLX_SKIP = re.compile(r"(^|/)(README|LICENSE|NOTICE|USE_POLICY)[^/]*$", re.IGNORECASE)
REASONS = ("license_not_allowed", "gated", "architecture_unsupported", "moe_not_estimated",
           "split_gguf_unsupported", "no_allowed_quant", "no_chat_template", "too_large", "metadata_unreadable")

# Tests replace this with an httpx2.MockTransport serving recorded responses (then close the session).
TRANSPORT = None


def client_factory():
    return httpx2.Client(transport=TRANSPORT, follow_redirects=True, timeout=httpx2.Timeout(TIMEOUT_SECONDS))


set_client_factory(client_factory)


class HubUnavailable(Exception):
    """Network or deadline failure; the caller decides whether verified partial results can survive."""


class Excluded(Exception):
    def __init__(self, reason, file=None):
        super().__init__(reason)
        self.reason, self.file = reason, file


# ---------------------------------------------------------------- policy

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")]
Url = Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]


class Runtime(Strict):
    name: Literal["llama.cpp", "mlx-lm"]
    version: str
    source_revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
    references: Annotated[list[Url], Field(min_length=1)]
    derivation: str
    architectures: Annotated[list[Name], Field(min_length=1)]
    moe_architectures: list[Name]
    excluded_architectures: dict[str, list[Name]]
    hybrid_architectures: list[Name] = Field(default_factory=list)


class Quantizations(Strict):
    gguf_default: Annotated[list[Name], Field(min_length=1)]


class Policy(Strict):
    schema_version: Literal["model-discovery-policy-v1"]
    publishers: dict[Literal["gguf", "mlx"], Annotated[list[Name], Field(min_length=1)]]
    licenses: Annotated[list[Name], Field(min_length=1)]
    quantizations: Quantizations
    max_artifact_bytes: Annotated[int, Field(gt=0)]
    max_artifact_bytes_reference: str
    runtimes: dict[Literal["gguf", "mlx"], Runtime]


def load_policy(path=None):
    """The validated policy; raises ValueError when it is missing or malformed."""
    path = Path(path or os.environ.get("MODEL_DISCOVERY_POLICY") or POLICY_DEFAULT)
    try:
        policy = Policy.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError):
        raise ValueError("Model discovery policy is unavailable") from None
    if set(policy.publishers) != {"gguf", "mlx"} or set(policy.runtimes) != {"gguf", "mlx"}:
        raise ValueError("Model discovery policy is unavailable")
    for runtime in policy.runtimes.values():
        excluded = {name for names in runtime.excluded_architectures.values() for name in names}
        accepted = set(runtime.architectures) | set(runtime.moe_architectures) | set(runtime.hybrid_architectures)
        if (set(runtime.architectures) & set(runtime.moe_architectures)) or accepted & excluded:
            raise ValueError("Model discovery policy is unavailable")
    return policy


# ---------------------------------------------------------------- Hugging Face I/O

def unavailable(error):
    """True for failures that say nothing about the repo: transport errors, 429 and 5xx."""
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status is None or status == 429 or status >= 500


class Hub:
    """The only code that talks to huggingface.co (huggingface_hub's HfApi and HTTP session)."""

    def __init__(self, deadline_seconds=None):
        self.token = os.environ.get("HF_TOKEN") or False
        self.api = HfApi(token=self.token)
        self.deadline = None if deadline_seconds is None else time.monotonic() + deadline_seconds
        self._info_cache = {}
        self._info_lock = Lock()

    def check_deadline(self):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise HubUnavailable("request_deadline")

    def timeout(self):
        self.check_deadline()
        return TIMEOUT_SECONDS if self.deadline is None else min(5, max(0.1, self.deadline - time.monotonic()))

    def search(self, author, model_format, query, limit, sort="downloads", num_parameters=None):
        self.check_deadline()
        try:
            if self.deadline is not None:
                # list_models uses retry/backoff pagination, which can exceed an interactive deadline.
                # A single bounded public API page still uses HF's ModelInfo metadata representation.
                params = {"search": query or "", "filter": model_format,
                          "sort": sort, "direction": -1, "limit": limit}
                if num_parameters is not None:
                    params["num_parameters"] = num_parameters
                if author is not None:
                    params["author"] = author
                response = get_session().get(f"{HF}/api/models", params=params,
                    headers=build_hf_headers(token=self.token), timeout=self.timeout())
                response.raise_for_status()
                return [ModelInfo(**item) for item in response.json()]
            return list(self.api.list_models(author=author, search=query or None, filter=model_format,
                                             sort=sort, limit=limit, num_parameters=num_parameters,
                                             token=self.token))
        except (httpx2.HTTPError, OSError, ValueError) as error:
            raise HubUnavailable("model_list:" + type(error).__name__) from None

    def info(self, repo):
        self.check_deadline()
        with self._info_lock:
            owner = repo not in self._info_cache
            future = self._info_cache.setdefault(repo, Future())
        if not owner:
            try:
                return future.result(timeout=self.timeout())
            except TimeoutError:
                raise HubUnavailable from None
        try:
            result = self._info(repo)
        except Exception as error:
            future.set_exception(error)
            raise
        future.set_result(result)
        return result

    def _info(self, repo):
        try:
            return self.api.model_info(repo, files_metadata=True, token=self.token, timeout=self.timeout())
        except HfHubHTTPError as error:
            if unavailable(error):
                raise HubUnavailable("model_info:" + type(error).__name__) from None
            raise Excluded("metadata_unreadable") from None
        except (httpx2.HTTPError, OSError, ValueError) as error:
            raise HubUnavailable("model_info:" + type(error).__name__) from None

    def read(self, url, start, end):
        """Bytes start..end (inclusive) of a file, b"" past its end. Never reads more than asked, even
        when a server ignores Range."""
        self.check_deadline()
        want = end - start + 1
        headers = build_hf_headers(token=self.token) | {"Range": f"bytes={start}-{end}"}
        try:
            with get_session().stream("GET", url, headers=headers, timeout=self.timeout()) as response:
                if response.status_code == 416:
                    return b""
                if response.status_code not in (200, 206):
                    if response.status_code == 429 or response.status_code >= 500:
                        raise HubUnavailable(f"artifact_read:http_{response.status_code}")
                    raise Excluded("metadata_unreadable")
                content = bytearray()
                skip = start if response.status_code == 200 else 0
                for chunk in response.iter_bytes():
                    self.check_deadline()
                    if skip:
                        dropped = min(skip, len(chunk))
                        chunk, skip = chunk[dropped:], skip - dropped
                    content.extend(chunk)
                    if len(content) >= want:
                        break
                return bytes(content[:want])
        except httpx2.HTTPError as error:
            raise HubUnavailable("artifact_read:" + type(error).__name__) from None


class Ranged:
    """Sequential reader over a remote file's prefix, fetched in growing Range reads up to a cap."""

    def __init__(self, fetch, first, cap):
        self.fetch, self.first, self.cap = fetch, first, cap
        self.data, self.position = bytearray(), 0

    def take(self, size):
        end = self.position + size
        while len(self.data) < end:
            if len(self.data) >= self.cap or end > self.cap:
                raise Excluded("metadata_unreadable")
            want = min(self.cap, max(end, 2 * len(self.data), self.first))
            chunk = self.fetch(len(self.data), want - 1)
            if not chunk:
                raise Excluded("metadata_unreadable")
            self.data.extend(chunk)
        value = bytes(self.data[self.position:end])
        self.position = end
        return value

    def unpack(self, fmt):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))


# ---------------------------------------------------------------- GGUF

GGUF_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
SMALL_ARRAY = 4096  # per-layer arrays are kept, vocabularies are skipped


def gguf_string(reader, limit=HEADER_CAP):
    (size,) = reader.unpack("Q")
    if size > limit:
        raise Excluded("metadata_unreadable")
    try:
        return reader.take(size).decode("utf-8")
    except UnicodeDecodeError:
        raise Excluded("metadata_unreadable") from None


def gguf_value(reader, kind):
    if kind in GGUF_SCALARS:
        return reader.unpack(GGUF_SCALARS[kind])[0]
    if kind == 8:
        return gguf_string(reader)
    if kind != 9:
        raise Excluded("metadata_unreadable")
    item, count = reader.unpack("IQ")
    if item == 8:
        for _ in range(count):
            (size,) = reader.unpack("Q")
            reader.take(size)
        return None
    if item not in GGUF_SCALARS:
        raise Excluded("metadata_unreadable")
    width = struct.calcsize("<" + GGUF_SCALARS[item])
    if count * width > HEADER_CAP:
        raise Excluded("metadata_unreadable")
    raw = reader.take(count * width)
    return struct.unpack(f"<{count}{GGUF_SCALARS[item]}", raw) if count <= SMALL_ARRAY else None


# Routed-expert tensors: llama.cpp `blk.N.ffn_{gate,up,down,gate_up}_exps.*` (shared experts are `_shexp`);
# mlx-lm SwitchGLU/SwitchMLP `….switch_mlp.*` or `….experts.*` (shared experts are `shared_expert(s)`).
GGUF_EXPERT = re.compile(r"_exps(\.|$)")
MLX_EXPERT = re.compile(r"\.(switch_mlp|experts)\.")


def parse_gguf(reader, tensor_infos=None):
    """Read GGUF metadata and parameter totals; optionally collect tensor names/types across shards."""
    if reader.take(4) != b"GGUF":
        raise Excluded("metadata_unreadable")
    (version,) = reader.unpack("I")
    if version not in (2, 3):
        raise Excluded("metadata_unreadable")
    tensors, entries = reader.unpack("QQ")
    if tensors > 1_000_000 or entries > 100_000:
        raise Excluded("metadata_unreadable")
    metadata = {}
    for _ in range(entries):
        key = gguf_string(reader, 65536)
        if key in metadata:
            raise Excluded("metadata_unreadable")
        (kind,) = reader.unpack("I")
        metadata[key] = gguf_value(reader, kind)
    parameters = expert_parameters = 0
    for _ in range(tensors):
        name = gguf_string(reader, 65536)
        if tensor_infos is not None and name in tensor_infos:
            raise Excluded("metadata_unreadable")
        (dimensions,) = reader.unpack("I")
        if not 1 <= dimensions <= 8:
            raise Excluded("metadata_unreadable")
        dims = reader.unpack(f"{dimensions}Q")
        if not all(dims):
            raise Excluded("metadata_unreadable")
        count = math.prod(dims)
        parameters += count
        if GGUF_EXPERT.search(name):
            expert_parameters += count
        kind, offset = reader.unpack("IQ")
        if tensor_infos is not None:
            tensor_infos[name] = (kind, dims, offset)
    return metadata, parameters, expert_parameters


def uniform(value):
    """A per-layer array with one value (or a scalar) as that int; None when layers differ."""
    if isinstance(value, tuple):
        return value[0] if value and len(set(value)) == 1 else None
    return value


def gguf_shape(metadata):
    """(family, shape dict, (experts, experts used per token), recurrent, has_template) from GGUF metadata."""
    family = metadata.get("general.architecture")
    if not isinstance(family, str) or not family:
        raise Excluded("metadata_unreadable")
    prefix = family + "."
    heads = uniform(metadata.get(prefix + "attention.head_count"))
    kv_raw = metadata.get(prefix + "attention.head_count_kv", heads)
    kv_heads = uniform(kv_raw)
    head_dim = metadata.get(prefix + "attention.key_length")
    if head_dim is None and isinstance(heads, int) and heads > 0:
        embedding = metadata.get(prefix + "embedding_length")
        head_dim = embedding // heads if isinstance(embedding, int) else None
    moe = (metadata.get(prefix + "expert_count") or 0, metadata.get(prefix + "expert_used_count"))
    recurrent = kv_heads is None or any(key.startswith(prefix + part) for key in metadata
                                        for part in ("ssm.", "wkv.", "shortconv.", "full_attention_interval"))
    shape = {"layers": metadata.get(prefix + "block_count"), "kv_heads": kv_heads, "head_dim": head_dim,
             "context_length": metadata.get(prefix + "context_length")}
    if family in ("qwen3next", "qwen35", "qwen35moe"):
        recurrent = True
        nextn = metadata.get(prefix + "nextn_predict_layers", 0)
        if type(nextn) is not int or nextn < 0 or type(shape["layers"]) is not int or nextn >= shape["layers"]:
            raise Excluded("metadata_unreadable")
        shape["layers"] -= nextn
        shape.update(gguf_hybrid(metadata, family, shape["layers"]))
        if isinstance(kv_raw, tuple):
            shape["kv_heads"] = uniform(tuple(value for value in kv_raw if value))
    return family, shape, moe, recurrent, bool(metadata.get("tokenizer.chat_template"))


# ---------------------------------------------------------------- MLX

def mlx_shape(config):
    """(family, shape dict, (experts, experts used per token), recurrent) from an MLX config.json
    (text_config merged in)."""
    family = config.get("model_type")
    if not isinstance(family, str) or not family:
        raise Excluded("metadata_unreadable")
    text = config.get("text_config") if isinstance(config.get("text_config"), dict) else {}
    merged = {**config, **text}
    heads = merged.get("num_attention_heads")
    kv_heads = merged.get("num_key_value_heads", heads)
    head_dim = merged.get("head_dim")
    if head_dim is None and isinstance(heads, int) and heads > 0 and isinstance(merged.get("hidden_size"), int):
        head_dim = merged["hidden_size"] // heads
    context = next((merged[key] for key in ("max_position_embeddings", "max_sequence_length", "seq_length",
                                             "n_positions") if isinstance(merged.get(key), int)), None)
    experts = max((merged.get(key) or 0 for key in ("num_experts", "num_local_experts", "n_routed_experts",
                                                     "moe_num_experts") if isinstance(merged.get(key) or 0, int)),
                  default=0)
    used = next((merged[key] for key in ("num_experts_per_tok", "experts_per_token", "moe_topk")
                 if merged.get(key) is not None), None)
    layer_types = merged.get("layer_types")
    recurrent = (not isinstance(kv_heads, int)
                 or (isinstance(layer_types, list)
                     and any(kind not in ("full_attention", "sliding_attention") for kind in layer_types))
                 or any(key in merged for key in ("full_attention_interval", "linear_num_value_heads",
                                                  "ssm_state_size", "mamba_d_state", "attn_layer_indices")))
    shape = {"layers": merged.get("num_hidden_layers"), "kv_heads": kv_heads, "head_dim": head_dim,
             "context_length": context}
    if family in ("qwen3_next", "qwen3_5", "qwen3_5_moe"):
        recurrent = True
        shape.update(mlx_hybrid(merged))
    return family, shape, (experts, used), recurrent


def hybrid_cache(layers, attention_layers, conv_elements, state_elements, conv_bytes):
    if (type(layers) is not int or type(attention_layers) is not int
            or not 0 <= attention_layers <= layers):
        raise Excluded("metadata_unreadable")
    return {"cache_type": "hybrid", "attention_layers": attention_layers,
            "recurrent_state_bytes": (layers - attention_layers) * (
                conv_elements * conv_bytes + state_elements * 4)}


def gguf_hybrid(metadata, family, layers):
    """Pinned qwen35/qwen3next loaders + llama_hparams n_embd_r/n_embd_s (F32 R/S)."""
    prefix = family + "."
    interval = metadata.get(prefix + "full_attention_interval", 4)
    flags = metadata.get(prefix + "attention.recurrent_layers")
    values = [metadata.get(prefix + "ssm." + name)
              for name in ("conv_kernel", "inner_size", "state_size", "group_count", "time_step_rank")]
    if (type(layers) is not int or layers <= 0 or type(interval) is not int or interval <= 0
            or any(type(value) is not int or value <= 0 for value in values)):
        return {"cache_type": "unknown"}
    conv, inner, state, groups, value_heads = values
    if inner != state * value_heads or value_heads % groups:
        raise Excluded("metadata_unreadable")
    if flags is not None:
        nextn = metadata.get(prefix + "nextn_predict_layers", 0)
        if (not isinstance(flags, tuple) or len(flags) != layers + nextn
                or any(value not in (0, 1) for value in flags) or any(flags[layers:])):
            raise Excluded("metadata_unreadable")
        attention = layers - sum(flags[:layers])
    else:
        attention = layers // interval
    return hybrid_cache(layers, attention, (conv - 1) * (inner + 2 * groups * state), state * inner, 4)


def mlx_hybrid(config):
    """Pinned Qwen3Next/Qwen3.5: conv input dtype and F32 [Hv,Dv,Dk] delta state."""
    keys = ("num_hidden_layers", "full_attention_interval", "linear_conv_kernel_dim",
            "linear_num_key_heads", "linear_num_value_heads", "linear_key_head_dim", "linear_value_head_dim")
    values = [config.get(key, 4 if key == "full_attention_interval" else None) for key in keys]
    if any(type(value) is not int or value <= 0 for value in values):
        return {"cache_type": "unknown"}
    layers, interval, conv, keys, values, key_dim, value_dim = values
    if values % keys:
        raise Excluded("metadata_unreadable")
    # Quantized models normally use BF16/F16; preserve F32 checkpoints' larger convolution history.
    dtype = config.get("torch_dtype", config.get("dtype", "bfloat16"))
    conv_bytes = 4 if dtype in ("float32", "fp32") else 2
    return hybrid_cache(layers, layers // interval,
                        (conv - 1) * (2 * keys * key_dim + values * value_dim),
                        values * value_dim * key_dim, conv_bytes)


def safetensors_header(reader):
    (size,) = reader.unpack("Q")
    if size > HEADER_CAP - 8:
        raise Excluded("metadata_unreadable")
    try:
        header = json.loads(reader.take(size))
    except ValueError:
        raise Excluded("metadata_unreadable") from None
    if not isinstance(header, dict):
        raise Excluded("metadata_unreadable")
    return header


def mlx_quantization(config):
    quant = config.get("quantization")
    if not isinstance(quant, dict):
        text = config.get("text_config") if isinstance(config.get("text_config"), dict) else {}
        external = config.get("quantization_config", text.get("quantization_config"))
        if not isinstance(external, dict):
            raise Excluded("no_allowed_quant")
        method = external.get("quant_method")
        if method in ("mxfp4", "mxfp8"):
            quant = {"bits": 4 if method == "mxfp4" else 8, "group_size": 32, "mode": method}
        elif method == "compressed-tensors" and external.get("format") in (
                "nvfp4-pack-quantized", "mxfp4-pack-quantized", "pack-quantized"):
            mode = {"nvfp4-pack-quantized": "nvfp4", "mxfp4-pack-quantized": "mxfp4",
                    "pack-quantized": "affine"}[external["format"]]
            quant = {"bits": 4, "group_size": 16 if mode == "nvfp4" else 32, "mode": mode}
        elif method == "modelopt":
            settings = external.get("quantization", external)
            if not isinstance(settings, dict) or settings.get("quant_algo") != "NVFP4":
                raise Excluded("no_allowed_quant")
            quant = {"bits": 4, "group_size": settings.get("group_size", 16), "mode": "nvfp4"}
        else:
            raise Excluded("no_allowed_quant")
    config["quantization"] = quant
    return quant


def mlx_parameters(headers, config, modes=None):
    """Count the pinned loader's native packed tensors, validating every per-layer quant layout."""
    quantization = mlx_quantization(config)
    tensors = {}
    for header in headers:
        for name, value in header.items():
            if name == "__metadata__":
                continue
            if name in tensors:
                raise Excluded("metadata_unreadable")
            if (not isinstance(value, dict) or not isinstance(value.get("shape"), list)
                    or any(type(dim) is not int or dim <= 0 for dim in value["shape"])):
                raise Excluded("metadata_unreadable")
            tensors[name] = value
    total = experts = 0
    observed = set()
    for name, tensor in tensors.items():
        base, _, leaf = name.rpartition(".")
        quantized = base + ".scales" in tensors
        if quantized and leaf in ("scales", "biases", "global_scale"):
            continue
        count = math.prod(tensor["shape"])
        if quantized and leaf == "weight":
            override = quantization.get(base)
            settings = override if isinstance(override, dict) else quantization
            bits, group, mode = settings.get("bits"), settings.get("group_size"), settings.get("mode", "affine")
            scale_dtype = tensors[base + ".scales"].get("dtype")
            if mode == "affine":
                supported = bits in (2, 3, 4, 5, 6, 8) and group in (32, 64, 128) and scale_dtype in ("F16", "BF16", "F32")
            else:
                supported = ((mode, bits, group) in (("mxfp4", 4, 32), ("nvfp4", 4, 16), ("mxfp8", 8, 32))
                             and scale_dtype == "U8" and base + ".biases" not in tensors)
            if not supported or tensor.get("dtype") != "U32":
                raise Excluded("no_allowed_quant")
            packed_shape = tensor["shape"]
            scale_shape = tensors[base + ".scales"]["shape"]
            if (not packed_shape or not scale_shape or packed_shape[:-1] != scale_shape[:-1]
                    or packed_shape[-1] * 32 % bits
                    or packed_shape[-1] * 32 // bits != scale_shape[-1] * group
                    or (base + ".biases" in tensors and tensors[base + ".biases"]["shape"] != scale_shape)):
                raise Excluded("metadata_unreadable")
            observed.add(f"{bits}bit" if mode == "affine" else mode.upper())
            count = count * 32 // bits
        elif tensor.get("dtype") in ("U32", "U8") or leaf in ("weight_packed", "qweight"):
            # Raw TensorRT/ModelOpt/AWQ tensors are not MLX native packed weights.
            raise Excluded("no_allowed_quant")
        total += count
        if MLX_EXPERT.search(name):
            experts += count
    if not observed:
        raise Excluded("no_allowed_quant")
    if modes is not None:
        modes.update(observed)
    return total, experts


# ---------------------------------------------------------------- selection

def model_id(repo, stem=None):
    """`hf-` + lowercase slug of repo[/file stem]; longer than the ID limit -> cut + digest suffix."""
    raw = repo if stem is None else f"{repo}/{stem}"
    value = "hf-" + re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    if len(value) > 128:
        value = value[:117].rstrip("-") + "-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return value


def license_of(info):
    tags = [tag.split(":", 1)[1] for tag in (info.tags or []) if tag.startswith("license:")]
    return tags[0] if len(tags) == 1 else None


def gguf_quant(path, names):
    stem = path.rsplit("/", 1)[-1]
    stem = SPLIT.sub(".gguf", stem)[: -len(".gguf")]
    for name in sorted(names, key=len, reverse=True):
        # The quant is a whole token: "Q6_K" must not match "UD-Q6_K_XL" or "Q6_K_L".
        if re.search(rf"(^|[-_.]){re.escape(name)}($|[-.])", stem, re.IGNORECASE):
            return name
    return None


def gguf_artifacts(siblings, order):
    """Every supported artifact, with split shards grouped by their original relative prefix."""
    groups = {}
    for sibling in siblings:
        path = sibling.rfilename
        base = path.rsplit("/", 1)[-1].lower()
        if (not base.endswith(".gguf") or any(word in path.lower() for word in ("mmproj", "imatrix"))
                or re.search(r"(^|[-_./])(draft|mtp|eagle\d*)([-_./]|$)", path.lower())):
            continue
        quant = gguf_quant(path, order)
        if quant is None:
            continue
        match = SPLIT.search(path)
        key = path[:match.start()] if match else path
        groups.setdefault((quant, key), []).append(sibling)
    priority = {name: index for index, name in enumerate(order)}
    return [(quant, sorted(files, key=lambda s: s.rfilename))
            for (quant, _), files in sorted(groups.items(), key=lambda item: (
                priority[item[0][0]], len(item[0][1]), item[0][1]))]


def architecture(family, shape, parameters, size_bytes, active_parameters=None):
    if not all(type(shape.get(key)) is int and shape[key] > 0
               for key in ("layers", "kv_heads", "head_dim", "context_length")) or parameters <= 0:
        raise Excluded("metadata_unreadable")
    return {"family": family, "parameters": parameters, **shape,
            "bits_per_weight": round(size_bytes * 8 / parameters, 4), "active_parameters": active_parameters}


def classify(runtime, family, recurrent):
    """Accept only pinned loader families; hybrid cache interpretation remains family-specific."""
    if family not in runtime.architectures + runtime.moe_architectures + runtime.hybrid_architectures:
        raise Excluded("architecture_unsupported")
    if recurrent and family not in runtime.hybrid_architectures:
        raise Excluded("architecture_unsupported")


def active_parameters(parameters, expert_parameters, moe, always_moe):
    """Count active routed parameters when known; unknown MoE compute is not dense compute."""
    experts, used = moe
    if not (always_moe or experts or expert_parameters):
        return None
    if (type(experts) is not int or type(used) is not int or not 0 < used <= experts
            or not 0 < expert_parameters < parameters):
        return None
    return parameters - expert_parameters + expert_parameters * used // experts


def hf_block(info, fetched_at):
    return {"repo": info.id, "url": f"{HF}/{info.id}", "downloads": int(info.downloads or 0),
            "likes": int(info.likes or 0), "fetched_at": fetched_at}


def gguf_header(hub, url, tensor_infos=None):
    return parse_gguf(Ranged(lambda start, end: hub.read(url, start, end), FIRST_CHUNK, HEADER_CAP), tensor_infos)

def trusted_base_repo(info, policy=None):
    """Card metadata is untrusted data, never executable code or a URL to follow.

    Only an unambiguous repo id belonging to an approved publisher may supply a base card/config.
    No remote Python, auto_map, README links, or arbitrary download URLs are evaluated.
    """
    card = getattr(info, "cardData", None)
    bases = card.get("base_model") if isinstance(card, dict) else getattr(card, "base_model", None)
    if isinstance(bases, list):
        if len(bases) != 1:
            return None
        bases = bases[0]
    repo = bases.get("repoId") if isinstance(bases, dict) else bases
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        return None
    policy = policy or load_policy()
    publishers = {name.lower() for names in policy.publishers.values() for name in names}
    return repo if repo.split("/", 1)[0].lower() in publishers else None


def sampling(hub, info, family):
    """The model's own sampling recommendation (C12), or None when it publishes none.

    qwen3: the card's non-thinking values (chat sessions disable thinking; the card prescribes
    0.7/0.8/20/0 unlike generation_config.json). Other families: the repo's generation_config.json,
    or its base model's when the repo has none. Any failure simply leaves the field absent; the
    chat session then keeps its conservative preset.
    """
    if family == "qwen3":
        return {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                "source": "https://huggingface.co/Qwen/Qwen3-8B#best-practices"}

    def from_repo(repo, sha, siblings):
        url = RESOLVE.format(repo=repo, revision=sha, path="generation_config.json")
        size = next((sibling.size for sibling in siblings
                     if sibling.rfilename == "generation_config.json"), None)
        if size is None or size > SMALL_FILE_CAP:
            return None
        try:
            value = json.loads(download(hub, url, size) or b"null")
            if not isinstance(value, dict) or "temperature" not in value or "top_p" not in value:
                return None
            defaults = m.GenerationDefaults.model_validate({
                "temperature": value["temperature"], "top_p": value["top_p"], "source": url
            }).model_dump(exclude_none=True)
            for source_key, key in (("top_k", "top_k"), ("min_p", "min_p"),
                                    ("repetition_penalty", "repetition_penalty"),
                                    ("presence_penalty", "presence_penalty"),
                                    ("max_new_tokens", "max_new_tokens_hint")):
                if value.get(source_key) is not None:
                    try:
                        defaults = m.GenerationDefaults.model_validate(
                            defaults | {key: value[source_key]}).model_dump(exclude_none=True)
                    except ValidationError:
                        continue  # Optional unsupported values do not invalidate a model or valid defaults.
            return defaults
        except (Excluded, ValueError, TypeError, OverflowError):
            return None

    defaults = from_repo(info.id, info.sha, info.siblings or [])
    if defaults is not None:
        return defaults
    repo = trusted_base_repo(info)
    if repo is None:
        return None
    try:
        base_info = hub.info(repo)
        if base_info.id != repo or not re.fullmatch(r"[a-f0-9]{40}", base_info.sha or ""):
            return None
        return from_repo(base_info.id, base_info.sha, base_info.siblings or [])
    except Excluded:
        return None


def gguf_record(hub, policy, info, fetched_at, quant, siblings):
    first = siblings[0]
    split = SPLIT.search(first.rfilename)
    if len(siblings) > MAX_MODEL_FILES:
        raise Excluded("metadata_unreadable", first.rfilename)
    if split:
        count = int(split.group(2))
        if (count != len(siblings) or count < 2 or any(
                (match := SPLIT.search(s.rfilename)) is None
                or int(match.group(1)) != index or int(match.group(2)) != count
                for index, s in enumerate(siblings, 1))):
            raise Excluded("split_gguf_unsupported", first.rfilename)
    elif len(siblings) != 1:
        raise Excluded("metadata_unreadable", first.rfilename)
    files, tensor_infos = [], {}
    parameters = expert_parameters = 0
    metadata = None
    for index, sibling in enumerate(siblings):
        path = sibling.rfilename
        if (not PATH.fullmatch(path) or sibling.lfs is None
                or not re.fullmatch(r"[a-f0-9]{64}", sibling.lfs.sha256 or "")
                or type(sibling.size) is not int or sibling.size <= 0 or sibling.size != sibling.lfs.size):
            raise Excluded("metadata_unreadable", path)
        files.append({"path": path, "source": RESOLVE.format(repo=info.id, revision=info.sha, path=path),
                      "checksum": "sha256:" + sibling.lfs.sha256, "size_bytes": sibling.size})
    size_bytes = sum(file["size_bytes"] for file in files)
    if size_bytes > policy.max_artifact_bytes:
        raise Excluded("too_large", first.rfilename)
    for index, file in enumerate(files):
        try:
            shard, total, experts = gguf_header(hub, file["source"], tensor_infos)
            if split and (shard.get("split.no") != index or shard.get("split.count") != len(files)
                          or type(shard.get("split.tensors.count")) is not int):
                raise Excluded("metadata_unreadable")
            if not split and shard.get("split.count", 1) != 1:
                raise Excluded("split_gguf_unsupported")
            if metadata is None:
                metadata = shard
            elif any(key in metadata and metadata[key] != value for key, value in shard.items()
                     if key != "split.no"):
                raise Excluded("metadata_unreadable")
            parameters += total
            expert_parameters += experts
        except Excluded as error:
            raise Excluded(error.reason, file["path"]) from None
    if split and metadata["split.tensors.count"] != len(tensor_infos):
        raise Excluded("metadata_unreadable", first.rfilename)
    # ggml.h at the pinned revision: reject removed/unknown tensor encodings, not just filename labels.
    supported_types = set(range(44)) - {4, 5, 31, 32, 33, 36, 37, 38}
    tensor_types = {value[0] for value in tensor_infos.values()}
    if not tensor_types <= supported_types or (quant in ("MXFP4", "MXFP4_MOE", "NVFP4") and
                                               (40 if quant == "NVFP4" else 39) not in tensor_types):
        raise Excluded("no_allowed_quant", first.rfilename)
    family, shape, moe, recurrent, template = gguf_shape(metadata)
    runtime = policy.runtimes["gguf"]
    classify(runtime, family, recurrent)
    always_moe = family in runtime.moe_architectures or family in ("qwen3next", "qwen35moe")
    active = active_parameters(parameters, expert_parameters, moe, always_moe)
    if not template:
        raise Excluded("no_chat_template", first.rfilename)
    arch = architecture(family, shape, parameters, size_bytes, active)
    arch["tensor_types"] = sorted(tensor_types)
    if moe[0] or expert_parameters or always_moe:
        arch["is_moe"] = True
    stem = first.rfilename.rsplit("/", 1)[-1][:-len(".gguf")]
    if split:
        stem = SPLIT.sub("", first.rfilename.rsplit("/", 1)[-1])
    return {"model_id": model_id(info.id, stem), "revision": info.sha, "format": "gguf", "quantization": quant,
            "size_bytes": size_bytes, "license": license_of(info), "gated": False,
            "source": TREE.format(repo=info.id, revision=info.sha) if split else files[0]["source"],
            "checksum": digest({"repo": info.id, "revision": info.sha, "files": files}) if split else files[0]["checksum"],
            "access_conditions": None, "support_evidence": [], "origin": "discovered", "architecture": arch,
            "hf": hf_block(info, fetched_at), "files": files if split else None,
            "generation_defaults": sampling(hub, info, family)}


def download(hub, url, size):
    if size > SMALL_FILE_CAP:
        raise Excluded("metadata_unreadable")
    content = hub.read(url, 0, size - 1) if size else b""
    if len(content) != size:
        raise Excluded("metadata_unreadable")
    return content


def mlx_files(siblings):
    """Only root loader weights and root config/tokenizer resources; no remote Python code."""
    return sorted((s for s in siblings or [] if "/" not in s.rfilename
                   and (MLX_WEIGHTS.fullmatch(s.rfilename) or s.rfilename.lower().endswith(MLX_SUFFIXES))
                   and not MLX_SKIP.search(s.rfilename)), key=lambda s: s.rfilename)


def mlx_record(hub, policy, info, fetched_at):
    # Repository suffixes are display names, not evidence of an executable quantization layout.
    siblings = mlx_files(info.siblings)
    paths = {s.rfilename for s in siblings}
    if (not siblings or len(siblings) > MAX_MODEL_FILES or len(paths) != len(siblings) or "config.json" not in paths
            or not any(path.endswith(".safetensors") for path in paths)
            or any(not PATH.fullmatch(s.rfilename) or type(s.size) is not int or s.size <= 0
                   or (s.lfs is not None and s.lfs.size != s.size) for s in siblings)):
        raise Excluded("metadata_unreadable")
    size_bytes = sum(s.size for s in siblings)
    if size_bytes > policy.max_artifact_bytes:
        raise Excluded("too_large")
    url = {s.rfilename: RESOLVE.format(repo=info.id, revision=info.sha, path=s.rfilename) for s in siblings}
    config_file = next(sibling for sibling in siblings if sibling.rfilename == "config.json")
    config_bytes = download(hub, url["config.json"], config_file.size)
    try:
        config = json.loads(config_bytes)
    except ValueError:
        raise Excluded("metadata_unreadable") from None
    if not isinstance(config, dict):
        raise Excluded("metadata_unreadable")
    if config.get("model_file") is not None:
        raise Excluded("architecture_unsupported")
    family, shape, moe, recurrent = mlx_shape(config)
    classify(policy.runtimes["mlx"], family, recurrent)
    # Reject unsupported architectures before fetching multi-megabyte tokenizer files to hash.
    small = {"config.json": config_bytes}
    small.update({s.rfilename: download(hub, url[s.rfilename], s.size)
                  for s in siblings if s.rfilename != "config.json" and (
                      s.lfs is None or s.rfilename in (
                          "tokenizer_config.json", "model.safetensors.index.json", "hf_quant_config.json"))})
    if not config.get("quantization") and not config.get("quantization_config") and "hf_quant_config.json" in small:
        try:
            config["quantization_config"] = json.loads(small["hf_quant_config.json"])
        except ValueError:
            raise Excluded("metadata_unreadable") from None
    try:
        tokenizer = json.loads(small["tokenizer_config.json"]) if "tokenizer_config.json" in small else {}
    except ValueError:
        raise Excluded("metadata_unreadable") from None
    if not isinstance(tokenizer, dict):
        raise Excluded("metadata_unreadable")
    if not ({"chat_template.jinja", "chat_template.json"} & paths or tokenizer.get("chat_template")):
        raise Excluded("no_chat_template")
    weight_files = [s for s in siblings if s.rfilename.endswith(".safetensors")]
    def read_header(sibling):
        return safetensors_header(Ranged(
            lambda start, end: hub.read(url[sibling.rfilename], start, end), SAFETENSORS_FIRST, HEADER_CAP))
    with ThreadPoolExecutor(min(4, len(weight_files))) as pool:
        headers = list(pool.map(read_header, weight_files))
    if family in ("qwen3_next", "qwen3_5", "qwen3_5_moe"):
        text = config.get("text_config") if isinstance(config.get("text_config"), dict) else {}
        dtype = "float32" if any(tensor.get("dtype") == "F32" for header in headers
                                for name, tensor in header.items() if name != "__metadata__") else "bfloat16"
        shape.update(mlx_hybrid({**config, **text, "torch_dtype": dtype}))
    modes = set()
    parameters, expert_parameters = mlx_parameters(headers, config, modes)
    active = active_parameters(parameters, expert_parameters, moe,
                               family in policy.runtimes["mlx"].moe_architectures or family in ("qwen3_next", "qwen3_5_moe"))
    quant = next(iter(modes)) if len(modes) == 1 else "mixed-" + "-".join(sorted(modes))
    # An index is not used to fetch arbitrary paths; it must describe exactly the root tensors loaded.
    if "model.safetensors.index.json" in small:
        try:
            index = json.loads(small["model.safetensors.index.json"])["weight_map"]
        except (ValueError, KeyError, TypeError):
            raise Excluded("metadata_unreadable") from None
        weights = {s.rfilename for s in siblings if MLX_WEIGHTS.fullmatch(s.rfilename)}
        if not isinstance(index, dict) or set(index.values()) != weights:
            raise Excluded("metadata_unreadable")
        actual = {name: s.rfilename for s, header in zip(
            [s for s in siblings if MLX_WEIGHTS.fullmatch(s.rfilename)], headers)
                  for name in header if name != "__metadata__"}
        if index != actual:
            raise Excluded("metadata_unreadable")
    files = []
    for sibling in siblings:
        checksum = (sibling.lfs.sha256 if sibling.lfs is not None
                    else hashlib.sha256(small[sibling.rfilename]).hexdigest())
        if not re.fullmatch(r"[a-f0-9]{64}", checksum or ""):
            raise Excluded("metadata_unreadable")
        files.append({"path": sibling.rfilename, "source": url[sibling.rfilename],
                      "checksum": "sha256:" + checksum, "size_bytes": sibling.size})
    arch = architecture(family, shape, parameters, size_bytes, active)
    if moe[0] or expert_parameters or family in policy.runtimes["mlx"].moe_architectures or family in ("qwen3_next", "qwen3_5_moe"):
        arch["is_moe"] = True
    return {"model_id": model_id(info.id), "revision": info.sha, "format": "mlx", "quantization": quant,
            "size_bytes": size_bytes, "license": license_of(info), "gated": False,
            "source": TREE.format(repo=info.id, revision=info.sha),
            "checksum": digest({"repo": info.id, "revision": info.sha, "files": files}),
            "access_conditions": None, "support_evidence": [], "origin": "discovered",
            "architecture": arch,
            "hf": hf_block(info, fetched_at), "files": files,
            "generation_defaults": sampling(hub, info, family)}


def evaluate(hub, policy, model_format, repo, fetched_at):
    """Always return records/excluded lists; one malformed quant must not hide valid alternatives."""
    records, excluded, errors = [], [], []

    def reject(error, file=None):
        excluded.append({"repo": repo, "file": error.file or file, "reason": error.reason})

    try:
        info = hub.info(repo)
        if info.gated:
            raise Excluded("gated")
        if license_of(info) not in policy.licenses:
            raise Excluded("license_not_allowed")
        if not REPO.fullmatch(info.id or "") or not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
            raise Excluded("metadata_unreadable")
        artifacts = gguf_artifacts(info.siblings or [], policy.quantizations.gguf_default) if model_format == "gguf" else [(None, None)]
        if not artifacts:
            raise Excluded("no_allowed_quant")
        for quant, files in artifacts:
            file = files[0].rfilename if files else None
            try:
                raw = (gguf_record(hub, policy, info, fetched_at, quant, files) if files
                       else mlx_record(hub, policy, info, fetched_at))
                record = m.Model.model_validate(raw).model_dump()
                if any(previous["model_id"] == record["model_id"] for previous in records):
                    # Keep the original shortest-path artifact ID; disambiguate additional nested copies.
                    suffix = hashlib.sha256(record["source"].encode()).hexdigest()[:10]
                    record["model_id"] = record["model_id"][:117].rstrip("-") + "-" + suffix
                records.append(record)
            except Excluded as error:
                reject(error, file)
            except HubUnavailable as error:
                errors.append(str(error) or "hub_unavailable")
                if hub.deadline is not None and time.monotonic() >= hub.deadline:
                    break
            except (ValidationError, ValueError, TypeError, KeyError, OverflowError):
                reject(Excluded("metadata_unreadable"), file)
    except Excluded as error:
        reject(error)
    except HubUnavailable as error:
        errors.append(str(error) or "hub_unavailable")
    return {"records": records, "excluded": excluded, **({"errors": errors} if errors else {})}


def discover(hub, policy, model_format, query, limit, fetched_at):
    """Verify a bounded publisher sample; keep complete artifacts when other work fails."""
    publishers = policy.publishers[model_format]
    allowed = {publisher.lower() for publisher in publishers}
    listed, errors = [], []
    publisher, separator, name = query.partition("/")
    if separator and name and "/" not in name and publisher.lower() in allowed:
        listed = [ModelInfo(id=query)]
    else:
        with ThreadPoolExecutor(min(WORKERS, len(publishers))) as pool:
            futures = [(author, pool.submit(hub.search, author, model_format, query, limit))
                       for author in publishers]
            for author, future in futures:
                try:
                    listed.extend(future.result())
                except HubUnavailable as error:
                    errors.append(f"{author}: {str(error) or 'hub_unavailable'}")
    stubs = {}
    for stub in listed:
        if stub.id.split("/", 1)[0].lower() in allowed:
            stubs.setdefault(stub.id, stub)
    ordered = sorted(stubs.values(), key=lambda stub: (-(stub.downloads or 0), stub.id))
    found, excluded = [], []
    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(ordered), WORKERS):
            window = ordered[start:start + WORKERS]
            for stub, outcome in zip(window, pool.map(
                    lambda stub: evaluate(hub, policy, model_format, stub.id, fetched_at), window)):
                errors.extend(f"{stub.id}: {error}" for error in outcome.get("errors", []))
                found.extend(outcome["records"][:max(0, limit - len(found))])
                excluded.extend(outcome["excluded"])
            if len(found) >= limit or (hub.deadline is not None and time.monotonic() >= hub.deadline):
                break
    if errors and not found:
        raise HubUnavailable(errors[0])
    return {"records": found, "excluded": excluded, "errors": errors[:32]}


# ---------------------------------------------------------------- API

def payload(schema):
    async def checked(request: Request, actor: c.Actor):
        c.check_write(actor, "models")
        return await c.body(request, schema)
    return Annotated[dict, Depends(checked)]


Search = payload(m.DiscoveryCreate)
Selection = payload(m.DiscoveryImport)


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def estimates(found, report, context_length):
    """Per-record C8 estimates for the owner's capability report; None without a report."""
    if report is None:
        return [None] * len(found)
    return [estimate_record(record, report, context_length) for record in found]


@router.post("/model-discovery")
def search(actor: c.Actor, value: Search):
    report = None
    if value["report_id"] is not None:
        with c.transaction(actor) as connection:
            row = c.execute(connection, "SELECT report FROM capability_reports WHERE id=:id AND owner_id=:owner",
                            id=value["report_id"], owner=actor.user_id).first()
        if row is None:
            raise HTTPException(404, "Capability report not found")
        report = row[0]
    try:
        policy = load_policy()
    except ValueError:
        raise HTTPException(503, "Model discovery policy is unavailable") from None
    fetched_at = utc_now()
    try:
        outcome = discover(Hub(deadline_seconds=DISCOVERY_SECONDS), policy,
                           value["format"], value["query"], value["limit"], fetched_at)
    except HubUnavailable:
        raise HTTPException(502, {"message": "Hugging Face is unavailable",
                                  "details": [{"field": "", "code": "HF_UNAVAILABLE"}]}) from None
    discovery_id = "disc_" + uuid4().hex
    found = outcome["records"]
    stored = {"format": value["format"], "query": value["query"], "publishers": policy.publishers[value["format"]],
              "found": found, "excluded": outcome["excluded"], "fetched_at": fetched_at,
              "status": "partial" if outcome["errors"] else "completed", "errors": outcome["errors"]}
    with c.transaction(actor) as connection:
        c.execute(connection, "DELETE FROM model_discoveries WHERE expires_at<=clock_timestamp()")
        c.execute(connection, """INSERT INTO model_discoveries(id,owner_id,format,result,expires_at)
            VALUES (:id,:owner,:format,CAST(:result AS jsonb),clock_timestamp()+make_interval(secs=>:ttl))""",
                  id=discovery_id, owner=actor.user_id, format=value["format"], result=json.dumps(stored),
                  ttl=DISCOVERY_TTL.total_seconds())
        present = {row[0] for row in c.execute(connection, """SELECT checksum FROM model_revisions
            WHERE active AND checksum = ANY(:checksums)""", checksums=[r["checksum"] for r in found])}
    rated = estimates(found, report, value["context_length"])
    response = {"discovery_id": discovery_id, **stored,
                "found": [record | {"in_catalog": record["checksum"] in present, "estimate": estimate}
                          for record, estimate in zip(found, rated)]}
    return m.Discovery.model_validate(response).model_dump()


@router.post("/model-discovery/{discovery_id}/import")
def import_models(discovery_id: m.ID, request: Request, actor: c.Actor, value: Selection):
    with c.transaction(actor) as connection:
        row = c.execute(connection, """SELECT result FROM model_discoveries
            WHERE id=:id AND owner_id=:owner AND expires_at>clock_timestamp()""",
            id=discovery_id, owner=actor.user_id).first()
        if row is None:
            raise HTTPException(404, "Model discovery not found")
        records = {record["model_id"]: record for record in row[0]["found"]}
        missing = [{"field": f"/model_ids/{index}", "code": "NOT_IN_DISCOVERY"}
                   for index, identifier in enumerate(value["model_ids"]) if identifier not in records]
        if missing:
            raise HTTPException(400, {"message": "Model is not in this discovery", "details": missing})

        def operation():
            imported = []
            for identifier in value["model_ids"]:
                record = m.Model.model_validate(records[identifier]).model_dump()
                # The same file already in the catalog under another id (e.g. a curated model) is reused.
                existing = c.execute(connection, """SELECT model_id FROM model_revisions
                    WHERE active AND checksum=:checksum AND model_id<>:id ORDER BY model_id LIMIT 1""",
                    checksum=record["checksum"], id=identifier).scalar()
                # A newer discovery of an imported revision differs only in its hf counters/time.
                same = c.execute(connection, """SELECT checksum,size_bytes,source FROM model_revisions
                    WHERE model_id=:id AND revision=:rev""", id=identifier, rev=record["revision"]).first()
                if same is not None and tuple(same) != (record["checksum"], record["size_bytes"], record["source"]):
                    raise HTTPException(409, "Immutable catalog metadata differs")
                if existing is None and same is None:
                    c.register(connection, "models", record, reuse_existing_artifact=True)
                imported.append(identifier if same is not None else existing or identifier)
            return {"imported": imported}

        return c.replayable(connection, request, actor, value, 201, operation, catalog_scope=True)


# ---------------------------------------------------------------- policy derivation (operator CLI)

LLAMA_TABLE = re.compile(r"LLM_ARCH_NAMES\s*=\s*\{(.*?)\n\};", re.DOTALL)
LLAMA_NAME = re.compile(r'\{\s*(LLM_ARCH_[A-Z0-9_]+)\s*,\s*"([^"]+)"\s*\}')
LLAMA_PREDICATE = r"bool llm_arch_is_{}\(const llm_arch & arch\)\s*\{{(.*?)return true;"
MLX_MODEL = re.compile(r"^class Model\(", re.MULTILINE)
MLX_STATE_CACHE = re.compile(r"\b(ArraysCache|MambaCache)\b")
MLX_REMAP = re.compile(r"^MODEL_REMAPPING\s*=\s*\{(.*?)^\}", re.DOTALL | re.MULTILINE)
MLX_REMAP_ITEM = re.compile(r'^\s*"([^"]+)"\s*:\s*"([^"]+)"', re.MULTILINE)


def llama_architectures(source):
    """(names, {kind: names}) from llama.cpp src/llama-arch.cpp: every LLM_ARCH_NAMES name, and the names
    llm_arch_is_recurrent / _hybrid / _diffusion return true for (no KV-cache transformer estimate)."""
    table = LLAMA_TABLE.search(source)
    if table is None:
        raise ValueError("LLM_ARCH_NAMES not found")
    names = {enum: name for enum, name in LLAMA_NAME.findall(table.group(1)) if name != "(unknown)"}
    kinds = {}
    for kind in ("recurrent", "hybrid", "diffusion"):
        body = re.search(LLAMA_PREDICATE.format(kind), source, re.DOTALL)
        if body is None:
            raise ValueError(f"llm_arch_is_{kind} not found")
        kinds[kind] = sorted(names[enum] for enum in re.findall(r"case (LLM_ARCH_[A-Z0-9_]+):", body.group(1)))
    return sorted(names.values()), kinds


def mlx_architectures(models_dir, utils_source):
    """(model types, {kind: types}) mlx-lm loads: modules of mlx_lm/models defining `class Model(` plus
    MODEL_REMAPPING keys of mlx_lm/utils.py; recurrent_or_hybrid = modules keeping recurrent state
    (ArraysCache / MambaCache) and remapped types pointing at them."""
    modules = {path.stem: path.read_text(encoding="utf-8") for path in Path(models_dir).glob("*.py")
               if not path.stem.startswith("_")}
    names = {name for name, source in modules.items() if MLX_MODEL.search(source)}
    remap = MLX_REMAP.search(utils_source)
    if remap is None:
        raise ValueError("MODEL_REMAPPING not found")
    remapped = dict(MLX_REMAP_ITEM.findall(remap.group(1)))
    stateful = {name for name in names if MLX_STATE_CACHE.search(modules[name])}
    stateful |= {key for key, target in remapped.items() if target in stateful}
    return sorted(names | set(remapped)), {"recurrent_or_hybrid": sorted(stateful)}


def derive(policy_path, llama_arch, mlx_models, mlx_utils):
    """Rewrite the policy's architecture lists from the pinned sources. `moe_architectures` and
    `excluded_architectures.non_generative` stay as curated (each name must exist in the source); the
    other exclusion groups and `architectures` (everything else) are derived."""
    policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    derived = {"gguf": llama_architectures(Path(llama_arch).read_text(encoding="utf-8")),
               "mlx": mlx_architectures(mlx_models, Path(mlx_utils).read_text(encoding="utf-8"))}
    for key, (names, kinds) in derived.items():
        runtime = policy["runtimes"][key]
        curated = {"non_generative": runtime["excluded_architectures"].get("non_generative", [])}
        unknown = (set(runtime["moe_architectures"]) | set(curated["non_generative"])) - set(names)
        if unknown:
            raise ValueError(f"{key}: listed names not in the pinned source: {sorted(unknown)}")
        hybrids = set(runtime.get("hybrid_architectures", [])) & set(names)
        runtime["hybrid_architectures"] = sorted(hybrids)
        runtime["excluded_architectures"] = curated | {
            kind: [name for name in group if name not in hybrids] for kind, group in kinds.items()}
        held = set(runtime["moe_architectures"]) | hybrids | {name for group in runtime["excluded_architectures"].values()
                                                            for name in group}
        runtime["architectures"] = [name for name in names if name not in held]
    Path(policy_path).write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Derive the discovery policy architecture lists")
    parser.add_argument("policy")
    parser.add_argument("--llama-arch", required=True, help="llama.cpp src/llama-arch.cpp at the pinned tag")
    parser.add_argument("--mlx-models", required=True, help="mlx_lm/models of the pinned mlx-lm")
    parser.add_argument("--mlx-utils", required=True, help="mlx_lm/utils.py of the pinned mlx-lm")
    arguments = parser.parse_args()
    derive(arguments.policy, arguments.llama_arch, arguments.mlx_models, arguments.mlx_utils)
