"""Leased CPU jobs over a loopback backend fixture with a fake runner seam (no downloads)."""
import hashlib
import json
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from compass_agent import model_cache, runner_cli
from compass_agent.connection import AgentClient, ConnectionFailure
from compass_agent.job_worker import (
    _ERROR_CODES, MAX_PREVIEW_CHARS, PROFILES, JobRefused, JobSettings, JobWorker, LocalExecutor,
    authorize, lease_runtime, load_profiles, select_profile,
)
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import JOB_REQUEST, MAX_MODEL_BYTES, native_platform, validate_request
from compass_agent.session import run_session


ROOT = Path(__file__).resolve().parents[2]
TOKEN = "fixture-job-token"
SECRET = "fixture-job-secret"
PROMPT = "Once upon a time"
MODEL = {
    "model_id": "stories260K", "revision": "96f460f9c1e2ca43d0adc1c682b832525a2c0ea3",
    "source": "https://huggingface.co/ggml-org/models/resolve/96f460f9c1e2ca43d0adc1c682b832525a2c0ea3/"
              "tinyllamas/stories260K.gguf",
    "checksum": "sha256:270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d",
    "size_bytes": 1185376, "format": "gguf", "license": "UNSPECIFIED_UPSTREAM_CI_ONLY", "gated": False,
}

try:
    PLATFORM = native_platform()
except PlanError:
    PLATFORM = None
TABLE = load_profiles()
PROFILE = select_profile(TABLE, PLATFORM)
pytestmark = pytest.mark.skipif(PROFILE is None, reason="no runtime profile for this platform")


def stamp(seconds=0.0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def error(code):
    return {"code": code, "message": "fixture " + TOKEN, "request_id": str(uuid.uuid4()), "details": []}


def make_job(job_id="job-1", **configuration):
    config = {"schema_version": "config-v1", "backend": "llama.cpp", "backend_version": "b12110",
              "model_id": MODEL["model_id"], "model_revision": MODEL["revision"],
              "workload": "inference", "context_length": 256, "batch_size": 1, "quantization": None}
    config.update(configuration)
    return {"job_id": job_id, "owner_id": "user-1", "host_id": "host-1", "recommendation_id": "rec-1",
            "candidate_id": "cand-1", "plan_id": "plan-1", "consent_id": "consent-1",
            "configuration": config, "dataset": None,
            "input": {"prompt": PROMPT, "max_tokens": 16}, "status": "queued",
            "cancel_requested": False, "retry_of_job_id": None}


class Backend:
    """Job-control semantics the agent relies on: lease, sequence, cancel, idempotent replay."""

    def __init__(self, ttl=2.0):
        self.lock = threading.Lock()
        self.ttl = ttl
        self.requests = []
        self.queue = deque()
        self.lease = None
        self.last_sequence = 0
        self.events, self.logs, self.results, self.replays, self.stops = [], [], [], {}, []
        # Advisory `Progress:` lines are kept apart: the protocol assertions below are about everything else.
        self.progress = []
        self.overrides = {key: deque() for key in ("claim", "renew", "event", "logs", "progress", "result", "stop",
                                                   "upload")}
        self.uploads = {}
        self.revoked = False
        self.lease_conflict = False
        self.heartbeats = 0
        self.on_stop = None

    def add(self, job, runtime=None, model=None):
        self.queue.append((job, lease_runtime(PROFILE) if runtime is None else runtime,
                           dict(MODEL) if model is None else model))

    def request_cancel(self):
        with self.lock:
            self.lease["job"]["cancel_requested"] = True

    def view(self):
        lease = self.lease
        return {"job": json.loads(json.dumps(lease["job"])), "lease_id": lease["lease_id"],
                "expires_at": lease["expires_at"], "runtime": lease["runtime"], "model": lease["model"]}

    def live(self, job_id, body):
        lease = self.lease
        return (lease is not None and lease["job"]["job_id"] == job_id and body.get("lease_id") == lease["lease_id"]
                and not lease["released"] and lease["deadline"] > time.monotonic() and not self.lease_conflict)

    def handle(self, kind, job_id, body):
        """Return (status, payload) under the lock, like one backend transaction."""
        if kind == "claim":
            if self.queue and (self.lease is None or self.lease["released"]):
                job, runtime, model = self.queue.popleft()
                self.last_sequence = 0
                self.lease = {"job": job, "lease_id": "lease-" + job["job_id"], "runtime": runtime,
                              "model": model, "released": False,
                              "deadline": time.monotonic() + self.ttl, "expires_at": stamp(self.ttl)}
                return 200, self.view()
            return 200, {"job": None, "lease_id": None, "expires_at": None, "runtime": None, "model": None}
        if kind == "stop":
            # Accepted only for this job's lease once it is no longer live (expired, lost or released).
            lease = self.lease
            if lease is None or lease["job"]["job_id"] != job_id or body.get("lease_id") != lease["lease_id"]:
                return 409, error("CONFLICT")
            if self.live(job_id, body):
                return 409, error("CONFLICT")
            if lease["job"]["status"] in ("queued", "running"):
                lease["job"]["status"] = "timed_out"
            if self.on_stop is not None:
                self.on_stop()
            lease["released"] = True
            if job_id not in self.stops:
                self.stops.append(job_id)
            return 200, {"job_id": job_id, "status": lease["job"]["status"], "stopped_at": stamp()}
        if not self.live(job_id, body):
            return 409, error("CONFLICT")
        job = self.lease["job"]
        if kind == "renew":
            self.lease.update(deadline=time.monotonic() + self.ttl, expires_at=stamp(self.ttl))
            return 200, self.view()
        if kind in ("logs", "progress"):
            (self.progress if kind == "progress" else self.logs).extend(body["entries"])
            return 202, {"accepted": True}
        if body["sequence"] <= self.last_sequence:
            return 409, error("CONFLICT")
        if kind == "event":
            if job["cancel_requested"]:
                return 409, error("CONFLICT")
            self.last_sequence = body["sequence"]
            job["status"] = "running"
            self.events.append(body)
            return 200, json.loads(json.dumps(job))
        metrics = body.get("training_metrics")
        if metrics is not None and sum(
                artifact["size_bytes"] for artifact in body["artifacts"]
                if artifact["kind"] == "adapter") != metrics["adapter_bytes"]:
            return 400, error("INVALID_REQUEST")
        # Like the backend: an adapter is accepted only as this job's uploaded, verified bytes.
        for artifact in body["artifacts"]:
            stored = self.uploads.get(artifact["artifact_id"])
            if artifact["kind"] == "adapter" and (stored is None or stored[0] != job_id or (
                    "sha256:" + hashlib.sha256(stored[2]).hexdigest(), len(stored[2])) != (
                    artifact["checksum"], artifact["size_bytes"])):
                return 409, error("CONFLICT")
        if body["status"] == "cancelled" and not job["cancel_requested"]:
            return 409, error("CONFLICT")
        self.last_sequence = body["sequence"]
        job["status"] = body["status"]
        self.lease["released"] = True
        self.results.append(body)
        return 200, {key: body[key] for key in ("job_id", "status", "execution_validation",
                                                  "failure_code", "artifacts")}


@pytest.fixture
def backend():
    state = Backend()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def drop(self):
            self.close_connection = True

        def do_GET(self):
            raw = b""
            state.requests.append(SimpleNamespace(method="GET", path=self.path, headers=dict(self.headers),
                                                  body=None, raw=raw))
            if self.headers.get("Authorization") != "Bearer " + TOKEN or state.revoked:
                return self.reply(401, error("UNAUTHENTICATED"))
            self.reply(200, [])

        def do_PUT(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            state.requests.append(SimpleNamespace(method="PUT", path=self.path, headers=dict(self.headers),
                                                  body=None, raw=raw))
            if self.headers.get("Authorization") != "Bearer " + TOKEN or state.revoked:
                return self.reply(401, error("UNAUTHENTICATED"))
            match = re.fullmatch(r"/api/v1/jobs/([^/]+)/artifacts/([^/?]+)\?lease_id=([^&]+)&name=(.+)", self.path)
            job_id, artifact_id, lease_id, name = match.groups()
            with state.lock:
                override = state.overrides["upload"].popleft() if state.overrides["upload"] else {}
                if "status" in override:
                    return self.reply(override["status"], error(
                        {400: "INVALID_REQUEST", 401: "UNAUTHENTICATED", 409: "CONFLICT", 503: "UNAVAILABLE"}[
                            override["status"]]))
                if not state.live(job_id, {"lease_id": lease_id}):
                    return self.reply(409, error("CONFLICT"))
                checksum = "sha256:" + hashlib.sha256(raw).hexdigest()
                if checksum != self.headers.get("X-Checksum"):
                    return self.reply(400, error("INVALID_REQUEST"))
                state.uploads[artifact_id] = (job_id, name, raw)
            self.reply(201, {"artifact_id": artifact_id, "job_id": job_id, "file_name": name, "checksum": checksum,
                             "size_bytes": len(raw), "media_type": "application/octet-stream",
                             "uploaded_at": stamp()})

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.loads(raw) if raw else None
            state.requests.append(SimpleNamespace(method="POST", path=self.path, headers=dict(self.headers),
                                                  body=body, raw=raw))
            if self.path.endswith("/enrollment"):
                return self.reply(200, {"access_token": TOKEN, "token_type": "Bearer",
                                        "expires_at": stamp(3600)})
            if self.headers.get("Authorization") != "Bearer " + TOKEN or state.revoked:
                return self.reply(401, error("UNAUTHENTICATED"))
            if self.path.endswith("/heartbeat"):
                state.heartbeats += 1
                return self.reply(200, {"runner_id": "runner-1", "host_id": "host-1",
                                        "kind": "agent", "state": "active", "credential_expires_at": stamp(3600)})
            match = re.fullmatch(r"/api/v1/(?:runners/runner-1/jobs/(claim)|jobs/([^/]+)/"
                                 r"(lease|events|logs|result|stop-confirmation))", self.path)
            kind = "claim" if match[1] else {"lease": "renew", "events": "event",
                                             "stop-confirmation": "stop"}.get(match[3], match[3])
            if kind == "logs" and advisory(body):
                kind = "progress"
            job_id = match[2]
            key = (self.path, self.headers["Idempotency-Key"])
            with state.lock:
                if key in state.replays:
                    saved_hash, status, payload = state.replays[key]
                    if saved_hash != hashlib.sha256(raw).hexdigest():
                        status, payload = 409, error("CONFLICT")
                    return self.reply(status, payload)
                override = state.overrides[kind].popleft() if state.overrides[kind] else {}
                if override.get("drop"):
                    return self.drop()
                if "status" in override:
                    # A rejected transaction stores no replay, like the backend's rollback.
                    status, payload = override["status"], override.get("payload") or error(
                        {401: "UNAUTHENTICATED", 403: "FORBIDDEN", 409: "CONFLICT",
                         503: "UNAVAILABLE"}[override["status"]])
                else:
                    status, payload = state.handle(kind, job_id, body)
                    state.replays[key] = (hashlib.sha256(raw).hexdigest(), status, payload)
            if override.get("drop_after"):
                # Applied and stored, but the response is lost in transit.
                return self.drop()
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


class FakeRunner:
    def __init__(self, executor, spec):
        self.executor = executor
        self.spec = spec
        self.job_dir = executor.workspace / "jobs" / ("cpu-run-" + str(len(executor.runners)))
        self.job_dir.mkdir(parents=True)
        self.requests = []
        self.released = threading.Event()
        self.started = self.cleaned = False

    def start(self):
        self.started = not self.requests
        return self

    def wait(self):
        behavior = self.executor.behavior
        output = b""
        if self.started and behavior == "succeed":
            output, state = self.executor.output, "succeeded"
        elif self.started and behavior == "timeout":
            state = "timed_out"
        elif self.started and behavior == "slow":
            time.sleep(1.2)
            output, state = self.executor.output, "succeeded"
        elif self.started:
            if self.executor.on_wait is not None:
                self.executor.on_wait(self)
            assert self.released.wait(10), "runner was never stopped"
            if behavior == "stuck":
                raise PlanError("process_cleanup_failed")
            state = self.requests[0]
        else:
            state = self.requests[0]
        (self.job_dir / "stdout.log").write_bytes(output)
        return {"state": state, "error": None, "runtime_retained": state == "succeeded",
                "process": {"state": state, "returncode": 0 if state == "succeeded" else None,
                            "stdout_bytes": len(output), "stderr_bytes": 0}}

    def cancel(self):
        self.requests.append("cancelled")
        self.released.set()

    def stop(self):
        self.requests.append("stopped")
        self.released.set()

    def close(self):
        pass

    def logs(self):
        return {"stdout": self.job_dir / "stdout.log", "stderr": self.job_dir / "stderr.log"}

    def output_path(self):
        return self.logs()["stdout"]


class FakeExecutor:
    def __init__(self, workspace, behavior="succeed", output=None, on_wait=None):
        self.workspace = workspace
        self.behavior = behavior
        self.output = output if output is not None else (
            "There was a fox. " + str(workspace) + "/secret\n").encode()
        self.on_wait = on_wait
        self.calls = []
        self.runners = []

    def acquire_runtime(self, spec, digest, cancel_event):
        assert validate_request(spec) == digest
        self.calls.append("runtime")
        return self.workspace / "runtime.archive"

    def acquire_runtime_extras(self, spec, digest, cancel_event):
        self.calls.append("extras")
        return [self.workspace / f"extra-{index}.archive" for index in range(len(spec["runtime_extras"]))]

    def acquire_model(self, spec, digest, cancel_event):
        self.calls.append("model")
        return self.workspace / "model.gguf"

    def runner(self, spec, runtime_path, model_path, digest, extra_paths=None):
        runner = FakeRunner(self, spec)
        runner.extra_paths = extra_paths
        self.runners.append(runner)
        return runner

    def cleanup(self, runner):
        runner.cleaned = True

    def private_paths(self):
        return {str(self.workspace)}


SETTINGS = JobSettings(run_timeout_seconds=30, threads=2)
FINAL = {"succeeded", "failed", "cancelled", "lease_lost", "session_lost", "result_unreported",
         "start_unconfirmed", "agent_error"}


def session(backend, executor, *, until=None, interval=0.02, accelerator_check=None, platform=None,
            os_version=lambda: None, state_path=None):
    """Run until a final job event (or ``until``) or a session-ending failure.

    ``accelerator_check`` stands in for the machine's own GPU re-check (default: no usable GPU).
    """
    stop, events = threading.Event(), []
    until = until or (lambda event: event.get("schema_version") == "agent-job-v1" and event["state"] in FINAL)

    def emit(event):
        events.append(event)
        if until(event):
            stop.set()

    def jobs(client, emit, stop, renew_interval):
        return JobWorker(client, executor, SETTINGS, emit=emit, stop=stop,
                         renew_interval=renew_interval, platform=platform or PLATFORM,
                         accelerator_check=accelerator_check or (lambda accelerator, platform: False),
                         os_version=os_version, state_path=state_path)

    client = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    code = run_session(client, SECRET, interval, diagnose=lambda: pytest.fail("no diagnostics queued"),
                       emit=emit, stop=stop, jobs=jobs)
    rendered = json.dumps(events)
    assert TOKEN not in rendered and SECRET not in rendered and str(executor.workspace) not in rendered
    uploaded = json.dumps([item.body for item in backend.requests])
    assert str(executor.workspace) not in uploaded and PROMPT not in uploaded
    return code, events


def job_events(events):
    return [(event["state"], event["reason"]) for event in events if event["schema_version"] == "agent-job-v1"
            and event["state"] != "running"]


def advisory(body):
    return bool(body) and "entries" in body and all(entry["message"].startswith("Progress: ")
                                                    for entry in body["entries"])


def operations(backend):
    return [re.sub(r"^/api/v1/(runners/runner-1/)?", "", item.path) for item in backend.requests
            if item.method == "POST" and not item.path.endswith(("/enrollment", "/heartbeat", "/lease"))
            and not advisory(item.body)]


def test_packaged_runtime_profiles_are_byte_identical_to_contract():
    source = ROOT / "contracts" / "runtime-profiles.json"
    if not source.exists():
        pytest.skip("contracts/runtime-profiles.json arrives with the runtime profile PR")
    assert PROFILES.read_bytes() == source.read_bytes()


def test_leased_job_runs_and_reports_success_with_bounded_logs(backend, tmp_path):
    backend.add(make_job())
    executor = FakeExecutor(tmp_path)
    code, events = session(backend, executor)
    assert code == 0
    assert job_events(events) == [("claimed", None), ("succeeded", None)]
    assert operations(backend) == ["jobs/claim"] + ["jobs/job-1/events"] * 4 + [
        "jobs/job-1/logs", "jobs/job-1/result"]
    assert [(event["sequence"], event["progress"]) for event in backend.events] == [
        (1, 0), (2, 20), (3, 40), (4, 50)]
    [result] = backend.results
    output = executor.output
    assert result == {
        "job_id": "job-1", "status": "succeeded", "execution_validation": "PASSED", "failure_code": None,
        "lease_id": "lease-job-1", "sequence": 5, "artifacts": [{
            "artifact_id": result["artifacts"][0]["artifact_id"], "kind": "output",
            "checksum": "sha256:" + hashlib.sha256(output).hexdigest(), "size_bytes": len(output),
            "media_type": "text/plain"}]}
    # One job-wide log sequence: the advisory line sent before the runner started took the first number.
    assert [entry["message"] for entry in backend.progress] == ["Progress: phase=load"]
    assert [entry["sequence"] for entry in backend.progress + backend.logs] == [1, 2, 3]
    summary, preview = (entry["message"] for entry in backend.logs)
    assert summary.startswith("CPU inference succeeded: runtime " + PROFILE["id"])
    assert "context 256 tokens, max_tokens 16, threads 2, exit code 0" in summary
    assert "There was a fox. [local path]/secret" in preview
    [runner] = executor.runners
    assert executor.calls == ["runtime", "model"] and runner.cleaned
    spec = runner.spec
    assert spec["schema_version"] == JOB_REQUEST and spec["scope"] == "server_job_lease"
    assert spec["parameters"] == {"prompt": PROMPT, "max_tokens": 16, "context_tokens": 256, "threads": 2,
                                  "seed": 1, "timeout_seconds": 30, "log_limit_bytes": 1024 * 1024}
    assert spec["runtime_artifact"]["checksum"] == PROFILE["artifact"]["checksum"]
    assert spec["model_artifact"]["checksum"] == MODEL["checksum"]
    keys = [item.headers["Idempotency-Key"] for item in backend.requests if item.method == "POST"
            and "Authorization" in item.headers]
    assert len(keys) == len(set(keys))


def test_no_job_claims_once_per_cycle_and_never_executes(backend, tmp_path):
    executor = FakeExecutor(tmp_path)
    claims = []
    code, events = session(backend, executor, until=lambda event: event["state"] == "connected" and len(
        claims.append(1) or claims) >= 3)
    assert code == 0
    assert operations(backend) == ["jobs/claim"] * 2
    assert executor.calls == [] and job_events(events) == []


@pytest.mark.parametrize("change,code", [
    (lambda job, runtime, model: runtime.update(checksum="sha256:" + "0" * 64), "RUNTIME_PROFILE_MISMATCH"),
    (lambda job, runtime, model: runtime.update(download_bytes=True), "RUNTIME_PROFILE_MISMATCH"),
    (lambda job, runtime, model: runtime.update(license={"spdx_id": "MIT"}), "RUNTIME_PROFILE_MISMATCH"),
    (lambda job, runtime, model: runtime.update(profile_id="llama-cpp-other"), "RUNTIME_PROFILE_MISMATCH"),
    (lambda job, runtime, model: model.update(size_bytes=MAX_MODEL_BYTES + 1), "MODEL_TOO_LARGE"),
    (lambda job, runtime, model: model.update(gated=True), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(gated=0), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(format="safetensors"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(checksum="md5:00"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source="http://example.com/m.gguf"), "MODEL_NOT_ALLOWED"),
    # A GGUF source is the revision-pinned Hugging Face resolve URL of one .gguf file.
    (lambda job, runtime, model: model.update(source="https://example.com/m.gguf"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace(model["revision"], "main")),
     "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace(model["revision"], "f" * 40)),
     "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace("/resolve/", "/blob/")),
     "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace("tinyllamas/", "tinyllamas/../")),
     "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace(".gguf", ".bin")), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source=model["source"].replace("huggingface.co", "hf.co")),
     "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(revision="main"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(extra=1), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: job["configuration"].update(model_id="other"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: job["configuration"].update(workload="lora"), "JOB_WORKLOAD_UNSUPPORTED"),
    (lambda job, runtime, model: job["configuration"].update(backend="mlx"), "JOB_BACKEND_UNSUPPORTED"),
    (lambda job, runtime, model: job["configuration"].update(context_length=300), "JOB_CONTEXT_UNSUPPORTED"),
    (lambda job, runtime, model: job["configuration"].update(context_length=65536),
     "JOB_CONTEXT_UNSUPPORTED"),
    (lambda job, runtime, model: job["input"].update(max_tokens=2000), "JOB_INPUT_INVALID"),
    (lambda job, runtime, model: job.update(input=None), "JOB_INPUT_INVALID"),
    (lambda job, runtime, model: job["input"].update(prompt="a\x00b"), "JOB_INPUT_INVALID"),
])
def test_refused_job_reports_fixed_code_and_never_executes(backend, tmp_path, change, code):
    job, runtime, model = make_job(), lease_runtime(PROFILE), dict(MODEL)
    change(job, runtime, model)
    backend.add(job, runtime, model)
    executor = FakeExecutor(tmp_path)
    exit_code, events = session(backend, executor)
    assert exit_code == 0 and executor.calls == [] and executor.runners == []
    assert job_events(events) == [("claimed", None), ("refused", code), ("failed", code)]
    assert operations(backend) == ["jobs/claim", "jobs/job-1/events", "jobs/job-1/logs", "jobs/job-1/result"]
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "NOT_TESTED", code)
    assert backend.logs[0]["level"] == "error" and code in backend.logs[0]["message"]


def test_profile_for_another_platform_is_refused(tmp_path):
    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": dict(MODEL)}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, [], PLATFORM, SETTINGS)
    assert caught.value.code == "RUNTIME_PLATFORM_UNSUPPORTED"
    spec, digest = authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert validate_request(spec) == digest


def test_model_size_ceiling_boundary_is_authorized_then_too_large():
    model = dict(MODEL, size_bytes=MAX_MODEL_BYTES)
    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": model}
    spec, digest = authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert spec["model_artifact"]["download_bytes"] == MAX_MODEL_BYTES
    assert validate_request(spec) == digest
    model["size_bytes"] += 1
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert caught.value.code == "MODEL_TOO_LARGE"


# C9: a GGUF the server discovered on Hugging Face (Qwen/Qwen2.5-0.5B-Instruct-GGUF is not in the curated
# catalog) is leased with the same 8 keys and pinned the same way: repo commit sha, LFS sha256, file size.
DISCOVERED_GGUF = {
    "model_id": "hf-qwen-qwen2-5-0-5b-instruct-gguf-qwen2-5-0-5b-instruct-q8-0",
    "revision": "9217f5db79a29953eb74d5343926648285ec7e67",
    "source": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/9217f5db79a29953eb74d5343926648285ec7e67/"
              "qwen2.5-0.5b-instruct-q8_0.gguf",
    "checksum": "sha256:ca59ca7f13d0e15a8cfa77bd17e65d24f6844b554a7b6c12e07a5f89ff76844e",
    "size_bytes": 675710816, "format": "gguf", "license": "apache-2.0", "gated": False,
}


def discovered_gguf_job():
    return make_job(model_id=DISCOVERED_GGUF["model_id"], model_revision=DISCOVERED_GGUF["revision"])


def test_discovered_gguf_from_another_repo_is_authorized_and_pinned_like_a_curated_one():
    lease = {"job": discovered_gguf_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": dict(DISCOVERED_GGUF)}
    spec, digest = authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert validate_request(spec) == digest
    artifact = spec["model_artifact"]
    assert (artifact["name"], artifact["version"], artifact["source"], artifact["checksum"],
            artifact["download_bytes"], artifact["license"]) == (
        DISCOVERED_GGUF["model_id"], DISCOVERED_GGUF["revision"], DISCOVERED_GGUF["source"],
        DISCOVERED_GGUF["checksum"], DISCOVERED_GGUF["size_bytes"], "apache-2.0")
    assert spec["model_layout"]["files"] == [{"path": "model.gguf", "role": "weights",
                                              "checksum": DISCOVERED_GGUF["checksum"],
                                              "size_bytes": DISCOVERED_GGUF["size_bytes"]}]


def test_discovered_gguf_job_runs_through_the_lease_path(backend, tmp_path):
    backend.add(discovered_gguf_job(), model=dict(DISCOVERED_GGUF))
    executor = FakeExecutor(tmp_path)
    code, events = session(backend, executor)
    assert code == 0 and job_events(events) == [("claimed", None), ("succeeded", None)]
    [runner] = executor.runners
    assert runner.spec["model_artifact"]["checksum"] == DISCOVERED_GGUF["checksum"]


@pytest.mark.parametrize("change", [
    lambda model: model.update(source=model["source"].replace(model["revision"], "main")),
    lambda model: model.update(source=model["source"].replace("/resolve/", "/tree/")),
    lambda model: model.update(checksum="sha256:" + "0" * 63),
    lambda model: model.update(gated=True),
    lambda model: model.pop("license"),
])
def test_discovered_gguf_keeps_the_integrity_refusals(change):
    model = dict(DISCOVERED_GGUF)
    change(model)
    lease = {"job": discovered_gguf_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": model}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert caught.value.code == "MODEL_NOT_ALLOWED"



def test_every_mapped_failure_code_fits_the_backend_pattern():
    # backend/models.py JOB_FAILURE_PATTERN
    pattern = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
    assert all(pattern.fullmatch(code) for code in _ERROR_CODES.values())
    assert _ERROR_CODES["artifact_insufficient_storage"] == "ARTIFACT_INSUFFICIENT_STORAGE"


class StorageExecutor(FakeExecutor):
    """Real cache acquisition for one stage, refused by a too-small free-space reading."""

    def __init__(self, workspace, stage):
        super().__init__(workspace)
        self.local = LocalExecutor(workspace, SETTINGS)
        self.stage = stage

    def acquire_runtime(self, spec, digest, cancel_event):
        if self.stage != "runtime":
            return super().acquire_runtime(spec, digest, cancel_event)
        self.calls.append("runtime")
        return self.local.acquire_runtime(spec, digest, cancel_event)

    def acquire_model(self, spec, digest, cancel_event):
        self.calls.append("model")
        return self.local.acquire_model(spec, digest, cancel_event)


@pytest.mark.parametrize("stage", ["runtime", "model"])
def test_insufficient_cache_space_fails_with_storage_code_before_download(backend, tmp_path,
                                                                         monkeypatch, stage):
    size = PROFILE["artifact"]["download_bytes"] if stage == "runtime" else MODEL["size_bytes"]
    free = model_cache.required_free_bytes(size) - 1
    monkeypatch.setattr(model_cache.shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=free, used=0, free=free))
    monkeypatch.setattr(model_cache, "_open_url", lambda *args, **kwargs: pytest.fail("downloaded"))
    backend.add(make_job())
    executor = StorageExecutor(tmp_path, stage)
    code, events = session(backend, executor)
    assert code == 0 and executor.runners == []
    assert executor.calls == (["runtime"] if stage == "runtime" else ["runtime", "model"])
    assert job_events(events)[-1] == ("failed", "ARTIFACT_INSUFFICIENT_STORAGE")
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "NOT_TESTED", "ARTIFACT_INSUFFICIENT_STORAGE")


def test_runner_timeout_is_failed_with_fixed_code(backend, tmp_path):
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="timeout")
    code, events = session(backend, executor)
    assert job_events(events)[-1] == ("failed", "RUNNER_TIMEOUT")
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["artifacts"]) == ("failed", "FAILED", [])
    assert "CPU inference timed_out" in backend.logs[0]["message"]
    assert not executor.runners[0].cleaned


def test_server_cancel_stops_process_and_reports_cancelled_while_heartbeats_continue(backend, tmp_path):
    seen = {}

    def on_wait(runner):
        def cancel_later():
            start = backend.heartbeats
            while backend.heartbeats < start + 3:
                time.sleep(0.01)
            seen["heartbeats"] = backend.heartbeats - start
            backend.request_cancel()
        threading.Thread(target=cancel_later, daemon=True).start()

    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=on_wait)
    code, events = session(backend, executor)
    assert seen["heartbeats"] >= 3
    assert executor.runners[0].requests[0] == "cancelled"
    assert job_events(events)[-1] == ("cancelled", None)
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "cancelled", "NOT_TESTED", None)


def test_lost_lease_stops_process_and_reports_nothing(backend, tmp_path):
    def on_wait(runner):
        backend.lease_conflict = True

    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=on_wait)
    code, events = session(backend, executor)
    assert code == 0
    assert executor.runners[0].requests[0] == "stopped"
    assert job_events(events)[-2:] == [("lease_lost", None), ("stop_pending", None)]
    assert backend.results == [] and backend.logs == []


def stop_settled(event):
    return event.get("schema_version") == "agent-job-v1" and event["state"] in {"stop_confirmed", "stop_unconfirmed"}


def stop_requests(backend):
    return [item for item in backend.requests if item.path.endswith("/stop-confirmation")]


def test_expired_lease_stops_the_run_then_confirms_the_stop(backend, tmp_path):
    backend.ttl = 0.6
    seen = []

    def on_wait(runner):
        # The API stays reachable for heartbeats but every renewal fails until the lease runs out.
        backend.overrides["renew"].extend({"status": 503} for _ in range(1000))
        backend.on_stop = lambda: seen.append(list(runner.requests))

    backend.add(make_job())
    # One round meets a server that still sees the lease (409), the next is retried within the call.
    backend.overrides["stop"].extend([{"status": 409}, {"status": 503}])
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=on_wait)
    code, events = session(backend, executor, until=stop_settled)
    assert code == 0
    assert executor.runners[0].requests == ["stopped"]
    assert job_events(events)[-3:] == [("lease_lost", None), ("stop_pending", None), ("stop_confirmed", None)]
    # The server first heard of the stop after the process group was stopped and reaped.
    assert seen == [["stopped"]]
    assert backend.stops == ["job-1"] and backend.results == [] and backend.logs == []
    assert [item.body for item in stop_requests(backend)] == [{"lease_id": "lease-job-1"}] * 3


def test_undelivered_result_is_recorded_as_a_stop_once_the_lease_lapses(backend, tmp_path):
    backend.ttl = 0.6
    backend.add(make_job())
    backend.overrides["result"].extend({"status": 503} for _ in range(3))
    code, events = session(backend, FakeExecutor(tmp_path), until=stop_settled)
    assert code == 0
    assert job_events(events)[-3:] == [("result_unreported", "unavailable"), ("stop_pending", None),
                                       ("stop_confirmed", None)]
    assert backend.results == [] and backend.stops == ["job-1"]
    assert len([item for item in backend.requests if item.path.endswith("/result")]) == 3


def test_conflicting_confirmations_are_bounded(backend, tmp_path):
    from compass_agent.job_worker import STOP_CONFIRM_ROUNDS

    backend.ttl = 0.3
    backend.overrides["stop"].extend({"status": 409} for _ in range(STOP_CONFIRM_ROUNDS + 5))
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=lambda runner: setattr(backend, "lease_conflict", True))
    code, events = session(backend, executor, until=stop_settled)
    assert code == 0
    assert job_events(events)[-1] == ("stop_unconfirmed", "conflict")
    assert len(stop_requests(backend)) == STOP_CONFIRM_ROUNDS and backend.stops == []


def test_stop_still_owed_when_the_agent_stops_is_confirmed_after_restart(backend, tmp_path):
    state = tmp_path / "pending-stops.json"
    backend.ttl = 0.3
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=lambda runner: setattr(backend, "lease_conflict", True))

    def pending(event):
        return event.get("schema_version") == "agent-job-v1" and event["state"] == "stop_pending"

    # The process exits right after the stop is queued, before its lease has expired by the local clock.
    code, events = session(backend, executor, until=pending, state_path=state)
    assert code == 0 and job_events(events)[-2:] == [("lease_lost", None), ("stop_pending", None)]
    assert stop_requests(backend) == [] and state.stat().st_mode & 0o777 == 0o600
    assert list(json.loads(state.read_text())) == ["job-1"]

    # A new agent process with the same workspace confirms it after its first heartbeats (bounded wait).
    backend.lease_conflict = False
    deadline = time.monotonic() + 10
    code, events = session(backend, FakeExecutor(tmp_path), state_path=state,
                           until=lambda event: stop_settled(event) or time.monotonic() > deadline)
    assert code == 0 and job_events(events) == [("stop_confirmed", None)]
    assert backend.stops == ["job-1"] and not state.exists()


def test_unreadable_or_invalid_pending_stops_are_ignored(backend, tmp_path):
    from compass_agent.job_worker import STOP_CONFIRM_ROUNDS

    state = tmp_path / "pending-stops.json"
    past = "2026-01-01T00:00:00+00:00"
    state.write_text(json.dumps({
        "job-9": {"lease_id": "lease-job-9", "not_before": past, "rounds": 1},
        "bad id!": {"lease_id": "lease-x", "not_before": past, "rounds": 1},
        "job-2": {"lease_id": "lease-job-2", "not_before": "yesterday", "rounds": 1},
        "job-3": {"lease_id": "lease-job-3", "not_before": "2026-01-01T00:00:00", "rounds": 1},
        "job-4": {"lease_id": "lease-job-4", "not_before": past, "rounds": STOP_CONFIRM_ROUNDS + 1},
        "job-5": "lease-job-5"}))
    code, events = session(backend, FakeExecutor(tmp_path), until=stop_settled, state_path=state)
    assert code == 0
    # Only the well-formed entry is sent; this server never leased job-9, so it is dropped as unconfirmed.
    assert [item.path.split("/")[-2] for item in stop_requests(backend)] == ["job-9"]
    assert job_events(events)[-1][0] == "stop_unconfirmed" and not state.exists()

    state.write_text("{not json")
    code, events = session(backend, FakeExecutor(tmp_path), until=lambda event: event.get("state") == "connected",
                           state_path=state)
    assert code == 0 and len(stop_requests(backend)) == 1


@pytest.mark.parametrize("status,reason,code", [(403, "forbidden", 0), (401, "auth_required", 2)])
def test_rejected_confirmation_is_dropped_and_401_ends_the_session(backend, tmp_path, status, reason, code):
    backend.ttl = 0.3
    backend.overrides["stop"].append({"status": status})
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=lambda runner: setattr(backend, "lease_conflict", True))
    result, events = session(backend, executor, until=stop_settled)
    assert result == code
    assert ("stop_unconfirmed", reason) in job_events(events)
    assert len(stop_requests(backend)) == 1 and backend.stops == []
    if status == 401:
        assert events[-1]["state"] == "connection_failed" and events[-1]["reason"] == "auth_required"


def test_unconfirmed_process_cleanup_is_never_reported_as_stopped(backend, tmp_path):
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="stuck", on_wait=lambda runner: setattr(backend, "lease_conflict", True))
    code, events = session(backend, executor, until=stop_settled)
    assert code == 0
    assert job_events(events)[-2:] == [("lease_lost", None), ("stop_unconfirmed", "cleanup_unconfirmed")]
    assert stop_requests(backend) == []


def test_unauthorized_renewal_ends_session_and_stops_process(backend, tmp_path):
    def on_wait(runner):
        backend.revoked = True

    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=on_wait)
    code, events = session(backend, executor)
    assert code == 2
    assert executor.runners[0].requests[0] == "stopped"
    assert {"state": "connection_failed", "reason": "auth_required"} in [
        {"state": event["state"], "reason": event["reason"]} for event in events]
    assert backend.results == [] and backend.logs == []
    assert not any(item.path.endswith("/result") for item in backend.requests)


def test_local_stop_never_reports_success(backend, tmp_path):
    stop_session = threading.Event()

    def on_wait(runner):
        stop_session.set()

    backend.add(make_job())
    executor = FakeExecutor(tmp_path, behavior="hang", on_wait=on_wait)
    code, events = session(backend, executor, until=lambda event: stop_session.is_set())
    assert code == 0 and executor.runners[0].requests[0] == "stopped"
    [result] = backend.results
    assert (result["status"], result["failure_code"]) == ("failed", "RUNNER_STOPPED")


def test_lost_responses_are_retried_with_the_same_key_and_applied_once(backend, tmp_path):
    backend.overrides["claim"].append({"drop_after": True})
    backend.overrides["event"].append({"drop": True})
    backend.overrides["logs"].append({"drop_after": True})
    backend.overrides["result"].extend([{"status": 503}, {"drop_after": True}])
    backend.add(make_job())
    code, events = session(backend, FakeExecutor(tmp_path))
    assert job_events(events)[-1] == ("succeeded", None)
    assert len(backend.results) == 1 and len(backend.events) == 4 and len(backend.logs) == 2
    for suffix, count, unique in (("/claim", 2, 1), ("/events", 5, 4), ("/logs", 2, 1), ("/result", 3, 1)):
        posts = [item for item in backend.requests if item.path.endswith(suffix) and not advisory(item.body)]
        assert len(posts) == count
        assert len({item.headers["Idempotency-Key"] for item in posts}) == unique
        for item in posts:
            same = [other for other in posts if other.headers["Idempotency-Key"] == item.headers["Idempotency-Key"]]
            assert {other.raw for other in same} == {item.raw}


def test_output_preview_and_log_uploads_are_bounded(backend, tmp_path):
    noise = ("\x1b[31m" + str(tmp_path) + "/x \x07" + "story " * 20000).encode()
    backend.add(make_job())
    executor = FakeExecutor(tmp_path, output=noise)
    session(backend, executor)
    preview = backend.logs[1]["message"]
    assert preview.startswith("Output preview (first {} characters of {} bytes)".format(
        MAX_PREVIEW_CHARS, len(noise)))
    assert len(preview) <= 4096 and "\x1b" not in preview and "\x07" not in preview
    assert preview.split("\n", 1)[1].startswith("[31m[local path]/x story")
    assert all(len(item.raw) <= 64 * 1024 for item in backend.requests)


def test_client_refuses_oversized_or_malformed_log_uploads_before_sending(backend):
    client = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    client.enroll(SECRET)
    sent = len(backend.requests)

    def entry(sequence, message="ok"):
        return {"log_id": "log_" + str(sequence), "sequence": sequence, "recorded_at": stamp(),
                "level": "info", "message": message}

    for entries, code in (([], "invalid_job_upload"),
                          ([entry(index) for index in range(1, 102)], "invalid_job_upload"),
                          ([entry(1, "x" * 4097)], "invalid_job_upload"),
                          ([dict(entry(1), path="/tmp")], "invalid_job_upload"),
                          ([entry(index, "x" * 4096) for index in range(1, 101)], "job_upload_too_large")):
        with pytest.raises(ConnectionFailure) as caught:
            client.upload_logs("job-1", "lease-1", entries)
        assert caught.value.code == code
    with pytest.raises(ConnectionFailure) as caught:
        client.submit_result("job-1", "lease-1", 1, "failed", "PASSED", None, [])
    assert caught.value.code == "invalid_job_upload"
    assert len(backend.requests) == sent


def test_job_request_is_not_accepted_by_the_development_cli(tmp_path, capsys):
    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": dict(MODEL)}
    spec, _ = authorize(lease, TABLE, PLATFORM, SETTINGS)
    path = tmp_path / "job.json"
    path.write_text(json.dumps(spec))
    assert runner_cli.main(["review", "--request", str(path)]) == 2
    assert "development_request_required" in capsys.readouterr().err
    mismatched = dict(spec, scope="local_development_only")
    with pytest.raises(PlanError) as caught:
        validate_request(mismatched)
    assert caught.value.code == "invalid_runner_request"


def test_short_lease_is_renewed_before_expiry_independent_of_heartbeat_interval(backend, tmp_path):
    backend.ttl = 0.3
    backend.add(make_job())
    code, events = session(backend, FakeExecutor(tmp_path, behavior="slow"), interval=5.0)
    assert job_events(events)[-1] == ("succeeded", None)
    renewals = [item for item in backend.requests if item.path.endswith("/lease")]
    assert len(renewals) >= 4 and backend.heartbeats == 1


def test_cli_rejects_missing_job_workspace_before_enrollment(backend, tmp_path, capsys):
    from compass_agent import cli

    code = cli.main(["connect", "--server-url", backend.url, "--host-id", "host-1", "--runner-id", "runner-1",
                     "--heartbeat-interval", "1", "--allow-insecure-loopback", "--enrollment-secret-stdin",
                     "--job-workspace", str(tmp_path / "missing")])
    assert code == 2 and backend.requests == []
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid_input_or_io"


class TamperedRunner(FakeRunner):
    def wait(self):
        (self.job_dir / "stdout.log").write_bytes(b"")
        return {"state": "failed", "error": "staged_model_modified", "runtime_retained": False,
                "process": {"state": "succeeded", "returncode": 0, "stdout_bytes": 0, "stderr_bytes": 0}}


class TamperedExecutor(FakeExecutor):
    def runner(self, spec, runtime_path, model_path, digest):
        runner = TamperedRunner(self, spec)
        self.runners.append(runner)
        return runner


def test_model_modified_through_its_link_fails_verification(backend, tmp_path):
    backend.add(make_job())
    code, events = session(backend, TamperedExecutor(tmp_path))
    assert job_events(events)[-1] == ("failed", "ARTIFACT_VERIFICATION_FAILED")
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["artifacts"]) == (
        "failed", "FAILED", [])


@pytest.mark.parametrize("same_device,code", [
    (False, "insufficient_workspace"),  # the job would have to copy the model
    (True, "artifact_insufficient_storage"),  # linked: only the cache needs space
])
def test_job_copy_space_is_checked_before_download_only_across_filesystems(
        tmp_path, monkeypatch, same_device, code):
    from compass_agent import job_worker

    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(PROFILE), "model": dict(MODEL)}
    spec, digest = authorize(lease, TABLE, PLATFORM, SETTINGS)
    monkeypatch.setattr(job_worker, "_same_device", lambda first, second: same_device)
    monkeypatch.setattr(model_cache.shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=1, used=0, free=1))
    monkeypatch.setattr(model_cache, "_open_url", lambda *args, **kwargs: pytest.fail("downloaded"))
    with pytest.raises(PlanError) as caught:
        LocalExecutor(tmp_path, SETTINGS).acquire_model(spec, digest, None)
    assert caught.value.code == code


LINUX_X64 = ("linux", "x86_64")
CUDA13_X64 = next(p for p in TABLE if p["id"] == "llama-cpp-b12110-cuda13-linux-x86-64")


def linux_x64(monkeypatch):
    from compass_agent import runner_contract

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "x86_64")


def test_lease_runtime_v2_copies_accelerator_and_extra_archives():
    cpu = lease_runtime(PROFILE)
    assert cpu["accelerator"] is None and cpu["extra_artifacts"] == []
    gpu = lease_runtime(CUDA13_X64)
    assert gpu["backend"] == "cuda" and gpu["accelerator"] == CUDA13_X64["accelerator"]
    assert gpu["extra_artifacts"] == CUDA13_X64["extra_artifacts"]
    gpu["accelerator"]["device"] = "changed"
    assert CUDA13_X64["accelerator"]["device"] == "CUDA0"  # a copy, never the packaged table


@pytest.mark.parametrize("change", [
    lambda runtime: runtime.pop("accelerator"),  # a v1-shaped lease
    lambda runtime: runtime.pop("extra_artifacts"),
    lambda runtime: runtime.update(accelerator=dict(CUDA13_X64["accelerator"])),
    lambda runtime: runtime.update(extra_artifacts=list(CUDA13_X64["extra_artifacts"])),
    lambda runtime: runtime.update(backend="cuda"),
])
def test_lease_runtime_must_copy_the_v2_profile_exactly(change):
    runtime = lease_runtime(PROFILE)
    change(runtime)
    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None, "runtime": runtime, "model": dict(MODEL)}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert caught.value.code == "RUNTIME_PROFILE_MISMATCH"


def test_gpu_profile_of_another_platform_is_not_accepted():
    other = next(p for p in TABLE if p["accelerator"] and p["platform"] != PROFILE["platform"])
    lease = {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(other), "model": dict(MODEL)}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, PLATFORM, SETTINGS)
    assert caught.value.code == "RUNTIME_PROFILE_MISMATCH"


def test_gpu_job_rechecks_the_machine_then_runs_with_extra_archives(backend, tmp_path, monkeypatch):
    linux_x64(monkeypatch)
    checks = []
    backend.add(make_job(), runtime=lease_runtime(CUDA13_X64))
    executor = FakeExecutor(tmp_path)
    code, events = session(backend, executor, platform=LINUX_X64,
                           accelerator_check=lambda accelerator, platform: checks.append(
                               (accelerator, platform)) or True)
    assert code == 0 and job_events(events)[-1] == ("succeeded", None)
    assert checks == [(CUDA13_X64["accelerator"], LINUX_X64)]
    assert executor.calls == ["runtime", "extras", "model"]
    [runner] = executor.runners
    assert runner.extra_paths == [tmp_path / "extra-0.archive"]
    assert runner.spec["accelerator"]["device"] == "CUDA0"
    messages = [item["message"] for item in backend.events]
    assert "GPU inference started (cuda, CUDA0)" in messages
    assert backend.logs[0]["message"].startswith("GPU (cuda, CUDA0) inference succeeded: runtime "
                                                 "llama-cpp-b12110-cuda13-linux-x86-64")


@pytest.mark.parametrize("check", [lambda accelerator, platform: False,
                                   lambda accelerator, platform: None,
                                   lambda accelerator, platform: 1 / 0])
def test_gpu_job_without_a_usable_gpu_is_refused_before_any_download(backend, tmp_path, monkeypatch, check):
    linux_x64(monkeypatch)
    backend.add(make_job(), runtime=lease_runtime(CUDA13_X64))
    executor = FakeExecutor(tmp_path)
    code, events = session(backend, executor, platform=LINUX_X64, accelerator_check=check)
    assert code == 0 and executor.calls == [] and executor.runners == []
    assert job_events(events) == [("claimed", None), ("refused", "GPU_UNAVAILABLE"), ("failed", "GPU_UNAVAILABLE")]
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "NOT_TESTED", "GPU_UNAVAILABLE")


class GpuFailureRunner(FakeRunner):
    def wait(self):
        (self.job_dir / "stdout.log").write_bytes(b"")
        return {"state": "failed", "error": self.executor.error, "runtime_retained": False,
                "gpu_offload": {"device": None, "offloaded_layers": 3, "total_layers": 29},
                "process": {"state": "succeeded", "returncode": 0, "stdout_bytes": 0, "stderr_bytes": 0}}


class GpuFailureExecutor(FakeExecutor):
    def __init__(self, workspace, error):
        super().__init__(workspace)
        self.error = error

    def runner(self, spec, runtime_path, model_path, digest, extra_paths=None):
        runner = GpuFailureRunner(self, spec)
        self.runners.append(runner)
        return runner


@pytest.mark.parametrize("error,code", [("gpu_unavailable", "GPU_UNAVAILABLE"),
                                        ("gpu_offload_incomplete", "GPU_OFFLOAD_INCOMPLETE")])
def test_gpu_run_without_full_offload_is_a_failed_validation(backend, tmp_path, monkeypatch, error, code):
    linux_x64(monkeypatch)
    backend.add(make_job(), runtime=lease_runtime(CUDA13_X64))
    code_, events = session(backend, GpuFailureExecutor(tmp_path, error), platform=LINUX_X64,
                            accelerator_check=lambda accelerator, platform: True)
    assert job_events(events)[-1] == ("failed", code)
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"], result["artifacts"]) == (
        "failed", "FAILED", code, [])
    assert any(item["message"] == "GPU offload: device not initialized, 3/29 layers" for item in backend.logs)


def test_new_failure_codes_fit_the_backend_pattern():
    from compass_agent.job_worker import _RUN_ERRORS

    pattern = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
    assert all(pattern.fullmatch(code) for code, _ in _RUN_ERRORS.values())
    assert pattern.fullmatch("GPU_UNAVAILABLE")


MACOS_ARM = ("macos", "aarch64")
MLX = next(p for p in TABLE if p["runtime"]["backend"] == "mlx")
METAL = next(p for p in TABLE if p["id"] == "llama-cpp-b12110-metal-macos-aarch64")


def macos_arm(monkeypatch):
    from compass_agent import runner_contract

    monkeypatch.setattr(runner_contract.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner_contract.platform, "machine", lambda: "arm64")


def mlx_model():
    from test_mlx_contract import lease_model

    return lease_model()


def mlx_job(**configuration):
    model = mlx_model()
    return make_job(**{"backend": "mlx", "backend_version": "0.32.2", "model_id": model["model_id"],
                       "model_revision": model["revision"], "quantization": "8bit", **configuration})


class MlxRunnerFake(FakeRunner):
    def wait(self):
        manifest = super().wait()
        if manifest["state"] == "succeeded":
            manifest.update(prompt_format={"mode": "chat_template", "thinking": "disabled"}, performance={
                "load_ms": None, "prompt_tokens": 144, "prompt_tokens_per_second": 312.06, "generated_tokens": 128,
                "generation_tokens_per_second": 396.37, "offloaded_layers": None, "total_layers": None,
                "peak_memory_gb": 0.92})
        return manifest


class MlxExecutor(FakeExecutor):
    def acquire_model_files(self, spec, digest, cancel_event):
        assert validate_request(spec) == digest
        self.calls.append("model_files")
        return [self.workspace / item["path"] for item in spec["model"]["files"]]

    def mlx_runner(self, spec, runtime_path, wheel_paths, model_paths, digest):
        runner = MlxRunnerFake(self, spec)
        runner.paths = (runtime_path, wheel_paths, model_paths)
        self.runners.append(runner)
        return runner


def test_mlx_lease_maps_to_an_mlx_request(monkeypatch):
    macos_arm(monkeypatch)
    lease = {"job": mlx_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(MLX), "model": mlx_model()}
    spec, digest = authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert validate_request(spec) == digest
    assert spec["schema_version"] == "agent-job-mlx-run-v1" and spec["accelerator"] == MLX["accelerator"]
    assert len(spec["runtime_extras"]) == len(MLX["extra_artifacts"]) == 38
    assert spec["model"]["files"] == lease["model"]["files"]


@pytest.mark.parametrize("change,code", [
    (lambda job, runtime, model: job["configuration"].update(backend="llama.cpp"), "JOB_BACKEND_UNSUPPORTED"),
    (lambda job, runtime, model: model.update(format="gguf"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.pop("files"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model["files"][0].update(checksum="sha256:" + "0" * 64), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(size_bytes=model["size_bytes"] + 1), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model.update(source="https://huggingface.co/a/b/tree/main"), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: model["files"].reverse(), "MODEL_NOT_ALLOWED"),
    (lambda job, runtime, model: runtime["extra_artifacts"].pop(), "RUNTIME_PROFILE_MISMATCH"),
    (lambda job, runtime, model: runtime.update(backend="metal"), "RUNTIME_PROFILE_MISMATCH"),
])
def test_mlx_lease_must_pair_the_mlx_profile_with_the_pinned_file_set(monkeypatch, change, code):
    macos_arm(monkeypatch)
    job, runtime, model = mlx_job(), lease_runtime(MLX), mlx_model()
    change(job, runtime, model)
    lease = {"job": job, "lease_id": "lease-1", "expires_at": None, "runtime": runtime, "model": model}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == code


def test_llama_profile_never_runs_an_mlx_job_or_an_mlx_model(monkeypatch):
    macos_arm(monkeypatch)
    lease = {"job": mlx_job(), "lease_id": "lease-1", "expires_at": None,
             "runtime": lease_runtime(METAL), "model": dict(MODEL)}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == "JOB_BACKEND_UNSUPPORTED"
    lease.update(job=make_job(), model=mlx_model())
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == "MODEL_NOT_ALLOWED"


def test_mlx_job_rechecks_gpu_and_macos_then_runs_with_wheels_and_model_files(backend, tmp_path, monkeypatch):
    macos_arm(monkeypatch)
    checks = []
    backend.add(mlx_job(), runtime=lease_runtime(MLX), model=mlx_model())
    executor = MlxExecutor(tmp_path)
    code, events = session(backend, executor, platform=MACOS_ARM, os_version=lambda: (26, 0),
                           accelerator_check=lambda accelerator, platform: checks.append(
                               (accelerator, platform)) or True)
    assert code == 0 and job_events(events)[-1] == ("succeeded", None)
    assert checks == [(MLX["accelerator"], MACOS_ARM)]
    assert executor.calls == ["runtime", "extras", "model_files"]
    [runner] = executor.runners
    assert len(runner.paths[1]) == 38 and len(runner.paths[2]) == 9
    assert [item["message"] for item in backend.events] == [
        "Agent checks passed; preparing pinned runtime and model", "Pinned Python runtime and wheel closure verified",
        "Pinned model files verified", "GPU inference started (mlx, gpu)"]
    messages = [item["message"] for item in backend.logs]
    assert messages[0].startswith("GPU (mlx, gpu) inference succeeded: runtime mlx-lm-0-32-2-macos-aarch64, "
                                  "model qwen3-0-6b-mlx@11de96878523501bcaa86104e3c186de07ff9068, context 256 "
                                  "tokens, max_tokens 16, exit code 0")
    assert "threads" not in messages[0]
    assert messages[1] == ("Performance: backend=mlx device=gpu offloaded_layers=unknown prompt_tokens=144 "
                           "prompt_tokens_per_second=312.06 generated_tokens=128 generation_tokens_per_second=396.37 "
                           "load_ms=unknown prompt_format=chat_template thinking=disabled speculative=none")
    assert messages[2] == "MLX peak memory: 0.920 GB"
    assert not any(message.startswith("GPU offload:") for message in messages)
    [result] = backend.results
    assert (result["status"], result["execution_validation"], len(result["artifacts"])) == ("succeeded", "PASSED", 1)


# C9: an MLX model the server discovered on Hugging Face is not in contracts/mlx-model-manifests.json;
# the lease's own ``files`` list is its manifest, bound by the catalog checksum (canonical digest).
DISCOVERED_MLX_REPO, DISCOVERED_MLX_REVISION = "test-only/Discovered-0.5B-Instruct-8bit", "d" * 40
DISCOVERED_MLX_FILES = {"config.json": 783, "model.safetensors": 525045902, "tokenizer.json": 7031673,
                        "tokenizer_config.json": 7308}


def discovered_mlx_file(path, size):
    return {"path": path,
            "source": f"https://huggingface.co/{DISCOVERED_MLX_REPO}/resolve/{DISCOVERED_MLX_REVISION}/{path}",
            "checksum": "sha256:" + hashlib.sha256(path.encode()).hexdigest(), "size_bytes": size}


def discovered_mlx_model(files=None):
    from compass_agent.mlx_contract import model_checksum

    files = [discovered_mlx_file(path, size) for path, size in sorted(
        (DISCOVERED_MLX_FILES if files is None else files).items())]
    return {"model_id": "hf-test-only-discovered-0-5b-instruct-8bit", "revision": DISCOVERED_MLX_REVISION,
            "source": f"https://huggingface.co/{DISCOVERED_MLX_REPO}/tree/{DISCOVERED_MLX_REVISION}",
            "checksum": model_checksum(DISCOVERED_MLX_REPO, DISCOVERED_MLX_REVISION, files),
            "size_bytes": sum(item["size_bytes"] for item in files), "format": "mlx", "license": "apache-2.0",
            "gated": False, "files": files}


def discovered_mlx_lease(model):
    job = make_job(backend="mlx", backend_version="0.32.2", model_id=model["model_id"],
                   model_revision=model["revision"], quantization="8bit")
    return {"job": job, "lease_id": "lease-1", "expires_at": None, "runtime": lease_runtime(MLX), "model": model}


def test_discovered_mlx_with_matching_digest_is_authorized(monkeypatch):
    macos_arm(monkeypatch)
    model = discovered_mlx_model()
    spec, digest = authorize(discovered_mlx_lease(model), TABLE, MACOS_ARM, SETTINGS)
    assert validate_request(spec) == digest
    assert (spec["model"]["repo"], spec["model"]["checksum"], spec["model"]["files"]) == (
        DISCOVERED_MLX_REPO, model["checksum"], model["files"])


def test_discovered_mlx_job_runs_through_the_lease_path(backend, tmp_path, monkeypatch):
    macos_arm(monkeypatch)
    lease = discovered_mlx_lease(discovered_mlx_model())
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    executor = MlxExecutor(tmp_path)
    code, events = session(backend, executor, platform=MACOS_ARM, os_version=lambda: (26, 0),
                           accelerator_check=lambda accelerator, platform: True)
    assert code == 0 and job_events(events)[-1] == ("succeeded", None)
    assert executor.calls == ["runtime", "extras", "model_files"]
    assert len(executor.runners[0].paths[2]) == len(DISCOVERED_MLX_FILES)


def _drop_tokenizer(model):
    model["files"] = [item for item in model["files"] if item["path"] != "tokenizer.json"]
    model["size_bytes"] -= DISCOVERED_MLX_FILES["tokenizer.json"]


def _add_vocab(model):
    model["files"].append(discovered_mlx_file("vocab.json", 2776833))
    model["size_bytes"] += 2776833


@pytest.mark.parametrize("change", [
    # Digest mismatch: one file's sha256 differs from the list the catalog checksum was made from.
    lambda model: model["files"][1].update(checksum="sha256:" + "0" * 64),
    lambda model: model.update(checksum="sha256:" + "0" * 64),
    # Missing file / extra file: the list no longer hashes to the catalog checksum (sizes kept consistent).
    _drop_tokenizer,
    _add_vocab,
    # A self-consistent list (checksum recomputed) that mlx-lm could not load: no config.json / no weights.
    lambda model: model.update(discovered_mlx_model({"model.safetensors": 1, "tokenizer.json": 1})),
    lambda model: model.update(discovered_mlx_model({"config.json": 1, "tokenizer.json": 1})),
    # Unpinned or inconsistent sources.
    lambda model: model["files"][0].update(source=model["files"][0]["source"].replace(
        DISCOVERED_MLX_REVISION, "main")),
    lambda model: model.update(source=f"https://huggingface.co/{DISCOVERED_MLX_REPO}/tree/main"),
    lambda model: model.update(source=f"https://huggingface.co/other/repo/tree/{DISCOVERED_MLX_REVISION}"),
    lambda model: model["files"][0].update(size_bytes=MAX_MODEL_BYTES + 1),
])
def test_discovered_mlx_without_a_consistent_pinned_file_list_is_refused(monkeypatch, change):
    macos_arm(monkeypatch)
    model = discovered_mlx_model()
    change(model)
    lease = discovered_mlx_lease(model)
    lease["job"]["configuration"].update(model_id=model["model_id"], model_revision=model["revision"])
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == "MODEL_NOT_ALLOWED"



@pytest.mark.parametrize("os_version,gpu", [(lambda: (15, 7), True), (lambda: None, True), (lambda: (27, 2), False),
                                            (lambda: 1 / 0, True)])
def test_mlx_job_on_an_older_macos_or_without_the_gpu_is_refused_before_download(
        backend, tmp_path, monkeypatch, os_version, gpu):
    macos_arm(monkeypatch)
    backend.add(mlx_job(), runtime=lease_runtime(MLX), model=mlx_model())
    executor = MlxExecutor(tmp_path)
    code, events = session(backend, executor, platform=MACOS_ARM, os_version=os_version,
                           accelerator_check=lambda accelerator, platform: gpu)
    assert code == 0 and executor.calls == [] and executor.runners == []
    assert job_events(events) == [("claimed", None), ("refused", "GPU_UNAVAILABLE"), ("failed", "GPU_UNAVAILABLE")]


class MlxFailureExecutor(MlxExecutor):
    def __init__(self, workspace, start_error=None, run_error=None):
        super().__init__(workspace)
        self.start_error, self.run_error = start_error, run_error

    def mlx_runner(self, spec, runtime_path, wheel_paths, model_paths, digest):
        runner = super().mlx_runner(spec, runtime_path, wheel_paths, model_paths, digest)
        executor = self

        def start():
            if executor.start_error:
                raise PlanError(executor.start_error)
            return runner

        def wait():
            (runner.job_dir / "stdout.log").write_bytes(b"")
            return {"state": "failed", "error": executor.run_error, "runtime_retained": False,
                    "process": {"state": "succeeded", "returncode": 0, "stdout_bytes": 0, "stderr_bytes": 0}}

        runner.start, runner.wait = start, wait
        return runner


@pytest.mark.parametrize("start_error,run_error,code,validation", [
    ("runtime_install_failed", None, "RUNTIME_INSTALL_FAILED", "NOT_TESTED"),
    (None, "gpu_unavailable", "GPU_UNAVAILABLE", "FAILED"),
    (None, "generation_missing", "RUNNER_OUTPUT_INVALID", "FAILED"),
    (None, "runtime_configuration_mismatch", "RUNTIME_CONFIGURATION_MISMATCH", "FAILED"),
])
def test_mlx_failures_report_fixed_codes(backend, tmp_path, monkeypatch, start_error, run_error, code, validation):
    macos_arm(monkeypatch)
    backend.add(mlx_job(), runtime=lease_runtime(MLX), model=mlx_model())
    code_, events = session(backend, MlxFailureExecutor(tmp_path, start_error, run_error), platform=MACOS_ARM,
                            os_version=lambda: (26, 0), accelerator_check=lambda accelerator, platform: True)
    assert job_events(events)[-1] == ("failed", code)
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"], result["artifacts"]) == (
        "failed", validation, code, [])


def speculative_lease(draft_id="qwen3-0-6b-mlx", tokens=3, target="qwen3-8b-mlx"):
    from test_mlx_contract import lease_model

    model = lease_model(target)
    job = make_job(backend="mlx", backend_version="0.32.2", model_id=target, model_revision=model["revision"])
    return {"job": job, "lease_id": "lease-1", "expires_at": None, "runtime": lease_runtime(MLX), "model": model,
            "speculative": {"draft_model": lease_model(draft_id), "num_draft_tokens": tokens}}


def foreign_tokenizer_draft():
    """A self-consistent MLX lease model whose tokenizer.json differs from Qwen3's.

    Synthetic (test-only repo, fake revision and tokenizer checksum) copy of the qwen3-4b-mlx manifest."""
    from compass_agent.mlx_contract import model_checksum
    from test_mlx_contract import MANIFESTS

    repo, revision = "test-only/foreign-tokenizer-4bit", "f" * 40
    files = [item | {"source": f"https://huggingface.co/{repo}/resolve/{revision}/{item['path']}"}
             | ({"checksum": "sha256:" + "e" * 64} if item["path"] == "tokenizer.json" else {})
             for item in MANIFESTS["qwen3-4b-mlx"]["files"]]
    return {"model_id": "foreign-tokenizer-mlx", "revision": revision,
            "source": f"https://huggingface.co/{repo}/tree/{revision}",
            "checksum": model_checksum(repo, revision, files), "size_bytes": sum(item["size_bytes"] for item in files),
            "format": "mlx", "license": "apache-2.0", "gated": False, "files": files}



def test_speculative_lease_binds_the_draft_model_into_the_request(monkeypatch):
    macos_arm(monkeypatch)
    lease = speculative_lease()
    spec, digest = authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert validate_request(spec) == digest
    draft = spec["speculative"]["draft"]
    assert (draft["name"], spec["speculative"]["num_draft_tokens"]) == ("qwen3-0-6b-mlx", 3)
    assert draft["files"] == lease["speculative"]["draft_model"]["files"]
    lease["speculative"] = None
    assert "speculative" not in authorize(lease, TABLE, MACOS_ARM, SETTINGS)[0]


@pytest.mark.parametrize("change,code", [
    (lambda lease: lease["speculative"].update(num_draft_tokens=0), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"].update(num_draft_tokens=9), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"].update(num_draft_tokens=True), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"].update(extra=1), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"]["draft_model"]["files"][0].update(size_bytes=1), "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"]["draft_model"].update(format="gguf"), "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"].update(draft_model=foreign_tokenizer_draft()), "DRAFT_TOKENIZER_MISMATCH"),
    # A llama.cpp target takes only a GGUF draft (and an MLX target only an MLX one).
    (lambda lease: lease.update(runtime=lease_runtime(METAL), model=dict(MODEL), job=make_job()),
     "DRAFT_MODEL_NOT_ALLOWED"),
])
def test_unusable_speculative_settings_are_refused(monkeypatch, change, code):
    macos_arm(monkeypatch)
    lease = speculative_lease()
    change(lease)
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == code


class SpeculativeExecutor(MlxExecutor):
    def acquire_model_files(self, spec, digest, cancel_event, draft=False):
        self.calls.append("draft_files" if draft else "model_files")
        model = spec["speculative"]["draft"] if draft else spec["model"]
        return [self.workspace / ("draft" if draft else "model") / item["path"] for item in model["files"]]

    def mlx_runner(self, spec, runtime_path, wheel_paths, model_paths, digest, draft_paths=()):
        runner = super().mlx_runner(spec, runtime_path, wheel_paths, model_paths, digest)
        runner.draft_paths = draft_paths
        return runner


def test_speculative_job_fetches_the_draft_and_reports_it(backend, tmp_path, monkeypatch):
    macos_arm(monkeypatch)
    lease = speculative_lease()
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    original = backend.view
    backend.view = lambda: dict(original(), speculative=lease["speculative"])
    executor = SpeculativeExecutor(tmp_path)
    code, events = session(backend, executor, platform=MACOS_ARM, os_version=lambda: (26, 0),
                           accelerator_check=lambda accelerator, platform: True)
    assert job_events(events)[-1] == ("succeeded", None)
    assert executor.calls == ["runtime", "extras", "model_files", "draft_files"]
    assert len(executor.runners[0].draft_paths) == 9
    assert "Pinned model and draft model files verified" in [item["message"] for item in backend.events]
    assert backend.logs[1]["message"].endswith(" speculative=draft:qwen3-0-6b-mlx/3")


# --- llama.cpp speculative decoding: GGUF draft model, one-shot llama-server ---------------------

DRAFT = {"model_id": "qwen3-0-6b", "revision": "afe8ad3577aa22500b3cd1c880f153b3b0e1cae8",
         "source": "https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/resolve/afe8ad3577aa22500b3cd1c880f153b3b0e1cae8/"
                   "Qwen3-0.6B-Q8_0.gguf",
         "checksum": "sha256:361cc68159042c36ebff7715dc5a2e4612153e88f3e9c9c234820849d6dc9e1d",
         "size_bytes": 804753632, "format": "gguf", "license": "apache-2.0", "gated": False}


def llama_speculative_lease(runtime=None, tokens=4):
    return {"job": make_job(), "lease_id": "lease-1", "expires_at": None,
            "runtime": lease_runtime(METAL) if runtime is None else runtime, "model": dict(MODEL),
            "speculative": {"draft_model": dict(DRAFT), "num_draft_tokens": tokens}}


@pytest.mark.parametrize("change,code", [
    (lambda lease: lease["speculative"].update(num_draft_tokens=0), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"].update(num_draft_tokens=9), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"].pop("num_draft_tokens"), "SPECULATIVE_CONFIG_INVALID"),
    (lambda lease: lease["speculative"]["draft_model"].update(format="mlx"), "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"]["draft_model"].update(gated=True), "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"]["draft_model"].update(size_bytes=MAX_MODEL_BYTES + 1),
     "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"]["draft_model"].update(
        source=DRAFT["source"].replace(DRAFT["revision"], "main")), "DRAFT_MODEL_NOT_ALLOWED"),
    (lambda lease: lease["speculative"].update(draft_model=mlx_model()), "DRAFT_MODEL_NOT_ALLOWED"),
])
def test_unusable_llama_speculative_settings_are_refused(monkeypatch, change, code):
    macos_arm(monkeypatch)
    lease = llama_speculative_lease()
    change(lease)
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == code


class LlamaSpeculativeRunner(FakeRunner):
    def wait(self):
        manifest = super().wait()
        if manifest["state"] == "succeeded":
            manifest.update(
                prompt_format={"mode": "chat_template", "thinking": "disabled"}, output_bytes=16,
                gpu_offload={"device": "MTL0", "offloaded_layers": 37, "total_layers": 37,
                             "draft": {"device": "MTL0", "offloaded_layers": 29, "total_layers": 29}},
                performance={"load_ms": None, "prompt_tokens": 23, "prompt_ms": 74.9,
                             "prompt_tokens_per_second": 306.99, "generated_tokens": 69, "generation_ms": 843.1,
                             "generation_tokens_per_second": 80.66, "offloaded_layers": 37, "total_layers": 37,
                             "draft_tokens": 108, "draft_accepted_tokens": 41})
        return manifest


class LlamaSpeculativeExecutor(FakeExecutor):
    def __init__(self, workspace, start_error=None):
        super().__init__(workspace)
        self.start_error = start_error

    def acquire_model(self, spec, digest, cancel_event, draft=False):
        assert validate_request(spec) == digest
        self.calls.append("draft" if draft else "model")
        return self.workspace / ("draft.gguf" if draft else "model.gguf")

    def runner(self, spec, runtime_path, model_path, digest, extra_paths=None, draft_path=None):
        runner = LlamaSpeculativeRunner(self, spec)
        runner.draft_path = draft_path
        if self.start_error:
            def start():
                raise PlanError(self.start_error)
            runner.start = start
        self.runners.append(runner)
        return runner


def test_llama_speculative_job_fetches_the_draft_and_reports_acceptance(backend, tmp_path, monkeypatch):
    macos_arm(monkeypatch)
    lease = llama_speculative_lease()
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    original = backend.view
    backend.view = lambda: dict(original(), speculative=lease["speculative"])
    executor = LlamaSpeculativeExecutor(tmp_path)
    code, events = session(backend, executor, platform=MACOS_ARM,
                           accelerator_check=lambda accelerator, platform: True)
    assert job_events(events)[-1] == ("succeeded", None)
    assert executor.calls == ["runtime", "model", "draft"]
    assert executor.runners[0].draft_path == tmp_path / "draft.gguf"
    assert "Pinned model and draft model files verified" in [item["message"] for item in backend.events]
    messages = [item["message"] for item in backend.logs]
    assert messages[0].endswith(", output 16 bytes")
    assert messages[1] == "GPU offload: device MTL0, 37/37 layers; draft device MTL0, 29/29 layers"
    assert messages[2] == ("Performance: backend=metal device=MTL0 offloaded_layers=37/37 prompt_tokens=23 "
                           "prompt_tokens_per_second=306.99 generated_tokens=69 generation_tokens_per_second=80.66 "
                           "load_ms=unknown prompt_format=chat_template thinking=disabled "
                           "speculative=draft:qwen3-0-6b/4")
    assert messages[3] == "Draft acceptance: 41/108 drafted tokens accepted (38.0%)"


def test_llama_draft_tokenizer_mismatch_is_a_fixed_code(backend, tmp_path, monkeypatch):
    macos_arm(monkeypatch)
    lease = llama_speculative_lease()
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    original = backend.view
    backend.view = lambda: dict(original(), speculative=lease["speculative"])
    code, events = session(backend, LlamaSpeculativeExecutor(tmp_path, "draft_tokenizer_mismatch"),
                           platform=MACOS_ARM, accelerator_check=lambda accelerator, platform: True)
    assert job_events(events)[-1] == ("failed", "DRAFT_TOKENIZER_MISMATCH")
    [result] = backend.results
    assert (result["execution_validation"], result["artifacts"]) == ("NOT_TESTED", [])


@pytest.mark.parametrize("platform,sysctl,physical,expected", [
    ("darwin", "6\n", 18, 6),        # M5 Max: the 6 top-tier cores, not all 18
    ("darwin", "", 10, 10),          # no performance levels reported: physical cores
    ("linux", None, 8, 8),           # Ryzen 8C/16T: physical cores, no SMT siblings
    ("linux", None, None, None),     # unknown: logical CPU count
])
def test_default_threads_use_the_fastest_core_tier(monkeypatch, platform, sysctl, physical, expected):
    import os
    import subprocess
    import sys

    import psutil

    from compass_agent import job_worker

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=sysctl or ""))
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: physical)
    assert job_worker.default_threads() == (expected or os.cpu_count())


def test_local_shutdown_after_training_success_reports_consistent_terminal_failure(backend, tmp_path):
    from compass_agent.job_worker import _Run
    from test_training import training_lease

    lease = training_lease()
    metrics = json.loads((ROOT / "backend/examples/api.json").read_text())["TrainingMetrics"]
    metrics["workload"] = lease["job"]["configuration"]["workload"]
    artifact = {"artifact_id": "adapter-1", "kind": "adapter", "size_bytes": metrics["adapter_bytes"],
                "checksum": "sha256:" + "1" * 64, "media_type": "application/octet-stream"}
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    client = AgentClient(backend.url, lease["job"]["host_id"], "runner-1", allow_insecure_loopback=True)
    client.enroll(SECRET)
    run = _Run(client.claim_job())
    run.reasons.add("local")
    events, stop = [], threading.Event()
    stop.set()
    worker = JobWorker(client, FakeExecutor(tmp_path), SETTINGS, emit=events.append, stop=stop,
                       renew_interval=1, platform=PLATFORM)

    worker._finish(run, "succeeded", "PASSED", None, [], artifacts=[artifact], training_metrics=metrics)

    assert backend.lease["released"]
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "NOT_TESTED", "RUNNER_STOPPED")
    assert result["artifacts"] == [] and result.get("training_metrics") is None
    assert job_events(events) == [("failed", "RUNNER_STOPPED")]


def _training_finish(backend, tmp_path, *overrides):
    """A claimed training run whose two adapter files exist on disk; returns (run, worker, events, files)."""
    from compass_agent.job_worker import _Run
    from test_training import training_lease

    lease = training_lease()
    metrics = json.loads((ROOT / "backend/examples/api.json").read_text())["TrainingMetrics"]
    metrics["workload"] = lease["job"]["configuration"]["workload"]
    files = {"adapter_config.json": b'{"r":8}', "adapters.safetensors": b"wts"}
    assert sum(map(len, files.values())) == metrics["adapter_bytes"]
    backend.add(lease["job"], runtime=lease["runtime"], model=lease["model"])
    backend.overrides["upload"].extend(overrides)
    client = AgentClient(backend.url, lease["job"]["host_id"], "runner-1", allow_insecure_loopback=True)
    client.enroll(SECRET)
    run = _Run(client.claim_job())
    adapters = tmp_path / "adapters"
    adapters.mkdir()
    artifacts = []
    for name, content in files.items():
        (adapters / name).write_bytes(content)
        artifact = {"artifact_id": "adapter_" + uuid.uuid4().hex, "kind": "adapter", "size_bytes": len(content),
                    "checksum": "sha256:" + hashlib.sha256(content).hexdigest(), "media_type": "application/octet-stream"}
        artifacts.append(artifact)
        run.uploads.append((artifact, name, adapters / name))
    events = []
    worker = JobWorker(client, FakeExecutor(tmp_path), SETTINGS, emit=events.append, stop=threading.Event(),
                       renew_interval=1, platform=PLATFORM)
    worker._finish(run, "succeeded", "PASSED", None, [], artifacts=artifacts, training_metrics=metrics)
    return run, events, files, artifacts


def test_training_success_uploads_each_adapter_before_the_result(backend, tmp_path):
    _, events, files, artifacts = _training_finish(backend, tmp_path)
    [result] = backend.results
    assert (result["status"], result["failure_code"]) == ("succeeded", None)
    assert result["artifacts"] == artifacts and result["training_metrics"]["adapter_bytes"] == 10
    assert {name: raw for _, name, raw in backend.uploads.values()} == files
    steps = [item.path.split("?")[0].split("/")[5] for item in backend.requests
             if item.method in ("PUT", "POST") and item.path.startswith("/api/v1/jobs/") and not advisory(item.body)]
    # Progress, both uploads under the live lease, then the result that releases it.
    assert steps == ["events", "artifacts", "artifacts", "result"]
    assert [entry["message"] for entry in backend.progress] == ["Progress: phase=upload stage=adapter"]
    put = [item for item in backend.requests if item.method == "PUT"]
    assert all("Idempotency-Key" not in item.headers and item.headers["Content-Type"] == "application/octet-stream"
               for item in put)
    assert job_events(events) == [("succeeded", None)]


def test_transient_upload_failure_is_retried_with_identical_bytes(backend, tmp_path):
    _, events, files, _ = _training_finish(backend, tmp_path, {"status": 503})
    [result] = backend.results
    assert result["status"] == "succeeded"
    first = [item for item in backend.requests if item.method == "PUT"]
    assert len(first) == 3 and first[0].path == first[1].path and first[0].raw == first[1].raw


@pytest.mark.parametrize("status,code", [(409, "conflict"), (400, "invalid_request")])
def test_rejected_upload_reports_failure_without_adapters_or_metrics(backend, tmp_path, status, code):
    _, events, _, _ = _training_finish(backend, tmp_path, {"status": status})
    assert len([item for item in backend.requests if item.method == "PUT"]) == 1  # never retried
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == (
        "failed", "NOT_TESTED", "ARTIFACT_UPLOAD_FAILED")
    assert result["artifacts"] == [] and result.get("training_metrics") is None
    assert any(entry["message"] == "Adapter upload failed: " + code for entry in backend.logs)
    assert ("artifact_upload_failed", code) in job_events(events)


def test_changed_adapter_file_is_never_uploaded(backend, tmp_path, monkeypatch):
    from compass_agent import connection

    original = connection._file_digest
    monkeypatch.setattr(connection, "_file_digest", lambda handle: "sha256:" + "0" * 64)
    try:
        _, events, _, _ = _training_finish(backend, tmp_path)
    finally:
        monkeypatch.setattr(connection, "_file_digest", original)
    assert not [item for item in backend.requests if item.method == "PUT"]
    [result] = backend.results
    assert result["failure_code"] == "ARTIFACT_UPLOAD_FAILED"
    assert ("artifact_upload_failed", "artifact_changed") in job_events(events)


def test_revoked_credential_during_upload_ends_session_without_result(backend, tmp_path):
    run, events, _, _ = _training_finish(backend, tmp_path, {"status": 401})
    assert backend.results == [] and "session" in run.reasons
    assert job_events(events)[-1] == ("session_lost", "auth_required")


def test_transfer_progress_sums_a_stage_and_uploads_at_most_one_line_per_interval(monkeypatch):
    from compass_agent import job_worker

    sent, clock = [], [100.0]

    class Client:
        def upload_logs(self, job_id, lease_id, entries, attempts):
            assert attempts == 1  # advisory: never retried while bytes are waiting
            sent.extend(entry["message"] for entry in entries)

    lease = {"job": {"job_id": "job-1"}, "lease_id": "lease-1", "expires_at": stamp(60), "runtime": {}, "model": {}}
    run = job_worker._Run(lease)
    worker = JobWorker.__new__(JobWorker)
    worker._client = Client()
    monkeypatch.setattr(job_worker.time, "monotonic", lambda: clock[0])
    observe = worker._transfers(run, "model", 300)
    observe("verify", 50, 100)       # first report of the stage
    observe("verify", 100, 100)      # same interval: not sent, but the finished file still counts
    clock[0] += job_worker.PROGRESS_SECONDS
    observe("download", 120, 200)    # second file of the stage
    clock[0] += job_worker.PROGRESS_SECONDS / 2
    observe("download", 200, 200)
    assert sent == ["Progress: phase=verify stage=model done_bytes=50 total_bytes=300",
                    "Progress: phase=download stage=model done_bytes=220 total_bytes=300"]
    assert job_worker._stage_bytes({"runtime_artifact": {"download_bytes": 7}, "runtime_extras": [{"download_bytes": 3}],
                                    "model_artifact": {"download_bytes": 40},
                                    "speculative": {"draft": {"download_bytes": 5}}}, False) == {
        "runtime": 10, "model": 40, "draft": 5}

    class Unreachable:
        def upload_logs(self, *args, **kwargs):
            sent.append("attempt")
            raise job_worker.ConnectionFailure("unavailable")

    # A line that cannot be delivered only stops further lines; nothing is raised into the download.
    worker._client = Unreachable()
    worker._note(run, phase="load")
    worker._note(run, phase="ready")
    assert sent[2:] == ["attempt"] and run.quiet
