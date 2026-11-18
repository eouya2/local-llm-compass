"""Local LLM Compass terminal UI.

Menus and setup inputs stay above the scrollable activity. Only the chat composer is below the
messages. The local server runs approved installation plans after the user explicitly consents.
"""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys
import time

from rich.cells import cell_len
from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.screen import ModalScreen
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from .cache_manager import delete_cache, inspect_cache
from .guidebook import load_guidebook
from .planning_validation import PlanError

from .owner_api import (DEFAULT_DATASET, EVIDENCE_KO, REASON_KO, STATUS_KO, TERMINAL_JOB, TRAINING, OwnerApi,
                        OwnerApiError, active_dataset, agent_identity, download_adapters, gib, job_request,
                        output_preview, performance, plan_rows, report_rows, total_download, training_rows,
                        candidate_details, model_name, recommendation_rows, same_choice, same_model)

# Catppuccin Mocha accents (the app theme), used inside transcript lines.
GREEN, RED, BLUE, MAUVE, YELLOW, PEACH, DIM, TEXT = (
    "#a6e3a1", "#f38ba8", "#89b4fa", "#cba6f7", "#f9e2af", "#fab387", "#9399b2", "#cdd6f4")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BACK = object()
WORKLOADS = (("chat", "사용", "용도에 맞는 모델로 여러 번 요청"),
             ("inference", "구동 확인", "가벼운 설정으로 기본 예제 한 번 실행"),
             ("lora", "LoRA 학습", f"{DEFAULT_DATASET} · 예제 어댑터 학습"),
             ("qlora", "QLoRA 학습", "4bit 모델로 예제 어댑터 학습"))
TRAINING_LABELS = (("lora", "LoRA"), ("qlora", "QLoRA"))
PURPOSES = (("chat", "대화", "한국어·영어 등 일반적인 질문과 대화"),
            ("docs", "문서 작업", "요약·작성·정리"), ("coding", "코딩", "코드 작성·설명"),
            ("reasoning", "추론·수학", "수학·논리 문제"))
PRIORITIES = (("quality", "품질", "같은 평가군 내 순위 · 비교 불가 후보는 규모/양자화 참고 순서"), ("speed", "속도", "가장 빠른 조합부터"),
              ("memory", "메모리 절약", "가장 가벼운 모델부터 · 처음 써 볼 때 추천"))
DEFAULT_PROMPT = "GPU가 언어 모델 실행을 빠르게 하는 이유를 두 문장으로 설명해 줘."
MAX_TOKENS = 256
CHECK_PROMPT = "2 더하기 2의 답만 한 줄로 써 줘."
CHECK_MAX_TOKENS = 64
POLL = 1.5
HINT_LIST = "↑↓ 이동 · Enter 선택 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_INPUT = "Enter 확인 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_REVIEW = "↑↓ 이동 · Enter 선택 · Tab 상세 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_BUSY = "F1 가이드북 · Ctrl+Q 종료"
HINT_CHAT = "Enter 보내기 · Esc 대화 끝내기 · F1 가이드북 · Ctrl+Q 앱만 닫기"
KIND_KO = {"package": "런타임", "runtime": "런타임", "model": "모델", "unknown": "기존 항목"}


def pad(value, width):
    """Left-align to terminal cells (Hangul takes two)."""
    value = str(value)
    return value + " " * max(width - cell_len(value), 0)


def rpad(value, width):
    """Right-align to terminal cells."""
    value = str(value)
    return " " * max(width - cell_len(value), 0) + value


def line(mark, color, label, detail=""):
    text = Text()
    text.append(f"{mark} ", style=f"bold {color}")
    text.append(pad(label, max(8, cell_len(label) + 2)), style=f"bold {TEXT}")
    if detail:
        text.append(detail, style=DIM)
    return text


def table(rows, key_style=DIM):
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style=key_style, no_wrap=True)
    grid.add_column(style=TEXT)
    for key, value in rows:
        grid.add_row(str(key), Text(str(value)))
    return grid


def fit(value, width):
    """Cut to ``width`` terminal cells with an ellipsis, then pad."""
    value = str(value)
    if cell_len(value) > width:
        while cell_len(value) > width - 1:
            value = value[:-1]
        value += "…"
    return pad(value, width)


def cache_size(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:,.0f} B" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024


def option(label, detail="", width=18):
    text = Text(pad(label, max(width, cell_len(label) + 2)), style=f"bold {TEXT}", no_wrap=True, overflow="ellipsis")
    if detail:
        text.append(detail, style=DIM)
    return text


def training_status(training=None):
    text = Text("학습 지원  ", style=DIM, no_wrap=True, overflow="ellipsis")
    for index, (kind, label) in enumerate(TRAINING_LABELS):
        if index:
            text.append("   ·   ", style=DIM)
        text.append(f"{label} ", style=f"bold {TEXT}")
        if training is None:
            text.append("미확인", style=DIM)
        elif training[kind]["available"]:
            text.append("가능", style=f"bold {GREEN}")
        else:
            text.append("선택 불가", style=YELLOW)
    text.append("   │   " + ("진단 후 확인" if training is None else "최근 진단 기준"), style=DIM)
    return text


# Matches candidate_option's columns: numbers are right-aligned, so are their names.
CANDIDATE_HEADER = (pad("모델", 27) + pad("런타임", 7) + pad("양자화", 9) + rpad("문맥", 7) + "  " + rpad("예상 메모리", 9) + "  "
                    + "근거")


def candidate_option(candidate):
    configuration, runtime, evidence = candidate["configuration"], candidate["runtime"], candidate.get("evidence") or {}
    memory = EVIDENCE_KO.get(evidence.get("memory"), evidence.get("memory") or "-")
    speed = EVIDENCE_KO.get(evidence.get("speed"), evidence.get("speed") or "-")
    name = model_name(candidate).rsplit("/", 1)[-1]
    if cell_len(name) > 26:
        name = fit(name, 16).rstrip(" …") + "…" + name[-9:]
    return Text.assemble((fit(name, 26) + " ", f"bold {TEXT}"), (pad(runtime["backend"], 7), BLUE),
                         (fit(configuration["quantization"], 8) + f" {configuration['context_length']:>7,}  ", DIM),
                         (f"{gib(candidate['estimated_memory_bytes']):>9}  ", YELLOW),
                         (f"{memory}/{speed}", GREEN if evidence.get("memory") == "measured" else DIM),
                         (" +초안" if candidate.get("speculative") else "", MAUVE),
                         (" HF" if candidate.get("source") == "live" else "", BLUE))


class Spinner(Static):
    """A transcript line that animates until finish() turns it into ✓ or ✗."""

    def __init__(self, label, detail):
        super().__init__()
        self.label, self.detail, self.started, self.frame = label, detail, time.monotonic(), 0
        self.timer = self.final = None

    def on_mount(self):
        if self.final is None:
            self.timer = self.set_interval(0.1, self.tick)
            self.tick()

    def tick(self):
        if self.final is not None:
            return
        self.frame += 1
        elapsed = int(time.monotonic() - self.started)
        self.update(line(SPINNER[self.frame % len(SPINNER)], MAUVE, self.label, f"{self.detail} · {elapsed // 60}:{elapsed % 60:02d}"))

    def set_detail(self, detail):
        self.detail = detail

    def finish(self, ok, detail):
        """May run before the widget is mounted (fast answers); then on_mount starts no timer."""
        if self.timer is not None:
            self.timer.stop()
        self.final = line("✓" if ok else "✗", GREEN if ok else RED, self.label, detail)
        self.update(self.final)


class Transcript(VerticalScroll):
    """Finished steps. Never focused: a click on it (e.g. to raise the window) must not take the keys from the prompt."""

    can_focus = False



class GuidebookScreen(ModalScreen):
    """An independent reader; opening it never interrupts the current model or input."""

    CSS = """
    GuidebookScreen { align: center middle; }
    #book { width: 95%; height: 90%; border: round $accent; background: $surface; padding: 1 2; }
    #book-title { height: 2; text-style: bold; color: $accent; }
    #book-columns { height: 1fr; }
    #book-chapters { width: 30; height: 1fr; max-height: 100%; }
    #book-body { width: 1fr; padding: 0 2; }
    #book-hints { height: 2; color: $text-muted; }
    """
    BINDINGS = [Binding("escape", "dismiss", "닫기")]

    def __init__(self, book):
        super().__init__()
        self.book = book

    def compose(self):
        chapters = self.book["chapters"]
        with Vertical(id="book"):
            yield Static(self.book["title"], id="book-title")
            with Horizontal(id="book-columns"):
                yield OptionList(*(Option(item["title"], id=item["chapter_id"]) for item in chapters), id="book-chapters")
                with VerticalScroll(id="book-body"):
                    yield Markdown(chapters[0]["markdown"], id="book-content", open_links=False)
            yield Static("↑↓ 장 선택 · Tab 본문으로 · PgUp/PgDn 스크롤 · Esc 닫기\n대화·입력은 그대로 유지됩니다. 가이드를 읽어도 설치나 작업은 시작하지 않습니다.", id="book-hints")

    def on_mount(self):
        self.query_one("#book-chapters", OptionList).highlighted = 0
        self.query_one("#book-chapters", OptionList).focus()

    async def on_option_list_option_highlighted(self, event):
        event.stop()
        chapter = next(item for item in self.book["chapters"] if item["chapter_id"] == event.option.id)
        await self.query_one("#book-content", Markdown).update(chapter["markdown"])
        self.query_one("#book-body", VerticalScroll).scroll_home(animate=False)

    def on_option_list_option_selected(self, event):
        event.stop()

    def action_dismiss(self):
        self.dismiss()

class CompassApp(App):
    TITLE = "Local LLM Compass"
    ENABLE_COMMAND_PALETTE = False  # Transcript colours are Catppuccin Mocha; other themes would clash.
    CSS = """
    Screen { background: $background; }
    #top { height: 1; padding: 0 2; background: $panel; }
    #brand { width: auto; padding: 0 2 0 0; color: $accent; text-style: bold; }
    #host { width: 1fr; content-align: right middle; color: $text-muted; }
    #training-status { height: 1; padding: 0 2; background: $surface; }
    #body { height: 1fr; }
    #activity { height: 1fr; padding: 1 2 0 2; display: none; }
    #activity-title { height: 1; padding: 0 1; background: $panel; color: $text-muted; text-style: bold; }
    #transcript { height: 1fr; padding: 0 1; scrollbar-size-vertical: 1; }
    #chat { height: 1fr; padding: 1 2 0 2; display: none; }
    #chat-title { height: 1; padding: 0 1; background: $panel; color: $accent; text-style: bold;
                  text-wrap: nowrap; text-overflow: ellipsis; }
    #chat-state { height: 1; padding: 0 1; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    #chat-messages { height: 1fr; padding: 1 0 0 0; scrollbar-size-vertical: 1; }
    .chat-turn { height: auto; margin-bottom: 1; }
    .chat-turn.mine { align-horizontal: right; }
    .chat-bubble { width: auto; min-width: 16; max-width: 86%; height: auto; padding: 0 1;
                   background: $surface; border-left: tall $accent 60%; }
    .chat-turn.mine .chat-bubble { background: $accent 18%; border-left: none; border-right: tall $accent; }
    .chat-turn.failed .chat-bubble { border-left: tall $error; }
    #transcript > .gap { margin-bottom: 1; }
    #transcript > .block { margin: 1 0; }
    #prompt { height: auto; padding: 1 2 0 2; display: none; }
    #prompt.composer { dock: bottom; padding: 0 2; }
    #question { color: $accent; text-style: bold; padding: 0 1; }
    #header { padding: 0 2; }
    #prompt-details { height: auto; max-height: 26vh; padding: 0 1; background: $panel;
                      border-left: tall $accent 35%; scrollbar-size-vertical: 1; }
    #prompt-details:focus { border-left: tall $accent; }
    OptionList { border: round $accent 50%; padding: 0 1; max-height: 46vh; background: $surface;
                 text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList.candidates { max-height: 34vh; }
    OptionList:focus { border: round $accent; }
    OptionList > .option-list--option-highlighted { background: $accent 22%; text-style: none; }
    OptionList:focus > .option-list--option-highlighted { background: $accent 30%; text-style: none; }
    Input { border: round $accent 50%; background: $surface; }
    Input:focus { border: round $accent; }
    #hints { height: 1; padding: 0 2; background: $panel; color: $text-muted;
             text-wrap: nowrap; text-overflow: ellipsis; }
    """
    BINDINGS = [Binding("escape", "back", "뒤로", priority=True),
                Binding("f1", "guidebook", "가이드북", priority=True),
                Binding("ctrl+q", "quit", "종료", priority=True)]

    def __init__(self, api, host_id, agent_root=None):
        super().__init__()
        self.api, self.host_id = api, host_id
        self.training_report_id = None
        self.waiting = None
        self.selection_candidates = None
        self.cache_root = Path(agent_root).resolve() / "jobs" / "cache" if agent_root is not None else None

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static("◆ Local LLM Compass", id="brand")
            yield Static("", id="host")
        yield Static(training_status(), id="training-status")
        with Vertical(id="body"):
            yield Vertical(id="prompt")
            with Vertical(id="activity"):
                yield Static("진행 내역", id="activity-title")
                yield Transcript(id="transcript")
            with Vertical(id="chat"):
                yield Static("", id="chat-title")
                yield Static("", id="chat-state")
                yield Transcript(id="chat-messages")
        yield Static(HINT_LIST, id="hints")

    def on_mount(self):
        self.theme = "catppuccin-mocha"
        self.set_interval(5, self.refresh_host)
        self.refresh_host()
        self.refresh_training_status()
        self.run_worker(self.main(), exclusive=True, name="flow")

    # ---- transcript ----------------------------------------------------------------------------------
    def _append_activity(self, widget):
        self.query_one("#activity").display = True
        transcript = self.query_one("#transcript")
        transcript.mount(widget)
        self.call_after_refresh(transcript.scroll_end, animate=False)
        return widget

    def add(self, renderable, spacing=""):
        """spacing: '' for one-line steps, 'gap' for a blank line after, 'block' for blank lines around."""
        return self._append_activity(Static(renderable, classes=spacing))

    def running(self, label, detail):
        return self._append_activity(Spinner(label, detail))

    def transcript_text(self):
        return "\n".join(str(widget.content) for widget in self.query("#transcript Static, #chat-messages Static"))

    def refresh_host(self):
        self.run_worker(self._host_status, thread=True, group="host", exclusive=True)

    def _host_status(self):
        try:
            host = self.api.get(f"/hosts/{self.host_id}")
            connection = host["connection"]
            online = connection == "online"
            label = {"online": "● 실행기 연결됨", "offline": "○ 실행기 오프라인",
                     "never_connected": "○ 실행기 미연결"}[connection]
            status = Text.assemble((host["name"] + "  ", TEXT), (label, GREEN if online else RED), (f"  {self.api.base}", DIM))
        except OwnerApiError:
            status = Text.assemble(("○ 서버 연결 안 됨", RED), (f"  {self.api.base}", DIM))
        status.no_wrap, status.overflow = True, "ellipsis"
        self.call_from_thread(self.query_one("#host", Static).update, status)

    def set_training_status(self, availability):
        self.training_report_id = availability["report_id"] if availability else None
        self.query_one("#training-status", Static).update(training_status(availability["training"] if availability else None))

    def get_availability(self, report_id):
        return self.api.get(f"/hosts/{self.host_id}/workload-availability?report_id={report_id}")

    def refresh_training_status(self, report_id=None):
        async def read_status():
            try:
                latest = report_id or await self.latest_report_id()
                availability = await self.call(self.get_availability, latest) if latest else None
            except OwnerApiError:
                availability = None
            self.set_training_status(availability)

        self.run_worker(read_status(), group="training", exclusive=True)

    # ---- prompts -------------------------------------------------------------------------------------
    async def _wait(self, title, widget, hints, header=None, *, review=None):
        prompt = self.query_one("#prompt")
        footer = self.query_one("#hints", Static)
        self.waiting = asyncio.get_running_loop().create_future()
        children = [Static(title, id="question")]
        if header:
            children.append(Static(Text(header, style=DIM), id="header"))
        if review is not None:
            children.append(VerticalScroll(Static(review), id="prompt-details"))
        children.append(widget)
        if self.selection_candidates:
            detail = Static(Text("↑↓로 모델을 고르면 설정·검증 근거가 여기에 표시됩니다.", style=DIM),
                            id="candidate-detail")
            children.append(VerticalScroll(detail, id="prompt-details"))
        await prompt.mount(*children)
        prompt.display = True
        footer.update(hints)
        if not isinstance(self.screen, GuidebookScreen):
            widget.focus()
        # The prompt took rows from the transcript: keep its newest lines in view.
        self.call_after_refresh(self.query_one("#transcript").scroll_end, animate=False)
        try:
            return await self.waiting
        finally:
            self.waiting = None
            prompt.display = False
            footer.update(HINT_BUSY)
            await prompt.remove_children()

    async def choose(self, title, choices, header=None, candidates=None, *, review=None):
        """choices: [(key, Text|str)]; highlighted candidates expose full metadata before consent."""
        widget = OptionList(id="choices", classes="candidates" if candidates is not None else None)
        widget.add_options(Option(label, id=key) for key, label in choices)
        if candidates is None:
            widget.highlighted = 0
        self.selection_candidates = candidates
        try:
            hints = HINT_REVIEW if candidates is not None or review is not None else HINT_LIST
            return await self._wait(title, widget, hints, header, review=review)
        finally:
            self.selection_candidates = None

    def candidate_detail_text(self, candidate):
        text = Text()
        for label, value in candidate_details(candidate):
            text.append(f"{label}: ", style=BLUE)
            text.append(f"{value}\n", style=TEXT)
        return text

    def on_option_list_option_highlighted(self, event):
        choices = self.query("#choices")
        if choices and choices.first() is event.option_list and self.selection_candidates:
            detail = self.query("#candidate-detail")
            if detail and event.option.id in self.selection_candidates:
                detail.first().update(self.candidate_detail_text(self.selection_candidates[event.option.id]))
                self.call_after_refresh(self.query_one("#prompt-details").scroll_home, animate=False)

    async def ask(self, title, value="", placeholder="", hints=HINT_INPUT, *, header=None):
        widget = Input(value, placeholder=placeholder, id="answer")
        return await self._wait(title, widget, hints, header)

    def answer(self, value):
        if self.waiting is not None and not self.waiting.done():
            self.waiting.set_result(value)

    def on_option_list_option_selected(self, event):
        choices = self.query("#choices")
        if choices and choices.first() is event.option_list:
            self.answer(event.option.id)

    def on_input_submitted(self, event):
        answer = self.query("#answer")
        if answer and answer.first() is event.input:
            self.answer(event.value.strip())

    def action_back(self):
        if isinstance(self.screen, GuidebookScreen):
            self.screen.dismiss()
        else:
            self.answer(BACK)

    def action_guidebook(self):
        if isinstance(self.screen, GuidebookScreen):
            self.screen.dismiss()
            return
        try:
            book = load_guidebook()
        except (OSError, ValueError) as error:
            self.add(line("✗", RED, "가이드북", str(error)))
            return
        self.push_screen(GuidebookScreen(book), self._guide_closed)

    def _guide_closed(self, _result=None):
        prompt = self.query("#choices, #answer")
        if prompt:
            prompt.first().focus()

    def on_key(self, event):
        """Recover the prompt after clicking outside, without stealing focus from scrollable details."""
        if isinstance(self.screen, GuidebookScreen) or self.focused is not None:
            return
        prompt = self.query("#choices, #answer")
        if not prompt:
            return
        widget = prompt.first()
        if widget.disabled:
            return
        widget.focus()
        if isinstance(widget, OptionList):
            action = {"up": widget.action_cursor_up, "down": widget.action_cursor_down, "enter": widget.action_select}.get(event.key)
            if action is not None:
                event.stop()
                action()
        elif event.key == "enter":
            event.stop()
            self.answer(widget.value.strip())
        elif event.is_printable:
            event.stop()
            widget.insert_text_at_cursor(event.character)

    async def call(self, function, *args):
        return await asyncio.to_thread(function, *args)

    # ---- flow ----------------------------------------------------------------------------------------
    async def main(self):
        while True:
            choices = [
                ("new", option("모델 사용 시작", "용도에 맞는 사용 · 짧은 구동 확인 · 지원 학습")),
                ("history", option("내 모델·이력", "같은 모델 다시 사용 · 진행 중 대화 이어가기 · 결과·어댑터")),
                ("guidebook", option("한국어 가이드북", "모델 선택 없이 읽기 · 대화 중에도 F1")),
                ("cache", option("캐시 관리", "모델·런타임 다운로드 파일 용량 확인·선택 삭제")),
                ("diagnose", option("하드웨어 재진단", "장비나 가용 메모리가 달라졌을 때 진단 갱신")),
                ("quit", option("종료"))]
            choice = await self.choose("메뉴", choices, "모델은 목록에서 직접 선택합니다. 설치와 실행은 동의 후에만 시작합니다.")
            if choice == "quit":
                self.exit()
                return
            if choice is BACK:
                continue
            try:
                if choice == "history":
                    await self.history()
                elif choice == "guidebook":
                    await self.push_screen_wait(GuidebookScreen(load_guidebook()))
                elif choice == "cache":
                    await self.manage_cache()
                elif choice == "diagnose":
                    if await self.diagnose() is not None:
                        await self.workload_availability()
                elif choice == "new":
                    await self.new_job()
            except (OwnerApiError, PlanError, OSError) as error:
                for spinner in self.query(Spinner):
                    if spinner.final is None:
                        spinner.finish(False, "상태 확인 중단 · 실제 작업 상태는 작업 이력에서 확인하세요")
                self.add(line("✗", RED, "오류", str(error)))

    async def diagnose(self):
        self.workers.cancel_group(self, "training")
        self.set_training_status(None)
        spinner = self.running("진단", "에이전트 연결 확인 중")
        deadline = time.monotonic() + 120
        while (await self.call(self.api.get, f"/hosts/{self.host_id}"))["connection"] != "online":
            if time.monotonic() > deadline:
                spinner.finish(False, "2분 동안 에이전트가 연결되지 않았습니다. 설치 명령을 다시 실행하면 연결합니다.")
                return None
            await asyncio.sleep(POLL)
        spinner.set_detail("CPU·RAM·GPU·런타임을 확인하는 중")
        diagnostic = await self.call(self.api.post, f"/hosts/{self.host_id}/diagnostics")
        deadline = time.monotonic() + 180
        while diagnostic["status"] in ("queued", "running"):
            if time.monotonic() > deadline:
                spinner.finish(False, "진단이 3분 안에 끝나지 않았습니다")
                return None
            await asyncio.sleep(POLL)
            diagnostic = await self.call(self.api.get, f"/hosts/{self.host_id}/diagnostics/{diagnostic['diagnostic_id']}")
        if diagnostic["status"] != "succeeded":
            spinner.finish(False, f"진단 {diagnostic['status']} ({diagnostic.get('error_code') or '-'})")
            return None
        report = (await self.call(self.api.get, f"/hosts/{self.host_id}/capabilities/{diagnostic['report_id']}"))["report"]
        rows = dict(report_rows(report))
        spinner.finish(True, rows.pop("운영체제"))
        rows.pop("실행 환경")
        self.add(table(rows.items(), key_style=BLUE), "gap")
        return diagnostic["report_id"]

    async def latest_report_id(self):
        host = await self.call(self.api.get, f"/hosts/{self.host_id}")
        return host["latest_report_id"]

    async def with_fresh_report(self, label, detail, request, *, checks_training=False):
        """Use the server's latest report even after reopening the app; admission checks its freshness."""
        report_id = await self.latest_report_id()
        for attempt in range(2):
            if report_id is None:
                report_id = await self.diagnose()
            if report_id is None:
                return None, None
            spinner = self.running(label, detail)
            try:
                result = await self.call(request, report_id)
            except OwnerApiError as error:
                spinner.remove()
                if attempt or "fresh capability report" not in str(error):
                    raise
                latest = await self.latest_report_id()
                # Reuse a report uploaded by another client. Re-diagnose only if the latest one expired.
                report_id = latest if latest != report_id else None
            else:
                if not checks_training and self.training_report_id != report_id:
                    self.refresh_training_status(report_id)
                return spinner, result

    async def workload_availability(self):
        self.workers.cancel_group(self, "training")
        try:
            spinner, availability = await self.with_fresh_report(
                "사용 범위", "현재 장비의 학습 지원·메모리 근거를 확인하는 중", self.get_availability, checks_training=True)
        except OwnerApiError:
            self.set_training_status(None)
            raise
        if availability is None:
            return None
        agent = availability["local_agent"]
        spinner.finish(True, ("실행기 연결됨" if agent["connected"] else "실행기 미연결") + " · 최근 진단 기준")
        self.set_training_status(availability)
        training = availability["training"]
        for kind, label in TRAINING_LABELS:
            if not training[kind]["available"]:
                self.add(line("•", DIM, f"{label} 학습", training[kind]["detail"]))
        self.add(line("•", DIM, "프로젝트 작업", "연결됨" if agent["local_tools"] else "미연결 · 파일 읽기·수정, 명령 실행 불가"), "gap")
        return availability

    def show_candidate(self, candidate):
        configuration = candidate["configuration"]
        draft = (candidate.get("speculative") or {}).get("draft_model_id")
        self.add(line("✓", GREEN, "모델", f"{model_name(candidate)} · {candidate['runtime']['backend']} · "
                      f"{configuration['quantization']} · 문맥 {configuration['context_length']:,} · 예상 "
                      f"{gib(candidate['estimated_memory_bytes'])} · {candidate['runtime']['profile_id']}"
                      + (f" · 초안 {draft}" if draft else "")))

    async def restart(self, job, workload):
        """Re-admit the same pinned model; never replay old consent or start a substitute model."""
        original = await self.call(self.api.get, f"/recommendations/{job['recommendation_id']}")
        choice = next((item for item in original["candidates"] if item["candidate_id"] == job["candidate_id"]), None)
        if choice is None:
            self.add(line("✗", RED, "다시 사용", "이력의 원래 모델·설정 근거가 없어 임의로 복원하지 않습니다"))
            return
        availability = await self.workload_availability()
        if availability is None:
            return
        if workload == "chat" and not availability["local_agent"]["model_chat"]:
            return
        if workload in TRAINING and not availability["training"][workload]["available"]:
            return
        if workload in TRAINING and original["input"].get("dataset") != availability["dataset"]:
            self.add(line("✗", RED, "다시 학습", "이전 데이터셋 revision이 현재 지원 예제와 다릅니다. 다른 데이터로 자동 변경하지 않았습니다."))
            return
        question = None
        if workload == "chat":
            question = await self.ask("새 대화의 첫 메시지", (job.get("input") or {}).get("prompt") or DEFAULT_PROMPT)
            if question is BACK or not question:
                return
        purpose = original["input"].get("purpose", "chat")
        purpose = "chat" if purpose == "chat_ko" else purpose
        while True:
            recommendation = await self.recommend(workload, original["input"]["priority"], purpose, live_search=False)
            if recommendation is None:
                return
            matches = [item for item in recommendation["candidates"] if same_model(job["configuration"], item)]
            if not matches:
                self.add(line("✗", RED, "다시 사용", "이 모델의 같은 revision·양자화에 현재 사용할 수 있는 설정이 없습니다. "
                              "다른 모델로 자동 대체하지 않았습니다."), "gap")
                return
            candidate = next((item for item in matches if same_choice(choice, item)), None)
            if candidate is None:
                self.add(line("•", YELLOW, "설정 변경", "같은 모델은 유지합니다. 이전 실행 설정을 현재 사용할 수 없어 지원 설정을 다시 선택하세요."))
                key = await self.choose("같은 모델의 현재 지원 설정", [(str(i), candidate_option(item)) for i, item in enumerate(matches)],
                                        CANDIDATE_HEADER, candidates={str(i): item for i, item in enumerate(matches)})
                if key is BACK:
                    return
                candidate = matches[int(key)]
            self.show_candidate(candidate)
            self.add(line("•", DIM, "다시 사용", "캐시가 있으면 검증 후 재사용합니다. 새 계획과 새 동의 후에만 모델을 시작합니다."))
            outcome = await self.plan_and_run(workload, recommendation, candidate, question)
            if outcome != "stale":
                return

    async def manage_cache(self):
        if self.cache_root is None:
            self.add(line("•", YELLOW, "캐시", "설치된 이 PC의 --agent-root로 실행해야 로컬 캐시를 관리할 수 있습니다"))
            return
        while True:
            inventory = await self.call(inspect_cache, self.cache_root)
            entries = sorted(inventory["entries"], key=lambda item: (item["kind"] != "model", item["name"], item["version"] or ""))
            self.add(line("•", BLUE, "캐시", f"{len(entries)}개 · 파일 용량 {cache_size(inventory['size_bytes'])} · {self.cache_root}"))
            if inventory["busy"]:
                self.add(line("•", YELLOW, "삭제 잠김", "다운로드·구동·대화·학습 중이거나 프로세스 종료 확인 대기 중입니다. 작업 종료가 확인되어야 삭제할 수 있습니다."))
            if not entries and inventory["busy"]:
                action = await self.choose("캐시 정리 중 · 잠시 후 새로고침", [
                    ("refresh", option("새로고침")), ("done", option("메뉴로"))])
                if action is BACK or action == "done":
                    return
                continue
            if not entries:
                self.add(line("•", DIM, "캐시", "삭제할 다운로드 캐시가 없습니다"))
                return
            choices = [(item["entry_id"], option(item["name"],
                        f"{KIND_KO[item['kind']]} · {(item['version'] or 'revision 미확인')[:18]} · {cache_size(item['size_bytes'])}"
                        + (" · 부분 다운로드" if item["partial"] else ""), width=55)) for item in entries]
            if not inventory["busy"]:
                choices.append(("all", option("전체 다운로드 캐시 삭제", "설정·사용 이력·학습 어댑터는 보존")))
            choices += [("refresh", option("새로고침")), ("done", option("메뉴로"))]
            selected = await self.choose("캐시 관리 · 항목을 선택해 삭제 내용 확인", choices)
            if selected is BACK or selected == "done":
                return
            if selected == "refresh":
                continue
            if inventory["busy"]:
                self.add(line("•", YELLOW, "삭제 잠김", "캐시를 사용 중이거나 프로세스 종료가 아직 확인되지 않았습니다"))
                continue
            selection = entries if selected == "all" else [item for item in entries if item["entry_id"] == selected]
            self.add(line("•", YELLOW, "삭제 확인", f"{len(selection)}개 · {cache_size(sum(item['size_bytes'] for item in selection))}. "
                          "다음 실행 시 다시 다운로드하며, 다른 곳에서 참조하는 파일은 디스크가 즉시 반환되지 않을 수 있습니다."))
            self.add(table([(item["name"], f"{item['version'] or 'revision 미확인'} · {cache_size(item['size_bytes'])}")
                            for item in selection]), "block")
            confirm = await self.choose("선택한 다운로드 캐시를 삭제할까요?", [
                ("cancel", option("취소")), ("delete", option("삭제", "에이전트 환경·설정·사용 이력·학습 어댑터는 삭제하지 않음"))])
            if confirm != "delete":
                continue
            try:
                result = await self.call(delete_cache, self.cache_root, [item["entry_id"] for item in selection])
            except PlanError as error:
                messages = {"cache_busy": "작업이 캐시를 사용하기 시작해 삭제하지 않았습니다. 작업 종료 후 다시 시도하세요.",
                            "cache_invalid_selection": "캐시 목록이 바뀌었거나 선택이 유효하지 않습니다. 다시 선택하세요."}
                self.add(line("✗", RED, "캐시 삭제", messages.get(error.code, str(error))))
                continue
            self.add(line("✓", GREEN, "캐시 삭제", f"{len(result['deleted'])}개 · 파일 용량 {cache_size(result['removed_bytes'])} 제거"))

    async def new_job(self):
        availability = await self.workload_availability()
        if availability is None:
            return
        names = {key: label for key, label, _ in WORKLOADS + PRIORITIES}
        uses = {key: label for key, label, _ in PURPOSES}
        stage, workload, purpose, priority, question = "workload", None, None, None, DEFAULT_PROMPT
        recommendation = candidate = None
        while True:
            if stage == "workload":
                available = availability["training"]
                choices = [(key, option(label, detail)) for key, label, detail in WORKLOADS
                           if (key not in TRAINING or available[key]["available"])
                           and (key != "chat" or availability["local_agent"]["model_chat"])]
                workload = await self.choose("무엇을 할까요?", choices, "모델 사용 시작 › 사용 방식")
                if workload is BACK:
                    return
                if workload == "inference":
                    purpose, priority, stage = "chat", "memory", "recommend"
                else:
                    stage = "priority" if workload in TRAINING else "use"
            elif stage == "use":
                purpose = await self.choose("용도", [(key, option(label, detail)) for key, label, detail in PURPOSES],
                                            "사용 › 모델 추천 기준 · 프로젝트 폴더에는 연결되지 않습니다.")
                stage = "workload" if purpose is BACK else "priority"
            elif stage == "priority":
                context = f"{names[workload]} › {uses[purpose]}" if workload == "chat" else names[workload]
                priority = await self.choose("정렬 기준", [(key, option(label, detail)) for key, label, detail in PRIORITIES],
                                             context)
                training = workload in TRAINING
                if priority is BACK:
                    stage = "workload" if training else "use"
                else:
                    stage = "recommend"
            elif stage == "question":
                answer = await self.ask("첫 질문", question, "모델에게 보낼 질문", header=f"사용 › {model_name(candidate)}")
                if answer is BACK:
                    stage = "pick"
                elif answer:
                    question, stage = answer, "plan"
            elif stage == "recommend":
                intent = (" · 기본 예제 1회, 기존 카탈로그" if workload == "inference" else
                          f" · 용도 {uses[purpose]}" if workload == "chat" else "")
                self.add(line("✓", GREEN, "목적", f"{names[workload]}{intent} · 정렬 {names[priority]}"))
                recommendation = await self.recommend(workload, priority, purpose, live_search=workload == "chat")
                stage = "pick" if recommendation else ("workload" if workload == "inference" else "priority")
            elif stage == "pick":
                candidates = recommendation["candidates"]
                if workload == "inference":
                    # The API ranks by memory here. Keep the first compatible configuration per model.
                    first_by_model = {}
                    for item in candidates:
                        first_by_model.setdefault(item["configuration"]["model_id"], item)
                    candidates = list(first_by_model.values())
                    title = f"구동 확인 · 모델 {len(candidates)}개 (모델별 가벼운 설정)"
                else:
                    title = f"추천 {len(candidates)}개 · 모델을 선택하세요 (참고 순서, 전역 우열 아님)"
                key = await self.choose(title,
                                        [(str(i), candidate_option(c)) for i, c in enumerate(candidates)], CANDIDATE_HEADER,
                                        candidates={str(i): c for i, c in enumerate(candidates)})
                if key is BACK:
                    stage = "workload" if workload == "inference" else "priority"
                    continue
                candidate = candidates[int(key)]
                self.show_candidate(candidate)
                stage = "question" if workload == "chat" else "plan"
            elif stage == "plan":
                outcome = await self.plan_and_run(workload, recommendation, candidate, question)
                if outcome == "stale":
                    stage = "recommend"
                elif outcome:
                    return
                else:
                    stage = "pick"

    async def recommend(self, workload, priority, purpose, *, live_search):
        training = workload in TRAINING
        dataset = await self.call(active_dataset, self.api) if training else None

        def request(report_id):
            body = {"host_id": self.host_id, "report_id": report_id, "workload": "inference" if workload == "chat" else workload,
                    "priority": priority, "min_context_tokens": 256 if training else 4096}
            if training:  # training recommendations use the measured-only path (no purpose, no live search)
                body |= {"dataset": dataset, "live_search": False}
            else:
                body |= {"purpose": purpose, "live_search": live_search}
            return self.api.post("/recommendations", body, 120)

        spinner, recommendation = await self.with_fresh_report("추천", "실측·추정 근거로 후보를 고르는 중", request)
        if recommendation is None:
            return None
        diagnostics = recommendation_rows(recommendation)
        if diagnostics:
            self.add(Text("\n".join(f"{label}: {value}" for label, value in diagnostics), style=DIM), "block")
        if recommendation["status"] != "ready" or not recommendation["candidates"]:
            reasons = sorted({item.get("reason") or item.get("code") or "?" for item in recommendation.get("exclusions") or []})
            spinner.finish(False, "이 PC에서 실행할 수 있는 후보가 없습니다 · "
                           + (", ".join(REASON_KO.get(reason, reason) for reason in reasons) or recommendation["status"]))
            return None
        spinner.finish(True, f"후보 {len(recommendation['candidates'])}개")
        recommendation["dataset"] = dataset
        return recommendation

    async def plan_and_run(self, workload, recommendation, candidate, question):
        spinner = self.running("계획", "설치 계획을 만드는 중")
        try:
            plan = await self.call(self.api.post, "/installation-plans/generate", {
                "host_id": self.host_id, "recommendation_id": recommendation["recommendation_id"],
                "candidate_id": candidate["candidate_id"]})
        except OwnerApiError as error:
            if "fresh capability report" not in str(error):
                raise
            spinner.finish(False, "진단 결과가 바뀌어 최신 결과로 추천을 다시 받습니다")
            return "stale"
        size = f"파일 합계 {total_download(plan) / 1024 ** 2:,.0f} MiB"
        expiry = f"계획 만료 {plan['expires_at'][:16].replace('T', ' ')} UTC"
        spinner.finish(True, size + " · 설치 계획 확인 준비")
        review = Group(
            table([(KIND_KO.get(kind, kind), f"{name}  {amount}" + ("" if note == "-" else f"  · {note}"))
                   for kind, name, amount, note in plan_rows(plan)], key_style=BLUE),
            Text("필요한 파일만 이 PC의 사용자 폴더(~/.local/share/llm-compass)에 받습니다. "
                 "기존 캐시는 검증 후 재사용하며, 시스템 패키지·드라이버는 바꾸지 않습니다.", style=DIM),
            Text(expiry, style=DIM))
        summary = f"{model_name(candidate)} · {candidate['configuration']['quantization']} · {size}"
        max_tokens = MAX_TOKENS
        if workload == "inference":
            question, max_tokens = CHECK_PROMPT, CHECK_MAX_TOKENS
            summary += f"\n구동 확인 · 「{question}」 · 최대 {max_tokens} 토큰 · 1회 응답 후 종료"
        consent = await self.choose("이 계획대로 진행할까요?", [
            ("yes", option("동의하고 실행", "동의 전에는 아무것도 내려받거나 실행하지 않습니다")),
            ("other", option("다른 모델 고르기")), ("no", option("취소", "처음 메뉴로"))],
            summary, review=review)
        if consent in ("other", BACK):
            return False
        if consent == "no":
            return True
        record = await self.call(self.api.post, f"/installation-plans/{plan['plan_id']}/consents",
                                 {"plan_version": plan["version"], "plan_digest": plan["digest"]})
        chat = workload == "chat"
        job = await self.call(self.api.post, "/jobs", job_request(
            self.host_id, recommendation, candidate, plan, record, workload, recommendation.get("dataset"), question,
            max_tokens, chat))
        self.add(line("✓", GREEN, "동의", f"작업 {job['job_id']}"))
        if chat:
            await self.converse(job["job_id"], name=model_name(candidate))
        else:
            await self.follow(job["job_id"])
        return True

    async def follow(self, job_id):
        """Poll the job; Esc while it runs asks the server to cancel it."""
        spinner = self.running("실행", "대기 중")
        self.query_one("#hints", Static).update("Esc 작업 취소 · Ctrl+Q 종료 (작업은 에이전트에서 계속됩니다)")
        loop = asyncio.get_running_loop()
        self.waiting = loop.create_future()
        try:
            while True:
                status = (await self.call(self.api.get, f"/jobs/{job_id}"))["status"]
                if status in TERMINAL_JOB:
                    break
                if not spinner.detail.startswith("취소를 요청"):
                    spinner.set_detail({"queued": "에이전트가 가져가기를 기다리는 중",
                                        "running": "런타임·모델을 받아 확인하고 실행하는 중"}.get(status, status))
                done, _ = await asyncio.wait({self.waiting}, timeout=POLL)
                if done:
                    self.waiting = loop.create_future()
                    await self.call(self.api.post, f"/jobs/{job_id}/cancel")
                    spinner.set_detail("취소를 요청했습니다 · 에이전트가 멈추면 끝납니다")
        finally:
            self.waiting = None
        await self.show_result(job_id, spinner)

    async def show_result(self, job_id, spinner=None):
        job, result, logs = await self.call(self._result, job_id)
        ok = result["status"] == "succeeded"
        chat_ended = (job.get("input") or {}).get("mode") == "chat" and result["status"] == "cancelled"
        if chat_ended:
            summary = "대화를 종료했습니다 · 이력에서 같은 모델로 새 대화를 시작할 수 있습니다"
        else:
            summary = STATUS_KO.get(result["status"], result["status"]) + f" · 실행 검증 {result['execution_validation']}" \
                + (f" · 실패 {result['failure_code']}" if result["failure_code"] else "")
        if spinner is not None:
            spinner.finish(ok or chat_ended, summary)
        else:
            self.add(line("✓" if ok or chat_ended else "•", GREEN if ok or chat_ended else YELLOW, "결과", f"{job_id} · {summary}"))
        configuration = job["configuration"]
        rows = [("모델", f"{configuration['model_id']} ({configuration['quantization']}, 문맥 {configuration['context_length']:,})")]
        if speed := performance("\n".join(entry["message"] for entry in logs)):
            rows.append(("속도", f"생성 {speed.get('generation_tokens_per_second', '?')} tok/s · 프롬프트 "
                                 f"{speed.get('prompt_tokens_per_second', '?')} tok/s · {speed.get('backend', '?')} {speed.get('device', '')}"))
        if metrics := result.get("training_metrics"):
            rows += training_rows(metrics)
        adapters = [item for item in result.get("artifacts") or [] if item.get("kind") == "adapter"]
        rows += [("어댑터", f"{item.get('file_name') or '-'} · {item['size_bytes']:,} bytes · {item['checksum'][:23]}… · "
                             f"{'서버 보관' if item.get('stored') else '서버에 없음'}") for item in adapters]
        parts = [table(rows)]
        if answer := output_preview(logs):
            heading = "답변" if ok or chat_ended else "실패 로그"
            parts.append(Text(f"\n{heading}  ", style=f"bold {MAUVE}") + Text(answer, style=TEXT))
        self.add(Group(*parts), "block")
        while any(item.get("stored") for item in adapters):
            action = await self.choose("다음", [("save", option("어댑터 받기", "SHA-256을 확인한 뒤 저장")), ("done", option("처음 메뉴로"))])
            if action != "save":
                return
            directory = await self.ask("저장할 폴더 (비어 있거나 새 폴더)", str(Path.home() / "llm-compass-adapters" / job_id))
            if directory is BACK or not directory:
                continue
            try:
                saved = await self.call(download_adapters, self.api, job_id, result.get("artifacts") or [], directory)
            except (OwnerApiError, OSError) as error:
                self.add(line("✗", RED, "저장", str(error)))
                continue
            self.add(line("✓", GREEN, "저장", f"{directory} · " + ", ".join(f"{name} {size:,} bytes" for name, size, _ in saved)
                          + " · SHA-256이 서버 기록과 같습니다"))
            return

    def _result(self, job_id):
        job = self.api.get(f"/jobs/{job_id}")
        result = self.api.get(f"/jobs/{job_id}/result")
        logs, after = [], 0
        while True:
            page = self.api.get(f"/jobs/{job_id}/logs?limit=100&after_sequence={after}")
            logs += page
            if len(page) < 100:
                return job, result, logs
            after = page[-1]["sequence"]

    async def converse(self, job_id, *, name=None):
        panel = self.query_one("#chat")
        activity = self.query_one("#activity")
        messages = self.query_one("#chat-messages")
        prompt = self.query_one("#prompt")
        hints = self.query_one("#hints", Static)
        composer = Input(placeholder="모델에게 보낼 메시지", disabled=True, id="answer")
        was_showing_activity = activity.display
        activity.display = False
        panel.display = True
        self.query_one("#chat-title", Static).update("로컬 모델 · 대화 연결 중")
        self._chat_state("모델 준비 중")
        prompt.add_class("composer")
        try:
            await prompt.mount(Static("메시지", id="question"), composer)
            prompt.display = True
            hints.update(HINT_CHAT)
            await self._chat_turns(job_id, composer, name)
        finally:
            self.waiting = None
            prompt.display = False
            prompt.remove_class("composer")
            panel.display = False
            activity.display = was_showing_activity
            hints.update(HINT_BUSY)
            await prompt.remove_children()
            await messages.remove_children()
        await self.show_result(job_id)

    def _chat_state(self, detail):
        self.query_one("#chat-state", Static).update(
            Text.assemble(("● " + detail, BLUE), ("   ·   프로젝트 작업 미연결", DIM)))

    def _chat_bubble(self, content, *, mine=False, failed=False, speed=None):
        label = ("나", BLUE) if mine else ("응답 실패", RED) if failed else ("모델", MAUVE)
        text = Text(label[0] + " ›", style=f"bold {label[1]}")
        if speed:
            text.append(f"  {speed} tok/s", style=DIM)
        text.append("\n" + content.rstrip(), style=TEXT)
        classes = "chat-turn mine" if mine else "chat-turn failed" if failed else "chat-turn"
        messages = self.query_one("#chat-messages")
        messages.mount(Horizontal(Static(text, classes="chat-bubble"), classes=classes))
        self.call_after_refresh(messages.scroll_end, animate=False)

    async def _chat_turns(self, job_id, composer, name):
        loop = asyncio.get_running_loop()
        self.waiting = loop.create_future()
        endpoint = f"/jobs/{job_id}/chat/messages"
        last, last_role, sent = None, None, None
        stopping, titled = False, False
        while True:
            job = await self.call(self.api.get, f"/jobs/{job_id}")
            if not titled:
                configuration = job["configuration"]
                self.query_one("#chat-title", Static).update(Text(
                    f"{name or configuration['model_id']}  ·  {configuration['backend']}  ·  {configuration['quantization']}"))
                titled = True
            page = (await self.call(self.api.get, endpoint + (f"?after={last}" if last else "")))["messages"]
            for message in page:
                last, last_role = message["message_id"], message["role"]
                if last != sent:
                    self._chat_bubble(message["content"], mine=last_role == "user", failed=message.get("status") == "failed",
                                      speed=(message.get("performance") or {}).get("generation_tokens_per_second"))
            if len(page) == 200:
                continue
            if job["status"] in TERMINAL_JOB:
                return
            if last_role == "assistant" and not stopping:
                composer.disabled = False
                self._chat_state("메시지 입력 가능")
                if not isinstance(self.screen, GuidebookScreen):
                    composer.focus()
                while True:
                    text = await self.waiting
                    self.waiting = loop.create_future()
                    if text:
                        break
            else:
                done, _ = await asyncio.wait({self.waiting}, timeout=POLL)
                if not done:
                    continue
                text = self.waiting.result()
                self.waiting = loop.create_future()
            if text is BACK:
                if not stopping:
                    stopping = True
                    composer.disabled = True
                    self._chat_state("대화 종료 중")
                    await self.call(self.api.post, f"/jobs/{job_id}/cancel")
            elif text and not stopping:
                composer.disabled = True
                composer.value = ""
                self._chat_state("응답 생성 중")
                sent = (await self.call(self.api.post, endpoint, {"content": text}))["message_id"]
                self._chat_bubble(text, mine=True)
                last_role = "user"

    @staticmethod
    def said(content):
        return Text.assemble(("나 › ", f"bold {BLUE}"), (content, TEXT))

    async def history(self):
        jobs, after = [], None
        while True:
            page = await self.call(self.api.get, "/jobs?limit=100" + (f"&after_id={after}" if after else ""))
            jobs.extend(job for job in page if job["host_id"] == self.host_id)
            if len(page) < 100:
                break
            after = page[-1]["job_id"]
        if not jobs:
            self.add(line("•", YELLOW, "이력", "아직 이 PC에서 실행한 작업이 없습니다"))
            return
        names = {key: label for key, label, _ in WORKLOADS}

        def label(job):
            configuration = job["configuration"]
            kind = "chat" if (job.get("input") or {}).get("mode") == "chat" else configuration.get("workload", "inference")
            status = job["status"]
            status_label = "대화 종료" if kind == "chat" and status == "cancelled" else STATUS_KO.get(status, status)
            return Text.assemble((fit(configuration["model_id"], 45), f"bold {TEXT}"),
                                 (f" {pad(configuration['quantization'], 10)} {configuration['context_length']:>6,}  ", DIM),
                                 (pad(names.get(kind, kind), 12), BLUE),
                                 (pad(status_label, 8), GREEN if status == "succeeded" else YELLOW),
                                 (job.get("created_at", "")[:16].replace("T", " "), DIM))

        while True:
            key = await self.choose(f"작업 이력 · {len(jobs)}개", [(job["job_id"], label(job)) for job in jobs])
            if key is BACK:
                return
            job = await self.call(self.api.get, f"/jobs/{key}")
            configuration = job["configuration"]
            self.add(line("•", BLUE, "선택한 모델", f"{configuration['model_id']} · {configuration['quantization']} · "
                          f"문맥 {configuration['context_length']:,} · {key}"), "gap")
            if job["status"] not in TERMINAL_JOB:
                action = await self.choose("진행 중인 모델", [("open", option(
                    "대화 이어가기" if (job.get("input") or {}).get("mode") == "chat" else "실행 상태 보기")),
                    ("back", option("이력으로"))])
                if action == "open":
                    if (job.get("input") or {}).get("mode") == "chat":
                        await self.converse(key)
                    else:
                        await self.follow(key)
                refreshed = await self.call(self.api.get, f"/jobs/{key}")
                jobs = [refreshed if item["job_id"] == key else item for item in jobs]
                continue
            if configuration["workload"] in TRAINING:
                availability = await self.workload_availability()
                can_train = availability is not None and availability["training"][configuration["workload"]]["available"]
                actions = [("train", option("같은 학습 다시 검토", "현재 지원 여부·새 계획·새 동의 확인"))] if can_train else []
            else:
                actions = [("chat", option("같은 모델로 새 대화", "캐시 재사용 · 현재 자원 재확인")),
                           ("check", option("같은 모델 구동 확인", "짧은 응답으로 확인 후 모델 종료"))]
            if (job.get("input") or {}).get("mode") == "chat":
                actions.append(("messages", option("대화 기록 보기", "모델을 실행하지 않고 저장된 메시지만 읽기")))
            actions += [("result", option("결과·로그·어댑터 보기")), ("back", option("이력으로"))]
            action = await self.choose("이 모델로 무엇을 할까요?", actions)
            if action == "chat" or action == "check" or action == "train":
                await self.restart(job, configuration["workload"] if action == "train" else
                                   "chat" if action == "chat" else "inference")
                return
            if action == "result":
                await self.show_result(key)
            elif action == "messages":
                after_message = None
                while True:
                    messages = (await self.call(self.api.get, f"/jobs/{key}/chat/messages"
                                + (f"?after={after_message}" if after_message else "")))["messages"]
                    for message in messages:
                        self.add(self.said(message["content"]) if message["role"] == "user" else
                                 Text("모델 › " + message["content"], style=TEXT), "gap")
                    if len(messages) < 200:
                        break
                    after_message = messages[-1]["message_id"]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="llm-compass", description="Local LLM Compass TUI")
    parser.add_argument("--agent-root", type=Path, default=Path.home() / ".local/share/llm-compass/agent",
                        help="Installed agent directory (its server origin and host id are used)")
    parser.add_argument("--server-url", help="Server origin, with --host-id, instead of the installed agent")
    parser.add_argument("--host-id")
    args = parser.parse_args(argv)
    try:
        if args.server_url or args.host_id:
            if not (args.server_url and args.host_id):
                parser.error("--server-url and --host-id go together")
            server, host_id = args.server_url, args.host_id
        else:
            server, host_id = agent_identity(args.agent_root)
        api = OwnerApi(server)
    except (OSError, ValueError, OwnerApiError) as error:
        print(f"Local LLM Compass: {error}", file=sys.stderr)
        print("서버가 실행 중인지, 이 PC에 에이전트를 설치했는지 확인하세요 "
              "(설치·실행: curl -fsSL <server>/agent/app.sh | sh).", file=sys.stderr)
        return 2
    CompassApp(api, host_id, args.agent_root if not args.server_url else None).run()
    return 0
