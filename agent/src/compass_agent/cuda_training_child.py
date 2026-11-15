"""Native CUDA PEFT LoRA/QLoRA worker; local pinned inputs only, no product lease dispatch."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import re
import resource
import sys
import time

VERSIONS = {"torch": "2.14.0a0+b2c75dd062.nv26.9.68203377", "transformers": "5.17.0",
            "peft": "0.21.2", "accelerate": "1.15.0", "bitsandbytes": "0.50.2",
            "safetensors": "0.8.0", "tokenizers": "0.23.2"}
DATASET_REVISION = "85575f5ada9a2f39228c577641218eac27426e4c"
MODEL_REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return "sha256:" + result.hexdigest()


def dataset_texts(path, tokenizer):
    """Preserve text rows; apply the same non-thinking chat template to message rows as eval."""
    values = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if not isinstance(item, dict):
            raise ValueError("invalid_training_rows")
        if set(item) == {"text"} and isinstance(item["text"], str) and item["text"]:
            values.append(item["text"])
            continue
        messages = item.get("messages")
        if (set(item) != {"messages"} or not isinstance(messages, list) or len(messages) != 2
                or any(not isinstance(row, dict) for row in messages)
                or [row.get("role") for row in messages] != ["user", "assistant"]
                or any(set(row) != {"role", "content"} or not isinstance(row["content"], str)
                       or not row["content"] for row in messages)):
            raise ValueError("invalid_training_rows")
        values.append(tokenizer.apply_chat_template(messages, tokenize=False,
                      add_generation_prompt=False, enable_thinking=False))
    if not values:
        raise ValueError("invalid_training_rows")
    return values


def validate(request):
    """Validate the exact measured scope before loading a framework or allocating GPU memory."""
    if request.get("model_revision") != MODEL_REVISION or request.get("dataset_revision") != DATASET_REVISION:
        raise ValueError("unmeasured_revision")
    plan = request["training"]
    if plan["workload"] not in {"lora", "qlora"}:
        raise ValueError("unsupported_training_workload")
    for name, maximum in {"iters": 200, "lora_rank": 32, "num_layers": 28,
                          "batch_size": 4, "max_seq_length": 512}.items():
        if type(plan[name]) is not int or not 1 <= plan[name] <= maximum:
            raise ValueError("training_setting_out_of_bounds")
    rate = plan["learning_rate"]
    if type(rate) not in (float, int) or not math.isfinite(rate) or not 0 < rate <= 0.001:
        raise ValueError("learning_rate_out_of_bounds")
    if type(request["seed"]) is not int or not 0 <= request["seed"] <= 2**32 - 1:
        raise ValueError("invalid_seed")
    data = Path(request["data"])
    manifest_path = data / "manifest.json"
    if digest(manifest_path) != request["dataset_manifest_checksum"]:
        raise ValueError("dataset_manifest_checksum_mismatch")
    manifest = json.loads(manifest_path.read_text())
    if (manifest["revision"] != DATASET_REVISION or manifest["license"] != "CC0-1.0"
            or set(manifest["files"]) != {"train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json"}):
        raise ValueError("dataset_manifest_invalid")
    for name, pin in manifest["files"].items():
        path = data / name
        if path.is_symlink() or path.stat().st_size != pin["size_bytes"] or digest(path) != pin["checksum"]:
            raise ValueError("dataset_file_checksum_mismatch")
    model_path = Path(request["model"])
    config = json.loads((model_path / "config.json").read_text())
    if config.get("model_type") != "qwen3" or config.get("num_hidden_layers") != 28 or config.get("hidden_size") != 1024:
        raise ValueError("unmeasured_model_architecture")
    if config.get("quantization_config"):
        raise ValueError("base_snapshot_must_be_unquantized")
    files = request["model_files"]
    if (not isinstance(files, list) or not files or len(files) > 32
            or "model.safetensors" not in {item["path"] for item in files}):
        raise ValueError("model_file_pins_missing")
    for item in files:
        name = item["path"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            raise ValueError("invalid_model_path")
        path = model_path / name
        if (path.is_symlink() or path.stat().st_size != item["size_bytes"]
                or digest(path) != item["checksum"]):
            raise ValueError("model_file_checksum_mismatch")
    required = {"config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"}
    if not required <= {item["path"] for item in files}:
        raise ValueError("model_file_pins_missing")
    return plan, manifest


def run(request):
    plan, manifest = validate(request)
    versions = {name: importlib.metadata.version(name) for name in VERSIONS}
    if versions != VERSIONS:
        raise RuntimeError("unmeasured_framework_versions")
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, set_seed

    if not torch.cuda.is_available() or torch.cuda.get_device_capability(0) != (12, 1):
        raise RuntimeError("unmeasured_cuda_device")
    set_seed(request["seed"])
    torch.set_num_threads(8)
    model_path = request["model"]
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    options = {"local_files_only": True, "trust_remote_code": False, "dtype": torch.bfloat16,
               "device_map": {"": 0}, "attn_implementation": "sdpa"}
    if plan["workload"] == "qlora":
        options["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16)

    def base_model():
        loaded = AutoModelForCausalLM.from_pretrained(model_path, **options)
        if plan["workload"] == "qlora":
            # PEFT promotes nonquantized layers to fp32; reload must reproduce that precision.
            loaded = prepare_model_for_kbit_training(loaded, use_gradient_checkpointing=False)
        return loaded

    model = base_model()
    base_bytes = int(model.get_memory_footprint())
    total_layers = model.config.num_hidden_layers
    if plan["num_layers"] > total_layers:
        raise ValueError("too_many_adapter_layers")
    model = get_peft_model(model, LoraConfig(r=plan["lora_rank"], lora_alpha=plan["lora_rank"] * 2,
        lora_dropout=0.0, bias="none", task_type="CAUSAL_LM", target_modules=["q_proj", "v_proj"],
        layers_to_transform=list(range(total_layers - plan["num_layers"], total_layers))))
    model.config.use_cache = False
    data = Path(request["data"])

    train = dataset_texts(data / "train.jsonl", tokenizer)
    valid = dataset_texts(data / "valid.jsonl", tokenizer)
    evals = json.loads((data / "eval_prompts.json").read_text())
    if not isinstance(evals, list) or not 1 <= len(evals) <= 32:
        raise ValueError("invalid_eval_prompts")

    def tokens(texts):
        encoded = tokenizer(texts, padding=True, truncation=True,
                            max_length=plan["max_seq_length"], return_tensors="pt").to("cuda")
        labels = encoded["input_ids"].clone()
        labels[encoded["attention_mask"] == 0] = -100
        return {**encoded, "labels": labels}

    def loss():
        model.eval()
        losses, counts = [], []
        with torch.inference_mode():
            for index in range(0, len(valid), plan["batch_size"]):
                batch = tokens(valid[index:index + plan["batch_size"]])
                count = int((batch["labels"][:, 1:] != -100).sum())
                losses.append(float(model(**batch).loss) * count)
                counts.append(count)
        return sum(losses) / sum(counts)

    def answers():
        model.eval()
        outputs = []
        with torch.inference_mode():
            for item in evals:
                prompt = tokenizer.apply_chat_template([{"role": "user", "content": item["prompt"]}],
                    tokenize=False, add_generation_prompt=True, enable_thinking=False)
                encoded = tokenizer(prompt, return_tensors="pt").to("cuda")
                answer = model.generate(**encoded, max_new_tokens=128, do_sample=False, use_cache=True,
                                        pad_token_id=tokenizer.pad_token_id)
                outputs.append(tokenizer.decode(answer[0, encoded["input_ids"].shape[1]:], skip_special_tokens=True))
        return outputs

    before_loss, before = loss(), answers()
    parameters = [parameter for parameter in model.parameters() if parameter.requires_grad]
    trainable_parameters = sum(parameter.numel() for parameter in parameters)
    optimizer = torch.optim.AdamW(parameters, lr=plan["learning_rate"])
    torch.cuda.reset_peak_memory_stats()
    torch.cuda.synchronize()
    started = time.monotonic()
    training_losses = []
    model.train()
    for iteration in range(plan["iters"]):
        offset = (iteration * plan["batch_size"]) % len(train)
        texts = [train[(offset + item) % len(train)] for item in range(plan["batch_size"])]
        optimizer.zero_grad(set_to_none=True)
        value = model(**tokens(texts)).loss
        if not torch.isfinite(value):
            raise RuntimeError("non_finite_training_loss")
        value.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        optimizer.step()
        training_losses.append(float(value.detach()))
    torch.cuda.synchronize()
    seconds = time.monotonic() - started
    peak_memory = torch.cuda.max_memory_allocated()
    peak_reserved = torch.cuda.max_memory_reserved()
    after_loss, after = loss(), answers()
    adapters = Path(request["adapters"])
    adapters.mkdir(mode=0o700, exist_ok=False)
    model.save_pretrained(adapters, safe_serialization=True)
    artifacts = [{"path": path.name, "checksum": digest(path), "size_bytes": path.stat().st_size}
                 for path in sorted(adapters.iterdir()) if path.is_file()]
    # Reload the saved adapter into a fresh quantization-identical base, not the already-mutated model.
    del optimizer, parameters, model
    import gc
    gc.collect()
    torch.cuda.empty_cache()
    model = PeftModel.from_pretrained(base_model(), str(adapters), local_files_only=True,
                                      is_trainable=False)
    reloaded = answers()
    reload_matches = reloaded == after

    def hits(outputs):
        return sum(any(word.casefold() in output.casefold() for word in item["expect"])
                   for item, output in zip(evals, outputs))

    metrics = {name: plan[name] for name in ("workload", "iters", "lora_rank", "num_layers", "batch_size", "max_seq_length")}
    metrics.update(seconds=round(seconds, 4), seconds_per_iter=round(seconds / plan["iters"], 6),
        peak_memory_bytes=peak_memory, peak_rss_bytes=int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024,
        validation_loss_before=before_loss, validation_loss_after=after_loss,
        keyword_hits_before=hits(before), keyword_hits_after=hits(after), eval_items=len(evals),
        adapter_bytes=sum(item["size_bytes"] for item in artifacts),
        eval_results=[{"prompt": item["prompt"], "expected_keywords": item["expect"], "before": first, "after": last}
                      for item, first, last in zip(evals, before, after)], evaluation_scope="training_facts_memorization")
    result = {"metrics": metrics, "artifacts": artifacts, "evidence": {"versions": versions,
        "cuda": torch.version.cuda, "device": torch.cuda.get_device_name(0), "compute_capability": [12, 1],
        "base_precision": "bf16" if plan["workload"] == "lora" else "nf4-double-quant-bf16-compute",
        "base_memory_bytes": base_bytes, "peak_reserved_bytes": peak_reserved,
        "trainable_parameters": trainable_parameters,
        "learning_rate": plan["learning_rate"], "target_modules": ["q_proj", "v_proj"],
        "training_losses": training_losses, "adapter_reload_exact_greedy_match": reload_matches,
        "adapter_reload_outputs": reloaded, "worker_checksum": digest(Path(__file__)),
        "dataset_revision": manifest["revision"], "dataset_manifest_checksum": request["dataset_manifest_checksum"],
        "model_revision": request["model_revision"], "model_files": request["model_files"],
        "product_dispatch": "not_integrated"}}
    Path(request["result"]).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
    if not reload_matches:
        raise RuntimeError("adapter_reload_output_mismatch")


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_text()))
