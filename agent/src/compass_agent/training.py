"""Pinned MLX LoRA/QLoRA jobs, using the same bounded process lifecycle as inference."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path

from .mlx_runner import JOB_PREFIX, MlxRunner, _private_text, _stamp, stage_mlx
from .mlx_contract import MLX_REQUEST_KINDS, MLX_TRAIN_ADAPTER
from .planning_validation import PlanError
from .runner_process import ProcessRunner

DATA_FILES = ("train.jsonl", "valid.jsonl", "test.jsonl", "eval_prompts.json")
MAX_DATASET_BYTES = 64 * 1024 * 1024


class DatasetDownloadFailed(Exception):
    """The consented dataset cannot be fetched or verified; nothing trains without it."""


def download_dataset(fetch, dataset, directory):
    """Verify every byte against the lease's immutable manifest and file pins, not HTTP headers."""
    status, _, raw = fetch("manifest.json", dataset["manifest_size_bytes"])
    if (status != 200 or len(raw) != dataset["manifest_size_bytes"]
            or "sha256:" + hashlib.sha256(raw).hexdigest() != dataset["manifest_checksum"]):
        raise DatasetDownloadFailed("dataset_manifest_mismatch")
    try:
        manifest = json.loads(raw)
        if (manifest["dataset_id"], manifest["revision"], manifest["checksum"]) != (
                dataset["dataset_id"], dataset["revision"], dataset["checksum"]):
            raise ValueError
        pins = {item["path"]: item for item in dataset["files"]}
        if set(pins) != set(DATA_FILES) or set(manifest["files"]) != set(DATA_FILES):
            raise ValueError
        if any(manifest["files"][name] != {key: pins[name][key] for key in ("checksum", "size_bytes")}
               for name in DATA_FILES):
            raise ValueError
        if sum(item["size_bytes"] for item in pins.values()) > MAX_DATASET_BYTES:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise DatasetDownloadFailed("dataset_manifest_mismatch") from None
    data = Path(directory) / "data"
    data.mkdir(mode=0o700)
    _private_text(data / "manifest.json", raw.decode("utf-8"))
    for name in DATA_FILES:
        pin = pins[name]
        status, _, raw = fetch(name, pin["size_bytes"])
        if (status != 200 or len(raw) != pin["size_bytes"]
                or "sha256:" + hashlib.sha256(raw).hexdigest() != pin["checksum"]):
            raise DatasetDownloadFailed("dataset_checksum_mismatch")
        _private_text(data / name, raw.decode("utf-8"))
    try:
        items = json.loads((data / "eval_prompts.json").read_text())
        if not isinstance(items, list) or not 1 <= len(items) <= 32:
            raise ValueError
        for item in items:
            if (not isinstance(item["prompt"], str) or not 1 <= len(item["prompt"]) <= 4096
                    or not isinstance(item["expect"], list) or not 1 <= len(item["expect"]) <= 16
                    or any(not isinstance(word, str) or not 1 <= len(word) <= 128 for word in item["expect"])):
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise DatasetDownloadFailed("dataset_eval_invalid") from None
    return data


class MlxTrainingRunner(MlxRunner):
    """Install the pinned framework, verify the dataset, train and evaluate in one bounded child.

    stop/cancel apply during preparation and training, and wait is the process-group cleanup barrier.
    The base runner's model identities, private environment, closure verification and cleanup apply.
    """

    def __init__(self, spec, runtime_path, wheel_paths, model_paths, workspace, fetch, *, approved_digest):
        super().__init__(spec, runtime_path, wheel_paths, model_paths, workspace, approved_digest=approved_digest)
        if "training" not in spec or "session" in spec or "speculative" in spec:
            raise PlanError("invalid_runner_request")
        self._fetch = fetch
        self.metrics = None
        self._adapter_artifacts = []

    def _step(self, argv, prefix):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise PlanError("training_timeout")
        process = ProcessRunner(argv, self.job_dir, self._environment(), timeout_seconds=remaining,
                                log_limit_bytes=self.spec["parameters"]["log_limit_bytes"], log_prefix=prefix)
        self._launch(process)
        result = process.wait()
        self._process_started = False
        if result["state"] != "succeeded":
            self._manifest.update(state=self._request or result["state"], process=result)
            return False
        return True

    def start(self):
        import tempfile

        if self._started:
            raise PlanError("runner_already_started")
        self._started = True
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise PlanError("invalid_workspace")
        self._deadline = time.monotonic() + self.spec["parameters"]["timeout_seconds"]
        self.job_dir = Path(tempfile.mkdtemp(prefix=JOB_PREFIX, dir=self.workspace)).resolve()
        scope, schema, authorization = MLX_REQUEST_KINDS[self.spec["schema_version"]]
        self._manifest = {
            "schema_version": schema, "adapter": MLX_TRAIN_ADAPTER, "scope": scope,
            "request_digest": self.digest, "authorization": authorization,
            "server_consent_verified": False, "hardware_report_updated": False,
            "request": self.spec, "started_at": _stamp(), "finished_at": None,
            "state": "preparing", "error": None, "runtime_retained": False, "cleanup_confirmed": True,
            "training": None, "process": None,
        }
        try:
            if self._request:
                self._manifest["state"] = self._request
                return self
            staged = stage_mlx(self.spec, self.runtime_path, self.wheel_paths, self.model_paths, self.job_dir)
            self._manifest["artifacts"] = staged["measurements"]
            self._identities = staged["model_identities"]
            self._manifest["runtime_retained"] = True
            for name in ("home", "tmp", "adapters"):
                (self.job_dir / name).mkdir(mode=0o700)
            requirements = "".join("{} --hash=sha256:{}\n".format(path, wheel["checksum"].removeprefix("sha256:"))
                                   for path, wheel in zip(staged["wheels"], self.spec["runtime_extras"]))
            _private_text(self.job_dir / "requirements.txt", requirements)
            python = str(staged["python"])
            if not self._step([python, "-I", "-m", "pip", "install", "--isolated", "--no-index", "--no-deps",
                               "--require-hashes", "--only-binary", ":all:", "--no-cache-dir",
                               "--disable-pip-version-check", "-r", str(self.job_dir / "requirements.txt")], "install-"):
                return self
            data = download_dataset(self._fetch, self.spec["training"]["dataset"], self.job_dir)
            request = {"training": self.spec["training"], "model": str(staged["model"]),
                       "base_model": self.spec["model"]["repo"] or self.spec["model"]["name"],
                       "data": str(data), "adapters": str(self.job_dir / "adapters"),
                       "seed": self.spec["parameters"]["seed"], "result": str(self.job_dir / "training.json")}
            _private_text(self.job_dir / "training-request.json", json.dumps(request))
            self._argv = [python, "-I", str(Path(__file__).with_name("training_child.py")),
                          str(self.job_dir / "training-request.json")]
            self._manifest["state"] = "running"
            return self
        except DatasetDownloadFailed:
            self._manifest.update(state="failed", error="dataset_download_failed")
            raise
        except (OSError, PlanError) as error:
            self._manifest.update(state="failed", error=getattr(error, "code", "runner_io_failed"))
            raise
        finally:
            self._save()

    def wait(self):
        if self._manifest is None:
            raise PlanError("runner_not_started")
        if self._manifest["finished_at"] is not None:
            return self._manifest
        try:
            if self._manifest["state"] == "running":
                if not self._model_unchanged():
                    raise PlanError("staged_model_modified")
                if self._step(self._argv, "train-"):
                    if not self._model_unchanged():
                        raise PlanError("staged_model_modified")
                    result = json.loads(self.output_path().read_text())
                    self.metrics = result["metrics"]
                    for artifact in result["artifacts"]:
                        path = self.job_dir / "adapters" / artifact["path"]
                        raw = path.read_bytes()
                        if (len(raw) != artifact["size_bytes"]
                                or "sha256:" + hashlib.sha256(raw).hexdigest() != artifact["checksum"]):
                            raise PlanError("artifact_checksum_mismatch")
                    self._adapter_artifacts = result["artifacts"]
                    self._manifest.update(state="succeeded", training=self.metrics)
        except (OSError, ValueError, KeyError, PlanError) as error:
            self._manifest.update(state="failed", error=getattr(error, "code", "training_output_invalid"))
        finally:
            self._manifest["finished_at"] = _stamp()
            self._save()
        return self._manifest

    def output_path(self):
        return self.job_dir / "training.json"

    def adapter_artifacts(self):
        return [dict(item) for item in self._adapter_artifacts]

    def close(self):
        if self._process_started:
            self.cancel()
            self._process.wait()
            self._process_started = False
        if self._manifest is not None and self._manifest["finished_at"] is None:
            self._manifest.update(state=self._request or "failed", finished_at=_stamp())
            self._save()
        if self.job_dir is not None:
            data = self.job_dir / "data"
            if data.exists():
                shutil.rmtree(data)
            (self.job_dir / "training-request.json").unlink(missing_ok=True)
