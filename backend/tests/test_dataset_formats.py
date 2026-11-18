"""Text and chat are distinct dataset formats; metadata correction never rewrites measured bytes."""
import hashlib
import json

import pytest
from pydantic import ValidationError

from contract import ROOT, openapi_contract
import datasets
import models
from validation import validate_payload

TEXT_ROW = {"text": "A real text training row."}
CHAT_ROW = {"messages": [{"role": "user", "content": "Question"},
                         {"role": "assistant", "content": "Answer"}]}
LEGACY_REVISION = "85575f5ada9a2f39228c577641218eac27426e4c"
CHAT_REVISION = "8b8c774e0110466b88b4af04fe79f179c06ca612"
LEGACY_FILES = {
    "train.jsonl": ("5ce5333528f712767d55d0dad1e299d2db074829b45684a404108a319f2324b5", 15296),
    "valid.jsonl": ("7fcf64e64a51c40b6949bb9acd28b3f1710f41739ebabb93c7d5e186099e6f55", 1912),
    "test.jsonl": ("7fcf64e64a51c40b6949bb9acd28b3f1710f41739ebabb93c7d5e186099e6f55", 1912),
    "eval_prompts.json": ("c3e9a0a7cf35c17beee24983a7cdadeee3cb6fb899f615210db2a7e812fd848e", 1084),
}


def encoded(row):
    return (json.dumps(row) + "\n").encode()


@pytest.mark.parametrize("dataset_format,row,other", [
    ("jsonl-text-v1", TEXT_ROW, CHAT_ROW), ("jsonl-chat-v1", CHAT_ROW, TEXT_ROW),
])
def test_declared_format_selects_one_real_row_schema(dataset_format, row, other):
    datasets.validate_rows(encoded(row), dataset_format)
    with pytest.raises(ValueError):
        datasets.validate_rows(encoded(other), dataset_format)
    with pytest.raises(ValueError):
        datasets.validate_rows(encoded(row) + encoded(other), dataset_format)


@pytest.mark.parametrize("dataset_format", ["jsonl-text-v1", "jsonl-chat-v1"])
@pytest.mark.parametrize("content", [b"", b"\n", b"{}\n", b"not-json\n", b"\xff\n"])
def test_empty_malformed_or_wrong_rows_are_not_training_data(dataset_format, content):
    with pytest.raises(ValueError):
        datasets.validate_rows(content, dataset_format)


@pytest.mark.parametrize("messages", [
    [], [{"role": "user", "content": "Question"}],
    [{"role": "user", "content": "Question"}, {"role": "assistant", "content": "   "}],
    [{"role": "user", "content": "Question"}, {"role": "tool", "content": "Answer"}],
    [{"role": "assistant", "content": "Answer"}, {"role": "user", "content": "Question"}],
])
def test_chat_row_roles_and_content_are_validated(messages):
    with pytest.raises(ValidationError):
        models.ChatTrainingRow.model_validate({"messages": messages})


def test_export_and_examples_preserve_text_and_add_chat():
    schema = openapi_contract()["components"]["schemas"]
    assert schema["Dataset"]["properties"]["format"]["enum"] == ["jsonl-text-v1", "jsonl-chat-v1"]
    assert not validate_payload("TrainingRow", TEXT_ROW)
    assert not validate_payload("ChatTrainingRow", CHAT_ROW)
    assert validate_payload("TrainingRow", CHAT_ROW)
    assert validate_payload("ChatTrainingRow", TEXT_ROW)
    example = json.loads((ROOT / "examples/dataset.json").read_text())
    models.Dataset.model_validate(example)
    assert example["format"] == "jsonl-text-v1"
    models.Dataset.model_validate(example | {"format": "jsonl-chat-v1"})
    with pytest.raises(ValidationError):
        models.Dataset.model_validate(example | {"format": "csv"})


def test_manifest_mislabel_cannot_pass_file_integrity_checks(tmp_path):
    folder = tmp_path / "format-check"
    folder.mkdir()
    files = {}
    for name in ("train.jsonl", "valid.jsonl", "eval_prompts.json"):
        content = encoded(CHAT_ROW) if name.endswith(".jsonl") else b"[]\n"
        (folder / name).write_bytes(content)
        files[name] = {"checksum": datasets.digest(content), "size_bytes": len(content)}
    manifest = {"schema_version": "compass-dataset-v1", "dataset_id": "format-check", "revision": "d" * 40,
                "format": "jsonl-chat-v1", "checksum": files["train.jsonl"]["checksum"],
                "license": "CC0-1.0", "source": "https://example.com/test-only/chat", "split": "train", "files": files}
    path = folder / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert len(list(datasets.load_manifest(tmp_path))) == 1
    manifest["format"] = "jsonl-text-v1"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        list(datasets.load_manifest(tmp_path))


def test_sample_metadata_cutover_keeps_all_historical_file_bytes():
    directory = ROOT.parent / "datasets"
    [manifest] = datasets.load_manifest(directory)
    assert manifest["format"] == "jsonl-chat-v1" and manifest["revision"] == CHAT_REVISION != LEGACY_REVISION
    for name, (sha256, size) in LEGACY_FILES.items():
        content = (directory / manifest["dataset_id"] / name).read_bytes()
        assert (hashlib.sha256(content).hexdigest(), len(content)) == (sha256, size)
        assert manifest["files"][name] == {"checksum": "sha256:" + sha256, "size_bytes": size}
    canonical = json.dumps({key: value for key, value in manifest.items() if key != "revision"},
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    assert hashlib.sha256(canonical).hexdigest()[:40] == CHAT_REVISION
    original = (directory / manifest["dataset_id"] / "manifest.json").read_bytes()
    assert datasets.digest(original) == "sha256:a41d8e9879c020d8def7bc8eb436e3e71b5a508ec67b61eb873d438a5f647fd9"
    assert len(original) == 1347
