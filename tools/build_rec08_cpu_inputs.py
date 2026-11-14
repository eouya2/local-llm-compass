"""Build the REC-08 inputs file (`rec08-cpu-inputs-v1`) from HW-05 model matrix evidence.

Options are per REC-06 platform and runtime backend, never per CPU or GPU model: any
machine on a supported platform gets every model whose memory need fits its own
observed budget (the backend adapter picks the budget pool: system RAM, a unified
GPU pool or dedicated VRAM).

Memory need per model and context, from runs where every sample exited 0, ran at the
requested n_ctx, generated tokens and (GPU) offloaded every layer (tools/measure_models.py):
- system (CPU): peak RSS.
- unified (Apple Metal/MLX, DGX Spark CUDA): peak RSS + the GPU device buffers that are not
  file mappings (KV, compute, copied weights), since both come out of the same pool. For MLX
  the measured RSS already contains its Metal allocations (RSS ~ mlx-lm's reported peak on
  every M5 run), so the larger of the two is used instead of their sum.
- discrete (NVIDIA VRAM): the CUDA device buffers + DISCRETE_OVERHEAD for the CUDA context.
When a model was measured with and without a draft model (speculative decoding), the
configuration that generated faster is kept and the option carries `speculative`; its
memory comes from that configuration. The largest such value x 1.2, rounded up to 0.5 GiB, is the option's memory_bytes. Same
architecture and memory model as the platform gives confidence "medium"; anything else
(e.g. discrete VRAM derived from a unified-memory CUDA run) is "low".

A "medium" option also carries `speed`: the generation tok/s of the configuration it was sized
from, in a comparison group naming the machine, backend, prompt and token count. REC-08 ranks
the speed priority by it only when every eligible candidate of a target shares one group, so a
value borrowed from another machine class ("low") never carries a speed.

Usage:
  python tools/build_rec08_cpu_inputs.py --spec docs/evidence/hw05/rec08-targets.json \
      --output config/rec08-cpu-inputs.demo.json
"""
import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "rec08-cpu-inputs-v1"
MIB = 1024 ** 2
HALF_GIB = 512 * MIB
MARGIN = 1.2
DISCRETE_OVERHEAD = 512 * MIB  # CUDA context + cuBLAS workspace, not reported as a llama buffer
REPOSITORY = "https://github.com/eouya2/local-llm-compass/blob/"


def candidate_bytes(need):
    return math.ceil(need * MARGIN / HALF_GIB) * HALF_GIB


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def gpu_buffers(device_buffers):
    """MiB on GPU devices: not CPU*, not pinned host staging (*_Host), not file mappings (*_Mapped)."""
    return sum(mib for device, mib in (device_buffers or {}).items()
               if not device.startswith("CPU") and not device.endswith(("_Host", "_Mapped")))


def profile_for(profiles, matrix, path):
    runtime, host = matrix["runtime"], matrix["host"]
    if "profile_id" in runtime:
        found = [p for p in profiles["profiles"] if p["id"] == runtime["profile_id"]]
    else:  # matrices recorded before profile ids: the CPU profile of the platform
        found = [p for p in profiles["profiles"] if p["runtime"]["backend"] == "cpu"
                 and p["platform"] == {"os": host["os"], "architecture": host["architecture"]}]
    if len(found) != 1 or found[0]["artifact"]["checksum"] != "sha256:" + runtime["sha256"]:
        raise ValueError(f"{path}: measured runtime is not the pinned profile artifact")
    return found[0]


def measurements(path, matrix, catalog, profiles):
    """Yield one dict per valid (model, context) run."""
    if matrix.get("schema_version") != "hw05-model-matrix-v1":
        raise ValueError(f"{path}: unsupported matrix schema")
    profile = profile_for(profiles, matrix, path)
    by_sha = {record["checksum"]: record for record in catalog}
    files = {model["id"]: model for model in matrix["models"]}
    collected = dt.date.fromisoformat(matrix["recorded_at"][:10])
    parameters = matrix.get("parameters") or {}
    group = None
    if matrix.get("machine_label") and parameters.get("prompt_sha256") and parameters.get("max_tokens"):
        group = (f"hw05:{matrix['machine_label']}:{profile['runtime']['backend']}"
                 f":prompt-{parameters['prompt_sha256'][:12]}:{parameters['max_tokens']}tok")
    speculative = matrix["runtime"].get("speculative")
    if speculative and "draft_sha256" in speculative:
        # llama.cpp drafts are recorded by the tool's GGUF id; the option names the catalog model.
        draft = by_sha.get("sha256:" + speculative["draft_sha256"])
        if draft is None:
            raise ValueError(f"{path}: draft {speculative['draft_model_id']} is not in the catalog")
        speculative = {"draft_model_id": draft["model_id"], "num_draft_tokens": speculative["num_draft_tokens"]}
    for result in matrix["results"]:
        if "error" in result:
            continue
        record = by_sha.get("sha256:" + files[result["model"]]["sha256"])
        if record is None:
            raise ValueError(f"{path}: {result['model']} is not in the catalog")
        for run in result["runs"]:
            summary, context = run["summary"], run["context_tokens"]
            if (summary["samples"] == 0 or summary["succeeded"] != summary["samples"]
                    or summary.get("observed_context_tokens") != context):
                continue
            layers = summary.get("offloaded_layers")
            backend = profile["runtime"]["backend"]
            if backend == "mlx":
                # mlx-lm reports no layer offload; MLX runs on the GPU by construction, and its own
                # allocator peak is the device memory need, so a run without it is not evidence.
                if summary.get("mlx_peak_memory_bytes") is None:
                    continue
            elif backend != "cpu" and (not layers or layers[0] != layers[1]):
                continue
            yield {"arch": matrix["host"]["architecture"], "backend": profile["runtime"]["backend"],
                   "record": record, "context": context, "rss": summary["peak_rss_bytes_max"],
                   "gpu_mib": gpu_buffers(summary.get("device_buffers_mib")),
                   # MLX allocates model/KV in Metal unified memory, reported separately from RSS.
                   "mlx_peak": summary.get("mlx_peak_memory_bytes") or 0,
                   "tps": summary.get("eval_tokens_per_second_median") or 0.0,
                   "speed_group": group,
                   "speculative": speculative,
                   "collected": collected, "path": path}


def need_bytes(run, memory, kv_per_token=None):
    """Measured memory need; MLX also gets the KV cache of the full context.

    mlx-lm grows its KV cache with the tokens actually processed instead of reserving the
    requested context like llama.cpp, so its measured peak (a 260-token run) misses most of
    the KV of a full context. That KV is added from the model's bytes per token
    (2 x layers x KV heads x head dim x 2 bytes, fp16), for the draft model too.
    """
    extra = 0
    if run["backend"] == "mlx":
        models = [run["record"]["model_id"]] + ([run["speculative"]["draft_model_id"]] if run["speculative"] else [])
        missing = [model for model in models if model not in (kv_per_token or {})]
        if missing:
            raise ValueError(f"no mlx_kv_bytes_per_token for {', '.join(missing)}")
        extra = sum(kv_per_token[model] for model in models) * run["context"]
    if memory == "system":
        return run["rss"] + extra
    if memory == "unified":
        return max(run["rss"], run["mlx_peak"]) + int(run["gpu_mib"] * MIB) + extra
    if memory == "discrete":
        return int(run["gpu_mib"] * MIB) + DISCRETE_OVERHEAD + extra
    raise ValueError(f"unknown memory model {memory}")


def build(spec, root=ROOT):
    catalog = load(root / "backend/examples/demo-models.json")
    profiles = load(root / "contracts/runtime-profiles.json")
    by_id = {profile["id"]: profile for profile in profiles["profiles"]}
    rows = {row["id"]: row for row in load(root / "recommendation/contracts/rec06/catalog.json")["rows"]}
    runs = [item for path in spec["matrices"] for item in measurements(path, load(root / path), catalog, profiles)]
    commit = spec["evidence_commit"]
    sizes = sorted({(run["record"]["size_bytes"], run["record"]["model_id"]) for run in runs}, reverse=True)
    quality_rank = {model_id: index for index, (_, model_id) in enumerate(sizes, 1)}
    speed_rank = {model_id: len(sizes) + 1 - rank for model_id, rank in quality_rank.items()}
    options = []
    for platform in spec["platforms"]:
        backend, memory = platform.get("backend", "cpu"), platform.get("memory", "system")
        row = rows[platform["row"]]
        references = [REPOSITORY + commit + "/" + path for path in platform["condition_evidence"]]
        usable = [run for run in runs if run["backend"] == backend]
        keys = sorted({(run["record"]["model_id"], run["context"]) for run in usable})
        for profile_id in platform["profile_ids"]:
            profile = by_id[profile_id]
            if (profile["runtime"]["backend"] != backend
                    or profile["platform"] != {"os": platform["os"], "architecture": platform["architecture"]}):
                raise ValueError(f"{profile_id} does not run {backend} on {platform['platform_id']}")
            for model_id, context in keys:
                matching = [run for run in usable if run["record"]["model_id"] == model_id
                            and run["context"] == context]
                # Same architecture measured with the same memory model as this platform.
                exact = [run for run in matching if run["arch"] == platform["architecture"]
                         and memory in ("system", "unified")]
                pool = exact or matching
                # With and without a draft model are separate measured configurations: keep the one
                # that generated fastest, then size it by its worst measured memory need.
                fastest = max(pool, key=lambda run: run["tps"])["speculative"]
                pool = [run for run in pool if run["speculative"] == fastest]
                kv = spec.get("mlx_kv_bytes_per_token")
                chosen = max(pool, key=lambda run: need_bytes(run, memory, kv))
                evidence = REPOSITORY + commit + "/" + chosen["path"]
                measured_max = max(run["context"] for run in usable if run["record"]["model_id"] == model_id)
                record = chosen["record"]
                option = {
                    "model_id": record["model_id"], "model_revision": record["revision"],
                    "model_checksum": record["checksum"], "runtime_checksum": profile["artifact"]["checksum"],
                    "platform_id": platform["platform_id"],
                    "context_tokens": context, "max_context_tokens": measured_max, "batch_size": min(context, 512),
                    "memory_bytes": candidate_bytes(need_bytes(chosen, memory, kv)),
                    "memory_confidence": "medium" if exact else "low",
                    "memory_reference": evidence, "support_reference": evidence,
                    "collected": chosen["collected"].isoformat(),
                    "expires": (chosen["collected"] + dt.timedelta(days=spec["valid_days"])).isoformat(),
                    "platform_conditions": {condition: references + [evidence] for condition in row["conditions"]},
                    "quality_rank": quality_rank[model_id], "speed_rank": speed_rank[model_id],
                }
                # The adapter's default is cpu; CPU-only inputs therefore also load on adapters
                # that predate GPU backends.
                if backend != "cpu":
                    option["backend"] = backend
                if chosen["speculative"]:
                    option["speculative"] = {key: chosen["speculative"][key]
                                             for key in ("draft_model_id", "num_draft_tokens")}
                if exact and chosen["speed_group"] and chosen["tps"] > 0:
                    option["speed"] = {"tokens_per_second": chosen["tps"],
                                       "comparison_group": chosen["speed_group"], "reference": evidence}
                options.append(option)
    keys = [(o["platform_id"], o["runtime_checksum"], o["model_id"], o["context_tokens"]) for o in options]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate platform/runtime/model/context option")
    return {"schema_version": SCHEMA, "reserved_bytes": spec["reserved_bytes"], "options": options}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        value = build(load(args.spec))
    except (OSError, ValueError, KeyError) as error:
        print("error:", error, file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(value['options'])} options -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
