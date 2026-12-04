"""A trusted, local mlx-lm adapter (Apple GPU) for agent-checked MLX job leases; not a sandbox.

One run, in one private ``mlx-run-*`` job directory:

1. the pinned CPython archive is snapshotted, inspected and extracted;
2. every pinned wheel is snapshotted and inspected (metadata, tags, RECORD
   hashes, and that the set is a complete dependency closure), then installed
   into that interpreter by ``pip install --no-index --no-deps --require-hashes``
   from the local files only - no network, no other packages;
3. every model file is hard-linked (or copied) from its verified cache entry,
   fully re-hashed, and its identity pinned until the process exits;
4. ``python -m mlx_lm generate`` runs once on the model directory: the model's
   chat template applied to one user turn (thinking disabled where the template
   supports it), greedy (``--temp 0``), seeded, with ``--max-kv-size`` equal to
   the requested context. The prompt arrives on stdin, never in argv.

mlx-lm reports prompt/generation token counts and rates and its peak memory; it
reports no context size and no load time. A run succeeds only with generated
text whose prompt + generated tokens fit the requested context.
"""

import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from .artifact_files import inspect_file_artifact
from .artifact_io import CHUNK_BYTES, MAX_READ_BYTES, ReadBudget, hash_stream, open_regular
from .cli import write_report
from .cuda_training_contract import is_cuda_training_request
from .mlx_contract import MLX_ADAPTER, MLX_REQUEST_KINDS, is_mlx_request
from .planning_validation import PlanError
from .runner import prompt_format
from .runner_artifacts import _directories, _extract, _snapshot, _stage_model, model_identity
from .runner_contract import check_native_target, validate_request
from .runner_process import ProcessRunner

JOB_PREFIX = "mlx-run-"
SEPARATOR = "=" * 10
_NUMBER = r"([0-9]+(?:\.[0-9]+)?)"
_PROMPT = re.compile(r"^Prompt: ([0-9]+) tokens, " + _NUMBER + r" tokens-per-sec$", re.M)
_GENERATION = re.compile(r"^Generation: ([0-9]+) tokens, " + _NUMBER + r" tokens-per-sec$", re.M)
_PEAK = re.compile(r"^Peak memory: " + _NUMBER + r" GB$", re.M)
# mlx/Metal messages meaning the GPU never became usable for this process.
_METAL_FAILURE = re.compile(r"\[metal::|No Metal device|metallib|MTLCreateSystemDefaultDevice|"
                            r"Unable to load (the )?(default )?Metal", re.I)
# "adapter": the leased adapter files of a chat session (chat_session.MlxChatServer).
_WORK_DIRECTORIES = ("runtime", "wheels", "model", "draft", "adapter", "staging", "home", "tmp")
_TEMPLATE_LIMIT = MAX_READ_BYTES
CONTEXT_NOTE = ("mlx-lm reports no context size: --max-kv-size bounds the KV cache to the requested "
                "context, and prompt + generated tokens are checked against it")


def _stamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _private_text(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def parse_generation(text):
    """(answer text or None, facts) from ``mlx_lm generate`` stdout (verbose mode).

    The answer is what mlx-lm printed between its ``==========`` lines; facts
    are its own ``Prompt:``/``Generation:``/``Peak memory:`` figures (None when
    absent). Load time and layer offload are not reported by mlx-lm.
    """
    facts = dict.fromkeys(("load_ms", "prompt_tokens", "prompt_tokens_per_second", "generated_tokens",
                           "generation_tokens_per_second", "offloaded_layers", "total_layers",
                           "peak_memory_gb"))
    answer = None
    end = text.rfind("\n" + SEPARATOR + "\n")
    if text.startswith(SEPARATOR + "\n") and end >= len(SEPARATOR):
        answer = text[len(SEPARATOR) + 1:end]
    stats = text[end:] if end >= 0 else ""
    prompt, generation, peak = _PROMPT.findall(stats), _GENERATION.findall(stats), _PEAK.findall(stats)
    if prompt:
        facts.update(prompt_tokens=int(prompt[-1][0]), prompt_tokens_per_second=float(prompt[-1][1]))
    if generation:
        facts.update(generated_tokens=int(generation[-1][0]),
                     generation_tokens_per_second=float(generation[-1][1]))
    if peak:
        facts["peak_memory_gb"] = float(peak[-1])
    return answer, facts


def _read_text(path):
    with open_regular(path, ReadBudget(_TEMPLATE_LIMIT)) as stream:
        return stream.read(_TEMPLATE_LIMIT).decode("utf-8")


def chat_format(model_dir):
    """How mlx-lm sends the prompt: the tokenizer's chat template if the model ships one.

    Same rule as the llama.cpp path (runner.prompt_format): a template that
    implements a thinking switch is run with ``enable_thinking`` false.
    """
    model_dir = Path(model_dir)
    templates = []
    config = model_dir / "tokenizer_config.json"
    if config.is_file():
        value = json.loads(_read_text(config)).get("chat_template")
        if isinstance(value, str):
            templates.append(value)
        elif isinstance(value, list):
            templates.extend(item["template"] for item in value
                             if isinstance(item, dict) and isinstance(item.get("template"), str))
    for name in ("chat_template.jinja", "chat_template.json"):
        path = model_dir / name
        if path.is_file():
            text = _read_text(path)
            if name.endswith(".json"):
                text = json.loads(text).get("chat_template")
            if isinstance(text, str):
                templates.append(text)
    return prompt_format("\n".join(templates) or None)


def _zip_payload(path):
    """Uncompressed regular-file bytes a wheel's central directory declares."""
    with zipfile.ZipFile(path) as archive:
        return sum(item.file_size for item in archive.infolist() if not item.is_dir())


def _stage_files(directory, sources, files):
    """Link (or copy) each verified cache file into ``directory``, re-hash it and pin its identity."""
    identities, methods, read = [], set(), 0
    for source, item in zip(sources, files):
        parent = item["path"].rpartition("/")[0]
        if parent:
            _directories(directory, parent)
        destination = directory / item["path"]
        file_budget = ReadBudget(2 * item["size_bytes"] + CHUNK_BYTES)
        methods.add(_stage_model(source, destination, {"download_bytes": item["size_bytes"]}, file_budget))
        pinned = model_identity(destination)
        with open_regular(destination, file_budget) as stream:
            checksum, size = hash_stream(stream)
        if size != item["size_bytes"]:
            raise PlanError("artifact_size_mismatch")
        if checksum != item["checksum"]:
            raise PlanError("artifact_checksum_mismatch")
        if model_identity(destination) != pinned:
            raise PlanError("artifact_changed")
        identities.append((destination, pinned))
        read += file_budget.consumed
    return identities, methods, read


def stage_mlx(spec, runtime_path, wheel_paths, model_paths, job_dir, draft_paths=()):
    """Stage verified bytes for one MLX run into the private, empty ``job_dir``.

    Returns the interpreter, the wheel files (named as published, as pip
    requires), the model directory (and the speculative draft model directory,
    else None) and each staged model file's pinned identity (in-process only).
    Measurement facts are path-free. On failure only this call's directories
    are removed (``runner_staging_cleanup_failed`` if not).
    """
    if is_cuda_training_request(spec):
        validate_request(spec)
    created = []
    try:
        wheels, files = spec["runtime_extras"], spec["model"]["files"]
        draft_files = spec["speculative"]["draft"]["files"] if "speculative" in spec else []
        if (len(wheel_paths) != len(wheels) or len(model_paths) != len(files)
                or len(draft_paths) != len(draft_files)):
            raise PlanError("runtime_extra_paths_mismatch")
        job = Path(job_dir)
        info = job.lstat()
        if (not job.is_dir() or job.is_symlink() or info.st_mode & 0o077
                or (hasattr(os, "getuid") and info.st_uid != os.getuid()) or any(job.iterdir())):
            raise PlanError("runner_job_directory_not_private_empty")
        for name in ("runtime", "wheels", "model", "staging"):
            (job / name).mkdir(mode=0o700)
            created.append(job / name)
        runtime_dir, wheel_dir, model_dir, staging = created
        runtime = spec["runtime_artifact"]
        # Snapshot + hash + inspection + extraction passes, bounded like runner_artifacts._budget.
        budget = ReadBudget(6 * runtime["download_bytes"] + 4 * runtime["installed_bytes"] + 16 * CHUNK_BYTES)
        snapshot = staging / "runtime.archive"
        _snapshot(runtime_path, snapshot, runtime, budget)
        measurements = {"runtime": inspect_file_artifact(
            runtime, snapshot, model_layout=None, runtime_environment=spec["runtime_environment"],
            artifacts=[runtime], budget=budget, **(
                {"linux_native": True, "archive_entry_limit": 8192, "cuda_training_python": True}
                if is_cuda_training_request(spec) else {}))}
        _extract(snapshot, runtime_dir, runtime, budget, **(
            {"archive_entry_limit": 8192, "cuda_training_python": True} if is_cuda_training_request(spec) else {}))
        read = budget.consumed
        staged_wheels, checks = [], []
        native_measurements = [measurements["runtime"]]
        for source, wheel in zip(wheel_paths, wheels):
            destination = wheel_dir / unquote(wheel["source"].rsplit("/", 1)[-1])
            copy_budget = ReadBudget(wheel["download_bytes"])
            _snapshot(source, destination, wheel, copy_budget)
            payload = _zip_payload(destination)
            if is_cuda_training_request(spec) and payload != wheel["installed_bytes"]:
                raise PlanError("artifact_installed_size_mismatch")
            # The pinned unit is the wheel file; its installed size is what its zip declares.
            wheel_budget = ReadBudget(2 * wheel["download_bytes"] + 4 * payload + 16 * CHUNK_BYTES)
            facts = inspect_file_artifact(
                dict(wheel, installed_bytes=payload), destination, model_layout=None,
                runtime_environment=spec["python_environment"], artifacts=wheels, budget=wheel_budget,
                wheel_closure=True, **({"archive_entry_limit": 32768, "cuda_training_wheels": True}
                                      if is_cuda_training_request(spec) else {}))
            checks.append(facts["checks"])
            native_measurements.append(facts)
            staged_wheels.append(destination)
            read += copy_budget.consumed + wheel_budget.consumed
        if is_cuda_training_request(spec):
            from .artifact_files import verify_linux_native_closure

            verify_linux_native_closure(native_measurements, spec["python_environment"]["python_version"],
                                        runtime["architecture"])
        measurements["wheels"] = {"count": len(staged_wheels),
                                  "checks": sorted({check for item in checks for check in item})}
        identities, methods, model_read = _stage_files(model_dir, model_paths, files)
        read += model_read
        measurements["model"] = {"file_count": len(files), "size_bytes": spec["model"]["size_bytes"],
                                 "checks": ["model_file_sha256_verified", "model_file_size_verified",
                                            "model_manifest_checksum_verified"]}
        draft_dir = None
        if draft_files:
            draft_dir = job / "draft"
            draft_dir.mkdir(mode=0o700)
            created.append(draft_dir)
            draft_identities, draft_methods, draft_read = _stage_files(draft_dir, draft_paths, draft_files)
            identities += draft_identities
            methods |= draft_methods
            read += draft_read
            measurements["draft_model"] = {
                "file_count": len(draft_files), "size_bytes": spec["speculative"]["draft"]["size_bytes"],
                "checks": ["model_file_sha256_verified", "model_file_size_verified",
                           "model_manifest_checksum_verified", "draft_tokenizer_files_match_target"]}
        measurements["model_staging"] = "hard_link" if methods == {"hard_link"} else "copy"
        shutil.rmtree(staging)
        measurements["read_bytes"] = read
        return {"python": runtime_dir / spec["runtime_environment"]["entrypoint"], "wheels": staged_wheels,
                "model": model_dir, "draft": draft_dir, "model_identities": identities,
                "measurements": measurements}
    except BaseException as error:
        cleanup_failed = False
        for directory in reversed(created):
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                cleanup_failed = True
        if cleanup_failed:
            raise PlanError("runner_staging_cleanup_failed") from None
        if isinstance(error, PlanError):
            raise
        if isinstance(error, (OSError, zipfile.BadZipFile, UnicodeError, ValueError, EOFError)):
            raise PlanError("runner_artifact_staging_failed") from None
        raise


class MlxRunner:
    """start/wait/stop/cancel/logs contract for one pinned mlx-lm run (single use).

    Mirrors runner.LlamaRunner: validated digest approval, private job
    directory, a manifest rewritten at every state change, model identity
    re-checked just before launch and after exit, and the runtime removed on
    any failure. ``output_path()`` holds the answer text (empty unless the run
    produced one); the raw process logs stay in ``logs()``. A request with
    ``speculative`` also stages its draft model (``draft_paths``) and passes
    ``--draft-model``/``--num-draft-tokens``: greedy speculative decoding, whose
    output equals the target model's own greedy output.
    """

    _accepts_request = staticmethod(is_mlx_request)

    def __init__(self, spec, runtime_path, wheel_paths, model_paths, workspace, *, approved_digest,
                 draft_paths=()):
        digest = validate_request(spec)
        if not self._accepts_request(spec) or "session" in spec:
            # A chat session is served by chat_session.MlxChatServer, never as one generation.
            raise PlanError("invalid_runner_request")
        if approved_digest != digest:
            raise PlanError("development_approval_mismatch")
        self.spec = json.loads(json.dumps(spec))
        self.target = check_native_target(self.spec)
        self.digest = digest
        self.runtime_path = Path(runtime_path)
        self.wheel_paths = [Path(path) for path in wheel_paths]
        self.model_paths = [Path(path) for path in model_paths]
        self.draft_paths = [Path(path) for path in draft_paths]
        draft = self.spec.get("speculative")
        if (len(self.wheel_paths) != len(self.spec["runtime_extras"])
                or len(self.model_paths) != len(self.spec["model"]["files"])
                or len(self.draft_paths) != (len(draft["draft"]["files"]) if draft else 0)):
            raise PlanError("runtime_extra_paths_mismatch")
        self.workspace = Path(workspace)
        self.job_dir = None
        self._process = None
        self._process_started = False
        self._started = False
        self._request = None
        self._lock = threading.RLock()
        self._manifest = None
        self._identities = ()
        self._saved = True

    def _save(self):
        self._saved = False
        write_report(self._manifest, self.job_dir / "manifest.json", overwrite=True)
        self._saved = True

    def _model_unchanged(self):
        try:
            return all(model_identity(path) == pinned for path, pinned in self._identities)
        except OSError:
            return False

    def _environment(self):
        home = self.job_dir / "home"
        # No inherited credentials, proxies, loader injection, Python or Hugging Face settings.
        return {"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(self.job_dir / "tmp"), "LANG": "C",
                "XDG_CACHE_HOME": str(home / ".cache"), "HF_HOME": str(home / ".cache" / "huggingface"),
                "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "TOKENIZERS_PARALLELISM": "false"}

    def _launch(self, process):
        with self._lock:
            self._process = process
            requested = self._request
        if requested == "cancelled":
            process.cancel()
        elif requested == "stopped":
            process.stop()
        process.start()
        self._process_started = True
        return requested

    def _finish_early(self, state):
        self._remove_runtime()
        self._manifest.update(state=state, finished_at=_stamp())
        self._save()
        return self

    def start(self):
        if self._started:
            raise PlanError("runner_already_started")
        self._started = True
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise PlanError("invalid_workspace")
        p = self.spec["parameters"]
        runtime, wheels = self.spec["runtime_artifact"], self.spec["runtime_extras"]
        # Snapshot + extraction, wheel snapshots and an installed site-packages bounded at 4x the
        # wheels (the pinned closure unpacks to ~3.2x); model files are linked when possible.
        required = runtime["download_bytes"] + runtime["installed_bytes"]
        required += sum(5 * wheel["download_bytes"] for wheel in wheels)
        required += 2 * p["log_limit_bytes"] + 1024 * 1024
        if shutil.disk_usage(self.workspace).free < required:
            raise PlanError("insufficient_workspace")
        self.job_dir = Path(tempfile.mkdtemp(prefix=JOB_PREFIX, dir=self.workspace)).resolve()
        scope, schema_version, authorization = MLX_REQUEST_KINDS[self.spec["schema_version"]]
        self._manifest = {
            "schema_version": schema_version, "adapter": MLX_ADAPTER, "scope": scope,
            "request_digest": self.digest, "authorization": authorization,
            "server_consent_verified": False, "hardware_report_updated": False,
            "target": {"os": self.target[0], "architecture": self.target[1], "backend": "mlx"},
            "request": self.spec, "started_at": _stamp(), "finished_at": None,
            "state": "preparing", "error": None, "install": None, "process": None,
            "artifacts": None, "runtime_retained": False, "cleanup_confirmed": True,
            "logs": {"stdout": "stdout.log", "stderr": "stderr.log",
                     "install_stdout": "install-stdout.log", "install_stderr": "install-stderr.log",
                     "output": "output.txt"},
            "speculative": None if "speculative" not in self.spec else {
                "draft_model": self.spec["speculative"]["draft"]["name"],
                "num_draft_tokens": self.spec["speculative"]["num_draft_tokens"]},
        }
        try:
            with self._lock:
                requested = self._request
            if requested:
                self._manifest.update(state=requested, finished_at=_stamp())
                self._save()
                return self
            staged = stage_mlx(self.spec, self.runtime_path, self.wheel_paths, self.model_paths, self.job_dir,
                               self.draft_paths)
            self._manifest["artifacts"] = staged["measurements"]
            self._identities = staged["model_identities"]
            for name in ("home", "tmp"):
                (self.job_dir / name).mkdir(mode=0o700)
            _private_text(self.job_dir / "prompt.txt", p["prompt"])
            _private_text(self.job_dir / "requirements.txt", "".join(
                "{} --hash=sha256:{}\n".format(path, wheel["checksum"].removeprefix("sha256:"))
                for path, wheel in zip(staged["wheels"], wheels)))
            try:
                fmt = chat_format(staged["model"])
            except (ValueError, UnicodeError, OSError, PlanError):
                raise PlanError("model_metadata_invalid") from None
            self._manifest["prompt_format"] = fmt
            python = str(staged["python"])
            installer = ProcessRunner(
                [python, "-I", "-m", "pip", "install", "--isolated", "--no-index", "--no-deps",
                 "--require-hashes", "--only-binary", ":all:", "--no-cache-dir", "--disable-pip-version-check",
                 "--no-warn-script-location", "--no-input", "--progress-bar", "off",
                 "-r", str(self.job_dir / "requirements.txt")],
                self.job_dir, self._environment(), timeout_seconds=p["timeout_seconds"],
                log_limit_bytes=p["log_limit_bytes"], log_prefix="install-")
            self._manifest["state"] = "installing"
            self._save()
            if self._launch(installer):
                installer.wait()
                return self._finish_early(self._request)
            installed = installer.wait()
            self._manifest["install"] = installed
            with self._lock:
                requested = self._request
            if installed["state"] in ("stopped", "cancelled") or requested:
                return self._finish_early(requested or installed["state"])
            if installed["state"] != "succeeded":
                raise PlanError("runtime_install_failed")
            self._process_started = False
            argv = [python, "-I", "-m", "mlx_lm", "generate", "--model", str(staged["model"]),
                    "--prompt", "-", "--max-tokens", str(p["max_tokens"]), "--temp", "0",
                    "--seed", str(p["seed"]), "--max-kv-size", str(p["context_tokens"])]
            if fmt["thinking"] == "disabled":
                argv += ["--chat-template-config", json.dumps({"enable_thinking": False})]
            if staged["draft"] is not None:
                argv += ["--draft-model", str(staged["draft"]),
                         "--num-draft-tokens", str(self.spec["speculative"]["num_draft_tokens"])]
            process = ProcessRunner(argv, self.job_dir, self._environment(),
                                    timeout_seconds=p["timeout_seconds"], log_limit_bytes=p["log_limit_bytes"],
                                    stdin_path=self.job_dir / "prompt.txt")
            if not self._model_unchanged():
                raise PlanError("staged_model_modified")
            self._launch(process)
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
        for name in _WORK_DIRECTORIES:
            path = self.job_dir / name
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)

    def _conclude(self, state):
        """(state, error) of a finished generate process; records performance and the answer."""
        stdout = self.logs()["stdout"].read_text(encoding="utf-8", errors="replace")
        answer, facts = parse_generation(stdout)
        _private_text(self.job_dir / "output.txt", answer or "")
        if state == "failed":
            stderr = self.logs()["stderr"].read_text(encoding="utf-8", errors="replace")
            return state, "gpu_unavailable" if _METAL_FAILURE.search(stderr) else None
        if state != "succeeded":
            return state, None
        if not self._model_unchanged():
            return "failed", "staged_model_modified"
        self._manifest["performance"] = facts
        context = self.spec["parameters"]["context_tokens"]
        self._manifest["observed_context_tokens"] = None
        self._manifest["context"] = {"requested_tokens": context, "max_kv_size": context,
                                     "observed_tokens": None, "note": CONTEXT_NOTE}
        if not answer or facts["generated_tokens"] is None or facts["prompt_tokens"] is None:
            return "failed", "generation_missing"
        if facts["prompt_tokens"] + facts["generated_tokens"] > context:
            return "failed", "runtime_configuration_mismatch"
        return "succeeded", None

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
        try:
            state, error = self._conclude(result["state"])
        except OSError:
            state, error = "failed", "runner_io_failed"
        if error is not None:
            self._manifest["error"] = error
        self._manifest.update(state=state, process=result, finished_at=_stamp())
        if state != "succeeded":
            try:
                self._remove_runtime()
            except OSError:
                self._manifest.update(error="runner_cleanup_failed", cleanup_confirmed=False,
                                      runtime_retained=True)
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
        """The generated answer text (mlx-lm's own separators and statistics removed)."""
        if self.job_dir is None:
            raise PlanError("runner_not_started")
        return self.job_dir / "output.txt"

    def close(self):
        if self._process_started:
            self.cancel()
        if self._process_started or not self._saved:
            self.wait()


def cleanup_mlx_run(job_dir):
    """Delete only this finished MLX job's runtime, wheels and model links; keep logs and manifest."""
    job_dir = Path(job_dir)
    manifest_path = job_dir / "manifest.json"
    if (job_dir.is_symlink() or not job_dir.is_dir() or not job_dir.name.startswith(JOB_PREFIX)
            or manifest_path.is_symlink() or not manifest_path.is_file()):
        raise PlanError("invalid_job_directory")
    from .planning_validation import load_json

    manifest = load_json(manifest_path)
    request = manifest.get("request") if isinstance(manifest, dict) else None
    kind = MLX_REQUEST_KINDS.get(request.get("schema_version")) if isinstance(request, dict) else None
    if (kind is None or manifest.get("schema_version") != kind[1] or manifest.get("scope") != kind[0]
            or manifest.get("cleanup_confirmed") is not True
            or manifest.get("state") not in {"succeeded", "failed", "timed_out", "stopped", "cancelled",
                                             "output_limit"}
            or validate_request(request) != manifest.get("request_digest")):
        raise PlanError("job_not_finished")
    for name in _WORK_DIRECTORIES:
        path = job_dir / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    manifest["runtime_retained"] = False
    manifest["cleaned_at"] = _stamp()
    write_report(manifest, manifest_path, overwrite=True)
