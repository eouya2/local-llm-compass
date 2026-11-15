"""Integrity-checked operator datasets, downloaded only under an assigned live training lease."""
import hashlib
import json
import os
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response
from starlette.exceptions import HTTPException

import catalog as c
from contract import ROOT
import models as m

router = APIRouter(prefix="/api/v1", include_in_schema=False)
FILES = frozenset({"train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"})
MANIFEST_SCHEMA = "compass-dataset-v1"


def dataset_dir():
    return Path(os.environ.get("DATASET_DIR") or ROOT.parent / "datasets")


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


def load_manifest(directory=None):
    """Validate metadata and the exact on-disk bytes before admitting a training job."""
    root = Path(directory or dataset_dir()).resolve()
    for child in sorted(root.glob("*/manifest.json")):
        if not child.resolve().is_relative_to(root):
            raise ValueError("Dataset manifest escapes the dataset directory")
        manifest = json.loads(child.read_bytes())
        if manifest.get("schema_version") != MANIFEST_SCHEMA:
            raise ValueError("Unsupported dataset schema")
        record = dataset_record(manifest)
        if child.parent.name != record.dataset_id or record.split != "train":
            raise ValueError("Dataset directory and training identity disagree")
        files = manifest["files"]
        if not {"train.jsonl", "valid.jsonl", "eval_prompts.json"} <= files.keys() or files.keys() - FILES:
            raise ValueError("Dataset file list is incomplete or unsupported")
        for name, entry in files.items():
            metadata = m.DatasetFile.model_validate({"path": name, **entry})
            path = (child.parent / name).resolve()
            if not path.is_relative_to(child.parent.resolve()):
                raise ValueError("Dataset file escapes its directory")
            content = path.read_bytes()
            if digest(content) != metadata.checksum or len(content) != metadata.size_bytes:
                raise ValueError("Dataset file fails integrity validation")
            if name.endswith(".jsonl"):
                validate_rows(content, record.format)
        if record.checksum != files["train.jsonl"]["checksum"]:
            raise ValueError("Dataset checksum does not bind the training file")
        yield manifest


def dataset_record(manifest):
    return m.Dataset.model_validate({key: manifest[key] for key in
                                    ("dataset_id", "revision", "format", "checksum", "license", "source", "split")})


def dataset_manifest(dataset):
    """Return immutable integrity metadata, including a digest of the served manifest bytes."""
    for manifest in load_manifest():
        if dataset_record(manifest).model_dump() == dataset:
            content = (dataset_dir() / dataset["dataset_id"] / "manifest.json").read_bytes()
            if json.loads(content) != manifest:
                raise ValueError("Dataset manifest changed during admission")
            return m.DatasetManifest.model_validate({
                "manifest_checksum": digest(content), "manifest_size_bytes": len(content),
                "files": [{"path": name, **entry} for name, entry in sorted(manifest["files"].items())],
            }).model_dump()
    raise ValueError("Dataset revision is not available for runner download")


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
        root = dataset_dir().resolve()
        path = (root / job["dataset_id"] / name).resolve()
        if not path.is_relative_to(root):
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
