"""A trusted, local llama.cpp adapter (CPU or one GPU) for developer runs and agent-checked job leases; not a sandbox."""

import json
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from .cli import write_report
from .gguf_metadata import chat_template
from .planning_validation import PlanError
from .runner_artifacts import model_identity, stage_artifacts
from .runner_contract import (
    ADAPTER, GPU_ADAPTER, GPU_REQUESTS, REQUEST_KINDS, check_native_target, is_gpu_request,
    runtime_archives, validate_request,
)
from .runner_process import ProcessRunner

# llama.cpp b12110 log lines (stderr, --log-verbosity 4) that prove where the model ran.
_DEVICE_LINE = re.compile(r"using device (\S+) \(")
_OFFLOAD_LINE = re.compile(r"offloaded ([0-9]+)/([0-9]+) layers to GPU")
_NUMBER = r"([0-9]+(?:\.[0-9]+)?)"
_PERF = r"common_perf_print:\s+"
_PROMPT_PERF = re.compile(_PERF + r"prompt eval time =\s*" + _NUMBER + r" ms /\s*([0-9]+) tokens \(\s*"
                          + _NUMBER + r" ms per token,\s*" + _NUMBER + r" tokens per second\)")
_EVAL_PERF = re.compile(_PERF + r"eval time =\s*" + _NUMBER + r" ms /\s*([0-9]+) runs\s*\(\s*"
                        + _NUMBER + r" ms per token,\s*" + _NUMBER + r" tokens per second\)")
_LOAD_PERF = re.compile(_PERF + r"load time =\s*" + _NUMBER + r" ms")
_JOB_PREFIXES = ("cpu-run-", "gpu-run-")
# Chat templates that take Qwen3/SmolLM3-style thinking switches honour a "/no_think" system
# message; llama-completion b12110 cannot pass enable_thinking=false to the template itself.
_NO_THINK = "/no_think"


def performance(log):
    """llama.cpp's own timing and offload lines, or None values when absent.

    ``generated_tokens`` is the eval line's run count (tokens decoded after the prompt).
    Rates are llama.cpp's own ``common_perf_print`` figures, not wall-clock estimates.
    """
    facts = dict.fromkeys(("load_ms", "prompt_tokens", "prompt_ms", "prompt_tokens_per_second",
                           "generated_tokens", "generation_ms", "generation_tokens_per_second",
                           "offloaded_layers", "total_layers"))
    load = _LOAD_PERF.findall(log)
    prompt = _PROMPT_PERF.findall(log)
    generation = _EVAL_PERF.findall(log)
    offloads = _OFFLOAD_LINE.findall(log)
    if load:
        facts["load_ms"] = float(load[-1])
    if prompt:
        ms, tokens, _, rate = prompt[-1]
        facts.update(prompt_ms=float(ms), prompt_tokens=int(tokens), prompt_tokens_per_second=float(rate))
    if generation:
        ms, runs, _, rate = generation[-1]
        facts.update(generation_ms=float(ms), generated_tokens=int(runs),
                     generation_tokens_per_second=float(rate))
    if offloads:
        facts.update(offloaded_layers=int(offloads[-1][0]), total_layers=int(offloads[-1][1]))
    return facts


def prompt_format(template):
    """How the prompt is sent, from the model's embedded GGUF chat template (or None).

    A model with a chat template gets it applied for one user turn (llama.cpp jinja
    engine); a template that implements a thinking switch also gets the "/no_think"
    system message so the answer is not preceded by a reasoning trace. Without a
    template the prompt is completed verbatim.
    """
    if not template:
        return {"mode": "raw", "thinking": "not_applicable"}
    thinking = "enable_thinking" in template or _NO_THINK in template
    return {"mode": "chat_template", "thinking": "disabled" if thinking else "not_applicable"}


def prompt_arguments(fmt):
    if fmt["mode"] == "raw":
        return ["--no-conversation"]
    arguments = ["--conversation", "--single-turn", "--jinja"]
    if fmt["thinking"] == "disabled":
        arguments += ["--system-prompt", _NO_THINK]
    return arguments


def _stamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _private_text(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def gpu_offload(log, device):
    """(error or None, observed facts) for a GPU run's llama.cpp log.

    Success requires the requested device among ``using device`` lines and the
    last ``offloaded N/M layers to GPU`` with N == M > 0. A missing device or
    offload line means the GPU backend never initialized (``gpu_unavailable``);
    a partial offload is ``gpu_offload_incomplete``. There is no CPU fallback.
    """
    devices = _DEVICE_LINE.findall(log)
    offloads = _OFFLOAD_LINE.findall(log)
    layers = tuple(int(value) for value in offloads[-1]) if offloads else (None, None)
    facts = {"device": device if device in devices else None,
             "offloaded_layers": layers[0], "total_layers": layers[1]}
    if facts["device"] is None or layers[0] is None:
        return "gpu_unavailable", facts
    if layers[1] == 0 or layers[0] != layers[1]:
        return "gpu_offload_incomplete", facts
    return None, facts


class LlamaRunner:
    """start/wait/stop/cancel/logs contract for one pinned llama-completion run.

    Each instance is single-use. A new run gets an independent private runtime
    copy; the model is hard-linked from its verified source when the job shares
    that filesystem, else copied (see runner_artifacts). Either way the staged
    model was fully re-hashed during staging and its (device, inode, size,
    mtime_ns) is rechecked just before launch and after exit, so a modification
    through a shared link fails the run with ``staged_model_modified``. No HW-03
    preview, fixture or digest is accepted as consent; the request kind only
    records which local check authorized the run.

    A CPU request runs with ``--device none --gpu-layers 0 --no-op-offload``. A
    GPU request runs on ``accelerator.device`` with every layer offloaded; its
    ``runtime_extras`` are extracted beside the runtime and, on Linux, every
    extracted library directory is put on ``LD_LIBRARY_PATH``. A GPU run only
    succeeds when the log proves a full offload to that device (``gpu_offload``).
    """

    def __init__(self, spec, runtime_path, model_path, workspace, *, approved_digest, extra_paths=()):
        digest = validate_request(spec)
        if approved_digest != digest:
            raise PlanError("development_approval_mismatch")
        self.spec = json.loads(json.dumps(spec))
        self.target = check_native_target(self.spec)
        self.digest = digest
        self.gpu = is_gpu_request(self.spec)
        self.runtime_path = Path(runtime_path)
        self.extra_paths = [Path(path) for path in extra_paths]
        if len(self.extra_paths) != len(self.spec.get("runtime_extras", ())):
            raise PlanError("runtime_extra_paths_mismatch")
        self.model_path = Path(model_path)
        self.workspace = Path(workspace)
        self.job_dir = None
        self._process = None
        self._process_started = False
        self._started = False
        self._request = None
        self._lock = threading.RLock()
        self._manifest = None
        self._model = None
        self._saved = True

    def _save(self):
        # In-memory state is not evidence: a failed write is retried by wait()/close().
        self._saved = False
        write_report(self._manifest, self.job_dir / "manifest.json", overwrite=True)
        self._saved = True

    def _model_unchanged(self):
        path, pinned = self._model
        try:
            return model_identity(path) == pinned
        except OSError:
            return False

    def _check_model(self):
        if not self._model_unchanged():
            raise PlanError("staged_model_modified")

    def _device_arguments(self):
        if self.gpu:
            return ["--device", self.spec["accelerator"]["device"], "--gpu-layers", "999"]
        return ["--device", "none", "--gpu-layers", "0", "--no-op-offload"]

    def start(self):
        if self._started:
            raise PlanError("runner_already_started")
        self._started = True
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise PlanError("invalid_workspace")
        # The model is linked (no new bytes) or, if linking is impossible, copied
        # only after stage_artifacts checks the job volume again for that copy.
        required = sum(item["download_bytes"] + item["installed_bytes"]
                       for item in runtime_archives(self.spec))
        required += self.spec["parameters"]["log_limit_bytes"] + 1024 * 1024
        if shutil.disk_usage(self.workspace).free < required:
            raise PlanError("insufficient_workspace")
        prefix = _JOB_PREFIXES[self.gpu]
        self.job_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=self.workspace)).resolve()
        scope, schema_version, authorization = REQUEST_KINDS[self.spec["schema_version"]]
        backend = self.spec["accelerator"]["backend"] if self.gpu else "cpu"
        self._manifest = {
            "schema_version": schema_version, "adapter": GPU_ADAPTER if self.gpu else ADAPTER,
            "scope": scope, "request_digest": self.digest,
            "authorization": authorization,
            "server_consent_verified": False, "hardware_report_updated": False,
            "target": {"os": self.target[0], "architecture": self.target[1], "backend": backend},
            "request": self.spec, "started_at": _stamp(), "finished_at": None,
            "state": "preparing", "error": None, "process": None,
            "artifacts": None, "runtime_retained": False,
            "cleanup_confirmed": True,
            "logs": {"stdout": "stdout.log", "stderr": "stderr.log"},
        }
        try:
            with self._lock:
                requested = self._request
            if requested:
                self._manifest["state"] = requested
                self._manifest["finished_at"] = _stamp()
                self._save()
                return self
            staged = stage_artifacts(self.spec, self.runtime_path, self.model_path, self.job_dir,
                                     self.extra_paths)
            self._manifest["artifacts"] = staged["measurements"]
            self._model = staged["model"], staged["model_identity"]
            for name in ("home", "tmp"):
                (self.job_dir / name).mkdir(mode=0o700)
            _private_text(self.job_dir / "prompt.txt", self.spec["parameters"]["prompt"])
            try:
                fmt = prompt_format(chat_template(staged["model"]))
            except (ValueError, UnicodeError):
                raise PlanError("model_metadata_invalid") from None
            self._manifest["prompt_format"] = fmt
            p = self.spec["parameters"]
            executable = staged["executable"]
            argv = [str(executable), "--model", str(staged["model"]),
                    "--file", str(self.job_dir / "prompt.txt"),
                    "--n-predict", str(p["max_tokens"]), "--ctx-size", str(p["context_tokens"]),
                    "--batch-size", str(min(p["context_tokens"], 512)),
                    "--ubatch-size", str(min(p["context_tokens"], 512)),
                    "--log-verbosity", "4",
                    "--threads", str(p["threads"]), "--threads-batch", str(p["threads"]),
                    "--seed", str(p["seed"]), *self._device_arguments(),
                    "--fit", "off", "--offline", *prompt_arguments(fmt),
                    "--no-display-prompt", "--simple-io", "--no-warmup", "--no-escape"]
            # No inherited credentials, proxies, loader injection or llama options.
            environment = {"PATH": os.defpath, "HOME": str(self.job_dir / "home"),
                           "TMPDIR": str(self.job_dir / "tmp"), "LANG": "C",
                           "XDG_CACHE_HOME": str(self.job_dir / "home" / ".cache")}
            if self.gpu and sys.platform.startswith("linux"):
                # Only this job's own extracted directories; the driver comes from the system loader.
                environment["LD_LIBRARY_PATH"] = os.pathsep.join(str(path) for path in staged["library_dirs"])
            process = ProcessRunner(argv, self.job_dir, environment,
                                    timeout_seconds=p["timeout_seconds"],
                                    log_limit_bytes=p["log_limit_bytes"])
            with self._lock:
                self._process = process
                requested = self._request
            if requested == "cancelled":
                process.cancel()
            elif requested == "stopped":
                process.stop()
            self._check_model()
            process.start()
            self._process_started = True
            self._manifest["state"] = "running"
            self._save()
            return self
        except (PlanError, OSError) as error:
            code = error.code if isinstance(error, PlanError) else "runner_io_failed"
            cleaned = code != "process_cleanup_failed"
            if self._process_started:
                try:
                    self._process.cancel()
                    self._process.wait()
                except PlanError as cleanup_error:
                    code, cleaned = cleanup_error.code, False
            if cleaned:
                try:
                    self._remove_runtime()
                except OSError:
                    code, cleaned = "runner_cleanup_failed", False
            self._manifest.update(state="failed", error=code, finished_at=_stamp(),
                                  cleanup_confirmed=cleaned, runtime_retained=not cleaned)
            self._save()
            raise PlanError(code) from None

    def _remove_runtime(self):
        for name in ("runtime", "model", "staging", "home", "tmp"):
            path = self.job_dir / name
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)

    def _stderr(self):
        return self.logs()["stderr"].read_text(encoding="utf-8", errors="replace")

    def wait(self):
        if not self._started or self.job_dir is None:
            raise PlanError("runner_not_started")
        if self._manifest["finished_at"] is not None:
            if not self._saved:
                self._save()
            return self._manifest
        try:
            result = self._process.wait()
        except PlanError as error:
            self._manifest.update(state="failed", error=error.code, finished_at=_stamp(),
                                  cleanup_confirmed=False, runtime_retained=True)
            self._save()
            raise
        state = result["state"]
        if state == "succeeded" and not self._model_unchanged():
            state = "failed"
            self._manifest["error"] = "staged_model_modified"
        elif state == "succeeded":
            log = self._stderr()
            match = re.search(r"generate: n_ctx = ([0-9]+),", log)
            observed = int(match[1]) if match else None
            self._manifest["observed_context_tokens"] = observed
            self._manifest["performance"] = performance(log)
            if self.gpu:
                error, self._manifest["gpu_offload"] = gpu_offload(log, self.spec["accelerator"]["device"])
                if error is not None:
                    state = "failed"
                    self._manifest["error"] = error
            if state == "succeeded" and observed != self.spec["parameters"]["context_tokens"]:
                state = "failed"
                self._manifest["error"] = "runtime_configuration_mismatch"
        elif state == "failed" and self.gpu:
            # A process that exited before proving a full offload never ran on the GPU
            # (unknown device, backend or driver library load failure).
            error, self._manifest["gpu_offload"] = gpu_offload(self._stderr(), self.spec["accelerator"]["device"])
            if error is not None:
                self._manifest["error"] = error
        self._manifest.update(state=state, process=result, finished_at=_stamp())
        if state != "succeeded":
            try:
                self._remove_runtime()
            except OSError:
                self._manifest.update(error="runner_cleanup_failed",
                                      cleanup_confirmed=False, runtime_retained=True)
                self._save()
                raise PlanError("runner_cleanup_failed") from None
        else:
            self._manifest["runtime_retained"] = True
        self._save()
        return self._manifest

    def _request_stop(self, state):
        with self._lock:
            if self._request is None:
                self._request = state
            process = self._process
        if process is not None:
            if state == "cancelled":
                process.cancel()
            else:
                process.stop()

    def stop(self):
        self._request_stop("stopped")

    def cancel(self):
        self._request_stop("cancelled")

    def logs(self):
        if self.job_dir is None:
            raise PlanError("runner_not_started")
        return {"stdout": self.job_dir / "stdout.log", "stderr": self.job_dir / "stderr.log"}

    def output_path(self):
        """The generated text: llama-completion prints only the answer to stdout."""
        return self.logs()["stdout"]

    def close(self):
        if self._process_started:
            self.cancel()
        if self._process_started or not self._saved:
            self.wait()


def cleanup_run(job_dir):
    """Delete only this finished job's runtime; keep logs and manifest."""
    job_dir = Path(job_dir)
    manifest_path = job_dir / "manifest.json"
    if (job_dir.is_symlink() or not job_dir.is_dir()
            or not job_dir.name.startswith(_JOB_PREFIXES)
            or manifest_path.is_symlink() or not manifest_path.is_file()):
        raise PlanError("invalid_job_directory")
    from .planning_validation import load_json

    manifest = load_json(manifest_path)
    request = manifest.get("request") if isinstance(manifest, dict) else None
    version = request.get("schema_version") if isinstance(request, dict) else None
    kind = REQUEST_KINDS.get(version) if isinstance(version, str) else None
    if (kind is None
            or not job_dir.name.startswith(_JOB_PREFIXES[version in GPU_REQUESTS])
            or manifest.get("schema_version") != kind[1]
            or manifest.get("scope") != kind[0]
            or manifest.get("cleanup_confirmed") is not True
            or manifest.get("state") not in {
                "succeeded", "failed", "timed_out", "stopped", "cancelled", "output_limit"}
            or validate_request(manifest.get("request")) != manifest.get("request_digest")):
        raise PlanError("job_not_finished")
    for name in ("runtime", "model", "staging", "home", "tmp"):
        path = job_dir / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    manifest["runtime_retained"] = False
    manifest["cleaned_at"] = _stamp()
    write_report(manifest, manifest_path, overwrite=True)
