"""Pinned HW contract mlx-model-manifests-v1: the per-file list an MLX model lease carries.

A catalog record of format "mlx" is dispatchable only when its (model_id, revision) has a manifest
whose canonical digest equals the record's checksum and whose files add up to its size; otherwise
it is never recommended, planned or leased (fail closed).
"""
import hashlib
import json

from jsonschema import Draft202012Validator, FormatChecker

from contract import ROOT
import models as m

VENDOR = ROOT / "vendor/mlx-model-manifests"
PAIRS_VENDOR = ROOT / "vendor/speculative-pairs"
RESOLVE = "https://huggingface.co/{repo}/resolve/{revision}/{path}"
TREE = "https://huggingface.co/{repo}/tree/{revision}"


def digest(entry):
    """sha256 of the canonical manifest entry: repo, revision and each file's path/checksum/size."""
    canonical = {"repo": entry["repo"], "revision": entry["revision"],
                 "files": [{"path": item["path"], "checksum": item["checksum"], "size_bytes": item["size_bytes"]}
                           for item in entry["files"]]}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def load(table=None):
    """{(model_id, revision): manifest entry}; an invalid or ambiguous table stops the import."""
    schema = json.loads((VENDOR / "mlx-model-manifests.schema.json").read_text(encoding="utf-8"))
    if table is None:
        table = json.loads((VENDOR / "mlx-model-manifests.json").read_text(encoding="utf-8"))
    if any(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(table)):
        raise ValueError("MLX model manifest table does not match its schema")
    manifests = {}
    for entry in table["manifests"]:
        key = (entry["model_id"], entry["revision"])
        files = [m.LeaseModelFile.model_validate(item).model_dump() for item in entry["files"]]
        if (key in manifests or not files or len({item["path"] for item in files}) != len(files)
                or any(item["source"] != RESOLVE.format(repo=entry["repo"], revision=entry["revision"],
                                                         path=item["path"]) for item in files)):
            raise ValueError("Invalid MLX model manifest")
        manifests[key] = entry | {"files": files}
    return manifests


MANIFESTS = load()


def files_for(record, manifests=None):
    """The lease `files` for one MLX catalog record, or None when no pinned manifest binds it."""
    entry = (MANIFESTS if manifests is None else manifests).get((record["model_id"], record["revision"]))
    if (entry is None or digest(entry) != record["checksum"]
            or sum(item["size_bytes"] for item in entry["files"]) != record["size_bytes"]
            or record["source"] != TREE.format(repo=entry["repo"], revision=entry["revision"])):
        return None
    return [dict(item) for item in entry["files"]]


def dispatchable(record):
    """GGUF records are single files; MLX records need a matching pinned manifest."""
    return record["format"] == "gguf" or (record["format"] == "mlx" and files_for(record) is not None)


def lease_model(record):
    """The Lease.model for one catalog row (model_id, revision, source, checksum, size_bytes, format,
    license, gated); raises ValueError when an MLX record has no matching manifest."""
    value = dict(record)
    if value.get("format") == "mlx":
        files = files_for(value)
        if files is None:
            raise ValueError("MLX model has no matching pinned manifest")
        value["files"] = files
    return m.LeaseModel.model_validate(value).model_dump()


# Files that define the vocabulary; a draft must share every one of them with the target (agent rule).
TOKENIZER_FILES = frozenset({"tokenizer.json", "vocab.json", "merges.txt", "tokenizer.model"})
LEASE_FIELDS = ("model_id", "revision", "source", "checksum", "size_bytes", "format", "license", "gated")


def tokenizer(record):
    """{path: checksum} of the tokenizer files of a manifest-bound MLX record, or None."""
    if record["format"] != "mlx" or files_for(record) is None:
        return None
    files = MANIFESTS[(record["model_id"], record["revision"])]["files"]
    return {item["path"]: item["checksum"] for item in files if item["path"] in TOKENIZER_FILES} or None


def load_pairs(table=None):
    """{draft_checksum: frozenset(target checksums)} from the pinned speculative-pairs-v1 table."""
    schema = json.loads((PAIRS_VENDOR / "speculative-pairs.schema.json").read_text(encoding="utf-8"))
    if table is None:
        table = json.loads((PAIRS_VENDOR / "speculative-pairs.json").read_text(encoding="utf-8"))
    if any(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(table)):
        raise ValueError("Speculative pair table does not match its schema")
    pairs = {}
    for entry in table["pairs"]:
        if entry["draft_checksum"] in pairs or entry["draft_checksum"] in entry["target_checksums"]:
            raise ValueError("Invalid speculative pair")
        pairs[entry["draft_checksum"]] = frozenset(entry["target_checksums"])
    return pairs


PAIRS = load_pairs()


def draft_problem(target, draft):
    """None when `draft` may speculate for `target`, else the fixed reason. Both share one format and
    differ; MLX pairs need pinned manifests with identical tokenizer files, GGUF pairs an entry in the
    pinned speculative-pairs table (draft checksum listed with the target checksum)."""
    if target["format"] != draft["format"] or target["format"] not in ("mlx", "gguf"):
        return "speculative_unsupported_format"
    if draft["model_id"] == target["model_id"] or draft["checksum"] == target["checksum"]:
        return "draft_is_target"
    if target["format"] == "gguf":
        return None if target["checksum"] in PAIRS.get(draft["checksum"], ()) else "draft_not_paired"
    expected = tokenizer(target)
    if expected is None or files_for(draft) is None:
        return "draft_model_unavailable"
    if tokenizer(draft) != expected:
        return "draft_tokenizer_mismatch"
    return None


def speculative_lease(target, draft, num_draft_tokens):
    """The Lease.speculative value for a validated pair; raises ValueError otherwise."""
    if draft_problem(target, draft) is not None:
        raise ValueError("draft model cannot speculate for this target")
    return m.LeaseSpeculative.model_validate({
        "draft_model": lease_model({key: draft[key] for key in LEASE_FIELDS}),
        "num_draft_tokens": num_draft_tokens}).model_dump()
