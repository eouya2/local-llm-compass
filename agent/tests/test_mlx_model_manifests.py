"""M2 MLX model manifests: schema, pinned sources, canonical catalog checksums and the packaged copy."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from compass_agent.planning_validation import CONTRACTS, StrictValidator, load_json

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "contracts/mlx-model-manifests.json"
SCHEMA = ROOT / "contracts/mlx-model-manifests.schema.json"
# (model_id, repo, revision, quantization, checksum, size_bytes): the catalog records the backend serves.
CATALOG = [
    ("qwen3-0-6b-mlx", "mlx-community/Qwen3-0.6B-8bit", "11de96878523501bcaa86104e3c186de07ff9068", "8bit",
     "sha256:33e90b7fa9daffdf3361e67dc49e9fdc5a7f3dd072a9804a3c84139159e8e495", 649376541),
    ("qwen3-1-7b-mlx", "mlx-community/Qwen3-1.7B-4bit", "3b1b1768f8f8cf8351c712464f906e86c2b8269e", "4bit",
     "sha256:a83a37e994ae412ea771f12f50c6f80a796c2f7ce6d50ccb2fa15eecd151b311", 984013244),
    ("qwen3-4b-mlx", "mlx-community/Qwen3-4B-4bit", "4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25", "4bit",
     "sha256:130477bd579e850847691e40ea676a5dce389b7fbc7b8fb14d4987eed796797f", 2278969756),
    ("qwen3-8b-mlx", "mlx-community/Qwen3-8B-4bit", "545dc4251c05440727734bcd94334791f6ab0192", "4bit",
     "sha256:b1fefe1bd94e9c2cef28519ac9cd72dc8a149439bc00008365c519183cef19a6", 4623782544),
    ("qwen3-14b-mlx", "mlx-community/Qwen3-14B-4bit", "a4d9b2df59d2c150bef02fcbe0d91046b7ca33a4", "4bit",
     "sha256:afc69da92a41577fd7d13a467bc2103e9cfb0d42f14ef12dfd3bcfb14c05b3c9", 8323868085),
    ("qwen3-1-7b-mlx-8bit", "mlx-community/Qwen3-1.7B-8bit", "8c24f6782a91421513803ce527a27dcc560ab904", "8bit",
     "sha256:9324b451da83eff3ee70b934ba8d673b713ba7b0d1c54c4f86b201091a1ec431", 1844239576),
    ("qwen3-4b-mlx-8bit", "mlx-community/Qwen3-4B-8bit", "0348ad770d2ae658ca47b0579b2d2c37b20bbcac", "8bit",
     "sha256:9959346dccb9669a20e2ce04ad5c3b384b53dfee5e5843de4939bbee602fbf70", 4290106214),
    ("qwen3-8b-mlx-8bit", "mlx-community/Qwen3-8B-8bit", "48a0b75b1ae72503e21e1558d040bc227510ff06", "8bit",
     "sha256:bd6afedbb9b3fcea088ae14e533a83105299bc2030375b4abed8662bc47b86b1", 8719009971),
]


def table():
    return load_json(TABLE)


def schema_errors(document):
    schema = load_json(SCHEMA)
    Draft202012Validator.check_schema(schema)
    return list(StrictValidator(schema, format_checker=FormatChecker()).iter_errors(document))


def canonical(manifest):
    """Reference catalog checksum: sha256 of the canonical manifest entry (sources excluded)."""
    entry = {"repo": manifest["repo"], "revision": manifest["revision"],
             "files": [{key: item[key] for key in ("path", "checksum", "size_bytes")} for item in manifest["files"]]}
    text = json.dumps(entry, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_table_is_schema_valid():
    assert schema_errors(table()) == []


def test_packaged_copy_is_byte_identical():
    assert (CONTRACTS / "mlx-model-manifests.json").read_bytes() == TABLE.read_bytes()


def test_manifests_pin_the_planned_models_with_resolvable_sources():
    manifests = table()["manifests"]
    assert [(m["model_id"], m["repo"], m["revision"]) for m in manifests] == [row[:3] for row in CATALOG]
    for manifest in manifests:
        paths = [item["path"] for item in manifest["files"]]
        assert paths == sorted(set(paths))
        assert {"config.json", "tokenizer.json", "tokenizer_config.json"} <= set(paths)
        assert any(path.endswith(".safetensors") for path in paths)
        assert not {"README.md", ".gitattributes"} & set(paths)
        for item in manifest["files"]:
            assert item["source"] == "https://huggingface.co/{}/resolve/{}/{}".format(
                manifest["repo"], manifest["revision"], item["path"])
        weights = [path for path in paths if path.endswith(".safetensors")]
        if len(weights) > 1 or "model.safetensors.index.json" in paths:
            assert "model.safetensors.index.json" in paths


def test_catalog_checksums_and_sizes_follow_the_canonical_rule():
    for manifest, (_, _, _, _, checksum, size) in zip(table()["manifests"], CATALOG):
        assert canonical(manifest) == checksum
        assert sum(item["size_bytes"] for item in manifest["files"]) == size


@pytest.mark.parametrize("path, value", [
    (("files", 0, "path"), "../config.json"),
    (("files", 0, "path"), "/config.json"),
    (("files", 0, "source"), "http://huggingface.co/x/y/resolve/" + "a" * 40 + "/config.json"),
    (("files", 0, "source"), "https://huggingface.co/x/y/resolve/main/config.json"),
    (("files", 0, "checksum"), "sha256:" + "A" * 64),
    (("files", 0, "size_bytes"), 0),
    (("files", 0, "unexpected"), True),
    (("revision",), "main"),
    (("repo",), "no-owner"),
    (("files",), []),
])
def test_schema_rejects_invalid_manifests(path, value):
    document = deepcopy(table())
    node = document["manifests"][0]
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert schema_errors(document)
