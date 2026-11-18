"""Synthetic CUDA admission fixtures only: no GPU, training run or hardware claim."""
import copy
import json

from catalog_seed import load_demo_models
from contract import ROOT
import cuda_training
from cuda_training import memory_budget, memory_need, runtime_bundle_checksum
from runtime_profiles import select_runtimes

SOURCE = "https://example.com/test-only/synthetic-cuda-training"
EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def record():
    return next(item for item in load_demo_models() if item["format"] == "safetensors-snapshot")


def runtime(report, workload="qlora"):
    return next(item["runtime"] for item in select_runtimes(report, workload) if item["runtime"]["name"] == "pytorch")


def measurement(report, dataset, workload="qlora"):
    model = record()
    selected = runtime(report, workload)
    device = report["gpu_inventory"]["devices"][0]
    pool = next(item for item in report["memory"]["pools"] if item["id"] in device["memory_pool_ids"])
    unified = pool["kind"] == "shared_system"
    common = {"os": "linux", "architecture": report["system"]["architecture"]["value"],
              "execution_context": report["system"]["execution_context"]["value"],
              "cpu_model": report["cpu"]["model"]["value"], "gpu_model": device["model"]["value"],
              "driver_version": device["driver_version"]["value"]}
    platform = common | ({"memory_pool_kind": "shared_system", "shared_memory_total_bytes": pool["total_bytes"]["value"],
                          "compute_capability": "12.1"} if unified else
                         {"device_kind": "discrete", "dedicated_vram_total_bytes": pool["total_bytes"]["value"],
                          "compute_capability": "8.9"})
    configuration = {
        "schema_version": "config-v1", "backend": "pytorch", "backend_version": selected["version"],
        "model_id": model["model_id"], "model_revision": model["revision"], "workload": workload,
        "context_length": 512, "batch_size": 2, "quantization": "bf16" if workload == "lora" else "nf4",
        "training": {"dataset_revision": dataset["revision"], "lora_rank": 8, "num_layers": 8,
                     "iters": 120, "max_seq_length": 512}}
    return {
        "schema_version": "cuda-training-measurement-v1", "collected_at": report["created_at"],
        "memory_metric": cuda_training.UNIFIED_METRIC if unified else cuda_training.DISCRETE_METRIC,
        "runtime": {"profile_id": selected["profile_id"], "bundle_checksum": runtime_bundle_checksum(selected)},
        "model": {"model_id": model["model_id"], "revision": model["revision"], "checksum": model["checksum"]},
        "dataset": {key: dataset[key] for key in ("dataset_id", "revision", "checksum")},
        "platform": platform,
        "configuration": configuration,
        "training_metrics": copy.deepcopy(EXAMPLES["TrainingMetrics"]) | {"workload": workload},
        "artifacts": [{"path": "adapter_config.json", "checksum": "sha256:" + "a" * 64, "size_bytes": 3},
                      {"path": "adapter_model.safetensors", "checksum": "sha256:" + "b" * 64, "size_bytes": 7}],
        "status": "succeeded", "adapter_reload_verified": True, "server_consent_verified": False,
    }


def option(report, dataset, workload="qlora"):
    from rec06_contract import load_catalog

    measured = measurement(report, dataset, workload)
    selected = runtime(report, workload)
    config = measured["configuration"]
    validated = cuda_training.Measurement.model_validate_json(json.dumps(measured))
    platform_id = cuda_training.platform_id(validated)
    row = next(item for item in load_catalog(ROOT.parent / "recommendation/contracts/rec06/catalog.json").rows
               if item.id == platform_id + "-" + workload)
    return {
        "model_id": measured["model"]["model_id"], "model_revision": measured["model"]["revision"],
        "model_checksum": measured["model"]["checksum"], "runtime_checksum": selected["checksum"],
        "runtime_bundle_checksum": measured["runtime"]["bundle_checksum"], "cuda_training_measurement": measured,
        "platform_id": platform_id, "backend": "cuda", "cpu_model": measured["platform"]["cpu_model"],
        "context_tokens": 512, "max_context_tokens": 512, "batch_size": 2,
        "memory_bytes": memory_budget(memory_need(validated)),
        "memory_confidence": "medium", "memory_reference": SOURCE, "support_reference": SOURCE,
        "collected": measured["collected_at"][:10], "expires": "2099-12-31",
        "platform_conditions": {condition: [SOURCE] for condition in row.conditions},
        "quality_rank": 1, "speed_rank": 1,
        "training": config["training"] | {"workload": workload, "seconds_per_iter": 0.5, "reference": SOURCE},
    }
