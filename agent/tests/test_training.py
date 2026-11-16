"""Training grants bind the dataset bytes and reject inconsistent workloads before any execution."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from compass_agent.connection import AgentClient
from compass_agent.job_worker import JobRefused, JobSettings, authorize
from compass_agent.training import DatasetDownloadFailed, download_dataset
from test_job_worker import TABLE, lease_runtime, make_job, mlx_job, mlx_model

MLX_PROFILE = next(profile for profile in TABLE if profile["runtime"]["backend"] == "mlx")
PLATFORM = ("macos", "aarch64")
SETTINGS = JobSettings(run_timeout_seconds=30, threads=2)


def pin(raw):
    return {"checksum": "sha256:" + hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def dataset_bytes():
    files = {name: b'{"messages":[]}\n' for name in ("train.jsonl", "valid.jsonl", "test.jsonl")}
    files["eval_prompts.json"] = b'[{"prompt":"question","expect":["answer"]}]'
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
