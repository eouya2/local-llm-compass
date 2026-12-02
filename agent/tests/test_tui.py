"""TUI flows driven by real key presses against a fake owner API (Textual pilot; no terminal or server)."""
import asyncio
from contextlib import contextmanager
from datetime import timedelta
import hashlib
import io
import json
import os

import pytest

pytest.importorskip("textual")

from rich.console import Console  # noqa: E402
from textual.events import Paste  # noqa: E402
from textual.widgets import Input  # noqa: E402

from compass_agent import owner_api, tui  # noqa: E402

GIB = 1024 ** 3
WEIGHTS = b"adapter-weights"
CONFIG = b'{"r": 8}'


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def candidate(workload):
    configuration = {"model_id": "qwen3-0-6b-mlx", "model_revision": "a" * 40,
                     "backend": "mlx", "backend_version": "0.32.2", "batch_size": 512,
                     "quantization": "8bit", "context_length": 16384, "workload": workload}
    if workload in owner_api.TRAINING:
        configuration |= {"batch_size": 2, "context_length": 256, "quantization": "4bit" if workload == "qlora" else "8bit",
                          "training": {"dataset_revision": "a" * 40, "lora_rank": 8, "iters": 120,
                                       "max_seq_length": 256, "num_layers": 8}}
    return {"candidate_id": "cand_1", "confidence": "medium", "estimated_memory_bytes": 2 * GIB,
            "evidence": {"memory": "measured", "speed": "measured"},
            "configuration": configuration,
            "runtime": {"backend": "mlx", "device_id": "gpu-0", "profile_id": "mlx-lm-0-32-2-macos-aarch64"}}


class FakeApi:
    """Owner API with one host; records every call. Jobs finish after one poll."""

    base = "http://127.0.0.1:8080"

    def __init__(self, workload="inference", artifacts=(), stale_reports=0):
        self.calls = []
        self.workload = workload
        self.artifacts = list(artifacts)
        self.job_polls = 0
        self.messages = [{"message_id": "m1", "role": "user", "content": "테스트용 첫 질문", "performance": None},
                         {"message_id": "m2", "role": "assistant", "content": "GPU는 병렬로 계산합니다.",
                          "performance": {"generation_tokens_per_second": 300.5}}]
        self.cancelled = False
        self.stale_reports = stale_reports
        self.recommendation = None
        self.agent_connected = True
        self.training_available = {"lora": True, "qlora": True}
        self.datasets = [{"dataset_id": "compass-ko-sample-v1", "revision": "a" * 40, "format": "jsonl-chat-v1",
                          "checksum": "sha256:" + "b" * 64, "license": "CC0-1.0", "source": "https://example.com/data",
                          "split": "train", "active": True}]
        self.created_body = None
        self.latest_report_id = None
        self.diagnostics = 0
        self.extra_jobs = []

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
                    "local_agent": {"connected": self.agent_connected, "model_chat": self.agent_connected, "local_tools": False,
                                    "detail": "파일·명령 도구는 연결되지 않았습니다."}}
        if path == "/datasets":
            return self.datasets
        if path == "/jobs/job_1":
            self.job_polls += 1
            body = self.created_body or {}
            chat = (body.get("input") or {}).get("mode") == "chat" or self.workload == "chat"
            done = self.cancelled if chat else self.job_polls > 1
            return {"job_id": "job_1", "host_id": "host_1", "status": ("cancelled" if chat else "succeeded") if done else "running",
                    "recommendation_id": body.get("recommendation_id", "rec_1"), "candidate_id": body.get("candidate_id", "cand_1"),
                    "configuration": body.get("configuration", candidate("inference" if self.workload == "chat" else self.workload)["configuration"]),
                    "input": body.get("input"), "dataset": body.get("dataset")}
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
            metrics = {
                "workload": self.workload, "validation_loss_before": 4.4, "validation_loss_after": 0.1,
                "keyword_hits_before": 0, "keyword_hits_after": 2, "eval_items": 2, "seconds": 3.4, "iters": 120,
                "eval_results": [
                    {"prompt": "기본 포트는?", "before": "8000입니다.\n다른 서비스 포트입니다.",
                     "after": "8080입니다.\n이 프로젝트의 기본 포트입니다.", "expected_keywords": ["8080"]},
                    {"prompt": "화면을 닫는 키는?", "before": "모르겠습니다.",
                     "after": "Esc입니다.\n메인 메뉴에서 누르세요.\n이전 화면으로 이동합니다.", "expected_keywords": ["Esc"]},
                ],
            } if self.workload in owner_api.TRAINING else None
            ended_chat = self.workload == "chat" and self.cancelled
            return {"job_id": "job_1", "status": "cancelled" if ended_chat else "succeeded",
                    "execution_validation": "NOT_TESTED" if ended_chat else "PASSED", "failure_code": None,
                    "artifacts": self.artifacts, "training_metrics": metrics}
        if path.startswith("/jobs?"):
            config = candidate("inference")["configuration"]
            finished = [{"job_id": job, "host_id": host, "status": "succeeded", "input": None, "configuration": config,
                         "created_at": f"2026-11-{day:02}T00:00:00Z"}
                        for job, host, day in (("job_1", "host_1", 10),
                                               ("job_2", "host_other", 20), ("job_3", "host_1", 15))]
            return finished + self.extra_jobs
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
            echoed = {"input": {"report_id": body["report_id"]}}  # the server echoes the admitted request
            if self.recommendation is not None:
                return echoed | self.recommendation
            selected = candidate(body["workload"])
            if body.get("dataset"):
                selected["configuration"]["training"]["dataset_revision"] = body["dataset"]["revision"]
            return echoed | {"recommendation_id": "rec_1", "status": "ready", "candidates": [selected],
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


def run(api, scenario, size=(160, 60), agent_root=None, *, demo=False):
    async def main():
        app = tui.CompassApp(api, "host_1", agent_root, demo=demo)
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
    await until(pilot, lambda: prompt(app).startswith(title) and not app.query_one("#answer").disabled)
    editor = app.query_one("#answer")
    if isinstance(editor, Input):
        editor.value = text
    else:
        editor.load_text(text)
    await pilot.press("enter")


async def to_consent(app, pilot, workload="inference", purpose="chat", dataset_index=0):
    await pick(app, pilot, "메뉴", key="new")
    await pick(app, pilot, "무엇을 할까요?", key=workload)
    if workload == "chat":
        await pick(app, pilot, "용도", key=purpose)
        await pick(app, pilot, "정렬 기준", key="memory")
        title = "추천 ·"
    elif workload == "inference":
        title = "구동 확인 · 모델 1개"
    else:
        title = f"{'LoRA' if workload == 'lora' else 'QLoRA'} 학습 설정 · 1개"
        await until(pilot, lambda: prompt(app) == "학습 데이터셋 선택")
        assert not app.api.posted("/recommendations")
        await pick(app, pilot, "학습 데이터셋 선택", dataset_index)
    await until(pilot, lambda: prompt(app).startswith(title))
    header = str(app.query_one("#header").content)
    assert "근거" not in header
    if workload in owner_api.TRAINING:
        assert all(column in header for column in ("시퀀스", "배치", "랭크"))
        assert "문맥" not in header
        await pilot.press("down")
        await until(pilot, lambda: "120회 반복" in str(app.query_one("#candidate-detail").content))
    elif workload == "inference":
        assert "문맥" not in header and app.query_one("#choices", tui.OptionList).option_count == 1
    else:
        assert "문맥" in header
    await pick(app, pilot, title, 0)
    if workload == "chat":
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        await pilot.press("f4", "enter")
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
        assert not api.posted("/jobs")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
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


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_training_binds_selected_dataset_shows_real_responses_and_saves_adapters(tmp_path, workload):
    artifacts = [{"kind": "adapter", "artifact_id": "art_w", "file_name": "adapters.safetensors", "stored": True,
                  "size_bytes": len(WEIGHTS), "checksum": digest(WEIGHTS)},
                 {"kind": "adapter", "artifact_id": "art_c", "file_name": "adapter_config.json", "stored": True,
                  "size_bytes": len(CONFIG), "checksum": digest(CONFIG)}]
    api = FakeApi(workload, artifacts)
    api.datasets += [api.datasets[0] | {"dataset_id": "class-notes", "revision": "b" * 40,
                                       "checksum": "sha256:" + "d" * 64}]
    target = tmp_path / "adapters"

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload=workload, dataset_index=1)
        choices = app.query_one("#choices", tui.OptionList)
        assert "동의하고 학습" in str(choices.get_option("yes").prompt)
        assert "120회 반복" in str(app.query_one("#header").content)
        assert "학습 데이터 class-notes · CC0-1.0 · bbbbbbbbbbbb" in str(app.query_one("#header").content)
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await pick(app, pilot, "다음", key="compare")
        await until(pilot, lambda: isinstance(app.screen, tui.TrainingComparisonScreen))
        before, after = (app.screen.query_one(f"#training-{leg}") for leg in ("before", "after"))
        await until(pilot, lambda: before.region.height >= 2 and after.region.height >= 2)
        assert str(before.content).startswith("8000입니다.") and str(after.content).startswith("8080입니다.")
        await pilot.press("down")
        await until(pilot, lambda: str(after.content).startswith("Esc입니다.") and after.region.height >= 3)
        assert str(before.content) == "모르겠습니다."
        await pilot.press("escape")
        await pick(app, pilot, "다음", key="save")
        await type_in(app, pilot, "저장할 폴더", str(target))
        await until(pilot, lambda: "✓ 저장" in app.transcript_text())

    run(api, scenario, size=(84, 24))
    [request] = api.posted("/recommendations")
    [job] = api.posted("/jobs")
    assert request["workload"] == workload and request["dataset"]["dataset_id"] == "class-notes"
    assert "purpose" not in request and request["priority"] == "memory" and request["live_search"] is False
    assert job["dataset"] == request["dataset"] and job["input"] is None
    assert job["configuration"]["training"]["dataset_revision"] == "b" * 40
    assert (target / "adapters.safetensors").read_bytes() == WEIGHTS
    assert {oct(path.stat().st_mode & 0o777) for path in target.iterdir()} == {"0o600"}


def test_chat_sends_messages_and_escape_ends_it_by_cancelling_the_job():
    api = FakeApi("chat")
    first_reply = api.messages.pop()

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="chat", purpose="coding")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "메시지")
        await pilot.pause()
        composer = app.query_one("#answer", tui.MessageEditor)
        position = composer.region
        assert composer.disabled and app.query_one("#chat-messages").region.bottom <= position.y
        api.messages.append(first_reply)
        await until(pilot, lambda: not composer.disabled)
        app.post_message(Paste("첫 줄\n두 번째 줄"))
        await pilot.pause()
        await pilot.press("ctrl+j", "a")
        assert composer.text == "첫 줄\n두 번째 줄\na"
        await pilot.press("enter")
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
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        await pilot.press("enter", "enter")
        assert prompt(app).startswith("추천 ·")
        assert len(api.posted("/installation-plans/generate")) == 1
        assert len(api.posted("/hosts/host_1/diagnostics")) == 1

    run(api, scenario, size=(84, 24))
    [job] = api.posted("/jobs")
    assert job["input"]["mode"] == "chat"
    assert job["input"]["prompt"].startswith("Python으로 리스트에서 중복을 제거")
    assert "[3, 1, 3, 2, 1]" in job["input"]["prompt"]
    assert job["input"]["max_tokens"] == 1024
    assert api.posted("/recommendations")[0]["purpose"] == "coding"
    assert api.posted("/jobs/job_1/chat/messages") == [{"content": "첫 줄\n두 번째 줄\na"}]
    assert api.posted("/jobs/job_1/cancel") == [None]


def test_purpose_examples_do_not_overwrite_or_mix_drafts():
    api = FakeApi()

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")

        async def open_question(purpose):
            await pick(app, pilot, "용도", key=purpose)
            await pick(app, pilot, "정렬 기준", key="memory")
            await pick(app, pilot, "추천 ·")
            await until(pilot, lambda: prompt(app).startswith("첫 질문"))
            return app.query_one("#answer", tui.MessageEditor)

        editor = await open_question("docs")
        assert not editor.text
        await pilot.press("f4")
        assert "회의 메모" in editor.text and "할 일" in editor.text
        editor.load_text("내 문서 초안")
        await pilot.press("f4")
        assert editor.text == "내 문서 초안"
        for title in ("추천 ·", "정렬 기준", "용도"):
            await pilot.press("escape")
            await until(pilot, lambda: prompt(app).startswith(title))
        editor = await open_question("reasoning")
        assert not editor.text
        await pilot.press("f4")
        assert "76,000원" in editor.text and "검산" in editor.text
        for title in ("추천 ·", "정렬 기준", "용도"):
            await pilot.press("escape")
            await until(pilot, lambda: prompt(app).startswith(title))
        assert (await open_question("docs")).text == "내 문서 초안"
        assert not api.posted("/installation-plans/generate") and not api.posted("/jobs")

    run(api, scenario)


def test_history_hides_other_pcs_and_orders_active_then_newest():
    api = FakeApi()
    configuration = candidate("inference")["configuration"]
    api.extra_jobs = [{"job_id": "job_4", "host_id": "host_1", "status": "running",
                       "configuration": configuration, "created_at": "2026-11-05T00:00:00Z"},
                      {"job_id": "job_5", "host_id": "host_1", "status": "cancelled", "configuration": configuration,
                       "input": {"mode": "chat", "prompt": tui.TUNE_PROMPTS["coding"][0]},
                       "created_at": "2026-11-04T00:00:00Z"},
                      {"job_id": "job_6", "host_id": "host_1", "status": "cancelled", "configuration": configuration,
                       "input": {"mode": "chat", "prompt": "안녕?"}, "created_at": "2026-11-03T00:00:00Z"}]

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="history")
        await until(pilot, lambda: prompt(app).startswith("작업 이력 · 5개"))
        rows = app.query_one("#choices", tui.OptionList)
        assert [rows.get_option_at_index(i).id for i in range(rows.option_count)] == [
            "job_4", "job_3", "job_1", "job_5", "job_6"]
        labels = {rows.get_option_at_index(i).id: str(rows.get_option_at_index(i).prompt) for i in range(rows.option_count)}
        # An auto-tuning session is a measurement, not a conversation the owner started.
        assert "측정 끝" in labels["job_5"] and "자동 튜닝" in labels["job_5"]
        assert "대화 종료" in labels["job_6"] and "자동 튜닝" not in labels["job_6"]

    run(api, scenario)


def test_keys_still_reach_the_prompt_after_a_click_elsewhere():
    """Clicking the transcript (e.g. to raise the window) or clearing focus must not leave the arrows dead."""
    api = FakeApi("chat")

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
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
    post = api.post

    def recommend(path, body=None, timeout=None):
        if path == "/recommendations" and not body["live_search"]:
            api.calls.append(("POST", path, body))
            return {"recommendation_id": "rec_saved", "status": "no_candidates", "candidates": []}
        return post(path, body, timeout)

    api.post = recommend

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?")
        await pick(app, pilot, "용도")
        await pick(app, pilot, "정렬 기준")
        await until(pilot, lambda: prompt(app).startswith("추천"))
        assert "현재 목록에 후보 없음" in str(app.query_one("#model-controls").content)
        assert [request["live_search"] for request in api.posted("/recommendations")] == [False]
        await pilot.press("f2")
        await until(pilot, lambda: prompt(app).startswith("추천") and message in app.transcript_text())
        assert [request["live_search"] for request in api.posted("/recommendations")] == [False, True]
        transcript = app.transcript_text()
        for value in (search_status, message, f"{reason}: 2", notice, "searched=7", "failed=2"):
            assert value in transcript
        assert not api.posted("/installation-plans/generate")
        if ready:
            await pick(app, pilot, "추천")
            await type_in(app, pilot, "첫 질문", "한국어로 짧게 답해 줘.")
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
    other_setting = second | {"candidate_id": "cand_long", "configuration": second["configuration"] | {"context_length": 16384}}
    more = [first | {"candidate_id": f"cand_{i}", "configuration": first["configuration"] | {"model_id": f"model-{i}"}}
            for i in range(3, 16)]
    api.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [first, *more, second, other_setting]}

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?")
        await pick(app, pilot, "용도")
        await pick(app, pilot, "정렬 기준")
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        await pilot.pause()
        assert app.query_one("#transcript").region.height >= 2
        await pilot.press("enter")
        assert prompt(app).startswith("추천 ·") and not api.posted("/installation-plans/generate")
        await pilot.press("ctrl+f")
        field = app.query_one("#model-filter", Input)
        assert app.focused is field
        field.value = "not-a-model"
        await until(pilot, lambda: "일치하는 모델 없음" in str(app.query_one("#model-controls").content))
        field.value = "very-long-publisher q3_k_m"
        await until(pilot, lambda: app.query_one("#choices").option_count == 1)
        await pilot.press("f3")
        await until(pilot, lambda: app.query_one("#choices").option_count == 2)
        await pilot.press("enter")
        assert prompt(app).startswith("추천 ·")
        await pilot.pause()
        detail = str(app.query_one("#candidate-detail").content)
        assert app.query_one("#transcript").region.height >= 2
        for value in (second["model_info"]["name"], second["model_info"]["repo"],
                      second["configuration"]["model_id"], "70B", "8B", "33.0 GiB", "61.0 GiB",
                      "8,192", "model_card", "ifeval", "fixture-card",
                      second["metrics"][0]["url"], second["reasons"][0]):
            assert value in detail
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        editor = app.query_one("#answer", tui.MessageEditor)
        assert editor.text == ""
        oversized = "x" * 4097
        app.post_message(Paste(oversized))
        await pilot.press("enter")
        assert editor.text == oversized and not api.posted("/installation-plans/generate")
        editor.clear()
        first_message = "첫 번째 요구사항\n두 번째 요구사항"
        app.post_message(Paste(first_message))
        await pilot.press("enter")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="edit")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        assert app.query_one("#answer", tui.MessageEditor).text == first_message
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        assert app.query_one("#model-filter", Input).value == "very-long-publisher q3_k_m"
        await pick(app, pilot, "추천 ·", key="cand_2")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))
        assert [body["candidate_id"] for body in api.posted("/installation-plans/generate")] == ["cand_2", "cand_2"]
        assert not api.posted("/installation-plans/plan_1/consents")
        await pick(app, pilot, "이 계획대로 진행할까요?")
        await until(pilot, lambda: bool(api.posted("/jobs")))
        assert api.posted("/jobs")[0]["configuration"] == second["configuration"]
        assert api.posted("/jobs")[0]["input"]["prompt"] == first_message

    run(api, scenario, size=(84, 24))


def test_cache_filter_lists_only_complete_matching_model_revisions(monkeypatch, tmp_path):
    api = FakeApi()
    model = candidate("inference")
    revision = model["configuration"]["model_revision"]
    model_id = model["configuration"]["model_id"]
    wrong_revision = model | {"candidate_id": "different_revision",
                              "configuration": model["configuration"] | {"model_revision": "b" * 40}}
    partial = model | {"candidate_id": "partial",
                       "configuration": model["configuration"] | {"model_id": "unfinished-model"}}
    api.recommendation = {"recommendation_id": "rec_1", "status": "ready",
                          "candidates": [wrong_revision, partial, model]}
    monkeypatch.setattr(tui, "inspect_cache", lambda _: {"entries": [
        {"kind": "model", "name": model_id, "version": revision, "partial": False},
        {"kind": "model", "name": "unfinished-model", "version": revision, "partial": True},
    ]})

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="chat")
        await pick(app, pilot, "정렬 기준", key="memory")
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        choices = app.query_one("#choices", tui.OptionList)
        assert "캐시" in str(choices.get_option("cand_1").prompt)
        assert "캐시" not in str(choices.get_option("different_revision").prompt)
        assert "캐시" not in str(choices.get_option("partial").prompt)
        await pilot.press("ctrl+f")
        app.post_message(Paste(f"캐시 {model_id}"))
        await until(pilot, lambda: choices.option_count == 1)
        assert choices.get_option_at_index(0).id == "cand_1"
        await pilot.press("enter")
        await until(pilot, lambda: "이 PC에 모델 파일 있음" in str(app.query_one("#candidate-detail").content))
        assert not api.posted("/installation-plans/generate") and not api.posted("/jobs")

    run(api, scenario, size=(84, 24), agent_root=tmp_path)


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
        await pick(app, pilot, "메뉴", key="new")
        await until(pilot, lambda: prompt(app) == "메뉴"
                    and "synthetic diagnostic transport interruption" in app.transcript_text())
        spinner, = app.query(tui.Spinner)
        assert spinner.final is not None
        rendered = str(spinner.content)
        await pilot.pause(0.25)
        assert str(spinner.content) == rendered
        await pick(app, pilot, "메뉴", key="new")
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
            await until(pilot, lambda: prompt(app).startswith("새 대화의 첫 메시지"))
            assert app.query_one("#answer", tui.MessageEditor).text == ""
            await type_in(app, pilot, "새 대화의 첫 메시지", "새로운 질문")
        await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))
        assert not api.posted("/jobs") and not api.posted("/installation-plans/plan_1/consents")
        assert api.posted("/hosts/host_1/diagnostics")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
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
    api.created_body = {"input": {"mode": "chat", "prompt": "테스트용 첫 질문"}}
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
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert "다른 모델로 자동 대체하지 않았습니다" in app.transcript_text()
        assert not api.posted("/installation-plans/generate") and not api.posted("/jobs")

    run(api, scenario)


def test_rediagnosis_replaces_results_and_displays_supported_training():
    api = FakeApi()
    api.training_available["qlora"] = False

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="cache")
        await until(pilot, lambda: prompt(app) == "메뉴" and "--agent-root" in app.transcript_text())
        for report in ("rep_1", "rep_2"):
            await pick(app, pilot, "메뉴", key="diagnose")
            await until(pilot, lambda: prompt(app) == "메뉴" and api.latest_report_id == report)
        status = str(app.query_one("#training-status").content)
        assert "LoRA 가능" in status and "QLoRA 선택 불가" in status
        assert "이 기기의 학습 실측 근거가 없습니다." in app.transcript_text()
        await pick(app, pilot, "메뉴", key="new")
        await until(pilot, lambda: prompt(app) == "무엇을 할까요?")
        choices = app.query_one("#choices", tui.OptionList)
        assert {choices.get_option_at_index(i).id for i in range(choices.option_count)} == {
            "chat", "inference", "tune", "lora"}
        transcript = app.transcript_text()
        assert transcript.count("✓ 진단") == 1
        assert transcript.count("✓ 사용 범위") == 1
        assert transcript.count("이 기기의 학습 실측 근거가 없습니다.") == 1
        assert "--agent-root" in transcript
        assert len(api.posted("/hosts/host_1/diagnostics")) == 2
        assert not api.posted("/recommendations") and not api.posted("/jobs")
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == "용도")

    run(api, scenario)


@pytest.mark.parametrize("connected", [True, False])
def test_demo_result_routes_model_use_and_main_menu_separately(connected):
    api = FakeApi()
    api.agent_connected = connected
    api.training_available["qlora"] = False

    async def scenario(app, pilot):
        await until(pilot, lambda: prompt(app) == "하드웨어 진단 결과")
        await pilot.pause()
        choices = app.query_one("#choices", tui.OptionList)
        ids = [choices.get_option_at_index(i).id for i in range(choices.option_count)]
        if connected:
            assert ids == ["chat", "inference", "tune", "lora", "main-menu"]
            await pilot.click(choices, offset=(3, 1 + ids.index("chat")))
            await until(pilot, lambda: prompt(app) == "용도")
            await pilot.press("escape")
            await until(pilot, lambda: prompt(app) == "하드웨어 진단 결과")
        else:
            assert ids == ["main-menu"]
            assert "실행기 연결이 끊겼습니다" in str(app.query_one("#header").content)
        choices = app.query_one("#choices", tui.OptionList)
        await pilot.click(choices, offset=(3, 1 + choices.get_option_index("main-menu")))
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert app.query_one("#choices", tui.OptionList).get_option("cache")
        assert len(api.posted("/hosts/host_1/diagnostics")) == 1
        assert not api.posted("/recommendations") and not api.posted("/jobs")

    run(api, scenario, size=(84, 24), demo=True)


def test_demo_waiting_behind_chat_does_not_queue_diagnostics_and_resumes_on_request():
    api = FakeApi("chat")
    get = api.get

    def active_chat(path):
        if path.startswith("/jobs?"):
            return [{"job_id": "job_1", "host_id": "host_1", "input": {"mode": "chat"},
                     "configuration": candidate("inference")["configuration"],
                     "status": "cancelled" if api.cancelled else "running"}]
        return get(path)

    api.get = active_chat

    async def scenario(app, pilot):
        await until(pilot, lambda: prompt(app) == "하드웨어 진단 대기")
        assert "qwen3-0-6b-mlx 실행 중" in str(app.query_one("#header").content)
        assert not api.posted("/hosts/host_1/diagnostics") and not api.posted("/jobs/job_1/cancel")
        await pick(app, pilot, "하드웨어 진단 대기", key="chat")
        await until(pilot, lambda: prompt(app) == "메시지")
        assert not api.posted("/jobs/job_1/cancel")
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "하드웨어 진단 결과")
        assert len(api.posted("/jobs/job_1/cancel")) == len(api.posted("/hosts/host_1/diagnostics")) == 1

    run(api, scenario, size=(84, 24), demo=True)


def test_escape_cancels_only_the_current_queued_diagnostic():
    api = FakeApi()
    get, post = api.get, api.post

    def queued(path):
        if path == "/hosts/host_1/diagnostics/diag_1":
            return {"diagnostic_id": "diag_1", "status": "queued"}
        return get(path)

    def cancel(path, body=None, timeout=None):
        if path == "/hosts/host_1/diagnostics/diag_1/cancel":
            api.calls.append(("POST", path, body))
            return {"diagnostic_id": "diag_1", "status": "cancelled"}
        return post(path, body, timeout)

    api.get, api.post = queued, cancel

    async def scenario(app, pilot):
        await until(pilot, lambda: "실행기가 진단을 시작하기를 기다리는 중" in app.transcript_text())
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert api.posted("/hosts/host_1/diagnostics/diag_1/cancel") == [None]
        assert "진단 요청을 취소했습니다" in app.transcript_text()

    run(api, scenario, demo=True)


@pytest.fixture
def guidebook(monkeypatch):
    chapters = [
        {"chapter_id": "intro", "title": "머리말", "markdown": "이 책을 소개합니다."},
        {"chapter_id": "start", "title": "시작하기", "markdown": "첫 번째 장입니다."},
        {"chapter_id": "recommendation", "title": "학습 준비", "markdown": "데이터를 고릅니다."},
        {"chapter_id": "chat", "title": "메모리 확인", "markdown":
            "학습 전에 메모리를 확인합니다.\n\n### 확인 순서\n\n" + "\n\n".join(f"{i}번째 설명" for i in range(40))},
    ]
    book = {"title": "한국어 가이드북", "chapters": chapters}
    monkeypatch.setattr(tui, "load_guidebook", lambda: book)
    return book


def test_guidebook_searches_titles_and_bodies_locally_and_clears_the_filter(guidebook):
    api = FakeApi()
    chapters = guidebook["chapters"]

    async def scenario(app, pilot):
        await until(pilot, lambda: prompt(app) == "메뉴")
        calls = list(api.calls)
        await pilot.press("f1")
        await until(pilot, lambda: isinstance(app.screen, tui.GuidebookScreen))
        screen = app.screen
        listing = screen.query_one("#book-chapters", tui.OptionList)
        field = screen.query_one("#book-search", Input)
        content = screen.query_one("#book-content", tui.Markdown)
        body = screen.query_one("#book-body")
        await until(pilot, lambda: listing.has_focus and content.source == chapters[1]["markdown"])
        assert body.region.width > listing.region.width and body.region.height >= 10
        assert screen.query_one("#book-hints").region.bottom <= 24

        await pilot.press("slash")
        assert field.has_focus
        app.post_message(Paste("학습"))
        await until(pilot, lambda: [option.id for option in listing.options] == ["recommendation", "chat"])
        await pilot.press("enter", "down", "enter")
        await until(pilot, lambda: body.has_focus and content.source == chapters[3]["markdown"])
        assert content.query("MarkdownH3")
        await pilot.press("pagedown")
        await until(pilot, lambda: body.scroll_y > 0)

        await pilot.press("ctrl+u")
        await until(pilot, lambda: field.has_focus and not field.value and listing.option_count == len(chapters))
        app.post_message(Paste("존재하지 않는 검색어"))
        await until(pilot, lambda: not listing.option_count and "검색 결과가 없습니다" in str(
            screen.query_one("#book-chapter-title").content))
        assert chapters[3]["markdown"] != content.source
        await pilot.press("enter")
        assert field.has_focus
        await pilot.press("ctrl+u")
        await until(pilot, lambda: listing.option_count == len(chapters) and content.source == chapters[0]["markdown"])
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, tui.GuidebookScreen))
        assert prompt(app) == "메뉴" and api.calls == calls

    run(api, scenario, size=(80, 24))


def test_guidebook_from_model_picker_opens_recommendation_or_first_available_chapter(guidebook):
    api = FakeApi("inference")

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="inference")
        await until(pilot, lambda: isinstance(app.focused, tui.CandidateList))
        picker = app.focused
        await pilot.press("down")
        selection = picker.highlighted_option
        for chapter_id in ("recommendation", "intro"):
            await pilot.press("f1")
            await until(pilot, lambda: isinstance(app.screen, tui.GuidebookScreen))
            listing = app.screen.query_one("#book-chapters", tui.OptionList)
            await until(pilot, lambda: listing.highlighted_option and listing.highlighted_option.id == chapter_id)
            await pilot.press("f1")
            await until(pilot, lambda: picker.has_focus)
            assert picker.highlighted_option is selection
            guidebook["chapters"] = guidebook["chapters"][:1]

    run(api, scenario, size=(80, 24))


def test_guidebook_during_chat_preserves_input_and_does_not_end_the_model(guidebook):
    api = FakeApi("chat")

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="chat")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "메시지"
                    and not app.query_one("#answer", tui.MessageEditor).disabled)
        app.query_one("#answer", tui.MessageEditor).load_text("입력 중인 질문")
        await pilot.press("f1")
        await until(pilot, lambda: isinstance(app.screen, tui.GuidebookScreen))
        listing = app.screen.query_one("#book-chapters", tui.OptionList)
        await until(pilot, lambda: listing.highlighted_option and listing.highlighted_option.id == "chat")
        await pilot.press("enter", "pagedown", "slash")
        app.post_message(Paste("검색 중인 단어"))
        await pilot.pause()
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, tui.GuidebookScreen))
        assert app.query_one("#answer", tui.MessageEditor).text == "입력 중인 질문"
        assert not api.posted("/jobs/job_1/cancel")
        await pilot.press("enter")
        await until(pilot, lambda: len(api.posted("/jobs/job_1/chat/messages")) == 1 and prompt(app) == "메시지")
        assert api.posted("/jobs/job_1/chat/messages") == [{"content": "입력 중인 질문"}]
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")

    run(api, scenario, size=(80, 24))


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


def engine_candidate(candidate_id, model_id, backend, quantization, *, context=4096, speculative=None):
    item = candidate("inference") | {"candidate_id": candidate_id, "runtime": {
        "backend": backend, "device_id": "cpu" if backend == "cpu" else "gpu-0", "profile_id": f"profile-{backend}"}}
    item["configuration"] = item["configuration"] | {
        "model_id": model_id, "quantization": quantization, "context_length": context,
        "backend": "mlx" if backend == "mlx" else "llama.cpp"}
    return item | ({"speculative": speculative} if speculative else {})


def test_tuning_variants_pair_one_model_across_gpu_engines_and_never_guess_other_models():
    granted = {"draft_model_id": "qwen3-0-6b-mlx", "num_draft_tokens": 3}
    mlx = engine_candidate("mlx", "qwen3-8b-mlx", "mlx", "4bit", speculative=granted)
    metal = engine_candidate("metal", "qwen3-8b", "metal", "Q4_K_M")
    cpu = engine_candidate("cpu", "qwen3-8b", "cpu", "Q4_K_M")
    others = [engine_candidate("bits", "qwen3-8b", "metal", "Q8_0"),
              engine_candidate("context", "qwen3-8b", "metal", "Q4_K_M", context=8192),
              engine_candidate("model", "qwen3-14b", "metal", "Q4_K_M")]
    recommendation = {"candidates": [*others, cpu, metal, mlx]}
    assert [(v["candidate"]["candidate_id"], v["draft"], v["mode"]) for v in owner_api.tuning_variants(recommendation, mlx)] == [
        ("mlx", True, "default"), ("mlx", False, "off"), ("metal", True, "probe"), ("metal", False, "default")]
    assert [(v["candidate"]["candidate_id"], v["mode"]) for v in owner_api.tuning_variants(recommendation, cpu)] == [
        ("cpu", "probe"), ("cpu", "default")]
    live = engine_candidate("live", "hf-x", "mlx", "4bit") | {"model_info": {"repo": "mlx-community/Qwen2.5-0.5B-Instruct-4bit"}}
    gguf = engine_candidate("gguf", "hf-y", "metal", "Q4_K_M") | {"model_info": {"repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF"}}
    assert owner_api.model_stem(live) == owner_api.model_stem(gguf) == "qwen2.5-0.5b-instruct"


class TuneApi(FakeApi):
    """One model on two engines. Every plan is its own chat session: a warm-up reply, then one reply per measured
    prompt at the rates scripted for its setting (None: the first measured reply fails), and the session's draft
    acceptance in its logs once it ended. A setting is (candidate_id, speculative mode, draft_tokens)."""

    WARMUP_RATE = 999.0

    def __init__(self, rates, acceptance=(), refused=(), hold=False, report_age=0):
        super().__init__("inference")
        self.recommendation = {
            "recommendation_id": "rec_1", "status": "ready", "missing_fields": [], "exclusions": [],
            "input": {"report_id": "rep_1"},
            "candidates": [engine_candidate("cand_mlx", "qwen3-8b-mlx", "mlx", "4bit"),
                           engine_candidate("cand_metal", "qwen3-8b", "metal", "Q4_K_M"),
                           engine_candidate("cand_other", "qwen3-4b", "metal", "Q4_K_M")]}
        self.rates, self.acceptance = rates, dict(acceptance)
        self.refused, self.hold, self.report_age = set(refused), hold, report_age
        self.plans, self.jobs, self.sessions, self.stopped = {}, {}, {}, set()
        self.latest_report_id = "rep_1"

    def setting(self, job_id):
        return self.plans[self.jobs[job_id]["plan_id"]]

    def get(self, path):
        if path.startswith("/hosts/host_1/capabilities/rep_"):
            stored = super().get(path)
            age = self.report_age if path.endswith("rep_1") else 0
            stored["report"]["created_at"] = (
                tui.datetime.now(tui.timezone.utc) - timedelta(seconds=age)).isoformat().replace("+00:00", "Z")
            return stored
        if not path.startswith("/jobs/job_"):
            return super().get(path)
        self.calls.append(("GET", path, None))
        job_id = path.split("/")[2].split("?")[0]
        status = "cancelled" if job_id in self.stopped else "running"
        if path.endswith("/result"):
            return {"job_id": job_id, "status": status, "execution_validation": "NOT_TESTED", "failure_code": None,
                    "artifacts": [], "training_metrics": None}
        if "/logs" in path:
            counts = self.acceptance.get(self.setting(job_id))
            if status != "cancelled" or counts is None or not path.endswith("after_sequence=0"):
                return []
            return [{"sequence": 1, "level": "info", "message": "Draft acceptance: {}/{} drafted tokens accepted "
                     "({:.1f}%)".format(*counts, 100 * counts[0] / counts[1])}]
        if "/chat/messages" in path:
            messages = self.sessions[job_id]
            if messages[-1]["role"] == "user" and not self.hold and status == "running":
                scripted = self.rates[self.setting(job_id)]
                index = sum(message["role"] == "assistant" for message in messages)
                rate = self.WARMUP_RATE if index == 0 else None if scripted is None else scripted[index - 1]
                messages.append({"message_id": f"{job_id}_m{len(messages) + 1}", "role": "assistant", "content": "답변",
                                 "status": "failed" if rate is None else "answered",
                                 "performance": None if rate is None else {"generation_tokens_per_second": rate}})
            ids = [message["message_id"] for message in messages]
            start = ids.index(path.split("after=")[1]) + 1 if "after=" in path else 0
            return {"messages": messages[start:]}
        return self.jobs[job_id] | {"job_id": job_id, "host_id": "host_1", "status": status}

    def post(self, path, body=None, timeout=None):
        if path == "/hosts/host_1/diagnostics":
            self.report_age = 0
        if path == "/installation-plans/generate":
            self.calls.append(("POST", path, body))
            key = body["candidate_id"], body.get("speculative", "default"), body.get("draft_tokens")
            if key[:2] in self.refused:
                raise owner_api.OwnerApiError(
                    "POST /installation-plans/generate: HTTP 409 No draft model pairs with this candidate")
            if key[2] is not None and key[1] != "probe":
                raise owner_api.OwnerApiError(
                    "POST /installation-plans/generate: HTTP 409 Draft token count needs a draft model")
            plan_id = f"plan_{len(self.plans) + 1}"
            self.plans[plan_id] = key
            changes = [{"kind": "model", "name": body["candidate_id"], "version": "rev", "download_bytes": 600 * 2 ** 20}]
            if key[1] == "probe":
                changes.append({"kind": "model", "name": "qwen3-0-6b", "version": "rev", "download_bytes": 100 * 2 ** 20,
                                "speculative": {"num_draft_tokens": key[2] or 3}})
            return {"plan_id": plan_id, "version": len(self.plans), "digest": "sha256:" + "c" * 64,
                    "expires_at": "2026-11-17T00:00Z", "changes": changes}
        if path.startswith("/installation-plans/plan_") and path.endswith("/consents"):
            self.calls.append(("POST", path, body))
            return {"consent_id": "consent_" + path.split("_")[1].split("/")[0], "status": "active"}
        if path == "/jobs":
            self.calls.append(("POST", path, body))
            job_id = f"job_{len(self.jobs) + 1}"
            self.jobs[job_id] = body
            self.sessions[job_id] = [{"message_id": f"{job_id}_m1", "role": "user", "content": body["input"]["prompt"],
                                      "status": "pending", "performance": None}]
            return {"job_id": job_id, "status": "queued"}
        if path.startswith("/jobs/job_") and path.endswith("/chat/messages"):
            self.calls.append(("POST", path, body))
            messages = self.sessions[path.split("/")[2]]
            messages.append({"message_id": f"{path.split('/')[2]}_m{len(messages) + 1}", "role": "user",
                             "content": body["content"], "status": "pending", "performance": None})
            return messages[-1]
        if path.startswith("/jobs/job_") and path.endswith("/cancel"):
            self.calls.append(("POST", path, body))
            self.stopped.add(path.split("/")[2])
            return {"job_id": path.split("/")[2], "status": "running"}
        return super().post(path, body, timeout)

    def consents(self):
        return [path for method, path, _ in self.calls if method == "POST" and path.endswith("/consents")]

def test_default_chat_skips_purpose_measurement_and_saved_draft(tmp_path, monkeypatch):
    api = FakeApi("chat")
    monkeypatch.setattr(tui.CompassApp, "tuning", lambda *_: pytest.fail("quick chat consulted tuning"))

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴")
        await pick(app, pilot, "기본 설정 · 모델 선택")
        await type_in(app, pilot, "첫 질문", "안녕")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        assert not api.posted("/jobs") and not api.posted("/installation-plans/plan_1/consents")
        assert "speculative" not in api.posted("/installation-plans/generate")[-1]
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: api.created_body is not None)
        assert api.created_body["input"]["prompt"] == "안녕"

    run(api, scenario, agent_root=tmp_path)


def test_card_comparison_only_measures_after_consent_and_remembers_users_slower_choice(monkeypatch, tmp_path):
    api = TuneApi({("cand_mlx", "off", None): [50., 60., 70.], ("cand_metal", "off", None): [10., 20., 30.]})
    card = {"repo": "owner/test", "revision": "a" * 40, "url": "https://huggingface.co/owner/test", "engines": []}
    monkeypatch.setattr(tui.model_card, "read_card", lambda _: card)
    monkeypatch.setattr(tui.model_card, "resolve_candidates", lambda _, cs: {
        "matches": cs[:2], "alternatives": [], "blocked": [], "notes": []})

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="card")
        await type_in(app, pilot, "Hugging Face 모델 카드", "owner/test")
        await pick(app, pilot, "모델 카드 · 실행 방법", key="0")
        await pick(app, pilot, "이 실행 방법", key="compare")
        await pick(app, pilot, "비교할 상대 엔진", key="0")
        await until(pilot, lambda: prompt(app) == "두 실행 구성을 비교할까요?")
        assert not api.jobs and not api.consents()
        await pick(app, pilot, "두 실행 구성", key="yes")
        await until(pilot, lambda: prompt(app) == "어느 설정을 사용할까요?")
        assert api.stopped == set(api.jobs) and len(api.jobs) == 2
        measurements = shown(app, "#prompt-details Static")
        assert "60.0 tok/s" in measurements and "20.0 tok/s" in measurements and "첫 출력 미보고" in measurements
        for job_id in api.jobs:
            assert [p["content"] for p in api.posted(f"/jobs/{job_id}/chat/messages")] == list(tui.TUNE_PROMPTS["chat"][1:])
        await pick(app, pilot, "어느 설정", key="1")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        assert "Metal" in str(app.query_one("#header").content)

    run(api, scenario, agent_root=tmp_path)
    candidates = api.recommendation["candidates"]
    path = tui.card_choices.preference_path(tmp_path, "host_1", card)
    assert tui.card_choices.saved_choice(path, candidates) is candidates[1]
    assert tui.card_choices.saved_choice(path, candidates[:1]) is None


class CudaCardApi(TuneApi):
    def __init__(self, *, llama=True):
        super().__init__({("cuda", "off", None): [27., 30., 33.]})
        self.recommendation["candidates"] = [engine_candidate("cuda", "qwen3-0.6b", "cuda", "Q4_K_M")] if llama else []
        self.sampling = {"temperature": 0.42, "top_k": 15, "top_p": 0.81, "min_p": 0.02}
        if llama:
            self.recommendation["candidates"][0]["generation_defaults"] = self.sampling
        self.cleanup_receipt = None
        self.events = []

    def get(self, path):
        reply = super().get(path)
        if "/capabilities/rep_" in path:
            report = reply["report"]
            obs = lambda v: {"value": v, "status": "observed"}
            report["system"].update(os=obs("linux"), architecture=obs("x86_64"),
                                    execution_context=obs("wsl"), wsl_version=obs(2))
            report["memory"]["pools"] = [{"id": "vram", "kind": "dedicated_vram", "scope": "device"}]
            report["gpu_inventory"]["devices"] = [{"id": "gpu-0", "vendor": obs("nvidia"),
                                                   "model": obs("test GPU"), "memory_pool_ids": ["vram"]}]
        return reply

    def post(self, path, body=None, timeout=None):
        if path == "/hosts/host_1/card-routes/vllm":
            self.calls.append(("POST", path, body))
            return {**body, "engine_version": "fixture", "image": "vllm/vllm-openai@sha256:" + "1"*64,
                    "device_id": "gpu-0", "gpu_name": "test GPU", "precision": "bfloat16", "image_bytes": 703,
                    "driver_version": "test", "compute_capability": "8.9", "vram_total_bytes": 12*GIB,
                    "model_bytes": 300, "available_vram_bytes": 10*GIB, "estimated_vram_bytes": 4*GIB,
                    "gpu_memory_utilization_percent": 75,
                    "vram_budget_bytes": 9*GIB, "files": [{"path": "model.safetensors", "source": "fixture",
                                                          "checksum": digest(b"fixture"), "size_bytes": 300}]}
        if path == "/installation-plans/generate":
            plan = super().post(path, body, timeout)
            changes = []
            for role, name in (("runtime", "llama"), ("model", "gguf")):
                artifact = {"source": "https://example.invalid/" + name, "download_bytes": 128, "checksum": digest(name.encode())}
                artifact.update({"extra_artifacts": []} if role == "runtime" else {
                    "size_bytes": 128, "format": "gguf", "generation_defaults": self.sampling})
                changes.append({"kind": "package" if role == "runtime" else "model", role: artifact, "privilege": "user",
                                "name": name, "version": "rev", "download_bytes": 128})
            return plan | {"changes": changes}
        if path == "/jobs":
            self.events.append("lease_start")
        if path.endswith("/cancel"):
            self.events.append("lease_stop")
        return super().post(path, body, timeout)


def cuda_card_fixture(monkeypatch, tmp_path, api, *, credential_host="host_1", fail=False, hold=False, image_cached=True):
    path = tmp_path / "credential.json"
    path.write_text(json.dumps({"server_url": api.base, "host_id": credential_host}))
    path.chmod(0o600)
    card = {"repo": "Qwen/Test", "revision": "a"*40, "engines": [], "url": "https://huggingface.co/Qwen/Test"}
    monkeypatch.setattr(tui.model_card, "read_card", lambda _: card)
    monkeypatch.setattr(tui.model_card, "vllm_source", lambda c: (c["repo"], c["revision"], False))
    def resolve(_, candidates, *, platform):
        assert platform == "nvidia"
        return {"matches": [], "alternatives": candidates, "blocked": [], "notes": []}
    monkeypatch.setattr(tui.model_card, "resolve_candidates", resolve)
    monkeypatch.setattr(tui.tui_vllm.card_vllm, "inspect_trial", lambda *a, **kw: {
        "image_cached": image_cached, "desktop_wsl": not image_cached, "image_storage_known": image_cached,
        "model_download_bytes": 300, "download_bytes": 300 if image_cached else 1003})
    turns = []
    @contextmanager
    def open_trial(plan, *, agent_root, max_tokens, cancel, allow_image_pull, allow_model_download, sampling):
        expected = api.sampling if api.recommendation["candidates"] else tui.sampling_of({})[0]
        assert sampling == expected
        assert allow_image_pull == (not image_cached) and allow_model_download
        assert agent_root == tmp_path and plan["context_length"] == 4096
        assert set(api.jobs) == api.stopped  # Never starts on top of a leased trial.
        api.events.append(("local_start", max_tokens))
        class Session:
            cleanup_preview = api.cleanup_receipt
            def chat(self, messages):
                turns.append([m.copy() for m in messages])
                if hold:
                    assert cancel.wait(5), "local stop was never requested"
                    raise RuntimeError("cancelled")
                if fail:
                    raise RuntimeError("trial failed")
                return {"text": "로컬 응답", "generation_tokens_per_second": 199 if len(messages) == 1 else 12.,
                        "prompt_tokens_per_second": None, "first_content_seconds": 0.125}
        try:
            yield Session()
        finally:
            api.events.append("local_stop")
    monkeypatch.setattr(tui.tui_vllm.card_vllm, "open_trial", open_trial)
    return card, turns


async def choose_card(app, pilot, index=0):
    await pick(app, pilot, "메뉴", key="card")
    await type_in(app, pilot, "Hugging Face 모델 카드", "Qwen/Test")
    await pick(app, pilot, "모델 카드 · 실행 방법", key=str(index))


@pytest.mark.parametrize("fail", [False, True])
def test_vllm_only_route_has_separate_consent_multiturn_and_cleanup(monkeypatch, tmp_path, fail):
    api = CudaCardApi(llama=False)
    _, turns = cuda_card_fixture(monkeypatch, tmp_path, api, fail=fail)
    async def scenario(app, pilot):
        await choose_card(app, pilot)
        await pick(app, pilot, "이 실행 방법", key="run")
        await type_in(app, pilot, "첫 질문", "시작")
        await until(pilot, lambda: prompt(app).startswith("이 PC에서 vLLM"))
        assert not api.events and not api.jobs
        assert "공식 이미지" in shown(app, "#prompt-details Static")
        await pick(app, pilot, "이 PC에서 vLLM", key="yes")
        if not fail:
            await type_in(app, pilot, "다음 질문", "두 번째 질문")
            await until(pilot, lambda: len(turns) == 2 and prompt(app).startswith("다음 질문"))
            assert [m["content"] for m in turns[-1]] == ["시작", "로컬 응답", "두 번째 질문"]
            await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert api.events == [("local_start", tui.CHAT_MAX_TOKENS), "local_stop"]
        assert not api.jobs and not api.consents()
    run(api, scenario, agent_root=tmp_path)


@pytest.mark.parametrize("local_first", [False, True])
def test_vllm_vs_cuda_sequential_measured_choices(monkeypatch, tmp_path, local_first):
    api = CudaCardApi()
    card, turns = cuda_card_fixture(monkeypatch, tmp_path, api)
    async def scenario(app, pilot):
        await choose_card(app, pilot, int(local_first))
        await pick(app, pilot, "이 실행 방법", key="compare")
        await pick(app, pilot, "비교할 상대 엔진", key="0")
        await until(pilot, lambda: prompt(app) == "두 실행 구성을 비교할까요?")
        assert not api.events and not api.consents()
        await pick(app, pilot, "두 실행 구성을", key="yes")
        await until(pilot, lambda: prompt(app) == "어느 설정을 사용할까요?")
        local = [("local_start", tui.TUNE_MAX_TOKENS), "local_stop"]
        lease = ["lease_start", "lease_stop"]
        assert api.events == (local + lease if local_first else lease + local)
        assert [t[-1]["content"] for t in turns] == list(tui.TUNE_PROMPTS["chat"])
        assert [len(t) for t in turns] == [1, 3, 5, 7]
        results = shown(app, "#prompt-details Static")
        assert "12.0 tok/s" in results and "30.0 tok/s" in results and "입력 미보고" in results
        # Either first choice is valid, including the slower trial.
        await pick(app, pilot, "어느 설정", key="0")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        assert ("vLLM" if local_first else "CUDA") in str(app.query_one("#header").content)
    run(api, scenario, agent_root=tmp_path)
    key = json.loads(tui.card_choices.preference_path(tmp_path, "host_1", card).read_text())
    assert (key[0] == "local-vllm") == local_first


def test_local_loser_requires_exact_receipt_and_explicit_cleanup(monkeypatch, tmp_path):
    api = CudaCardApi()
    api.cleanup_receipt = {"path": "trial-private", "size_bytes": 300, "use": "this-run-only"}
    cuda_card_fixture(monkeypatch, tmp_path, api)
    removed = []
    def delete(plan, *, agent_root, preview):
        assert agent_root == tmp_path and preview is api.cleanup_receipt and plan["repo"] == "Qwen/Test"
        removed.append(preview["path"])
    monkeypatch.setattr(tui.tui_vllm.card_vllm, "delete_snapshot", delete)
    async def scenario(app, pilot):
        await choose_card(app, pilot)
        await pick(app, pilot, "이 실행 방법", key="compare")
        await pick(app, pilot, "비교할 상대 엔진", key="0")
        await pick(app, pilot, "두 실행 구성을", key="yes")
        await pick(app, pilot, "어느 설정", key="0")
        await until(pilot, lambda: prompt(app).startswith("선택하지 않은 vLLM 모델"))
        assert not removed
        await pick(app, pilot, "선택하지 않은 vLLM 모델", key="delete")
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        assert removed == ["trial-private"] and api.events[-1] == "local_stop"
    run(api, scenario, agent_root=tmp_path)


def test_escape_during_local_benchmark_reaps_it_without_starting_lease(monkeypatch, tmp_path):
    api = CudaCardApi()
    _, turns = cuda_card_fixture(monkeypatch, tmp_path, api, hold=True, image_cached=False)

    async def scenario(app, pilot):
        await choose_card(app, pilot, index=1)
        await pick(app, pilot, "이 실행 방법", key="compare")
        await pick(app, pilot, "비교할 상대 엔진", key="0")
        await until(pilot, lambda: prompt(app) == "두 실행 구성을 비교할까요?")
        assert "동의 시 Docker Hub" in shown(app, "#prompt-details Static") and not api.events
        assert "Docker Desktop 가상 디스크 여유 공간은 확인 불가" in shown(app, "#prompt-details Static")
        await pick(app, pilot, "두 실행 구성을", key="yes")
        await until(pilot, lambda: bool(turns))
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert api.events == [("local_start", tui.TUNE_MAX_TOKENS), "local_stop"]
        assert not api.consents() and not list(tmp_path.glob("card-choice-*"))
    run(api, scenario, agent_root=tmp_path)


def test_cuda_comparison_requires_one_identified_nvidia_not_the_first_gpu_index():
    report = CudaCardApi().get("/hosts/host_1/capabilities/rep_1")["report"]
    device = report["gpu_inventory"]["devices"][0]
    def dev(vendor, number):
        return device | {"vendor": {"status": "observed", "value": vendor}, "id": f"gpu-{number}"}
    report["gpu_inventory"]["devices"] = [dev("amd", 0), dev("nvidia", 1)]
    assert tui.card_choices.sole_cuda_device(report) == "gpu-1"
    report["gpu_inventory"]["devices"].append(dev("nvidia", 2))
    assert tui.card_choices.sole_cuda_device(report) is None
    assert tui.card_choices.platform_for(report) == "nvidia"
    report["system"]["wsl_version"]["status"] = "unknown"
    assert tui.card_choices.platform_for(report) is None
    report["system"]["execution_context"]["value"] = "native_host"
    assert tui.card_choices.platform_for(report) == "nvidia"
    report["system"]["architecture"]["value"] = "aarch64"
    report["memory"]["pools"][0]["kind"] = "shared_system"
    assert tui.card_choices.platform_for(report) is None


def test_local_revalidation_after_consent_rejects_a_changed_device(monkeypatch, tmp_path):
    class Changed(CudaCardApi):
        def post(self, path, body=None, timeout=None):
            plan = super().post(path, body, timeout)
            if path.endswith("/card-routes/vllm") and len(self.posted(path)) > 1:
                plan["gpu_name"] = "changed hardware"
            return plan
    api = Changed(llama=False)
    cuda_card_fixture(monkeypatch, tmp_path, api)
    async def scenario(app, pilot):
        await choose_card(app, pilot)
        await pick(app, pilot, "이 실행 방법", key="run")
        await type_in(app, pilot, "첫 질문", "시작")
        await pick(app, pilot, "이 PC에서 vLLM", key="yes")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert not api.events and "계획이 바뀌었습니다" in shown(app)
    run(api, scenario, agent_root=tmp_path)


@pytest.mark.parametrize("use_root", [False, True])
def test_remote_or_other_host_has_only_the_admitted_llama_route(monkeypatch, tmp_path, use_root):
    api = CudaCardApi()
    cuda_card_fixture(monkeypatch, tmp_path, api, credential_host="other")
    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="card")
        await type_in(app, pilot, "Hugging Face 모델 카드", "Qwen/Test")
        await until(pilot, lambda: prompt(app).startswith("모델 카드 · 실행 방법"))
        rows = picker_rows(app)
        assert any("CUDA" in row for row in rows) and not any("vLLM" in row for row in rows)
        assert not api.posted("/hosts/host_1/card-routes/vllm") and not api.events
    run(api, scenario, agent_root=tmp_path if use_root else None)



async def to_tuning(app, pilot, purpose="chat"):
    await pick(app, pilot, "메뉴", key="new")
    await pick(app, pilot, "무엇을 할까요?", key="tune")
    await pick(app, pilot, "자동 튜닝 · 측정할 모델 선택 (3개)", 0)
    await pick(app, pilot, "어떤 용도로 쓸 때의 속도를 잴까요?", key=purpose)
    await until(pilot, lambda: prompt(app) == "이 설정들을 측정할까요?")


def shown(app, selector="#transcript Static"):
    """Plain text of widgets whose content may be a Rich table or group."""
    console = Console(width=200, file=io.StringIO(), color_system=None)
    for widget in app.query(selector):
        console.print(widget.content)
    return console.file.getvalue()


def picker_rows(app):
    picker = app.query_one("#choices", tui.OptionList)
    return [str(picker.get_option_at_index(index).prompt) for index in range(picker.option_count)]


def test_the_tuning_theory_reproduces_the_paper_and_inverts_a_measured_speedup():
    # Leviathan et al. 2023 (arXiv 2211.17192), Table 4: Theorem 3.8 predictions for T5 drafts of T5-XXL, EnDe, T=0.
    assert [round(owner_api.expected_speedup(alpha, 7, cost), 1)
            for alpha, cost in ((0.75, 0.02), (0.8, 0.04), (0.82, 0.11))] == [3.2, 3.3, 2.5]
    assert owner_api.draft_yield(1.0, 3) == 4
    # The effective cost reproduces the speedup it was derived from; the best count maximises Theorem 3.8.
    cost = owner_api.effective_cost(0.6, 3, 130 / 105)
    assert owner_api.expected_speedup(0.6, 3, cost) == pytest.approx(130 / 105)
    assert owner_api.best_draft_tokens(0.6, cost) == 2
    assert owner_api.effective_cost(0.9, 3, 10.0) == owner_api.MIN_DRAFT_COST  # faster than the formula allows
    # A step drafts γ tokens and stops at the first rejection: accepted/drafted is (S(α, γ) − 1) / γ, not α.
    assert owner_api.acceptance_probability(0.3, 1) == pytest.approx(0.3)
    alpha = owner_api.acceptance_probability(318 / 740, 4)  # llama.cpp Metal, Qwen3-8B + 0.6B draft, M5 Max
    assert (owner_api.draft_yield(alpha, 4) - 1) / 4 == pytest.approx(318 / 740) and round(alpha, 2) == 0.69
    assert owner_api.acceptance_probability(0.0, 4) == 0.0 and owner_api.acceptance_probability(1.0, 4) == 1.0
    # The same run measured γ=1 too: two points fit a fixed cost per step plus a cost per draft token.
    fixed, per_token = owner_api.step_costs(alpha, (4, 88.04 / 92.45), (1, 89.44 / 92.45))
    assert (round(fixed, 2), round(per_token, 2)) == (0.38, 0.37)
    assert owner_api.expected_speedup(alpha, 4, per_token, fixed) == pytest.approx(88.04 / 92.45)
    # A pair that would need a negative fixed cost is fitted with none: least squares on the cost per token.
    assert owner_api.step_costs(alpha, (4, 0.95), (1, 1.4)) == (0.0, pytest.approx(0.451, abs=1e-3))
    assert owner_api.draft_acceptance("x\nDraft acceptance: 55/80 drafted tokens accepted (68.8%)\n") == (55, 80)
    assert owner_api.draft_acceptance("Draft acceptance: unknown") is None


def tune_result(engine, draft, speed, acceptance=None, tokens=None):
    return {"variant": {"engine": engine, "draft": draft, "mode": "probe" if draft else "default"},
            "speed": speed, "acceptance": acceptance, "tokens": tokens}


@pytest.mark.parametrize("ratio, tokens, speedup, reason, extra", [
    (0.43, 4, 0.98, "measure", 1),  # Qwen3-8B on Mac Metal with a 0.6B draft: one draft token is predicted to win
    (0.2, 4, 0.6, "acceptance_below_cost", None),
    (0.62, 3, 1.8, "small_gain", None),  # four draft tokens promise less than 3% more
])
def test_the_paper_step_measures_another_draft_token_count_only_when_it_promises_a_gain(ratio, tokens, speedup,
                                                                                         reason, extra):
    results = [tune_result("metal", True, 100.0 * speedup, ratio, tokens), tune_result("metal", False, 100.0)]
    step = tui.tune_step(results, "metal")
    assert (step["reason"], step["extra"]) == (reason, extra)
    assert step["alpha"] == pytest.approx(owner_api.acceptance_probability(ratio, tokens))
    assert tui.tune_step(results[1:], "metal") is None
    assert tui.tune_step([results[0] | {"acceptance": None}, results[1]], "metal") is None


def test_tuning_memory_keeps_purposes_apart_and_ignores_older_or_malformed_entries(tmp_path):
    entry = {"draft": False, "draft_tokens": None, "label": "MLX · 초안 없음", "speed": 107.0, "spread": [100.0, 110.0],
             "acceptance": None, "context": 4096, "purpose": "chat", "measured_at": "2026-11-23T00:00:00+00:00",
             "faster": None}
    owner_api.save_tuning(tmp_path, "hw", {"model": {"chat": entry}})
    owner_api.save_tuning(tmp_path, "hw", {"model": {"coding": entry | {"purpose": "coding", "speed": 90.0}}})
    assert {purpose: item["speed"] for purpose, item in owner_api.load_tuning(tmp_path, "hw")["model"].items()} == {
        "chat": 107.0, "coding": 90.0}
    path = tmp_path / owner_api.TUNING_FILE
    stored = json.loads(path.read_text())
    stored["entries"]["model"]["docs"] = entry  # filed under another purpose than it was measured for
    stored["entries"]["model"]["reasoning"] = entry | {"purpose": "reasoning", "draft": True}  # no draft-token count
    stored["entries"]["other"] = {"chat": entry | {"speed": float("nan")}}
    path.write_text(json.dumps(stored))
    assert owner_api.load_tuning(tmp_path, "hw").keys() == {"model"}
    assert owner_api.load_tuning(tmp_path, "hw")["model"].keys() == {"chat", "coding"}
    # Results of the previous format were measured without a purpose: none is guessed for them.
    path.write_text(json.dumps(stored | {"schema_version": "tuning-v1"}))
    assert owner_api.load_tuning(tmp_path, "hw") == {}


def test_tuning_measures_purpose_prompts_in_chat_sessions_and_follows_the_paper_to_a_better_draft_token_count(tmp_path):
    api = TuneApi({("cand_mlx", "probe", None): [130.0, 120.0, 140.0], ("cand_mlx", "default", None): [100.0, 110.0, 105.0],
                   ("cand_mlx", "probe", 2): [129.0, 131.0, 133.0], ("cand_metal", "default", None): [88.0, 90.0, 86.0]},
                  acceptance={("cand_mlx", "probe", None): (50, 100), ("cand_mlx", "probe", 2): (55, 80)},
                  refused=[("cand_metal", "probe")])
    prompts = tui.TUNE_PROMPTS["coding"]

    async def scenario(app, pilot):
        await to_tuning(app, pilot, "coding")
        # Preview plans only: nothing is consented or started before the owner agrees.
        assert not api.consents() and not api.posted("/jobs")
        assert "짝이 맞는 초안 모델이 없어" in app.transcript_text()
        review = shown(app, "#prompt-details Static")
        assert all(text in review for text in ("MLX · 초안 qwen3-0-6b (3토큰)", "MLX · 초안 없음",
                                               "llama.cpp Metal · 초안 없음", "코딩 질문 3개"))
        await pick(app, pilot, "이 설정들을 측정할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "다음")
        jobs = api.posted("/jobs")
        # The paper's step adds one MLX setting with two draft tokens before the next engine is measured.
        assert [api.plans[job["plan_id"]] for job in jobs] == [
            ("cand_mlx", "probe", None), ("cand_mlx", "default", None), ("cand_mlx", "probe", 2),
            ("cand_metal", "default", None)]
        assert all(job["input"] == {"prompt": prompts[0], "max_tokens": tui.TUNE_MAX_TOKENS, "mode": "chat",
                                    "idle_timeout_seconds": 600} for job in jobs)
        for job_id in api.jobs:
            assert api.posted(f"/jobs/{job_id}/chat/messages") == [
                {"content": text, "max_tokens": tui.TUNE_MAX_TOKENS} for text in prompts[1:]]
        # Every session only measures: it is ended before the next setting loads its model.
        assert api.stopped == set(api.jobs) and len(api.consents()) == 4
        transcript = shown(app)
        assert "999" not in transcript  # the warm-up answer is never measured
        assert "코딩 질문 3개 중앙값 · 답변당 128토큰" in transcript
        assert "120.0–140.0" in transcript and "수락률 50%" in transcript and "수락률 69%" in transcript
        assert "추천 기본 설정보다 25% 빠른 설정을 찾았습니다: MLX · 초안 qwen3-0-6b (2토큰)" in transcript
        assert "1·2위 차이가 5% 이내라 우열을 단정하기 어렵습니다." in transcript
        assert "초안 모델을 붙였을 때의 속도 변화 · MLX +24%\n" in transcript
        assert ("MLX: 토큰당 수락 확률 α≈0.69(초안 3토큰 수락률 50%에서 역산) · 초안 비용 c≈0.34(실측에서 역산) → "
                "논문 식으로 예측한 최적 초안 토큰 수 2 · 예측 +29%, 실측 +25%\n") in transcript
        assert ("MLX: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈0.18 + 초안 토큰당 ≈0.28 → 예측 최적 초안 토큰 수 2 · "
                "예측 +25%") in transcript
        await pick(app, pilot, "다음", key="chat")
        await type_in(app, pilot, "첫 질문", "안녕?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        assert api.posted("/installation-plans/generate")[-1] == {
            "host_id": "host_1", "recommendation_id": "rec_1", "candidate_id": "cand_mlx", "speculative": "probe",
            "draft_tokens": 2}
        assert "MLX · 초안 qwen3-0-6b (2토큰)" in str(app.query_one("#header").content)

    run(api, scenario, agent_root=tmp_path)
    hardware = json.loads((tmp_path / owner_api.TUNING_FILE).read_text())["hardware"]
    remembered = owner_api.load_tuning(tmp_path, hardware)
    assert remembered[owner_api.tuning_key(api.recommendation["candidates"][0])] == {"coding": {
        "draft": True, "draft_tokens": 2, "label": "MLX · 초안 qwen3-0-6b (2토큰)", "speed": 131.0,
        "spread": [129.0, 133.0], "acceptance": 0.688, "context": 4096, "purpose": "coding",
        "measured_at": remembered[owner_api.tuning_key(api.recommendation["candidates"][0])]["coding"]["measured_at"],
        "faster": None}}
    # Metal ran without a draft only: nothing was compared there, so nothing is remembered for it.
    assert owner_api.tuning_key(api.recommendation["candidates"][1]) not in remembered


def test_tuning_one_engine_stops_at_escape_and_never_starts_the_next_measurement():
    api = TuneApi({("cand_mlx", "probe", None): [130.0] * 3, ("cand_mlx", "default", None): [107.0] * 3,
                   ("cand_metal", "probe", None): [85.0] * 3, ("cand_metal", "default", None): [88.0] * 3}, hold=True)

    async def scenario(app, pilot):
        await to_tuning(app, pilot)
        await pick(app, pilot, "이 설정들을 측정할까요?", key="single")
        await until(pilot, lambda: prompt(app) == "이 설정들을 측정할까요?"
                    and "llama.cpp" not in shown(app, "#prompt-details Static"))
        await pick(app, pilot, "이 설정들을 측정할까요?", key="yes")
        await until(pilot, lambda: ("GET", "/jobs/job_1", None) in api.calls)
        await pilot.press("escape")
        await until(pilot, lambda: prompt(app) == "메뉴")
        assert api.stopped == {"job_1"} and len(api.posted("/jobs")) == 1
        assert not api.posted("/jobs/job_1/chat/messages")
        assert "측정을 멈췄습니다" in app.transcript_text() and "속도를 잰 설정이 없습니다" in app.transcript_text()

    run(api, scenario)


def test_tuning_rediagnoses_before_an_aging_report_can_strand_a_measurement():
    api = TuneApi({("cand_mlx", "probe", None): [100.0] * 3, ("cand_mlx", "default", None): [120.0] * 3,
                   ("cand_metal", "probe", None): None, ("cand_metal", "default", None): [88.0] * 3},
                  report_age=tui.REPORT_REUSE_SECONDS + 30)

    async def scenario(app, pilot):
        await to_tuning(app, pilot)
        assert api.diagnostics == 0
        await pick(app, pilot, "이 설정들을 측정할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "다음")
        # One refresh covers the run: the new report is young, and every setting was matched again.
        assert api.diagnostics == 1 and len(api.posted("/jobs")) == 4
        transcript = shown(app)
        assert "추천 기본 설정이 이 PC에서도 가장 빠릅니다." in transcript
        # A failed answer fails its setting; without an acceptance rate the paper's step has nothing to work on.
        assert "llama.cpp Metal · 초안 qwen3-0-6b (3토큰) · 답변 실패" in app.transcript_text()
        assert "측정 실패" in transcript and "수락률" not in transcript and "논문 식" not in transcript

    run(api, scenario)


def test_a_tuning_result_is_remembered_per_purpose_and_applied_to_the_next_chat_with_that_model(tmp_path):
    rates = {("cand_mlx", "probe", None): [130.0] * 3, ("cand_mlx", "default", None): [107.0] * 3,
             ("cand_metal", "probe", None): [85.0] * 3, ("cand_metal", "default", None): [88.0] * 3}
    api = TuneApi(rates)

    async def scenario(app, pilot):
        await to_tuning(app, pilot)
        await pick(app, pilot, "이 설정들을 측정할까요?", key="yes")
        await pick(app, pilot, "다음", key="done")
        assert "✓ 설정 기억" in app.transcript_text()
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="chat")
        await pick(app, pilot, "정렬 기준", key="memory")
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        assert ["튜닝" in row for row in picker_rows(app)] == [True, True, False]
        # The slower engine keeps its own best setting and says which setting was faster on this PC.
        await pick(app, pilot, "추천 ·", 1)
        await type_in(app, pilot, "첫 질문", "안녕?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        header = str(app.query_one("#header").content)
        assert "자동 튜닝 기록 적용(대화) · llama.cpp Metal · 초안 없음 · 88.0 tok/s · 문맥 4,096에서 측정" in header
        assert "이 PC에서는 MLX · 초안 qwen3-0-6b (3토큰) 설정이 130.0 tok/s로 더 빨랐습니다" in header
        assert "speculative" not in api.posted("/installation-plans/generate")[-1]
        await pick(app, pilot, "이 계획대로 진행할까요?", key="other")
        await pick(app, pilot, "추천 ·", 0)
        await type_in(app, pilot, "첫 질문", "안녕?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?"
                    and api.posted("/installation-plans/generate")[-1].get("speculative") == "probe")
        assert api.posted("/installation-plans/generate")[-1]["draft_tokens"] == 3
        assert "자동 튜닝 기록 적용(대화) · MLX · 초안 qwen3-0-6b (3토큰) · 130.0 tok/s" in str(
            app.query_one("#header").content)

    run(api, scenario, agent_root=tmp_path)
    stored = tmp_path / owner_api.TUNING_FILE
    assert oct(stored.stat().st_mode & 0o777) == "0o600"
    hardware = json.loads(stored.read_text())["hardware"]
    assert [list(purposes) for purposes in owner_api.load_tuning(tmp_path, hardware).values()] == [["chat"], ["chat"]]
    # Results measured on other parts are not reused.
    assert owner_api.load_tuning(tmp_path, hardware + "|RTX 5090") == {}
    other = TuneApi(rates)

    async def coding(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="coding")
        await pick(app, pilot, "정렬 기준", key="memory")
        await until(pilot, lambda: prompt(app).startswith("추천 ·"))
        # Chat-question results say nothing about coding questions: those chats keep the recommended settings.
        assert not any("튜닝" in row for row in picker_rows(app))
        await pick(app, pilot, "추천 ·", 0)
        await type_in(app, pilot, "첫 질문", "안녕?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        assert "자동 튜닝" not in str(app.query_one("#header").content)
        assert other.posted("/installation-plans/generate")[-1] == {
            "host_id": "host_1", "recommendation_id": "rec_1", "candidate_id": "cand_mlx"}

    run(other, coding, agent_root=tmp_path)


def test_a_remembered_draft_that_no_longer_pairs_falls_back_to_the_recommended_default(tmp_path):
    api = TuneApi({}, refused=[("cand_metal", "probe"), ("cand_mlx", "probe")])
    choice = api.recommendation["candidates"][0]
    owner_api.save_tuning(tmp_path, "Apple M5 Max|137438953472", {owner_api.tuning_key(choice): {"chat": {
        "draft": True, "draft_tokens": 2, "label": "MLX · 초안 qwen3-0-6b (2토큰)", "speed": 130.0,
        "spread": [128.0, 131.0], "acceptance": 0.61, "context": 4096, "purpose": "chat",
        "measured_at": "2026-11-23T00:00:00+00:00", "faster": None}}})

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="chat")
        await pick(app, pilot, "정렬 기준", key="memory")
        await pick(app, pilot, "추천 ·", 0)
        await type_in(app, pilot, "첫 질문", "안녕?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        assert "기억한 초안 설정을 지금은 쓸 수 없어 추천 기본 설정으로 진행합니다" in app.transcript_text()
        assert "자동 튜닝" not in str(app.query_one("#header").content)
        assert [(body.get("speculative"), body.get("draft_tokens"))
                for body in api.posted("/installation-plans/generate")] == [("probe", 2), (None, None)]

    run(api, scenario, agent_root=tmp_path)


def test_progress_lines_become_what_the_owner_reads_while_a_job_runs(monkeypatch):
    mib = 1024 ** 2
    assert owner_api.progress_text(f"Progress: phase=download stage=model done_bytes={2113 * mib} total_bytes={4410 * mib}") \
        == "모델 받는 중 · 2,113 / 4,410 MiB (48%)"
    assert owner_api.progress_text(f"Progress: phase=verify stage=draft done_bytes={300 * mib}") \
        == "초안 모델 받아 둔 파일 확인 중 · 300 MiB"
    # A cached file set is named by its size; a share appears only once the first percent is hashed.
    assert owner_api.progress_text(f"Progress: phase=verify stage=model done_bytes=707 total_bytes={619 * mib}") \
        == "모델 받아 둔 파일 확인 중 · 619 MiB"
    assert owner_api.progress_text(f"Progress: phase=verify stage=model done_bytes={310 * mib} total_bytes={620 * mib}") \
        == "모델 받아 둔 파일 확인 중 · 620 MiB (50%)"
    assert owner_api.progress_text("Progress: phase=train iterations=240") == "학습 중 · 240 스텝 · 학습 전후 평가 포함"
    assert owner_api.progress_text("Progress: phase=load stage=dataset") == "런타임을 설치하고 학습 데이터를 받는 중"
    assert owner_api.progress_text("Progress: phase=upload stage=adapter") == "어댑터를 서버에 올리는 중"
    # Lines of another kind, phases a newer agent may add and malformed counts are not shown.
    for other in ("Performance: backend=mlx", "Progress: phase=compile", "Progress: phase=download done_bytes=many"):
        assert owner_api.progress_text(other) is None

    class Api(FakeApi):
        def get(self, path):
            if path.startswith("/jobs/job_1/logs") and "after_sequence=0" in path and self.job_polls == 1:
                self.calls.append(("GET", path, None))
                return [{"sequence": 1, "level": "info", "message":
                         f"Progress: phase=download stage=model done_bytes={512 * mib} total_bytes={1024 * mib}"}]
            return super().get(path)

    details = []
    original = tui.Spinner.set_detail
    monkeypatch.setattr(tui.Spinner, "set_detail", lambda self, detail: (details.append(detail), original(self, detail))[1])

    async def scenario(app, pilot):
        await to_consent(app, pilot)
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "메뉴")

    run(Api(), scenario)
    assert "모델 받는 중 · 512 / 1,024 MiB (50%)" in details


class UploadApi(FakeApi):
    def post(self, path, body=None, timeout=None):
        if path != "/datasets/upload":
            return super().post(path, body, timeout)
        self.calls.append(("POST", path, body))
        if '"messages"' not in body["content"]:
            raise owner_api.OwnerApiError("POST /datasets/upload: HTTP 422 Line 1 is not a chat row")
        record = self.datasets[0] | {"dataset_id": "own-my-notes-cccccccc", "revision": "c" * 40,
                                     "license": "LicenseRef-owner-provided",
                                     "source": "https://compass.invalid/owner-upload/own-my-notes-cccccccc"}
        self.datasets.append(record)
        return {"dataset": record, "rows": {"train": 18, "valid": 2, "test": 2}, "eval_items": 2}


@pytest.mark.parametrize(("basis", "label"), [("fitted", "추정 학습 설정"), ("measured", "실측 학습 설정")])
def test_training_picker_and_plan_distinguish_estimated_from_measured(basis, label):
    api = FakeApi("lora")
    item = candidate("lora")
    if basis == "fitted":
        item.update(confidence="low", evidence={"memory": "estimated", "memory_basis": basis, "speed": None, "quality": None})
    api.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [item]}

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="lora")
        await pick(app, pilot, "학습 데이터셋 선택", 0)
        await until(pilot, lambda: prompt(app).startswith("LoRA 학습 설정 · 1개"))
        await pilot.press("down")
        await until(pilot, lambda: label in str(app.query_one("#candidate-detail").content))
        assert label in str(app.query_one("#choices", tui.OptionList).get_option_at_index(0).prompt)
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app).startswith("이 계획대로 진행할까요?"))
        header = str(app.query_one("#header").content)
        assert (tui.FITTED_NOTE in header) == (basis == "fitted")
        assert not api.posted("/jobs")

    run(api, scenario)


def test_training_on_an_uploaded_file_registers_it_and_says_the_recipe_was_measured_elsewhere(tmp_path):
    api = UploadApi("lora")
    good, bad = tmp_path / "my notes.jsonl", tmp_path / "plain.txt"
    good.write_text('{"messages":[{"role":"user","content":"q"},{"role":"assistant","content":"a"}]}\n' * 20)
    bad.write_text("그냥 글\n")
    borrowed = candidate("lora") | {"evidence": {"memory": "estimated", "memory_basis": "borrowed"}}
    borrowed["configuration"]["training"]["dataset_revision"] = "c" * 40

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="lora")
        await pick(app, pilot, "학습 데이터셋 선택", key="upload")
        await type_in(app, pilot, "학습할 JSONL 파일 경로", str(bad))
        # A refused file starts nothing and returns to the list.
        await until(pilot, lambda: "Line 1 is not a chat row" in app.transcript_text())
        assert not api.posted("/recommendations")
        await pick(app, pilot, "학습 데이터셋 선택", key="upload")
        api.recommendation = {"recommendation_id": "rec_1", "status": "ready", "candidates": [borrowed],
                              "missing_fields": [], "exclusions": []}
        # Dropping a file on the terminal types an escaped path.
        await type_in(app, pilot, "학습할 JSONL 파일 경로", str(good).replace(" ", "\\ "))
        await until(pilot, lambda: prompt(app).startswith("LoRA 학습 설정 · 1개 · own-my-notes-cccccccc"))
        assert "own-my-notes-cccccccc · 학습 18줄 · 검증 2줄 · 전후 비교 질문 2개" in app.transcript_text()
        await pilot.press("down")
        await until(pilot, lambda: "이 파일로는 아직 잰 적 없음" in str(app.query_one("#candidate-detail").content))
        await pilot.press("enter")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "다음")

    run(api, scenario)
    assert [body["name"] for body in api.posted("/datasets/upload")] == ["plain", "my-notes"]
    [job] = api.posted("/jobs")
    assert job["dataset"] == {key: value for key, value in api.datasets[-1].items() if key != "active"}
    assert job["dataset"]["dataset_id"] == "own-my-notes-cccccccc" and job["input"] is None


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_a_trained_adapter_can_be_chatted_with_only_on_the_model_snapshot_it_was_trained_on(workload):
    artifacts = [{"kind": "adapter", "artifact_id": "art_w", "file_name": "adapters.safetensors", "stored": True,
                  "size_bytes": len(WEIGHTS), "checksum": digest(WEIGHTS)},
                 {"kind": "adapter", "artifact_id": "art_c", "file_name": "adapter_config.json", "stored": True,
                  "size_bytes": len(CONFIG), "checksum": digest(CONFIG)}]
    api = FakeApi(workload, artifacts)

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload=workload)
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await pick(app, pilot, "다음", key="adapter")
        if workload == "qlora":
            # The fixture's only chat candidate is the 8bit snapshot; a 4bit-trained adapter is never put on it.
            await until(pilot, lambda: "다른 모델에는 붙이지 않습니다" in app.transcript_text())
            await until(pilot, lambda: prompt(app) == "메뉴")
            return
        await type_in(app, pilot, "어댑터와 대화 · 첫 메시지", "기본 포트는?")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        assert "학습한 어댑터 적용 · LORA · compass-ko-sample-v1 · job_1" in str(app.query_one("#header").content)
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "메시지" and not app.query_one("#answer").disabled)
        await pilot.press("escape")
        await pick(app, pilot, "다음", key="done")

    run(api, scenario)
    chats = [body for body in api.posted("/jobs") if body["input"]]
    if workload == "qlora":
        assert not chats
        return
    [chat] = chats
    assert chat["input"] == {"prompt": "기본 포트는?", "max_tokens": 1024, "mode": "chat", "idle_timeout_seconds": 600,
                             "adapter_job_id": "job_1"}
    assert chat["configuration"]["workload"] == "inference" and chat["dataset"] is None


def test_a_file_is_attached_into_the_message_within_its_remaining_room(tmp_path):
    notes = tmp_path / "회의 메모.md"
    notes.write_text("가" * 5000, encoding="utf-8")
    block, note = tui.attachment(notes, 4096)
    assert block.startswith("[첨부 파일: 회의 메모.md]\n가") and len(block) == 4096
    assert "5,000자 중 앞" in note and "나머지는 모델이 보지 못합니다" in note
    (tmp_path / "bin.dat").write_bytes(b"\xff\xfe\x00")
    assert tui.attachment(tmp_path / "bin.dat", 4096) == (None, "bin.dat: UTF-8 텍스트 파일만 첨부할 수 있습니다")
    assert tui.attachment(tmp_path / "missing.txt", 4096)[0] is None
    assert tui.local_path(f"'{notes}'") == notes and tui.local_path(str(notes).replace(" ", "\\ ")) == notes
    short = tmp_path / "short.txt"
    short.write_text("요약할 문장입니다.\n", encoding="utf-8")
    api = FakeApi("chat")

    async def scenario(app, pilot):
        await pick(app, pilot, "메뉴", key="new")
        await pick(app, pilot, "무엇을 할까요?", key="chat")
        await pick(app, pilot, "용도", key="docs")
        await pick(app, pilot, "정렬 기준", key="memory")
        await pick(app, pilot, "추천 ·", 0)
        await until(pilot, lambda: prompt(app).startswith("첫 질문"))
        editor = app.query_one("#answer", tui.MessageEditor)
        editor.load_text("아래 파일을 요약해 줘.\n")
        editor.move_cursor(editor.document.end)
        await pilot.press("f5")
        await until(pilot, lambda: isinstance(app.screen, tui.FileScreen))
        # Esc closes only the file prompt; the message being written stays.
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, tui.FileScreen))
        assert prompt(app).startswith("첫 질문") and editor.text == "아래 파일을 요약해 줘.\n"
        await pilot.press("f5")
        await until(pilot, lambda: isinstance(app.screen, tui.FileScreen))
        app.screen.query_one("#file-path", Input).value = str(short)
        await pilot.press("enter")
        await until(pilot, lambda: "[첨부 파일: short.txt]" in editor.text)
        assert editor.text == "아래 파일을 요약해 줘.\n[첨부 파일: short.txt]\n요약할 문장입니다.\n"
        assert "short.txt 첨부 · 10자" in str(app.query_one("#hints").content)
        await pilot.press("enter")
        await until(pilot, lambda: prompt(app) == "이 계획대로 진행할까요?")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: api.created_body is not None)

    run(api, scenario)
    assert api.created_body["input"]["prompt"] == "아래 파일을 요약해 줘.\n[첨부 파일: short.txt]\n요약할 문장입니다.\n"


def test_results_on_validation_prompts_are_shown_without_keyword_scores():
    class Api(FakeApi):
        def get(self, path):
            value = super().get(path)
            if path == "/jobs/job_1/result":
                metrics = value["training_metrics"]
                metrics["evaluation_scope"] = "validation_prompt_responses"
                metrics["keyword_hits_before"] = metrics["keyword_hits_after"] = 0
                for row in metrics["eval_results"]:
                    row["expected_keywords"] = []
            return value

    async def scenario(app, pilot):
        await to_consent(app, pilot, workload="lora")
        await pick(app, pilot, "이 계획대로 진행할까요?", key="yes")
        await until(pilot, lambda: prompt(app) == "다음")
        result = shown(app)
        assert "키워드 적중" not in result and "학습에 쓰지 않은 검증 질문 2개의 응답을 전후로 비교" in result
        await pick(app, pilot, "다음", key="compare")
        await until(pilot, lambda: isinstance(app.screen, tui.TrainingComparisonScreen))
        assert "자동 채점 없음" in str(app.screen.query_one("#training-keywords").content)
        assert "키워드" not in str(app.screen.query_one("#training-review-summary").content)

    run(Api("lora"), scenario)
