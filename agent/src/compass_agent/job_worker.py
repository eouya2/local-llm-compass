"""Agent-side execution of server-leased inference jobs (CPU, one llama.cpp GPU, or MLX), one at a time.

A server lease is necessary but not sufficient. Before anything is downloaded
or executed the agent checks the job against its OWN packaged runtime profiles
for this machine and the runner's limits; otherwise it reports a `failed`
result with a fixed failure code and never executes. A GPU profile (including
MLX) is also re-checked against the agent's own detection (vendor, execution
context, driver floor; for MLX the macOS version its pinned wheels require)
before any download; a mismatch is ``GPU_UNAVAILABLE``, never a silent CPU run.
The job runs on a worker thread so the session's heartbeats and
this module's lease renewals keep their own cadence. Uploaded progress, logs and
results never contain local paths, the prompt, tokens or raw exception text.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .connection import JOB_ATTEMPTS, ConnectionFailure, transient
from .planning_validation import CONTRACTS, PlanError, load_json
from .mlx_contract import (
    build_mlx_request, check_adapter, check_draft_tokenizer, check_model_files, gguf_repo, is_mlx_request,
    macos_version, model_repo,
)
from .cuda_training_contract import build_cuda_training_request, is_cuda_training_request
from .runner_contract import (
    COMPLETION, GPU_SERVER_ADAPTER, JOB_GPU_REQUEST, JOB_REQUEST, MAX_MODEL_BYTES,
    MAX_DRAFT_TOKENS, MAX_IDLE_SECONDS, MAX_SESSION_SECONDS, MIN_DRAFT_TOKENS, MIN_IDLE_SECONDS, REQUEST_KINDS,
    SERVER, SERVER_ADAPTER, check_gguf_files, check_native_target, is_chat_request, native_platform, validate_request,
)

PROFILES = CONTRACTS / "runtime-profiles.json"
SESSION_ENDING = frozenset({"auth_required", "credential_expired"})
# Renewal/progress replies meaning this runner no longer holds a usable lease.
_LEASE_LOST = frozenset({"conflict", "forbidden", "not_found", "invalid_response"})
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_REVISION = re.compile(r"[a-f0-9]{40}([a-f0-9]{24})?\Z")
_CHECKSUM = re.compile(r"sha256:[a-f0-9]{64}\Z")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_EMPTY_THINK = re.compile(r"\A<think>\s*</think>\s*")
_END_OF_TEXT = re.compile(r"\s*\[end of text\]\s*\Z")
_MODEL_KEYS = frozenset({"model_id", "revision", "source", "checksum", "size_bytes", "format",
                         "license", "gated"})
# An MLX model is a pinned file set: the same keys plus the manifest's ``files``.
_MLX_MODEL_KEYS = _MODEL_KEYS | {"files"}
# Both may also carry the model's own sampling recommendation (chat sessions use it).
_OPTIONAL_MODEL_KEYS = _MLX_MODEL_KEYS | {"generation_defaults"}
_JOB_BACKENDS = {"llama.cpp": frozenset({"cpu", "metal", "cuda", "vulkan"}), "mlx": frozenset({"mlx"}),
                 "pytorch": frozenset({"cuda"})}
MAX_PREVIEW_CHARS = 2000
_PREVIEW_READ_BYTES = 16 * 1024
_MIN_CONTEXT, _MAX_CONTEXT, _CONTEXT_STEP = 256, 32768, 256
_INPUT_KEYS = frozenset({"prompt", "max_tokens", "mode", "idle_timeout_seconds", "adapter_job_id"})
DEFAULT_IDLE_SECONDS = 600
# Chat sessions: chat/next poll period, and how often the lease is renewed while chatting so an
# owner's 대화 종료 (cancel) ends the session within seconds, not one heartbeat interval.
CHAT_POLL_SECONDS = 1.0
CHAT_RENEW_SECONDS = 5.0
# Advisory `Progress:` log lines the owner's screen shows while a job runs: at most one per interval
# while bytes move. They carry phase, stage and byte counts only, never names, paths or content.
PROGRESS_SECONDS = 3.0
# A stopped run whose lease expired (or whose result could not be delivered) is confirmed to the
# server once per session cycle, at most this many times; a 409 (lease not yet expired server-side)
# or a transient failure uses one round, any other rejection ends the attempt.
STOP_CONFIRM_ROUNDS = 10

# Runner/acquisition error code -> fixed server failure code. Unlisted codes are
# reported as RUNNER_START_FAILED, never as raw internal text.
_ERROR_CODES = {
    "model_download_timeout": "ARTIFACT_DOWNLOAD_TIMEOUT",
    "model_download_failed": "ARTIFACT_DOWNLOAD_FAILED",
    "artifact_checksum_mismatch": "ARTIFACT_VERIFICATION_FAILED",
    "artifact_size_mismatch": "ARTIFACT_VERIFICATION_FAILED",
    "artifact_download_size_mismatch": "ARTIFACT_VERIFICATION_FAILED",
    "artifact_installed_size_mismatch": "ARTIFACT_VERIFICATION_FAILED",
    "artifact_changed": "ARTIFACT_VERIFICATION_FAILED",
    "staged_model_modified": "ARTIFACT_VERIFICATION_FAILED",
    "model_cache_io_failed": "ARTIFACT_CACHE_FAILED",
    "artifact_insufficient_storage": "ARTIFACT_INSUFFICIENT_STORAGE",
    "insufficient_workspace": "INSUFFICIENT_WORKSPACE",
    "dataset_download_failed": "DATASET_DOWNLOAD_FAILED",
    # The leased adapter of a chat job: not downloadable over the runner channel, or not the pinned bytes.
    "adapter_download_failed": "ADAPTER_DOWNLOAD_FAILED",
    "adapter_checksum_mismatch": "ADAPTER_VERIFICATION_FAILED",
    "runner_cleanup_failed": "RUNNER_CLEANUP_FAILED",
    "process_cleanup_failed": "RUNNER_CLEANUP_FAILED",
    "runner_staging_cleanup_failed": "RUNNER_CLEANUP_FAILED",
    "unsupported_process_platform": "RUNTIME_PLATFORM_UNSUPPORTED",
    "runner_io_failed": "RUNNER_IO_FAILED",
    # The verified wheels could not be installed into the verified interpreter (offline pip).
    "runtime_install_failed": "RUNTIME_INSTALL_FAILED",
    # The staged draft GGUF's tokenizer metadata differs from the target's (checked before launch).
    "draft_tokenizer_mismatch": "DRAFT_TOKENIZER_MISMATCH",
    "training_timeout": "RUNNER_TIMEOUT",
    "native_dependency_missing": "RUNTIME_NATIVE_DEPENDENCY_MISSING",
    "native_library_collision": "RUNTIME_NATIVE_LIBRARY_COLLISION",
    "unsupported_native_dependency": "RUNTIME_NATIVE_DEPENDENCY_UNSUPPORTED",
    "native_glibc_mismatch": "RUNTIME_GLIBC_UNSUPPORTED",
    "native_cxxabi_mismatch": "RUNTIME_CXXABI_UNSUPPORTED",
    "wheel_platform_mismatch": "RUNTIME_WHEEL_PLATFORM_MISMATCH",
    "wheel_dependency_mismatch": "RUNTIME_WHEEL_CLOSURE_INVALID",
    "wheel_record_mismatch": "ARTIFACT_VERIFICATION_FAILED",
    "invalid_cuda_training_python_projection": "RUNTIME_PROJECTION_INVALID",
    "invalid_cuda_training_wheel_projection": "RUNTIME_PROJECTION_INVALID",
    "invalid_cuda_runtime_projection": "RUNTIME_PROJECTION_INVALID",
    "unsafe_native_library_path": "RUNTIME_LIBRARY_PATH_UNSAFE",
}
# Manifest error of a run whose process ended -> (failure code, execution_validation).
_RUN_ERRORS = {
    "runtime_configuration_mismatch": ("RUNTIME_CONFIGURATION_MISMATCH", "FAILED"),
    # The process ran, but on bytes no longer matching the verified model.
    "staged_model_modified": ("ARTIFACT_VERIFICATION_FAILED", "FAILED"),
    # The GPU never initialized for this run (device missing, backend or driver library failed).
    "gpu_unavailable": ("GPU_UNAVAILABLE", "FAILED"),
    "gpu_offload_incomplete": ("GPU_OFFLOAD_INCOMPLETE", "FAILED"),
    # mlx-lm exited 0 without printing generated text and its token statistics.
    "generation_missing": ("RUNNER_OUTPUT_INVALID", "FAILED"),
    # A chat server that never became ready to answer, or a reply that outran the run timeout.
    "chat_server_not_ready": ("RUNNER_TIMEOUT", "FAILED"),
    "chat_reply_timeout": ("RUNNER_TIMEOUT", "FAILED"),
    "cuda_bf16_unsupported": ("CUDA_BF16_UNSUPPORTED", "FAILED"),
    "cuda_device_unsupported": ("CUDA_DEVICE_UNSUPPORTED", "FAILED"),
    "cuda_out_of_memory": ("CUDA_OUT_OF_MEMORY", "FAILED"),
    "unmeasured_framework_versions": ("RUNTIME_CONFIGURATION_MISMATCH", "FAILED"),
    "dataset_manifest_checksum_mismatch": ("DATASET_VERIFICATION_FAILED", "FAILED"),
    "dataset_manifest_invalid": ("DATASET_VERIFICATION_FAILED", "FAILED"),
    "dataset_file_checksum_mismatch": ("DATASET_VERIFICATION_FAILED", "FAILED"),
    "model_file_checksum_mismatch": ("ARTIFACT_VERIFICATION_FAILED", "FAILED"),
    "base_snapshot_must_be_unquantized": ("MODEL_PRECISION_UNSUPPORTED", "FAILED"),
    "adapter_reload_output_mismatch": ("ADAPTER_RELOAD_FAILED", "FAILED"),
    "non_finite_training_loss": ("TRAINING_NON_FINITE", "FAILED"),
    "training_output_invalid": ("RUNNER_OUTPUT_INVALID", "FAILED"),
    "training_timeout": ("RUNNER_TIMEOUT", "FAILED"),
    "runtime_install_failed": ("RUNTIME_INSTALL_FAILED", "FAILED"),
    "cuda_training_failed": ("CUDA_TRAINING_FAILED", "FAILED"),
    "cuda_device_unavailable": ("GPU_UNAVAILABLE", "FAILED"),
    "unsupported_cuda_capability": ("CUDA_BF16_UNSUPPORTED", "FAILED"),
    "cuda_driver_unavailable": ("CUDA_DRIVER_UNAVAILABLE", "FAILED"),
    "cuda_driver_too_old": ("CUDA_DRIVER_TOO_OLD", "FAILED"),
    "unmeasured_cuda_runtime": ("RUNTIME_CONFIGURATION_MISMATCH", "FAILED"),
    "unsupported_cuda_platform": ("RUNTIME_PLATFORM_UNSUPPORTED", "FAILED"),
    "framework_package_missing": ("RUNTIME_INSTALL_FAILED", "FAILED"),
    "bitsandbytes_cuda130_unavailable": ("CUDA_NF4_UNAVAILABLE", "FAILED"),
    "bitsandbytes_nf4_double_quant_unavailable": ("CUDA_NF4_UNAVAILABLE", "FAILED"),
    "cuda_model_offloaded": ("GPU_OFFLOAD_INCOMPLETE", "FAILED"),
    "training_execution_failed": ("CUDA_TRAINING_FAILED", "FAILED"),
    "non_finite_training_gradient": ("TRAINING_NON_FINITE", "FAILED"),
    "non_finite_validation_loss": ("TRAINING_NON_FINITE", "FAILED"),
}
# Runner end state -> (failure code, execution_validation) when the process ran.
_RUNNER_STATES = {
    "timed_out": ("RUNNER_TIMEOUT", "FAILED"),
    "output_limit": ("OUTPUT_LIMIT", "FAILED"),
    "failed": ("RUNNER_EXIT_FAILED", "FAILED"),
    "stopped": ("RUNNER_STOPPED", "NOT_TESTED"),
    "cancelled": ("RUNNER_STOPPED", "NOT_TESTED"),
}


class JobRefused(Exception):
    """The agent's own checks rejected the lease; ``code`` is the fixed failure code."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def default_threads():
    """llama.cpp CPU threads: the physical cores of the fastest core tier.

    More threads than that is slower, not faster: on an M5 Max (6 + 12 cores) all 18 threads
    generated 4.7x (Qwen3-0.6B) and 1.8x (8B) slower than the 6 top-tier cores, and SMT siblings
    add no arithmetic. macOS names the top tier hw.perflevel0; elsewhere physical cores.
    """
    count = None
    if sys.platform == "darwin":
        try:
            value = subprocess.run(["sysctl", "-n", "hw.perflevel0.physicalcpu"], capture_output=True,
                                   text=True, timeout=5, check=True).stdout.strip()
            count = int(value) if value.isdigit() else None
        except (OSError, subprocess.SubprocessError):
            count = None
    if not count:
        try:
            import psutil
            count = psutil.cpu_count(logical=False)
        except ImportError:
            count = None
    return max(1, min(count or os.cpu_count() or 1, 256))


@dataclass(frozen=True)
class JobSettings:
    """Local execution policy; the server cannot raise these limits."""

    run_timeout_seconds: int = 600
    download_timeout_seconds: float = 600.0
    threads: int = field(default_factory=default_threads)
    seed: int = 1
    log_limit_bytes: int = 1024 * 1024
    # Hard cap of one chat session (the server process), whatever the owner keeps sending.
    chat_session_seconds: int = 4 * 3600

    def __post_init__(self):
        if (type(self.run_timeout_seconds) is not int or not 1 <= self.run_timeout_seconds <= 3600
                or type(self.download_timeout_seconds) not in (int, float)
                or not math.isfinite(self.download_timeout_seconds) or self.download_timeout_seconds <= 0
                or type(self.threads) is not int or not 1 <= self.threads <= 256
                or type(self.seed) is not int or not 0 <= self.seed <= 2 ** 32 - 2
                or type(self.log_limit_bytes) is not int
                or not 1024 <= self.log_limit_bytes <= 64 * 1024 ** 2
                or type(self.chat_session_seconds) is not int
                or not MIN_IDLE_SECONDS <= self.chat_session_seconds <= MAX_SESSION_SECONDS):
            raise ValueError("invalid_job_settings")


def _stamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _now():
    return datetime.now(timezone.utc)


def _canonical(value):
    # Unlike ==, canonical JSON keeps true and 1 (or 1 and 1.0) distinct.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def job_event(job_id, state, *, reason=None, http_status=None, progress=None):
    """Local UI event for one leased job; the server's job status is authoritative."""
    return {
        "schema_version": "agent-job-v1",
        "observed_at": _stamp(),
        "job_id": job_id,
        "state": state,
        "reason": reason,
        "http_status": http_status,
        "progress": progress,
    }


def load_profiles(path=PROFILES):
    """The packaged copy of contracts/runtime-profiles.json (byte-identical, tested)."""
    table = load_json(path)
    if (not isinstance(table, dict) or table.get("schema_version") != "runtime-profiles-v2"
            or not isinstance(table.get("profiles"), list)):
        raise PlanError("invalid_runtime_profiles")
    return table["profiles"]


def platform_profiles(profiles, platform):
    """Every profile for this exact HW-01 os/architecture (CPU and GPU); never a nearest match."""
    if platform is None:
        return []
    key = {"os": platform[0], "architecture": platform[1]}
    return [profile for profile in profiles if profile.get("platform") == key]


def select_profile(profiles, platform):
    """The single CPU profile for this exact os/architecture; no default or fallback profile."""
    matches = [profile for profile in platform_profiles(profiles, platform)
               if profile.get("accelerator") is None]
    return matches[0] if len(matches) == 1 else None


def lease_runtime(profile):
    """The D5 v2 `lease.runtime` object the server must copy from this profile."""
    runtime, artifact = profile["runtime"], profile["artifact"]
    return {"profile_id": profile["id"], "name": runtime["name"], "version": runtime["version"],
            "backend": runtime["backend"], "source": artifact["source"], "checksum": artifact["checksum"],
            "download_bytes": artifact["download_bytes"], "installed_bytes": artifact["installed_bytes"],
            "format": artifact["format"], "entrypoint": profile["entrypoint"],
            "source_revision": runtime["source_revision"], "license": profile["license"]["spdx_id"],
            "accelerator": json.loads(json.dumps(profile["accelerator"])),
            "extra_artifacts": json.loads(json.dumps(profile["extra_artifacts"]))}


def _text(value, limit=4096):
    return isinstance(value, str) and 1 <= len(value) <= limit and bool(value.strip())


def _int(value):
    return type(value) is int


def _https(value, *, citation=False):
    if (not _text(value) or any(ord(char) < 33 or ord(char) == 127 for char in value)
            or (not citation and "#" in value)):
        return False
    try:
        url = urlsplit(value)
        url.port
    except ValueError:
        return False
    return (url.scheme == "https" and bool(url.hostname) and url.username is None
            and url.password is None and (citation or not url.query))


def _leased_model_ok(model, mlx, cuda_training=False):
    """Shape of a leased GGUF model, or of an MLX model with its pinned ``files`` (checked separately).

    Curated and server-discovered models pass the same checks: nothing here consults a model
    table. A single GGUF uses its revision-pinned ``resolve`` URL; a split model uses
    a pinned tree URL and a complete checksum-bound manifest.
    """
    keys = _MLX_MODEL_KEYS if mlx or cuda_training else _MODEL_KEYS
    return (isinstance(model, dict) and keys <= model.keys() <= _OPTIONAL_MODEL_KEYS
            and _generation_defaults_ok(model.get("generation_defaults"))
            and model["format"] == ("safetensors-snapshot" if cuda_training else "mlx" if mlx else "gguf")
            and model["gated"] is False
            and isinstance(model["model_id"], str) and bool(_ID.fullmatch(model["model_id"]))
            and isinstance(model["revision"], str) and bool(_REVISION.fullmatch(model["revision"]))
            and isinstance(model["checksum"], str) and bool(_CHECKSUM.fullmatch(model["checksum"]))
            and _https(model["source"]) and _text(model["license"])
            and _int(model["size_bytes"]) and model["size_bytes"] > 0
            and (mlx or cuda_training or (model.get("files") is not None and _gguf_files_ok(model))
                 or gguf_repo(model["source"], model["revision"]) is not None))


def _generation_defaults_ok(value):
    """The leased sampling recommendation: bounded numbers, an https source, nothing else."""
    if value is None:
        return True
    if not isinstance(value, dict) or set(value) - {"temperature", "top_p", "top_k", "min_p",
                                                   "repetition_penalty", "presence_penalty",
                                                   "max_new_tokens_hint", "source"}:
        return False
    bounds = {"temperature": (0.0, float("inf")), "top_p": (1e-9, 1.0), "top_k": (0, float("inf")),
              "min_p": (0.0, 1.0), "repetition_penalty": (1e-9, float("inf")),
              "presence_penalty": (-2.0, 2.0), "max_new_tokens_hint": (1, 32768)}
    for key, (low, high) in bounds.items():
        if key not in value:
            continue
        item = value[key]
        integer = key in ("top_k", "max_new_tokens_hint")
        if ((integer and type(item) is not int) or not isinstance(item, (int, float))
                or isinstance(item, bool) or not math.isfinite(item) or not low <= item <= high):
            return False
    return "temperature" in value and "top_p" in value and _https(value.get("source", ""), citation=True)


def _mlx_files_ok(model):
    """The leased file list is exactly the manifest behind the model's catalog checksum (curated or discovered)."""
    repo = model_repo(model["source"], model["revision"])
    try:
        if repo is None:
            raise PlanError("invalid_model_source")
        check_model_files(repo, model["revision"], model["files"], model["size_bytes"], model["checksum"])
    except PlanError:
        return False
    return True


def _gguf_files_ok(model):
    try:
        check_gguf_files({"source": model["source"], "version": model["revision"],
                          "installed_bytes": model["size_bytes"], "checksum": model["checksum"]}, model["files"])
    except (PlanError, KeyError, TypeError):
        return False
    return True


def _check_speculative(speculative, model, mlx):
    """Refuse a lease's ``speculative`` block unless it is a usable pinned draft of the target's format.

    Shape: ``{"draft_model": <lease model of the same format>, "num_draft_tokens": 1..8}``;
    absent/null = none. MLX drafts must ship the target's tokenizer files (checked here); a
    GGUF draft's embedded tokenizer is compared with the target's once both are verified,
    before llama-server starts (``DRAFT_TOKENIZER_MISMATCH``). The pairing is the server's choice.
    """
    if (not isinstance(speculative, dict) or speculative.keys() != {"draft_model", "num_draft_tokens"}
            or not _int(speculative["num_draft_tokens"])
            or not MIN_DRAFT_TOKENS <= speculative["num_draft_tokens"] <= MAX_DRAFT_TOKENS):
        raise JobRefused("SPECULATIVE_CONFIG_INVALID")
    draft = speculative["draft_model"]
    if (not _leased_model_ok(draft, mlx) or draft["size_bytes"] > MAX_MODEL_BYTES
            or (mlx and not _mlx_files_ok(draft))):
        raise JobRefused("DRAFT_MODEL_NOT_ALLOWED")
    if mlx:
        try:
            check_draft_tokenizer(model["files"], draft["files"])
        except PlanError:
            raise JobRefused("DRAFT_TOKENIZER_MISMATCH") from None


def _training_settings(configuration, dataset, manifest):
    """The consented training settings and dataset byte pins; no estimates become execution grants."""
    settings = configuration.get("training")
    if configuration.get("workload") not in ("lora", "qlora"):
        if settings is not None or manifest is not None:
            raise JobRefused("JOB_INPUT_INVALID")
        return None
    if (not isinstance(settings, dict) or configuration.get("backend") not in {"mlx", "pytorch"}
            or not isinstance(dataset, dict) or not isinstance(manifest, dict)):
        raise JobRefused("JOB_WORKLOAD_UNSUPPORTED")
    plan = {"workload": configuration["workload"], "lora_rank": settings.get("lora_rank"),
            "num_layers": settings.get("num_layers"), "batch_size": configuration.get("batch_size"),
            "iters": settings.get("iters"), "max_seq_length": settings.get("max_seq_length")}
    revision = dataset.get("revision")
    if (not isinstance(revision, str) or not _REVISION.fullmatch(revision)
            or settings.get("dataset_revision") != revision
            or configuration.get("context_length") != plan["max_seq_length"]):
        raise JobRefused("JOB_INPUT_INVALID")
    plan["dataset"] = {key: dataset.get(key) for key in ("dataset_id", "revision", "license", "checksum")}
    plan["dataset"].update(manifest)
    return plan


def authorize(lease, profiles, platform, settings):
    """Return (runner request, digest) or raise JobRefused; nothing is fetched or run here.

    ``profiles`` is the packaged table; the lease must name one of this exact
    platform's profiles and copy it exactly (GPU re-checks happen in JobWorker).
    An optional ``lease["speculative"]`` adds a pinned draft model (MLX: mlx-lm; llama.cpp: llama-server).
    """
    job = lease["job"]
    configuration = job["configuration"]
    training = _training_settings(configuration, job.get("dataset"), lease.get("dataset_manifest"))
    if configuration.get("workload") != "inference" and training is None:
        raise JobRefused("JOB_WORKLOAD_UNSUPPORTED")
    backends = _JOB_BACKENDS.get(configuration.get("backend"))
    if backends is None:
        raise JobRefused("JOB_BACKEND_UNSUPPORTED")
    candidates = platform_profiles(profiles, platform)
    if not candidates:
        raise JobRefused("RUNTIME_PLATFORM_UNSUPPORTED")
    named = lease["runtime"].get("profile_id") if isinstance(lease["runtime"], dict) else None
    profile = next((item for item in candidates if item["id"] == named), None)
    if profile is None or _canonical(lease["runtime"]) != _canonical(lease_runtime(profile)):
        raise JobRefused("RUNTIME_PROFILE_MISMATCH")
    if profile["runtime"]["backend"] not in backends:
        raise JobRefused("JOB_BACKEND_UNSUPPORTED")
    mlx = profile["runtime"]["backend"] == "mlx"
    cuda_training = profile["runtime"]["name"] == "pytorch"
    if cuda_training and training is None:
        raise JobRefused("JOB_WORKLOAD_UNSUPPORTED")
    if profile["runtime"]["name"] != {"mlx": "mlx-lm", "pytorch": "pytorch"}.get(
            configuration.get("backend"), "llama.cpp"):
        raise JobRefused("JOB_BACKEND_UNSUPPORTED")
    model = lease["model"]
    if (not _leased_model_ok(model, mlx, cuda_training) or configuration.get("model_id") != model["model_id"]
            or configuration.get("model_revision") != model["revision"]):
        raise JobRefused("MODEL_NOT_ALLOWED")
    if model["size_bytes"] > MAX_MODEL_BYTES:
        raise JobRefused("MODEL_TOO_LARGE")
    if (mlx or cuda_training) and not _mlx_files_ok(model):
        raise JobRefused("MODEL_NOT_ALLOWED")
    speculative = lease.get("speculative")
    if speculative is not None and training is not None:
        raise JobRefused("JOB_INPUT_INVALID")
    if speculative is not None:
        _check_speculative(speculative, model, mlx)
    supplied = job["input"]
    if training is not None:
        # A training job has no prompt (input is null) and never a draft or a session.
        if speculative is not None or supplied is not None or not (mlx or cuda_training) or job["dataset"] is None:
            raise JobRefused("JOB_INPUT_INVALID")
        mode, idle, named, supplied = "single", None, None, {"prompt": None, "max_tokens": None}
    else:
        if (job["dataset"] is not None or not isinstance(supplied, dict)
                or not {"prompt", "max_tokens"} <= supplied.keys() or supplied.keys() - _INPUT_KEYS
                or not isinstance(supplied["prompt"], str) or not 1 <= len(supplied["prompt"]) <= 4096
                or "\x00" in supplied["prompt"]
                or not _int(supplied["max_tokens"]) or not 1 <= supplied["max_tokens"] <= 1024
                or supplied.get("mode", "single") not in ("single", "chat")
                or ("adapter_job_id" in supplied and not (isinstance(supplied["adapter_job_id"], str)
                                                          and _ID.fullmatch(supplied["adapter_job_id"])))):
            raise JobRefused("JOB_INPUT_INVALID")
        idle = supplied.get("idle_timeout_seconds", DEFAULT_IDLE_SECONDS)
        if not _int(idle) or not MIN_IDLE_SECONDS <= idle <= MAX_IDLE_SECONDS:
            raise JobRefused("JOB_INPUT_INVALID")
        mode, named = supplied.get("mode", "single"), supplied.get("adapter_job_id")
        supplied = {"prompt": supplied["prompt"], "max_tokens": supplied["max_tokens"]}
    adapter = lease.get("adapter")
    if adapter is not None or named is not None:
        # Only an MLX chat session loads an adapter, and only the one its input names.
        if not mlx or mode != "chat":
            raise JobRefused("ADAPTER_NOT_ALLOWED")
        try:
            check_adapter(adapter)
        except PlanError:
            raise JobRefused("ADAPTER_GRANT_INVALID") from None
        if adapter["job_id"] != named:
            raise JobRefused("ADAPTER_GRANT_INVALID")
    # C3: a chat job's prompt is message #1 (answered through chat/next) and max_tokens the per-reply cap.
    session = None if mode == "single" else {
        "mode": "chat", "idle_timeout_seconds": idle, "max_session_seconds": settings.chat_session_seconds}
    context = configuration.get("context_length")
    if (not _int(context) or not _MIN_CONTEXT <= context <= _MAX_CONTEXT or context % _CONTEXT_STEP
            or (training is None and supplied["max_tokens"] >= context)):
        raise JobRefused("JOB_CONTEXT_UNSUPPORTED")
    try:
        if cuda_training:
            spec = build_cuda_training_request(lease["runtime"], model, training, context, platform, settings,
                                               configuration.get("quantization"))
        elif mlx:
            spec = build_mlx_request(lease["runtime"], model, supplied, context, platform, settings,
                                     speculative=speculative, session=session, training=training,
                                     adapter=adapter)
        else:
            spec = build_request(lease["runtime"], model, supplied, context, platform, settings,
                                 speculative=speculative, session=session)
        digest = validate_request(spec)
    except PlanError:
        raise JobRefused("JOB_REQUEST_INVALID") from None
    try:
        check_native_target(spec)
    except PlanError:
        raise JobRefused("RUNTIME_PLATFORM_UNSUPPORTED") from None
    return spec, digest


# Licence text recorded for each extra-archive role (the archives carry none of their own).
_EXTRA_LICENSES = {"cuda_runtime": "LicenseRef-NVIDIA-CUDA-Toolkit-EULA (redistributable runtime libraries)"}


def _model_artifact(model, artifact_id, common):
    size = model["size_bytes"]
    return {"id": artifact_id, "kind": "model", "role": "model", "name": model["model_id"],
            "version": model["revision"], "format": "file", "source": model["source"],
            "checksum": model["checksum"], "download_bytes": size, "installed_bytes": size,
            "license": model["license"], **common}


def build_request(runtime, model, supplied, context, platform, settings, speculative=None, session=None):
    """Map a checked lease onto the runner's `agent-job-cpu-run-v1` / `agent-job-gpu-run-v1` request.

    Every leased GGUF run uses the profile entrypoint's llama-server sibling.
    This renders the complete conversation together, including templates that
    reject a system-only prefix. ``speculative`` adds a draft; ``session`` keeps
    the server alive for the conversation (chat_session).
    """
    common = {"gated": False, "access_conditions": None, "os": platform[0],
              "architecture": platform[1], "requires": []}
    size = model["size_bytes"]
    accelerator = runtime["accelerator"]
    kind = JOB_REQUEST if accelerator is None else JOB_GPU_REQUEST
    directory, _, program = runtime["entrypoint"].rpartition("/")
    if program != COMPLETION:
        raise PlanError("invalid_runner_entrypoint")
    adapter = SERVER_ADAPTER if accelerator is None else GPU_SERVER_ADAPTER
    entrypoint = (directory + "/" if directory else "") + SERVER
    request = {
        "schema_version": kind, "scope": REQUEST_KINDS[kind][0],
        "adapter": adapter,
        "runtime_artifact": {
            "id": "runtime", "kind": "package", "role": "runtime", "name": runtime["name"],
            "version": runtime["version"], "format": "archive", "source": runtime["source"],
            "checksum": runtime["checksum"], "download_bytes": runtime["download_bytes"],
            "installed_bytes": runtime["installed_bytes"], "license": runtime["license"], **common},
        "model_artifact": _model_artifact(model, "model", common),
        "runtime_environment": {"kind": "prebuilt_archive", "prebuilt": True,
                                "entrypoint": entrypoint, "system_requirements": []},
        "model_layout": {"kind": "single_file", "complete": True, "weight_map": None,
                         "files": [{"path": "model.gguf", "role": "weights",
                                    "checksum": model["checksum"], "size_bytes": size}]},
        "build": {"source_revision": runtime["source_revision"], "options": None,
                  "provenance_url": runtime["source"]},
        "parameters": {"prompt": supplied["prompt"], "max_tokens": supplied["max_tokens"],
                       "context_tokens": context, "threads": settings.threads, "seed": settings.seed,
                       "timeout_seconds": settings.run_timeout_seconds,
                       "log_limit_bytes": settings.log_limit_bytes},
    }
    if model.get("files") is not None:
        request["model_files"] = json.loads(json.dumps(model["files"]))
        request["model_layout"]["files"] = [
            {**{key: item[key] for key in ("path", "checksum", "size_bytes")}, "role": "weights"}
            for item in model["files"]]
    if accelerator is not None:
        request["accelerator"] = accelerator
        request["runtime_extras"] = [{
            "id": f"runtime-extra-{index}", "kind": "package", "role": "dependency",
            "name": extra["role"].replace("_", "-"),
            "version": runtime["version"], "format": "archive", "source": extra["source"],
            "checksum": extra["checksum"], "download_bytes": extra["download_bytes"],
            "installed_bytes": extra["installed_bytes"],
            "license": _EXTRA_LICENSES.get(extra["role"], "UNSPECIFIED"), **common}
            for index, extra in enumerate(runtime["extra_artifacts"])]
    if speculative is not None:
        request["speculative"] = {"draft": _model_artifact(speculative["draft_model"], "draft-model", common),
                                  "num_draft_tokens": speculative["num_draft_tokens"]}
        if speculative["draft_model"].get("files") is not None:
            request["speculative"]["draft_files"] = json.loads(json.dumps(speculative["draft_model"]["files"]))
    if session is not None:
        request["session"] = dict(session)
        if model.get("generation_defaults") is not None:
            request["generation_defaults"] = json.loads(json.dumps(model["generation_defaults"]))
    return request


def _same_device(first, second):
    return os.stat(first).st_dev == os.stat(second).st_dev


class LocalExecutor:
    """Pinned HTTPS + SHA-256 cache acquisition and the llama.cpp / mlx-lm runners under one private workspace.

    ``<workspace>/cache`` holds verified runtime archives (including GPU extra
    archives and MLX wheels) and model files across jobs; ``<workspace>/jobs``
    holds one private ``cpu-run-*`` / ``gpu-run-*`` / ``mlx-run-*`` directory per
    job. On one filesystem a job hard-links the cached model files (cache
    publication already requires hard links), so a model needs disk space once.
    """

    def __init__(self, workspace, settings):
        self.workspace = Path(workspace)
        self.cache = self.workspace / "cache"
        self.jobs = self.workspace / "jobs"
        self.settings = settings

    def cache_scope(self):
        from .cache_manager import cache_in_use

        return cache_in_use(self.cache)

    def acquire_runtime(self, spec, digest, cancel_event):
        from .model_cache import acquire_runtime

        return acquire_runtime(spec, self.cache, approved_digest=digest, cancel_event=cancel_event,
                               timeout_seconds=self.settings.download_timeout_seconds)["runtime_path"]

    def acquire_runtime_extras(self, spec, digest, cancel_event):
        from .model_cache import acquire_runtime

        return [acquire_runtime(spec, self.cache, approved_digest=digest, cancel_event=cancel_event,
                                timeout_seconds=self.settings.download_timeout_seconds,
                                extra_index=index)["runtime_path"]
                for index in range(len(spec.get("runtime_extras", ())))]

    def _check_job_copy_space(self, size):
        from .model_cache import required_free_bytes

        # jobs/ on another filesystem than cache/ means the job must copy the model:
        # refuse before downloading when that volume cannot hold the copy.
        self.jobs.mkdir(mode=0o700, exist_ok=True)
        cache = self.cache if self.cache.exists() else self.workspace
        if (not _same_device(cache, self.jobs)
                and shutil.disk_usage(self.jobs).free < required_free_bytes(size)):
            raise PlanError("insufficient_workspace")

    def acquire_model(self, spec, digest, cancel_event, draft=False):
        from .model_cache import acquire_model

        artifact = spec["speculative"]["draft"] if draft else spec["model_artifact"]
        self._check_job_copy_space(artifact["download_bytes"])
        return acquire_model(spec, self.cache, approved_digest=digest, cancel_event=cancel_event,
                             timeout_seconds=self.settings.download_timeout_seconds, draft=draft)["model_path"]

    def acquire_model_files(self, spec, digest, cancel_event, draft=False):
        from .model_cache import acquire_model_files

        model = spec["speculative"]["draft"] if draft else spec["model"]
        self._check_job_copy_space(model["size_bytes"])
        return acquire_model_files(spec, self.cache, approved_digest=digest, cancel_event=cancel_event,
                                   timeout_seconds=self.settings.download_timeout_seconds,
                                   draft=draft)["model_paths"]

    def runner(self, spec, runtime_path, model_path, digest, extra_paths=(), draft_path=None):
        from .runner import LlamaRunner

        self.jobs.mkdir(mode=0o700, exist_ok=True)
        return LlamaRunner(spec, runtime_path, model_path, self.jobs, approved_digest=digest,
                           extra_paths=extra_paths, draft_path=draft_path)

    def mlx_runner(self, spec, runtime_path, wheel_paths, model_paths, digest, draft_paths=()):
        from .mlx_runner import MlxRunner

        self.jobs.mkdir(mode=0o700, exist_ok=True)
        return MlxRunner(spec, runtime_path, wheel_paths, model_paths, self.jobs, approved_digest=digest,
                         draft_paths=draft_paths)

    def chat_server(self, spec, digest, runtime_path, extra_paths, model, draft, adapter_fetch=None):
        """A chat session's server: ``model``/``draft`` are a GGUF path or MLX file paths (draft None = none);
        ``adapter_fetch`` downloads the leased adapter files of an MLX request that has ``lora_adapter``."""
        from .chat_session import LlamaChatServer, MlxChatServer

        self.jobs.mkdir(mode=0o700, exist_ok=True)
        if is_mlx_request(spec):
            return MlxChatServer(spec, runtime_path, extra_paths, model, self.jobs, approved_digest=digest,
                                 draft_paths=draft or (), adapter_fetch=adapter_fetch)
        return LlamaChatServer(spec, runtime_path, model, self.jobs, approved_digest=digest,
                               extra_paths=extra_paths, draft_path=draft)

    def cleanup(self, runner):
        from .mlx_runner import JOB_PREFIX, cleanup_mlx_run
        from .cuda_training import JOB_PREFIX as CUDA_PREFIX, cleanup_cuda_training_run
        from .runner import cleanup_run

        if runner.job_dir.name.startswith(CUDA_PREFIX):
            cleanup_cuda_training_run(runner.job_dir)
            return
        (cleanup_mlx_run if runner.job_dir.name.startswith(JOB_PREFIX) else cleanup_run)(runner.job_dir)

    def private_paths(self):
        paths = {str(self.workspace), os.path.abspath(self.workspace), os.path.expanduser("~")}
        try:
            paths.add(str(self.workspace.resolve()))
        except OSError:
            pass
        return paths


def _output(path, secrets):
    """(sha256 checksum, size, preview text or None, truncated) of a bounded stdout log."""
    digest, size, head = hashlib.sha256(), 0, bytearray()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            if len(head) < _PREVIEW_READ_BYTES:
                head.extend(chunk[:_PREVIEW_READ_BYTES - len(head)])
    text = head.decode("utf-8", errors="replace")
    # Redact before truncating so a cut can never leave part of a local path.
    for secret in sorted((item for item in secrets if item and item != os.sep), key=len, reverse=True):
        text = text.replace(secret, "[local path]")
    text = _CONTROL.sub("", text).strip()
    # Chat mode markers, not answer text: the empty reasoning block a "/no_think" turn opens
    # with, and llama-completion's end-of-generation marker.
    text = _END_OF_TEXT.sub("", _EMPTY_THINK.sub("", text)).strip()
    truncated = size > len(head) or len(text) > MAX_PREVIEW_CHARS
    text = text[:MAX_PREVIEW_CHARS]
    return "sha256:" + digest.hexdigest(), size, (text if text.strip() else None), truncated


def _stage_bytes(spec, mlx):
    """{stage: pinned bytes} of a validated request for progress lines; a stage it cannot size is left out."""
    def files(items):
        return sum(item["size_bytes"] for item in items)

    sizes = {}
    try:
        sizes["runtime"] = sum(item["download_bytes"] for item in (spec["runtime_artifact"],
                                                                   *spec.get("runtime_extras", ())))
        sizes["model"] = (spec["model"]["size_bytes"] if mlx else files(spec["model_files"])
                          if spec.get("model_files") else spec["model_artifact"]["download_bytes"])
        draft = spec.get("speculative")
        if draft:
            sizes["draft"] = (draft["draft"]["size_bytes"] if mlx else files(draft["draft_files"])
                              if draft.get("draft_files") else draft["draft"]["download_bytes"])
    except (KeyError, TypeError):
        pass
    return sizes


class _Run:
    """State of one leased job, shared by the job thread and its renewal thread."""

    def __init__(self, lease):
        self.lease = lease
        self.job_id = lease["job"]["job_id"]
        self.lease_id = lease["lease_id"]
        self.expires_at = lease["expires_at"]
        self.grant = _canonical({"runtime": lease["runtime"], "model": lease["model"],
                                 "speculative": lease.get("speculative"), "adapter": lease.get("adapter")})
        self.sequence = 0
        self.log_sequence = 0
        self.lock = threading.Lock()
        self.renew_lock = threading.Lock()
        self.abort = threading.Event()
        self.done = threading.Event()
        self.wake = threading.Event()
        self.reasons = set()
        self.runner = None
        self.duration = None
        # True once no process of this run can still be alive: never launched, or reaped by wait().
        self.cleaned = False
        # (artifact metadata, local file path) of adapter files to upload before the result.
        self.uploads = []
        # Set when a progress line could not be uploaded: the job itself carries on without them.
        self.quiet = False

    def next_sequence(self):
        self.sequence += 1
        return self.sequence

    def lost(self):
        with self.lock:
            return bool(self.reasons & {"session", "lease_lost"})


class JobWorker:
    """Supervise at most one leased job on a background thread.

    ``failure`` holds a session-ending ConnectionFailure (401/expired credential)
    seen by the job; the worker then sets the session ``stop`` event. A lost
    lease or session stops the runner and reports nothing; a local shutdown
    stops it and reports `failed`/RUNNER_STOPPED at most once, never success.
    ``accelerator_check(accelerator, platform) -> bool`` re-checks a GPU
    profile against this machine before anything is downloaded;
    ``os_version() -> (major, minor) | None`` is this machine's macOS version,
    compared with the floor an MLX request's pinned wheels declare.
    """

    def __init__(self, client, executor, settings, *, emit, stop, renew_interval,
                 profiles=None, platform=None, accelerator_check=None, os_version=macos_version, state_path=None):
        if (isinstance(renew_interval, bool) or not isinstance(renew_interval, (int, float))
                or not math.isfinite(renew_interval) or renew_interval <= 0):
            raise ValueError("invalid_renew_interval")
        self._client = client
        self._executor = executor
        self._settings = settings
        self._emit = emit
        self._stop = stop
        self._renew_interval = float(renew_interval)
        if platform is None:
            try:
                platform = native_platform()
            except PlanError:
                platform = None
        self._platform = platform
        self._profiles = platform_profiles(load_profiles() if profiles is None else profiles, platform)
        if accelerator_check is None:
            from .accelerator_check import accelerator_available as accelerator_check
        self._accelerator_check = accelerator_check
        self._os_version = os_version
        self._lock = threading.Lock()
        self._thread = None
        self._run = None
        self._closing = False
        self.failure = None
        # job_id -> {"lease_id", "not_before", "rounds"}: stops the server has not recorded yet. With a
        # state_path they survive an agent restart, so the next session still confirms them.
        self._state_path = None if state_path is None else Path(state_path)
        self._pending_stops = self._load_pending_stops()
        self._confirm_lock = threading.Lock()
        self._unconfirmed_cache_scopes = []

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, lease):
        with self._lock:
            if self.busy or self._closing:
                raise RuntimeError("job_worker_busy")
            self._run = _Run(lease)
            self._thread = threading.Thread(target=self._execute, args=(self._run,),
                                            name="compass-job", daemon=True)
            self._thread.start()

    def shutdown(self):
        """Stop any running job process group and wait until it is reaped and reported."""
        with self._lock:
            self._closing = True
            run, thread = self._run, self._thread
        if run is not None and thread is not None and thread.is_alive():
            self._abort(run, "local")
        if thread is not None:
            thread.join()

    def _attempts(self):
        # While the session is closing, do not hold shutdown for transport retries.
        return 1 if self._closing else JOB_ATTEMPTS

    def _abort(self, run, reason):
        with run.lock:
            run.reasons.add(reason)
            run.abort.set()
            runner = run.runner
        run.wake.set()
        if runner is not None:
            if reason == "cancelled":
                runner.cancel()
            else:
                runner.stop()

    def _session_lost(self, run, failure):
        with self._lock:
            if self.failure is None:
                self.failure = failure
        self._abort(run, "session")
        self._stop.set()

    def _lost(self, run):
        """Nothing is reported on a lost lease or session; a reaped run's stop is still confirmed later."""
        with run.lock:
            session = "session" in run.reasons
        self._emit(job_event(run.job_id, "session_lost" if session else "lease_lost"))
        if not session:
            self._queue_stop(run)

    def _queue_stop(self, run):
        """Record that this run is stopped though the server may hold no stop for it, then confirm it.

        Only a run with no live process qualifies; a rejected credential cannot confirm anything.
        """
        if not run.cleaned:
            self._emit(job_event(run.job_id, "stop_unconfirmed", reason="cleanup_unconfirmed"))
            return
        with self._lock:
            self._pending_stops[run.job_id] = {"lease_id": run.lease_id, "not_before": run.expires_at,
                                               "rounds": STOP_CONFIRM_ROUNDS}
            self._save_pending_stops()
        self._emit(job_event(run.job_id, "stop_pending"))
        self.confirm_stops()

    def confirm_stops(self):
        """One confirmation round for every pending stop whose lease has expired by the local clock.

        Called by the job thread when a run is lost and by the session after each accepted heartbeat.
        """
        with self._confirm_lock:
            with self._lock:
                pending = list(self._pending_stops.items())
            for job_id, entry in pending:
                if _now() < entry["not_before"]:
                    continue
                try:
                    self._client.confirm_stop(job_id, entry["lease_id"], attempts=self._attempts())
                except ConnectionFailure as exc:
                    with self._lock:
                        entry["rounds"] -= 1
                        self._save_pending_stops()
                    ending = exc.code in SESSION_ENDING
                    if ending or (exc.code != "conflict" and not transient(exc)) or entry["rounds"] <= 0:
                        with self._lock:
                            self._pending_stops.pop(job_id, None)
                            self._save_pending_stops()
                        self._emit(job_event(job_id, "stop_unconfirmed", reason=exc.code, http_status=exc.http_status))
                    if ending:
                        # The credential is rejected: the owner must reconnect; the session ends.
                        with self._lock:
                            if self.failure is None:
                                self.failure = exc
                            self._pending_stops.clear()
                            self._save_pending_stops()
                        self._stop.set()
                        return
                    continue
                with self._lock:
                    self._pending_stops.pop(job_id, None)
                    self._save_pending_stops()
                self._emit(job_event(job_id, "stop_confirmed"))

    def _load_pending_stops(self):
        """Pending stops a previous agent process could not confirm; malformed entries are dropped."""
        path = self._state_path
        if path is None or path.is_symlink() or not path.is_file():
            return {}
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        pending = {}
        for job_id, entry in (stored.items() if isinstance(stored, dict) else ()):
            try:
                not_before = datetime.fromisoformat(entry["not_before"])
                if (_ID.fullmatch(job_id) and _ID.fullmatch(entry["lease_id"]) and not_before.tzinfo is not None
                        and type(entry["rounds"]) is int and 0 < entry["rounds"] <= STOP_CONFIRM_ROUNDS):
                    pending[job_id] = {"lease_id": entry["lease_id"], "not_before": not_before,
                                       "rounds": entry["rounds"]}
            except (KeyError, TypeError, ValueError):
                continue
        return pending

    def _save_pending_stops(self):
        """Write the pending stops atomically (owner-only); called with self._lock held.

        A failed write keeps them in memory: the old behaviour, confirmed only by this process.
        """
        path = self._state_path
        if path is None:
            return
        try:
            if not self._pending_stops:
                path.unlink(missing_ok=True)
                return
            data = json.dumps({job_id: {"lease_id": entry["lease_id"], "not_before": entry["not_before"].isoformat(),
                                        "rounds": entry["rounds"]} for job_id, entry in self._pending_stops.items()})
            temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError:
            pass

    def _renew(self, run):
        with run.renew_lock:
            if run.lost():
                return
            if _now() >= run.expires_at:
                self._abort(run, "lease_lost")
                return
            try:
                lease = self._client.renew_lease(run.job_id, run.lease_id, attempts=1)
            except ConnectionFailure as exc:
                if exc.code in SESSION_ENDING:
                    self._session_lost(run, exc)
                elif exc.code in _LEASE_LOST or _now() >= run.expires_at:
                    self._abort(run, "lease_lost")
                # Other transport failures are retried until the lease expires.
                return
            if (_canonical({"runtime": lease["runtime"], "model": lease["model"],
                            "speculative": lease.get("speculative"), "adapter": lease.get("adapter")}) != run.grant
                    or lease["job"]["status"] not in ("queued", "running")):
                self._abort(run, "lease_lost")
                return
            run.expires_at = lease["expires_at"]
            if lease["job"]["cancel_requested"]:
                self._abort(run, "cancelled")

    def _keep(self, run):
        """Renew well before expiry, at most every renew_interval, until the job is reported."""
        while not run.done.is_set():
            remaining = (run.expires_at - _now()).total_seconds()
            run.wake.wait(max(0.05, min(self._renew_interval, remaining / 2)))
            run.wake.clear()
            if run.done.is_set():
                return
            self._renew(run)
            if run.lost():
                return

    def _progress(self, run, progress, message):
        if run.lost():
            return False
        try:
            job = self._client.job_event(run.job_id, run.lease_id, run.next_sequence(), progress,
                                         message, attempts=self._attempts())
        except ConnectionFailure as exc:
            if exc.code in SESSION_ENDING:
                self._session_lost(run, exc)
            elif exc.code == "conflict":
                # A cancelled job or a lost lease both refuse progress: ask the lease which.
                self._renew(run)
            return False
        if job["cancel_requested"]:
            self._abort(run, "cancelled")
        self._emit(job_event(run.job_id, "running", progress=progress))
        return True

    def _entry(self, run, level, message):
        run.log_sequence += 1
        return {"log_id": "log_" + uuid.uuid4().hex, "sequence": run.log_sequence,
                "recorded_at": _stamp(), "level": level, "message": message[:4096]}

    def _note(self, run, **fields):
        """Upload one advisory `Progress: key=value …` log line; a failure only silences later ones."""
        if run.quiet or run.lost():
            return
        message = "Progress: " + " ".join(f"{key}={value}" for key, value in fields.items())
        try:
            self._client.upload_logs(run.job_id, run.lease_id, [self._entry(run, "info", message)], attempts=1)
        except ConnectionFailure:
            run.quiet = True

    def _transfers(self, run, stage, total):
        """A model_cache observer summing one stage's files into throttled progress lines."""
        state = {"finished": 0, "at": None}

        def observe(phase, done, size):
            current = state["finished"] + done
            if done == size:
                state["finished"] = current
            now = time.monotonic()
            if state["at"] is None or now - state["at"] >= PROGRESS_SECONDS:
                state["at"] = now
                self._note(run, phase=phase, stage=stage, done_bytes=current,
                           **({} if total is None else {"total_bytes": total}))
        return observe

    def _upload_artifacts(self, run, attempts):
        """Stream each adapter file under the live lease; None when all are stored, else the failure."""
        self._progress(run, 90, "Uploading adapter files to the server")
        self._note(run, phase="upload", stage="adapter")
        for artifact, name, path in run.uploads:
            try:
                self._client.upload_artifact(run.job_id, run.lease_id, artifact["artifact_id"], name, path,
                                             artifact["checksum"], artifact["size_bytes"], attempts=attempts)
            except ConnectionFailure as exc:
                return exc
        return None

    def _finish(self, run, status, validation, code, entries, artifacts=(), training_metrics=None):
        if run.lost():
            self._lost(run)
            return
        if status == "succeeded" and "local" in run.reasons:
            status, validation, code, artifacts = "failed", "NOT_TESTED", "RUNNER_STOPPED", ()
            training_metrics = None
        attempts = self._attempts()
        if status == "succeeded" and run.uploads:
            failure = self._upload_artifacts(run, attempts)
            if failure is not None:
                if failure.code in SESSION_ENDING:
                    self._session_lost(run, failure)
                    self._emit(job_event(run.job_id, "session_lost", reason=failure.code))
                    return
                # The server accepts only uploaded adapters: report the run as failed, not as a success.
                self._emit(job_event(run.job_id, "artifact_upload_failed", reason=failure.code,
                                     http_status=failure.http_status))
                status, validation, code, artifacts = "failed", "NOT_TESTED", "ARTIFACT_UPLOAD_FAILED", ()
                training_metrics = None
                entries = list(entries) + [self._entry(run, "error", "Adapter upload failed: " + failure.code)]
        if entries:
            try:
                self._client.upload_logs(run.job_id, run.lease_id, entries, attempts=attempts)
            except ConnectionFailure as exc:
                if exc.code in SESSION_ENDING:
                    self._session_lost(run, exc)
                    self._emit(job_event(run.job_id, "session_lost", reason=exc.code))
                    return
                self._emit(job_event(run.job_id, "logs_unreported", reason=exc.code,
                                     http_status=exc.http_status))
        try:
            extra = {} if training_metrics is None else {"training_metrics": training_metrics}
            self._client.submit_result(run.job_id, run.lease_id, run.next_sequence(), status, validation,
                                       code, list(artifacts), attempts=attempts, **extra)
        except ConnectionFailure as exc:
            if exc.code in SESSION_ENDING:
                self._session_lost(run, exc)
            self._emit(job_event(run.job_id, "result_unreported", reason=exc.code,
                                 http_status=exc.http_status))
            if exc.code not in SESSION_ENDING:
                # The lease will expire without a result; the stop itself can still be recorded.
                self._queue_stop(run)
            return
        self._emit(job_event(run.job_id, status, reason=code))

    def _execute(self, run):
        keeper = threading.Thread(target=self._keep, args=(run,), name="compass-lease", daemon=True)
        self._emit(job_event(run.job_id, "claimed"))
        cache_scope = None
        try:
            try:
                spec, digest = authorize(run.lease, self._profiles, self._platform, self._settings)
                refusal = None
                if spec.get("accelerator") is not None and not self._gpu_ready(spec):
                    refusal = "GPU_UNAVAILABLE"
            except JobRefused as error:
                spec = digest = None
                refusal = error.code
            keeper.start()
            # Nothing is launched before the runner/server below exists.
            run.cleaned = True
            accepted = self._progress(run, 0, "Agent checks passed; preparing pinned runtime and model"
                                      if refusal is None else "Agent checks refused the job")
            if not accepted:
                with run.lock:
                    reasons = set(run.reasons)
                if reasons == {"cancelled"}:
                    # queued -> cancelled is allowed without a running transition.
                    self._finish(run, "cancelled", "NOT_TESTED", None, [])
                elif reasons & {"session", "lease_lost"}:
                    self._lost(run)
                else:
                    # Start was not acknowledged; nothing ran, so record the stop once the lease lapses.
                    self._emit(job_event(run.job_id, "start_unconfirmed"))
                    self._queue_stop(run)
                return
            if refusal is not None:
                self._emit(job_event(run.job_id, "refused", reason=refusal))
                self._finish(run, "failed", "NOT_TESTED", refusal, [self._entry(
                    run, "error", "Agent refused the job before any download or execution: " + refusal)])
                return
            acquire_scope = getattr(self._executor, "cache_scope", None)
            if acquire_scope is not None:
                cache_scope = acquire_scope()
                try:
                    cache_scope.__enter__()
                except PlanError as error:
                    cache_scope = None
                    self._finish(run, "failed", "NOT_TESTED", "ARTIFACT_CACHE_FAILED", [
                        self._entry(run, "error", "Cannot safely use the download cache: " + error.code)])
                    return
            if is_chat_request(spec):
                manifest, error, server, stats = self._chat(run, spec, digest)
                self._chat_conclude(run, spec, manifest, error, server, stats)
                return
            if "training" in spec:
                manifest, error, runner = self._training(run, spec, digest)
                self._conclude(run, spec, manifest, error, runner)
                return
            manifest, error, runner = self._inference(run, spec, digest)
            self._conclude(run, spec, manifest, error, runner)
        except Exception:
            # Never leave a child behind or leak traceback text; the lease then expires server-side.
            self._abort(run, "local")
            self._emit(job_event(run.job_id, "agent_error"))
        finally:
            run.done.set()
            run.wake.set()
            if keeper.is_alive():
                keeper.join()
            if cache_scope is not None:
                if run.cleaned:
                    cache_scope.__exit__(None, None, None)
                else:
                    # Uncertain process cleanup must not make its cache look idle.
                    self._unconfirmed_cache_scopes.append(cache_scope)

    def _gpu_ready(self, spec):
        try:
            if self._accelerator_check(spec["accelerator"], self._platform) is not True:
                return False
            if not is_mlx_request(spec):
                return True
            # The pinned mlx/mlx-metal wheels only install on the macOS their platform tag names.
            match = re.fullmatch(r"macosx_([0-9]+)_([0-9]+)_arm64", spec["python_environment"]["platform_tag"])
            version = self._os_version()
            return (match is not None and isinstance(version, tuple)
                    and version >= (int(match[1]), int(match[2])))
        except Exception:
            # A probe that cannot answer is not evidence of a usable GPU.
            return False

    def _acquire(self, run, spec, digest):
        """(runtime path, extra archive/wheel paths, model path(s), draft path(s) or None), verified."""
        from .cache_manager import cache_job_origin

        with cache_job_origin(run.job_id):
            return self._acquire_files(run, spec, digest)

    def _acquire_files(self, run, spec, digest):
        from .model_cache import observe_transfers

        mlx = is_mlx_request(spec) or is_cuda_training_request(spec)
        sizes = _stage_bytes(spec, mlx)
        with observe_transfers(self._transfers(run, "runtime", sizes.get("runtime"))):
            runtime_path = self._executor.acquire_runtime(spec, digest, run.abort)
            extra_paths = []
            if spec.get("runtime_extras"):
                extra_paths = self._executor.acquire_runtime_extras(spec, digest, run.abort)
        self._progress(run, 20, "Pinned Python runtime and wheel closure verified" if mlx
                       else "Pinned runtime archive verified" if not extra_paths
                       else "Pinned runtime and GPU library archives verified")
        acquire = self._executor.acquire_model_files if mlx else self._executor.acquire_model
        with observe_transfers(self._transfers(run, "model", sizes.get("model"))):
            model, draft = acquire(spec, digest, run.abort), None
        if spec.get("speculative"):
            # Same cache, keyed by pin: a draft already used as a target (or in an earlier job) is re-verified only.
            with observe_transfers(self._transfers(run, "draft", sizes.get("draft"))):
                draft = acquire(spec, digest, run.abort, draft=True)
            self._progress(run, 40, "Pinned model and draft model files verified")
        else:
            self._progress(run, 40, "Pinned model files verified" if mlx else "Pinned model file verified")
        return runtime_path, extra_paths, model, draft

    def _attach(self, run, runner):
        """Make ``runner`` the job's stop target; a stop recorded before start() means it never launches."""
        with run.lock:
            run.runner = runner
            run.cleaned = False
            pending = set(run.reasons)
        if pending:
            if "cancelled" in pending:
                runner.cancel()
            else:
                runner.stop()

    def _training(self, run, spec, digest):
        """One LoRA/QLoRA job: dataset over the runner channel, eval before/after, mlx_lm.lora."""
        from .training import DatasetDownloadFailed, MlxTrainingRunner
        from .cuda_training import CudaTrainingRunner

        runner = None
        try:
            if run.abort.is_set():
                return None, None, None
            runtime_path, extra_paths, model, _ = self._acquire(run, spec, digest)
            self._executor.jobs.mkdir(mode=0o700, exist_ok=True)
            def fetch(name, limit):
                return self._client.fetch_dataset_file(run.job_id, run.lease_id, name, limit)

            runner_type = CudaTrainingRunner if is_cuda_training_request(spec) else MlxTrainingRunner
            runner = runner_type(spec, runtime_path, extra_paths, model, self._executor.jobs,
                                 fetch, approved_digest=digest)
            self._attach(run, runner)
            started = time.monotonic()
            self._note(run, phase="load", stage="dataset")
            runner.start()
            self._progress(run, 50, "Pinned dataset verified; evaluating and training on " +
                           ("CUDA" if is_cuda_training_request(spec) else "MLX"))
            iterations = spec["training"].get("iters")
            self._note(run, phase="train", **({} if iterations is None else {"iterations": iterations}))
            manifest = runner.wait()
            run.duration = time.monotonic() - started
            return manifest, None, runner
        except DatasetDownloadFailed:
            return runner.wait() if runner and runner.job_dir else None, "dataset_download_failed", runner
        except ConnectionFailure as error:
            if error.code in SESSION_ENDING:
                self._session_lost(run, error)
            return runner.wait() if runner and runner.job_dir else None, "dataset_download_failed", runner
        except PlanError as error:
            return runner.wait() if runner and runner.job_dir else None, error.code, runner
        except OSError:
            return runner.wait() if runner and runner.job_dir else None, "runner_io_failed", runner
        finally:
            if runner is not None:
                runner.close()

    def _inference(self, run, spec, digest):
        runner = None
        try:
            if run.abort.is_set():
                return None, None, None
            runtime_path, extra_paths, model, draft = self._acquire(run, spec, digest)
            if is_mlx_request(spec):
                options = {} if draft is None else {"draft_paths": draft}
                runner = self._executor.mlx_runner(spec, runtime_path, extra_paths, model, digest, **options)
            else:
                options = {"extra_paths": extra_paths} if spec.get("accelerator") is not None else {}
                if draft is not None:
                    options["draft_path"] = draft
                runner = self._executor.runner(spec, runtime_path, model, digest, **options)
            self._attach(run, runner)
            started = time.monotonic()
            self._note(run, phase="load")
            runner.start()
            if not run.abort.is_set():
                self._progress(run, 50, "GPU inference started ({}, {})".format(
                    spec["accelerator"]["backend"], spec["accelerator"]["device"])
                    if spec.get("accelerator") is not None else "CPU inference started")
            manifest = runner.wait()
            run.duration = time.monotonic() - started
            return manifest, None, runner
        except PlanError as error:
            return None, error.code, runner
        except OSError:
            return None, "runner_io_failed", runner
        finally:
            if runner is not None:
                try:
                    runner.close()
                except (PlanError, OSError):
                    pass

    def _adapter_fetch(self, run, spec):
        """The chat server's adapter source: the runner channel under this run's lease, as PlanError codes."""
        total = sum(item["size_bytes"] for item in spec["lora_adapter"]["files"])
        state = {"done": 0}

        def fetch(name, destination, checksum, size_bytes):
            self._note(run, phase="download", stage="adapter", done_bytes=state["done"], total_bytes=total)
            try:
                self._client.fetch_adapter_file(run.job_id, run.lease_id, name, destination, checksum, size_bytes,
                                                attempts=self._attempts())
            except ConnectionFailure as error:
                if error.code in SESSION_ENDING:
                    self._session_lost(run, error)
                raise PlanError("adapter_checksum_mismatch" if error.code == "artifact_changed"
                                else "adapter_download_failed") from None
            state["done"] += size_bytes
            if state["done"] == total:
                self._note(run, phase="load")
        return fetch

    def _chat(self, run, spec, digest):
        """Serve one chat session: (manifest, error, server, ChatStats)."""
        from .chat_session import ChatStats

        server, stats = None, ChatStats()
        try:
            if run.abort.is_set():
                return None, None, None, stats
            runtime_path, extra_paths, model, draft = self._acquire(run, spec, digest)
            options = {"adapter_fetch": self._adapter_fetch(run, spec)} if "lora_adapter" in spec else {}
            server = self._executor.chat_server(spec, digest, runtime_path, extra_paths, model, draft, **options)
            self._attach(run, server)
            started = time.monotonic()
            self._note(run, phase="load")
            server.start()
            if server.ready(run.abort):
                self._note(run, phase="ready")
                gpu = spec.get("accelerator")
                if not run.abort.is_set():
                    self._progress(run, 50, "Chat session ready ({}, {})".format(gpu["backend"], gpu["device"])
                                   if gpu is not None else "Chat session ready (CPU)")
                self._converse(run, spec, server, stats)
            server.finish()
            manifest = server.wait()
            run.duration = time.monotonic() - started
            return manifest, None, server, stats
        except PlanError as error:
            return None, error.code, server, stats
        except OSError:
            return None, "runner_io_failed", server, stats
        finally:
            if server is not None:
                try:
                    server.close()
                except (PlanError, OSError):
                    pass

    def _chat_call(self, run, call, *args, **options):
        """One chat control request; None on failure (a refused lease is re-checked through /lease)."""
        try:
            return call(*args, **options)
        except ConnectionFailure as exc:
            if exc.code in SESSION_ENDING:
                self._session_lost(run, exc)
            elif exc.code in _LEASE_LOST:
                # Cancel, lost lease or a message no longer pending: the lease says which.
                self._renew(run)
            return None

    def _converse(self, run, spec, server, stats):
        """Poll chat/next and answer until cancel/lease loss (abort), idle timeout, session cap or server failure."""
        from .chat_session import ChatServerFailed, ChatTurnFailed

        session = spec["session"]
        opened = last = renewed = time.monotonic()
        while not run.abort.is_set():
            now = time.monotonic()
            if now - renewed >= CHAT_RENEW_SECONDS:
                renewed = now
                run.wake.set()
            if now - last >= session["idle_timeout_seconds"]:
                stats.ended_by = "idle_timeout"
                return
            if now - opened >= session["max_session_seconds"]:
                stats.ended_by = "session_limit"
                return
            item = self._chat_call(run, self._client.chat_next, run.job_id, run.lease_id)
            if item is None:
                run.abort.wait(CHAT_POLL_SECONDS)
                continue
            content, status, performance, broken = "", "failed", None, None
            try:
                turn = server.reply(item["history"], item["content"],
                                    item["max_tokens"] or spec["parameters"]["max_tokens"])
                content, status, performance = turn.text, "answered", turn.performance
                stats.record(turn)
            except ChatTurnFailed:
                stats.failed += 1
            except ChatServerFailed as error:
                stats.failed += 1
                broken = error.code
            if run.lost():
                return
            # A reply is accepted while a cancel is pending, as long as the lease is live.
            self._chat_call(run, self._client.chat_reply, run.job_id, run.lease_id, item["message_id"], content,
                            status, performance, attempts=self._attempts())
            last = time.monotonic()
            if broken is not None:
                stats.ended_by = "server_failed"
                return

    def _chat_conclude(self, run, spec, manifest, error, server, stats):
        with run.lock:
            reasons = set(run.reasons)
        state = manifest["state"] if manifest is not None else None
        # wait() is the process-group cleanup barrier: a manifest means nothing of this run is alive.
        run.cleaned = server is None or manifest is not None
        if reasons & {"session", "lease_lost"}:
            self._lost(run)
            status = None
        elif "local" in reasons:
            status, validation, code = "failed", "NOT_TESTED", "RUNNER_STOPPED"
        elif "cancelled" in reasons:
            # The owner ended the session (대화 종료): cancel acknowledged, with the session's logs.
            status, validation, code = "cancelled", "NOT_TESTED", None
        elif error is not None:
            status, validation, code = "failed", "NOT_TESTED", _ERROR_CODES.get(error, "RUNNER_START_FAILED")
        elif state == "succeeded":
            status, validation, code = "succeeded", "PASSED", None
        elif state == "failed" and manifest.get("error") in _RUN_ERRORS:
            code, validation = _RUN_ERRORS[manifest["error"]]
            status = "failed"
        else:
            code, validation = _RUNNER_STATES.get(state, ("RUNNER_FAILED", "NOT_TESTED"))
            status = "failed"
        if status is not None:
            stats.ended_by = stats.ended_by or ("cancelled" if "cancelled" in reasons else
                                                "agent_stopped" if "local" in reasons else "server_failed")
            entries = self._chat_entries(run, spec, manifest, stats) if manifest is not None else []
            if code is not None:
                entries.append(self._entry(run, "error", "Job " + status + ": " + code))
            self._finish(run, status, validation, code, entries)
        if server is not None and manifest is not None and manifest.get("runtime_retained"):
            try:
                self._executor.cleanup(server)
            except (PlanError, OSError):
                self._emit(job_event(run.job_id, "cleanup_failed"))

    def _chat_entries(self, run, spec, manifest, stats):
        """Content-free session summary: no message text, only counts, rates and the runtime facts."""
        process = manifest.get("process") or {}
        parameters, session = spec["parameters"], spec["session"]
        model = run.lease["model"]
        gpu = spec.get("accelerator")
        threads = ", threads {}".format(parameters["threads"]) if "threads" in parameters else ""
        level = "info" if manifest["state"] == "succeeded" or "cancelled" in run.reasons else "error"
        summary = ("{kind} chat session {state}: runtime {profile}, model {model}@{revision}, context {context} "
                   "tokens, max_tokens {tokens} per reply, idle timeout {idle} s{threads}, ended by {ended}, "
                   "turns answered {answered}, turns failed {failed}, exit code {code}, duration {duration}").format(
            kind="CPU" if gpu is None else "GPU ({}, {})".format(gpu["backend"], gpu["device"]),
            state=manifest["state"], profile=run.lease["runtime"]["profile_id"], model=model["model_id"],
            revision=model["revision"], context=parameters["context_tokens"], tokens=parameters["max_tokens"],
            idle=session["idle_timeout_seconds"], threads=threads, ended=stats.ended_by,
            answered=stats.answered, failed=stats.failed, code=process.get("returncode", "unknown"),
            duration="unknown" if run.duration is None else "%.1f s" % run.duration)
        entries = [self._entry(run, level, summary)]
        from .chat_session import sampling_of

        values, source = sampling_of(spec)
        entries.append(self._entry(run, "info", "Chat sampling: " + json.dumps(
            {"source": source, **values}, sort_keys=True, ensure_ascii=False)))
        line = _offload_line(gpu, manifest)
        if line is not None:
            entries.append(self._entry(run, level, line))
        if stats.answered:
            offload = manifest.get("gpu_offload") or {}
            facts = dict(stats.performance(), offloaded_layers=offload.get("offloaded_layers"),
                         total_layers=offload.get("total_layers"))
            entries.append(self._entry(run, "info", performance_line(
                gpu, {"performance": facts, "prompt_format": manifest.get("prompt_format")},
                spec.get("speculative"), spec.get("lora_adapter"))))
        rates = stats.performance()
        entries.append(self._entry(run, "info", (
            "Chat summary: {answered} replies answered, {failed} failed, mean generation {generation} tok/s, "
            "mean prompt {prompt} tok/s, {generated} tokens generated, {dropped} history messages dropped "
            "to fit the context{adapter}").format(
                answered=stats.answered, failed=stats.failed,
                generation=_value(rates["generation_tokens_per_second"]),
                prompt=_value(rates["prompt_tokens_per_second"]), generated=stats.generated_tokens,
                dropped=stats.dropped_history,
                adapter="; adapter=" + spec["lora_adapter"]["job_id"] if "lora_adapter" in spec else "")))
        if stats.draft_tokens > 0:
            entries.append(self._entry(run, "info", "Draft acceptance: {}/{} drafted tokens accepted ({:.1f}%)".format(
                stats.draft_accepted_tokens, stats.draft_tokens,
                100.0 * stats.draft_accepted_tokens / stats.draft_tokens)))
        return entries

    def _training_entries(self, run, spec, manifest, runner, artifacts):
        """Training logs and artifacts: before/after comparison, cost, adapter checksum."""
        metrics = manifest.get("training") or {}
        model = run.lease["model"]
        entries = [self._entry(run, "info" if manifest["state"] == "succeeded" else "error",
            "Training {workload}: runtime {profile}, model {model}@{revision}, dataset {dataset}, "
            "lora_rank {rank}, iters {iters}, max_seq_length {seq}".format(
                workload=metrics.get("workload", "unknown"), profile=run.lease["runtime"]["profile_id"],
                model=model["model_id"], revision=model["revision"],
                dataset=spec["training"]["dataset"]["dataset_id"], rank=metrics.get("lora_rank", "unknown"),
                iters=metrics.get("iters", "unknown"), seq=spec["training"]["max_seq_length"]))]
        if metrics:
            # Hits are counted over the prompts that carry expected keywords; an uploaded dataset has none.
            keyed = sum(bool(item["expected_keywords"]) for item in metrics["eval_results"])
            comparison = ("expected-keyword hits {before}/{keyed} before -> {after}/{keyed} after".format(
                before=metrics["keyword_hits_before"], after=metrics["keyword_hits_after"], keyed=keyed)
                if keyed else "{items} validation prompts answered before and after (no expected keywords)".format(
                    items=metrics["eval_items"]))
            entries.append(self._entry(run, "info",
                "Training eval: {comparison}; {seconds} s for {iters} iters ({spi} s/iter); adapter {kib} KiB".format(
                    comparison=comparison, seconds=metrics["seconds"], iters=metrics["iters"],
                    spi=metrics["seconds_per_iter"], kib=metrics["adapter_bytes"] // 1024)))
            for item in runner.adapter_artifacts():
                artifact = {"artifact_id": "adapter_" + uuid.uuid4().hex, "kind": "adapter",
                            "checksum": item["checksum"], "size_bytes": item["size_bytes"],
                            "media_type": "application/octet-stream"}
                artifacts.append(artifact)
                run.uploads.append((artifact, item["path"], runner.job_dir / "adapters" / item["path"]))
        return entries

    def _conclude(self, run, spec, manifest, error, runner):
        with run.lock:
            reasons = set(run.reasons)
        state = manifest["state"] if manifest is not None else None
        run.cleaned = runner is None or manifest is not None
        artifacts = []
        if reasons & {"session", "lease_lost"}:
            status = None
        elif "local" in reasons:
            status, validation, code = "failed", "NOT_TESTED", "RUNNER_STOPPED"
        elif state == "succeeded":
            status, validation, code = "succeeded", "PASSED", None
        elif "cancelled" in reasons:
            status, validation, code = "cancelled", "NOT_TESTED", None
        elif error is not None:
            status, validation, code = "failed", "NOT_TESTED", _ERROR_CODES.get(error, "RUNNER_START_FAILED")
        elif state == "failed" and manifest.get("error") in _RUN_ERRORS:
            code, validation = _RUN_ERRORS[manifest["error"]]
            status = "failed"
        else:
            code, validation = _RUNNER_STATES.get(state, ("RUNNER_FAILED", "NOT_TESTED"))
            status = "failed"
        entries = []
        if status is not None:
            if manifest is not None:
                entries.extend(self._run_entries(run, spec, manifest, runner, artifacts))
            if code is not None:
                entries.append(self._entry(run, "error", "Job " + status + ": " + code))
            self._finish(run, status, validation, code, entries, artifacts if status == "succeeded" else (),
                         training_metrics=(manifest.get("training") if manifest and status == "succeeded" else None))
        else:
            self._lost(run)
        if runner is not None and manifest is not None and manifest.get("runtime_retained"):
            try:
                self._executor.cleanup(runner)
            except (PlanError, OSError):
                self._emit(job_event(run.job_id, "cleanup_failed"))

    def _run_entries(self, run, spec, manifest, runner, artifacts):
        if "training" in manifest:
            return self._training_entries(run, spec, manifest, runner, artifacts)
        process = manifest.get("process") or {}
        parameters = spec["parameters"]
        model = run.lease["model"]
        gpu = spec.get("accelerator")
        # MLX schedules its own GPU work: there is no thread count to report.
        threads = ", threads {}".format(parameters["threads"]) if "threads" in parameters else ""
        summary = ("{kind} inference {state}: runtime {profile}, model {model}@{revision}, context {context} "
                   "tokens, max_tokens {tokens}{threads}, exit code {code}, duration {duration}, "
                   "output {output} bytes").format(
            kind="CPU" if gpu is None else "GPU ({}, {})".format(gpu["backend"], gpu["device"]),
            state=manifest["state"], profile=run.lease["runtime"]["profile_id"], model=model["model_id"],
            revision=model["revision"], context=parameters["context_tokens"],
            tokens=parameters["max_tokens"], threads=threads,
            code=process.get("returncode", "unknown"),
            duration="unknown" if run.duration is None else "%.1f s" % run.duration,
            output=manifest.get("output_bytes", process.get("stdout_bytes", "unknown")))
        entries = [self._entry(run, "info" if manifest["state"] == "succeeded" else "error", summary)]
        line = _offload_line(gpu, manifest)
        if line is not None:
            entries.append(self._entry(run, "info" if manifest["state"] == "succeeded" else "error", line))
        line = performance_line(gpu, manifest, spec.get("speculative"))
        if line is not None:
            entries.append(self._entry(run, "info", line))
        facts = manifest.get("performance") or {}
        drafted, accepted = facts.get("draft_tokens"), facts.get("draft_accepted_tokens")
        if type(drafted) is int and type(accepted) is int and drafted > 0:
            # llama-server's own timings.draft_n / draft_n_accepted for the request.
            entries.append(self._entry(run, "info", "Draft acceptance: {}/{} drafted tokens accepted ({:.1f}%)".format(
                accepted, drafted, 100.0 * accepted / drafted)))
        peak = (manifest.get("performance") or {}).get("peak_memory_gb")
        if isinstance(peak, float):
            # mlx-lm's own mx.get_peak_memory() figure, printed with its 3 decimals.
            entries.append(self._entry(run, "info", "MLX peak memory: %.3f GB" % peak))
        try:
            checksum, size, preview, truncated = _output(
                runner.output_path(), set(self._executor.private_paths()) | {str(runner.job_dir)})
        except (OSError, PlanError):
            entries.append(self._entry(run, "warning", "Output log could not be read"))
            return entries
        if preview is not None:
            entries.append(self._entry(run, "info", "Output preview ({}{} characters of {} bytes):\n{}".format(
                "first " if truncated else "", len(preview), size, preview)))
        artifacts.append({"artifact_id": "output_" + uuid.uuid4().hex, "kind": "output",
                          "checksum": checksum, "size_bytes": size, "media_type": "text/plain"})
        return entries


def _value(value):
    if value is None:
        return "unknown"
    return "%.2f" % value if isinstance(value, float) else str(value)


def _offload_line(accelerator, manifest):
    """``GPU offload: device X, N/M layers[; draft ...]`` of a GPU run, or None."""
    offload = manifest.get("gpu_offload")
    if accelerator is None or not isinstance(offload, dict):
        return None

    def layers(facts):
        return "device {}, {}/{} layers".format(facts.get("device") or "not initialized", *[
            "unknown" if facts.get(key) is None else facts[key] for key in ("offloaded_layers", "total_layers")])

    line = "GPU offload: " + layers(offload)
    if isinstance(offload.get("draft"), dict):
        line += "; draft " + layers(offload["draft"])
    return line



def performance_line(accelerator, manifest, speculative=None, adapter=None):
    """The uploaded ``Performance:`` log line, or None when the runtime reported nothing.

    One line of space-separated ``key=value`` pairs in this fixed order; a value the
    log did not provide is ``unknown``. Rates are the runtime's own figures (2
    decimals): llama.cpp's common_perf_print (generated_tokens = its eval run count),
    llama-server's response ``timings`` for a speculative run (no load time; offload =
    the target's) or mlx-lm's Prompt/Generation lines (no load time, no layer offload report).
    A chat with a trained adapter appends ``adapter=<training job id>``.
    """
    facts = manifest.get("performance")
    if not isinstance(facts, dict):
        return None
    fmt = manifest.get("prompt_format") or {}
    layers = "unknown" if facts.get("offloaded_layers") is None else "{}/{}".format(
        facts["offloaded_layers"], facts["total_layers"])
    pairs = [
        ("backend", "cpu" if accelerator is None else accelerator["backend"]),
        ("device", "none" if accelerator is None else accelerator["device"]),
        ("offloaded_layers", layers),
        ("prompt_tokens", _value(facts.get("prompt_tokens"))),
        ("prompt_tokens_per_second", _value(facts.get("prompt_tokens_per_second"))),
        ("generated_tokens", _value(facts.get("generated_tokens"))),
        ("generation_tokens_per_second", _value(facts.get("generation_tokens_per_second"))),
        ("load_ms", _value(facts.get("load_ms"))),
        ("prompt_format", fmt.get("mode", "unknown")),
        ("thinking", fmt.get("thinking", "unknown")),
        ("speculative", "none" if not speculative else "draft:{}/{}".format(
            speculative["draft"]["name"], speculative["num_draft_tokens"])),
    ]
    if adapter is not None:
        pairs.append(("adapter", adapter["job_id"]))
    return "Performance: " + " ".join(key + "=" + value for key, value in pairs)
