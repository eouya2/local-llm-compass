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
