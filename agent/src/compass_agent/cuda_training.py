"""Product CUDA training using verified Python staging and bounded process groups."""
import hashlib
import json
import os
from pathlib import Path
import math
import re
import shutil
import stat
import tempfile
import time

from .cuda_training_contract import (
    CUDA_REQUEST_KINDS, CUDA_TRAIN_ADAPTER, is_cuda_training_request,
)
from .mlx_runner import _private_text, _stamp, stage_mlx
from .planning_validation import PlanError, load_json
from .runner_contract import validate_request
from .runner_process import ProcessRunner
from .training import DatasetDownloadFailed, MlxTrainingRunner, download_dataset

JOB_PREFIX = "cuda-training-run-"
# The driver's JIT cache is capped at 4 GiB (CUDA_CACHE_MAXSIZE upper bound).
JIT_CACHE_MAX_BYTES = 4 * 1024**3
_ERROR_CODES = frozenset({
    "gpu_unavailable", "cuda_bf16_unsupported", "cuda_device_unsupported", "cuda_out_of_memory",
    "cuda_device_unavailable", "unsupported_cuda_capability", "cuda_driver_unavailable", "cuda_driver_too_old",
    "unmeasured_cuda_runtime", "unsupported_cuda_platform", "framework_package_missing",
    "bitsandbytes_cuda130_unavailable", "bitsandbytes_nf4_double_quant_unavailable", "cuda_model_offloaded",
    "unmeasured_framework_versions", "dataset_manifest_checksum_mismatch", "dataset_manifest_invalid",
    "dataset_file_checksum_mismatch", "model_file_checksum_mismatch", "base_snapshot_must_be_unquantized",
    "adapter_reload_output_mismatch", "non_finite_training_loss", "non_finite_training_gradient",
    "non_finite_validation_loss", "invalid_training_rows", "invalid_eval_prompts",
    "adapter_artifacts_missing", "adapter_artifacts_changed", "invalid_adapter_artifact", "adapter_metadata_not_portable",
    "model_file_pins_missing", "invalid_model_config", "invalid_weight_index", "unmeasured_model_architecture", "unpinned_model_files",
    "invalid_input_directory", "dataset_too_large", "invalid_model_path", "unmeasured_revision",
    "invalid_training_request", "invalid_seed", "invalid_training_settings", "unsupported_training_workload",
    "training_setting_out_of_bounds", "invalid_training_path", "adapter_output_exists", "result_output_exists",
    "invalid_output_directory", "overlapping_training_paths", "training_sequence_has_no_targets",
    "adapter_has_no_trainable_parameters", "training_execution_failed", "cuda_training_failed"})


def _check_metrics(metrics, plan, artifacts):
    integers = {"peak_memory_bytes", "peak_rss_bytes", "keyword_hits_before", "keyword_hits_after",
                "eval_items", "adapter_bytes"}
    numbers = {"seconds", "seconds_per_iter", "validation_loss_before", "validation_loss_after"}
    expected = set(plan) - {"dataset"}
    if (not isinstance(metrics, dict) or set(metrics) != expected | integers | numbers | {
            "eval_results", "evaluation_scope"}
            or any(type(metrics[key]) is not type(plan[key]) or metrics[key] != plan[key] for key in expected)
            or any(type(metrics[key]) is not int or not 0 <= metrics[key] <= 2**63 - 1 for key in integers)
            or any(type(metrics[key]) not in (int, float) or not math.isfinite(metrics[key])
                   or metrics[key] < 0 for key in numbers)
            or metrics["seconds"] <= 0 or metrics["seconds_per_iter"] <= 0
            or metrics["peak_memory_bytes"] <= 0 or metrics["peak_rss_bytes"] <= 0
            or not 1 <= metrics["eval_items"] <= 32
            or max(metrics["keyword_hits_before"], metrics["keyword_hits_after"]) > metrics["eval_items"]
            or metrics["adapter_bytes"] != sum(item["size_bytes"] for item in artifacts)
            or metrics["evaluation_scope"] != "training_facts_memorization"
            or not isinstance(metrics["eval_results"], list)
            or len(metrics["eval_results"]) != metrics["eval_items"]):
        raise PlanError("training_output_invalid")
    for item in metrics["eval_results"]:
        if (not isinstance(item, dict) or set(item) != {"prompt", "expected_keywords", "before", "after"}
                or any(not isinstance(item[key], str) for key in ("prompt", "before", "after"))
                or not isinstance(item["expected_keywords"], list) or not item["expected_keywords"]
                or any(not isinstance(word, str) or not word for word in item["expected_keywords"])):
            raise PlanError("training_output_invalid")


class CudaTrainingRunner(MlxTrainingRunner):
    """Install a fixed CUDA wheel closure offline, then execute the product PEFT child.

    ProcessRunner cancellation covers installation and training. One monotonic deadline
    spans staging, installation, dataset fetch, training, evaluation and adapter reload.
    """

    _accepts_request = staticmethod(is_cuda_training_request)

    def __init__(self, spec, runtime_path, wheel_paths, model_paths, workspace, fetch, *, approved_digest):
        if not is_cuda_training_request(spec):
            raise PlanError("invalid_runner_request")
        super().__init__(spec, runtime_path, wheel_paths, model_paths, workspace, fetch,
                         approved_digest=approved_digest)

    def _environment(self):
        environment = super()._environment()
        root = self.job_dir / "runtime" / "python"
        site = root / "lib" / "python3.13" / "site-packages"
        directories = [root / "lib", site / "torch" / "lib", site / "bitsandbytes"]
        nvidia = site / "nvidia"
        if nvidia.is_dir() and not nvidia.is_symlink():
            directories += [item / "lib" for item in sorted(nvidia.iterdir()) if item.is_dir() and not item.is_symlink()]
        # WSL exposes the host-provided driver here; no inherited loader path is trusted.
        driver = Path("/usr/lib/wsl/lib")
        if driver.is_dir() and not driver.is_symlink():
            directories.append(driver)
        environment["LD_LIBRARY_PATH"] = os.pathsep.join(str(path) for path in directories)
        environment["CUDA_VISIBLE_DEVICES"] = "0"
        environment["BNB_CUDA_VERSION"] = "130"
        environment["CUDA_CACHE_PATH"] = str(self._jit_cache())
        environment["CUDA_CACHE_MAXSIZE"] = str(JIT_CACHE_MAX_BYTES)
        return environment

    def _jit_cache(self):
        """Driver JIT cache shared by jobs of this exact runtime bundle, outside every job directory.

        The pinned PyTorch wheels stop at sm_120 + compute_120 PTX and GB10 is sm_121, so the driver
        JIT-compiles part of the code at first use. Inside the per-job HOME that work was thrown away
        after every job; kept here, a GB10 LoRA training child took 25 s instead of 48 s.
        The cache holds only driver-derived code for this bundle's pinned PTX.
        """
        path = self.workspace / "cuda-jit-cache" / self.spec["bundle_checksum"].removeprefix("sha256:")
        for item in (path.parent, path):
            item.mkdir(mode=0o700, exist_ok=True)
        for item in (path.parent, path):
            info = item.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077):
                raise PlanError("invalid_workspace")
        return path

    def _step(self, argv, prefix):
        if prefix != "train-":
            return super()._step(argv, prefix)
        from .cuda_runtime_projection import verify_cuda_training_cwd

        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise PlanError("training_timeout")
        cwd = verify_cuda_training_cwd(self.job_dir / "runtime")
        process = ProcessRunner(argv, self.job_dir, self._environment(), timeout_seconds=remaining,
            log_limit_bytes=self.spec["parameters"]["log_limit_bytes"], log_prefix=prefix, process_cwd=cwd)
        self._launch(process)
        result = process.wait()
        self._process_started = False
        if result["state"] != "succeeded":
            self._manifest.update(state=self._request or result["state"], process=result)
            return False
        return True

    def start(self):
        if self._started:
            raise PlanError("runner_already_started")
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise PlanError("invalid_workspace")
        runtime, wheels = self.spec["runtime_artifact"], self.spec["runtime_extras"]
        required = runtime["download_bytes"] + runtime["installed_bytes"] + sum(
            item["download_bytes"] + item["installed_bytes"] for item in wheels)
        required += 2 * self.spec["parameters"]["log_limit_bytes"] + sum(
            item["size_bytes"] for item in self.spec["training"]["dataset"]["files"]) + 1024 ** 3
        if shutil.disk_usage(self.workspace).free < required:
            raise PlanError("insufficient_workspace")
        self._started = True
        self._deadline = time.monotonic() + self.spec["parameters"]["timeout_seconds"]
        self.job_dir = Path(tempfile.mkdtemp(prefix=JOB_PREFIX, dir=self.workspace)).resolve()
        scope, schema, authorization = CUDA_REQUEST_KINDS[self.spec["schema_version"]]
        self._manifest = {"schema_version": schema, "adapter": CUDA_TRAIN_ADAPTER, "scope": scope,
            "request_digest": self.digest, "authorization": authorization, "server_consent_verified": False,
            "hardware_report_updated": False, "request": self.spec, "started_at": _stamp(), "finished_at": None,
            "state": "preparing", "error": None, "runtime_retained": False, "cleanup_confirmed": True,
            "training": None, "process": None}
        try:
            if self._request:
                self._manifest["state"] = self._request
                return self
            staged = stage_mlx(self.spec, self.runtime_path, self.wheel_paths, self.model_paths, self.job_dir)
            self._manifest["artifacts"] = staged["measurements"]
            self._identities = staged["model_identities"]
            self._manifest["runtime_retained"] = True
            for name in ("home", "tmp"):
                (self.job_dir / name).mkdir(mode=0o700)
            _private_text(self.job_dir / "requirements.txt", "".join(
                "{} --hash=sha256:{}\n".format(path.as_uri(), wheel["checksum"].removeprefix("sha256:"))
                for path, wheel in zip(staged["wheels"], wheels)))
            python = str(staged["python"])
            self._manifest["state"] = "installing"
            self._save()
            if not self._step([python, "-I", "-m", "pip", "install", "--isolated", "--no-index", "--no-deps",
                "--require-hashes", "--only-binary", ":all:", "--no-cache-dir", "--no-input", "--progress-bar", "off",
                "--disable-pip-version-check", "-r", str(self.job_dir / "requirements.txt")], "install-"):
                if self._manifest["state"] == "failed":
                    self._manifest["error"] = "runtime_install_failed"
                return self
            if self._request:
                self._manifest["state"] = self._request
                return self
            from .cuda_runtime_projection import project_installed_cuda_runtime

            self._manifest["state"] = "projecting_runtime"
            self._save()
            self._manifest["runtime_projection"] = project_installed_cuda_runtime(
                self.spec, self.job_dir / "runtime", staged["wheels"],
                stop_requested=lambda: bool(self._request), deadline=self._deadline)
            dataset = self.spec["training"]["dataset"]
            def fetch(name, limit):
                if self._request:
                    raise PlanError("model_download_cancelled")
                if time.monotonic() >= self._deadline:
                    raise PlanError("training_timeout")
                return self._fetch(name, limit)
            data = download_dataset(fetch, dataset, self.job_dir)
            model = self.spec["model"]
            request = {"training": {key: value for key, value in self.spec["training"].items() if key != "dataset"},
                "model": str(staged["model"]), "model_revision": model["revision"], "model_files": model["files"],
                "data": str(data), "dataset_revision": dataset["revision"],
                "dataset_manifest_checksum": dataset["manifest_checksum"], "adapters": str(self.job_dir / "adapters"),
                "seed": self.spec["parameters"]["seed"], "result": str(self.output_path())}
            _private_text(self.job_dir / "training-request.json", json.dumps(request))
            self._argv = [python, "-I", str(Path(__file__).with_name("cuda_training_product_child.py")),
                          str(self.job_dir / "training-request.json")]
            self._manifest["state"] = "running"
            return self
        except DatasetDownloadFailed:
            self._manifest.update(state="failed", error="dataset_download_failed")
            raise
        except (OSError, PlanError) as error:
            self._manifest.update(state=self._request or "failed", error=getattr(error, "code", "runner_io_failed"))
            raise
        finally:
            self._save()

    def _result(self):
        path = self.output_path()
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise PlanError("training_output_invalid")
        result = load_json(path)
        if result.get("error"):
            code = result["error"]
            raise PlanError(code if code in _ERROR_CODES else "cuda_training_failed")
        if result["evidence"]["adapter_reload_exact_greedy_match"] is not True:
            raise PlanError("adapter_reload_output_mismatch")
        artifacts = result["artifacts"]
        if not isinstance(artifacts, list) or not 1 <= len(artifacts) <= 16:
            raise PlanError("training_output_invalid")
        names = set()
        for item in artifacts:
            name = item["path"]
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in names or name in {".", ".."}:
                raise PlanError("training_output_invalid")
            names.add(name)
            path = self.job_dir / "adapters" / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size != item["size_bytes"]:
                raise PlanError("artifact_size_mismatch")
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if "sha256:" + digest.hexdigest() != item["checksum"]:
                raise PlanError("artifact_checksum_mismatch")
        if not {"adapter_config.json", "adapter_model.safetensors"} <= names:
            raise PlanError("training_output_invalid")
        _check_metrics(result["metrics"], self.spec["training"], artifacts)
        self.metrics = result["metrics"]
        self._adapter_artifacts = artifacts
        self._manifest.update(state="succeeded", training=self.metrics, evidence=result["evidence"])

    def wait(self):
        if self._manifest is None:
            raise PlanError("runner_not_started")
        if self._manifest["finished_at"] is not None:
            return self._manifest
        try:
            if self._manifest["state"] == "running":
                if not self._model_unchanged():
                    raise PlanError("staged_model_modified")
                succeeded = self._step(self._argv, "train-")
                if not self._model_unchanged():
                    raise PlanError("staged_model_modified")
                if succeeded:
                    self._result()
                elif self._manifest["state"] == "failed":
                    if self.output_path().is_file():
                        self._result()
                    raise PlanError("cuda_training_failed")
        except (OSError, ValueError, KeyError, TypeError, PlanError) as error:
            self._manifest.update(state=self._request or "failed", error=getattr(error, "code", "training_output_invalid"))
            if isinstance(error, PlanError) and error.code == "process_cleanup_failed":
                self._manifest.update(cleanup_confirmed=False, runtime_retained=True)
        finally:
            self._manifest["finished_at"] = _stamp()
            self._save()
        return self._manifest


def cleanup_cuda_training_run(job_dir):
    job = Path(job_dir)
    if job.is_symlink() or not job.is_dir() or not job.name.startswith(JOB_PREFIX):
        raise PlanError("invalid_job_directory")
    manifest_path = job / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise PlanError("invalid_job_directory")
    manifest = load_json(manifest_path)
    request = manifest.get("request")
    if (not is_cuda_training_request(request) or validate_request(request) != manifest.get("request_digest")
            or manifest.get("finished_at") is None or manifest.get("cleanup_confirmed") is not True
            or manifest.get("schema_version") != CUDA_REQUEST_KINDS[request["schema_version"]][1]):
        raise PlanError("job_not_finished")
    for name in ("runtime", "wheels", "model", "staging", "home", "tmp", "data", "adapters"):
        path = job / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    manifest.update(runtime_retained=False, cleaned_at=_stamp())
    from .cli import write_report
    write_report(manifest, manifest_path, overwrite=True)
