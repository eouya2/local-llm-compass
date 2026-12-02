"""Offline, pinned Linux/WSL CUDA adapter training child (no CPU fallback).

CLI: python cuda_training_product_child.py request.json
The request carries local immutable input pins; result.json contains either
metrics/artifacts/evidence or one stable error code. No framework is imported
until all input bytes and dataset rows have passed validation.
"""
from __future__ import annotations

import ctypes
import gc
import hashlib
import importlib.metadata
import json
import math
import platform
from pathlib import Path
import re
import resource
import sys
import time

# One fixed profile per Linux architecture: x86_64 discrete GPUs, aarch64 unified-memory (GB10).
PROFILE_IDS = {"x86_64": "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64",
               "aarch64": "pytorch-2-9-1-cu130-qwen3-training-v1-linux-aarch64"}
MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
MODEL_REPOS = {entry["revision"]: entry["repo"] for entry in json.loads(
    (Path(__file__).with_name("plan_contracts") / "torch-model-manifests.json").read_text(encoding="utf-8")
)["manifests"]}
# (decoder layers, hidden width) of the supported dense, unquantized Qwen3 configs.
MODEL_SHAPES = {"Qwen/Qwen3-0.6B": (28, 1024), "Qwen/Qwen3-1.7B": (28, 2048),
                "Qwen/Qwen3-4B": (36, 2560), "Qwen/Qwen3-8B": (36, 4096)}
DATASET_REVISION = "8b8c774e0110466b88b4af04fe79f179c06ca612"
VERSIONS = {"torch": "2.9.1+cu130", "transformers": "5.17.0", "peft": "0.21.2",
            "bitsandbytes": "0.50.2", "accelerate": "1.15.0", "safetensors": "0.8.0",
            "tokenizers": "0.23.2"}
LEARNING_RATE = 5e-4
MIN_DRIVER = (580, 65, 6)
DATA_FILES = {"train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"}
LIMITS = {"lora_rank": 256, "num_layers": 28, "batch_size": 64,
          "iters": 10000, "max_seq_length": 32768}


class TrainingError(ValueError):
    """A stable machine-readable failure, also written to the result file."""


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return "sha256:" + value.hexdigest()


def _json(path, error):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise TrainingError(error) from None


def _check_pin(path, pin, error):
    if (not isinstance(pin, dict) or type(pin.get("size_bytes")) is not int
            or pin["size_bytes"] <= 0 or not isinstance(pin.get("checksum"), str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", pin["checksum"]) is None):
        raise TrainingError(error)
    try:
        if (path.is_symlink() or not path.is_file()
                or path.stat().st_size != pin["size_bytes"] or digest(path) != pin["checksum"]):
            raise TrainingError(error)
    except OSError:
        raise TrainingError(error) from None


def _messages(path):
    try:
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or set(item) != {"messages"}:
                raise ValueError
            messages = item["messages"]
            if (not isinstance(messages, list) or len(messages) != 2
                    or any(not isinstance(row, dict) or set(row) != {"role", "content"}
                           or not isinstance(row["content"], str) or not row["content"].strip()
                           for row in messages)
                    or [row["role"] for row in messages] != ["user", "assistant"]):
                raise ValueError
            rows.append(messages)
        if not rows:
            raise ValueError
        return rows
    except (OSError, UnicodeError, ValueError, TypeError):
        raise TrainingError("invalid_training_rows") from None


def dataset_texts(path, tokenizer):
    return [tokenizer.apply_chat_template(messages, tokenize=False,
            add_generation_prompt=False, enable_thinking=False) for messages in _messages(path)]


def _eval_items(data):
    items = _json(data / "eval_prompts.json", "invalid_eval_prompts")
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise TrainingError("invalid_eval_prompts")
    for item in items:
        if (not isinstance(item, dict) or set(item) != {"prompt", "expect"}
                or not isinstance(item["prompt"], str) or not 1 <= len(item["prompt"]) <= 4096
                or not item["prompt"].strip() or not isinstance(item["expect"], list)
                or not 1 <= len(item["expect"]) <= 16
                or any(not isinstance(word, str) or not 1 <= len(word) <= 128 or not word.strip()
                       for word in item["expect"])):
            raise TrainingError("invalid_eval_prompts")
    return items


def verify_inputs(request):
    """Rehash the complete local snapshots, both before import and after reload."""
    data, model = Path(request["data"]), Path(request["model"])
    if data.is_symlink() or not data.is_dir() or model.is_symlink() or not model.is_dir():
        raise TrainingError("invalid_input_directory")
    manifest_path = data / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise TrainingError("dataset_manifest_checksum_mismatch")
    try:
        if digest(manifest_path) != request["dataset_manifest_checksum"]:
            raise TrainingError("dataset_manifest_checksum_mismatch")
    except OSError:
        raise TrainingError("dataset_manifest_checksum_mismatch") from None
    manifest = _json(manifest_path, "dataset_manifest_invalid")
    if (not isinstance(manifest, dict) or manifest.get("revision") != request["dataset_revision"]
            or manifest.get("format") != "jsonl-chat-v1" or manifest.get("license") != "CC0-1.0"
            or not isinstance(manifest.get("files"), dict) or set(manifest["files"]) != DATA_FILES):
        raise TrainingError("dataset_manifest_invalid")
    total_bytes = 0
    for name, pin in manifest["files"].items():
        _check_pin(data / name, pin, "dataset_file_checksum_mismatch")
        total_bytes += pin["size_bytes"]
    if total_bytes > 64 * 1024 * 1024:
        raise TrainingError("dataset_too_large")
    files = request["model_files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 32:
        raise TrainingError("model_file_pins_missing")
    names = set()
    for pin in files:
        name = pin.get("path") if isinstance(pin, dict) else None
        if (not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) is None
                or name in names):
            raise TrainingError("invalid_model_path")
        names.add(name)
        _check_pin(model / name, pin, "model_file_checksum_mismatch")
    if not {"config.json", "tokenizer.json", "tokenizer_config.json"} <= names:
        raise TrainingError("model_file_pins_missing")
    weights = {name for name in names if name.endswith(".safetensors")}
    if "model.safetensors.index.json" in names:
        index = _json(model / "model.safetensors.index.json", "invalid_weight_index")
        mapping = index.get("weight_map") if isinstance(index, dict) else None
        if (not isinstance(mapping, dict) or not mapping or not all(isinstance(v, str) for v in mapping.values())
                or set(mapping.values()) != weights or "model.safetensors" in weights):
            raise TrainingError("invalid_weight_index")
    elif weights != {"model.safetensors"}:
        raise TrainingError("model_file_pins_missing")
    if {path.name for path in model.iterdir()} != names:
        raise TrainingError("unpinned_model_files")
    config = _json(model / "config.json", "invalid_model_config")
    if (not isinstance(config, dict) or config.get("model_type") != "qwen3"
            or (config.get("num_hidden_layers"), config.get("hidden_size"))
            != MODEL_SHAPES[MODEL_REPOS[request["model_revision"]]]
            or config.get("torch_dtype") != "bfloat16"):
        raise TrainingError("unmeasured_model_architecture")
    if config.get("quantization_config"):
        raise TrainingError("base_snapshot_must_be_unquantized")
    for name in ("train.jsonl", "valid.jsonl", "test.jsonl"):
        _messages(data / name)
    _eval_items(data)
    return manifest


def validate(request):
    if not isinstance(request, dict) or set(request) != {
            "model", "model_revision", "model_files", "data", "dataset_revision",
            "dataset_manifest_checksum", "training", "seed", "adapters", "result"}:
        raise TrainingError("invalid_training_request")
    if (not isinstance(request["model_revision"], str) or request["model_revision"] not in MODEL_REPOS
            or MODEL_REPOS[request["model_revision"]] not in MODEL_SHAPES
            or request["dataset_revision"] != DATASET_REVISION):
        raise TrainingError("unmeasured_revision")
    if type(request["seed"]) is not int or request["seed"] != 1:
        raise TrainingError("invalid_seed")
    plan = request["training"]
    if not isinstance(plan, dict) or set(plan) != set(LIMITS) | {"workload"}:
        raise TrainingError("invalid_training_settings")
    if plan["workload"] not in ("lora", "qlora"):
        raise TrainingError("unsupported_training_workload")
    for name, maximum in LIMITS.items():
        if type(plan[name]) is not int or not 1 <= plan[name] <= maximum:
            raise TrainingError("training_setting_out_of_bounds")
    for name in ("model", "data", "adapters", "result"):
        if not isinstance(request[name], str) or not request[name] or "\0" in request[name]:
            raise TrainingError("invalid_training_path")
    model, data, adapters, result = (Path(request[name]).absolute() for name in
                                     ("model", "data", "adapters", "result"))
    if adapters.exists() or adapters.is_symlink():
        raise TrainingError("adapter_output_exists")
    if result.is_symlink() or result.exists():
        raise TrainingError("result_output_exists")
    if (not adapters.parent.is_dir() or not result.parent.is_dir()
            or adapters.parent.is_symlink() or result.parent.is_symlink()):
        raise TrainingError("invalid_output_directory")
    paths = [path.resolve() for path in (model, data, adapters, result)]
    if any(first == second or first in second.parents or second in first.parents
           for index, first in enumerate(paths) for second in paths[index + 1:]):
        raise TrainingError("overlapping_training_paths")
    return dict(plan), verify_inputs(request)


def framework_versions():
    try:
        versions = {name: importlib.metadata.version(name) for name in VERSIONS}
    except importlib.metadata.PackageNotFoundError:
        raise TrainingError("framework_package_missing") from None
    if versions != VERSIONS:
        raise TrainingError("unmeasured_framework_versions")
    return versions


def driver_version():
    """NVML works on native Linux and WSL; do not infer driver from CUDA toolkit."""
    try:
        library = ctypes.CDLL("libnvidia-ml.so.1")
        initialize = library.nvmlInit_v2
        initialize.argtypes, initialize.restype = [], ctypes.c_int
        get_version = library.nvmlSystemGetDriverVersion
        get_version.argtypes, get_version.restype = [ctypes.c_char_p, ctypes.c_uint], ctypes.c_int
        shutdown = library.nvmlShutdown
        shutdown.argtypes, shutdown.restype = [], ctypes.c_int
        if initialize() != 0:
            raise TrainingError("cuda_driver_unavailable")
        try:
            value = ctypes.create_string_buffer(96)
            if get_version(value, len(value)) != 0:
                raise TrainingError("cuda_driver_unavailable")
            version = value.value.decode("ascii")
        finally:
            shutdown()
    except (OSError, AttributeError, UnicodeError):
        raise TrainingError("cuda_driver_unavailable") from None
    parts = version.split(".")
    if not 2 <= len(parts) <= 3 or any(not part.isdecimal() for part in parts):
        raise TrainingError("cuda_driver_unavailable")
    if tuple(int(part) for part in parts) + (0,) * (3 - len(parts)) < MIN_DRIVER:
        raise TrainingError("cuda_driver_too_old")
    return version


def adapter_artifacts(directory):
    paths = sorted(Path(directory).iterdir())
    if not {"adapter_config.json", "adapter_model.safetensors"} <= {path.name for path in paths}:
        raise TrainingError("adapter_artifacts_missing")
    artifacts = []
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
            raise TrainingError("invalid_adapter_artifact")
        artifacts.append({"path": path.name, "checksum": digest(path), "size_bytes": path.stat().st_size})
    return artifacts


def _absolute_paths(value):
    if isinstance(value, dict):
        return any(_absolute_paths(item) for item in value.values())
    if isinstance(value, list):
        return any(_absolute_paths(item) for item in value)
    return isinstance(value, str) and (value.startswith(("/", "\\", "~")) or bool(re.match(r"[A-Za-z]:[\\/]", value)))


def portable_adapter(directory, revision):
    """PEFT records the staged base path (under this PC's home) in adapter_config.json and in an
    auto-generated model card. The uploaded adapter names the pinned base repo instead and carries no
    local path; the card holds nothing else and is dropped."""
    directory = Path(directory)
    card = directory / "README.md"
    if card.is_symlink() or card.exists() and not card.is_file():
        raise TrainingError("invalid_adapter_artifact")
    card.unlink(missing_ok=True)
    path = directory / "adapter_config.json"
    if path.is_symlink() or not path.is_file():
        raise TrainingError("adapter_artifacts_missing")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise TrainingError("invalid_adapter_artifact")
    config["base_model_name_or_path"] = MODEL_REPOS[revision]
    config["revision"] = revision
    if _absolute_paths(config):
        raise TrainingError("adapter_metadata_not_portable")
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def verify_reload(after_tokens, reloaded_tokens):
    if after_tokens != reloaded_tokens:
        raise TrainingError("adapter_reload_output_mismatch")


def _bnb_native_library(native):
    library = getattr(native, "_lib", None)
    name = getattr(library, "_name", None)
    if (getattr(native, "compiled_with_cuda", False) is not True
            or not isinstance(name, str) or Path(name).name != "libbitsandbytes_cuda130.so"
            or not Path(name).is_file()):
        raise TrainingError("bitsandbytes_cuda130_unavailable")
    return {"library": Path(name).name, "checksum": digest(Path(name)), "compiled_with_cuda": True}


def _execute(request, plan, versions):
    machine = MACHINES.get(platform.machine().lower())
    if platform.system() != "Linux" or machine not in PROFILE_IDS:
        raise TrainingError("unsupported_cuda_platform")
    if machine != "aarch64" and MODEL_REPOS[request["model_revision"]] != "Qwen/Qwen3-0.6B":
        raise TrainingError("unsupported_cuda_platform")
    driver = driver_version()
    import torch

    if not torch.cuda.is_available():
        raise TrainingError("cuda_device_unavailable")
    if (torch.__version__ != VERSIONS["torch"] or not isinstance(torch.version.cuda, str)
            or not torch.version.cuda.startswith("13.0")):
        raise TrainingError("unmeasured_cuda_runtime")
    capability = tuple(torch.cuda.get_device_capability(0))
    if capability < (8, 0) or not torch.cuda.is_bf16_supported():
        raise TrainingError("unsupported_cuda_capability")
    torch.cuda.set_device(0)
    properties = torch.cuda.get_device_properties(0)
    torch.cuda.synchronize(0)
    # Reset once, before any model load; never reset across evaluation or fresh reload.
    torch.cuda.reset_peak_memory_stats(0)
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, set_seed

    set_seed(1)
    bnb_evidence = None
    if plan["workload"] == "qlora":
        import bitsandbytes as bnb
        from bitsandbytes.cextension import lib

        bnb_evidence = _bnb_native_library(lib)
    operation_started = time.monotonic()
    tokenizer = AutoTokenizer.from_pretrained(request["model"], local_files_only=True, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"
    # Read the checkpoint into ordinary memory: on GB10 unified memory the first host->device copy from a
    # memory-mapped safetensors region took ~64-82 s per mapping (each load opens new ones), ~165 s a load;
    # without mmap a load took ~1 s.
    options = {"local_files_only": True, "trust_remote_code": False, "dtype": torch.bfloat16,
               "device_map": {"": 0}, "attn_implementation": "sdpa", "disable_mmap": True}
    if plan["workload"] == "qlora":
        options["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True,
            bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16)

    def base_model():
        loaded = AutoModelForCausalLM.from_pretrained(request["model"], **options)
        if plan["workload"] == "qlora":
            loaded = prepare_model_for_kbit_training(loaded, use_gradient_checkpointing=False)
            quantized = [module for module in loaded.modules() if isinstance(module, bnb.nn.Linear4bit)]
            if not quantized or any(module.weight.device.type != "cuda"
                    or module.weight.quant_state is None or module.weight.quant_type != "nf4"
                    or not module.weight.quant_state.nested or module.compute_dtype != torch.bfloat16
                    for module in quantized):
                raise TrainingError("bitsandbytes_nf4_double_quant_unavailable")
            bnb_evidence["quantized_linear_modules"] = len(quantized)
        if any(parameter.device.type != "cuda" for parameter in loaded.parameters()):
            raise TrainingError("cuda_model_offloaded")
        return loaded

    model = base_model()
    base_bytes = int(model.get_memory_footprint())
    layers = model.config.num_hidden_layers
    adapted_layers = list(range(layers - plan["num_layers"], layers))
    model = get_peft_model(model, LoraConfig(r=plan["lora_rank"], lora_alpha=plan["lora_rank"] * 2,
        lora_dropout=0.0, bias="none", task_type="CAUSAL_LM", target_modules=["q_proj", "v_proj"],
        layers_to_transform=adapted_layers))
    model.config.use_cache = False
    data = Path(request["data"])
    train = dataset_texts(data / "train.jsonl", tokenizer)
    valid = dataset_texts(data / "valid.jsonl", tokenizer)
    evals = _eval_items(data)

    def tokens(texts):
        encoded = tokenizer(texts, padding=True, truncation=True,
                            max_length=plan["max_seq_length"], return_tensors="pt").to("cuda:0")
        labels = encoded["input_ids"].clone()
        labels[encoded["attention_mask"] == 0] = -100
        if int((labels[:, 1:] != -100).sum()) == 0:
            raise TrainingError("training_sequence_has_no_targets")
        return {**encoded, "labels": labels}

    def loss():
        model.eval()
        weighted, count = 0.0, 0
        with torch.inference_mode():
            for index in range(0, len(valid), plan["batch_size"]):
                batch = tokens(valid[index:index + plan["batch_size"]])
                size = int((batch["labels"][:, 1:] != -100).sum())
                value = float(model(**batch).loss)
                if not math.isfinite(value) or value < 0:
                    raise TrainingError("non_finite_validation_loss")
                weighted += value * size
                count += size
        return weighted / count

    def answers():
        model.eval()
        outputs, generated_tokens = [], []
        with torch.inference_mode():
            for item in evals:
                prompt = tokenizer.apply_chat_template([{"role": "user", "content": item["prompt"]}],
                    tokenize=False, add_generation_prompt=True, enable_thinking=False)
                encoded = tokenizer(prompt, return_tensors="pt").to("cuda:0")
                answer = model.generate(**encoded, max_new_tokens=128, do_sample=False,
                    num_beams=1, use_cache=True, pad_token_id=tokenizer.pad_token_id)
                generated = answer[0, encoded["input_ids"].shape[1]:].tolist()
                generated_tokens.append(generated)
                outputs.append(tokenizer.decode(generated, skip_special_tokens=True))
        return outputs, generated_tokens

    before_loss = loss()
    before, _ = answers()
    parameters = [parameter for parameter in model.parameters() if parameter.requires_grad]
    trainable_parameters = sum(parameter.numel() for parameter in parameters)
    if trainable_parameters == 0:
        raise TrainingError("adapter_has_no_trainable_parameters")
    optimizer = torch.optim.AdamW(parameters, lr=LEARNING_RATE)
    torch.cuda.synchronize(0)
    started = time.monotonic()
    training_losses = []
    model.train()
    for iteration in range(plan["iters"]):
        offset = iteration * plan["batch_size"]
        texts = [train[(offset + index) % len(train)] for index in range(plan["batch_size"])]
        optimizer.zero_grad(set_to_none=True)
        value = model(**tokens(texts)).loss
        if not bool(torch.isfinite(value)):
            raise TrainingError("non_finite_training_loss")
        value.backward()
        gradient_norm = torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        if not bool(torch.isfinite(gradient_norm)):
            raise TrainingError("non_finite_training_gradient")
        optimizer.step()
        training_losses.append(float(value.detach()))
    torch.cuda.synchronize(0)
    seconds = time.monotonic() - started
    # Do not retain the final autograd graph/optimizer while measuring fresh-base reload.
    del value, gradient_norm, optimizer, parameters
    after_loss = loss()
    after, after_tokens = answers()
    adapters = Path(request["adapters"])
    adapters.mkdir(mode=0o700, exist_ok=False)
    model.save_pretrained(adapters, safe_serialization=True, save_embedding_layers=False)
    portable_adapter(adapters, request["model_revision"])
    artifacts = adapter_artifacts(adapters)
    del model
    gc.collect()
    torch.cuda.empty_cache()
    model = PeftModel.from_pretrained(base_model(), str(adapters), local_files_only=True,
                                     is_trainable=False)
    model.config.use_cache = False
    reloaded, reloaded_tokens = answers()
    verify_reload(after_tokens, reloaded_tokens)
    if reloaded != after:
        raise TrainingError("adapter_reload_output_mismatch")
    if adapter_artifacts(adapters) != artifacts:
        raise TrainingError("adapter_artifacts_changed")
    torch.cuda.synchronize(0)
    peak_allocated = int(torch.cuda.max_memory_allocated(0))
    peak_reserved = int(torch.cuda.max_memory_reserved(0))
    operation_seconds = time.monotonic() - operation_started
    if bnb_evidence is not None:
        bnb_evidence["cuda130_native_ops_verified"] = True

    def hits(outputs):
        return sum(any(word.casefold() in output.casefold() for word in item["expect"])
                   for item, output in zip(evals, outputs))

    metrics = dict(plan)
    metrics.update(seconds=seconds, seconds_per_iter=seconds / plan["iters"],
        peak_memory_bytes=peak_reserved,
        peak_rss_bytes=int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024,
        validation_loss_before=before_loss, validation_loss_after=after_loss,
        keyword_hits_before=hits(before), keyword_hits_after=hits(after), eval_items=len(evals),
        adapter_bytes=sum(item["size_bytes"] for item in artifacts),
        eval_results=[{"prompt": item["prompt"], "expected_keywords": item["expect"],
                       "before": first, "after": last} for item, first, last in zip(evals, before, after)],
        evaluation_scope="training_facts_memorization")
    return {"metrics": metrics, "artifacts": artifacts, "evidence": {
        "profile_id": PROFILE_IDS[machine], "versions": versions, "cuda": torch.version.cuda,
        "driver_version": driver, "device": properties.name, "device_index": 0,
        "total_memory_bytes": int(properties.total_memory), "compute_capability": list(capability),
        "base_precision": "bf16" if plan["workload"] == "lora" else "nf4-double-quant-bf16-compute",
        "base_memory_bytes": base_bytes, "peak_allocated_bytes": peak_allocated,
        "peak_reserved_bytes": peak_reserved, "memory_scope": "load_train_eval_save_fresh_reload",
        "memory_metric": "pytorch_cuda_max_memory_reserved",
        "memory_limitations": "Torch allocator reserved peak, not full-device VRAM peak; excludes non-Torch allocations",
        "bitsandbytes": bnb_evidence,
        "rss_scope": "process_high_water_mark", "operation_seconds": operation_seconds,
        "trainable_parameters": trainable_parameters, "learning_rate": LEARNING_RATE,
        "seed": 1, "lora_alpha": 2 * plan["lora_rank"], "lora_dropout": 0.0,
        "target_modules": ["q_proj", "v_proj"], "layers_to_transform": adapted_layers,
        "max_new_tokens": 128, "do_sample": False, "enable_thinking": False,
        "training_losses": training_losses, "adapter_reload_exact_greedy_match": True,
        "adapter_reload_outputs": reloaded, "adapter_reload_token_ids": reloaded_tokens,
        "worker_checksum": digest(Path(__file__)), "dataset_revision": request["dataset_revision"],
        "dataset_manifest_checksum": request["dataset_manifest_checksum"],
        "model_revision": request["model_revision"], "model_files": request["model_files"]}}


def _write_result(path, result):
    # The parent supplies a private job directory; exclusive creation forbids clobbering inputs.
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"
    with Path(path).open("x", encoding="utf-8") as target:
        target.write(encoded)


def run(request):
    try:
        plan, _ = validate(request)
        versions = framework_versions()
        result = _execute(request, plan, versions)
        verify_inputs(request)
        result["metrics"]["peak_rss_bytes"] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        result["evidence"]["input_checksums_verified_before_and_after"] = True
    except Exception as exc:
        code = str(exc) if isinstance(exc, TrainingError) else (
            "cuda_out_of_memory" if type(exc).__name__ == "OutOfMemoryError" else "training_execution_failed")
        if isinstance(request, dict) and isinstance(request.get("result"), str):
            _write_result(request["result"], {"error": code})
        if isinstance(exc, TrainingError):
            raise
        raise TrainingError(code) from exc
    _write_result(request["result"], result)
    return result


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
