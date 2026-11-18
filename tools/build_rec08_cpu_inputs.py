"""Build the REC-08 inputs file (`rec08-cpu-inputs-v1`) from HW-05 model matrix evidence.

Legacy options are per REC-06 platform/runtime, not per CPU/GPU model. Submitted discrete
CUDA inference receipts additionally bind CPU, GPU, driver, WSL/native context and VRAM total:
their exact runs take precedence over borrowed Spark buffers on that scope only. Buffers plus
policy overhead are not a measured full-device VRAM peak; no speculative draft is invented.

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

Contexts: every measured context plus the spec's `contexts` up to `max_context_tokens`. A
context the platform's own machine class did not measure is EXTRAPOLATED from its largest
measured context below it: that need + the KV cache of the extra tokens (spec
`kv_bytes_per_token`, from each model's pinned config.json: 2 x layers x KV heads x head dim
x 2 bytes; the draft's KV too), counted as the measured need counts it (twice for llama.cpp
on unified memory, whose RSS also holds the device KV; once otherwise), confidence "low". A
same-class measurement below the context is preferred over another class's measurement at it;
another class's value is borrowed only when the platform's class measured nothing of that model.
`--check-extrapolation` predicts each measured context above 8192 from 8192 and compares.
Every option names its provenance: `memory_basis` "measured" (this machine class at this
context), "extrapolated" (this class's smaller context + KV) or "borrowed" (another class's
value, at or below the context), and `source_context_tokens`, the context of the run it was
sized from (its speed comes from that same run).

A "medium" option also carries `speed`: the generation tok/s of the configuration it was sized
from, in a comparison group naming the machine, backend, prompt and token count. REC-08 ranks
the speed priority by it only when every eligible candidate of a target shares one group. An
option extrapolated from a smaller context measured on its own machine class keeps that run's
speed (same prompt and token count; the context size only changes the allocation), so a long
context does not knock a whole target back to the policy rank. A value borrowed from another
machine class never carries a speed.

`quality` (spec `quality`: tools/eval_quality.py evidence) is the measured accuracy of the
option's exact model file on a fixed eval set; the same on every platform.

Matrix models listed in the spec's `excluded_models` (tool ids, models removed from the
product) are skipped; any other measured model missing from the catalog is an error.

Estimators (spec `architectures`: parameters, bits per weight and attention shape of each measured
file; `estimator_validation`: the report their reference points to) let the backend size catalog
models nobody measured (e.g. imported from Hugging Face). Fitted per
platform/backend on the same non-speculative runs the options come from (this machine class, else
the borrowed one), each form validated leave-one-model-out; the form with the smallest mean
absolute error is published with its errors (`--check-estimators` writes every row):
- memory need = weights_factor x file bytes + overhead_bytes + kv_factor x KV bytes/token x context
  (kv_factor as need_bytes counts the KV); forms affine (both fitted), unit_weights (factor 1),
  proportional (no overhead). memory_bytes = the need x 1.2 rounded up to 0.5 GiB, like options.
- speed (only where this machine class measured speed, in that comparison group): latency
  1/tps = s + b x bytes, bandwidth tps = B / bytes, power tps = exp(c) x bytes^p.
- quality: accuracy = intercept + slope x ln(parameters) [+ per-bit x bits per weight], clamped to
  [0, 1], in the measured eval's comparison group; left out per base model (all its files).
A platform/backend with fewer than three measured models gets no estimator.

Usage:
  python tools/build_rec08_cpu_inputs.py --spec docs/evidence/hw05/rec08-targets.json \
      --output config/rec08-cpu-inputs.demo.json
  python tools/build_rec08_cpu_inputs.py --spec docs/evidence/hw05/rec08-targets.json \
      --check-extrapolation <report.json>   # predicted vs measured on long contexts
  python tools/build_rec08_cpu_inputs.py --spec docs/evidence/hw05/rec08-targets.json \
      --check-estimators docs/evidence/hw05/ESTIMATOR_VALIDATION.json   # leave-one-out rows

`cuda_inference_measurements:[{path,detection,provenance}]` imports original matrix bytes with
SHA-256 receipt checks and observed dedicated-VRAM topology. RTX4080SUPER has 12/12 source
runs; the retired SmolLM3 model remains excluded (five admitted models, ten measured contexts).
Scoped receipts never become generic estimators or training options.

`cuda_training_measurements:[{path,reference}]` imports actual product training-tool JSON.
The repeated CLI pair --cuda-training-measurement/--cuda-training-reference is equivalent.
CUDA training binds the complete Python/wheel/recipe bundle, not only runtime_checksum
(the legacy main archive hash), and uses its own exact configuration/device evidence.
A discrete (x86_64) run becomes an nvidia-linux/nvidia-wsl option sized from the allocator
reservation; a unified-memory (aarch64 GB10) run becomes an nvidia-spark option sized from the
reservation plus the training process's peak RSS, both drawn from the one shared pool.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "rec08-cpu-inputs-v1"
QUALITY_SCHEMA = "hw05-quality-v1"
ARCHITECTURE_SCHEMA = "hw05-model-architecture-v1"
ESTIMATOR_VERSION = "estimate-v1"
MEMORY_FORMS = ("affine", "unit_weights", "proportional")
SPEED_FORMS = ("latency", "bandwidth", "power")
QUALITY_FORMS = ("log_parameters", "log_parameters_bits")
MIN_ESTIMATOR_MODELS = 3
LOO_SCHEME = ("leave-one-model-out: every measured model (quality: every base model with all its files) is "
              "predicted by the form fitted on the other models only")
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


def measurements(path, matrix, catalog, profiles, excluded=frozenset(), device_scope=None):
    """Yield one dict per valid (model, context) run."""
    if matrix.get("schema_version") != "hw05-model-matrix-v1":
        raise ValueError(f"{path}: unsupported matrix schema")
    profile = profile_for(profiles, matrix, path)
    if device_scope is not None:
        expected = {(item["source"], item["checksum"].removeprefix("sha256:"))
                    for item in profile["extra_artifacts"]}
        actual = {(item["source"], item["sha256"]) for item in matrix["runtime"].get("extra_artifacts", [])}
        if actual != expected:
            raise ValueError(f"{path}: discrete inference CUDA dependency pins differ from its runtime")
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
        if "error" in result or result["model"] in excluded:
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
                   "profile_id": profile["id"], "device_scope": device_scope,
                   "record": record, "context": context, "rss": summary["peak_rss_bytes_max"],
                   "gpu_mib": gpu_buffers(summary.get("device_buffers_mib")),
                   # MLX allocates model/KV in Metal unified memory, reported separately from RSS.
                   "mlx_peak": summary.get("mlx_peak_memory_bytes") or 0,
                   "tps": summary.get("eval_tokens_per_second_median") or 0.0,
                   "speed_group": group,
                   "speculative": speculative,
                   "collected": collected, "path": path}


def kv_bytes(run, kv_per_token):
    """KV cache bytes per token of the run's model plus its draft model."""
    models = [run["record"]["model_id"]] + ([run["speculative"]["draft_model_id"]] if run["speculative"] else [])
    missing = [model for model in models if model not in (kv_per_token or {})]
    if missing:
        raise ValueError(f"no kv_bytes_per_token for {', '.join(missing)}")
    return sum(kv_per_token[model] for model in models)


def need_bytes(run, memory, kv_per_token=None):
    """Measured memory need; MLX also gets the KV cache of the full context.

    mlx-lm grows its KV cache with the tokens actually processed instead of reserving the
    requested context like llama.cpp, so its measured peak (a 260-token run) misses most of
    the KV of a full context. That KV is added from the model's bytes per token
    (2 x layers x KV heads x head dim x 2 bytes, fp16), for the draft model too.
    """
    extra = kv_bytes(run, kv_per_token) * run["context"] if run["backend"] == "mlx" else 0
    if memory == "system":
        return run["rss"] + extra
    if memory == "unified":
        return max(run["rss"], run["mlx_peak"]) + int(run["gpu_mib"] * MIB) + extra
    if memory == "discrete":
        return int(run["gpu_mib"] * MIB) + DISCRETE_OVERHEAD + extra
    raise ValueError(f"unknown memory model {memory}")


def choose(pool, memory, kv_per_token):
    """The fastest configuration (with or without a draft), sized by its worst measured need."""
    fastest = max(pool, key=lambda run: run["tps"])["speculative"]
    pool = [run for run in pool if run["speculative"] == fastest]
    chosen = max(pool, key=lambda run: need_bytes(run, memory, kv_per_token))
    return chosen, need_bytes(chosen, memory, kv_per_token)


def kv_counted(run, memory):
    """How many times one KV byte appears in need_bytes: llama.cpp on unified memory (Metal, Spark
    CUDA) holds the KV in a device buffer that the process RSS also contains, so the measured
    need grows by 2x the KV per token (every M5 Metal and Spark CUDA model, 2048 -> 32768);
    CPU RSS, discrete device buffers and MLX (KV added once by need_bytes) grow by 1x."""
    return 2 if memory == "unified" and run["backend"] != "mlx" else 1


def extrapolate(runs, source, context, memory, kv_per_token):
    """Need at `context` from the runs measured at `source` + the KV cache of the extra tokens,
    counted as need_bytes counts it."""
    chosen, need = choose([run for run in runs if run["context"] == source], memory, kv_per_token)
    return chosen, need + kv_counted(chosen, memory) * kv_bytes(chosen, kv_per_token) * (context - source)


def sized(own, exact_runs, context, memory, kv_per_token):
    """(chosen run, need bytes, measured at this context, sized from this machine class) for one context.

    Order: measured by this class at the context; extrapolated from this class's largest
    smaller context; borrowed from another class at the context; extrapolated from another
    class's largest smaller context.
    """
    for runs, measured in ((exact_runs, True), (own, False)):
        if any(run["context"] == context for run in runs):
            return (*choose([run for run in runs if run["context"] == context], memory, kv_per_token),
                    measured, measured)
        if runs is exact_runs and any(run["context"] < context for run in runs):
            source = max(run["context"] for run in runs if run["context"] < context)
            return (*extrapolate(runs, source, context, memory, kv_per_token), False, True)
    source = max(run["context"] for run in own if run["context"] < context)
    return (*extrapolate(own, source, context, memory, kv_per_token), False, False)


def basis(measured, same_class):
    """Provenance of an option's memory: measured by this machine class at this context, extrapolated from
    this class's smaller context, or borrowed (at or below the context) from another machine class."""
    return "measured" if measured else "extrapolated" if same_class else "borrowed"


def training_options(spec, root, commit):
    """(platform_id, model_id) -> one measured training option, from the spec's training evidence.

    Only platforms the training evidence names get options; every other platform/runtime gets
    none, which the recommendation reports as no training candidates there."""
    if not spec.get("training"):
        return {}
    report = load(root / spec["training"])
    if report.get("schema_version") != "hw05-training-matrix-v1":
        raise ValueError(f"{spec['training']}: unsupported training schema")
    reference = REPOSITORY + commit + "/" + spec["training"]
    options = {}
    for result in report["results"]:
        key = (report["platform_id"], result["model_id"])
        if key in options:
            raise ValueError(f"{spec['training']}: duplicate training measurement")
        options[key] = {
            "workload": result["workload"], "lora_rank": result["lora_rank"],
            "num_layers": result["num_layers"], "iters": result["iters"],
            "dataset_revision": report["dataset"]["revision"],
            "max_seq_length": result["max_seq_length"],
            "seconds_per_iter": result["seconds_per_iter"], "reference": reference}
    return options


def quality_scores(spec, root, commit):
    """model checksum -> option `quality` from the eval evidence named by the spec."""
    if not spec.get("quality"):
        return {}
    report = load(root / spec["quality"])
    if report.get("schema_version") != QUALITY_SCHEMA:
        raise ValueError(f"{spec['quality']}: unsupported quality schema")
    expected = len(report["eval"]["languages"]) * report["eval"]["sample"]["per_language"]
    reference = REPOSITORY + commit + "/" + spec["quality"]
    scores = {}
    for model in report["models"]:
        if model["total"] != expected or len(model["items"]) != expected:
            raise ValueError(f"{spec['quality']}: {model['model_id']} did not answer the whole sample")
        scores[model["model_checksum"]] = {"score": model["accuracy"],
                                           "comparison_group": report["comparison_group"], "reference": reference}
    return scores


def report_date(report):
    return dt.date.fromisoformat(report["recorded_at"][:10])



def cuda_training_options(spec, root, profiles, catalog, rows):
    """Import real product-tool outputs; never infer training from an inference matrix."""
    entries = spec.get("cuda_training_measurements", [])
    if not entries:
        return []
    # The backend validator is the admission contract too, not an independent approximation.
    sys.path.insert(0, str(ROOT / "backend"))
    from cuda_training import Measurement, memory_budget, memory_need, platform_id, runtime_bundle_checksum
    from model_manifests import dispatchable
    from recommendation_adapter import InputOption
    from runtime_profiles import lease_runtime

    by_id = {profile["id"]: profile for profile in profiles["profiles"]}
    records = {(item["model_id"], item["revision"], item["checksum"]): item for item in catalog}
    result = []
    for entry in entries:
        path, reference = entry["path"], entry["reference"]
        measurement = Measurement.model_validate_json((root / path).read_bytes())
        profile = by_id[measurement.runtime.profile_id]
        runtime = lease_runtime(profile)
        if measurement.runtime.bundle_checksum != runtime_bundle_checksum(runtime):
            raise ValueError(f"{path}: CUDA training runtime bundle (archive, wheels and recipe) changed")
        record = records.get((measurement.model.model_id, measurement.model.revision, measurement.model.checksum))
        if record is None or record["quantization"] != "bf16" or not dispatchable(record):
            raise ValueError(f"{path}: CUDA training base snapshot does not match the pinned catalog")
        config, metrics = measurement.configuration, measurement.training_metrics
        row = rows[platform_id(measurement) + "-" + config.workload]
        collected = measurement.collected_at.date()
        option = {
            "model_id": record["model_id"], "model_revision": record["revision"],
            "model_checksum": record["checksum"], "runtime_checksum": runtime["checksum"],
            "runtime_bundle_checksum": measurement.runtime.bundle_checksum,
            "cuda_training_measurement": measurement.model_dump(mode="json"),
            "platform_id": platform_id(measurement), "backend": "cuda", "cpu_model": measurement.platform.cpu_model,
            "context_tokens": config.context_length, "max_context_tokens": config.context_length,
            "batch_size": config.batch_size, "memory_bytes": memory_budget(memory_need(measurement)),
            "memory_confidence": "medium", "memory_basis": "measured", "source_context_tokens": config.context_length,
            "memory_reference": reference, "support_reference": reference,
            "collected": collected.isoformat(),
            "expires": (collected + dt.timedelta(days=spec["valid_days"])).isoformat(),
            "platform_conditions": {condition: [reference] for condition in row["conditions"]},
            "quality_rank": 1, "speed_rank": 1,
            "training": config.training.model_dump() | {
                "workload": config.workload, "seconds_per_iter": metrics.seconds_per_iter, "reference": reference},
        }
        # JSON mode is intentional: strict date/datetime wire fields must be parsed as JSON.
        result.append(InputOption.model_validate_json(json.dumps(option)).model_dump(mode="json", exclude_none=True))
    return result

def discrete_inference_runs(spec, root, catalog, profiles, excluded):
    """Keep the submitted original bytes, and scope device-buffer evidence to its detection receipt."""
    for entry in spec.get("cuda_inference_measurements", []):
        path, detection_path = entry["path"], entry["detection"]
        provenance = load(root / entry["provenance"])
        pins = provenance["source_member_sha256"]
        for name in (path, detection_path):
            if hashlib.sha256((root / name).read_bytes()).hexdigest() != pins[Path(name).name]:
                raise ValueError(f"{name}: submitted discrete inference bytes changed")
        matrix, detection = load(root / path), load(root / detection_path)
        nvidia = [item for item in detection["gpus"]
                  if item["vendor"] == {"value": "nvidia", "status": "observed", "reason": None}]
        if len(nvidia) != 1 or detection["context"]["status"] != "observed":
            raise ValueError(f"{path}: discrete inference device/context is not unambiguous")
        device = nvidia[0]
        pools = [pool for pool in detection["pools"] if pool["id"] in device["pools"]
                 and pool["kind"] == "dedicated_vram" and pool["scope"] == "device"]
        if (len(pools) != 1 or pools[0]["total"]["status"] != "observed"
                or device["model"]["status"] != "observed" or device["driver"]["status"] != "observed"):
            raise ValueError(f"{path}: discrete inference VRAM/model/driver are not observed")
        scope = {"os": matrix["host"]["os"], "architecture": matrix["host"]["architecture"],
                 "execution_context": detection["context"]["value"], "cpu_model": matrix["host"]["cpu_model"],
                 "gpu_model": device["model"]["value"], "driver_version": device["driver"]["value"],
                 "device_kind": "discrete", "dedicated_vram_total_bytes": pools[0]["total"]["value"]}
        yield from measurements(path, matrix, catalog, profiles, excluded, scope)


def platform_runs(runs, platform):
    """Scoped RTX receipts never leak to Linux-native, Spark, another architecture or memory model."""
    context = "wsl" if platform["platform_id"] == "nvidia-wsl" else "native_host"
    return [run for run in runs if run["backend"] == platform.get("backend", "cpu") and (
        run.get("device_scope") is None or (
            platform.get("memory") == "discrete"
            and run["device_scope"]["os"] == platform["os"]
            and run["arch"] == platform["architecture"]
            and run["device_scope"]["execution_context"] == context))]


def all_runs(spec, root):
    catalog = load(root / "backend/examples/demo-models.json")
    profiles = load(root / "contracts/runtime-profiles.json")
    excluded = frozenset(spec.get("excluded_models", []))
    return ([item for path in spec["matrices"]
             for item in measurements(path, load(root / path), catalog, profiles, excluded)]
            + list(discrete_inference_runs(spec, root, catalog, profiles, excluded)))


def build(spec, root=ROOT):
    profiles = load(root / "contracts/runtime-profiles.json")
    by_id = {profile["id"]: profile for profile in profiles["profiles"]}
    rows = {row["id"]: row for row in load(root / "recommendation/contracts/rec06/catalog.json")["rows"]}
    runs = all_runs(spec, root)
    commit = spec["evidence_commit"]
    quality = quality_scores(spec, root, commit)
    kv = spec.get("kv_bytes_per_token")
    limit = spec.get("max_context_tokens")
    sizes = sorted({(run["record"]["size_bytes"], run["record"]["model_id"]) for run in runs}, reverse=True)
    quality_rank = {model_id: index for index, (_, model_id) in enumerate(sizes, 1)}
    speed_rank = {model_id: len(sizes) + 1 - rank for model_id, rank in quality_rank.items()}
    options = []
    training = training_options(spec, root, commit)
    for platform in spec["platforms"]:
        backend, memory = platform.get("backend", "cpu"), platform.get("memory", "system")
        row = rows[platform["row"]]
        references = [REPOSITORY + commit + "/" + path for path in platform["condition_evidence"]]
        usable = platform_runs(runs, platform)
        for profile_id in platform["profile_ids"]:
            profile = by_id[profile_id]
            if (profile["runtime"]["backend"] != backend
                    or profile["platform"] != {"os": platform["os"], "architecture": platform["architecture"]}):
                raise ValueError(f"{profile_id} does not run {backend} on {platform['platform_id']}")
            for model_id in sorted({run["record"]["model_id"] for run in usable}):
                own = [run for run in usable if run["record"]["model_id"] == model_id
                       and (run.get("device_scope") is None or run["profile_id"] == profile_id)]
                if not own:
                    continue
                exact_runs = [run for run in own if run["arch"] == platform["architecture"]
                              and ((memory in ("system", "unified") and run.get("device_scope") is None)
                                   or (memory == "discrete" and run.get("device_scope") is not None))]
                smallest = min(run["context"] for run in own)
                contexts = sorted({run["context"] for run in own}
                                  | {context for context in spec.get("contexts", []) if context > smallest})
                for context in contexts:
                    if limit and context > limit:
                        continue
                    chosen, need, measured, same_class = sized(own, exact_runs, context, memory, kv)
                    evidence = REPOSITORY + commit + "/" + chosen["path"]
                    record = chosen["record"]
                    option = {
                        "model_id": record["model_id"], "model_revision": record["revision"],
                        "model_checksum": record["checksum"], "runtime_checksum": profile["artifact"]["checksum"],
                        "platform_id": platform["platform_id"],
                        "context_tokens": context,
                        "max_context_tokens": limit or max(run["context"] for run in own),
                        "batch_size": min(context, 512),
                        "memory_bytes": candidate_bytes(need),
                        "memory_confidence": "medium" if measured else "low",
                        "memory_basis": basis(measured, same_class),
                        "source_context_tokens": chosen["context"],
                        "memory_reference": evidence, "support_reference": evidence,
                        "collected": chosen["collected"].isoformat(),
                        "expires": (chosen["collected"] + dt.timedelta(days=spec["valid_days"])).isoformat(),
                        "platform_conditions": {condition: references + [evidence] for condition in row["conditions"]},
                        "quality_rank": quality_rank[model_id], "speed_rank": speed_rank[model_id],
                    }
                    if chosen.get("device_scope") is not None:
                        option["cuda_inference_device"] = chosen["device_scope"]
                        option["cpu_model"] = chosen["device_scope"]["cpu_model"]
                    # The adapter's default is cpu; CPU-only inputs therefore also load on adapters
                    # that predate GPU backends.
                    if backend != "cpu":
                        option["backend"] = backend
                    if chosen["speculative"]:
                        option["speculative"] = {key: chosen["speculative"][key]
                                                 for key in ("draft_model_id", "num_draft_tokens")}
                    if same_class and chosen["speed_group"] and chosen["tps"] > 0:
                        option["speed"] = {"tokens_per_second": chosen["tps"],
                                           "comparison_group": chosen["speed_group"], "reference": evidence}
                    if record["checksum"] in quality:
                        option["quality"] = dict(quality[record["checksum"]])
                    options.append(option)
    for (platform_id, model_id), training_option in training.items():
        record = next((run["record"] for run in runs if run["record"]["model_id"] == model_id), None)
        platform = next(item for item in spec["platforms"]
                        if item["platform_id"] == platform_id and item.get("backend") == "mlx")
        profile_id = next(entry for entry in platform["profile_ids"]
                          if by_id[entry]["runtime"]["backend"] == "mlx")
        row = rows[platform["row"].removesuffix("-inference") + "-" + training_option["workload"]]
        references = [REPOSITORY + commit + "/" + path for path in platform["condition_evidence"]]
        if record is None or profile_id is None:
            raise ValueError(f"training evidence has no inference option for {model_id} on {platform_id}")
        result = next(item for item in load(root / spec["training"])["results"]
                      if item["model_id"] == model_id)
        options.append({
            "model_id": record["model_id"], "model_revision": record["revision"],
            "model_checksum": record["checksum"], "runtime_checksum": by_id[profile_id]["artifact"]["checksum"],
            "platform_id": platform_id, "backend": "mlx",
            "cpu_model": load(root / spec["training"])["cpu_model"],
            "context_tokens": training_option["max_seq_length"],
            "max_context_tokens": limit or training_option["max_seq_length"],
            "batch_size": result["batch_size"],
            "memory_bytes": candidate_bytes(max(result["peak_rss_bytes"], result["peak_memory_bytes"])),
            "memory_confidence": "medium", "memory_basis": "measured",
            "source_context_tokens": training_option["max_seq_length"],
            "memory_reference": training_option["reference"],
            "support_reference": training_option["reference"],
            "collected": report_date(load(root / spec["training"])).isoformat(),
            "expires": (report_date(load(root / spec["training"]))
                        + dt.timedelta(days=spec["valid_days"])).isoformat(),
            "platform_conditions": {condition: references + [training_option["reference"]]
                                    for condition in row["conditions"]},
            "quality_rank": quality_rank[model_id],
            "speed_rank": 1 + sum(item["seconds_per_iter"] < result["seconds_per_iter"]
                                  for item in load(root / spec["training"])["results"]),
            "training": training_option})
    options.extend(cuda_training_options(
        spec, root, profiles, load(root / "backend/examples/demo-models.json"), rows))
    keys = [(o["platform_id"], o.get("runtime_bundle_checksum", o["runtime_checksum"]),
             o["model_id"], o["context_tokens"], (o.get("training") or {}).get("workload", "inference"))
            for o in options]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate platform/runtime/model/context option")
    value = {"schema_version": SCHEMA, "reserved_bytes": spec["reserved_bytes"], "options": options}
    if spec.get("architectures"):
        value["estimators"] = estimators(spec, root, runs)[0]
    return value


def check_extrapolation(spec, root=ROOT, from_context=8192):
    """Predict every context measured above `from_context` from `from_context`, as a platform
    without that measurement gets it, and compare with the measured need of the same
    configuration (with/without draft) on the same machine class."""
    runs = all_runs(spec, root)
    kv = spec.get("kv_bytes_per_token")
    rows, seen = [], set()
    for platform in spec["platforms"]:
        backend, memory = platform.get("backend", "cpu"), platform.get("memory", "system")
        if memory == "discrete" or (backend, platform["architecture"]) in seen:
            continue
        seen.add((backend, platform["architecture"]))
        exact_runs = [run for run in runs if run["backend"] == backend and run["arch"] == platform["architecture"]]
        for model_id in sorted({run["record"]["model_id"] for run in exact_runs}):
            for speculative in sorted({json.dumps(run["speculative"], sort_keys=True) for run in exact_runs}):
                own = [run for run in exact_runs if run["record"]["model_id"] == model_id
                       and json.dumps(run["speculative"], sort_keys=True) == speculative]
                if not any(run["context"] == from_context for run in own):
                    continue
                for context in sorted({run["context"] for run in own if run["context"] > from_context}):
                    _, predicted = extrapolate(own, from_context, context, memory, kv)
                    _, measured = choose([run for run in own if run["context"] == context], memory, kv)
                    rows.append({"platform_id": platform["platform_id"], "backend": backend, "memory": memory,
                                 "model_id": model_id, "speculative": json.loads(speculative),
                                 "from_context": from_context, "context_tokens": context,
                                 "predicted_need_bytes": predicted, "measured_need_bytes": measured,
                                 "error_percent": round(100 * (predicted - measured) / measured, 2),
                                 "predicted_memory_bytes": candidate_bytes(predicted),
                                 "measured_memory_bytes": candidate_bytes(measured)})
    return {"from_context": from_context, "kv_bytes_per_token": kv, "rows": rows}


def significant(value, digits=6):
    return float(f"{value:.{digits}g}")


def least_squares(rows, values):
    """Coefficients minimising the squared error of rows . coefficients against values."""
    size = len(rows[0])
    matrix = [[sum(row[i] * row[j] for row in rows) for j in range(size)]
              + [sum(row[i] * value for row, value in zip(rows, values))] for i in range(size)]
    for i in range(size):
        pivot = max(range(i, size), key=lambda k: abs(matrix[k][i]))
        matrix[i], matrix[pivot] = matrix[pivot], matrix[i]
        if abs(matrix[i][i]) < 1e-12 * max(1.0, max(abs(v) for v in matrix[i][:size])):
            raise ValueError("estimator fit is singular")
        for k in range(size):
            if k != i:
                factor = matrix[k][i] / matrix[i][i]
                matrix[k] = [a - factor * b for a, b in zip(matrix[k], matrix[i])]
    return [matrix[i][size] / matrix[i][i] for i in range(size)]


def fit_memory(form, points):
    """weights_factor and overhead_bytes of need - KV = factor x weights + overhead."""
    weights = [point["weights_bytes"] for point in points]
    rest = [point["need_bytes"] - point["kv_factor"] * point["kv_bytes_per_token"] * point["context_tokens"]
            for point in points]
    if form == "affine":
        factor, overhead = least_squares([[w, 1.0] for w in weights], rest)
    elif form == "unit_weights":
        factor, overhead = 1.0, sum(r - w for w, r in zip(weights, rest)) / len(points)
    elif form == "proportional":
        (factor,), overhead = least_squares([[w] for w in weights], rest), 0.0
    else:
        raise ValueError(f"unknown memory form {form}")
    return {"weights_factor": significant(factor), "overhead_bytes": round(overhead)}


def predict_memory(fit, point):
    return (fit["weights_factor"] * point["weights_bytes"] + fit["overhead_bytes"]
            + point["kv_factor"] * point["kv_bytes_per_token"] * point["context_tokens"])


def fit_speed(form, points):
    weights = [point["weights_bytes"] for point in points]
    speeds = [point["tokens_per_second"] for point in points]
    if form == "latency":
        fixed, per_byte = least_squares([[1.0, w] for w in weights], [1 / s for s in speeds])
        return {"seconds_per_token": significant(fixed), "seconds_per_byte": significant(per_byte)}
    if form == "bandwidth":
        return {"bytes_per_second": significant(sum(w * s for w, s in zip(weights, speeds)) / len(points))}
    if form == "power":
        log_coefficient, exponent = least_squares([[1.0, math.log(w)] for w in weights], [math.log(s) for s in speeds])
        return {"log_coefficient": significant(log_coefficient), "exponent": significant(exponent)}
    raise ValueError(f"unknown speed form {form}")


def predict_speed(form, fit, weights):
    """Generation tok/s for a file of `weights` bytes; None where the form has no positive value."""
    if form == "latency":
        seconds = fit["seconds_per_token"] + fit["seconds_per_byte"] * weights
        return 1 / seconds if seconds > 0 else None
    if form == "bandwidth":
        return fit["bytes_per_second"] / weights
    return math.exp(fit["log_coefficient"] + fit["exponent"] * math.log(weights))


def quality_features(form, point):
    features = [1.0, math.log(point["parameters"])]
    return features + [point["bits_per_weight"]] if form == "log_parameters_bits" else features


def fit_quality(form, points):
    coefficients = least_squares([quality_features(form, point) for point in points],
                                 [point["score"] for point in points])
    fit = {"intercept": significant(coefficients[0]), "per_log_parameter": significant(coefficients[1])}
    if form == "log_parameters_bits":
        fit["per_bit_per_weight"] = significant(coefficients[2])
    return fit


def predict_quality(fit, point):
    value = (fit["intercept"] + fit["per_log_parameter"] * math.log(point["parameters"])
             + fit.get("per_bit_per_weight", 0.0) * point["bits_per_weight"])
    return min(1.0, max(0.0, value))


def leave_one_out(points, forms, fit, predict, error):
    """{form: rows} with each group's points predicted from a fit on the other groups."""
    result = {}
    for form in forms:
        rows = []
        for group in sorted({point["group"] for point in points}):
            constants = fit(form, [point for point in points if point["group"] != group])
            for point in points:
                if point["group"] == group:
                    predicted = predict(form, constants, point)
                    rows.append(point | {"predicted": predicted, "error": error(predicted, point)})
        result[form] = rows
    return result


def chosen_form(results):
    """The form with the smallest mean absolute leave-one-out error (first listed on a tie)."""
    summary = {form: round(sum(abs(row["error"]) for row in rows) / len(rows), 4) for form, rows in results.items()}
    return min(summary, key=lambda form: (summary[form], list(summary).index(form))), summary


def architectures(spec, root):
    """catalog model_id -> architecture evidence of that catalog file (same checksum). Rows for models
    not in this catalog are ignored; a row naming a catalog model with another file is an error."""
    report = load(root / spec["architectures"])
    if report.get("schema_version") != ARCHITECTURE_SCHEMA:
        raise ValueError(f"{spec['architectures']}: unsupported architecture schema")
    catalog = {record["model_id"]: record for record in load(root / "backend/examples/demo-models.json")}
    found = {}
    for item in report["models"]:
        record = catalog.get(item["catalog_model_id"])
        if record is None:
            continue
        if record["checksum"] != item["checksum"]:
            raise ValueError(f"{spec['architectures']}: {item['catalog_model_id']} is not that catalog file")
        found[item["catalog_model_id"]] = item
    return found


def estimators(spec, root, runs):
    """(the inputs' `estimators`, every leave-one-out row) fitted on the measured evidence."""
    commit = spec["evidence_commit"]
    reference = REPOSITORY + commit + "/" + spec["estimator_validation"]
    kv = spec.get("kv_bytes_per_token")
    arch = architectures(spec, root)
    memory, speed, validation, rows = {}, {}, {"scheme": LOO_SCHEME, "memory": {}, "speed": {}}, []
    for platform in spec["platforms"]:
        backend, kind = platform.get("backend", "cpu"), platform.get("memory", "system")
        key = f"{platform['platform_id']}/{backend}"
        usable = [run for run in runs if run["backend"] == backend and not run["speculative"]
                  and run.get("device_scope") is None]
        own = [run for run in usable if run["arch"] == platform["architecture"] and kind in ("system", "unified")]
        pool = own or usable
        if key in memory or len({run["record"]["model_id"] for run in pool}) < MIN_ESTIMATOR_MODELS:
            continue
        points = [{"group": run["record"]["model_id"], "model_id": run["record"]["model_id"],
                   "weights_bytes": run["record"]["size_bytes"], "context_tokens": run["context"],
                   "kv_bytes_per_token": kv_bytes(run, kv), "kv_factor": kv_counted(run, kind),
                   "need_bytes": need_bytes(run, kind, kv)} for run in pool]
        results = leave_one_out(points, MEMORY_FORMS, fit_memory, lambda form, fit, point: predict_memory(fit, point),
                                lambda predicted, point: 100 * (predicted - point["need_bytes"]) / point["need_bytes"])
        form, summary = chosen_form(results)
        memory[key] = {"memory": kind, "form": form, **fit_memory(form, points), "kv_factor": points[0]["kv_factor"],
                       "margin": MARGIN, "round_bytes": HALF_GIB, "reference": reference}
        chosen = results[form]
        covered = sum(candidate_bytes(row["predicted"]) >= row["need_bytes"] for row in chosen)
        validation["memory"][key] = {
            "form": form, "models": len({row["model_id"] for row in chosen}), "points": len(chosen),
            "mean_abs_error_percent": summary[form],
            "max_abs_error_percent": round(max(abs(row["error"]) for row in chosen), 2),
            "memory_bytes_cover_measured_need": f"{covered}/{len(chosen)}", "alternatives": summary}
        rows += [{"estimator": "memory", "key": key, "form": form, "model_id": row["model_id"],
                  "context_tokens": row["context_tokens"], "measured_need_bytes": row["need_bytes"],
                  "predicted_need_bytes": round(row["predicted"]), "error_percent": round(row["error"], 2),
                  "predicted_memory_bytes": candidate_bytes(row["predicted"]),
                  "covers_measured_need": candidate_bytes(row["predicted"]) >= row["need_bytes"]} for row in chosen]
        groups = {run["speed_group"] for run in own if run["speed_group"]}
        measured_speed = {}
        for run in own:
            if run["speed_group"] and run["tps"] > 0:
                measured_speed.setdefault(run["record"]["model_id"], []).append(run)
        if len(groups) != 1 or len(measured_speed) < MIN_ESTIMATOR_MODELS:
            continue
        points = [{"group": model_id, "model_id": model_id, "weights_bytes": items[0]["record"]["size_bytes"],
                   # One point per model: the median over its measured contexts (same prompt and tokens).
                   "tokens_per_second": sorted(run["tps"] for run in items)[(len(items) - 1) // 2]}
                  for model_id, items in sorted(measured_speed.items())]
        results = leave_one_out(
            points, SPEED_FORMS, fit_speed, lambda form, fit, point: predict_speed(form, fit, point["weights_bytes"]),
            lambda predicted, point: math.inf if predicted is None
            else 100 * (predicted - point["tokens_per_second"]) / point["tokens_per_second"])
        form, summary = chosen_form(results)
        speed[key] = {"form": form, **fit_speed(form, points), "comparison_group": groups.pop(), "reference": reference}
        validation["speed"][key] = {
            "form": form, "models": len(points), "mean_abs_error_percent": summary[form],
            "max_abs_error_percent": round(max(abs(row["error"]) for row in results[form]), 2),
            "alternatives": summary}
        rows += [{"estimator": "speed", "key": key, "form": form, "model_id": row["model_id"],
                  "measured_tokens_per_second": row["tokens_per_second"],
                  "predicted_tokens_per_second": round(row["predicted"], 2), "error_percent": round(row["error"], 2)}
                 for row in results[form]]
    value = {"version": ESTIMATOR_VERSION, "memory": memory, "speed": speed}
    if spec.get("quality"):
        report = load(root / spec["quality"])
        by_checksum = {item["checksum"]: item for item in arch.values()}
        points = []
        for model in report["models"]:
            item = by_checksum.get(model["model_checksum"])
            if item is None:
                raise ValueError(f"{spec['architectures']}: no architecture for {model['model_id']}")
            points.append({"group": item["base_model"], "model_id": item["catalog_model_id"],
                           "parameters": item["parameters"], "bits_per_weight": item["bits_per_weight"],
                           "score": model["accuracy"]})
        if len({point["group"] for point in points}) >= MIN_ESTIMATOR_MODELS:
            results = leave_one_out(points, QUALITY_FORMS, fit_quality,
                                    lambda form, fit, point: predict_quality(fit, point),
                                    lambda predicted, point: predicted - point["score"])
            form, summary = chosen_form(results)
            value["quality"] = {"form": form, **fit_quality(form, points), "range": [0.0, 1.0],
                                "comparison_group": report["comparison_group"], "reference": reference}
            validation["quality"] = {
                "form": form, "models": len({point["group"] for point in points}), "files": len(points),
                "mean_abs_error": summary[form],
                "max_abs_error": round(max(abs(row["error"]) for row in results[form]), 4), "alternatives": summary}
            rows += [{"estimator": "quality", "form": form, "model_id": row["model_id"], "base_model": row["group"],
                      "parameters": row["parameters"], "bits_per_weight": row["bits_per_weight"],
                      "measured_score": row["score"], "predicted_score": round(row["predicted"], 4),
                      "error": round(row["error"], 4)} for row in results[form]]
    value["validation"] = validation
    return value, rows


def check_estimators(spec, root=ROOT):
    """Every leave-one-out row and the published fits (without commit-bound references)."""
    value, rows = estimators(spec, root, all_runs(spec, root))
    fits = {kind: ({key: {k: v for k, v in fit.items() if k != "reference"} for key, fit in value[kind].items()}
                   if kind != "quality" else {k: v for k, v in value[kind].items() if k != "reference"})
            for kind in ("memory", "speed", "quality") if kind in value}
    return {"schema_version": "hw05-estimator-validation-v1", "scheme": LOO_SCHEME, "fits": fits,
            "summary": {k: v for k, v in value["validation"].items() if k != "scheme"}, "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--cuda-training-measurement", action="append", default=[], type=Path,
                        help="Actual measure_cuda_training_product.py JSON output; repeat for LoRA/QLoRA")
    parser.add_argument("--cuda-training-reference", action="append", default=[],
                        help="HTTPS evidence URL for each --cuda-training-measurement, in the same order")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output", type=Path)
    target.add_argument("--check-extrapolation", type=Path, metavar="REPORT")
    target.add_argument("--check-estimators", type=Path, metavar="REPORT")
    args = parser.parse_args(argv)
    try:
        spec = load(args.spec)
        if len(args.cuda_training_measurement) != len(args.cuda_training_reference):
            raise ValueError("each CUDA training measurement requires its own HTTPS evidence reference")
        spec = spec | {"cuda_training_measurements": [
            *spec.get("cuda_training_measurements", []),
            *({"path": str(path.resolve()), "reference": reference} for path, reference in
              zip(args.cuda_training_measurement, args.cuda_training_reference, strict=True))]}
        if args.check_extrapolation:
            value = check_extrapolation(spec)
        elif args.check_estimators:
            value = check_estimators(spec)
        else:
            value = build(spec)
    except (OSError, ValueError, KeyError) as error:
        print("error:", error, file=sys.stderr)
        return 1
    output = args.check_extrapolation or args.check_estimators or args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(value.get('options', value.get('rows', [])))} {'options' if args.output else 'rows'} -> {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
