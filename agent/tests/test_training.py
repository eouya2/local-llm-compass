"""Training grants bind the dataset bytes and reject inconsistent workloads before any execution."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from compass_agent.connection import AgentClient
from compass_agent.job_worker import JobRefused, JobSettings, authorize
from compass_agent.training import DatasetDownloadFailed, download_dataset
from compass_agent.training_child import validate_base_precision
from test_job_worker import TABLE, lease_runtime, make_job, mlx_job, mlx_model

MLX_PROFILE = next(profile for profile in TABLE if profile["runtime"]["backend"] == "mlx")
PLATFORM = ("macos", "aarch64")
SETTINGS = JobSettings(run_timeout_seconds=30, threads=2)


@pytest.mark.parametrize("workload, bits", [("lora", 8), ("qlora", 4)])
def test_product_training_requires_the_selected_mlx_base_precision(workload, bits):
    validate_base_precision(workload, {"quantization": {"group_size": 64, "bits": bits}})
    for config in ({}, {"quantization": {"bits": 16}}, {"quantization": {"bits": 12 - bits}}):
        with pytest.raises(ValueError, match="base precision"):
            validate_base_precision(workload, config)


def pin(raw):
    return {"checksum": "sha256:" + hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def dataset_bytes(evals=b'[{"prompt":"question","expect":["answer"]}]'):
    files = {name: b'{"messages":[]}\n' for name in ("train.jsonl", "valid.jsonl", "test.jsonl")}
    files["eval_prompts.json"] = evals
    pins = {name: pin(raw) for name, raw in files.items()}
    manifest = {"dataset_id": "compass-ko-sample-v1", "revision": "b" * 40,
                "checksum": pins["train.jsonl"]["checksum"], "files": pins}
    files["manifest.json"] = json.dumps(manifest).encode()
    metadata = {"dataset_id": manifest["dataset_id"], "revision": manifest["revision"],
                "checksum": manifest["checksum"], "license": "CC0-1.0",
                "manifest_checksum": pin(files["manifest.json"])["checksum"],
                "manifest_size_bytes": len(files["manifest.json"]),
                "files": [{"path": name, **entry} for name, entry in pins.items()]}
    return files, metadata


def training_lease():
    _, metadata = dataset_bytes()
    dataset = {key: metadata[key] for key in ("dataset_id", "revision", "checksum", "license")}
    dataset.update(format="jsonl-chat-v1", source="https://example.com/ds", split="train")
    configuration = mlx_job(workload="qlora", context_length=512, batch_size=2)["configuration"] | {
        "training": {"dataset_revision": dataset["revision"], "lora_rank": 8, "num_layers": 8,
                     "iters": 120, "max_seq_length": 512}}
    return {"job": make_job() | {"input": None, "dataset": dataset, "configuration": configuration},
            "model": mlx_model() | {"generation_defaults": {
                "temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
                "source": "https://huggingface.co/Qwen/Qwen3-8B#best-practices"}},
            "runtime": lease_runtime(MLX_PROFILE),
            "dataset_manifest": {key: metadata[key] for key in
                                 ("manifest_checksum", "manifest_size_bytes", "files")}}


@pytest.mark.parametrize("invalid", ["prompt", "backend", "revision", "unpinned", "draft", "rank", "context"])
def test_inconsistent_training_grants_cannot_start(invalid):
    lease = training_lease()
    if invalid == "prompt":
        lease["job"]["input"] = {"prompt": "x", "max_tokens": 4}
    elif invalid == "backend":
        lease["job"]["configuration"]["backend"] = "llama.cpp"
    elif invalid == "revision":
        lease["job"]["configuration"]["training"]["dataset_revision"] = "c" * 40
    elif invalid == "unpinned":
        del lease["dataset_manifest"]
    elif invalid == "draft":
        lease["speculative"] = {"draft_model": mlx_model(), "num_draft_tokens": 4}
    elif invalid == "rank":
        lease["job"]["configuration"]["training"]["lora_rank"] = True
    else:
        lease["job"]["configuration"]["context_length"] = 1024
    with pytest.raises(JobRefused):
        authorize(lease, TABLE, PLATFORM, SETTINGS)


@pytest.mark.parametrize("changed", ["manifest.json", "train.jsonl", "valid.jsonl", "eval_prompts.json"])
def test_tampered_dataset_is_never_accepted(changed, tmp_path):
    files, _ = dataset_bytes()
    wire = training_lease() | {"lease_id": "lease-1",
                              "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
    client = AgentClient("https://example.com", wire["job"]["host_id"], "runner-1")
    lease = client._lease(wire)
    spec, _ = authorize(lease, TABLE, PLATFORM, SETTINGS)
    metadata = spec["training"]["dataset"]
    files[changed] += b"modified"
    with pytest.raises(DatasetDownloadFailed):
        download_dataset(lambda name, limit: (200, {}, files[name]), metadata, tmp_path)


def test_train_checksum_cannot_be_rebound_by_a_new_manifest(tmp_path):
    files, metadata = dataset_bytes()
    metadata["checksum"] = "sha256:" + "c" * 64
    with pytest.raises(DatasetDownloadFailed):
        download_dataset(lambda name, limit: (200, {}, files[name]), metadata, tmp_path)


def test_eval_prompts_without_keywords_are_downloaded(tmp_path):
    files, metadata = dataset_bytes(b'[{"prompt":"question","expect":[]}]')
    data = download_dataset(lambda name, limit: (200, {}, files[name]), metadata, tmp_path)
    assert json.loads((data / "eval_prompts.json").read_text()) == [{"prompt": "question", "expect": []}]


@pytest.mark.parametrize("evals", [[], [{"prompt": "q"}], [{"prompt": "q", "expect": "answer"}],
                                   [{"prompt": "q", "expect": [""]}], [{"prompt": "", "expect": []}],
                                   [{"prompt": "q", "expect": ["a"] * 17}], [{"prompt": "q", "expect": []}] * 33])
def test_invalid_eval_prompts_are_refused(evals, tmp_path):
    files, metadata = dataset_bytes(json.dumps(evals).encode())
    with pytest.raises(DatasetDownloadFailed, match="^dataset_eval_invalid$"):
        download_dataset(lambda name, limit: (200, {}, files[name]), metadata, tmp_path)


def test_keyword_hits_count_only_prompts_that_have_keywords():
    from compass_agent.training_child import evaluation

    keyed, free = {"prompt": "port?", "expect": ["8080"]}, {"prompt": "greeting?", "expect": []}
    assert evaluation([free, free], ["a", "8080"], ["b", "8080"]) == {
        "keyword_hits_before": 0, "keyword_hits_after": 0, "eval_items": 2,
        "eval_results": [{"prompt": "greeting?", "expected_keywords": [], "before": "a", "after": "b"},
                         {"prompt": "greeting?", "expected_keywords": [], "before": "8080", "after": "8080"}],
        "evaluation_scope": "validation_prompt_responses"}
    mixed = evaluation([keyed, free], ["unknown", "8080"], ["It is 8080.", "8080"])
    assert (mixed["keyword_hits_before"], mixed["keyword_hits_after"], mixed["eval_items"]) == (0, 1, 2)
    assert mixed["evaluation_scope"] == "training_facts_memorization"
    assert mixed["eval_results"][0] == {"prompt": "port?", "expected_keywords": ["8080"],
                                        "before": "unknown", "after": "It is 8080."}


@pytest.mark.parametrize("keywords,hits,expected", [
    ([[], []], 0, "Training eval: 2 validation prompts answered before and after (no expected keywords); "),
    ([["a"], ["b"]], 2, "Training eval: expected-keyword hits 0/2 before -> 2/2 after; "),
    ([["a"], []], 1, "Training eval: expected-keyword hits 0/1 before -> 1/1 after; ")])
def test_training_log_names_the_comparison_that_was_made(keywords, hits, expected):
    from types import SimpleNamespace

    from compass_agent.job_worker import JobWorker

    metrics = {"workload": "qlora", "lora_rank": 8, "iters": 120, "seconds": 60.0, "seconds_per_iter": 0.5,
               "adapter_bytes": 2048, "eval_items": 2, "keyword_hits_before": 0, "keyword_hits_after": hits,
               "eval_results": [{"prompt": "q", "expected_keywords": words, "before": "x", "after": "y"}
                                for words in keywords]}
    run = SimpleNamespace(lease={"model": {"model_id": "model", "revision": "a" * 40},
                                 "runtime": {"profile_id": "mlx-profile"}}, uploads=[])
    entries = JobWorker._training_entries(
        SimpleNamespace(_entry=lambda run, level, message: message), run,
        {"training": {"dataset": {"dataset_id": "own-notes-0f1e2d3c"}, "max_seq_length": 512}},
        {"state": "succeeded", "training": metrics}, SimpleNamespace(adapter_artifacts=lambda: []), [])
    assert entries[1] == expected + "60.0 s for 120 iters (0.5 s/iter); adapter 2 KiB"


def test_mlx_adapter_config_leaves_no_local_path_and_keeps_lora_settings(tmp_path):
    from compass_agent.training_child import portable_adapter_config

    job = tmp_path / "mlx-run-x"
    lora = {"fine_tune_type": "lora", "num_layers": 8, "lora_parameters": {"rank": 8, "dropout": 0.0, "scale": 20.0},
            "config": None, "resume_adapter_file": None, "max_seq_length": 512}
    (tmp_path / "adapter_config.json").write_text(json.dumps(
        {**lora, "model": str(job / "model"), "data": str(job / "data"), "adapter_path": str(job / "adapters")}))
    portable_adapter_config(tmp_path, "mlx-community/Qwen3-0.6B-8bit", "compass-ko-sample-v1")
    text = (tmp_path / "adapter_config.json").read_text()
    assert str(tmp_path) not in text
    assert json.loads(text) == {**lora, "model": "mlx-community/Qwen3-0.6B-8bit",
                                "data": "compass-ko-sample-v1", "adapter_path": "."}


def test_mlx_adapter_config_with_another_local_path_fails_closed(tmp_path):
    from compass_agent.training_child import portable_adapter_config

    (tmp_path / "adapter_config.json").write_text(json.dumps({"model": "/m", "resume_adapter_file": "/x/a.safetensors"}))
    with pytest.raises(ValueError, match="^adapter_metadata_not_portable$"):
        portable_adapter_config(tmp_path, "mlx-community/Qwen3-0.6B-8bit", "compass-ko-sample-v1")
