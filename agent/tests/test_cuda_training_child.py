"""CPU-only input-boundary checks; real CUDA evidence is separate, never mocked as training."""
import json
from pathlib import Path

import pytest

from compass_agent.cuda_training_child import DATASET_REVISION, MODEL_REVISION, digest, validate


@pytest.fixture
def request_data(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    files = {}
    for name in ("train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"):
        path = data / name
        path.write_text("[]\n" if name.endswith(".json") else '{"text":"synthetic validation fixture"}\n')
        files[name] = {"checksum": digest(path), "size_bytes": path.stat().st_size}
    manifest = data / "manifest.json"
    manifest.write_text(json.dumps({"revision": DATASET_REVISION, "license": "CC0-1.0", "files": files}))
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.json").write_text(json.dumps({"model_type": "qwen3", "num_hidden_layers": 28, "hidden_size": 1024}))
    for name in ("tokenizer.json", "tokenizer_config.json", "model.safetensors"):
        (model / name).write_bytes(b"input-validation-only-not-a-model")
    return {"model": str(model), "model_revision": MODEL_REVISION, "dataset_revision": DATASET_REVISION,
            "data": str(data), "dataset_manifest_checksum": digest(manifest), "seed": 17,
            "model_files": [{"path": path.name, "checksum": digest(path), "size_bytes": path.stat().st_size}
                            for path in sorted(model.iterdir())],
            "training": {"workload": "lora", "iters": 64, "lora_rank": 8, "num_layers": 8,
                         "batch_size": 1, "max_seq_length": 128, "learning_rate": 0.0005}}


def test_measured_scope_parses_without_importing_cuda(request_data):
    plan, manifest = validate(request_data)
    assert plan["workload"] == "lora" and manifest["revision"] == DATASET_REVISION


@pytest.mark.parametrize("field,value", [("model_revision", "a" * 40), ("dataset_revision", "b" * 40),
                                         ("seed", True), ("seed", -1)])
def test_unmeasured_or_invalid_inputs_fail_closed(request_data, field, value):
    request_data[field] = value
    with pytest.raises(ValueError):
        validate(request_data)


@pytest.mark.parametrize("field,value", [("iters", 201), ("iters", True), ("batch_size", 5),
    ("max_seq_length", 513), ("learning_rate", float("nan")), ("learning_rate", 0.1), ("workload", "full")])
def test_training_limits_fail_before_gpu_allocation(request_data, field, value):
    request_data["training"][field] = value
    with pytest.raises(ValueError):
        validate(request_data)


@pytest.mark.parametrize("kind", ["manifest", "dataset", "model", "symlink", "traversal"])
def test_integrity_and_path_boundaries(request_data, kind, tmp_path):
    if kind == "manifest":
        request_data["dataset_manifest_checksum"] = "sha256:" + "0" * 64
    elif kind == "dataset":
        (Path(request_data["data"]) / "train.jsonl").write_text("tampered")
    elif kind == "model":
        (Path(request_data["model"]) / "model.safetensors").write_bytes(b"tampered")
    elif kind == "symlink":
        path = Path(request_data["model"]) / "tokenizer.json"
        original = tmp_path / "original"
        path.rename(original)
        path.symlink_to(original)
    else:
        request_data["model_files"][0]["path"] = "../outside"
    with pytest.raises(ValueError):
        validate(request_data)


def test_cc0_message_rows_use_non_thinking_chat_template(tmp_path):
    from compass_agent.cuda_training_child import dataset_texts

    class Tokenizer:
        def apply_chat_template(self, messages, **options):
            assert options == {"tokenize": False, "add_generation_prompt": False, "enable_thinking": False}
            return messages[0]["content"] + " => " + messages[1]["content"]

    path = tmp_path / "train.jsonl"
    path.write_text(json.dumps({"messages": [{"role": "user", "content": "질문"},
                                           {"role": "assistant", "content": "정답"}]}) + "\n")
    assert dataset_texts(path, Tokenizer()) == ["질문 => 정답"]


@pytest.mark.parametrize("row", [[], {"messages": ["invalid", {}]},
    {"messages": [{"role": "user", "content": "x"}]}, {"text": ""}, {"unknown": "x"}])
def test_bad_training_rows_are_rejected(tmp_path, row):
    from compass_agent.cuda_training_child import dataset_texts
    path = tmp_path / "train.jsonl"
    path.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError):
        dataset_texts(path, None)
