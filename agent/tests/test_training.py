"""LoRA/QLoRA lease authorization and dataset verification (no training runs here)."""
import json


from compass_agent.job_worker import JobRefused, JobSettings, authorize
from test_job_worker import TABLE, lease_runtime, make_job, mlx_job, mlx_model

MLX_PROFILE = next(profile for profile in TABLE if profile["runtime"]["backend"] == "mlx")
MLX_RUNTIME = lease_runtime(MLX_PROFILE)
PLATFORM = ("macos", "aarch64")
SETTINGS_ = JobSettings(run_timeout_seconds=30, threads=2)


def training_lease(**changes):
    dataset = {"dataset_id": "compass-ko-sample-v1", "revision": "b" * 40, "format": "jsonl-text-v1",
               "checksum": "sha256:" + "c" * 64, "license": "CC0-1.0", "source": "https://example.com/ds",
               "split": "train"}
    model = dict(mlx_model()) | {"generation_defaults": None}
    configuration = mlx_job(workload="qlora", context_length=512)["configuration"] | {
        "training": {"dataset_revision": dataset["revision"], "lora_rank": 16, "iters": 120,
                     "max_seq_length": 512}}
    lease = {"job": make_job() | {"input": None, "dataset": dataset, "configuration": configuration},
             "model": model, "runtime": MLX_RUNTIME}
    return json.loads(json.dumps(lease)) | changes


def test_training_lease_maps_to_an_mlx_lora_request():
    spec, digest = authorize(training_lease(), TABLE, PLATFORM, SETTINGS_)
    assert spec["adapter"] == "mlx-lm-lora-0.32.2" and "session" not in spec and "speculative" not in spec
    assert spec["parameters"]["prompt"] is None and spec["parameters"]["max_tokens"] is None
    assert spec["training"]["workload"] == "qlora" and spec["training"]["iters"] == 120
    assert spec["training"]["dataset"]["dataset_id"] == "compass-ko-sample-v1"
    assert digest


def test_training_refusals():
    def refused(lease, code):
        try:
            authorize(lease, TABLE, PLATFORM, SETTINGS_)
        except JobRefused as error:
            assert error.code == code
            return
        raise AssertionError(code)

    base = training_lease()
    refused(json.loads(json.dumps(base)) | {"job": base["job"] | {"input": {"prompt": "x", "max_tokens": 4}}},
            "JOB_INPUT_INVALID")
    base = training_lease()
    refused(json.loads(json.dumps(base)) | {"job": base["job"] | {"configuration": base["job"]["configuration"]
            | {"backend": "llama.cpp"}}}, "JOB_WORKLOAD_UNSUPPORTED")
    # A training job never carries a speculative draft, whatever its shape.
    base = training_lease()
    with_speculative = json.loads(json.dumps(base))
    with_speculative["speculative"] = {"draft_model": dict(mlx_model()), "num_draft_tokens": 4}
    refused(with_speculative, "JOB_INPUT_INVALID")
