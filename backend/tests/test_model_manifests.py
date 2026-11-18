"""Pinned MLX model manifests (mlx-model-manifests-v1) and the fail-closed MLX Lease.model (no database)."""
import copy
import hashlib
import json

import pytest

from catalog_seed import load_demo_models
from contract import ROOT
import model_manifests

VENDOR = ROOT / "vendor/mlx-model-manifests"
CONTRACTS = ROOT.parent / "contracts"
TABLE = json.loads((VENDOR / "mlx-model-manifests.json").read_text(encoding="utf-8"))


def test_pinned_manifests_are_unmodified():
    manifest = json.loads((VENDOR / "manifest.json").read_text(encoding="utf-8"))
    for name, checksum in manifest["files"].items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == checksum


@pytest.mark.parametrize("name", ["mlx-model-manifests.json", "mlx-model-manifests.schema.json"])
def test_vendored_copy_matches_checked_out_contract(name):
    source = CONTRACTS / name
    if not source.is_file():
        pytest.skip("contracts/ is outside the backend-only build context")
    assert (VENDOR / name).read_bytes() == source.read_bytes().replace(b"\r\n", b"\n")


def test_canonical_digest():
    entry = {"model_id": "m", "revision": "a" * 40, "repo": "org/name", "files": [
        {"path": "z.json", "source": "https://huggingface.co/org/name/resolve/" + "a" * 40 + "/z.json",
         "checksum": "sha256:" + "1" * 64, "size_bytes": 2},
        {"path": "a.safetensors", "source": "https://huggingface.co/org/name/resolve/" + "a" * 40 + "/a.safetensors",
         "checksum": "sha256:" + "2" * 64, "size_bytes": 3}]}
    # Keys sorted, no whitespace, file order kept, `source` and `model_id` not part of the digest.
    canonical = ('{"files":[{"checksum":"sha256:' + "1" * 64 + '","path":"z.json","size_bytes":2},'
                 '{"checksum":"sha256:' + "2" * 64 + '","path":"a.safetensors","size_bytes":3}],'
                 '"repo":"org/name","revision":"' + "a" * 40 + '"}')
    assert model_manifests.digest(entry) == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def demo_mlx():
    return [record for record in load_demo_models() if record["format"] == "mlx"]


def test_every_demo_mlx_record_is_bound_by_its_manifest():
    records = demo_mlx()
    assert len(records) == 5
    assert {(r["model_id"], r["revision"]) for r in records} == set(model_manifests.MANIFESTS)
    for record in records:
        files = model_manifests.files_for(record)
        assert files is not None and sum(item["size_bytes"] for item in files) == record["size_bytes"]
        assert record["quantization"] in {"4bit", "8bit"} and record["gated"] is False
        assert any(item["path"].endswith(".safetensors") for item in files)
        lease = model_manifests.lease_model({key: record[key] for key in (
            "model_id", "revision", "source", "checksum", "size_bytes", "format", "license", "gated")})
        assert lease["files"] == files and lease["checksum"] == model_manifests.digest(
            model_manifests.MANIFESTS[(record["model_id"], record["revision"])])


def lease_record(record, **changes):
    return {key: record[key] for key in ("model_id", "revision", "source", "checksum", "size_bytes", "format",
                                         "license", "gated")} | changes


@pytest.mark.parametrize("changes", [
    {"checksum": "sha256:" + "0" * 64}, {"revision": "0" * 40}, {"model_id": "unknown-mlx"},
    {"source": "https://huggingface.co/someone/else/tree/" + "0" * 40}, {"size_bytes": 1},
])
def test_unbound_mlx_record_fails_closed(changes):
    record = lease_record(demo_mlx()[0], **changes)
    assert model_manifests.files_for(record) is None and not model_manifests.dispatchable(record)
    with pytest.raises(ValueError):
        model_manifests.lease_model(record)


def test_gguf_lease_model_has_no_files():
    record = next(r for r in load_demo_models() if r["format"] == "gguf")
    lease = model_manifests.lease_model(lease_record(record))
    assert "files" not in lease and lease == lease_record(record)
    assert model_manifests.dispatchable(record)


def mutate(change):
    table = copy.deepcopy(TABLE)
    change(table["manifests"][0])
    return table


@pytest.mark.parametrize("table", [
    TABLE | {"schema_version": "mlx-model-manifests-v0"},
    TABLE | {"manifests": TABLE["manifests"] + TABLE["manifests"][:1]},
    mutate(lambda entry: entry.update(files=[])),
    mutate(lambda entry: entry["files"][0].update(path="../escape.json")),
    mutate(lambda entry: entry["files"][0].update(source="https://example.com/" + entry["files"][0]["path"])),
    mutate(lambda entry: entry["files"].append(copy.deepcopy(entry["files"][0]))),
    mutate(lambda entry: entry["files"][0].update(checksum="md5:unsafe")),
])
def test_invalid_manifest_table_fails_closed(table):
    with pytest.raises(ValueError):
        model_manifests.load(table)


def split_record():
    revision, repo = "a" * 40, "org/large-model"
    files = [{"path": f"weights/model-{index:05d}-of-00002.gguf",
              "source": f"https://huggingface.co/{repo}/resolve/{revision}/weights/model-{index:05d}-of-00002.gguf",
              "checksum": "sha256:" + str(index) * 64, "size_bytes": 40 * 1024 ** 3}
             for index in (1, 2)]
    return {"model_id": "large-split", "revision": revision, "format": "gguf", "license": "Apache-2.0",
            "gated": False, "source": f"https://huggingface.co/{repo}/tree/{revision}", "files": files,
            "size_bytes": sum(item["size_bytes"] for item in files),
            "checksum": model_manifests.digest({"repo": repo, "revision": revision, "files": files})}


def test_large_split_gguf_lease_preserves_every_pin():
    record = split_record()
    assert model_manifests.dispatchable(record)
    leased = model_manifests.lease_model(record)
    assert leased["files"] == record["files"]
    assert leased["checksum"] == record["checksum"]
    assert leased["size_bytes"] == 80 * 1024 ** 3


@pytest.mark.parametrize("change", [
    lambda record: record["files"].pop(),
    lambda record: record["files"][1].update(checksum="sha256:" + "0" * 64),
    lambda record: record["files"][1].update(source="https://huggingface.co/org/large-model/resolve/main/file.gguf"),
    lambda record: record["files"].reverse(),
])
def test_split_gguf_invalid_manifest_cannot_dispatch(change):
    record = split_record()
    change(record)
    assert not model_manifests.dispatchable(record)
    with pytest.raises(ValueError):
        model_manifests.lease_model(record)


def test_rehashed_incomplete_gguf_split_is_not_a_complete_model():
    record = split_record()
    record["files"].pop()
    record["size_bytes"] = record["files"][0]["size_bytes"]
    record["checksum"] = model_manifests.digest(
        {"repo": "org/large-model", "revision": record["revision"], "files": record["files"]})
    assert not model_manifests.dispatchable(record)
    with pytest.raises(ValueError):
        model_manifests.lease_model(record)
