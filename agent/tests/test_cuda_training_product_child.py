"""CPU-only boundary/orchestration tests; these are not native CUDA evidence."""
import copy
import importlib.metadata
import json
from pathlib import Path
from contextlib import nullcontext
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from compass_agent import cuda_training_product_child as child


@pytest.fixture
def request_data(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    row = {"messages": [{"role": "user", "content": "질문"},
                        {"role": "assistant", "content": "정답"}]}
    pins = {}
    for name in sorted(child.DATA_FILES):
        path = data / name
        path.write_text(json.dumps([{"prompt": "질문", "expect": ["정답"]}] if name.endswith(".json")
                                   else row, ensure_ascii=False) + "\n", encoding="utf-8")
        pins[name] = {"checksum": child.digest(path), "size_bytes": path.stat().st_size}
    manifest = data / "manifest.json"
    manifest.write_text(json.dumps({"revision": child.DATASET_REVISION, "format": "jsonl-chat-v1",
                                    "license": "CC0-1.0", "files": pins}), encoding="utf-8")
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.json").write_text(json.dumps({"model_type": "qwen3", "num_hidden_layers": 28,
                                                  "hidden_size": 1024, "torch_dtype": "bfloat16"}), encoding="utf-8")
    for name in ("model.safetensors", "tokenizer.json", "tokenizer_config.json"):
        (model / name).write_bytes(b"checksum-validation-fixture-not-a-model")
    return {"model": str(model), "model_revision": "c1899de289a04d12100db370d81485cdf75e47ca",
            "model_files": [{"path": path.name, "checksum": child.digest(path),
                             "size_bytes": path.stat().st_size} for path in sorted(model.iterdir())],
            "data": str(data), "dataset_revision": child.DATASET_REVISION,
            "dataset_manifest_checksum": child.digest(manifest), "seed": 1,
            "training": {"workload": "lora", "lora_rank": 8, "num_layers": 8,
                         "batch_size": 1, "iters": 2, "max_seq_length": 128},
            "adapters": str(tmp_path / "adapters"), "result": str(tmp_path / "result.json")}


def repin_manifest(request):
    request["dataset_manifest_checksum"] = child.digest(Path(request["data"]) / "manifest.json")


def rewrite_dataset(request, name, value):
    data = Path(request["data"])
    path = data / name
    path.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest_path = data / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"][name] = {"checksum": child.digest(path), "size_bytes": path.stat().st_size}
    manifest_path.write_text(json.dumps(manifest))
    repin_manifest(request)


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_validate_local_pins_without_framework_import(request_data, monkeypatch, workload):
    request_data["training"]["workload"] = workload
    monkeypatch.setattr(child.importlib.metadata, "version", lambda _: pytest.fail("framework consulted"))
    plan, manifest = child.validate(request_data)
    assert plan == request_data["training"]
    assert plan is not request_data["training"]
    assert manifest["format"] == "jsonl-chat-v1"
    assert manifest["revision"] == child.DATASET_REVISION


@pytest.mark.parametrize("field", list(child.LIMITS))
@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "1", None, "above_limit"])
def test_training_bounds_reject_invalid_values(request_data, field, bad):
    request_data["training"][field] = child.LIMITS[field] + 1 if bad == "above_limit" else bad
    with pytest.raises(child.TrainingError, match="^training_setting_out_of_bounds$"):
        child.validate(request_data)


def test_training_schema_upper_bounds_are_accepted(request_data):
    request_data["training"].update(child.LIMITS)
    assert child.validate(request_data)[0]["batch_size"] == 64


@pytest.mark.parametrize("field,value,error", [
    ("seed", True, "invalid_seed"), ("seed", 17, "invalid_seed"),
    ("model_revision", "a" * 40, "unmeasured_revision"),
    ("dataset_revision", "b" * 40, "unmeasured_revision"),
    ("model", "", "invalid_training_path"), ("data", None, "invalid_training_path")])
def test_request_contract_rejects_unmeasured_inputs(request_data, field, value, error):
    request_data[field] = value
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.validate(request_data)


@pytest.mark.parametrize("change,error", [
    ("request_extra", "invalid_training_request"), ("request_missing", "invalid_training_request"),
    ("learning_rate", "invalid_training_settings"), ("workload", "unsupported_training_workload")])
def test_recipe_cannot_be_overridden(request_data, change, error):
    if change == "request_extra":
        request_data["enable_thinking"] = True
    elif change == "request_missing":
        del request_data["seed"]
    elif change == "learning_rate":
        request_data["training"]["learning_rate"] = 0.01
    else:
        request_data["training"]["workload"] = "full"
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.validate(request_data)


@pytest.mark.parametrize("kind,error", [
    ("manifest", "dataset_manifest_checksum_mismatch"),
    ("dataset", "dataset_file_checksum_mismatch"), ("model", "model_file_checksum_mismatch"),
    ("symlink", "model_file_checksum_mismatch"), ("traversal", "invalid_model_path"),
    ("duplicate", "invalid_model_path"), ("unlisted", "unpinned_model_files"),
    ("missing_pin", "model_file_pins_missing"), ("bad_pin_size", "model_file_checksum_mismatch")])
def test_integrity_boundaries(request_data, tmp_path, kind, error):
    model = Path(request_data["model"])
    if kind == "manifest":
        request_data["dataset_manifest_checksum"] = "sha256:" + "0" * 64
    elif kind == "dataset":
        (Path(request_data["data"]) / "train.jsonl").write_text("tampered")
    elif kind == "model":
        (model / "model.safetensors").write_bytes(b"tampered")
    elif kind == "symlink":
        original = tmp_path / "original"
        path = model / "tokenizer.json"
        path.rename(original)
        path.symlink_to(original)
    elif kind == "traversal":
        request_data["model_files"][0]["path"] = "../outside"
    elif kind == "duplicate":
        request_data["model_files"].append(copy.deepcopy(request_data["model_files"][0]))
    elif kind == "unlisted":
        (model / "generation_config.json").write_text("{}")
    elif kind == "missing_pin":
        request_data["model_files"] = [pin for pin in request_data["model_files"]
                                       if pin["path"] != "model.safetensors"]
    else:
        request_data["model_files"][0]["size_bytes"] = True
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.validate(request_data)


@pytest.mark.parametrize("field,value", [("revision", "a" * 40), ("format", "jsonl-text-v1"),
                                        ("license", "unknown"), ("files", {})])
def test_dataset_manifest_requires_active_chat_revision(request_data, field, value):
    path = Path(request_data["data"]) / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest[field] = value
    path.write_text(json.dumps(manifest))
    repin_manifest(request_data)
    with pytest.raises(child.TrainingError, match="^dataset_manifest_invalid$"):
        child.validate(request_data)


@pytest.mark.parametrize("split", ["train.jsonl", "valid.jsonl", "test.jsonl"])
@pytest.mark.parametrize("row", [[], {"text": "legacy text must not silently train"},
    {"messages": [{"role": "user", "content": "q"}]},
    {"messages": [{"role": "assistant", "content": "a"}, {"role": "user", "content": "q"}]},
    {"messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": " "}]}])
def test_all_chat_splits_are_validated_before_framework(request_data, split, row):
    rewrite_dataset(request_data, split, row)
    with pytest.raises(child.TrainingError, match="^invalid_training_rows$"):
        child.validate(request_data)


@pytest.mark.parametrize("items", [[], [{"prompt": "q", "expect": []}],
    [{"prompt": "q", "expect": [""]}], [{"prompt": "q", "expect": "answer"}],
    [{"prompt": " ", "expect": ["a"]}], [{"prompt": "q"}], ["q"]])
def test_eval_rows_are_validated_before_framework(request_data, items):
    rewrite_dataset(request_data, "eval_prompts.json", items)
    with pytest.raises(child.TrainingError, match="^invalid_eval_prompts$"):
        child.validate(request_data)


def test_chat_template_is_non_thinking(request_data):
    class Tokenizer:
        def apply_chat_template(self, messages, **options):
            assert options == {"tokenize": False, "add_generation_prompt": False, "enable_thinking": False}
            assert [item["role"] for item in messages] == ["user", "assistant"]
            return "question-answer"

    assert child.dataset_texts(Path(request_data["data"]) / "train.jsonl", Tokenizer()) == ["question-answer"]


@pytest.mark.parametrize("kind,error", [("adapters", "adapter_output_exists"),
    ("result", "result_output_exists"), ("overlap", "overlapping_training_paths")])
def test_output_paths_do_not_overwrite_inputs(request_data, kind, error):
    if kind == "adapters":
        Path(request_data["adapters"]).mkdir()
    elif kind == "result":
        Path(request_data["result"]).write_text("existing")
    else:
        request_data["adapters"] = str(Path(request_data["model"]) / "new-adapter")
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.validate(request_data)


@pytest.mark.parametrize("field,value,error", [("hidden_size", 2048, "unmeasured_model_architecture"),
    ("quantization_config", {"bits": 4}, "base_snapshot_must_be_unquantized")])
def test_base_architecture_and_precision_are_checked(request_data, field, value, error):
    path = Path(request_data["model"]) / "config.json"
    config = json.loads(path.read_text())
    config[field] = value
    path.write_text(json.dumps(config))
    for pin in request_data["model_files"]:
        if pin["path"] == path.name:
            pin.update(checksum=child.digest(path), size_bytes=path.stat().st_size)
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.validate(request_data)


def test_exact_framework_versions_are_required(monkeypatch):
    monkeypatch.setattr(child.importlib.metadata, "version", child.VERSIONS.__getitem__)
    assert child.framework_versions() == child.VERSIONS
    monkeypatch.setattr(child.importlib.metadata, "version", lambda name:
                        "2.9.1+cpu" if name == "torch" else child.VERSIONS[name])
    with pytest.raises(child.TrainingError, match="^unmeasured_framework_versions$"):
        child.framework_versions()


def test_missing_framework_has_distinct_code(monkeypatch):
    def missing(_):
        raise importlib.metadata.PackageNotFoundError("torch")
    monkeypatch.setattr(child.importlib.metadata, "version", missing)
    with pytest.raises(child.TrainingError, match="^framework_package_missing$"):
        child.framework_versions()


@pytest.mark.parametrize("version,error", [("580.65.06", None), ("580.65", "cuda_driver_too_old"),
    ("581.1", None), ("579.99.99", "cuda_driver_too_old"), ("unknown", "cuda_driver_unavailable")])
def test_driver_minimum_uses_real_driver_not_toolkit(monkeypatch, version, error):
    calls = []
    class Function:
        def __init__(self, action):
            self.action = action
        def __call__(self, *args):
            return self.action(*args)
    class Library:
        nvmlInit_v2 = Function(lambda: calls.append("init") or 0)
        nvmlSystemGetDriverVersion = Function(lambda buffer, _: setattr(buffer, "value", version.encode()) or 0)
        nvmlShutdown = Function(lambda: calls.append("shutdown") or 0)
    monkeypatch.setattr(child.ctypes, "CDLL", lambda name: Library())
    if error:
        with pytest.raises(child.TrainingError, match=f"^{error}$"):
            child.driver_version()
    else:
        assert child.driver_version() == version
    assert calls == ["init", "shutdown"]


def test_adapter_artifacts_have_individual_hashes_and_sizes(tmp_path):
    (tmp_path / "adapter_config.json").write_text("{}")
    (tmp_path / "adapter_model.safetensors").write_bytes(b"adapter-fixture")
    artifacts = child.adapter_artifacts(tmp_path)
    assert {item["path"] for item in artifacts} == {"adapter_config.json", "adapter_model.safetensors"}
    for item in artifacts:
        assert item["checksum"] == child.digest(tmp_path / item["path"])
        assert item["size_bytes"] == (tmp_path / item["path"]).stat().st_size


@pytest.mark.parametrize("kind,error", [("missing", "adapter_artifacts_missing"),
    ("empty", "invalid_adapter_artifact"), ("symlink", "invalid_adapter_artifact")])
def test_invalid_saved_adapter_is_not_reported_successful(tmp_path, kind, error):
    (tmp_path / "adapter_config.json").write_text("{}")
    if kind == "empty":
        (tmp_path / "adapter_model.safetensors").touch()
    elif kind == "symlink":
        (tmp_path / "adapter_model.safetensors").symlink_to(tmp_path / "adapter_config.json")
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child.adapter_artifacts(tmp_path)


@pytest.mark.parametrize("revision,repo", sorted(child.MODEL_REPOS.items()))
def test_saved_adapter_names_the_pinned_base_and_no_local_path(tmp_path, revision, repo):
    staged = str(tmp_path / "cuda-training-run-x" / "model")
    (tmp_path / "adapter_config.json").write_text(json.dumps(
        {"base_model_name_or_path": staged, "r": 8, "target_modules": ["q_proj", "v_proj"], "revision": None}))
    (tmp_path / "README.md").write_text(f"---\nbase_model: {staged}\n---\n")
    (tmp_path / "adapter_model.safetensors").write_bytes(b"adapter-fixture")
    child.portable_adapter(tmp_path, revision)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["adapter_config.json", "adapter_model.safetensors"]
    text = (tmp_path / "adapter_config.json").read_text()
    assert str(tmp_path) not in text
    assert json.loads(text) == {"base_model_name_or_path": repo, "r": 8,
                                "target_modules": ["q_proj", "v_proj"], "revision": revision}


@pytest.mark.parametrize("value", ["/home/user/x", "~/x", "C:\\Users\\x", "D:/x"])
def test_saved_adapter_with_another_local_path_fails_closed(tmp_path, value):
    (tmp_path / "adapter_config.json").write_text(json.dumps(
        {"base_model_name_or_path": "/staged/model", "extra": {"nested": [value]}}))
    with pytest.raises(child.TrainingError, match="^adapter_metadata_not_portable$"):
        child.portable_adapter(tmp_path, "c1899de289a04d12100db370d81485cdf75e47ca")


def test_reload_compares_exact_token_ids_not_just_decoded_text():
    child.verify_reload([[1, 2], [3]], [[1, 2], [3]])
    with pytest.raises(child.TrainingError, match="^adapter_reload_output_mismatch$"):
        child.verify_reload([[1, 2]], [[1, 3]])


@pytest.mark.parametrize("code", ["cuda_device_unavailable", "unsupported_cuda_capability",
    "cuda_driver_too_old", "non_finite_training_loss", "adapter_reload_output_mismatch"])
def test_execution_failure_writes_error_before_raising(request_data, monkeypatch, code):
    monkeypatch.setattr(child, "framework_versions", lambda: dict(child.VERSIONS))
    def fail(*_):
        raise child.TrainingError(code)
    monkeypatch.setattr(child, "_execute", fail)
    with pytest.raises(child.TrainingError, match=f"^{code}$"):
        child.run(request_data)
    assert json.loads(Path(request_data["result"]).read_text()) == {"error": code}


def test_input_failure_writes_result_without_consulting_framework(request_data, monkeypatch):
    request_data["seed"] = 2
    monkeypatch.setattr(child, "framework_versions", lambda: pytest.fail("framework consulted"))
    with pytest.raises(child.TrainingError, match="^invalid_seed$"):
        child.run(request_data)
    assert json.loads(Path(request_data["result"]).read_text()) == {"error": "invalid_seed"}


@pytest.mark.parametrize("kind,code", [("model", "model_file_checksum_mismatch"),
    ("dataset", "dataset_file_checksum_mismatch"), ("manifest", "dataset_manifest_checksum_mismatch")])
def test_inputs_are_rehashed_after_execution(request_data, monkeypatch, kind, code):
    monkeypatch.setattr(child, "framework_versions", lambda: dict(child.VERSIONS))
    def tamper(*_):
        path = (Path(request_data["model"]) / "model.safetensors" if kind == "model" else
                Path(request_data["data"]) / ("manifest.json" if kind == "manifest" else "train.jsonl"))
        path.write_text("changed during execution")
        return {"metrics": {}, "artifacts": [], "evidence": {}}
    monkeypatch.setattr(child, "_execute", tamper)
    with pytest.raises(child.TrainingError, match=f"^{code}$"):
        child.run(request_data)
    assert json.loads(Path(request_data["result"]).read_text()) == {"error": code}


def test_unexpected_execution_error_is_sanitized(request_data, monkeypatch):
    monkeypatch.setattr(child, "framework_versions", lambda: dict(child.VERSIONS))
    def fail(*_):
        raise RuntimeError("private local path must not enter public result")
    monkeypatch.setattr(child, "_execute", fail)
    with pytest.raises(child.TrainingError, match="^training_execution_failed$"):
        child.run(request_data)
    assert json.loads(Path(request_data["result"]).read_text()) == {"error": "training_execution_failed"}


def test_cuda_oom_has_distinct_failure_code(request_data, monkeypatch):
    class OutOfMemoryError(RuntimeError):
        pass
    monkeypatch.setattr(child, "framework_versions", lambda: dict(child.VERSIONS))
    def fail(*_):
        raise OutOfMemoryError("allocation details")
    monkeypatch.setattr(child, "_execute", fail)
    with pytest.raises(child.TrainingError, match="^cuda_out_of_memory$"):
        child.run(request_data)
    assert json.loads(Path(request_data["result"]).read_text()) == {"error": "cuda_out_of_memory"}


def test_result_publisher_attests_post_execution_integrity(request_data, monkeypatch):
    # This checks publication only: no mock metrics are treated as a CUDA measurement.
    monkeypatch.setattr(child, "framework_versions", lambda: dict(child.VERSIONS))
    monkeypatch.setattr(child, "_execute", lambda *_: {"metrics": {}, "artifacts": [], "evidence": {}})
    result = child.run(request_data)
    assert result["evidence"]["input_checksums_verified_before_and_after"] is True
    assert json.loads(Path(request_data["result"]).read_text()) == result


@pytest.mark.parametrize("name,compiled,error", [
    ("libbitsandbytes_cuda130.so", True, None),
    ("libbitsandbytes_cuda129.so", True, "bitsandbytes_cuda130_unavailable"),
    ("libbitsandbytes_cpu.so", False, "bitsandbytes_cuda130_unavailable")])
def test_qlora_requires_selected_native_cuda130_library(tmp_path, name, compiled, error):
    path = tmp_path / name
    path.write_bytes(b"native-library-metadata-fixture-not-an-executable")
    native = SimpleNamespace(compiled_with_cuda=compiled, _lib=SimpleNamespace(_name=str(path)))
    if error:
        with pytest.raises(child.TrainingError, match=f"^{error}$"):
            child._bnb_native_library(native)
    else:
        assert child._bnb_native_library(native) == {
            "library": name, "checksum": child.digest(path), "compiled_with_cuda": True}


@pytest.mark.parametrize("available,capability,cuda_version,error", [
    (False, (8, 0), "13.0", "cuda_device_unavailable"),
    (True, (7, 5), "13.0", "unsupported_cuda_capability"),
    (True, (8, 0), "12.9", "unmeasured_cuda_runtime")])
def test_cuda_runtime_rejects_unsupported_device_before_loading_framework_models(
        request_data, monkeypatch, available, capability, cuda_version, error):
    monkeypatch.setattr(child.platform, "system", lambda: "Linux")
    monkeypatch.setattr(child.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(child, "driver_version", lambda: "580.65.06")
    cuda = SimpleNamespace(is_available=lambda: available, get_device_capability=lambda _: capability,
                           is_bf16_supported=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        __version__=child.VERSIONS["torch"], version=SimpleNamespace(cuda=cuda_version), cuda=cuda))
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child._execute(request_data, request_data["training"], child.VERSIONS)


@pytest.mark.parametrize("reference,valid", [("model-00001-of-00001.safetensors", True),
                                             ("../other.safetensors", False)])
def test_sharded_qwen3_index_may_only_reference_the_pinned_weights(request_data, reference, valid):
    model = Path(request_data["model"])
    request_data["model_revision"] = "1cfa9a7208912126459214e8b04321603b3df60c"
    (model / "model.safetensors").rename(model / "model-00001-of-00001.safetensors")
    (model / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"weight": reference}}))
    (model / "config.json").write_text(json.dumps({"model_type": "qwen3", "torch_dtype": "bfloat16",
                                                 "num_hidden_layers": 36, "hidden_size": 2560}))
    request_data["model_files"] = [{"path": path.name, "checksum": child.digest(path),
                                    "size_bytes": path.stat().st_size} for path in sorted(model.iterdir())]
    if valid:
        child.validate(request_data)
    else:
        with pytest.raises(child.TrainingError, match="invalid_weight_index"):
            child.validate(request_data)


@pytest.mark.parametrize("workload", ["lora", "qlora"])
@pytest.mark.parametrize("layers,revision,machine", [
    (28, "c1899de289a04d12100db370d81485cdf75e47ca", "x86_64"),
    (36, "b968826d9c46dd6066d109eabc6255188de91218", "aarch64")])
@pytest.mark.parametrize("reload_mismatch", [False, True])
def test_orchestration_measures_peak_through_fresh_reload_and_compares_exact_tokens(
        request_data, monkeypatch, reload_mismatch, workload, layers, revision, machine):
    """Synthetic framework protocol test, not an assertion that CUDA training ran."""
    events, loads, lora_options = [], [], []
    request_data["training"]["workload"] = workload
    request_data["model_revision"] = revision
    quantization = {"load_in_4bit": True, "bnb_4bit_quant_type": "nf4",
                    "bnb_4bit_use_double_quant": True, "bnb_4bit_compute_dtype": "bf16"}
    class Linear4bit:
        compute_dtype = "bf16"
        weight = SimpleNamespace(device=SimpleNamespace(type="cuda"), quant_type="nf4",
                                 quant_state=SimpleNamespace(nested=True))
    monkeypatch.setattr(child.platform, "system", lambda: "Linux")
    monkeypatch.setattr(child.platform, "machine", lambda: machine)
    monkeypatch.setattr(child, "driver_version", lambda: "580.65.06")
    monkeypatch.setattr(child.gc, "collect", lambda: None)
    tokenizer = MagicMock()
    tokenizer.pad_token_id = 0
    tokenizer.apply_chat_template.return_value = "chat"
    tokenizer.decode.return_value = "정답"

    class Tensor:
        shape = (1, 3)
        def clone(self):
            return self
        def __getitem__(self, key):
            return self
        def __setitem__(self, key, value):
            pass
        def __eq__(self, other):
            return self
        def __ne__(self, other):
            return self
        def sum(self):
            return 2

    class Batch(dict):
        def to(self, device):
            assert device == "cuda:0"
            return self

    def encode(*args, **options):
        return Batch(input_ids=Tensor(), attention_mask=Tensor())
    tokenizer.side_effect = encode

    def load_base(path, **options):
        assert path == request_data["model"]
        expected = {"local_files_only": True, "trust_remote_code": False, "dtype": "bf16",
                    "device_map": {"": 0}, "attn_implementation": "sdpa", "disable_mmap": True}
        if workload == "qlora":
            expected["quantization_config"] = quantization
        assert options == expected
        index = len(loads)
        events.append(f"load_{index}")
        model = MagicMock()
        model.config = SimpleNamespace(use_cache=True, num_hidden_layers=layers)
        parameter = MagicMock()
        parameter.device.type = "cuda"
        parameter.requires_grad = True
        parameter.numel.return_value = 4
        model.parameters.return_value = [parameter]
        model.get_memory_footprint.return_value = 64
        model.modules.return_value = [Linear4bit()] if workload == "qlora" else []
        def generate(**options):
            assert options["max_new_tokens"] == 128
            assert options["do_sample"] is False
            assert options["num_beams"] == 1
            events.append(f"generate_{index}")
            answer = MagicMock()
            answer.__getitem__.return_value.tolist.return_value = (
                [1, 3] if index == 1 and reload_mismatch else [1, 2])
            return answer
        model.generate.side_effect = generate
        def save(directory, **options):
            assert options == {"safe_serialization": True, "save_embedding_layers": False}
            events.append("save")
            (directory / "adapter_config.json").write_text("{}")
            (directory / "adapter_model.safetensors").write_bytes(b"protocol-fixture")
        model.save_pretrained.side_effect = save
        loads.append(model)
        return model

    def attach(model, options):
        lora_options.append(options)
        return model

    def reload_adapter(model, directory, **options):
        assert len(loads) == 2 and model is loads[1] and model is not loads[0]
        assert options == {"local_files_only": True, "is_trainable": False}
        assert (Path(directory) / "adapter_model.safetensors").is_file()
        events.append("reload_adapter")
        return model

    def peak(kind):
        events.append(kind)
        assert "generate_1" in events
        return 4096 if kind == "peak_allocated" else 8192

    cuda = SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _: (8, 6),
        is_bf16_supported=lambda: True, set_device=lambda _: None, synchronize=lambda _: None,
        get_device_properties=lambda _: SimpleNamespace(name="protocol-device", total_memory=16384),
        reset_peak_memory_stats=lambda _: events.append("reset_peak"),
        empty_cache=lambda: events.append("empty_cache"),
        max_memory_allocated=lambda _: peak("peak_allocated"),
        max_memory_reserved=lambda _: peak("peak_reserved"))
    torch = SimpleNamespace(__version__=child.VERSIONS["torch"], version=SimpleNamespace(cuda="13.0"),
        cuda=cuda, bfloat16="bf16", inference_mode=nullcontext, isfinite=lambda _: True,
        optim=SimpleNamespace(AdamW=lambda parameters, **options: MagicMock()),
        nn=SimpleNamespace(utils=SimpleNamespace(clip_grad_norm_=lambda *_: 1.0)))
    peft = SimpleNamespace(LoraConfig=lambda **options: options, get_peft_model=attach,
        PeftModel=SimpleNamespace(from_pretrained=reload_adapter),
        prepare_model_for_kbit_training=lambda model, **options: model)
    transformers = SimpleNamespace(AutoTokenizer=SimpleNamespace(from_pretrained=lambda *a, **k: tokenizer),
        AutoModelForCausalLM=SimpleNamespace(from_pretrained=load_base),
        BitsAndBytesConfig=lambda **options: options,
        set_seed=lambda seed: events.append(f"seed_{seed}"))
    for name, module in (("torch", torch), ("peft", peft), ("transformers", transformers)):
        monkeypatch.setitem(sys.modules, name, module)
    if workload == "qlora":
        library_path = Path(request_data["result"]).parent / "libbitsandbytes_cuda130.so"
        library_path.write_bytes(b"native-library-protocol-fixture")
        native = SimpleNamespace(compiled_with_cuda=True, _lib=SimpleNamespace(_name=str(library_path)))
        monkeypatch.setitem(sys.modules, "bitsandbytes", SimpleNamespace(nn=SimpleNamespace(Linear4bit=Linear4bit)))
        monkeypatch.setitem(sys.modules, "bitsandbytes.cextension", SimpleNamespace(lib=native))
    if reload_mismatch:
        with pytest.raises(child.TrainingError, match="^adapter_reload_output_mismatch$"):
            child._execute(request_data, request_data["training"], child.VERSIONS)
        assert "peak_allocated" not in events
    else:
        result = child._execute(request_data, request_data["training"], child.VERSIONS)
        assert result["metrics"]["peak_memory_bytes"] == 8192
        assert result["evidence"]["peak_reserved_bytes"] == 8192
        assert result["evidence"]["profile_id"] == child.PROFILE_IDS[machine]
        assert result["evidence"]["layers_to_transform"] == list(range(layers - 8, layers))
        assert result["evidence"]["peak_allocated_bytes"] == 4096
        assert result["evidence"]["adapter_reload_exact_greedy_match"] is True
        assert result["evidence"]["adapter_reload_token_ids"] == [[1, 2]]
        if workload == "qlora":
            assert result["evidence"]["bitsandbytes"]["library"] == "libbitsandbytes_cuda130.so"
            assert result["evidence"]["bitsandbytes"]["cuda130_native_ops_verified"] is True
            assert result["evidence"]["bitsandbytes"]["quantized_linear_modules"] == 1
        else:
            assert result["evidence"]["bitsandbytes"] is None
        assert events.count("reset_peak") == 1
        assert events.index("reset_peak") < events.index("load_0")
        assert events.index("load_1") > events.index("save")
        assert events.index("peak_allocated") > events.index("generate_1")
    assert lora_options == [{"r": 8, "lora_alpha": 16, "lora_dropout": 0.0, "bias": "none",
                            "task_type": "CAUSAL_LM", "target_modules": ["q_proj", "v_proj"],
                            "layers_to_transform": list(range(layers - 8, layers))}]


@pytest.mark.parametrize("system,machine,error", [
    ("Linux", "aarch64", "cuda_device_unavailable"), ("Linux", "arm64", "cuda_device_unavailable"),
    ("Linux", "AMD64", "cuda_device_unavailable"), ("Linux", "armv7l", "unsupported_cuda_platform"),
    ("Linux", "riscv64", "unsupported_cuda_platform"), ("Darwin", "arm64", "unsupported_cuda_platform")])
def test_platform_gate_admits_exactly_the_two_profile_architectures(request_data, monkeypatch, system, machine, error):
    monkeypatch.setattr(child.platform, "system", lambda: system)
    monkeypatch.setattr(child.platform, "machine", lambda: machine)
    monkeypatch.setattr(child, "driver_version", lambda: "615.71.09")
    cuda = SimpleNamespace(is_available=lambda: False)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        __version__=child.VERSIONS["torch"], version=SimpleNamespace(cuda="13.0"), cuda=cuda))
    with pytest.raises(child.TrainingError, match=f"^{error}$"):
        child._execute(request_data, request_data["training"], child.VERSIONS)
