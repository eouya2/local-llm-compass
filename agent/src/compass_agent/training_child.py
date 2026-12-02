"""Trusted worker script executed by the staged, pinned MLX interpreter (not a model plugin)."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import resource
import sys
import time
from types import SimpleNamespace


def _absolute_paths(value):
    if isinstance(value, dict):
        return any(_absolute_paths(item) for item in value.values())
    if isinstance(value, list):
        return any(_absolute_paths(item) for item in value)
    return isinstance(value, str) and (value.startswith(("/", "\\", "~")) or bool(re.match(r"[A-Za-z]:[\\/]", value)))


def portable_adapter_config(directory, base_model, dataset_id):
    """mlx-lm saves its training arguments, including this PC's staged model/data/adapter paths, as the
    adapter config. The uploaded config names the base repo and dataset instead; loading an adapter
    reads only its LoRA settings."""
    path = Path(directory) / "adapter_config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config.update(model=base_model, data=dataset_id, adapter_path=".")
    if _absolute_paths(config):
        raise ValueError("adapter_metadata_not_portable")
    path.write_text(json.dumps(config, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")


def evaluation(evals, before, after):
    """Before/after answers per prompt. Keyword hits count only prompts that have keywords; when none
    has any (an owner's uploaded dataset) the answers and validation loss are the whole comparison."""
    def hits(outputs):
        return sum(any(word.casefold() in answer.casefold() for word in item["expect"])
                   for item, answer in zip(evals, outputs))

    return {"keyword_hits_before": hits(before), "keyword_hits_after": hits(after), "eval_items": len(evals),
            "eval_results": [{"prompt": item["prompt"], "expected_keywords": item["expect"],
                              "before": first, "after": last} for item, first, last in zip(evals, before, after)],
            "evaluation_scope": ("training_facts_memorization" if any(item["expect"] for item in evals)
                                 else "validation_prompt_responses")}


def validate_base_precision(workload, config):
    expected = {"lora": 8, "qlora": 4}.get(workload)
    quantization = config.get("quantization")
    if expected is None or not isinstance(quantization, dict) or quantization.get("bits") != expected:
        raise ValueError("Training workload does not match base precision")


def run(request):
    import mlx.core as mx
    import numpy as np
    from mlx_lm import generate, load
    from mlx_lm.lora import CONFIG_DEFAULTS, train_model
    from mlx_lm.sample_utils import make_sampler
    from mlx_lm.tuner.datasets import CacheDataset, load_dataset
    from mlx_lm.tuner.trainer import evaluate

    plan = request["training"]
    np.random.seed(request["seed"])
    mx.random.seed(request["seed"])
    if not mx.metal.is_available() or mx.default_device() != mx.gpu:
        raise RuntimeError("MLX GPU unavailable")
    validate_base_precision(plan["workload"], json.loads((Path(request["model"]) / "config.json").read_text()))
    model, tokenizer = load(request["model"], tokenizer_config={"trust_remote_code": False},
                            trust_remote_code=False)
    args = copy.deepcopy(CONFIG_DEFAULTS)
    args.update(model=request["model"], data=request["data"], train=True,
                adapter_path=request["adapters"], seed=request["seed"],
                batch_size=plan["batch_size"], num_layers=plan["num_layers"],
                iters=plan["iters"], max_seq_length=plan["max_seq_length"],
                save_every=plan["iters"] + 1, steps_per_eval=plan["iters"],
                val_batches=-1, report_to=None, trust_remote_code=False)
    args["lora_parameters"]["rank"] = plan["lora_rank"]
    args = SimpleNamespace(**args)
    train_set, valid_set, _ = load_dataset(args, tokenizer)
    evals = json.loads((Path(request["data"]) / "eval_prompts.json").read_text())

    def loss():
        return float(evaluate(model, CacheDataset(valid_set), batch_size=plan["batch_size"],
                              num_batches=-1, max_seq_length=plan["max_seq_length"]))

    def answers():
        model.eval()
        outputs = []
        for item in evals:
            prompt = tokenizer.apply_chat_template(
                [{"role": "user", "content": item["prompt"]}], tokenize=False,
                add_generation_prompt=True, enable_thinking=False)
            outputs.append(generate(model, tokenizer, prompt=prompt, max_tokens=128,
                                    sampler=make_sampler(temp=0), verbose=False))
        return outputs

    before_loss = loss()
    before = answers()
    mx.reset_peak_memory()
    started = time.monotonic()
    train_model(args, model, train_set, valid_set)
    mx.synchronize()
    seconds = time.monotonic() - started
    peak_memory = int(mx.get_peak_memory())
    after_loss = loss()
    after = answers()
    comparison = evaluation(evals, before, after)
    portable_adapter_config(request["adapters"], request["base_model"], plan["dataset"]["dataset_id"])
    artifacts = []
    for name in ("adapter_config.json", "adapters.safetensors"):
        path = Path(request["adapters"]) / name
        data = path.read_bytes()
        artifacts.append({"path": name, "checksum": "sha256:" + hashlib.sha256(data).hexdigest(),
                          "size_bytes": len(data)})
    metrics = {key: plan[key] for key in ("workload", "iters", "lora_rank", "num_layers", "batch_size",
                                         "max_seq_length")}
    metrics.update(seconds=round(seconds, 4), seconds_per_iter=round(seconds / plan["iters"], 6),
                   peak_memory_bytes=peak_memory,
                   peak_rss_bytes=int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
                   validation_loss_before=before_loss, validation_loss_after=after_loss,
                   adapter_bytes=sum(item["size_bytes"] for item in artifacts), **comparison)
    Path(request["result"]).write_text(json.dumps({"metrics": metrics, "artifacts": artifacts},
                                                ensure_ascii=False, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
