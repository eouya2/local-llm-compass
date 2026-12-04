"""C3 chat sessions: the leased runtime stays loaded as a loopback server for one conversation.

A chat request (``session`` in the runner request) is staged exactly like a single
generation (same pinned bytes, re-hashes and identity pins, draft tokenizer check)
and then served:

* llama.cpp (CPU, Metal, CUDA, Vulkan): ``llama-server`` from the leased archive, with
  the speculative draft when leased, on 127.0.0.1 with a port it picks itself and a
  private API key file. Before the first turn its log must prove the requested
  per-slot context and, on a GPU, a full offload of the target (and draft).
* MLX: ``mlx_lm.server`` (mlx-lm 0.32.2) from the leased interpreter. That server has
  no API key and no ephemeral-port report, so it is started through a small wrapper
  (``MLX_SERVER_WRAPPER``) that binds port 0 on 127.0.0.1, logs the bound port, and
  requires the same bearer key on every endpoint except ``/health``; it adds
  ``/compass/token-count``, that applies the chat template exactly as the server does and
  returns the token count, and ``/compass/draft-stats``, the process's cumulative drafted
  and accepted speculative tokens (counted around mlx-lm's own speculative generator).
  A one-token warm-up loads the model (and proves the GPU) before the first turn.

Each turn sends the answered history plus the new user message to
``/v1/chat/completions`` with thinking disabled and the Qwen3 model card's
non-thinking sampling (temperature 0.7, top_p 0.8, top_k 20, min_p 0). The oldest
history turns are dropped until the templated prompt plus ``max_tokens`` fits the
requested context (counted by the runtime's own tokenizer). Rates are the runtime's
own (llama-server ``timings``) or, for MLX, timed by the agent from the token stream.
Content is owner data: it is never written to the manifest, events or uploaded logs.
"""

import hashlib
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .cli import write_report
from .gguf_metadata import chat_template
from .mlx_contract import MLX_REQUEST_KINDS, MLX_SERVER_ADAPTER, is_mlx_request
from .mlx_runner import _METAL_FAILURE, JOB_PREFIX as MLX_JOB_PREFIX, _WORK_DIRECTORIES, chat_format, stage_mlx
from .planning_validation import PlanError
from .runner import (
    _JOB_PREFIXES, _NO_THINK, _SLOT_CONTEXT, SERVER_EXIT_GRACE_SECONDS, await_server, check_draft_tokenizer,
    device_arguments, draft_device_arguments, gpu_offload, job_environment, prompt_format, server_answer,
    server_offload,
)
from .runner_artifacts import model_identity, stage_artifacts
from .runner_contract import (
    REQUEST_KINDS, check_native_target, is_chat_request, is_gpu_request, runtime_archives, validate_request,
)
from .runner_process import ProcessRunner

# Qwen3 model card, non-thinking mode ("Best Practices"): Temperature=0.7, TopP=0.8, TopK=20, MinP=0.
# Only the fallback: a lease that carries the model's own `generation_defaults` uses those instead.
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0}
_FALLBACK_SOURCE = "preset (Qwen3 card, non-thinking)"


def sampling_of(spec):
    """(sampling dict, source text) for one lease: the model's own recommendation when present."""
    defaults = spec.get("generation_defaults")
    if isinstance(defaults, dict) and defaults.get("temperature") is not None \
            and defaults.get("top_p") is not None:
        numbers = {key: defaults[key] for key in ("temperature", "top_p", "top_k", "min_p",
                                                 "repetition_penalty", "presence_penalty")
                   if defaults.get(key) is not None}
        return {"top_k": 0, "min_p": 0.0, **numbers}, f"model ({defaults.get('source')})"
    return dict(SAMPLING), _FALLBACK_SOURCE
# A whole session's server logs (one model load plus every turn); not owner content.
CHAT_LOG_LIMIT_BYTES = 16 * 1024 * 1024
MAX_REPLY_CHARS = 32000
_RESPONSE_BYTES = 4 * 1024 * 1024
_WARMUP = [{"role": "user", "content": "Hi"}]

MLX_SERVER_WRAPPER = r'''
import hmac, importlib, json, os, signal, sys, threading
from http.server import ThreadingHTTPServer
from mlx_lm import server

KEY = open(os.environ["COMPASS_API_KEY_FILE"], encoding="utf-8").read().strip()
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
DRAFT_STATS = {"drafted": 0, "accepted": 0}
DRAFT_LOCK = threading.Lock()
# The package re-exports a function named generate: patch the module stream_generate looks the generator up in.
generate = importlib.import_module("mlx_lm.generate")
speculative_generate_step = generate.speculative_generate_step


def counted_speculative_generate_step(*args, num_draft_tokens=2, max_tokens=256, **kwargs):
    # Each verification step drafts min(max_tokens - produced, num_draft_tokens) tokens before its first
    # yield; the step ends with the target's own (from_draft=False) token.
    source = speculative_generate_step(*args, num_draft_tokens=num_draft_tokens, max_tokens=max_tokens, **kwargs)
    produced, step_start = 0, True
    try:
        for token, logprobs, from_draft in source:
            with DRAFT_LOCK:
                if step_start:
                    DRAFT_STATS["drafted"] += max(0, min(max_tokens - produced, num_draft_tokens))
                if from_draft:
                    DRAFT_STATS["accepted"] += 1
            produced += 1
            step_start = not from_draft
            yield token, logprobs, from_draft
    finally:
        source.close()


generate.speculative_generate_step = counted_speculative_generate_step


class Handler(server.APIHandler):
    def log_message(self, *args):
        pass

    def _authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + KEY)

    def _send(self, status, data=b""):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self._send(401)

    def do_GET(self):
        if self.path == "/health":
            return super().do_GET()
        if not self._authorized():
            return self._send(401)
        if self.path != "/compass/draft-stats":
            return super().do_GET()
        with DRAFT_LOCK:
            stats = dict(DRAFT_STATS)
        self._send(200, json.dumps(stats).encode())

    def do_POST(self):
        if not self._authorized():
            return self._send(401)
        if self.path != "/compass/token-count":
            return super().do_POST()
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            provider = self.response_generator.model_provider
            if provider.tokenizer is None:
                raise RuntimeError("model not loaded")
            arguments = dict(provider.cli_args.chat_template_args or {})
            arguments.update(body.get("chat_template_kwargs") or {})
            tokens = provider.tokenizer.apply_chat_template(body["messages"], add_generation_prompt=True,
                                                            tokenize=True, **arguments)
            self._send(200, json.dumps({"tokens": len(tokens)}).encode())
        except Exception:
            self._send(400, b'{"error":"count_failed"}')


def run_http_server(host, port, response_generator, *args, **kwargs):
    httpd = ThreadingHTTPServer((host, port), lambda *a, **k: Handler(response_generator, *a, **k))
    print("listening on http://%s:%d " % (host, httpd.server_address[1]), file=sys.stderr, flush=True)
    httpd.serve_forever()


server._run_http_server = run_http_server
sys.argv = ["mlx_lm.server", *sys.argv[1:]]
server.main()
'''


class ChatTurnFailed(Exception):
    """This turn got no answer; the server is still serving (``code`` is fixed text)."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class ChatServerFailed(Exception):
    """The server can no longer answer (exited, hung past the reply timeout, or unusable)."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _HttpStatus(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(status)


@dataclass
class Turn:
    """One answered turn: the text, C3 ``performance`` (or None) and content-free counters."""

    text: str
    performance: dict | None
    prompt_tokens: int | None = None
    generated_tokens: int | None = None
    draft_tokens: int | None = None
    draft_accepted_tokens: int | None = None
    dropped_history: int = 0


@dataclass
class ChatStats:
    """Content-free session summary for the uploaded logs."""

    answered: int = 0
    failed: int = 0
    dropped_history: int = 0
    ended_by: str | None = None
    generation_rates: list = field(default_factory=list)
    prompt_rates: list = field(default_factory=list)
    prompt_tokens: int = 0
    generated_tokens: int = 0
    draft_tokens: int = 0
    draft_accepted_tokens: int = 0

    def record(self, turn):
        self.answered += 1
        self.dropped_history += turn.dropped_history
        if turn.performance is not None:
            self.generation_rates.append(turn.performance["generation_tokens_per_second"])
            if turn.performance["prompt_tokens_per_second"] is not None:
                self.prompt_rates.append(turn.performance["prompt_tokens_per_second"])
        self.prompt_tokens += turn.prompt_tokens or 0
        self.generated_tokens += turn.generated_tokens or 0
        self.draft_tokens += turn.draft_tokens or 0
        self.draft_accepted_tokens += turn.draft_accepted_tokens or 0

    def performance(self):
        """Facts for job_worker.performance_line: totals and per-reply mean rates (None = unknown)."""
        def mean(values):
            return sum(values) / len(values) if values else None

        return {"load_ms": None, "prompt_tokens": self.prompt_tokens if self.answered else None,
                "prompt_tokens_per_second": mean(self.prompt_rates),
                "generated_tokens": self.generated_tokens if self.answered else None,
                "generation_tokens_per_second": mean(self.generation_rates)}


def _rate(tokens, seconds):
    if type(tokens) is not int or tokens <= 0 or not isinstance(seconds, (int, float)) or seconds <= 0:
        return None
    return float(tokens) / float(seconds)


def _performance(generation, prompt, generated):
    """C3 ChatMessage ``performance``, or None without a usable generation rate."""
    if not isinstance(generation, float) or not math.isfinite(generation) or generation < 0:
        return None
    if not isinstance(prompt, float) or not math.isfinite(prompt) or prompt < 0:
        prompt = None
    return {"generation_tokens_per_second": round(generation, 2),
            "prompt_tokens_per_second": None if prompt is None else round(prompt, 2),
            "generated_tokens": generated if type(generated) is int and generated >= 0 else 0}


def _stamp():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _private_text(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _clean(text):
    """The answer without an (empty) reasoning block a template may still open with."""
    text = re.sub(r"\A\s*<think>.*?</think>", "", text, flags=re.S) if text.lstrip().startswith("<think>") else text
    return text.strip()[:MAX_REPLY_CHARS]


class _ChatServer:
    """start / ready / reply / finish / wait / stop / cancel / close for one chat session (single use).

    Mirrors the one-shot runners: digest approval, a private job directory whose prefix and
    manifest kind ``cleanup_run``/``cleanup_mlx_run`` accept, the staged models' identities
    re-checked before launch and after exit, and the runtime removed on any failure.
    ``timeout_seconds`` bounds model load (``ready``) and each reply; the process itself is
    bounded by ``session.max_session_seconds`` plus that load time.
    """

    prefix = None
    adapter = None

    def __init__(self, spec, workspace, approved_digest):
        digest = validate_request(spec)
        if not is_chat_request(spec):
            raise PlanError("invalid_runner_request")
        if approved_digest != digest:
            raise PlanError("development_approval_mismatch")
        self.spec = json.loads(json.dumps(spec))
        self.sampling, self.sampling_source = sampling_of(self.spec)
        self.target = check_native_target(self.spec)
        self.digest = digest
        self.workspace = Path(workspace)
        self.job_dir = None
        self.port = None
        self._key = None
        self._process = None
        self._process_started = False
        self._started = False
        self._request = None
        self._error = None
        self._lock = threading.RLock()
        self._manifest = None
        self._identities = ()
        self._saved = True
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # --- lifecycle ---------------------------------------------------------------------------

    def _save(self):
        self._saved = False
        write_report(self._manifest, self.job_dir / "manifest.json", overwrite=True)
        self._saved = True

    def _model_unchanged(self):
        try:
            return all(model_identity(path) == pinned for path, pinned in self._identities)
        except OSError:
            return False

    def _required_bytes(self):
        raise NotImplementedError

    def _kind(self):
        raise NotImplementedError

    def _prepare(self):
        """Stage and return (argv, environment) of the server; may run the MLX installer."""
        raise NotImplementedError

    def _process_limit(self):
        session, p = self.spec["session"], self.spec["parameters"]
        return session["max_session_seconds"] + p["timeout_seconds"] + SERVER_EXIT_GRACE_SECONDS

    def _launch(self, process):
        """Run ``process`` unless a stop was requested first; True when it was."""
        with self._lock:
            self._process = process
            requested = self._request
        if requested == "cancelled":
            process.cancel()
        elif requested == "stopped":
            process.stop()
        process.start()
        self._process_started = True
        return requested is not None

    def start(self):
        if self._started:
            raise PlanError("runner_already_started")
        self._started = True
        if not self.workspace.is_dir() or self.workspace.is_symlink():
            raise PlanError("invalid_workspace")
        if shutil.disk_usage(self.workspace).free < self._required_bytes():
            raise PlanError("insufficient_workspace")
        self.job_dir = Path(tempfile.mkdtemp(prefix=self.prefix, dir=self.workspace)).resolve()
        scope, schema_version, authorization = self._kind()
        session = self.spec["session"]
        self._manifest = {
            "schema_version": schema_version, "adapter": self.adapter, "scope": scope,
            "request_digest": self.digest, "authorization": authorization,
            "server_consent_verified": False, "hardware_report_updated": False,
            "target": {"os": self.target[0], "architecture": self.target[1], "backend": self.backend},
            "request": self.spec, "started_at": _stamp(), "finished_at": None,
            "state": "preparing", "error": None, "process": None,
            "artifacts": None, "runtime_retained": False, "cleanup_confirmed": True,
            "logs": {"stdout": "stdout.log", "stderr": "stderr.log"},
            "session": {"mode": "chat", "idle_timeout_seconds": session["idle_timeout_seconds"],
                        "max_session_seconds": session["max_session_seconds"], "sampling": self.sampling,
                        "sampling_source": self.sampling_source,
                        "endpoint": "/v1/chat/completions", "content_recorded": False},
        }
        try:
            with self._lock:
                requested = self._request
            if requested:
                self._manifest.update(state=requested, finished_at=_stamp())
                self._save()
                return self
            argv, environment = self._prepare()
            if self._manifest["finished_at"] is not None:
                return self
            process = ProcessRunner(argv, self.job_dir, environment, timeout_seconds=self._process_limit(),
                                    log_limit_bytes=CHAT_LOG_LIMIT_BYTES)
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

    def _fail(self, code):
        """Record why the session cannot continue and ask the server to exit."""
        with self._lock:
            if self._error is None:
                self._error = code
        self.finish()

    def ready(self, stop=None):
        """True once the server answers and its checks pass; False otherwise (see wait())."""
        if self._manifest is None or self._manifest["finished_at"] is not None or not self._process_started:
            return False
        deadline = time.monotonic() + self.spec["parameters"]["timeout_seconds"]
        port = await_server(self._process, self._stderr, deadline, self._opener, stop=stop)
        if port is None:
            if not self._process.finished() and time.monotonic() >= deadline:
                self._fail("chat_server_not_ready")
            return False
        self.port = port
        error = self._check_ready(deadline)
        if error is not None:
            self._fail(error)
            return False
        self._manifest["state"] = "serving"
        self._save()
        return True

    def finish(self):
        """End a serving server: SIGTERM, then its own exit status decides (see ProcessRunner.finish)."""
        with self._lock:
            process = self._process if self._process_started else None
        if process is not None:
            process.finish(SERVER_EXIT_GRACE_SECONDS)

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

    def _remove_runtime(self):
        for name in self.work_directories:
            path = self.job_dir / name
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)

    def _stderr(self):
        return self.logs()["stderr"].read_text(encoding="utf-8", errors="replace")

    def _failure(self):
        """Fixed error of a server that exited on its own, from its log (or None)."""
        return None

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
        state, error = result["state"], None
        with self._lock:
            recorded = self._error
        if state == "succeeded" and not self._model_unchanged():
            state, error = "failed", "staged_model_modified"
        elif recorded is not None and state in ("succeeded", "failed"):
            state, error = "failed", recorded
        elif state == "failed":
            try:
                error = self._failure()
            except OSError:
                error = None
        self._manifest.update(state=state, error=error, process=result, finished_at=_stamp())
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

    def logs(self):
        if self.job_dir is None:
            raise PlanError("runner_not_started")
        return {"stdout": self.job_dir / "stdout.log", "stderr": self.job_dir / "stderr.log"}

    def close(self):
        if self._process_started:
            self.cancel()
        if self._process_started or not self._saved:
            self.wait()

    # --- turns -------------------------------------------------------------------------------

    def _exchange(self, path, data, timeout):
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data, method="GET" if data is None else "POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self._key})
        try:
            with self._opener.open(request, timeout=max(1.0, timeout)) as reply:
                raw = reply.read(_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            error.close()
            raise _HttpStatus(error.code) from None
        if len(raw) > _RESPONSE_BYTES:
            raise ValueError("response_too_large")
        return json.loads(raw)

    def _post(self, path, body, timeout):
        return self._exchange(path, json.dumps(body).encode("utf-8"), timeout)

    def _get(self, path, timeout):
        return self._exchange(path, None, timeout)

    def _thinking(self):
        """(system messages, request kwargs) that turn the template's thinking switch off."""
        fmt = self._manifest.get("prompt_format") or {}
        if fmt.get("thinking") != "disabled":
            return [], {}
        if self._thinking_control == "chat_template_kwargs":
            return [], {"chat_template_kwargs": {"enable_thinking": False}}
        return [{"role": "system", "content": _NO_THINK}], {}

    def _count(self, messages, extra, deadline):
        raise NotImplementedError

    def _generate(self, messages, max_tokens, extra, deadline):
        raise NotImplementedError

    def _guarded(self, call, deadline):
        """Run one HTTP exchange; map runtime/transport failures to turn or server failures."""
        try:
            return call()
        except _HttpStatus:
            if self._process.finished():
                raise ChatServerFailed("chat_server_exited") from None
            raise ChatTurnFailed("runtime_rejected_request") from None
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            if self._process.finished():
                raise ChatServerFailed("chat_server_exited") from None
            if time.monotonic() >= deadline:
                self._fail("chat_reply_timeout")
                raise ChatServerFailed("chat_reply_timeout") from None
            raise ChatTurnFailed("runtime_response_invalid") from None

    def reply(self, history, content, max_tokens):
        """Answer ``content`` after ``history`` ([{role, content}], oldest first); returns a Turn.

        Oldest history turns are dropped until the prompt plus ``max_tokens`` fits the context.
        """
        if self.port is None or self._process.finished():
            raise ChatServerFailed("chat_server_exited")
        if not self._model_unchanged():
            self._fail("staged_model_modified")
            raise ChatServerFailed("staged_model_modified")
        deadline = time.monotonic() + self.spec["parameters"]["timeout_seconds"]
        context = self.spec["parameters"]["context_tokens"]
        system, extra = self._thinking()
        history, dropped = list(history), 0
        while True:
            messages = [*system, *history, {"role": "user", "content": content}]
            tokens = self._guarded(lambda: self._count(messages, extra, deadline), deadline)
            if tokens + max_tokens <= context:
                break
            if not history:
                raise ChatTurnFailed("message_exceeds_context")
            history.pop(0)
            dropped += 1
            while history and history[0]["role"] != "user":
                history.pop(0)
                dropped += 1
        turn = self._guarded(lambda: self._generate(messages, max_tokens, extra, deadline), deadline)
        if not self._model_unchanged():
            self._fail("staged_model_modified")
            raise ChatServerFailed("staged_model_modified")
        turn.dropped_history = dropped
        return turn


class LlamaChatServer(_ChatServer):
    """llama-server (llama.cpp b12110) for one chat session; CPU or one GPU, optional draft model."""

    work_directories = ("runtime", "model", "draft", "staging", "home", "tmp")

    def __init__(self, spec, runtime_path, model_path, workspace, *, approved_digest, extra_paths=(),
                 draft_path=None):
        super().__init__(spec, workspace, approved_digest)
        if is_mlx_request(self.spec):
            raise PlanError("invalid_runner_request")
        self.gpu = is_gpu_request(self.spec)
        self.prefix = _JOB_PREFIXES[self.gpu]
        self.adapter = self.spec["adapter"]
        self.backend = self.spec["accelerator"]["backend"] if self.gpu else "cpu"
        self.runtime_path = Path(runtime_path)
        self.model_path = ([Path(path) for path in model_path] if self.spec.get("model_files")
                           else Path(model_path))
        self.extra_paths = [Path(path) for path in extra_paths]
        if len(self.extra_paths) != len(self.spec.get("runtime_extras", ())):
            raise PlanError("runtime_extra_paths_mismatch")
        if ("speculative" in self.spec) != (draft_path is not None):
            raise PlanError("draft_model_path_mismatch")
        self.draft_path = (None if draft_path is None else
                           [Path(path) for path in draft_path] if self.spec.get("speculative", {}).get("draft_files")
                           else Path(draft_path))
        self._thinking_control = None

    def _kind(self):
        return REQUEST_KINDS[self.spec["schema_version"]]

    def _required_bytes(self):
        return (sum(item["download_bytes"] + item["installed_bytes"] for item in runtime_archives(self.spec))
                + CHAT_LOG_LIMIT_BYTES + 1024 * 1024)

    def _prepare(self):
        staged = stage_artifacts(self.spec, self.runtime_path, self.model_path, self.job_dir, self.extra_paths,
                                 draft_path=self.draft_path)
        self._manifest["artifacts"] = staged["measurements"]
        draft = "speculative" in self.spec
        self._identities = staged["model_identities"]
        for name in ("home", "tmp"):
            (self.job_dir / name).mkdir(mode=0o700)
        try:
            template = chat_template(staged["model"])
        except (ValueError, UnicodeError):
            raise PlanError("model_metadata_invalid") from None
        fmt = prompt_format(template)
        self._manifest["prompt_format"] = fmt
        if fmt["thinking"] == "disabled":
            self._thinking_control = ("chat_template_kwargs" if "enable_thinking" in template
                                      else "system_message")
        self._manifest["session"]["thinking_control"] = self._thinking_control
        p = self.spec["parameters"]
        argv = [str(staged["executable"]), "--model", str(staged["model"])]
        if draft:
            tokenizer = check_draft_tokenizer(staged)
            speculative = self.spec["speculative"]
            self._manifest["speculative"] = {
                "draft_model": speculative["draft"]["name"], "num_draft_tokens": speculative["num_draft_tokens"],
                "type": "draft-simple",
                "tokenizer": {"model": tokenizer["model"], "tokens": tokenizer["tokens"],
                              "merges": tokenizer["merges"], "digest": tokenizer["digest"],
                              "draft_matches_target": True}}
            argv += ["--model-draft", str(staged["draft"]), "--spec-type", "draft-simple",
                     "--spec-draft-n-max", str(speculative["num_draft_tokens"])]
        self._key = secrets.token_hex(32)
        key_file = self.job_dir / "home" / "api-key"
        _private_text(key_file, self._key + "\n")
        batch = str(min(p["context_tokens"], 512))
        argv += ["--ctx-size", str(p["context_tokens"]), "--parallel", "1", "--batch-size", batch,
                 "--ubatch-size", batch, "--log-verbosity", "4", "--log-colors", "off",
                 "--threads", str(p["threads"]), "--threads-batch", str(p["threads"]), "--seed", str(p["seed"]),
                 *device_arguments(self.spec), *(draft_device_arguments(self.spec) if draft else ()),
                 "--fit", "off", "--offline", "--host", "127.0.0.1", "--port", "0",
                 "--api-key-file", str(key_file), "--no-webui", "--no-slots", "--jinja", "--skip-chat-parsing",
                 "--reasoning-format", "none", "--cache-ram", "0"]
        return argv, job_environment(self.job_dir, staged["library_dirs"] if self.gpu else ())

    def _offload(self, log):
        device = self.spec["accelerator"]["device"]
        return (server_offload if "speculative" in self.spec else gpu_offload)(log, device)

    def _check_ready(self, deadline):
        log = self._stderr()
        match = _SLOT_CONTEXT.search(log)
        observed = int(match[1]) if match else None
        self._manifest["observed_context_tokens"] = observed
        if self.gpu:
            error, self._manifest["gpu_offload"] = self._offload(log)
            if error is not None:
                return error
        if observed != self.spec["parameters"]["context_tokens"]:
            return "runtime_configuration_mismatch"
        return None

    def _failure(self):
        if not self.gpu:
            return None
        error, self._manifest["gpu_offload"] = self._offload(self._stderr())
        return error

    def _count(self, messages, extra, deadline):
        prompt = self._post("/apply-template", {"messages": messages, **extra}, deadline - time.monotonic())
        tokens = self._post("/tokenize", {"content": prompt["prompt"], "add_special": True, "parse_special": True},
                            deadline - time.monotonic())["tokens"]
        if not isinstance(tokens, list):
            raise ValueError("tokenize_invalid")
        return len(tokens)

    def _generate(self, messages, max_tokens, extra, deadline):
        body = {"messages": messages, "max_tokens": max_tokens, **self.sampling,
                "seed": self.spec["parameters"]["seed"],
                "cache_prompt": True, "stream": False, **extra}
        if "repetition_penalty" in body:
            body["repeat_penalty"] = body.pop("repetition_penalty")
        text, timings = server_answer(self._post("/v1/chat/completions", body, deadline - time.monotonic()),
                                      "/v1/chat/completions")

        def number(key):
            value = timings.get(key)
            return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None

        def count(key):
            value = timings.get(key)
            return value if type(value) is int and value >= 0 else None

        prompt_n = count("prompt_n")
        return Turn(text=_clean(text),
                    performance=_performance(number("predicted_per_second"),
                                             number("prompt_per_second") if prompt_n else None,
                                             count("predicted_n")),
                    prompt_tokens=prompt_n, generated_tokens=count("predicted_n"),
                    draft_tokens=count("draft_n"), draft_accepted_tokens=count("draft_n_accepted"))


class MlxChatServer(_ChatServer):
    """mlx_lm.server (mlx-lm 0.32.2, via MLX_SERVER_WRAPPER) for one chat session on the Apple GPU."""

    prefix = MLX_JOB_PREFIX
    adapter = MLX_SERVER_ADAPTER
    backend = "mlx"
    work_directories = _WORK_DIRECTORIES

    def __init__(self, spec, runtime_path, wheel_paths, model_paths, workspace, *, approved_digest,
                 draft_paths=(), adapter_fetch=None):
        """``adapter_fetch(name, destination, checksum, size_bytes)`` writes one leased adapter file to the
        new private ``destination`` or raises PlanError; required exactly when the request has ``lora_adapter``."""
        super().__init__(spec, workspace, approved_digest)
        if not is_mlx_request(self.spec):
            raise PlanError("invalid_runner_request")
        self.runtime_path = Path(runtime_path)
        self.wheel_paths = [Path(path) for path in wheel_paths]
        self.model_paths = [Path(path) for path in model_paths]
        self.draft_paths = [Path(path) for path in draft_paths]
        draft = self.spec.get("speculative")
        if (len(self.wheel_paths) != len(self.spec["runtime_extras"])
                or len(self.model_paths) != len(self.spec["model"]["files"])
                or len(self.draft_paths) != (len(draft["draft"]["files"]) if draft else 0)):
            raise PlanError("runtime_extra_paths_mismatch")
        if ("lora_adapter" in self.spec) != (adapter_fetch is not None):
            raise PlanError("adapter_source_mismatch")
        self._adapter_fetch = adapter_fetch
        self._thinking_control = None

    def _kind(self):
        return MLX_REQUEST_KINDS[self.spec["schema_version"]]

    def _required_bytes(self):
        runtime = self.spec["runtime_artifact"]
        return (runtime["download_bytes"] + runtime["installed_bytes"]
                + sum(5 * wheel["download_bytes"] for wheel in self.spec["runtime_extras"])
                + sum(item["size_bytes"] for item in self.spec.get("lora_adapter", {}).get("files", ()))
                + self.spec["parameters"]["log_limit_bytes"] + CHAT_LOG_LIMIT_BYTES + 1024 * 1024)

    def _environment(self):
        home = self.job_dir / "home"
        return {"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(self.job_dir / "tmp"), "LANG": "C",
                "XDG_CACHE_HOME": str(home / ".cache"), "HF_HOME": str(home / ".cache" / "huggingface"),
                "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "TOKENIZERS_PARALLELISM": "false", "COMPASS_API_KEY_FILE": str(home / "api-key")}

    def _stage_adapter(self):
        """Fetch the leased adapter into ``<job-dir>/adapter`` and re-hash it; the directory, or None without one."""
        grant = self.spec.get("lora_adapter")
        if grant is None:
            return None
        folder = self.job_dir / "adapter"
        folder.mkdir(mode=0o700)
        identities = []
        for item in grant["files"]:
            path = folder / item["name"]
            self._adapter_fetch(item["name"], path, item["checksum"], item["size_bytes"])
            digest = hashlib.sha256()
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(descriptor, "rb") as handle:
                info = os.fstat(descriptor)
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if (info.st_mode & 0o7777 != 0o600 or info.st_size != item["size_bytes"]
                    or "sha256:" + digest.hexdigest() != item["checksum"]):
                raise PlanError("adapter_checksum_mismatch")
            identities.append((path, model_identity(path)))
        # Launch and exit re-check the adapter with the model files (staged_model_modified).
        self._identities = [*self._identities, *identities]
        return folder

    def _prepare(self):
        p = self.spec["parameters"]
        staged = stage_mlx(self.spec, self.runtime_path, self.wheel_paths, self.model_paths, self.job_dir,
                           self.draft_paths)
        self._manifest["artifacts"] = staged["measurements"]
        self._identities = staged["model_identities"]
        for name in ("home", "tmp"):
            (self.job_dir / name).mkdir(mode=0o700)
        adapter = self._stage_adapter()
        wheels = self.spec["runtime_extras"]
        _private_text(self.job_dir / "requirements.txt", "".join(
            "{} --hash=sha256:{}\n".format(path, wheel["checksum"].removeprefix("sha256:"))
            for path, wheel in zip(staged["wheels"], wheels)))
        try:
            fmt = chat_format(staged["model"])
        except (ValueError, UnicodeError, OSError, PlanError):
            raise PlanError("model_metadata_invalid") from None
        self._manifest["prompt_format"] = fmt
        if fmt["thinking"] == "disabled":
            self._thinking_control = "chat_template_kwargs"
        self._manifest["session"]["thinking_control"] = self._thinking_control
        self._manifest["logs"].update(install_stdout="install-stdout.log", install_stderr="install-stderr.log")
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
        stopped = self._launch(installer)
        installed = installer.wait()
        self._manifest["install"] = installed
        with self._lock:
            requested = self._request
        if stopped or requested or installed["state"] in ("stopped", "cancelled"):
            self._remove_runtime()
            self._manifest.update(state=requested or installed["state"], finished_at=_stamp())
            self._save()
            self._process_started = False
            return None, None
        if installed["state"] != "succeeded":
            raise PlanError("runtime_install_failed")
        self._process_started = False
        self._key = secrets.token_hex(32)
        _private_text(self.job_dir / "home" / "api-key", self._key + "\n")
        argv = [python, "-I", "-c", MLX_SERVER_WRAPPER, "--model", str(staged["model"]),
                "--host", "127.0.0.1", "--port", "0", "--log-level", "WARNING",
                "--temp", str(self.sampling["temperature"]), "--top-p", str(self.sampling["top_p"]),
                "--top-k", str(self.sampling["top_k"]), "--min-p", str(self.sampling["min_p"]),
                "--max-tokens", str(p["max_tokens"]), "--prompt-cache-size", "2"]
        if self._thinking_control:
            argv += ["--chat-template-args", json.dumps({"enable_thinking": False})]
        if staged["draft"] is not None:
            argv += ["--draft-model", str(staged["draft"]),
                     "--num-draft-tokens", str(self.spec["speculative"]["num_draft_tokens"])]
        if adapter is not None:
            argv += ["--adapter-path", str(adapter)]
        return argv, self._environment()

    def _check_ready(self, deadline):
        # mlx-lm loads the model on its generation thread: one token proves load and GPU.
        try:
            self._post("/v1/chat/completions", {"messages": _WARMUP, "max_tokens": 1, "stream": False,
                                                **self._thinking()[1]}, deadline - time.monotonic())
        except (_HttpStatus, OSError, ValueError):
            if _METAL_FAILURE.search(self._stderr()):
                return "gpu_unavailable"
            return "chat_server_not_ready"
        self._manifest["observed_context_tokens"] = None
        return None

    def _failure(self):
        return "gpu_unavailable" if _METAL_FAILURE.search(self._stderr()) else None

    def _count(self, messages, extra, deadline):
        tokens = self._post("/compass/token-count", {"messages": messages, **extra},
                            deadline - time.monotonic())["tokens"]
        if type(tokens) is not int or tokens < 0:
            raise ValueError("token_count_invalid")
        return tokens

    def _draft_stats(self, deadline):
        """The wrapper's cumulative (drafted, accepted) speculative tokens, None when unreadable."""
        try:
            stats = self._get("/compass/draft-stats", deadline - time.monotonic())
            drafted, accepted = stats["drafted"], stats["accepted"]
        except (_HttpStatus, OSError, ValueError, KeyError, TypeError):
            return None
        if type(drafted) is not int or type(accepted) is not int or not 0 <= accepted <= drafted:
            return None
        return drafted, accepted

    def _generate(self, messages, max_tokens, extra, deadline):
        """Stream one reply; rates are timed by the agent from the token stream (mlx-lm reports none)."""
        body = {"messages": messages, "max_tokens": max_tokens, **self.sampling,
                "seed": self.spec["parameters"]["seed"],
                "stream": True, "stream_options": {"include_usage": True}, **extra}
        request = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % self.port, data=json.dumps(body).encode("utf-8"),
            method="POST", headers={"Content-Type": "application/json", "Authorization": "Bearer " + self._key})
        parts, usage, first, last, read = [], None, None, None, 0
        before = self._draft_stats(deadline) if self.spec.get("speculative") else None
        sent = time.monotonic()
        try:
            reply = self._opener.open(request, timeout=max(1.0, deadline - time.monotonic()))
        except urllib.error.HTTPError as error:
            error.close()
            raise _HttpStatus(error.code) from None
        with reply:
            for line in reply:
                read += len(line)
                if read > _RESPONSE_BYTES or time.monotonic() >= deadline:
                    raise TimeoutError("reply_deadline")
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or ():
                    text = (choice.get("delta") or {}).get("content")
                    if isinstance(text, str) and text:
                        now = time.monotonic()
                        first = now if first is None else first
                        last = now
                        parts.append(text)
        if not isinstance(usage, dict) or type(usage.get("completion_tokens")) is not int:
            raise ValueError("usage_missing")
        generated, prompt = usage["completion_tokens"], usage.get("prompt_tokens")
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        processed = prompt - cached if type(prompt) is int and type(cached) is int else None
        generation = _rate(generated - 1, last - first) if first is not None and generated > 1 else None
        prompt_rate = _rate(processed, first - sent) if first is not None else None
        after = self._draft_stats(deadline) if before is not None else None
        drafted = accepted = None
        if after is not None and after[0] >= before[0] and after[1] >= before[1]:
            drafted, accepted = after[0] - before[0], after[1] - before[1]
        performance = _performance(generation, prompt_rate, generated)
        if performance is not None and first is not None:
            performance["first_content_ms"] = round(1000 * (first - sent), 2)
        return Turn(text=_clean("".join(parts)), performance=performance,
                    prompt_tokens=processed, generated_tokens=generated,
                    draft_tokens=drafted, draft_accepted_tokens=accepted)
