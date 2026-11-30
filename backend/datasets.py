"""Integrity-checked datasets, downloaded only under an assigned live training lease.

Operator examples are read from DATASET_DIR (read-only, one served revision per id). An owner's own
chat JSONL is validated, split and written by the server under DATASET_UPLOAD_DIR/<dataset_id>/<revision>.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from artifact_store import sync_directory
import catalog as c
from contract import ROOT
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
FILES = frozenset({"train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"})
MANIFEST_SCHEMA = "compass-dataset-v1"
UPLOAD_FORMAT = "jsonl-chat-v1"
# The agent downloads each dataset file in one bounded read (compass_agent.connection.fetch_dataset_file).
RUNNER_FILE_BYTES = 1024 * 1024
MIN_UPLOAD_ROWS = 8
EVAL_ITEMS = 8
# compass_agent.training.download_dataset accepts evaluation prompts up to this length.
EVAL_PROMPT_CHARS = 4096
# An owner's file claims no license and no public origin; `.invalid` never resolves (RFC 2606).
UPLOAD_LICENSE = "LicenseRef-owner-upload"
UPLOAD_SOURCE = "https://compass.invalid/owner-upload"
# str.splitlines() (validate_rows) also breaks on these; JSON allows them unescaped inside strings.
LINE_BREAKS = ("\x85", "\u2028", "\u2029")


def dataset_dir():
    return Path(os.environ.get("DATASET_DIR") or ROOT.parent / "datasets")


def upload_dir():
    """Writable root of owner uploads; None when this server stores none."""
    value = os.environ.get("DATASET_UPLOAD_DIR")
    return Path(value) if value else None


def digest(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def validate_rows(content, dataset_format):
    """The declared wire format selects one schema; text and chat rows are never aliases."""
    row_type = {"jsonl-text-v1": m.TrainingRow, "jsonl-chat-v1": m.ChatTrainingRow}[dataset_format]
    lines = content.decode("utf-8").splitlines()
    if not lines:
        raise ValueError("Dataset split must contain at least one training row")
    for line in lines:
        row_type.model_validate_json(line)


def verified_manifest(path):
    """Validate one manifest's metadata and the exact on-disk bytes beside it."""
    manifest = json.loads(path.read_bytes())
    if manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise ValueError("Unsupported dataset schema")
    record = dataset_record(manifest)
    if record.split != "train":
        raise ValueError("Dataset manifest is not a training identity")
    files = manifest["files"]
    if not {"train.jsonl", "valid.jsonl", "eval_prompts.json"} <= files.keys() or files.keys() - FILES:
        raise ValueError("Dataset file list is incomplete or unsupported")
    folder = path.parent.resolve()
    for name, entry in files.items():
        metadata = m.DatasetFile.model_validate({"path": name, **entry})
        target = (folder / name).resolve()
        if not target.is_relative_to(folder):
            raise ValueError("Dataset file escapes its directory")
        content = target.read_bytes()
        if digest(content) != metadata.checksum or len(content) != metadata.size_bytes:
            raise ValueError("Dataset file fails integrity validation")
        if name.endswith(".jsonl"):
            validate_rows(content, record.format)
    if record.checksum != files["train.jsonl"]["checksum"]:
        raise ValueError("Dataset checksum does not bind the training file")
    return manifest


def load_manifest(directory=None):
    """Validate every operator dataset before admitting a training job."""
    root = Path(directory or dataset_dir()).resolve()
    for child in sorted(root.glob("*/manifest.json")):
        if not child.resolve().is_relative_to(root):
            raise ValueError("Dataset manifest escapes the dataset directory")
        manifest = verified_manifest(child)
        if child.parent.name != manifest["dataset_id"]:
            raise ValueError("Dataset directory and training identity disagree")
        yield manifest


def dataset_record(manifest):
    return m.Dataset.model_validate({key: manifest[key] for key in
                                    ("dataset_id", "revision", "format", "checksum", "license", "source", "split")})


def upload_identity(manifest):
    """(dataset_id, revision) of an upload manifest.

    The id embeds the revision, so the revision is the canonical digest of datasets/README.ko.md over
    every manifest field except the three derived from it (`revision`, `dataset_id`, `source`).
    """
    body = {key: value for key, value in manifest.items() if key not in ("dataset_id", "revision", "source")}
    revision = hashlib.sha256(c.canonical(body)).hexdigest()[:40]
    label = re.sub(r"[^a-z0-9]+", "-", str(body.get("name", "")).lower()).strip("-")[:32].strip("-") or "dataset"
    return f"own-{label}-{revision[:8]}", revision


def uploaded_manifest(dataset_id, revision):
    """(directory, manifest) of a stored upload after re-verifying its bytes and derived identity;
    None when this revision is not an upload."""
    root = upload_dir()
    if root is None or not (root / dataset_id / revision).is_dir():
        return None
    directory = root / dataset_id / revision
    if not (directory / "manifest.json").resolve().is_relative_to(root.resolve()):
        raise ValueError("Dataset manifest escapes the upload directory")
    manifest = verified_manifest(directory / "manifest.json")
    if (manifest["dataset_id"], manifest["revision"]) != (dataset_id, revision) or upload_identity(manifest) != (
            dataset_id, revision):
        raise ValueError("Uploaded dataset directory and identity disagree")
    return directory, manifest


def dataset_manifest(dataset):
    """Return immutable integrity metadata, including a digest of the served manifest bytes."""
    upload = uploaded_manifest(dataset["dataset_id"], dataset["revision"])
    stored = [upload] if upload is not None else (
        (dataset_dir() / manifest["dataset_id"], manifest) for manifest in load_manifest())
    for directory, manifest in stored:
        if dataset_record(manifest).model_dump() == dataset:
            content = (directory / "manifest.json").read_bytes()
            if json.loads(content) != manifest:
                raise ValueError("Dataset manifest changed during admission")
            return m.DatasetManifest.model_validate({
                "manifest_checksum": digest(content), "manifest_size_bytes": len(content),
                "files": [{"path": name, **entry} for name, entry in sorted(manifest["files"].items())],
            }).model_dump()
    raise ValueError("Dataset revision is not available for runner download")


def is_owner_upload(connection, owner_id, dataset):
    """Whether this catalog dataset is the owner's own stored chat upload, bytes re-verified."""
    owned = c.execute(connection, "SELECT 1 FROM datasets WHERE id=:id AND owner_id=:owner AND visibility='private'",
                      id=dataset["dataset_id"], owner=owner_id).first()
    if owned is None or dataset["format"] != UPLOAD_FORMAT:
        return False
    try:
        stored = uploaded_manifest(dataset["dataset_id"], dataset["revision"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return stored is not None and dataset_record(stored[1]).model_dump() == dataset


def provision_datasets(connection):
    """Only the revision actually served from disk stays active; retain immutable history."""
    records = []
    for manifest in load_manifest():
        dataset = dataset_record(manifest).model_dump()
        records.append(c.register(connection, "datasets", dataset))
        c.execute(connection, "UPDATE dataset_revisions SET active=false "
                  "WHERE dataset_id=:id AND revision<>:revision",
                  id=dataset["dataset_id"], revision=dataset["revision"])
    return records


def chat_rows(content):
    """(row, canonical line) per non-blank line; 422 names the first line that is not a chat row."""
    rows = []
    for number, line in enumerate(content.removeprefix("\ufeff").split("\n"), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            raise HTTPException(422, f"Line {number} is not valid JSON") from None
        try:
            row = m.ChatTrainingRow.model_validate(value).model_dump()
            text = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            for character in LINE_BREAKS:
                text = text.replace(character, f"\\u{ord(character):04x}")
            rows.append((row, text.encode("utf-8")))
        except ValueError:
            raise HTTPException(422, f"Line {number} is not a chat row: messages need user and assistant turns "
                                     "with text content, ending with an assistant answer") from None
    return rows


def build_upload(owner_id, name, content):
    """(manifest, files) of an upload, or 422.

    Deterministic: the last max(2, min(64, rows // 10)) rows validate and test, the rest train, and the
    first user message of up to EVAL_ITEMS validation rows becomes a keyword-less evaluation prompt.
    """
    name = " ".join(name.split())
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise HTTPException(422, "Dataset name must be 1 to 64 printable characters")
    rows = chat_rows(content)
    if len(rows) < MIN_UPLOAD_ROWS:
        raise HTTPException(422, f"At least {MIN_UPLOAD_ROWS} chat rows are required")
    held = max(2, min(64, len(rows) // 10))
    train, valid = rows[:-held], rows[-held:]
    questions = (next(message["content"] for message in row["messages"] if message["role"] == "user")
                 for row, _ in valid)
    prompts = [{"prompt": question, "expect": []} for question in questions
               if len(question) <= EVAL_PROMPT_CHARS][:EVAL_ITEMS]
    if not prompts:
        raise HTTPException(422, f"None of the last {held} rows (the validation split) has a first user message "
                                 f"of at most {EVAL_PROMPT_CHARS} characters to evaluate with")
    held_out = b"".join(line + b"\n" for _, line in valid)
    files = {"train.jsonl": b"".join(line + b"\n" for _, line in train), "valid.jsonl": held_out,
             "test.jsonl": held_out,
             "eval_prompts.json": json.dumps(prompts, ensure_ascii=False).encode("utf-8") + b"\n"}
    for file_name, data in files.items():
        if len(data) > RUNNER_FILE_BYTES:
            raise HTTPException(422, f"{file_name} would be {len(data)} bytes; the runner downloads at most "
                                     f"{RUNNER_FILE_BYTES} bytes per dataset file")
    body = {
        "schema_version": MANIFEST_SCHEMA, "format": UPLOAD_FORMAT, "license": UPLOAD_LICENSE, "split": "train",
        "provenance": "uploaded by its owner; private to that owner; no license or public source is declared",
        "owner": owner_id, "name": name,
        "eval": {"file": "eval_prompts.json", "items": len(prompts),
                 "metric": "validation prompt answers before/after (greedy); no expected keywords"},
        "rows": {"train": len(train), "valid": held, "test": held},
        "files": {file_name: {"checksum": digest(data), "size_bytes": len(data)} for file_name, data in files.items()},
        "checksum": digest(files["train.jsonl"]),
    }
    dataset_id, revision = upload_identity(body)
    manifest = body | {"dataset_id": dataset_id, "revision": revision, "source": f"{UPLOAD_SOURCE}/{dataset_id}"}
    raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    return manifest, files | {"manifest.json": raw}


def register_upload(connection, actor, manifest):
    # One shared license row for every upload, never an uploader's dataset URL.
    c.execute(connection, "INSERT INTO licenses(id,source) VALUES (:id,:source) ON CONFLICT DO NOTHING",
              id=UPLOAD_LICENSE, source=UPLOAD_SOURCE)
    record = c.register(connection, "datasets", dataset_record(manifest).model_dump(), owner_id=actor.user_id)
    if not record["active"]:
        raise HTTPException(409, "This uploaded dataset revision was deactivated; upload it under another name")
    return record


def publish(manifest, files):
    """Rename a fully written, fsynced staging directory into place: the revision appears whole or not at all.

    Called after the catalog row is written in the caller's transaction, under its dataset row lock. If
    that transaction then fails to commit, the complete directory stays unreferenced by the catalog and
    the next identical upload adopts it.
    """
    root = upload_dir()
    final = root / manifest["dataset_id"] / manifest["revision"]
    try:
        if final.is_dir():
            stored = uploaded_manifest(manifest["dataset_id"], manifest["revision"])
            if stored is None or stored[1] != manifest:
                raise ValueError("Stored upload differs from its identity")
            return
        final.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=root))
        try:
            for name, data in files.items():
                descriptor = os.open(staging / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    view = memoryview(data)
                    while view:
                        view = view[os.write(descriptor, view):]
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            sync_directory(staging)
            os.rename(staging, final)
            sync_directory(final.parent)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "Dataset upload storage is unavailable") from None


async def upload_body(request: Request, actor: c.Actor):
    if actor.role != "user":
        raise HTTPException(403, "Caller role is not allowed")
    return await c.body(request, m.DatasetUpload)


UploadPayload = Annotated[dict, Depends(upload_body)]


@router.post("/datasets/upload")
def upload_dataset(request: Request, actor: c.Actor, value: UploadPayload):
    if upload_dir() is None:
        raise HTTPException(503, "Dataset upload storage is not configured")
    manifest, files = build_upload(actor.user_id, value["name"], value["content"])
    with c.transaction(actor) as connection:
        def store():
            record = register_upload(connection, actor, manifest)
            publish(manifest, files)
            return m.DatasetUploaded.model_validate({
                "dataset": record, "rows": manifest["rows"], "eval_items": manifest["eval"]["items"]}).model_dump()

        return c.replayable(connection, request, actor, value, 201, store)


@router.get("/jobs/{job_id}/dataset/files/{name}")
def dataset_file(job_id: m.ID, name: str, lease_id: m.ID, actor: c.Actor):
    from job_control import RUNNER_ROLES, assigned_job, require_live_lease

    with c.transaction(actor, roles=RUNNER_ROLES) as connection:
        job, lease = assigned_job(connection, actor, job_id, lease_id)
        require_live_lease(connection, lease)
        if job["configuration"]["workload"] == "inference" or job["status"] not in ("queued", "running") or job["cancel_requested"]:
            raise HTTPException(409, "Job does not accept dataset downloads")
        snapshot = job["dataset_manifest"]
        if snapshot is None:
            raise HTTPException(409, "Job has no pinned dataset manifest")
        entries = {entry["path"]: entry for entry in snapshot["files"]}
        entries["manifest.json"] = {"checksum": snapshot["manifest_checksum"],
                                    "size_bytes": snapshot["manifest_size_bytes"]}
        if name not in entries:
            raise HTTPException(404, "Dataset file not found")
        # An upload keeps every revision in its own directory; the operator root serves one per id.
        root = upload_dir()
        folder = None if root is None else root / job["dataset_id"] / job["dataset_revision"]
        if folder is None or not folder.is_dir():
            root = dataset_dir()
            folder = root / job["dataset_id"]
        path = (folder / name).resolve()
        if not path.is_relative_to(root.resolve()):
            raise HTTPException(404, "Dataset file not found")
        try:
            content = path.read_bytes()
        except OSError:
            raise HTTPException(409, "Pinned dataset file is unavailable") from None
        entry = entries[name]
        if len(content) != entry["size_bytes"] or digest(content) != entry["checksum"]:
            raise HTTPException(409, "Pinned dataset file has changed")
        return Response(content, media_type="application/octet-stream", headers={"X-Checksum": entry["checksum"]})


if __name__ == "__main__":
    with c.db_transaction() as connection:
        records = provision_datasets(connection)
    print(f"Provisioned dataset revisions: {len(records)}")
