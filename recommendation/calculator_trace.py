"""Bridge current REC-08 options to analytical calculators.

Measured budgets remain authoritative: for them the result is diagnostic only. For a non-measured
budget (extrapolated, borrowed, fitted) rec08_selector.calculator_policy may exclude the candidate
when the evaluated figure exceeds the selection budget. Catalog architecture is not a resolved
linear-module/tensor layout, and a measured peak is not an allocation coefficient profile.
Missing facts stay null; neither synthetic fixtures nor guessed overheads are loaded here.
"""
import json
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

import rec02_memory as inference
import rec03_lora_memory as lora
import rec04_qlora_memory as qlora

SOURCES = {
    "inference": (inference, "0ceec5127780d36a7d93c4b77fc65bfcd3b29845"),
    "lora": (lora, "e722dc846e3bd12045ff199188d0e5c57ae10164"),
    "qlora": (qlora, "03a70888e1a18920f069d0c56e5ddc565ddf9b8d"),
}
MLX_SOURCE = "93e6d4a6447b3080861985947f0820e76fcb957d"
MLX_DEFAULTS = f"https://github.com/ml-explore/mlx-lm/blob/{MLX_SOURCE}/mlx_lm/lora.py"


def observed(field):
    return field.get("value") if field and field.get("status") == "observed" else None


def wheel_version(runtime, distribution):
    """Read only this pinned wheel closure, not the server's installed Python packages."""
    versions = {name.split("-")[1] for artifact in runtime["extra_artifacts"]
                if (name := unquote(PurePosixPath(urlsplit(artifact["source"]).path).name)).endswith(".whl")
                and name.split("-")[0] == distribution}
    return versions.pop() if len(versions) == 1 else None


def fixed_recipe(runtime):
    if (runtime["name"], runtime["source_revision"]) == ("mlx-lm", MLX_SOURCE):
        return {"reference": MLX_DEFAULTS, "gradient_accumulation": 1,
                "checkpointing": False, "optimizer": "adam", "bias": "none",
                "modules_to_save": [], "learning_rate": 1e-5, "lora_scale": 20.0,
                "lora_dropout": 0.0, "target_modules": None,
                "unresolved": ["resolved_linear_modules", "adapter_dtype", "quantized_tensor_layout"]}
    if (runtime["profile_id"], runtime["version"], runtime["source_revision"]) == (
            "pytorch-2-9-1-cu130-qwen3-training-v1-linux-x86-64", "2.9.1+cu130",
            "d38164a545b4a4e4e0cf73ce67173f70574890b6"):
        return {"reference": "agent/src/compass_agent/cuda_training_product_child.py",
                "gradient_accumulation": 1, "checkpointing": False, "optimizer": "adamw",
                "bias": "none", "modules_to_save": [], "learning_rate": 5e-4,
                "lora_dropout": 0.0, "lora_alpha_multiplier": 2,
                "target_modules": ["q_proj", "v_proj"], "compute_dtype": "bfloat16",
                "paged_optimizer": False, "cpu_offload": False,
                "unresolved": ["resolved_linear_modules", "adapter_dtype", "quantized_tensor_layout"]}
    return {"reference": None, "gradient_accumulation": None, "checkpointing": None,
            "optimizer": None, "bias": None, "modules_to_save": None,
            "unresolved": ["fixed_runtime_recipe"]}


def evaluate_option(*, option, configuration, record, runtime, target, report,
                    host_pool_id, addressable_limit, limit_source, reserved_bytes,
                    evidence_as_of, dataset, memory_basis):
    """Return the exact calculator input and honest result for a pre-existing option.

    It cannot create an option, lower its memory budget or grant execution consent.
    """
    workload = configuration["workload"]
    module, commit = SOURCES[workload]
    device = next((item for item in report["gpu_inventory"]["devices"]
                   if item["id"] == target["device_id"]), {})
    pools = {item["id"]: {"id": item["id"], "kind": item["kind"], "scope": item["scope"],
                          "available_bytes": observed(item["available_bytes"]),
                          "reserved_bytes": reserved_bytes if item["id"] == target["memory_pool_id"] else None}
             for item in report["memory"]["pools"]}
    target_pool = pools[target["memory_pool_id"]]
    host_pool = pools.get(host_pool_id)
    hardware = {"report_id": target["report_id"], "runtime_id": runtime["profile_id"],
                "device_id": target["device_id"], "target_pool": target_pool,
                "host_pool": None if target_pool["id"] == host_pool_id else host_pool,
                "addressable_limit_bytes": addressable_limit}
    architecture = record.get("architecture") or {}
    identity = {"model_id": record["model_id"], "revision": record["revision"],
                "checksum": record["checksum"], "license": record.get("license"),
                "metadata_reference": record.get("source")}
    precision = configuration["precision"]
    diagnostic = {
        "calculator": module.__name__, "upstream_commit": commit,
        "effect": "diagnostic_only" if memory_basis == "measured" else "selection_policy",
        "execution_authorized": False, "selection_memory_bytes": option["memory_bytes"],
        "selection_memory_source": "measured" if memory_basis == "measured" else "estimated",
        "selection_memory_basis": memory_basis,
        "selection_memory_reference": option["memory_reference"],
        "selection_support_reference": option["support_reference"],
        "selection_configuration": configuration, "runtime": runtime, "dataset": dataset,
        "addressable_limit_source": limit_source,
        "boundary": "Analytical estimates never replace REC-08 evidence budgets or actual CUDA training measurements.",
    }
    if workload == "inference":
        topology = ("unified" if target_pool["kind"] == "shared_system" else
                    "cpu" if target["device_id"] == "cpu" else
                    "discrete" if target_pool["kind"] == "dedicated_vram" else "unknown")
        raw = {"model": identity | {
                    "artifact_bytes": record.get("size_bytes"),
                    "parameter_count": architecture.get("parameters"), "tensors": None,
                    "cache_layout": None, "layers": architecture.get("layers"),
                    "kv_heads": architecture.get("kv_heads"), "key_head_dim": architecture.get("head_dim"),
                    "value_head_dim": None, "max_context_tokens": architecture.get("context_length")},
               "configuration": {key: configuration[key] for key in
                                 ("runner", "backend", "backend_version", "os", "precision", "context_tokens")} | {
                    "architecture": target["architecture"], "parallel_sequences": 1,
                    "prompt_batch_tokens": configuration["batch_size"],
                    "key_cache_dtype": None, "value_cache_dtype": None},
               "profile": None, "hardware": {
                    "report_id": target["report_id"], "runtime_id": runtime["profile_id"],
                    "device_id": target["device_id"], "accelerator": configuration["accelerator"],
                    "topology": topology, "os": target["os"], "architecture": target["architecture"],
                    "runtime_backend": target["runtime_backend"], "target_pool_id": target_pool["id"],
                    "host_pool_id": host_pool_id, "addressable_memory_limit_bytes": addressable_limit,
                    "pools": [pool | {"reservation_policy_revision": None} for pool in pools.values()]},
               "cell": {"task": "inference", "runner": configuration["runner"], "os": target["os"],
                        "accelerator": configuration["accelerator"], "backend": configuration["backend"],
                        "backend_version": configuration["backend_version"], "precision": precision,
                        "model": record["model_id"], "revision": record["revision"], "license": record.get("license")},
               "evidence": [], "evidence_as_of": evidence_as_of.isoformat(), "placeholder": False}
        if configuration["runner"] not in {"cpu-native", "mlx-native", "cuda-worker"}:
            return diagnostic | {"request": raw, "result": None, "status": "not_applicable",
                                 "reason": "REC-02 has no contract for this REC-06/08 runner; no CPU fallback is substituted."}
        request_type = inference.EstimateRequest
    else:
        recipe = fixed_recipe(runtime)
        diagnostic["fixed_runtime_recipe"] = recipe
        plan = configuration["training"]
        common = {"dataset_revision": plan["dataset_revision"], "sequence_length": plan["max_seq_length"],
                  "micro_batch": configuration["batch_size"],
                  **{key: recipe[key] for key in ("gradient_accumulation", "checkpointing", "optimizer", "bias", "modules_to_save")},
                  "adapter_dtype": None}
        mlx = runtime["name"] == "mlx-lm"
        library = "mlx-lm" if mlx else "peft"
        backend_version = wheel_version(runtime, "mlx" if mlx else "torch")
        library_version = wheel_version(runtime, "mlx_lm" if mlx else "peft")
        container_format = "safetensors" if record["format"] in {"mlx", "safetensors-snapshot"} else record["format"]
        raw = {"schema_version": "rec03-v1-draft" if workload == "lora" else "rec04-v1-draft",
               "hardware": hardware, "as_of": evidence_as_of.isoformat(), "placeholder": False}
        if workload == "lora":
            raw.update(model=identity | {"parameters": architecture.get("parameters"), "format": container_format,
                       "weight_dtype": {"bf16": "bfloat16", "f16": "float16", "f32": "float32"}.get(precision, precision)},
                       backend={"runner": configuration["runner"], "name": configuration["backend"],
                                "version": backend_version, "training_library": library,
                                "training_library_version": library_version, "os": target["os"],
                                "accelerator": target.get("gpu_vendor")},
                       training=common | {"modules": None}, profile=None, evidence=[])
            request_type = lora.Request
        else:
            raw.update(model=identity | {"format": container_format, "total_parameters": architecture.get("parameters"),
                       "tensors": None, "unquantized_parameters": None, "unquantized_dtype": None,
                       "quantization": "mlx-affine" if mlx and precision in {"4bit", "8bit"} else precision,
                       "double_quantization": False if mlx else True if precision == "nf4" else None},
                       environment={"runner": configuration["runner"], "backend": configuration["backend"],
                       "backend_version": backend_version, "training_library": library,
                       "training_library_version": library_version, "quantization_library": "mlx" if mlx else "bitsandbytes",
                       "quantization_library_version": wheel_version(runtime, "mlx" if mlx else "bitsandbytes"),
                       "os": target["os"], "gpu_vendor": target.get("gpu_vendor"),
                       "gpu_architecture": observed(device.get("architecture")),
                       "driver_version": observed(device.get("driver_version"))},
                       training=common | {"targets": None, "compute_dtype": recipe.get("compute_dtype"),
                       "paged_optimizer": False if mlx else recipe.get("paged_optimizer"),
                       "cpu_offload": False if mlx else recipe.get("cpu_offload")},
                       allocation=None, support_claims=[])
            request_type = qlora.Request
    try:
        parsed = request_type.model_validate_json(json.dumps(raw))
    except ValidationError as exc:
        return diagnostic | {"request": raw, "result": None, "status": "invalid_request",
                             "validation_errors": exc.errors(include_url=False, include_context=False)}
    result = module.estimate(parsed).model_dump(mode="json")
    return diagnostic | {"request": raw, "result": result, "status": result["status"],
                         "applicability": "outside_calculator_scope" if result["status"] == "unsupported" else
                                          "incomplete" if result["status"] == "needs_information" else "evaluated"}
