"""Explicit operator-only provisioning of the synthetic dataset or demo model catalog."""
import argparse
import hashlib
import json

import database
from catalog import execute, register
from contract import ROOT
from model_manifests import dispatchable
from models import Model
from validation import validate_payload


def load_example(directory=ROOT / "examples"):
    manifest = json.loads((directory / "catalog-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "catalog-example-v1" or manifest.get("provenance") != "synthetic-example":
        raise ValueError("Invalid example manifest")
    dataset = manifest["dataset"]
    if validate_payload("Dataset", dataset):
        raise ValueError("Invalid example metadata")
    path = (directory / manifest["file"]).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("Example file must stay inside the example directory")
    content = path.read_bytes()
    if "sha256:" + hashlib.sha256(content).hexdigest() != dataset["checksum"]:
        raise ValueError("Example checksum mismatch")
    rows = content.decode("utf-8").splitlines()
    if not rows or len(rows) != manifest["rows"]:
        raise ValueError("Invalid example row count")
    for row in rows:
        if validate_payload("TrainingRow", json.loads(row)):
            raise ValueError("Invalid example text row")
    return dataset


def provision_example(connection, *, deactivate=False):
    dataset = load_example()
    value = register(connection, "datasets", dataset)
    if deactivate:
        execute(connection, "UPDATE dataset_revisions SET active=false WHERE dataset_id=:id AND revision=:rev", id=dataset["dataset_id"], rev=dataset["revision"])
        value["active"] = False
    return value


def load_demo_models():
    raw = json.loads((ROOT / "examples/demo-models.json").read_text(encoding="utf-8"))
    if not raw or any(validate_payload("Model", model) for model in raw):
        raise ValueError("Invalid demo model metadata")
    # Curated records (no `origin`) with every optional catalog field at its default.
    models = [Model.model_validate(model).model_dump() for model in raw]
    if any(model["origin"] != "curated" or model["architecture"] is None for model in models):
        raise ValueError("Demo models are curated and record their architecture")
    if any(model["generation_defaults"] is None for model in models):
        raise ValueError("Demo models record their generation defaults")
    # Every demo model must be leasable: MLX snapshots need their pinned manifest (canonical digest).
    if not all(dispatchable(model) for model in models):
        raise ValueError("Demo MLX model does not match its pinned manifest")
    return models


def provision_demo_models(connection):
    return [register(connection, "models", model) for model in load_demo_models()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--deactivate", action="store_true", help="Preserve the public example revision but exclude it from active lists")
    mode.add_argument("--demo-models", action="store_true",
                      help="Register the pinned demo model records (six GGUF files, six MLX snapshots)")
    args = parser.parse_args()
    engine = None
    try:
        engine = database.engine()
        with engine.begin() as connection:
            value = provision_demo_models(connection) if args.demo_models else provision_example(connection, deactivate=args.deactivate)
        print(json.dumps(value, ensure_ascii=False))
    except Exception:
        # Do not expose connection strings, SQL parameters or source data in CLI failures.
        raise SystemExit("Catalog provisioning failed; verify the manifest, database and migration head") from None
    finally:
        if engine is not None:
            engine.dispose()
