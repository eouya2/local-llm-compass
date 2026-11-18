"""TUI flows driven by real key presses against a fake owner API (Textual pilot; no terminal or server)."""
import asyncio
import hashlib
import json
import os

import pytest

pytest.importorskip("textual")

from textual.widgets import Input  # noqa: E402

from compass_agent import owner_api, tui  # noqa: E402

GIB = 1024 ** 3
WEIGHTS = b"adapter-weights"
CONFIG = b'{"r": 8}'


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def candidate(workload):
    return {"candidate_id": "cand_1", "confidence": "medium", "estimated_memory_bytes": 2 * GIB,
            "evidence": {"memory": "measured", "speed": "measured"},
            "configuration": {"model_id": "qwen3-0-6b-mlx", "model_revision": "a" * 40,
                              "backend": "mlx", "backend_version": "0.32.2", "batch_size": 512,
                              "quantization": "8bit", "context_length": 16384, "workload": workload},
            "runtime": {"backend": "mlx", "device_id": "gpu-0", "profile_id": "mlx-lm-0-32-2-macos-aarch64"}}


class FakeApi:
    """Owner API with one host; records every call. Jobs finish after one poll."""

    base = "http://127.0.0.1:8080"

    def __init__(self, workload="inference", artifacts=(), stale_reports=0):
        self.calls = []
        self.workload = workload
        self.artifacts = list(artifacts)
        self.job_polls = 0
        self.messages = [{"message_id": "m1", "role": "user", "content": tui.DEFAULT_PROMPT, "performance": None},
                         {"message_id": "m2", "role": "assistant", "content": "GPU는 병렬로 계산합니다.",
                          "performance": {"generation_tokens_per_second": 300.5}}]
        self.cancelled = False
        self.stale_reports = stale_reports
        self.recommendation = None
        self.training_available = {"lora": True, "qlora": True}
        self.created_body = None
        self.latest_report_id = None
        self.diagnostics = 0

    def get(self, path):
        self.calls.append(("GET", path, None))
        if path == "/hosts/host_1":
            return {"host_id": "host_1", "name": "this-pc", "connection": "online",
                    "latest_report_id": self.latest_report_id}
        if path.startswith("/hosts/host_1/diagnostics/diag_"):
            self.latest_report_id = "rep_" + path.rsplit("_", 1)[1]
            return {"diagnostic_id": path.rsplit("/", 1)[1], "status": "succeeded", "report_id": self.latest_report_id}
        if path.startswith("/hosts/host_1/capabilities/rep_"):
            value = {"status": "observed"}
            return {"report": {"system": {"os": value | {"value": "macos"}, "os_version": value | {"value": "27.2"},
                                          "architecture": value | {"value": "aarch64"},
                                          "execution_context": value | {"value": "native_host"}},
                               "cpu": {"model": value | {"value": "Apple M5 Max"}, "logical_cores": value | {"value": 18}},
                               "memory": {"environment_total_bytes": value | {"value": 128 * GIB},
                                          "environment_available_bytes": value | {"value": 100 * GIB}, "pools": []},
                               "gpu_inventory": {"devices": []}}}
        if path.startswith("/hosts/host_1/workload-availability?"):
            training = {kind: {
                "available": available, "reason": None if available else "training_not_measured",
                "detail": "학습 설정 확인" if available else "이 기기의 학습 실측 근거가 없습니다.",
                "candidate_count": int(available),
            } for kind, available in self.training_available.items()}
            return {"host_id": "host_1", "report_id": self.latest_report_id, "dataset": None,
                    "training": training,
                    "local_agent": {"connected": True, "model_chat": True, "local_tools": False,
                                    "detail": "파일·명령 도구는 연결되지 않았습니다."}}
        if path == "/datasets":
            return [{"dataset_id": "compass-ko-sample-v1", "revision": "a" * 40, "format": "jsonl-chat-v1",
                     "checksum": "sha256:" + "b" * 64, "license": "CC0-1.0", "source": "repo", "split": "train",
                     "active": True}]
        if path == "/jobs/job_1":
            self.job_polls += 1
            body = self.created_body or {}
            chat = (body.get("input") or {}).get("mode") == "chat" or self.workload == "chat"
            done = self.cancelled if chat else self.job_polls > 1
            return {"job_id": "job_1", "host_id": "host_1", "status": ("cancelled" if chat else "succeeded") if done else "running",
                    "recommendation_id": body.get("recommendation_id", "rec_1"), "candidate_id": body.get("candidate_id", "cand_1"),
                    "configuration": body.get("configuration", candidate("inference" if self.workload == "chat" else self.workload)["configuration"]),
                    "input": body.get("input")}
        if path.startswith("/jobs/job_1/logs"):
            if path.endswith("after_sequence=0"):
                return [{"sequence": 1, "level": "info", "message": "Performance: backend=mlx device=gpu "
                         "generation_tokens_per_second=300.5 prompt_tokens_per_second=800.1"}]
            return []
        if path.startswith("/jobs/job_1/chat/messages"):
            if "after=" in path:
                after = path.split("after=")[1]
                index = [message["message_id"] for message in self.messages].index(after)
                return {"messages": self.messages[index + 1:]}
            return {"messages": list(self.messages)}
        if path == "/jobs/job_1/result":
            metrics = {"validation_loss_before": 4.4, "validation_loss_after": 0.1, "keyword_hits_before": 0,
                       "keyword_hits_after": 8, "eval_items": 8, "seconds": 3.4, "iters": 120} \
                if self.workload in owner_api.TRAINING else None
            ended_chat = self.workload == "chat" and self.cancelled
            return {"job_id": "job_1", "status": "cancelled" if ended_chat else "succeeded",
                    "execution_validation": "NOT_TESTED" if ended_chat else "PASSED", "failure_code": None,
                    "artifacts": self.artifacts, "training_metrics": metrics}
        if path.startswith("/jobs?"):
            return [{"job_id": "job_1", "host_id": "host_1", "status": "succeeded", "input": None,
                     "configuration": candidate("inference")["configuration"]},
                    {"job_id": "job_2", "host_id": "host_other", "status": "succeeded", "input": None,
                     "configuration": candidate("inference")["configuration"]}]
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path, body=None, timeout=None):
        self.calls.append(("POST", path, body))
        if path == "/hosts/host_1/diagnostics":
            self.diagnostics += 1
            return {"diagnostic_id": f"diag_{self.diagnostics}", "status": "queued"}
        if path == "/recommendations":
            if self.stale_reports:
                self.stale_reports -= 1
                raise owner_api.OwnerApiError(
                    "POST /recommendations: HTTP 409 Recommendation needs the latest fresh capability report")
            if self.recommendation is not None:
                return self.recommendation
            return {"recommendation_id": "rec_1", "status": "ready", "candidates": [candidate(body["workload"])],
                    "missing_fields": [], "exclusions": []}
        if path == "/installation-plans/generate":
            return {"plan_id": "plan_1", "version": 1, "digest": "sha256:" + "c" * 64, "expires_at": "2026-11-17T00:00Z",
                    "changes": [{"kind": "model", "name": "qwen3-0-6b-mlx", "version": "rev", "download_bytes": 600 * 2 ** 20}]}
        if path == "/installation-plans/plan_1/consents":
            return {"consent_id": "consent_1", "status": "active"}
        if path == "/jobs":
            self.created_body = body
            return {"job_id": "job_1", "status": "queued"}
        if path == "/jobs/job_1/chat/messages":
            self.messages.append({"message_id": f"m{len(self.messages) + 1}", "role": "user", "content": body["content"],
                                  "performance": None})
            self.messages.append({"message_id": f"m{len(self.messages) + 1}", "role": "assistant", "content": "네.",
                                  "performance": None})
            return {"message_id": "m3"}
        if path == "/jobs/job_1/cancel":
            self.cancelled = True
            return {"job_id": "job_1", "status": "running"}
        raise AssertionError(f"unexpected POST {path}")

    def download(self, path, limit):
        self.calls.append(("DOWNLOAD", path, None))
        data = {"/jobs/job_1/artifacts/art_w": WEIGHTS, "/jobs/job_1/artifacts/art_c": CONFIG}[path]
        return digest(data), data

    def posted(self, path):
        return [body for method, called, body in self.calls if method == "POST" and called == path]


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setattr(tui, "POLL", 0.01)


async def until(pilot, predicate, seconds=5.0):
    for _ in range(int(seconds / 0.02)):
        if predicate():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition not reached")


def run(api, scenario, size=(160, 60), agent_root=None):
    async def main():
        app = tui.CompassApp(api, "host_1", agent_root)
        async with app.run_test(size=size) as pilot:
            await scenario(app, pilot)
    asyncio.run(main())


def prompt(app):
    titles = app.query("#question")
    return str(titles.first().content) if titles else ""


async def pick(app, pilot, title, index=0, key=None):
    await until(pilot, lambda: prompt(app).startswith(title))
    widget = app.query_one("#choices", tui.OptionList)
    if key is not None:
        index = widget.get_option_index(key)
    if widget.highlighted is None:
        await pilot.press("down")
    current = widget.highlighted
    for _ in range(abs(index - current)):
        await pilot.press("down" if index >= current else "up")
    await pilot.press("enter")


async def type_in(app, pilot, title, text):
    await until(pilot, lambda: prompt(app).startswith(title) and not app.query_one("#answer", Input).disabled)
    app.query_one("#answer", Input).value = text
    await pilot.press("enter")


async def to_consent(app, pilot, workload="inference", purpose="chat"):
    await pick(app, pilot, "메뉴", key="new")
    await pick(app, pilot, "무엇을 할까요?", key=workload)
    if workload == "chat":
        await pick(app, pilot, "용도", key=purpose)
    if workload != "inference":
        await pick(app, pilot, "정렬 기준", key="memory")
    await pick(app, pilot, "구동 확인 · 모델 1개" if workload == "inference" else "추천 1개", 0)
    if workload == "chat":
        await type_in(app, pilot, "첫 질문", tui.DEFAULT_PROMPT)
    await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))


def test_run_check_goes_directly_to_a_model_and_runs_a_single_example_after_consent():
    api = FakeApi("inference")
    light = candidate("inference")
    long_context = light | {"candidate_id": "cand_long", "estimated_memory_bytes": 3 * GIB,
                            "configuration": light["configuration"] | {"context_length": 32768}}
    api.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [light, long_context]}

    async def scenario(app, pilot):
        await to_consent(app, pilot)
        await pilot.pause()
        details = app.query_one("#prompt-details")
        assert details.region.height and details.region.bottom <= app.query_one("#choices").region.y
        await pilot.press("tab")
        assert app.focused is details
        await pilot.press("shift+tab")
        assert api.posted("/installation-plans/plan_1/consents") == [] and api.posted("/jobs") == []
        await pilot.press("enter")
        await until(pilot, lambda: "✓ 실행" in app.transcript_text())
        assert "완료 · 실행 검증 PASSED" in app.transcript_text()

    run(api, scenario, size=(84, 24))
    [request] = api.posted("/recommendations")
    assert (request["priority"], request["workload"], request["live_search"]) == ("memory", "inference", False)
    [consent] = api.posted("/installation-plans/plan_1/consents")
    assert consent == {"plan_version": 1, "plan_digest": "sha256:" + "c" * 64}
    [job] = api.posted("/jobs")
    assert (job["plan_id"], job["consent_id"], job["candidate_id"], job["dataset"]) == ("plan_1", "consent_1", "cand_1", None)
    assert job["input"] == {"prompt": tui.CHECK_PROMPT, "max_tokens": tui.CHECK_MAX_TOKENS}
    assert not any(path.startswith("/jobs/job_1/chat/") for _, path, _ in api.calls)


def test_a_stale_report_is_rediagnosed_and_the_recommendation_retried():
    api = FakeApi("inference", stale_reports=1)

    async def scenario(app, pilot):
        await to_consent(app, pilot)

    run(api, scenario)
    assert len(api.posted("/hosts/host_1/diagnostics")) == 2 and len(api.posted("/recommendations")) == 2


def test_new_app_reuses_the_server_report_until_manually_refreshed():
    api = FakeApi()

    async def initial(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await until(pilot, lambda: prompt(app) == "무엇을 할까요?")
        await pilot.pause()
        menu, activity = app.query_one("#choices"), app.query_one("#activity")
        assert menu.region.height and menu.region.bottom <= activity.region.y

    run(api, initial, size=(84, 24))
    assert len(api.posted("/hosts/host_1/diagnostics")) == 1

    async def reopened(app, pilot):
        await until(pilot, lambda: "LoRA 가능" in str(app.query_one("#training-status").content))
        assert prompt(app) == "메뉴" and len(api.posted("/hosts/host_1/diagnostics")) == 1
        for _ in range(2):
            await initial(app, pilot)
            await pilot.press("escape")
        assert len(api.posted("/hosts/host_1/diagnostics")) == 1
        await pick(app, pilot, "메뉴", key="diagnose")
        await until(pilot, lambda: api.latest_report_id == "rep_2" and prompt(app) == "메뉴")
        await to_consent(app, pilot, workload="chat")
        assert len(api.posted("/hosts/host_1/diagnostics")) == 2
        assert api.posted("/recommendations")[-1]["report_id"] == "rep_2"

    run(api, reopened)


def test_training_sends_the_active_dataset_and_saves_verified_adapters(tmp_path):
    artifacts = [{"kind": "adapter", "artifact_id": "art_w", "file_name": "adapters.safetensors", "stored": True,
                  "size_bytes": len(WEIGHTS), "checksum": digest(WEIGHTS)},
                 {"kind": "adapter", "artifact_id": "art_c", "file_name": "adapter_config.json", "stored": True,
                  "size_bytes": len(CONFIG), "checksum": digest(CONFIG)}]
    api = FakeApi("lora", artifacts)
    target = tmp_path / "adapters"

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="lora")
        await pilot.press("enter")
        await pick(app, pilot, "다음", 0)
        await type_in(app, pilot, "저장할 폴더", str(target))
        await until(pilot, lambda: "✓ 저장" in app.transcript_text())

    run(api, scenario)
    [request] = api.posted("/recommendations")
    [job] = api.posted("/jobs")
    assert request["workload"] == "lora" and request["dataset"]["dataset_id"] == "compass-ko-sample-v1"
    assert "purpose" not in request and request["live_search"] is False
    assert job["dataset"] == request["dataset"] and job["input"] is None
    assert (target / "adapters.safetensors").read_bytes() == WEIGHTS
    assert {oct(path.stat().st_mode & 0o777) for path in target.iterdir()} == {"0o600"}


def test_chat_sends_messages_and_escape_ends_it_by_cancelling_the_job():
    api = FakeApi("chat")
    first_reply = api.messages.pop()

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="chat", purpose="coding")
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == "메시지")
        await pilot.pause()
        composer = app.query_one("#answer", Input)
        position = composer.region
        assert composer.disabled and app.query_one("#chat-messages").region.bottom <= position.y
        api.messages.append(first_reply)
        await type_in(app, pilot, "메시지", "한 번 더")
        await until(pilot, lambda: app.transcript_text().count("모델 ›") == 2 and not composer.disabled)
        await pilot.pause()
        assert composer.region == position
        bubbles = list(app.query("#chat-messages .chat-bubble"))
        assert len(bubbles) == 4 and bubbles[0].region.x > bubbles[1].region.x
        assert "GPU는 병렬로 계산합니다." in str(bubbles[1].content) and "300.5 tok/s" in str(bubbles[1].content)
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app).startswith("메뉴"))
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="chat")
        await pick(app, pilot, "정렬 기준", key="memory")
        await until(pilot, lambda: prompt(app).startswith("추천 1개"))
        await pilot.press("enter", "enter")
        assert prompt(app).startswith("추천 1개")
        assert len(api.posted("/installation-plans/generate")) == 1
        assert len(api.posted("/hosts/host_1/diagnostics")) == 1

    run(api, scenario, size=(84, 24))
    [job] = api.posted("/jobs")
    assert job["input"]["mode"] == "chat" and job["input"]["prompt"] == tui.DEFAULT_PROMPT
    assert api.posted("/recommendations")[0]["purpose"] == "coding"
    assert api.posted("/jobs/job_1/chat/messages") == [{"content": "한 번 더"}]
    assert api.posted("/jobs/job_1/cancel") == [None]


def test_history_lists_only_this_pc():
    api = FakeApi()

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", 1)
        await until(pilot, lambda: prompt(app).startswith("작업 이력 · 1개"))

    run(api, scenario)


def test_keys_still_reach_the_prompt_after_a_click_elsewhere():
    """Clicking the transcript (e.g. to raise the window) or clearing focus must not leave the arrows dead."""
    api = FakeApi("chat")

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", 0)
        await until(pilot, lambda: prompt(app).startswith("무엇을 할까요?"))
        await pilot.click("#transcript", offset=(5, 2))
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app).startswith("용도"))
        app.screen.set_focus(None)
        await pilot.press("down", "enter")
        await pick(app, pilot, "정렬 기준", 0)
        await until(pilot, lambda: bool(api.posted("/recommendations")))
        assert api.posted("/recommendations")[-1]["purpose"] == "docs"

    run(api, scenario)



def test_a_mismatched_adapter_saves_nothing(tmp_path):
    api = FakeApi()
    artifacts = [{"kind": "adapter", "artifact_id": "art_c", "file_name": "adapter_config.json", "stored": True,
                  "size_bytes": len(CONFIG), "checksum": digest(CONFIG)},
                 {"kind": "adapter", "artifact_id": "art_w", "file_name": "adapters.safetensors", "stored": True,
                  "size_bytes": len(WEIGHTS), "checksum": digest(b"something else")}]
    with pytest.raises(owner_api.OwnerApiError):
        owner_api.download_adapters(api, "job_1", artifacts, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_agent_identity_reads_only_origin_and_host_from_a_private_file(tmp_path):
    path = tmp_path / "credential.json"
    path.write_text(json.dumps({"server_url": "http://127.0.0.1:8080", "host_id": "host_1", "credential": "secret"}))
    os.chmod(path, 0o644)
    with pytest.raises(owner_api.OwnerApiError):
        owner_api.agent_identity(tmp_path)
    os.chmod(path, 0o600)
    assert owner_api.agent_identity(tmp_path) == ("http://127.0.0.1:8080", "host_1")


@pytest.mark.parametrize("search_status", ["completed", "partial", "unavailable", "disabled"])
@pytest.mark.parametrize("ready", [True, False])
def test_search_diagnostics_survive_ready_fallback_and_empty_results(search_status, ready):
    api = FakeApi()
    message, reason, notice = "HF_TIMEOUT: fixture repo", "unsupported_nvfp4_fixture", "fixture comparison uncertainty"
    api.recommendation = {
        "recommendation_id": "rec_1", "status": "ready" if ready else "no_candidates",
        "candidates": [candidate("inference")] if ready else [],
        "live_search": {"status": search_status, "formats": ["gguf"], "message": message,
                        "searched": 7, "failed": 2},
        "exclusions": [{"reason": reason}, {"reason": reason}], "notices": [notice]}

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴")
        await pick(app, pilot, "무엇을 할까요?")
        await pick(app, pilot, "용도")
        await pick(app, pilot, "정렬 기준")
        await until(pilot, lambda: prompt(app).startswith("추천" if ready else "정렬 기준"))
        transcript = app.transcript_text()
        for value in (search_status, message, f"{reason}: 2", notice, "searched=7", "failed=2"):
            assert value in transcript
        assert not api.posted("/installation-plans/generate")
        if ready:
            await pick(app, pilot, "추천")
            await type_in(app, pilot, "첫 질문", tui.DEFAULT_PROMPT)
            await until(pilot, lambda: len(api.posted("/installation-plans/generate")) == 1)

    run(api, scenario)


def test_quantized_alternative_highlight_details_and_consent_keep_selected_identity():
    api = FakeApi()
    first = candidate("inference")
    second = candidate("inference") | {
        "candidate_id": "cand_2", "estimated_memory_bytes": 61 * GIB,
        "model_info": {"name": "Fixture-Large-70B-Instruct-Q3_K_M", "repo": "very-long-publisher/Fixture-Large-70B",
                       "parameters": 70_000_000_000, "active_parameters": 8_000_000_000,
                       "size_bytes": 33 * GIB, "quantization": "Q3_K_M"},
        "purpose_score": {"value": .71, "source": "model_card", "comparison_group": "fixture-card",
                          "benchmarks": ["ifeval"]},
        "metrics": [{"benchmark": "ifeval", "comparison_group": "fixture-card",
                     "url": "https://example.com/fixture-card"}],
        "reasons": ["fixture shorter-context memory tradeoff"],
        "configuration": first["configuration"] | {
            "model_id": "opaque-fixture-quant-2", "quantization": "Q3_K_M", "context_length": 8192}}
    api.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [first, second]}

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴")
        await pick(app, pilot, "무엇을 할까요?")
        await pick(app, pilot, "용도")
        await pick(app, pilot, "정렬 기준")
        await until(pilot, lambda: prompt(app).startswith("추천 2개"))
        await pilot.press("enter")
        assert prompt(app).startswith("추천 2개") and not api.posted("/installation-plans/generate")
        await pilot.press("down", "down")
        await pilot.pause()
        detail = str(app.query_one("#candidate-detail").content)
        for value in (second["model_info"]["name"], second["model_info"]["repo"],
                      second["configuration"]["model_id"], "70B", "8B", "33.0 GiB", "61.0 GiB",
                      "8,192", "model_card", "ifeval", "fixture-card",
                      second["metrics"][0]["url"], second["reasons"][0]):
            assert value in detail
        await pilot.press("enter")
        await type_in(app, pilot, "첫 질문", tui.DEFAULT_PROMPT)
        await pick(app, pilot, "이 계획대로 진행할까요?", 1)
        await pick(app, pilot, "추천 2개", 1)
        await type_in(app, pilot, "첫 질문", tui.DEFAULT_PROMPT)
        await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))
        assert [body["candidate_id"] for body in api.posted("/installation-plans/generate")] == ["cand_2", "cand_2"]
        assert not api.posted("/installation-plans/plan_1/consents")
        await pick(app, pilot, "이 계획대로 진행할까요?")
        await until(pilot, lambda: bool(api.posted("/jobs")))
        assert api.posted("/jobs")[0]["configuration"] == second["configuration"]

    run(api, scenario)


def test_transport_error_finishes_progress_and_a_new_workflow_remains_usable():
    api = FakeApi()
    original_post = api.post
    interrupted = False

    def post(path, body=None, timeout=None):
        nonlocal interrupted
        if path.endswith("/diagnostics") and not interrupted:
            interrupted = True
            raise owner_api.OwnerApiError("synthetic diagnostic transport interruption")
        return original_post(path, body, timeout)

    api.post = post

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴")
        await until(pilot, lambda: prompt(app) == "메뉴"
                    and "synthetic diagnostic transport interruption" in app.transcript_text())
        spinner, = app.query(tui.Spinner)
        assert spinner.final is not None
        rendered = str(spinner.content)
        await pilot.pause(0.25)
        assert str(spinner.content) == rendered
        await pick(app, pilot, "메뉴")
        await until(pilot, lambda: prompt(app).startswith("무엇을 할까요?"))

    run(api, scenario)


class HistoryApi(FakeApi):
    def __init__(self, substitute=False):
        super().__init__("chat")
        self.old_candidate = candidate("inference") | {"candidate_id": "cand_old"}
        self.old_job = {"job_id": "job_old", "host_id": "host_1", "status": "succeeded",
                        "recommendation_id": "rec_old", "candidate_id": "cand_old",
                        "plan_id": "plan_old", "consent_id": "consent_old",
                        "configuration": dict(self.old_candidate["configuration"]),
                        "input": {"prompt": "이전 질문", "mode": "single"}}
        self.old_recommendation = {"recommendation_id": "rec_old", "status": "ready",
            "input": {"workload": "inference", "priority": "quality", "purpose": "chat_ko"},
            "candidates": [self.old_candidate]}
        if substitute:
            alternative = candidate("inference")
            alternative["configuration"]["model_id"] = "a-different-model"
            self.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [alternative]}

    def get(self, path):
        if path.startswith("/jobs?"):
            self.calls.append(("GET", path, None))
            return [self.old_job]
        if path == "/jobs/job_old":
            self.calls.append(("GET", path, None))
            return self.old_job
        if path == "/recommendations/rec_old":
            self.calls.append(("GET", path, None))
            return self.old_recommendation
        return super().get(path)


@pytest.mark.parametrize("workload", ["chat", "inference"])
def test_history_restarts_the_same_model_with_fresh_admission_and_new_consent(workload):
    api = HistoryApi()
    api.workload = workload

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="history")
        await pick(app, pilot, "작업 이력", key="job_old")
        await pick(app, pilot, "이 모델로 무엇을", key="chat" if workload == "chat" else "check")
        if workload == "chat":
            await type_in(app, pilot, "새 대화의 첫 메시지", "새로운 질문")
        await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))
        assert not api.posted("/jobs") and not api.posted("/installation-plans/plan_1/consents")
        assert api.posted("/hosts/host_1/diagnostics")
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == ("메시지" if workload == "chat" else "메뉴"))
        assert api.created_body["configuration"] == api.old_job["configuration"]
        assert api.created_body["consent_id"] != api.old_job["consent_id"]
        assert api.posted("/recommendations")[-1]["purpose"] == "chat"
        assert api.old_recommendation["input"]["purpose"] == "chat_ko"
        if workload == "chat":
            assert api.created_body["input"]["mode"] == "chat"
            await pilot.press("escape")
        else:
            assert api.created_body["input"] == {"prompt": tui.CHECK_PROMPT, "max_tokens": tui.CHECK_MAX_TOKENS}
            assert "완료 · 실행 검증 PASSED" in app.transcript_text()
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert api.old_job["status"] == "succeeded"

    run(api, scenario)


def test_ending_a_resumed_chat_refreshes_its_history_state_without_starting_a_new_job():
    api = FakeApi("chat")
    api.created_body = {"input": {"mode": "chat", "prompt": tui.DEFAULT_PROMPT}}
    original_get = api.get

    def get(path):
        if path.startswith("/jobs?"):
            return [original_get("/jobs/job_1")]
        return original_get(path)

    api.get = get

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="history")
        await until(pilot, lambda: prompt(app).startswith("작업 이력"))
        choices = app.query_one("#choices", tui.OptionList)
        assert owner_api.STATUS_KO["running"] in str(choices.get_option("job_1").prompt)
        await pilot.press("enter")
        await pick(app, pilot, "진행 중인 모델", key="open")
        await until(pilot, lambda: prompt(app) == "메시지")
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app).startswith("작업 이력"))
        assert api.cancelled
        choices = app.query_one("#choices", tui.OptionList)
        assert owner_api.STATUS_KO["running"] not in str(choices.get_option("job_1").prompt)
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app).startswith("이 모델로 무엇을"))
        assert not api.posted("/jobs")

    run(api, scenario)


def test_history_does_not_start_a_substitute_when_the_original_model_is_unavailable():
    api = HistoryApi(substitute=True)

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="history")
        await pick(app, pilot, "작업 이력", key="job_old")
        await pick(app, pilot, "이 모델로 무엇을", key="chat")
        await type_in(app, pilot, "새 대화의 첫 메시지", "다시 사용")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert not api.posted("/installation-plans/generate") and not api.posted("/jobs")

    run(api, scenario)


def test_manual_diagnosis_displays_both_training_states_and_hides_unsupported_mode():
    api = FakeApi()
    api.training_available["qlora"] = False

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="diagnose")
        await until(pilot, lambda: prompt(app) == "메뉴")
        status = str(app.query_one("#training-status").content)
        assert "LoRA 가능" in status and "QLoRA 선택 불가" in status
        assert "이 기기의 학습 실측 근거가 없습니다." in app.transcript_text()
        await pick(app, pilot, "메뉴", key="new")
        await until(pilot, lambda: prompt(app) == "무엇을 할까요?")
        choices = app.query_one("#choices", tui.OptionList)
        assert {choices.get_option_at_index(i).id for i in range(choices.option_count)} == {"chat", "inference", "lora"}
        assert len(api.posted("/hosts/host_1/diagnostics")) == 1
        assert not api.posted("/recommendations") and not api.posted("/jobs")
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == "용도")

    run(api, scenario)


def test_guidebook_during_chat_preserves_input_and_does_not_end_the_model():
    api = FakeApi("chat")

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="chat")
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == "메시지")
        app.query_one("#answer", Input).value = "입력 중인 질문"
        await pilot.press("f1")
        await until(pilot, lambda: isinstance(app.screen, tui.GuidebookScreen))
        await pilot.press("down", "enter", "tab", "pagedown", "escape")
        await until(pilot, lambda: not isinstance(app.screen, tui.GuidebookScreen))
        assert app.query_one("#answer", Input).value == "입력 중인 질문"
        assert not api.posted("/jobs/job_1/cancel")
        await pilot.press("enter")
        await until(pilot, lambda: len(api.posted("/jobs/job_1/chat/messages")) == 1 and prompt(app) == "메시지")
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")

    run(api, scenario)


@pytest.mark.parametrize("symlinked_install", [False, True])
def test_cache_deletion_requires_confirmation_and_preserves_noncache_files(tmp_path, symlinked_install):
    root = tmp_path / "agent"
    entry = root / "jobs" / "cache" / ("a" * 64)
    entry.mkdir(parents=True, mode=0o700)
    entry.parent.chmod(0o700)
    payload = entry / "model.gguf"
    payload.write_bytes(b"cached model bytes")
    payload.chmod(0o600)
    adapter = root / "saved-adapter"
    adapter.write_bytes(b"keep")
    api = FakeApi()

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="cache")
        await pick(app, pilot, "캐시 관리", 0)
        await until(pilot, lambda: prompt(app).startswith("선택한 다운로드 캐시"))
        assert payload.exists()
        await pilot.press("enter")
        await pick(app, pilot, "캐시 관리", 0)
        assert payload.exists()
        await pick(app, pilot, "선택한 다운로드 캐시", key="delete")
        await until(pilot, lambda: not payload.exists())
        assert adapter.read_bytes() == b"keep"
        assert not api.posted("/jobs")

    install = root
    if symlinked_install:
        install = tmp_path / "installed-agent"
        install.symlink_to(root, target_is_directory=True)
    run(api, scenario, agent_root=install)
