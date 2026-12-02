"""Memory policy for the fixed 2 × 512, rank-8, last-8-layer dense Qwen3 recipes.

Never fit from inference measurements. The references establish the runtime and model family,
not the peak, throughput or success of a Compass run on an unmeasured model.
"""
import model_manifests
from cuda_training import MAX_BYTES, PROFILE_AARCH64, memory_budget, memory_need

MLX = "mlx-lm-0-32-2-macos-aarch64"
REFERENCES = {
    MLX: "https://github.com/ml-explore/mlx-lm/blob/v0.32.2/mlx_lm/LORA.md#memory-issues",
    PROFILE_AARCH64: "https://build.nvidia.com/spark/nemo-fine-tune/instructions",
}
REASON = ("같은 학습 방식의 실측과 고정된 모델 파일 크기로 메모리를 추정했습니다. "
          "이 설정의 학습 속도·품질·성공은 확인되지 않았으며 실제 메모리가 부족할 수 있습니다.")


def compatible(record, runtime, workload):
    """Only the immutable snapshots covered by the product's MLX/CUDA training runners."""
    profile = runtime["profile_id"]
    if profile not in REFERENCES or record.get("gated") or record.get("origin", "curated") != "curated":
        return False
    mlx = profile == MLX
    architecture = record.get("architecture") or {}
    if (record.get("format") != ("mlx" if mlx else "safetensors-snapshot")
            or record.get("quantization") != (("8bit" if workload == "lora" else "4bit") if mlx else "bf16")
            or architecture.get("family") != "qwen3" or architecture.get("is_moe")
            or architecture.get("layers", 0) < 8 or architecture.get("context_length", 0) < 512):
        return False
    table = model_manifests.MANIFESTS if mlx else model_manifests.TORCH_MANIFESTS
    pin = table.get((record["model_id"], record["revision"]))
    return bool(pin and record["source"] == model_manifests.TREE.format(**pin)
                and record["checksum"] == model_manifests.digest(pin)
                and record["size_bytes"] == sum(f["size_bytes"] for f in pin["files"]))


def budget(anchor, source_bytes, target_bytes):
    """Estimate only for the anchor's precision, runtime, batch, sequence, rank and trained layers.

    MLX scales the all-in measured training budget by snapshot size. Spark keeps its measured
    framework/RSS floor and reserves the growth of two BF16 copies (host load + device); it does
    not discount the staging peak for NF4. Never scale down the anchor. Apply the product's
    additional 20% / 512 MiB margin and half-GiB rounding. Not an upper bound or an OOM guarantee.
    """
    if anchor.cuda_training_measurement is None:
        peak = (anchor.memory_bytes * max(source_bytes, target_bytes) + source_bytes - 1) // source_bytes
    else:
        peak = memory_need(anchor.cuda_training_measurement) + 2 * max(0, target_bytes - source_bytes)
    if peak > MAX_BYTES // 2:  # Too large to express a useful guarded budget on either platform.
        return None
    return memory_budget(peak)
