"""Build the REC-08 `rec08-cpu-inputs-v1` file from HW-05 model matrix evidence.

Options are per REC-06 CPU platform (OS + architecture + execution context), not per
CPU model: any machine on a supported platform gets every model whose memory need fits
its own observed available memory. For each model and context the memory value is the
largest peak RSS measured on that architecture, x 1.2, rounded up to 0.5 GiB
(confidence "medium"). Without a same-architecture measurement the largest value from
any architecture is used instead (confidence "low"). Only samples that exited 0, ran at
the requested n_ctx and generated tokens count (tools/measure_models.py).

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
HALF_GIB = 512 * 1024 ** 2
MARGIN = 1.2
REPOSITORY = "https://github.com/eouya2/local-llm-compass/blob/"


def candidate_bytes(peak_rss):
    return math.ceil(peak_rss * MARGIN / HALF_GIB) * HALF_GIB


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def runtime_checksum(profiles, os_name, architecture):
    found = [p["artifact"]["checksum"] for p in profiles["profiles"]
             if p["platform"] == {"os": os_name, "architecture": architecture}
             and p["runtime"]["backend"] == "cpu"]
    if len(found) != 1:
        raise ValueError(f"expected one CPU runtime profile for {os_name}/{architecture}, found {len(found)}")
    return found[0]


def measurements(path, matrix, catalog, profiles):
    """Yield (architecture, model record, context, peak RSS, eval tok/s, date) per valid run."""
    if matrix.get("schema_version") != "hw05-model-matrix-v1":
        raise ValueError(f"{path}: unsupported matrix schema")
    host = matrix["host"]
    if "sha256:" + matrix["runtime"]["sha256"] != runtime_checksum(profiles, host["os"], host["architecture"]):
        raise ValueError(f"{path}: measured runtime is not the pinned profile artifact")
    by_sha = {record["checksum"]: record for record in catalog}
    files = {model["id"]: model for model in matrix["models"]}
    collected = dt.date.fromisoformat(matrix["recorded_at"][:10])
    for result in matrix["results"]:
        if "error" in result:
            continue
        record = by_sha.get("sha256:" + files[result["model"]]["sha256"])
        if record is None:
            raise ValueError(f"{path}: {result['model']} is not in the catalog")
        for run in result["runs"]:
            summary, context = run["summary"], run["context_tokens"]
            # Every sample must have run at the requested context and generated output.
            if (summary["samples"] == 0 or summary["succeeded"] != summary["samples"]
                    or summary.get("observed_context_tokens") != context):
                continue
            yield (host["architecture"], record, context, summary["peak_rss_bytes_max"],
                   summary["eval_tokens_per_second_median"], collected, path)


def build(spec, root=ROOT):
    catalog = load(root / "backend/examples/demo-models.json")
    profiles = load(root / "contracts/runtime-profiles.json")
    rows = {row["id"]: row for row in load(root / "recommendation/contracts/rec06/catalog.json")["rows"]}
    runs = [item for path in spec["matrices"]
            for item in measurements(path, load(root / path), catalog, profiles)]
    commit = spec["evidence_commit"]
    sizes = sorted({(record["size_bytes"], record["model_id"]) for _, record, *_ in runs}, reverse=True)
    quality_rank = {model_id: index for index, (_, model_id) in enumerate(sizes, 1)}
    speed_rank = {model_id: len(sizes) + 1 - rank for model_id, rank in quality_rank.items()}
    keys = sorted({(record["model_id"], context) for _, record, context, *_ in runs})
    options = []
    for platform in spec["platforms"]:
        row = rows[platform["platform_id"] + "-inference"]
        checksum = runtime_checksum(profiles, platform["os"], platform["architecture"])
        references = [REPOSITORY + commit + "/" + path for path in platform["condition_evidence"]]
        for model_id, context in keys:
            matching = [item for item in runs if item[1]["model_id"] == model_id and item[2] == context]
            same_arch = [item for item in matching if item[0] == platform["architecture"]]
            chosen = max(same_arch or matching, key=lambda item: item[3])
            _, record, _, rss, _, collected, path = chosen
            evidence = REPOSITORY + commit + "/" + path
            measured_max = max(item[2] for item in runs if item[1]["model_id"] == model_id)
            options.append({
                "model_id": record["model_id"], "model_revision": record["revision"],
                "model_checksum": record["checksum"], "runtime_checksum": checksum,
                "platform_id": platform["platform_id"],
                "context_tokens": context, "max_context_tokens": measured_max, "batch_size": min(context, 512),
                "memory_bytes": candidate_bytes(rss),
                "memory_confidence": "medium" if same_arch else "low",
                "memory_reference": evidence, "support_reference": evidence,
                "collected": collected.isoformat(),
                "expires": (collected + dt.timedelta(days=spec["valid_days"])).isoformat(),
                "platform_conditions": {condition: references + [evidence] for condition in row["conditions"]},
                "quality_rank": quality_rank[model_id], "speed_rank": speed_rank[model_id],
            })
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
