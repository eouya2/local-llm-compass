#!/usr/bin/env python3
"""Offline replay of committed HW-04/HW-05 measurements against the recommender's memory decision (REC-05).

Ground truth is the memory need of every valid measured run, sized exactly as
tools/build_rec08_cpu_inputs.py sizes it (CPU: peak RSS; unified: RSS + device buffers; MLX: its peak
+ the full-context KV; discrete: device buffers + CUDA context), and the peak of every measured training
run. The recommender says a configuration fits an addressable budget B when its memory_bytes <= B; the
truth is need <= B. Budgets are swept per configuration at BUDGET_FACTORS x the measured need plus the
predicted memory_bytes itself (the smallest budget the recommender calls fitting, so any under-reservation
is an FP), judging every configuration just below and just above its real requirement. FP = said fits
but the measured need exceeds B (the run would not fit); FN = said does not fit but it would.

Paths (each a separate confusion matrix; no path ever sees the configuration it is judged on):
- measured: the committed inputs option for that platform/runtime/model/context/draft, where its
  memory_basis is "measured" (the run itself, plus the 1.2 margin and 0.5 GiB rounding).
- extrapolated_leave_context_out: the need predicted from the same class's next smaller measured context
  + the KV of the extra tokens (the builder's extrapolation), as if this context were unmeasured.
- borrowed_cross_class: another machine class's measurement of the model at the same context, as the
  builder borrows it for a class that measured nothing (e.g. Spark buffers for RTX VRAM).
- fitted_leave_one_model_out: the C8 memory estimator refitted without the model (builder's
  leave-one-model-out rows), for platform keys whose own class measured (the discrete keys are fitted on
  another class's runs and have no same-class truth, so they are left out).
- training_measured: MLX training options of the inputs vs the measured training peak; and the CUDA
  training budget policy (cuda_training.memory_budget) replayed on the DGX Spark allocator-reserved peak.

`calculator_vs_measured`: the REC-02 analytical calculator on the M5 CPU runs whose GGUF tensor directory
is pinned (recommendation/fixtures/rec02/gguf-model-metadata.json). The production request has no measured
allocation profile, so the full calculator answers needs_information; the table reports that status and
its analytical floor (the calculator's own weights + KV cache components, f16 KV assumed: llama.cpp's
default cache type) against the measured peak. The floor is not an estimate of total need.

This replays committed measurements; it runs no hardware. Usage:
  python tools/evaluate_recommendations.py --output docs/evidence/hw05/RECOMMENDATION_ACCURACY.json
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SPEC = "docs/evidence/hw05/rec08-targets.json"
INPUTS = "config/rec08-cpu-inputs.demo.json"
CUDA_TRAINING = ("docs/evidence/hw04/CUDA_TRAINING_SPARK_LORA.json", "docs/evidence/hw04/CUDA_TRAINING_SPARK_QLORA.json")
GGUF_METADATA = "recommendation/fixtures/rec02/gguf-model-metadata.json"
CPU_MATRICES = ("docs/evidence/hw05/MODEL_MATRIX_M5.json", "docs/evidence/hw05/MODEL_MATRIX_M5_CPU_LONGCTX.json")
BUDGET_FACTORS = (0.5, 0.75, 0.9, 0.95, 1.0, 1.05, 1.1, 1.2, 1.25, 1.5, 2.0, 3.0)
SCHEMA = "rec05-recommendation-accuracy-v1"


def builder():
    spec = importlib.util.spec_from_file_location("build_rec08_cpu_inputs", ROOT / "tools/build_rec08_cpu_inputs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def draft(value):
    return (value or {}).get("draft_model_id")


def budgets(row):
    """factor x measured need, plus the recommender's own figure: the smallest budget it calls fitting."""
    return [int(row["measured_need_bytes"] * factor) for factor in BUDGET_FACTORS] + [row["predicted_memory_bytes"]]


def confusion(rows):
    """Counts over every (row, budget) decision; FP rate = FP / truly-not-fitting decisions."""
    tp = fp = tn = fn = 0
    for row in rows:
        for budget in budgets(row):
            truth, said = row["measured_need_bytes"] <= budget, row["predicted_memory_bytes"] <= budget
            tp += truth and said
            fp += said and not truth
            tn += not truth and not said
            fn += truth and not said
    return {"configurations": len(rows), "decisions": tp + fp + tn + fn, "tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "fp_rate": round(fp / (fp + tn), 4) if fp + tn else None,
            "fn_rate": round(fn / (fn + tp), 4) if fn + tp else None,
            "min_predicted_over_need": round(min(r["predicted_memory_bytes"] / r["measured_need_bytes"] for r in rows), 4)
            if rows else None,
            "under_reserved_configurations": sorted(
                {f"{r['platform_id']}/{r['model_id']}/{r['context_tokens']}" for r in rows
                 if r["predicted_memory_bytes"] < r["measured_need_bytes"]})}


def row(platform, run, need, predicted, **extra):
    return {"platform_id": platform["platform_id"], "backend": run["backend"], "model_id": run["record"]["model_id"],
            "context_tokens": run["context"], "draft_model_id": draft(run["speculative"]),
            "measured_need_bytes": need, "predicted_memory_bytes": predicted, "source": run["path"]} | extra


def inference_rows(b, spec, inputs):
    """measured / extrapolated / borrowed rows, one per distinct (platform, measured run)."""
    runs, kv = b.all_runs(spec, ROOT), spec["kv_bytes_per_token"]
    profiles = {p["id"]: p for p in b.load(ROOT / "contracts/runtime-profiles.json")["profiles"]}
    options = {(o["platform_id"], o["runtime_checksum"], o["model_id"], o["context_tokens"]): o
               for o in inputs["options"] if "training" not in o}
    paths = {"measured": [], "extrapolated_leave_context_out": [], "borrowed_cross_class": []}
    seen = set()
    for platform in spec["platforms"]:
        memory = platform.get("memory", "system")
        usable = b.platform_runs(runs, platform)
        for profile_id in platform["profile_ids"]:
            checksum = profiles[profile_id]["artifact"]["checksum"]
            for model_id in sorted({run["record"]["model_id"] for run in usable}):
                own = [run for run in usable if run["record"]["model_id"] == model_id
                       and (run.get("device_scope") is None or run["profile_id"] == profile_id)]
                exact = [run for run in own if run["arch"] == platform["architecture"]
                         and ((memory in ("system", "unified") and run.get("device_scope") is None)
                              or (memory == "discrete" and run.get("device_scope") is not None))]
                for run in exact:
                    key = (platform["platform_id"], run["path"], model_id, run["context"], draft(run["speculative"]))
                    if key in seen:
                        continue
                    seen.add(key)
                    need = b.need_bytes(run, memory, kv)
                    config = [item for item in exact if draft(item["speculative"]) == draft(run["speculative"])]
                    option = options.get((platform["platform_id"], checksum, model_id, run["context"]))
                    if (option and option["memory_basis"] == "measured"
                            and draft(option.get("speculative")) == draft(run["speculative"])):
                        paths["measured"].append(row(platform, run, need, option["memory_bytes"]))
                    smaller = [item["context"] for item in config if item["context"] < run["context"]]
                    if smaller:
                        source = max(smaller)
                        _, predicted = b.extrapolate(config, source, run["context"], memory, kv)
                        paths["extrapolated_leave_context_out"].append(row(
                            platform, run, need, b.candidate_bytes(predicted), source_context_tokens=source,
                            predicted_need_bytes=predicted))
                    other = [item for item in own if item not in exact and item["context"] == run["context"]
                             and draft(item["speculative"]) == draft(run["speculative"])]
                    if other:
                        chosen, predicted = b.choose(other, memory, kv)
                        paths["borrowed_cross_class"].append(row(
                            platform, run, need, b.candidate_bytes(predicted), borrowed_from=chosen["path"],
                            predicted_need_bytes=predicted))
    return paths


def fitted_rows(b, spec):
    """Leave-one-model-out memory estimator rows whose truth is the platform's own machine class."""
    kinds = {f"{p['platform_id']}/{p.get('backend', 'cpu')}": p.get("memory", "system") for p in spec["platforms"]}
    _, rows = b.estimators(spec, ROOT, b.all_runs(spec, ROOT))
    return [{"platform_id": item["key"].split("/")[0], "backend": item["key"].split("/")[1], "model_id": item["model_id"],
             "context_tokens": item["context_tokens"], "draft_model_id": None, "form": item["form"],
             "measured_need_bytes": item["measured_need_bytes"], "predicted_need_bytes": item["predicted_need_bytes"],
             "predicted_memory_bytes": item["predicted_memory_bytes"]}
            for item in rows if item["estimator"] == "memory" and kinds[item["key"]] in ("system", "unified")]


def training_rows(b, spec, inputs):
    report = b.load(ROOT / spec["training"])
    options = {(o["model_id"], o["training"]["workload"]): o for o in inputs["options"] if "training" in o}
    rows = []
    for result in report["results"]:
        option = options[(result["model_id"], result["workload"])]
        rows.append({"platform_id": report["platform_id"], "backend": "mlx", "model_id": result["model_id"],
                     "context_tokens": result["max_seq_length"], "draft_model_id": None, "workload": result["workload"],
                     "measured_need_bytes": max(result["peak_rss_bytes"], result["peak_memory_bytes"]),
                     "predicted_memory_bytes": option["memory_bytes"], "source": spec["training"]})
    sys.path.insert(0, str(ROOT / "backend"))
    from cuda_training import memory_budget

    for path in CUDA_TRAINING:
        value = b.load(ROOT / path)
        reserved = value["evidence"]["peak_reserved_bytes"]
        rows.append({"platform_id": "dgx-spark-policy-replay", "backend": "cuda", "model_id": "qwen3-0-6b-cuda-training",
                     "context_tokens": value["metrics"]["max_seq_length"], "draft_model_id": None,
                     "workload": value["metrics"]["workload"], "measured_need_bytes": reserved,
                     "predicted_memory_bytes": memory_budget(reserved), "source": path,
                     "host_peak_rss_bytes": value["metrics"]["peak_rss_bytes"]})
    return rows


def calculator_rows(b, excluded):
    sys.path.insert(0, str(ROOT / "recommendation"))
    import rec02_memory as inference

    metadata = {item["model_id"]: item for item in b.load(ROOT / GGUF_METADATA)["models"]}
    rows = []
    for path in CPU_MATRICES:
        matrix = b.load(ROOT / path)
        files = {model["id"]: model for model in matrix["models"]}
        for result in matrix["results"]:
            model = None if result["model"] in excluded else metadata.get(result["model"])
            if model is None or "error" in result or "sha256:" + files[result["model"]]["sha256"] != model["checksum"]:
                continue
            for run in result["runs"]:
                summary = run["summary"]
                if summary["samples"] == 0 or summary["succeeded"] != summary["samples"]:
                    continue
                weights = sum(inference.TensorGroup(**group).weight_bytes() for group in model["tensors"])
                kv = (model["layers"] * model["kv_heads"] * run["context_tokens"]
                      * (model["key_head_dim"] * 2 + model["value_head_dim"] * 2))
                measured = summary["peak_rss_bytes_max"]
                rows.append({"model_id": result["model"], "context_tokens": run["context_tokens"], "source": path,
                             "measured_peak_rss_bytes": measured, "calculator": "rec02_memory",
                             "calculator_total_bytes": None,
                             "calculator_total_reason": "no measured allocation profile (runtime, workspace, safety "
                                                        "and arm64 repack bytes); REC-02 refuses to assume them",
                             "analytical_floor_bytes": weights + kv, "floor_weights_bytes": weights, "floor_kv_bytes": kv,
                             "floor_error_percent": round(100 * (weights + kv - measured) / measured, 2)})
    return rows


def evaluate():
    b = builder()
    spec = json.loads((ROOT / SPEC).read_text(encoding="utf-8"))
    inputs_bytes = (ROOT / INPUTS).read_bytes()
    inputs = json.loads(inputs_bytes)
    paths = inference_rows(b, spec, inputs)
    paths["fitted_leave_one_model_out"] = fitted_rows(b, spec)
    paths["training_measured"] = training_rows(b, spec, inputs)
    for rows in paths.values():
        rows.sort(key=lambda r: (r["platform_id"], r["backend"], r["model_id"], r["context_tokens"],
                                 r["draft_model_id"] or "", r.get("workload", ""), r.get("source", "")))
    calculator = calculator_rows(b, frozenset(spec.get("excluded_models", [])))
    errors = [abs(item["floor_error_percent"]) for item in calculator]
    return {
        "schema_version": SCHEMA, "spec": SPEC, "evidence_commit": spec["evidence_commit"],
        "inputs": {"path": INPUTS, "sha256": hashlib.sha256(inputs_bytes).hexdigest()},
        "method": ("offline replay: truth = measured need of each committed run (builder sizing); "
                   "decision = predicted memory_bytes <= budget; budgets = factor x measured need "
                   "and the predicted memory_bytes"),
        "budget_factors": list(BUDGET_FACTORS),
        "scope": "committed HW-04/HW-05 evidence only; no new hardware runs; no discrete-GPU training measurement",
        "summary": {name: confusion(rows) for name, rows in paths.items()},
        "calculator_vs_measured": {
            "summary": {"rows": len(calculator), "calculator_totals": 0,
                        "floor_mean_abs_error_percent": round(sum(errors) / len(errors), 2) if errors else None,
                        "floor_never_exceeds_measured": all(item["floor_error_percent"] <= 0 for item in calculator)},
            "rows": calculator},
        "rows": paths,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    value = evaluate()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, summary in value["summary"].items():
        print(f"{name}: TP={summary['tp']} FP={summary['fp']} TN={summary['tn']} FN={summary['fn']} "
              f"FP rate={summary['fp_rate']} ({summary['configurations']} configurations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
