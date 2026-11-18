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
WORKERS = 8
FIRST_CHUNK = 4 * 1024 * 1024  # most GGUF metadata (vocabulary included) fits in one or two reads
HEADER_CAP = 16 * 1024 * 1024  # GGUF metadata + tensor infos / one safetensors header
SAFETENSORS_FIRST = 256 * 1024
SMALL_FILE_CAP = 16 * 1024 * 1024  # non-LFS files downloaded to hash (config, tokenizer, vocab)
MAX_MLX_FILES = 64  # LeaseModel.files limit
PATH = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
SPLIT = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.IGNORECASE)
MLX_QUANT = re.compile(r"-(4|8)bit$", re.IGNORECASE)
# MLX snapshot files the runtime reads; README/LICENSE/images/custom code stay out of the lease.
MLX_SUFFIXES = (".safetensors", ".json", ".jinja", ".txt", ".model", ".tiktoken")
MLX_SKIP = re.compile(r"(^|/)(README|LICENSE|NOTICE|USE_POLICY)[^/]*$", re.IGNORECASE)
REASONS = ("license_not_allowed", "gated", "architecture_unsupported", "moe_not_estimated",
           "split_gguf_unsupported", "no_allowed_quant", "no_chat_template", "too_large", "metadata_unreadable")

# Tests replace this with an httpx2.MockTransport serving recorded responses (then close the session).
TRANSPORT = None


def client_factory():
    return httpx2.Client(transport=TRANSPORT, follow_redirects=True, timeout=httpx2.Timeout(TIMEOUT_SECONDS))


set_client_factory(client_factory)


class HubUnavailable(Exception):
    """Network or Hugging Face API failure: the whole discovery fails (502 HF_UNAVAILABLE)."""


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


class Quantizations(Strict):
    gguf_default: Annotated[list[Name], Field(min_length=1)]
    gguf_small: Annotated[list[Name], Field(min_length=1)]
    mlx_default: Literal["4bit", "8bit"]
    mlx_small: Literal["4bit", "8bit"]
    small_model_parameters: Annotated[int, Field(gt=0)]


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
        if set(runtime.architectures) & (set(runtime.moe_architectures) | excluded):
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

    def search(self, author, model_format, query, limit, sort="downloads"):
        self.check_deadline()
        try:
            if self.deadline is not None:
                # list_models uses retry/backoff pagination, which can exceed an interactive deadline.
                # A single bounded public API page still uses HF's ModelInfo metadata representation.
                params = {"search": query or "", "filter": model_format,
                          "pipeline_tag": "text-generation", "sort": sort, "direction": -1, "limit": limit}
                if author is not None:
                    params["author"] = author
                response = get_session().get(f"{HF}/api/models", params=params,
                    headers=build_hf_headers(token=self.token), timeout=self.timeout())
                response.raise_for_status()
                return [ModelInfo(**item) for item in response.json()]
            return list(self.api.list_models(author=author, search=query or None, filter=model_format,
                                             pipeline_tag="text-generation", sort=sort, limit=limit,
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


def parse_gguf(reader):
    """(metadata, parameters): GGUF v2/v3 key/values (vocabularies skipped) and the total element
    count of all tensors described in the header."""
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
        (kind,) = reader.unpack("I")
        metadata[key] = gguf_value(reader, kind)
    parameters = 0
    for _ in range(tensors):
        gguf_string(reader, 65536)
        (dimensions,) = reader.unpack("I")
        if not 1 <= dimensions <= 8:
            raise Excluded("metadata_unreadable")
        parameters += math.prod(reader.unpack(f"{dimensions}Q"))
        reader.unpack("IQ")  # tensor type, data offset
    return metadata, parameters


def uniform(value):
    """A per-layer array with one value (or a scalar) as that int; None when layers differ."""
    if isinstance(value, tuple):
        return value[0] if value and len(set(value)) == 1 else None
    return value


def gguf_shape(metadata):
    """(family, shape dict, experts, recurrent, has_template) from GGUF metadata."""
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
    experts = metadata.get(prefix + "expert_count") or 0
    recurrent = kv_heads is None or any(key.startswith(prefix + part) for key in metadata
                                        for part in ("ssm.", "wkv.", "shortconv.", "full_attention_interval"))
    shape = {"layers": metadata.get(prefix + "block_count"), "kv_heads": kv_heads, "head_dim": head_dim,
             "context_length": metadata.get(prefix + "context_length")}
    return family, shape, experts, recurrent, bool(metadata.get("tokenizer.chat_template"))


# ---------------------------------------------------------------- MLX

def mlx_shape(config):
    """(family, shape dict, experts, recurrent) from an MLX config.json (text_config merged in)."""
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
    layer_types = merged.get("layer_types")
    recurrent = (not isinstance(kv_heads, int)
                 or (isinstance(layer_types, list)
                     and any(kind not in ("full_attention", "sliding_attention") for kind in layer_types))
                 or any(key in merged for key in ("full_attention_interval", "linear_num_value_heads",
                                                  "ssm_state_size", "mamba_d_state", "attn_layer_indices")))
    shape = {"layers": merged.get("num_hidden_layers"), "kv_heads": kv_heads, "head_dim": head_dim,
             "context_length": context}
    return family, shape, experts, recurrent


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


def mlx_parameters(headers, config):
    """Unquantized element count: packed uint32 weights unpacked with their bits (per-layer override
    first), quantization scales/biases excluded, every other tensor counted as stored."""
    quantization = config.get("quantization") or config.get("quantization_config") or {}
    tensors = {name: value for header in headers for name, value in header.items() if name != "__metadata__"}
    total = 0
    for name, tensor in tensors.items():
        if not isinstance(tensor, dict) or not isinstance(tensor.get("shape"), list):
            raise Excluded("metadata_unreadable")
        base, _, leaf = name.rpartition(".")
        quantized = base + ".scales" in tensors
        if quantized and leaf in ("scales", "biases"):
            continue
        count = math.prod(tensor["shape"])
        if quantized and tensor.get("dtype") == "U32":
            override = quantization.get(base) if isinstance(quantization.get(base), dict) else {}
            bits = override.get("bits", quantization.get("bits"))
            if not isinstance(bits, int) or not 1 <= bits <= 16:
                raise Excluded("metadata_unreadable")
            count = count * 32 // bits
        total += count
    return total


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


def gguf_choice(siblings, order, known):
    """The single-file GGUF of the first preferred quant present, else the exclusion reason."""
    candidates = {}
    for sibling in siblings:
        path = sibling.rfilename
        base = path.rsplit("/", 1)[-1].lower()
        if not base.endswith(".gguf") or "mmproj" in base or "imatrix" in base:
            continue
        quant = gguf_quant(path, known)
        if quant is not None:
            candidates.setdefault(quant, []).append(sibling)
    for quant in order:
        singles = sorted((s for s in candidates.get(quant, []) if not SPLIT.search(s.rfilename)),
                         key=lambda s: (len(s.rfilename), s.rfilename))
        if singles:
            return quant, singles[0]
    if any(candidates.get(quant) for quant in order):
        raise Excluded("split_gguf_unsupported")
    raise Excluded("no_allowed_quant")


def architecture(family, shape, parameters, size_bytes):
    if not all(isinstance(shape[key], int) and shape[key] > 0 for key in shape) or parameters <= 0:
        raise Excluded("metadata_unreadable")
    return {"family": family, "parameters": parameters, **shape,
            "bits_per_weight": round(size_bytes * 8 / parameters, 4)}


def classify(runtime, family, experts, recurrent):
    if family in runtime.moe_architectures or experts > 0:
        raise Excluded("moe_not_estimated")
    if family not in runtime.architectures or recurrent:
        raise Excluded("architecture_unsupported")


def hf_block(info, fetched_at):
    return {"repo": info.id, "url": f"{HF}/{info.id}", "downloads": int(info.downloads or 0),
            "likes": int(info.likes or 0), "fetched_at": fetched_at}


def gguf_header(hub, url):
    return parse_gguf(Ranged(lambda start, end: hub.read(url, start, end), FIRST_CHUNK, HEADER_CAP))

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


def gguf_record(hub, policy, info, fetched_at):
    quantizations = policy.quantizations
    known = set(quantizations.gguf_default) | set(quantizations.gguf_small)
    quant, sibling = gguf_choice(info.siblings or [], quantizations.gguf_default, known)

    def examine(sibling):
        if sibling.lfs is None or not re.fullmatch(r"[a-f0-9]{64}", sibling.lfs.sha256 or ""):
            raise Excluded("metadata_unreadable", sibling.rfilename)
        if sibling.lfs.size > policy.max_artifact_bytes:
            raise Excluded("too_large", sibling.rfilename)
        if not PATH.fullmatch(sibling.rfilename):
            raise Excluded("metadata_unreadable", sibling.rfilename)
        try:
            return gguf_header(hub, RESOLVE.format(repo=info.id, revision=info.sha, path=sibling.rfilename))
        except Excluded as error:
            raise Excluded(error.reason, sibling.rfilename) from None

    metadata, parameters = examine(sibling)
    if parameters < quantizations.small_model_parameters:
        small_quant, small = gguf_choice(info.siblings or [], quantizations.gguf_small, known)
        if small.rfilename != sibling.rfilename:
            quant, sibling = small_quant, small
            metadata, parameters = examine(sibling)
    try:
        family, shape, experts, recurrent, template = gguf_shape(metadata)
        classify(policy.runtimes["gguf"], family, experts, recurrent)
        if not template:
            raise Excluded("no_chat_template")
        arch = architecture(family, shape, parameters, sibling.lfs.size)
    except Excluded as error:
        raise Excluded(error.reason, sibling.rfilename) from None
    stem = sibling.rfilename.rsplit("/", 1)[-1][: -len(".gguf")]
    return {"model_id": model_id(info.id, stem), "revision": info.sha, "format": "gguf", "quantization": quant,
            "size_bytes": sibling.lfs.size, "license": license_of(info), "gated": False,
            "source": RESOLVE.format(repo=info.id, revision=info.sha, path=sibling.rfilename),
            "checksum": "sha256:" + sibling.lfs.sha256, "access_conditions": None, "support_evidence": [],
            "origin": "discovered", "architecture": arch, "hf": hf_block(info, fetched_at), "files": None,
            "generation_defaults": sampling(hub, info, family)}


def download(hub, url, size):
    if size > SMALL_FILE_CAP:
        raise Excluded("metadata_unreadable")
    content = hub.read(url, 0, size - 1) if size else b""
    if len(content) != size:
        raise Excluded("metadata_unreadable")
    return content


def mlx_files(siblings):
    """The snapshot files an MLX lease carries (runtime files only), sorted by path."""
    return sorted((s for s in siblings or []
                   if s.rfilename.lower().endswith(MLX_SUFFIXES) and not MLX_SKIP.search(s.rfilename)),
                  key=lambda s: s.rfilename)


def mlx_record(hub, policy, info, fetched_at):
    name_quant = MLX_QUANT.search(info.id.split("/", 1)[1])
    if name_quant is None:
        raise Excluded("no_allowed_quant")
    siblings = mlx_files(info.siblings)
    paths = {s.rfilename for s in siblings}
    if (not siblings or len(siblings) > MAX_MLX_FILES or "config.json" not in paths
            or not any(path.endswith(".safetensors") for path in paths)
            or any(not PATH.fullmatch(s.rfilename) or not s.size for s in siblings)):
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
    family, shape, experts, recurrent = mlx_shape(config)
    classify(policy.runtimes["mlx"], family, experts, recurrent)
    # Reject unsupported architectures before fetching multi-megabyte tokenizer files to hash.
    small = {"config.json": config_bytes}
    small.update({s.rfilename: download(hub, url[s.rfilename], s.size)
                  for s in siblings if s.lfs is None and s.rfilename != "config.json"})
    try:
        tokenizer = json.loads(small["tokenizer_config.json"]) if "tokenizer_config.json" in small else {}
    except ValueError:
        raise Excluded("metadata_unreadable") from None
    if not isinstance(tokenizer, dict):
        raise Excluded("metadata_unreadable")
    if not ({"chat_template.jinja", "chat_template.json"} & paths or tokenizer.get("chat_template")):
        raise Excluded("no_chat_template")
    headers = [safetensors_header(Ranged(lambda start, end, path=s.rfilename: hub.read(url[path], start, end),
                                         SAFETENSORS_FIRST, HEADER_CAP))
               for s in siblings if s.rfilename.endswith(".safetensors")]
    parameters = mlx_parameters(headers, config)
    quantizations = policy.quantizations
    expected = quantizations.mlx_small if parameters < quantizations.small_model_parameters else quantizations.mlx_default
    quant = name_quant.group(1) + "bit"
    if quant != expected:
        raise Excluded("no_allowed_quant")
    if (config.get("quantization") or {}).get("bits") != int(name_quant.group(1)):
        raise Excluded("metadata_unreadable")
    files = []
    for sibling in siblings:
        checksum = (sibling.lfs.sha256 if sibling.lfs is not None
                    else hashlib.sha256(small[sibling.rfilename]).hexdigest())
        if not re.fullmatch(r"[a-f0-9]{64}", checksum or ""):
            raise Excluded("metadata_unreadable")
        files.append({"path": sibling.rfilename, "source": url[sibling.rfilename],
                      "checksum": "sha256:" + checksum, "size_bytes": sibling.size})
    return {"model_id": model_id(info.id), "revision": info.sha, "format": "mlx", "quantization": quant,
            "size_bytes": size_bytes, "license": license_of(info), "gated": False,
            "source": TREE.format(repo=info.id, revision=info.sha),
            "checksum": digest({"repo": info.id, "revision": info.sha, "files": files}),
            "access_conditions": None, "support_evidence": [], "origin": "discovered",
            "architecture": architecture(family, shape, parameters, size_bytes),
            "hf": hf_block(info, fetched_at), "files": files,
            "generation_defaults": sampling(hub, info, family)}


def evaluate(hub, policy, model_format, repo, fetched_at):
    """{"record": Model} or {"excluded": {"repo", "file", "reason"}} for one repo."""
    try:
        info = hub.info(repo)
        if info.gated:
            raise Excluded("gated")
        if license_of(info) not in policy.licenses:
            raise Excluded("license_not_allowed")
        if not REPO.fullmatch(info.id or "") or not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
            raise Excluded("metadata_unreadable")
        build = gguf_record if model_format == "gguf" else mlx_record
        record = m.Model.model_validate(build(hub, policy, info, fetched_at)).model_dump()
        return {"record": record}
    except Excluded as error:
        return {"excluded": {"repo": repo, "file": error.file, "reason": error.reason}}
    except ValidationError:
        return {"excluded": {"repo": repo, "file": None, "reason": "metadata_unreadable"}}


def discover(hub, policy, model_format, query, limit, fetched_at):
    """(found records, exclusions) over every allowed publisher's repos, most downloaded first,
    until `limit` records are found. HubUnavailable aborts the whole search."""
    publishers = policy.publishers[model_format]
    with ThreadPoolExecutor(min(WORKERS, len(publishers))) as pool:
        listed = list(pool.map(lambda author: hub.search(author, model_format, query, limit), publishers))
    stubs = {}
    for batch in listed:
        for stub in batch:
            if stub.id.split("/", 1)[0].lower() in {p.lower() for p in publishers}:
                stubs.setdefault(stub.id, stub)
    ordered = sorted(stubs.values(), key=lambda stub: (-(stub.downloads or 0), stub.id))
    found, excluded = [], []
    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(ordered), WORKERS):
            window = ordered[start:start + WORKERS]
            for outcome in pool.map(lambda stub: evaluate(hub, policy, model_format, stub.id, fetched_at), window):
                if len(found) >= limit:
                    break
                if "record" in outcome:
                    found.append(outcome["record"])
                else:
                    excluded.append(outcome["excluded"])
            if len(found) >= limit:
                break
    return found, excluded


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
        found, excluded = discover(Hub(), policy, value["format"], value["query"], value["limit"], fetched_at)
    except HubUnavailable:
        raise HTTPException(502, {"message": "Hugging Face is unavailable",
                                  "details": [{"field": "", "code": "HF_UNAVAILABLE"}]}) from None
    discovery_id = "disc_" + uuid4().hex
    stored = {"format": value["format"], "query": value["query"], "publishers": policy.publishers[value["format"]],
              "found": found, "excluded": excluded, "fetched_at": fetched_at}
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
                    c.register(connection, "models", record)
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
        runtime["excluded_architectures"] = curated | kinds
        held = set(runtime["moe_architectures"]) | {name for group in runtime["excluded_architectures"].values()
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
