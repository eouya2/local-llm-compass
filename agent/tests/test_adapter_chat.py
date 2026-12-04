"""Chat with a trained adapter: the lease grant, the MLX request digest, the streamed runner download and
the mlx-lm server argv, over loopback fixtures and a fake server process (no model runs)."""
import copy
import hashlib
import json
import os
import re
import stat
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from compass_agent import chat_session, connection, job_worker, runner_contract
from compass_agent.chat_session import MlxChatServer
from compass_agent.connection import AgentClient, ConnectionFailure
from compass_agent.job_worker import JobRefused, JobWorker, authorize, lease_runtime, performance_line
from compass_agent.mlx_runner import cleanup_mlx_run
from compass_agent.planning_validation import PlanError
from compass_agent.runner_contract import validate_request
from compass_agent.session import run_session
from test_chat_session import ChatBackend, ChatExecutor, FakeChatServer, chat_job, log_messages, outcome
from test_job_worker import (
    MACOS_ARM, METAL, MLX, MODEL, SECRET, SETTINGS, TABLE, TOKEN, error, macos_arm, mlx_model,
)

TRAINED = "job_trained"
FILES = {"adapter_config.json": b'{"fine_tune_type": "lora", "num_layers": 8}',
         "adapters.safetensors": bytes(range(256)) * 700}


@pytest.fixture
def fast(monkeypatch):
    """Second-scale idle timeouts and polling, so a session ends within a test."""
    monkeypatch.setattr(runner_contract, "MIN_IDLE_SECONDS", 1)
    monkeypatch.setattr(job_worker, "MIN_IDLE_SECONDS", 1)
    monkeypatch.setattr(job_worker, "CHAT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(job_worker, "CHAT_RENEW_SECONDS", 0.05)


def digest(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def grant(job_id=TRAINED):
    return {"job_id": job_id, "files": [{"name": name, "checksum": digest(content), "size_bytes": len(content)}
                                        for name, content in FILES.items()]}


def adapter_lease(change=None):
    """An MLX chat lease whose input names the training job the lease grants."""
    model = mlx_model()
    job = chat_job(idle=600, backend="mlx", backend_version="0.32.2", model_id=model["model_id"],
                   model_revision=model["revision"], quantization="8bit")
    job["input"]["adapter_job_id"] = TRAINED
    lease = {"job": job, "lease_id": "lease-1", "expires_at": None, "runtime": lease_runtime(MLX), "model": model,
             "adapter": grant()}
    if change:
        change(lease)
    return lease


def test_adapter_lease_maps_to_a_chat_request_whose_digest_binds_every_pin(monkeypatch):
    macos_arm(monkeypatch)
    spec, approved = authorize(adapter_lease(), TABLE, MACOS_ARM, SETTINGS)
    assert spec["lora_adapter"] == grant() and spec["adapter"] == "mlx-lm-server-0.32.2"
    assert validate_request(spec) == approved
    for change in (lambda item: item.update(job_id="job_other"),
                   lambda item: item["files"][1].update(checksum="sha256:" + "0" * 64),
                   lambda item: item["files"][0].update(size_bytes=item["files"][0]["size_bytes"] + 1)):
        changed = copy.deepcopy(spec)
        change(changed["lora_adapter"])
        assert validate_request(changed) != approved
    plain, other = authorize(adapter_lease(lambda lease: (lease.pop("adapter"),
                                                          lease["job"]["input"].pop("adapter_job_id"))),
                             TABLE, MACOS_ARM, SETTINGS)
    assert "lora_adapter" not in plain and other != approved


@pytest.mark.parametrize("change,code", [
    (lambda lease: lease.pop("adapter"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["job"]["input"].pop("adapter_job_id"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"].update(job_id="job_other"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"].update(job_id="../job"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"].update(path="/tmp"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"].reverse(), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"].pop(), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][1].update(name="adapter_model.safetensors"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(name="../adapter_config.json"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(source="https://example.test/a"), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(checksum="sha256:" + "A" * 64), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(checksum="md5:" + "0" * 32), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(size_bytes=0), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][0].update(size_bytes=True), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["adapter"]["files"][1].update(size_bytes=512 * 2**20 + 1), "ADAPTER_GRANT_INVALID"),
    (lambda lease: lease["job"]["input"].update(mode="single"), "ADAPTER_NOT_ALLOWED"),
    (lambda lease: lease["job"]["input"].update(adapter_job_id=None), "JOB_INPUT_INVALID"),
    (lambda lease: lease["job"]["input"].update(adapter_job_id="job trained"), "JOB_INPUT_INVALID"),
])
def test_an_adapter_grant_must_be_exact_and_match_the_chat_input(monkeypatch, change, code):
    macos_arm(monkeypatch)
    with pytest.raises(JobRefused) as caught:
        authorize(adapter_lease(change), TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == code


def test_only_an_mlx_chat_loads_an_adapter(monkeypatch):
    macos_arm(monkeypatch)
    job = chat_job(idle=600)
    job["input"]["adapter_job_id"] = TRAINED
    lease = {"job": job, "lease_id": "lease-1", "expires_at": None, "runtime": lease_runtime(METAL),
             "model": dict(MODEL), "adapter": grant()}
    with pytest.raises(JobRefused) as caught:
        authorize(lease, TABLE, MACOS_ARM, SETTINGS)
    assert caught.value.code == "ADAPTER_NOT_ALLOWED"
    # The request contract itself refuses an adapter outside a chat session, and any unknown pin.
    spec, _ = authorize(adapter_lease(), TABLE, MACOS_ARM, SETTINGS)
    single = {key: value for key, value in spec.items() if key not in ("session", "generation_defaults")}
    single["adapter"] = "mlx-lm-generate-0.32.2"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(single)
    spec["lora_adapter"]["files"][0]["path"] = "x"
    with pytest.raises(PlanError, match="invalid_runner_request"):
        validate_request(spec)


def test_performance_line_names_the_adapter_only_when_one_was_loaded():
    manifest = {"performance": {"generated_tokens": 5}}
    assert performance_line(MLX["accelerator"], manifest, None, grant()).endswith(" speculative=none adapter=" + TRAINED)
    assert performance_line(MLX["accelerator"], manifest).endswith(" speculative=none")


class AdapterBackend(ChatBackend):
    """ChatBackend whose lease grants an adapter and whose runner channel serves its two files."""

    def __init__(self):
        super().__init__()
        self.grant = None
        self.files = dict(FILES)
        self.downloads = []
        self.download_replies = deque()

    def view(self):
        return super().view() | ({} if self.grant is None else {"adapter": copy.deepcopy(self.grant)})

    def download(self, job_id, name, lease_id):
        """(status, body, headers) of GET /jobs/{job}/adapter/files/{name}."""
        self.downloads.append((job_id, name, lease_id))
        reply = self.download_replies.popleft() if self.download_replies else {}
        if "status" in reply:
            return reply["status"], None, {}
        if not self.live(job_id, {"lease_id": lease_id}) or self.grant is None:
            return 409, None, {}
        if name not in self.files:
            return 404, None, {}
        body = reply.get("body", self.files[name])
        return 200, body, {"X-Checksum": reply.get("checksum", digest(self.files[name])),
                           "Content-Length": str(reply.get("length", len(body)))}


@pytest.fixture
def backend():
    state = AdapterBackend()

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
            state.requests.append(SimpleNamespace(method="GET", path=self.path, headers=dict(self.headers),
                                                  body=None, raw=b""))
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self.reply(401, error("UNAUTHENTICATED"))
            match = re.fullmatch(r"/api/v1/jobs/([^/]+)/adapter/files/([^/?]+)\?lease_id=([^&]+)", self.path)
            if match is None:
                return self.reply(200, [])
            with state.lock:
                status, body, headers = state.download(*match.groups())
            if status != 200:
                return self.reply(status, error({404: "NOT_FOUND", 409: "CONFLICT", 503: "UNAVAILABLE"}[status]))
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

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
                    return self.reply(*state.chat("next" if chat[2] else "reply", chat[1], chat[3], body))
                match = re.fullmatch(
                    r"/api/v1/(?:runners/runner-1/jobs/(claim)|jobs/([^/]+)/(lease|events|logs|result))", self.path)
                kind = "claim" if match[1] else {"lease": "renew", "events": "event"}.get(match[3], match[3])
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


@pytest.fixture
def client(backend, monkeypatch):
    """An enrolled client holding the live lease of chat job ``job-1`` (lease id ``lease-job-1``)."""
    monkeypatch.setattr(connection.time, "sleep", lambda seconds: None)
    value = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    value._token = TOKEN
    value._expires_at = connection._utcnow().replace(year=2099)
    backend.grant = grant()
    backend.add(adapter_lease()["job"], runtime=lease_runtime(MLX), model=mlx_model())
    return value


def test_claim_and_renewal_return_the_adapter_grant_and_refuse_a_malformed_one(backend, client):
    lease = client.claim_job()
    assert lease["adapter"] == grant() and lease["job"]["input"]["adapter_job_id"] == TRAINED
    assert client.renew_lease("job-1", lease["lease_id"])["adapter"] == grant()
    backend.grant = ["adapter_config.json"]
    with pytest.raises(ConnectionFailure) as caught:
        client.renew_lease("job-1", lease["lease_id"])
    assert caught.value.code == "invalid_response"
    backend.grant = None
    assert "adapter" not in client.renew_lease("job-1", lease["lease_id"])


def fetch(client, tmp_path, name="adapters.safetensors", **changes):
    pin = {"checksum": digest(FILES[name]), "size_bytes": len(FILES[name])} | changes
    destination = tmp_path / name
    client.fetch_adapter_file("job-1", "lease-job-1", name, destination, pin["checksum"], pin["size_bytes"])
    return destination


def test_adapter_download_streams_verified_bytes_into_an_owner_only_file(backend, client, tmp_path):
    client.claim_job()
    for name, content in FILES.items():
        path = fetch(client, tmp_path, name)
        assert path.read_bytes() == content and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert backend.downloads == [("job-1", name, "lease-job-1") for name in FILES]
    [request] = [item for item in backend.requests if item.path.endswith("adapters.safetensors?lease_id=lease-job-1")]
    assert request.headers["Authorization"] == "Bearer " + TOKEN


@pytest.mark.parametrize("reply,code", [
    ({"body": FILES["adapters.safetensors"][:-1]}, "artifact_changed"),
    ({"body": FILES["adapters.safetensors"] + b"x"}, "artifact_changed"),
    ({"body": bytes(len(FILES["adapters.safetensors"]))}, "artifact_changed"),
    ({"checksum": "sha256:" + "0" * 64}, "artifact_changed"),
    ({"status": 409}, "conflict"),
    ({"status": 404}, "not_found"),
])
def test_a_mismatching_or_refused_adapter_download_leaves_no_file(backend, client, tmp_path, reply, code):
    client.claim_job()
    backend.download_replies.append(reply)
    with pytest.raises(ConnectionFailure) as caught:
        fetch(client, tmp_path)
    assert caught.value.code == code and list(tmp_path.iterdir()) == [] and len(backend.downloads) == 1


def test_adapter_download_checks_the_leased_pin_not_the_served_header(backend, client, tmp_path):
    client.claim_job()
    with pytest.raises(ConnectionFailure) as caught:
        fetch(client, tmp_path, checksum="sha256:" + "1" * 64)
    assert caught.value.code == "artifact_changed" and list(tmp_path.iterdir()) == []
    with pytest.raises(ConnectionFailure) as caught:
        fetch(client, tmp_path, size_bytes=len(FILES["adapters.safetensors"]) - 1)
    assert caught.value.code == "artifact_changed" and list(tmp_path.iterdir()) == []


def test_adapter_download_retries_transient_failures_and_never_overwrites(backend, client, tmp_path):
    client.claim_job()
    backend.download_replies.extend([{"status": 503}, {"body": FILES["adapters.safetensors"][:100],
                                                       "length": len(FILES["adapters.safetensors"])}])
    path = fetch(client, tmp_path)
    assert path.read_bytes() == FILES["adapters.safetensors"] and len(backend.downloads) == 3
    with pytest.raises(ConnectionFailure) as caught:
        fetch(client, tmp_path)
    assert caught.value.code == "artifact_write_failed" and path.read_bytes() == FILES["adapters.safetensors"]
    assert len(backend.downloads) == 3


@pytest.mark.parametrize("arguments", [
    {"name": "adapter_model.safetensors"}, {"name": "../adapters.safetensors"}, {"checksum": "sha256:xyz"},
    {"size_bytes": 0}, {"size_bytes": 512 * 2**20 + 1}, {"size_bytes": True},
])
def test_adapter_download_arguments_are_checked_before_any_request(backend, client, tmp_path, arguments):
    call = {"name": "adapters.safetensors", "checksum": digest(b""), "size_bytes": 1} | arguments
    with pytest.raises(ConnectionFailure) as caught:
        client.fetch_adapter_file("job-1", "lease-job-1", call["name"], tmp_path / "file", call["checksum"],
                                  call["size_bytes"])
    assert caught.value.code == "invalid_configuration" and backend.downloads == []
    assert list(tmp_path.iterdir()) == []


class AdapterChatServer(FakeChatServer):
    """The executor seam's server, downloading the leased adapter in start() like MlxChatServer."""

    def __init__(self, executor, spec, draft, adapter_fetch):
        super().__init__(executor, spec, draft)
        self.adapter_fetch = adapter_fetch
        self.adapter = {}

    def start(self):
        for item in self.spec.get("lora_adapter", {}).get("files", ()):
            path = self.job_dir / item["name"]
            self.adapter_fetch(item["name"], path, item["checksum"], item["size_bytes"])
            self.adapter[item["name"]] = path.read_bytes()
        return super().start()


class AdapterExecutor(ChatExecutor):
    def acquire_model_files(self, spec, digest, cancel_event):
        return [self.workspace / item["path"] for item in spec["model"]["files"]]

    def chat_server(self, spec, digest, runtime_path, extra_paths, model, draft, adapter_fetch=None):
        assert validate_request(spec) == digest and (adapter_fetch is not None) == ("lora_adapter" in spec)
        server = AdapterChatServer(self, spec, draft, adapter_fetch)
        self.runners.append(server)
        return server


def adapter_session(backend, tmp_path, monkeypatch):
    """Run one MLX adapter chat job to its final event: (executor, events)."""
    macos_arm(monkeypatch)
    backend.grant = grant()
    job = adapter_lease()["job"]
    job["input"]["idle_timeout_seconds"] = 1
    backend.add_chat(job)
    backend.queue[-1] = (job, lease_runtime(MLX), mlx_model())
    executor = AdapterExecutor(tmp_path)
    stop, events = threading.Event(), []

    def emit(event):
        events.append(event)
        if event.get("schema_version") == "agent-job-v1" and event["state"] in {
                "succeeded", "failed", "cancelled", "lease_lost", "session_lost", "agent_error",
                "result_unreported"}:
            stop.set()

    def jobs(client, emit, stop, renew_interval):
        return JobWorker(client, executor, SETTINGS, emit=emit, stop=stop, renew_interval=renew_interval,
                         platform=MACOS_ARM, accelerator_check=lambda accelerator, platform: True,
                         os_version=lambda: (26, 0))

    client = AgentClient(backend.url, "host-1", "runner-1", allow_insecure_loopback=True)
    assert run_session(client, SECRET, 0.5, diagnose=lambda: pytest.fail("no diagnostics queued"),
                       emit=emit, stop=stop, jobs=jobs) == 0
    return executor, events


def test_adapter_chat_downloads_both_files_before_serving_and_logs_the_adapter(backend, tmp_path, fast, monkeypatch):
    executor, events = adapter_session(backend, tmp_path, monkeypatch)
    assert outcome(events) == [("succeeded", None)]
    [server] = executor.runners
    assert server.adapter == FILES and server.calls == ["start", "ready", "finish", "close"]
    assert backend.downloads == [("job-1", name, "lease-job-1") for name in FILES]
    logs = log_messages(backend)
    assert [line for line in logs if line.startswith("Performance: ")][0].endswith(" adapter=" + TRAINED)
    assert [line for line in logs if line.startswith("Chat summary: ")][0].endswith("; adapter=" + TRAINED)
    assert "Progress: phase=download stage=adapter done_bytes=0 total_bytes=%d" % sum(map(len, FILES.values())) in logs
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == ("succeeded", "PASSED", None)


@pytest.mark.parametrize("reply,code", [
    ({"body": bytes(len(FILES["adapter_config.json"]))}, "ADAPTER_VERIFICATION_FAILED"),
    ({"status": 409}, "ADAPTER_DOWNLOAD_FAILED"),
    ({"status": 404}, "ADAPTER_DOWNLOAD_FAILED"),
])
def test_a_failed_adapter_download_fails_the_job_without_serving_the_base_model(backend, tmp_path, fast, monkeypatch,
                                                                               reply, code):
    backend.download_replies.append(reply)
    executor, events = adapter_session(backend, tmp_path, monkeypatch)
    assert outcome(events)[-1][0] == "failed"
    [server] = executor.runners
    assert server.calls == ["close"] and server.turns == [] and backend.replies == []
    [result] = backend.results
    assert (result["status"], result["execution_validation"], result["failure_code"]) == ("failed", "NOT_TESTED", code)


class FakeProcess:
    """ProcessRunner stand-in: records each argv; every process exits 0."""

    created = []

    def __init__(self, argv, cwd, env, **options):
        self.argv = argv
        FakeProcess.created.append(self)

    def start(self):
        pass

    def wait(self):
        return {"state": "succeeded", "returncode": 0}

    def cancel(self):
        pass

    stop = cancel

    def finish(self, grace_seconds):
        pass

    def finished(self):
        return True


@pytest.fixture
def mlx_server(tmp_path, monkeypatch):
    """Build an MlxChatServer over fake staging and processes: (lease change, fetch) -> server."""
    macos_arm(monkeypatch)
    FakeProcess.created = []

    def stage(spec, runtime_path, wheel_paths, model_paths, job_dir, draft_paths=()):
        (job_dir / "model").mkdir(mode=0o700)
        return {"python": job_dir / "runtime" / "python", "wheels": list(wheel_paths), "model": job_dir / "model",
                "draft": None, "model_identities": [], "measurements": {}}

    monkeypatch.setattr(chat_session, "stage_mlx", stage)
    monkeypatch.setattr(chat_session, "chat_format", lambda model: {"mode": "chat_template", "thinking": "disabled"})
    monkeypatch.setattr(chat_session, "ProcessRunner", FakeProcess)

    def build(change=None, adapter_fetch=None):
        spec, approved = authorize(adapter_lease(change), TABLE, MACOS_ARM, SETTINGS)
        options = {} if adapter_fetch is None else {"adapter_fetch": adapter_fetch}
        return MlxChatServer(spec, "runtime", ["wheel"] * len(spec["runtime_extras"]),
                             ["file"] * len(spec["model"]["files"]), tmp_path, approved_digest=approved, **options)

    return build


def write(content=None):
    def adapter_fetch(name, destination, checksum, size_bytes):
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(FILES[name] if content is None else content)
    return adapter_fetch


def test_mlx_server_argv_carries_the_private_adapter_directory_and_cleanup_removes_it(mlx_server):
    server = mlx_server(adapter_fetch=write())
    server.start()
    folder = server.job_dir / "adapter"
    argv = FakeProcess.created[-1].argv
    assert argv[argv.index("--adapter-path") + 1] == str(folder) and argv.count("--adapter-path") == 1
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == FILES
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in folder.iterdir())
    assert server.wait()["state"] == "succeeded" and folder.is_dir()
    cleanup_mlx_run(server.job_dir)
    assert not folder.exists() and (server.job_dir / "manifest.json").is_file()


def test_mlx_server_without_an_adapter_keeps_its_argv(mlx_server):
    server = mlx_server(lambda lease: (lease.pop("adapter"), lease["job"]["input"].pop("adapter_job_id")))
    server.start()
    assert "--adapter-path" not in FakeProcess.created[-1].argv and not (server.job_dir / "adapter").exists()
    server.close()


def test_a_tampered_adapter_stops_the_session(mlx_server):
    server = mlx_server(adapter_fetch=write())
    server.start()
    (server.job_dir / "adapter" / "adapters.safetensors").write_bytes(b"other")
    manifest = server.wait()
    assert (manifest["state"], manifest["error"]) == ("failed", "staged_model_modified")
    assert not (server.job_dir / "adapter").exists()


def failing(name, destination, checksum, size_bytes):
    raise PlanError("adapter_download_failed")


@pytest.mark.parametrize("adapter_fetch,code", [
    (write(b"not the pinned bytes"), "adapter_checksum_mismatch"),
    (failing, "adapter_download_failed"),
])
def test_mlx_server_never_starts_without_the_verified_adapter(mlx_server, adapter_fetch, code):
    server = mlx_server(adapter_fetch=adapter_fetch)
    with pytest.raises(PlanError, match=code):
        server.start()
    assert FakeProcess.created == [] and not (server.job_dir / "adapter").exists()
    manifest = json.loads((server.job_dir / "manifest.json").read_text())
    assert (manifest["state"], manifest["error"], manifest["cleanup_confirmed"]) == ("failed", code, True)


def test_the_adapter_source_must_accompany_exactly_an_adapter_request(mlx_server):
    with pytest.raises(PlanError, match="adapter_source_mismatch"):
        mlx_server()
    with pytest.raises(PlanError, match="adapter_source_mismatch"):
        mlx_server(lambda lease: (lease.pop("adapter"), lease["job"]["input"].pop("adapter_job_id")), write())
