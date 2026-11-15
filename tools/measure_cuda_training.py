"""Run inside the measured native CUDA image, with a private disposable workspace mount.

No SSH, package installation, image modification, or product job dispatch. Downloads only
Qwen/Qwen3-0.6B at its measured immutable revision into the caller's workspace when requested.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

MODEL_REVISION = "c1899de289a04d12100db370d81485cdf75e47ca"
DATASET_REVISION = "85575f5ada9a2f39228c577641218eac27426e4c"
IMAGE_ID = "sha256:af419b805f5a73ed14de1ca7ce9a18f85d9bbf7ab2c60e3b87600088f4f6fab5"


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            result.update(chunk)
    return "sha256:" + result.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--download-model", action="store_true")
    parser.add_argument("--workload", choices=("lora", "qlora"), action="append")
    parser.add_argument("--iters", type=int, default=64)
    args = parser.parse_args()
    os.umask(0o077)
    workspace = args.workspace.resolve(strict=True)
    model = workspace / "model"
    if args.download_model:
        os.environ["HF_HOME"] = str(workspace / "hf-cache")
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from huggingface_hub import snapshot_download
        snapshot_download("Qwen/Qwen3-0.6B", revision=MODEL_REVISION, local_dir=model,
                          cache_dir=workspace / "hf-cache", token=False,
                          allow_patterns=["*.json", "*.safetensors", "*.txt", "LICENSE"])
    files = [{"path": path.name, "checksum": digest(path), "size_bytes": path.stat().st_size}
             for path in sorted(model.iterdir()) if path.is_file() and not path.name.startswith(".")]
    manifest = args.dataset.resolve(strict=True) / "manifest.json"
    for workload in args.workload or ("lora", "qlora"):
        output = workspace / workload
        output.mkdir(mode=0o700)
        request = {"model": str(model), "model_revision": MODEL_REVISION, "model_files": files,
            "data": str(manifest.parent), "dataset_revision": DATASET_REVISION,
            "dataset_manifest_checksum": digest(manifest), "seed": 17,
            "adapters": str(output / "adapters"), "result": str(output / "result.json"),
            "training": {"workload": workload, "iters": args.iters, "lora_rank": 8,
                         "num_layers": 8, "batch_size": 1, "max_seq_length": 128, "learning_rate": 0.0005}}
        request_path = output / "request.json"
        request_path.write_text(json.dumps(request))
        subprocess.run([sys.executable, str(args.worker.resolve(strict=True)), str(request_path)],
                       check=True, timeout=600, env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        result = json.loads((output / "result.json").read_text())
        result["evidence"]["expected_container_image_id"] = IMAGE_ID
        result["evidence"]["image_registry_digest"] = None
        result["evidence"]["image_scope"] = "Caller must launch this existing local image ID; helper cannot attest container identity"
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        metrics = result["metrics"]
        print(json.dumps({"workload": workload, "validation_loss_before": metrics["validation_loss_before"],
            "validation_loss_after": metrics["validation_loss_after"],
            "keyword_hits_before": metrics["keyword_hits_before"], "keyword_hits_after": metrics["keyword_hits_after"],
            "eval_items": metrics["eval_items"], "seconds_per_iter": metrics["seconds_per_iter"],
            "peak_memory_bytes": metrics["peak_memory_bytes"], "adapter_bytes": metrics["adapter_bytes"],
            "adapter_reload_exact_greedy_match": result["evidence"]["adapter_reload_exact_greedy_match"]}), flush=True)


if __name__ == "__main__":
    main()
