"""C3 chat sessions: the agent loop over a fake job-control server, the llama-server session against a
fake server process, and the mlx-lm server wrapper against a fake mlx_lm package (no model runs)."""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent import chat_session, job_worker, runner_contract
from compass_agent.chat_session import (
    MLX_SERVER_WRAPPER, SAMPLING, ChatServerFailed, ChatTurnFailed, LlamaChatServer, MlxChatServer, Turn,
)
from compass_agent.connection import AgentClient, ConnectionFailure
from compass_agent.job_worker import JobRefused, JobWorker, authorize, lease_runtime
from compass_agent.planning_validation import PlanError
from compass_agent.runner import LlamaRunner
from compass_agent.runner_contract import validate_request
from compass_agent.session import run_session
from test_job_worker import (
    MACOS_ARM, METAL, MLX, MODEL, PLATFORM, PROFILE, SECRET, SETTINGS, TABLE, TOKEN, Backend, FakeExecutor, advisory,
    error, macos_arm, make_job, mlx_model,
)

QUESTIONS = ["first private question", "second private question", "third private question"]


def chat_job(job_id="job-1", idle=1, **configuration):
    job = make_job(job_id, **configuration)
    job["input"] = {"prompt": QUESTIONS[0], "max_tokens": 16, "mode": "chat", "idle_timeout_seconds": idle}
    return job


@pytest.fixture
def fast(monkeypatch):
    """Second-scale idle timeouts and polling, so a session ends within a test."""
    monkeypatch.setattr(runner_contract, "MIN_IDLE_SECONDS", 1)
    monkeypatch.setattr(job_worker, "MIN_IDLE_SECONDS", 1)
    monkeypatch.setattr(job_worker, "CHAT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(job_worker, "CHAT_RENEW_SECONDS", 0.05)


class ChatBackend(Backend):
    """Backend plus the C3 runner chat routes: chat/next (200/204) and replies (201)."""

    def __init__(self):
        super().__init__(ttl=5.0)
        self.messages = []
        self.replies = []
        self.on_reply = None
        self.next_calls = 0
        self.chat_overrides = deque()

    def add_chat(self, job):
        self.add(job)
        self.say(job["input"]["prompt"])

    def say(self, content, max_tokens=None):
        self.messages.append({"message_id": "msg-%d" % (len(self.messages) + 1), "role": "user",
                              "content": content, "status": "pending", "max_tokens": max_tokens})

    def chat(self, kind, job_id, message_id, body):
        if not self.live(job_id, body):
            return 409, error("CONFLICT")
        job = self.lease["job"]
        if kind == "next":
            self.next_calls += 1
            pending = [item for item in self.messages if item["role"] == "user" and item["status"] == "pending"]
            if job["cancel_requested"] or not pending:
                return 204, None
            message = pending[0]
            history = []
            for item in self.messages[:self.messages.index(message)]:
                if item["status"] == "answered":
                    history.append({"role": item["role"], "content": item["content"]})
            return 200, {"message": {"message_id": message["message_id"], "content": message["content"],
                                     "max_tokens": message["max_tokens"]}, "history": history}
        target = next((item for item in self.messages if item["message_id"] == message_id), None)
        if target is None or target["role"] != "user":
            return 404, error("NOT_FOUND")
        if target["status"] != "pending":
            return 409, error("CONFLICT")
        target["status"] = body["status"]
        answer = {"message_id": "msg-%d" % (len(self.messages) + 1), "job_id": job_id, "role": "assistant",
                  "content": body["content"], "status": body["status"], "reply_to": message_id,
                  "max_tokens": None, "performance": body["performance"], "created_at": "2026-11-15T00:00:00Z"}
        self.messages.append(answer)
        self.replies.append(body)
        if self.on_reply is not None:
            self.on_reply(self, len(self.replies))
        return 201, answer


@pytest.fixture
def backend():
    state = ChatBackend()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, payload):
            self.send_response(status)
            if status == 204:
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = json.dumps(payload).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.reply(401, error("UNAUTHENTICATED"))
            self.reply(200, [])

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw) if raw else None
            state.requests.append(SimpleNamespace(method="POST", path=self.path, headers=dict(self.headers),
                                                  body=body, raw=raw))
            if self.path.endswith("/enrollment"):
                return self.reply(200, {"access_token": TOKEN, "token_type": "Bearer",
                                        "expires_at": "2099-01-01T00:00:00Z"})
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.reply(401, error("UNAUTHENTICATED"))
            if self.path.endswith("/heartbeat"):
                return self.reply(200, {"runner_id": "runner-1", "host_id": "host-1", "kind": "agent",
                                        "state": "active", "credential_expires_at": "2099-01-01T00:00:00Z"})
            chat = re.fullmatch(r"/api/v1/jobs/([^/]+)/chat/(?:(next)|messages/([^/]+)/reply)", self.path)
            with state.lock:
                if chat:
                    override = state.chat_overrides.popleft() if state.chat_overrides else None
                    if override is not None:
                        return self.reply(override, error({409: "CONFLICT", 503: "UNAVAILABLE"}[override]))
                    return self.reply(*state.chat("next" if chat[2] else "reply", chat[1], chat[3], body))
                match = re.fullmatch(
                    r"/api/v1/(?:runners/runner-1/jobs/(claim)|jobs/([^/]+)/(lease|events|logs|result))", self.path)
                kind = "claim" if match[1] else {"lease": "renew", "events": "event"}.get(match[3], match[3])
                if kind == "logs" and advisory(body):
                    kind = "progress"
                status, payload = state.handle(kind, match[2], body)
            self.reply(status, payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        state.url = "http://127.0.0.1:" + str(http.server_port)
        try:
            yield state
        finally:
            http.shutdown()
            thread.join(timeout=5)


class FakeChatServer:
    """The executor seam's chat server: echoes each question with fixed rates, or fails on cue."""

    def __init__(self, executor, spec, draft):
        self.executor, self.spec, self.draft = executor, spec, draft
        self.job_dir = executor.workspace / "jobs" / ("cpu-run-chat-%d" % len(executor.runners))
        self.job_dir.mkdir(parents=True)
        self.turns, self.requests, self.calls = [], [], []
        self.crashed = self.cleaned = False

    def start(self):
        self.calls.append("start")
        return self

    def ready(self, stop):
        self.calls.append("ready")
        return not self.requests

    def reply(self, history, content, max_tokens):
        self.turns.append((history, content, max_tokens))
        number = len(self.turns)
        if number == self.executor.crash_on:
            self.crashed = True
            raise ChatServerFailed("chat_server_exited")
        if number == self.executor.reject_on:
            raise ChatTurnFailed("message_exceeds_context")
        return Turn(text="answer %d" % number, performance={
            "generation_tokens_per_second": 40.0 + number, "prompt_tokens_per_second": 200.0,
            "generated_tokens": 5}, prompt_tokens=10, generated_tokens=5, dropped_history=0)

    def finish(self):
        self.calls.append("finish")

    def cancel(self):
        self.requests.append("cancelled")

    def stop(self):
        self.requests.append("stopped")

    def wait(self):
        state = "failed" if self.crashed else self.requests[0] if self.requests else "succeeded"
        return {"state": state, "error": None, "runtime_retained": state == "succeeded",
                "prompt_format": {"mode": "chat_template", "thinking": "disabled"},
                "process": {"state": state, "returncode": 0 if state == "succeeded" else -9,
                            "stdout_bytes": 0, "stderr_bytes": 10}}

    def close(self):
        self.calls.append("close")


class ChatExecutor(FakeExecutor):
    def __init__(self, workspace, crash_on=None, reject_on=None):
        super().__init__(workspace)
        self.crash_on, self.reject_on = crash_on, reject_on

    def chat_server(self, spec, digest, runtime_path, extra_paths, model, draft):
        assert validate_request(spec) == digest
        server = FakeChatServer(self, spec, draft)
        self.runners.append(server)
        return server


def session(backend, executor):
    stop, events = threading.Event(), []

    def emit(event):
        events.append(event)
        if event.get("schema_version") == "agent-job-v1" and event["state"] in {
                "succeeded", "failed", "cancelled", "lease_lost", "session_lost", "agent_error",
                "result_unreported"}:
            stop.set()

    def jobs(client, emit, stop, renew_interval):
        return JobWorker(client, executor, SETTINGS, emit=emit, stop=stop, renew_interval=renew_interval,
                         accelerator_check=lambda accelerator, platform: False)

    client = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    code = run_session(client, SECRET, 0.5, diagnose=lambda: pytest.fail("no diagnostics queued"),
                       emit=emit, stop=stop, jobs=jobs)
    # Owner content travels only in reply bodies, never in events, progress or logs.
    private = [*QUESTIONS, *("answer %d" % number for number in range(1, 4))]
    outside = json.dumps(events) + json.dumps([item.body for item in backend.requests
                                                if "/chat/" not in item.path])
    assert not any(text in outside for text in private)
    return code, events


def outcome(events):
    return [(event["state"], event["reason"]) for event in events
            if event["schema_version"] == "agent-job-v1" and event["state"] not in ("running", "claimed")]


def log_messages(backend):
    return [entry["message"] for entry in backend.logs]


def test_multi_turn_chat_answers_with_history_then_ends_idle_as_succeeded(backend, tmp_path, fast):
    backend.add_chat(chat_job())

    def more(state, replies):
        if replies < 3:
            state.say(QUESTIONS[replies], max_tokens=8 if replies == 2 else None)

    backend.on_reply = more
    executor = ChatExecutor(tmp_path)
    code, events = session(backend, executor)
    assert code == 0 and outcome(events) == [("succeeded", None)]
    [server] = executor.runners
    assert server.calls == ["start", "ready", "finish", "close"] and server.cleaned
    assert [turn[1:] for turn in server.turns] == [(QUESTIONS[0], 16), (QUESTIONS[1], 16), (QUESTIONS[2], 8)]
    assert server.turns[2][0] == [{"role": "user", "content": QUESTIONS[0]},
                                  {"role": "assistant", "content": "answer 1"},
                                  {"role": "user", "content": QUESTIONS[1]},
                                  {"role": "assistant", "content": "answer 2"}]
    assert [(reply["content"], reply["status"]) for reply in backend.replies] == [
        ("answer 1", "answered"), ("answer 2", "answered"), ("answer 3", "answered")]
    assert backend.replies[0]["performance"] == {"generation_tokens_per_second": 41.0,
                                                 "prompt_tokens_per_second": 200.0, "generated_tokens": 5}
    spec = server.spec
    assert spec["session"] == {"mode": "chat", "idle_timeout_seconds": 1, "max_session_seconds": 4 * 3600}
    assert spec["adapter"] == "llama-server-cpu-b12110"
    assert spec["runtime_environment"]["entrypoint"].endswith("/llama-server")
    assert [event["message"] for event in backend.events][-1] == "Chat session ready (CPU)"
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"], result["artifacts"]) == (
        "succeeded", "PASSED", None, [])


def test_idle_session_polls_204_and_ends_without_performance(backend, tmp_path, fast):
    backend.add(chat_job())
    executor = ChatExecutor(tmp_path)
    code, events = session(backend, executor)
    assert outcome(events) == [("succeeded", None)]
    assert backend.next_calls >= 5 and backend.replies == [] and executor.runners[0].turns == []


def test_owner_cancel_ends_the_session_as_cancelled_with_its_performance(backend, tmp_path, fast):
    backend.add_chat(chat_job(idle=60))
    # The hook runs inside the backend transaction (its lock is held): flag the job directly.
    backend.on_reply = lambda state, replies: state.lease["job"].update(cancel_requested=True)
    executor = ChatExecutor(tmp_path)
    started = time.monotonic()
    code, events = session(backend, executor)
    assert time.monotonic() - started < 10
    assert outcome(events) == [("cancelled", None)]
    [server] = executor.runners
    assert server.requests[0] == "cancelled" and not server.cleaned
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "cancelled", "NOT_TESTED", None)


def test_server_crash_posts_a_failed_reply_and_fails_the_job(backend, tmp_path, fast):
    backend.add_chat(chat_job(idle=60))
    backend.on_reply = lambda state, replies: state.say(QUESTIONS[1]) if replies == 1 else None
    executor = ChatExecutor(tmp_path, crash_on=2)
    code, events = session(backend, executor)
    assert outcome(events) == [("failed", "RUNNER_EXIT_FAILED")]
    assert [(reply["content"], reply["status"], reply["performance"]) for reply in backend.replies][1] == (
        "", "failed", None)
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "FAILED", "RUNNER_EXIT_FAILED")
    messages = log_messages(backend)
    assert "ended by server_failed, turns answered 1, turns failed 1, exit code -9" in messages[0]
    assert messages[-1] == "Job failed: RUNNER_EXIT_FAILED" and backend.logs[0]["level"] == "error"


def test_a_rejected_turn_is_a_failed_reply_and_the_session_continues(backend, tmp_path, fast):
    backend.add_chat(chat_job())
    backend.on_reply = lambda state, replies: state.say(QUESTIONS[1]) if replies == 1 else None
    # A lost poll and a refused poll are retried; the refusal is checked against the lease.
    backend.chat_overrides.extend([503, 409])
    executor = ChatExecutor(tmp_path, reject_on=1)
    code, events = session(backend, executor)
    assert outcome(events) == [("succeeded", None)]
    assert [(reply["content"], reply["status"]) for reply in backend.replies] == [
        ("", "failed"), ("answer 2", "answered")]
    # Failed turns are not history.
    assert executor.runners[0].turns[1][0] == []
    assert "turns answered 1, turns failed 1" in log_messages(backend)[0]


def test_lost_lease_mid_chat_stops_the_server_and_reports_nothing(backend, tmp_path, fast):
    backend.add_chat(chat_job(idle=60))

    def lose(state, replies):
        state.lease_conflict = True

    backend.on_reply = lose
    executor = ChatExecutor(tmp_path)
    code, events = session(backend, executor)
    # Nothing is reported for the lost lease; the stopped server is queued for a later stop confirmation.
    assert outcome(events) == [("lease_lost", None), ("stop_pending", None)]
    assert set(executor.runners[0].requests) == {"stopped"} and backend.results == [] and backend.logs == []


def chat_lease(input_change=None, runtime=None, model=None):
    job = chat_job(idle=600)
    if input_change:
        input_change(job["input"])
    lease = {"job": job, "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE) if runtime is None else runtime,
             "model": dict(MODEL) if model is None else model}
    return lease


@pytest.mark.parametrize("change", [
    lambda supplied: supplied.update(mode="stream"),
    lambda supplied: supplied.update(idle_timeout_seconds=59),
    lambda supplied: supplied.update(idle_timeout_seconds=3601),
    lambda supplied: supplied.update(idle_timeout_seconds=True),
    lambda supplied: supplied.update(history=[]),
    lambda supplied: supplied.pop("prompt"),
])
def test_invalid_chat_input_is_refused(change):
    with pytest.raises(JobRefused) as caught:
        authorize(chat_lease(change), TABLE, PLATFORM, SETTINGS)
    assert caught.value.code == "JOB_INPUT_INVALID"


def test_single_mode_requests_are_unchanged_by_an_explicit_mode(monkeypatch):
    macos_arm(monkeypatch)
    lease = chat_lease(lambda supplied: supplied.update(mode="single"), runtime=lease_runtime(METAL))
    explicit, digest = authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    lease["job"]["input"] = {"prompt": QUESTIONS[0], "max_tokens": 16}
    implicit, same = authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert explicit == implicit and digest == same and "session" not in explicit


def test_chat_leases_map_to_server_requests_for_every_backend(monkeypatch):
    macos_arm(monkeypatch)
    metal, _ = authorize(chat_lease(runtime=lease_runtime(METAL)), TABLE, MACOS_ARM, SETTINGS)
    assert metal["adapter"] == "llama-server-gpu-b12110" and "speculative" not in metal
    assert metal["runtime_environment"]["entrypoint"] == "llama-b12110/llama-server"
    assert metal["session"]["idle_timeout_seconds"] == 600
    model = mlx_model()
    lease = chat_lease(runtime=lease_runtime(MLX), model=model)
    lease["job"]["configuration"].update(backend="mlx", model_id=model["model_id"], model_revision=model["revision"])
    mlx, digest = authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert mlx["adapter"] == "mlx-lm-server-0.32.2" and validate_request(mlx) == digest
    # A one-generation runner never accepts a chat request.
    with pytest.raises(PlanError, match="invalid_runner_request"):
        LlamaRunner(metal, "runtime", "model", ".", approved_digest=validate_request(metal))
    mlx["adapter"] = "mlx-lm-generate-0.32.2"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(mlx)


def test_client_validates_chat_payloads_before_sending(backend):
    client = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    client.enroll(SECRET)
    performance = {"generation_tokens_per_second": 1.0, "prompt_tokens_per_second": None, "generated_tokens": 1}
    for args in [("msg-1", "x" * 32001, "answered", None), ("msg-1", "a\x00b", "answered", None),
                 ("msg-1", "ok", "pending", None), ("bad id", "ok", "answered", None),
                 ("msg-1", "ok", "answered", dict(performance, generated_tokens=-1)),
                 ("msg-1", "ok", "answered", dict(performance, generation_tokens_per_second=1)),
                 ("msg-1", "ok", "answered", dict(performance, extra=1))]:
        with pytest.raises(ConnectionFailure, match="invalid_job_upload"):
            client.chat_reply("job-1", "lease-1", *args)
    assert [item for item in backend.requests if "/chat/" in item.path] == []


# --- llama-server chat session against a fake server process --------------------------------------

LOG = ("llama_prepare_model_devices: using device CUDA0 (NVIDIA GB10) (000f:01:00.0) - 1 MiB free\n"
       "load_tensors: offloaded 41/41 layers to GPU\n"
       "srv    load_model: initializing, n_slots = 1, n_ctx_slot = 256, kv_unified = 'false'\n")
TIMINGS = {"cache_n": 12, "prompt_n": 23, "prompt_ms": 74.9, "prompt_per_second": 306.99, "predicted_n": 16,
           "predicted_ms": 198.4, "predicted_per_second": 80.65}


class FakeLlama:
    """Stands in for the llama-server process: /apply-template, /tokenize and /v1/chat/completions."""

    def __init__(self, monkeypatch, *, log=LOG, tokens_per_message=100, status=200):
        self.requests, self.argv, self.finished_with = [], None, []
        self.done = threading.Event()
        self.exited = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, code, payload):
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send(200, {"status": "ok"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, self.headers.get("Authorization"), body))
                if self.path == "/apply-template":
                    return self.send(200, {"prompt": "\n".join(item["content"] for item in body["messages"])
                                           + "|%d" % len(body["messages"])})
                if self.path == "/tokenize":
                    count = int(body["content"].rsplit("|", 1)[1])
                    return self.send(200, {"tokens": list(range(count * tokens_per_message))})
                if status != 200:
                    return self.send(status, {"error": {"message": "fixture"}})
                self.send(200, {"choices": [{"message": {"role": "assistant",
                                                         "content": "<think>\n\n</think>\n\nThe sky is blue."}}],
                                "timings": TIMINGS})

        def start(process):
            fake.argv, fake.process = process._argv, process
            fake.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=fake.http.serve_forever, daemon=True).start()
            process._paths["stdout"].write_text("")
            process._paths["stderr"].write_text(
                log + "srv  server_on_li: listening on http://127.0.0.1:%d\n" % fake.http.server_port)
            return process

        def finish(process, grace):
            fake.finished_with.append(grace)
            fake.done.set()

        def stop(process):
            fake.done.set()

        def wait(process):
            assert fake.done.wait(10), "the server was never asked to exit"
            fake.http.shutdown()
            fake.http.server_close()
            return {"state": "succeeded", "returncode": 0, "stdout_bytes": 0, "stderr_bytes": len(log)}

        from compass_agent.runner_process import ProcessRunner
        monkeypatch.setattr(ProcessRunner, "start", start)
        monkeypatch.setattr(ProcessRunner, "finish", finish)
        monkeypatch.setattr(ProcessRunner, "cancel", stop)
        monkeypatch.setattr(ProcessRunner, "stop", stop)
        monkeypatch.setattr(ProcessRunner, "finished", lambda process: fake.exited)
        monkeypatch.setattr(ProcessRunner, "wait", wait)


def llama_chat(tmp_path, monkeypatch, draft=False):
    from compass_agent import runner as runner_module
    from test_runner import _linux, server_request

    spec, runtime, model, draft_path, extras = server_request(tmp_path)
    if not draft:
        spec.pop("speculative")
        draft_path = None
    spec["session"] = {"mode": "chat", "idle_timeout_seconds": 60, "max_session_seconds": 600}
    _linux(monkeypatch, runner_module)
    return LlamaChatServer(spec, runtime, model, tmp_path, approved_digest=validate_request(spec),
                           extra_paths=extras, draft_path=draft_path)


HISTORY = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"},
           {"role": "user", "content": "q2"}, {"role": "assistant", "content": "a2"}]


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_llama_chat_server_serves_turns_with_trimmed_history_and_server_timings(tmp_path, monkeypatch):
    fake = FakeLlama(monkeypatch)
    server = llama_chat(tmp_path, monkeypatch)
    server.start()
    assert server.ready() is True
    argv = fake.argv
    pairs = {argv[index]: argv[index + 1] for index in range(len(argv) - 1) if argv[index].startswith("--")}
    assert {key: pairs[key] for key in ("--ctx-size", "--parallel", "--device", "--gpu-layers", "--host", "--port",
                                        "--log-verbosity", "--reasoning-format", "--cache-ram")} == {
        "--ctx-size": "256", "--parallel": "1", "--device": "CUDA0", "--gpu-layers": "999",
        "--host": "127.0.0.1", "--port": "0", "--log-verbosity": "4", "--reasoning-format": "none",
        "--cache-ram": "0"}
    assert "--model-draft" not in argv and {"--no-webui", "--no-slots", "--jinja", "--offline"} <= set(argv)
    assert Path(pairs["--api-key-file"]).stat().st_mode & 0o777 == 0o600
    # 5 messages x 100 tokens + 16 > 256: the two oldest exchanges go, the question stays.
    turn = server.reply(HISTORY, "q3", 16)
    assert turn.text == "The sky is blue." and turn.dropped_history == 4
    assert turn.performance == {"generation_tokens_per_second": 80.65, "prompt_tokens_per_second": 306.99,
                                "generated_tokens": 16}
    path, authorization, body = fake.requests[-1]
    assert path == "/v1/chat/completions" and authorization == "Bearer " + server._key
    assert body == {"messages": [{"role": "user", "content": "q3"}], "max_tokens": 16, **SAMPLING, "seed": 1,
                    "cache_prompt": True, "stream": False, "chat_template_kwargs": {"enable_thinking": False}}
    assert [item[0] for item in fake.requests].count("/tokenize") == 3
    server.finish()
    manifest = server.wait()
    assert manifest["state"] == "succeeded" and manifest["observed_context_tokens"] == 256
    assert manifest["gpu_offload"] == {"device": "CUDA0", "offloaded_layers": 41, "total_layers": 41}
    assert manifest["session"]["sampling"] == SAMPLING and manifest["session"]["content_recorded"] is False
    assert manifest["adapter"] == "llama-server-gpu-b12110" and fake.finished_with
    text = (server.job_dir / "manifest.json").read_text()
    assert "q3" not in text and "The sky is blue" not in text
    from compass_agent.runner import cleanup_run
    cleanup_run(server.job_dir)
    assert not (server.job_dir / "model").exists()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_llama_chat_server_with_a_draft_runs_speculative(tmp_path, monkeypatch):
    log = LOG + ("common_speculative_init_result: loading draft model 'draft.gguf'\n"
                 "llama_prepare_model_devices: using device CUDA0 (NVIDIA GB10) (000f:01:00.0) - 1 MiB free\n"
                 "load_tensors: offloaded 29/29 layers to GPU\n")
    fake = FakeLlama(monkeypatch, log=log)
    server = llama_chat(tmp_path, monkeypatch, draft=True)
    server.start()
    assert server.ready() is True
    index = fake.argv.index("--model-draft")
    assert fake.argv[index + 2:index + 6] == ["--spec-type", "draft-simple", "--spec-draft-n-max", "4"]
    assert "--spec-draft-device" in fake.argv
    server.finish()
    assert server.wait()["gpu_offload"]["draft"]["offloaded_layers"] == 29


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
@pytest.mark.parametrize("log,error", [
    (LOG.replace("n_ctx_slot = 256", "n_ctx_slot = 128"), "runtime_configuration_mismatch"),
    (LOG.replace("offloaded 41/41", "offloaded 20/41"), "gpu_offload_incomplete"),
    (LOG.replace("using device CUDA0", "using device CPU"), "gpu_unavailable"),
])
def test_llama_chat_server_is_not_ready_without_the_context_or_full_offload(tmp_path, monkeypatch, log, error):
    FakeLlama(monkeypatch, log=log)
    server = llama_chat(tmp_path, monkeypatch)
    server.start()
    assert server.ready() is False
    manifest = server.wait()
    assert (manifest["state"], manifest["error"]) == ("failed", error)
    assert not (server.job_dir / "runtime").exists()


@pytest.mark.skipif(os.name != "posix", reason="Native staging is POSIX-only")
def test_llama_chat_turn_failures(tmp_path, monkeypatch):
    fake = FakeLlama(monkeypatch, tokens_per_message=300, status=500)
    server = llama_chat(tmp_path, monkeypatch)
    server.start()
    assert server.ready() is True
    with pytest.raises(ChatTurnFailed, match="message_exceeds_context"):
        server.reply(HISTORY, "q3", 16)
    server.spec["parameters"]["context_tokens"] = 4096
    with pytest.raises(ChatTurnFailed, match="runtime_rejected_request"):
        server.reply([], "q3", 16)
    fake.exited = True
    with pytest.raises(ChatServerFailed, match="chat_server_exited"):
        server.reply([], "q3", 16)
    server.finish()
    server.wait()


# --- the mlx-lm server wrapper, against a fake mlx_lm package --------------------------------------

FAKE_MLX_SERVER = r'''
import argparse, json, time
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

from .generate import stream_generate


class APIHandler(BaseHTTPRequestHandler):
    def __init__(self, response_generator, *args, **kwargs):
        self.response_generator = response_generator
        super().__init__(*args, **kwargs)

    def send(self, data, content_type="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def do_GET(self):
        self.send(b'{"status": "ok"}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["chat_template_kwargs"] == {"enable_thinking": False} and body["top_k"] == 20
        if not body.get("stream"):
            return self.send(b'{"choices": [{"message": {"content": "x"}}], "usage": {}}')
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b": keepalive 1/2\n\n")
        args = self.response_generator.model_provider.cli_args
        if args.num_draft_tokens is None:
            texts = ("Hel", "lo", "!")
        else:
            # mlx_lm.server streams through stream_generate, which looks its draft generator up per call.
            texts = ["t%d " % token for token, _, _ in stream_generate(
                [0], None, None, num_draft_tokens=args.num_draft_tokens, max_tokens=body["max_tokens"])]
        for text in texts:
            time.sleep(0.02)
            chunk = {"choices": [{"delta": {"content": text}, "finish_reason": None}]}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.flush()
        usage = {"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": len(texts),
                                          "prompt_tokens_details": {"cached_tokens": 10}}}
        self.wfile.write(b"data: " + json.dumps(usage).encode() + b"\n\ndata: [DONE]\n\n")


class Tokenizer:
    def apply_chat_template(self, messages, add_generation_prompt, tokenize, **kwargs):
        assert add_generation_prompt and tokenize and kwargs == {"enable_thinking": False}
        return [0] * (50 * len(messages))


def _run_http_server(*args, **kwargs):
    raise AssertionError("the wrapper must replace the server loop")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--chat-template-args", type=json.loads, default="{}")
    parser.add_argument("--num-draft-tokens", type=int)
    args, _ = parser.parse_known_args()
    provider = SimpleNamespace(tokenizer=Tokenizer(), cli_args=args)
    _run_http_server(args.host, args.port, SimpleNamespace(model_provider=provider))
'''

# mlx-lm 0.32.2 speculative_generate_step's yield pattern, with a scripted number of accepted drafts per
# verification step (cycled) instead of a model.
FAKE_MLX_GENERATE = r'''
ACCEPTED = (2, 0, 3)


def generate(*args, **kwargs):
    raise AssertionError("the package-level generate function is not the module")


def stream_generate(prompt, model, draft_model, **kwargs):
    return speculative_generate_step(prompt, model, draft_model, **kwargs)


def speculative_generate_step(prompt, model, draft_model, stream=None, *, num_draft_tokens=2, max_tokens=256,
                              **kwargs):
    ntoks, step = 0, 0
    while True:
        num_draft = min(max_tokens - ntoks, num_draft_tokens)
        n = 0
        while n < min(ACCEPTED[step % len(ACCEPTED)], num_draft):
            n += 1
            ntoks += 1
            yield ntoks, None, True
            if ntoks == max_tokens:
                break
        if ntoks < max_tokens:
            ntoks += 1
            yield ntoks, None, False
        if ntoks == max_tokens:
            return
        step += 1
'''


@pytest.fixture
def start_mlx_wrapper(tmp_path):
    """start(*argv) -> (process, port, key) of MLX_SERVER_WRAPPER over the fake mlx_lm package."""
    package = tmp_path / "fake" / "mlx_lm"
    package.mkdir(parents=True)
    # Like mlx-lm 0.32.2: the package attribute `generate` is the function, not the module.
    (package / "__init__.py").write_text("from .generate import generate, stream_generate\n")
    (package / "server.py").write_text(FAKE_MLX_SERVER)
    (package / "generate.py").write_text(FAKE_MLX_GENERATE)
    key = "k" * 64
    (tmp_path / "api-key").write_text(key + "\n")
    processes = []

    def start(*argv):
        process = subprocess.Popen(
            [sys.executable, "-c", MLX_SERVER_WRAPPER, "--host", "127.0.0.1", "--port", "0",
             "--chat-template-args", json.dumps({"enable_thinking": False}), *argv],
            env={"PATH": os.defpath, "PYTHONPATH": str(tmp_path / "fake"),
                 "COMPASS_API_KEY_FILE": str(tmp_path / "api-key")}, stderr=subprocess.PIPE, text=True)
        processes.append(process)
        line = process.stderr.readline()
        match = re.fullmatch(r"listening on http://127\.0\.0\.1:([0-9]+) \n", line)
        assert match, line
        return process, int(match[1]), key

    try:
        yield start
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stderr.close()


@pytest.fixture
def mlx_wrapper(start_mlx_wrapper):
    return start_mlx_wrapper()


def bare_mlx_server(port, key):
    server = MlxChatServer.__new__(MlxChatServer)
    server.spec = {"parameters": {"timeout_seconds": 10, "context_tokens": 256, "seed": 1}}
    server.sampling, server.sampling_source = chat_session.sampling_of(server.spec)
    server._manifest = {"prompt_format": {"mode": "chat_template", "thinking": "disabled"}}
    server._thinking_control = "chat_template_kwargs"
    server.port, server._key = port, key
    server._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    server._process = SimpleNamespace(finished=lambda: False)
    server._error = None
    server._identities = ()
    return server


def test_mlx_wrapper_requires_the_key_and_serves_counted_streamed_turns(mlx_wrapper):
    process, port, key = mlx_wrapper
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:%d/health" % port, timeout=5) as reply:
        assert reply.status == 200
    for request in (urllib.request.Request("http://127.0.0.1:%d/v1/models" % port),
                    urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % port, data=b"{}",
                                           headers={"Authorization": "Bearer wrong"})):
        with pytest.raises(urllib.error.HTTPError) as caught:
            opener.open(request, timeout=5)
        assert caught.value.code == 401
        caught.value.close()
    server = bare_mlx_server(port, key)
    # 5 messages x 50 tokens + 16 > 256: one exchange goes.
    turn = server.reply(HISTORY, "q3", 16)
    assert turn.text == "Hello!" and turn.dropped_history == 2
    assert turn.generated_tokens == 3 and turn.prompt_tokens == 20
    performance = turn.performance
    assert performance["generated_tokens"] == 3 and 0 < performance["generation_tokens_per_second"] < 1000
    assert performance["prompt_tokens_per_second"] > 0
    assert performance["first_content_ms"] == pytest.approx(1000 * turn.prompt_tokens / performance["prompt_tokens_per_second"],
                                                           rel=0.01, abs=0.05)
    process.send_signal(signal.SIGTERM)
    assert process.wait(10) == 0


def test_mlx_wrapper_counts_speculative_tokens_per_reply_only_with_a_draft(start_mlx_wrapper):
    process, port, key = start_mlx_wrapper("--num-draft-tokens", "3")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def draft_stats(authorization):
        request = urllib.request.Request("http://127.0.0.1:%d/compass/draft-stats" % port,
                                         headers={"Authorization": authorization})
        with opener.open(request, timeout=5) as reply:
            return json.loads(reply.read())

    for authorization in ("", "Bearer wrong"):
        with pytest.raises(urllib.error.HTTPError) as caught:
            draft_stats(authorization)
        assert caught.value.code == 401
        caught.value.close()
    assert draft_stats("Bearer " + key) == {"drafted": 0, "accepted": 0}
    server = bare_mlx_server(port, key)
    server.spec["speculative"] = {"num_draft_tokens": 3}
    # Steps drafting 3 (2 accepted), 3 (none), then 2: the third step is cut short at 6 tokens.
    first = server.reply([], "q1", 6)
    assert (first.generated_tokens, first.draft_tokens, first.draft_accepted_tokens) == (6, 8, 4)
    # 3 (2), 3 (0), 3 (3, then the target's token): 8 tokens.
    second = server.reply([], "q2", 8)
    assert (second.generated_tokens, second.draft_tokens, second.draft_accepted_tokens) == (8, 9, 5)
    assert draft_stats("Bearer " + key) == {"drafted": 17, "accepted": 9}
    stats = chat_session.ChatStats()
    stats.record(first)
    stats.record(second)
    assert (stats.draft_tokens, stats.draft_accepted_tokens) == (17, 9)
    # Without a draft in the spec the counters are never read.
    plain = bare_mlx_server(port, key).reply([], "q3", 4)
    assert plain.generated_tokens == 4 and (plain.draft_tokens, plain.draft_accepted_tokens) == (None, None)
    assert draft_stats("Bearer " + key) == {"drafted": 21, "accepted": 11}

    def unreadable(path, timeout):
        raise OSError("stats unavailable")

    server._get = unreadable
    turn = server.reply([], "q4", 4)
    assert turn.generated_tokens == 4 and (turn.draft_tokens, turn.draft_accepted_tokens) == (None, None)
    process.send_signal(signal.SIGTERM)
    assert process.wait(10) == 0


def test_stats_mean_rates_and_unknown_rates():
    stats = chat_session.ChatStats()
    assert stats.performance()["generation_tokens_per_second"] is None
    stats.record(Turn(text="", performance=None, generated_tokens=3))
    stats.record(Turn(text="", performance={"generation_tokens_per_second": 10.0, "prompt_tokens_per_second": None,
                                            "generated_tokens": 4}, prompt_tokens=7, generated_tokens=4))
    assert stats.performance() == {"load_ms": None, "prompt_tokens": 7, "prompt_tokens_per_second": None,
                                   "generated_tokens": 7, "generation_tokens_per_second": 10.0}


