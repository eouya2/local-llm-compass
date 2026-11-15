"""MLX LoRA/QLoRA training for one leased job (mlx_lm.lora in the pinned mlx-lm runtime).

The job downloads its dataset over the runner channel (every file's sha256 checked against the
dataset manifest the server serves), evaluates the dataset's fixed eval prompts before and after
training (greedy, expected-keyword hits), trains the adapter, and reports both sides plus cost.
The adapter stays in the private job directory; its sha256 and size go into the result.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .planning_validation import PlanError
from .mlx_runner import JOB_PREFIX, stage_mlx
from .runner_contract import validate_request

DATA_FILES = ("train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json")
MAX_DATASET_BYTES = 64 * 1024 * 1024
EVAL_TOKENS = 48


class DatasetDownloadFailed(Exception):
    """The pinned dataset could not be fetched or verified; nothing trains without it."""


def download_dataset(client, dataset, directory):
    """Fetch and verify the pinned dataset into ``directory``; returns (data dir, eval items)."""
    base = f"/datasets/{dataset['dataset_id']}/revisions/{dataset['revision']}/files"
    status, headers, body = client.fetch_file(f"{base}/manifest.json", MAX_DATASET_BYTES)
    if status != 200:
        raise DatasetDownloadFailed("dataset_manifest_unavailable")
    try:
        manifest = json.loads(body)
        files = manifest["files"]
    except (ValueError, KeyError, TypeError):
        raise DatasetDownloadFailed("dataset_manifest_unavailable") from None
    data = Path(directory) / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    for name in DATA_FILES:
        entry = files.get(name)
        if not isinstance(entry, dict) or "checksum" not in entry:
            raise DatasetDownloadFailed("dataset_file_missing")
        status, headers, body = client.fetch_file(f"{base}/{name}", MAX_DATASET_BYTES)
        checksum = "sha256:" + hashlib.sha256(body).hexdigest()
        if status != 200 or checksum != entry["checksum"] or headers.get("X-Checksum") != checksum:
            raise DatasetDownloadFailed("dataset_checksum_mismatch")
        (data / name).write_bytes(body)
    try:
        evals = json.loads((data / "eval_prompts.json").read_text(encoding="utf-8"))
        if not isinstance(evals, list) or not evals:
            raise ValueError
    except (OSError, ValueError):
        raise DatasetDownloadFailed("dataset_eval_unreadable") from None
    return data, evals


def keyword_hits(evals, answers):
    """How many answers contain an expected keyword (greedy before/after comparison)."""
    made = 0
    for item, answer in zip(evals, answers):
        expected = item.get("expect") or []
        if any((kw in answer) if isinstance(kw, str) else all(part in answer for part in kw)
               for kw in expected):
            made += 1
    return made


class MlxTrainingRunner:
    """One training job: dataset download, before/after eval, mlx_lm.lora, metrics.

    Mirrors MlxRunner's staging (same pinned runtime and model), then runs three kinds of
    processes with the staged interpreter: greedy eval generations before training, one
    ``mlx_lm lora --train`` run, and the same eval with ``--adapter-path`` afterwards.
    """

    prefix = JOB_PREFIX
    backend = "mlx"

    def __init__(self, spec, runtime_path, wheel_paths, model_paths, workspace, client, *,
                 approved_digest, draft_paths=()):
        digest = validate_request(spec)
        if ("training" not in spec or "session" in spec or spec.get("speculative") is not None
                or draft_paths):
            raise PlanError("invalid_runner_request")
        if approved_digest != digest:
            raise PlanError("development_approval_mismatch")
        self.spec = spec
        self.client = client
        self.digest = digest
        self.workspace = Path(workspace)
        self.job_dir = Path(tempfile.mkdtemp(prefix=self.prefix, dir=self.workspace)).resolve()
        os.chmod(self.job_dir, 0o700)
        self._runtime_path, self._wheel_paths, self._model_paths = runtime_path, wheel_paths, model_paths
        self._before = None
        self.metrics = None

    def start(self):
        staged = stage_mlx(self.spec, self._runtime_path, self._wheel_paths, self._model_paths, self.job_dir)
        self._python = staged["interpreter"]
        self._model = staged["model"]
        self._data, self._evals = download_dataset(self.client, self.spec["training"]["dataset"], self.job_dir)
        self._adapter = self.job_dir / "adapters"
        self._adapter.mkdir(mode=0o700)
        self._before = self._evaluate(None)
        return self

    def _generate(self, prompt, adapter=None):
        argv = [str(self._python), "-I", "-m", "mlx_lm", "generate", "--model", str(self._model),
                "--prompt", prompt, "--max-tokens", str(EVAL_TOKENS), "--temp", "0",
                "--seed", str(self.spec["parameters"]["seed"])]
        if adapter is not None:
            argv += ["--adapter-path", str(adapter)]
        result = subprocess.run(argv, capture_output=True, text=True, cwd=str(self.job_dir))
        if result.returncode != 0:
            raise PlanError("runner_exit_failed")
        return result.stdout.split("==========")[-2] if "==========" in result.stdout else ""

    def _evaluate(self, adapter):
        return [self._generate(item["prompt"], adapter) for item in self._evals]

    def wait(self):
        training = self.spec["training"]
        argv = [str(self._python), "-I", "-m", "mlx_lm", "lora", "--model", str(self._model),
                "--train", "--data", str(self._data), "--iters", str(training["iters"]),
                "--batch-size", "2", "--num-layers", "8",
                "--max-seq-length", str(training["max_seq_length"]),
                "--seed", str(self.spec["parameters"]["seed"]), "--adapter-path", str(self._adapter)]
        started = time.monotonic()
        result = subprocess.run(argv, capture_output=True, text=True, cwd=str(self.job_dir))
        seconds = time.monotonic() - started
        if result.returncode != 0:
            raise PlanError("runner_exit_failed")
        after = self._evaluate(self._adapter)
        digest = hashlib.sha256()
        for path in sorted(self._adapter.glob("*")):
            digest.update(path.read_bytes())
        self.metrics = {
            "workload": training["workload"], "iters": training["iters"],
            "lora_rank": training["lora_rank"], "seconds": round(seconds, 2),
            "seconds_per_iter": round(seconds / max(training["iters"], 1), 3),
            "keyword_hits_before": keyword_hits(self._evals, self._before),
            "keyword_hits_after": keyword_hits(self._evals, after),
            "eval_items": len(self._evals),
            "adapter_bytes": sum(path.stat().st_size for path in self._adapter.glob("*")),
            "adapter_checksum": "sha256:" + digest.hexdigest(),
            "before": self._before, "after": after,
        }
        return self.metrics

    def output_path(self):
        path = self.job_dir / "training.json"
        path.write_text(json.dumps(self.metrics, ensure_ascii=False, indent=1), encoding="utf-8")
        return path

    def adapter_paths(self):
        return sorted(self._adapter.glob("*"))

    def stop(self):
        pass

    def cancel(self):
        pass
