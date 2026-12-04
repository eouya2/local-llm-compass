"""Local LLM Compass terminal UI.

Menus and setup inputs stay above the scrollable activity. Only the chat composer is below the
messages. The local server runs approved installation plans after the user explicitly consents.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import shlex
import statistics
import sys
import time
from unicodedata import normalize

from rich.cells import cell_len
from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.app import App, ComposeResult
from textual.screen import ModalScreen
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Input, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from . import card_choices, model_card, tui_vllm
from .card_choices import LocalVllm
from .chat_session import sampling_of
from .cache_manager import (delete_cache, inspect_cache, snapshot_comparison_cache, comparison_download_bytes,
                            preview_comparison_cleanup, preview_lease_loser_cleanup, delete_comparison_cleanup, plan_checksums)
from .guidebook import load_guidebook
from .planning_validation import PlanError

from .owner_api import (ENGINE_KO, REASON_KO, STATUS_KO, TERMINAL_JOB, TRAINING, OwnerApi,
                        OwnerApiError, agent_identity, download_adapters, gib, job_request,
                        output_preview, performance, plan_rows, report_rows, total_download, training_rows,
                        candidate_details, model_name, recommendation_rows, same_choice, same_model, training_datasets,
                        acceptance_probability, best_draft_tokens, draft_acceptance, effective_cost, expected_speedup,
                        hardware_fingerprint, load_tuning, save_tuning, step_costs, tuned_mode, tuning_key,
                        tuning_variants, progress_text, upload_dataset)

# Catppuccin Mocha accents (the app theme), used inside transcript lines.
GREEN, RED, BLUE, MAUVE, YELLOW, PEACH, DIM, TEXT = (
    "#a6e3a1", "#f38ba8", "#89b4fa", "#cba6f7", "#f9e2af", "#fab387", "#9399b2", "#cdd6f4")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BACK = object()
SEARCH_HUB = object()
WORKLOADS = (("chat", "사용", "용도에 맞는 모델로 여러 번 요청"),
             ("inference", "구동 확인", "가벼운 설정으로 기본 예제 한 번 실행"),
             ("tune", "자동 튜닝", "엔진·초안 모델 설정을 이 PC에서 직접 재서 가장 빠른 조합 찾기"),
             ("lora", "LoRA 학습", "데이터셋 선택 · 어댑터 학습"),
             ("qlora", "QLoRA 학습", "데이터셋 선택 · 4bit 모델로 학습"))
TRAINING_LABELS = (("lora", "LoRA"), ("qlora", "QLoRA"))
PURPOSES = (("chat", "대화", "한국어·영어 등 일반적인 질문과 대화"),
            ("docs", "문서 작업", "요약·작성·정리"), ("coding", "코딩", "코드 작성·설명"),
            ("reasoning", "추론·수학", "수학·논리 문제"))
PRIORITIES = (("memory", "메모리 절약", "가벼운 모델부터 · 처음 써 볼 때 추천"),
              ("quality", "품질", "같은 평가 조건 안에서 품질 비교"),
              ("speed", "속도", "빠른 조합부터"))
PROMPT_EXAMPLES = {
    "chat": "GPU가 언어 모델 실행을 빠르게 하는 이유를 두 문장으로 설명해 줘.",
    "docs": "아래 회의 메모를 결정 사항과 할 일로 나눠 정리해 줘.\n"
            "메모: 발표는 금요일로 확정했다. 민수는 목요일까지 시연 영상을 찍고, 지수는 발표 자료를 검토한다.",
    "coding": "Python으로 리스트에서 중복을 제거하되 처음 등장한 순서를 유지하는 함수를 작성해 줘.\n"
              "입력이 [3, 1, 3, 2, 1]일 때의 실행 예시와 시간 복잡도도 적어 줘.",
    "reasoning": "일반 표는 12,000원, 학생 표는 7,000원이야. 8장을 사서 76,000원을 냈다면 각각 몇 장일까?\n"
                 "계산 과정을 짧게 설명하고 합계로 검산해 줘.",
}
CHAT_MAX_TOKENS = 1024
FIRST_MESSAGE_MAX_CHARS = 4096
FOLLOWUP_MAX_CHARS = 8000
CHECK_PROMPT = "2 더하기 2의 답만 한 줄로 써 줘."
CHECK_MAX_TOKENS = 64
# Auto-tuning: one chat session per setting answers the purpose's warm-up (index 0, not measured) and then
# the three measured prompts, under the same settings a chat uses.
TUNE_PROMPTS = {
    "chat": (
        "로컬에서 언어 모델을 실행할 때의 장점과 주의할 점을 각각 세 가지씩 자세히 설명해 줘.",
        "비 오는 주말에 집에서 할 만한 활동 다섯 가지를 이유와 함께 자세히 추천해 줘.",
        "처음 운동을 시작하는 사람이 일주일 동안 따라 할 수 있는 계획을 요일별로 자세히 짜 줘.",
        "좋은 수면 습관을 만드는 방법을 구체적인 예와 함께 자세히 설명해 줘.",
    ),
    "docs": (
        "다음 메모를 회의록 형식(안건, 결정, 할 일)으로 정리해 줘.\n"
        "메모: 다음 주 화요일 출시 확정. QA는 금요일까지 회귀 테스트 완료. 디자인은 아이콘 교체안 두 가지 준비. "
        "마케팅은 보도자료 초안 작성.",
        "아래 글을 세 문장으로 요약하고, 핵심 용어 다섯 개를 골라 각각 한 줄로 설명해 줘.\n\n"
        "도시의 빈 옥상을 텃밭으로 바꾸는 시도가 늘고 있다. 옥상 텃밭은 여름철 건물 온도를 낮추고 빗물이 한꺼번에 "
        "하수도로 몰리는 것을 줄인다. 주민들은 함께 작물을 기르며 이웃과 교류할 기회를 얻는다. 다만 건물의 하중을 미리 "
        "계산해야 하고, 방수층이 손상되지 않도록 배수 설계를 꼼꼼히 해야 한다. 일부 지자체는 설치비 일부를 지원하고, "
        "수확한 채소를 지역 푸드뱅크에 기부하는 프로그램도 운영한다. 전문가들은 작은 화분부터 시작해 관리 경험을 쌓은 "
        "뒤 규모를 늘리라고 조언한다.",
        "아래 공지문을 더 정중하고 읽기 쉬운 문장으로 다시 써 줘. 날짜와 시간, 장소 같은 정보는 빠짐없이 그대로 유지해 줘.\n\n"
        "공지: 엘리베이터 점검함. 11월 28일 오전 10시부터 오후 2시까지 사용 못 함. 무거운 짐 옮길 사람은 미리 하기 바람. "
        "점검 중 비상 상황 생기면 관리사무소 내선 120으로 연락. 주차장 B2 출입구도 같은 시간에 막힘. 불편해도 협조 바람.",
        "아래 내용을 표(항목 | 담당 | 기한)로 정리하고, 표 아래에 주의할 점을 두 줄로 덧붙여 줘.\n\n"
        "발표 자료 초안은 지수가 다음 주 월요일까지 만든다. 시연 영상은 민수가 수요일까지 찍고 편집한다. 예산표 검토는 "
        "하은이 목요일까지 끝낸다. 리허설 장소 예약은 도윤이 내일까지 한다. 최종 자료 취합은 지수가 금요일 오전까지 한다.",
    ),
    "coding": (
        "Python으로 문자열이 회문인지 확인하는 함수를 작성해 줘.",
        "Python으로 리스트에서 중복을 제거하되 처음 등장한 순서를 유지하는 함수를 작성해 줘.\n"
        "입력이 [3, 1, 3, 2, 1]일 때의 실행 예시와 시간 복잡도도 적어 줘.",
        "JavaScript로 배열을 지정한 크기로 나누는 chunk 함수를 작성하고, 사용 예시와 간단한 테스트 코드도 함께 써 줘.",
        "Python dataclass로 할 일(Todo) 항목을 표현하고, 마감일 순으로 정렬해 출력하는 짧은 프로그램을 작성해 줘.",
    ),
    "reasoning": (
        "17 × 24를 단계별로 계산해 줘.",
        "일반 표는 12,000원, 학생 표는 7,000원이야. 8장을 사서 76,000원을 냈다면 각각 몇 장일까?\n"
        "계산 과정을 짧게 설명하고 합계로 검산해 줘.",
        "기차 A는 시속 80km, 기차 B는 시속 100km로 360km 떨어진 두 역에서 서로를 향해 동시에 출발했어. "
        "언제, 어디에서 만나는지 단계별로 풀어 줘.",
        "1부터 100까지의 자연수 중 3의 배수이거나 5의 배수인 수의 합을 구하는 과정을 단계별로 설명해 줘.",
    ),
}
TUNE_WARMUPS = frozenset(prompts[0] for prompts in TUNE_PROMPTS.values())
TUNE_MAX_TOKENS = 128
TUNE_TIE = 0.05  # three answers per setting still cannot tell closer results apart
TUNE_MIN_GAIN = 0.03  # measure a predicted draft-token count only when it promises at least this much
TUNE_REVIEW = ("설정마다 모델을 한 번 올려 준비 질문 1개에 답한 뒤 {purpose} 질문 3개에 답하게 합니다(답변당 최대 {tokens}토큰, "
               "실제 대화와 같은 설정). 생성 속도는 세 답변의 중앙값입니다. 초안 모델을 붙인 설정에서는 수락률을 함께 재고, "
               "논문 식(Leviathan 외, 2023)으로 더 빠를 것으로 예측되는 초안 토큰 수가 있으면 엔진마다 한 설정을 더 잽니다. "
               "이미 받은 파일은 검증 후 재사용하며 시스템 패키지·드라이버는 바꾸지 않습니다.")
REPORT_REUSE_SECONDS = 420  # re-diagnose before the server's 600 s admission window can end mid-run
POLL = 1.5
HINT_LIST = "↑↓ 이동 · Enter 선택 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_INPUT = "Enter 확인 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_REVIEW = "↑↓ 이동 · Enter 선택 · Tab 상세 · Esc 뒤로 · F1 가이드북 · Ctrl+Q 종료"
HINT_BUSY = "F1 가이드북 · Ctrl+Q 종료"
HINT_MESSAGE = "Enter 확인 · Ctrl+J 줄바꿈 · F4 예시 넣기(빈 입력) · F5 파일 첨부 · Esc 뒤로"
HINT_CHAT = "Enter 보내기 · Ctrl+J 줄바꿈 · F5 파일 첨부 · Esc 대화 종료 · Ctrl+Q 앱만 닫기"
ATTACH_MAX_BYTES = 1024 * 1024
DATASET_HELP = ('한 줄에 대화 하나 · {"messages":[{"role":"user","content":"질문"},{"role":"assistant","content":"답"}]}'
                " · 8줄 이상 · 최대 900 KiB")
BORROWED_NOTE = "메모리·시간은 같은 모델·설정을 예제 데이터로 잰 값 · 이 파일로는 아직 잰 적 없음"
FITTED_NOTE = "모델과 학습 설정으로 메모리를 추정했습니다(신뢰도 낮음). 이 조합의 속도·품질·학습 성공 여부는 확인되지 않았습니다."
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


# Numeric columns are right-aligned in both the header and rows.
MODEL_COLUMNS = pad("모델", 27) + pad("런타임", 7) + pad("양자화", 9)
MEMORY_COLUMN = rpad("예상 메모리", 11)
CANDIDATE_HEADERS = {
    "inference": MODEL_COLUMNS + MEMORY_COLUMN,
    "chat": MODEL_COLUMNS + rpad("문맥", 7) + "  " + MEMORY_COLUMN,
    "training": MODEL_COLUMNS + rpad("시퀀스", 6) + " " + rpad("배치", 4) + " " + rpad("랭크", 4) + " " + MEMORY_COLUMN,
}


def training_summary(configuration):
    settings = configuration["training"]
    return (f"시퀀스 {settings['max_seq_length']:,} · 배치 {configuration['batch_size']} · "
            f"랭크 {settings['lora_rank']} · {settings['iters']}회 반복 · 학습 레이어 {settings['num_layers']}개")


def borrowed_recipe(candidate):
    """True when a training candidate reuses the recipe measured on the bundled sample for another dataset."""
    return (candidate.get("evidence") or {}).get("memory_basis") == "borrowed"


def training_recipe_label(candidate):
    evidence = candidate.get("evidence") or {}
    if evidence.get("memory") == "estimated" and evidence.get("memory_basis") == "fitted":
        return "추정 학습 설정"
    if borrowed_recipe(candidate):
        return "예제 실측 차용 설정"
    return "실측 학습 설정" if evidence.get("memory") == "measured" else "학습 설정"


def draft_tokens_of(plan):
    """The draft-token count a plan leases, or None without a draft."""
    return next((change["speculative"]["num_draft_tokens"] for change in (plan or {}).get("changes", [])
                 if change.get("speculative")), None)


def tune_label(variant, plan=None):
    """'MLX · 초안 qwen3-0-6b-mlx (3토큰)' once a plan names the draft; a probe without one is still only an attempt."""
    engine = ENGINE_KO.get(variant["engine"], variant["engine"])
    if not variant["draft"]:
        return engine + " · 초안 없음"
    draft = next((change["name"] for change in (plan or {}).get("changes", []) if change.get("speculative")),
                 (variant["candidate"].get("speculative") or {}).get("draft_model_id"))
    tokens = draft_tokens_of(plan) or variant.get("tokens")
    return engine + (f" · 초안 {draft}" if draft else " · 초안 시도") + (f" ({tokens}토큰)" if tokens else "")


def purpose_label(purpose):
    return next((label for key, label, _ in PURPOSES if key == purpose), purpose)


def tuned_text(entry):
    return f"{entry['label']} · {entry['speed']:,.1f} tok/s · 문맥 {entry['context']:,}에서 측정"


def tune_step(results, engine):
    """Theorem 3.8 of Leviathan et al. (2023) on one engine's measurements.

    The per-token acceptance α behind the draft setting's accepted/drafted ratio and its speedup over no draft
    give the effective draft cost c (overheads included). With α > c the best predicted draft-token count is
    measured once more when it promises at least TUNE_MIN_GAIN; with α ≤ c no count can help. None without both
    settings and an acceptance ratio.
    """
    def first(draft):
        return next((item for item in results if item["variant"]["engine"] == engine
                     and item["variant"]["draft"] is draft and item["variant"].get("tokens") is None
                     and item["speed"] is not None), None)

    source, off = first(True), first(False)
    if source is None or off is None or source["acceptance"] is None:
        return None
    tokens, measured = source["tokens"], source["speed"] / off["speed"]
    alpha = acceptance_probability(source["acceptance"], tokens)
    cost = effective_cost(alpha, tokens, measured)
    step = {"engine": engine, "source": source, "off": off, "tokens": tokens, "alpha": alpha, "cost": cost,
            "best": None, "predicted": None, "extra": None, "measured": None}
    if alpha <= cost:
        return step | {"reason": "acceptance_below_cost"}
    best = best_draft_tokens(alpha, cost)
    predicted = expected_speedup(alpha, best, cost)
    step |= {"best": best, "predicted": predicted}
    if best != tokens and predicted >= measured * (1 + TUNE_MIN_GAIN):
        return step | {"extra": best, "reason": "measure"}
    return step | {"reason": "small_gain"}


def tune_step_text(step):
    """The paper's prediction for one engine and, once a second draft-token count was measured, the costs refitted
    with a fixed cost per step that Theorem 3.8 leaves out."""
    engine = ENGINE_KO.get(step["engine"], step["engine"])
    head = (f"{engine}: 토큰당 수락 확률 α≈{step['alpha']:.2f}"
            f"(초안 {step['tokens']}토큰 수락률 {step['source']['acceptance']:.0%}에서 역산)")
    cost = f"초안 비용 c≈{step['cost']:.2f}(실측에서 역산)"
    if step["reason"] == "acceptance_below_cost":
        return [f"{head} ≤ {cost} → 논문 식으로는 초안 토큰 수를 바꿔도 이득이 없어 추가 측정 생략"]
    text = f"{head} · {cost} → 논문 식으로 예측한 최적 초안 토큰 수 {step['best']}"
    if step["reason"] == "small_gain":
        return [text + " · 지금 값과 예측 차이가 3% 미만이라 추가 측정 생략"]
    if step["reason"] == "stopped":
        return [text + " · 측정을 멈춰 추가 측정 안 함"]
    measured, off = step["measured"], step["off"]["speed"]
    if measured is None or measured["speed"] is None:
        return [text + " · 추가 측정 실패"]
    lines = [text + f" · 예측 {step['predicted'] - 1:+.0%}, 실측 {measured['speed'] / off - 1:+.0%}"]
    fixed, per_token = step_costs(step["alpha"], (step["tokens"], step["source"]["speed"] / off),
                                  (measured["tokens"], measured["speed"] / off))
    best = best_draft_tokens(step["alpha"], per_token, fixed)
    predicted = expected_speedup(step["alpha"], best, per_token, fixed)
    return lines + [f"{engine}: 두 측정으로 다시 맞춘 비용 · 단계당 고정 ≈{fixed:.2f} + 초안 토큰당 ≈{per_token:.2f} → " + (
        f"예측 최적 초안 토큰 수 {best} · 예측 {predicted - 1:+.0%}" if predicted > 1
        else "어떤 초안 토큰 수도 초안 없음보다 빠르지 않을 것으로 예측")]


def candidate_option(candidate, kind, *, cached=False, tuned=False):
    configuration, runtime = candidate["configuration"], candidate["runtime"]
    name = model_name(candidate).rsplit("/", 1)[-1]
    if cell_len(name) > 26:
        name = fit(name, 16).rstrip(" …") + "…" + name[-9:]
    row = Text.assemble((fit(name, 26) + " ", f"bold {TEXT}"), (pad(runtime["backend"], 7), BLUE),
                        (fit(configuration["quantization"], 8) + " ", DIM))
    if kind == "training":
        settings = configuration["training"]
        row.append(f"{settings['max_seq_length']:>6,} {configuration['batch_size']:>4} {settings['lora_rank']:>4} ", DIM)
    elif kind == "chat":
        row.append(f"{configuration['context_length']:>7,}  ", DIM)
    row.append(rpad(gib(candidate["estimated_memory_bytes"]), 11), YELLOW)
    if kind == "training":
        row.append("  " + training_recipe_label(candidate), DIM)
    if cached:
        row.append("  캐시", GREEN)
    if kind == "chat":
        if candidate.get("speculative"):
            row.append("  +초안", MAUVE)
        if tuned:
            row.append("  튜닝", PEACH)
        if candidate.get("source") == "live":
            row.append("  HF", BLUE)
    return row


class MessageEditor(TextArea):
    """A real multiline editor; Enter submits, while Ctrl+J works even in a plain terminal."""

    BINDINGS = [Binding("enter", "submit", show=False, priority=True),
                Binding("ctrl+j,shift+enter", "newline", show=False, priority=True),
                Binding("f4", "insert_example", show=False, priority=True),
                Binding("f5", "attach", show=False, priority=True)]

    class Submitted(Message):
        def __init__(self, editor, value):
            super().__init__()
            self.editor, self.value = editor, value

    class AttachRequested(Message):
        def __init__(self, editor):
            super().__init__()
            self.editor = editor

    def __init__(self, text="", *, limit, example=None, **kwargs):
        super().__init__(text, highlight_cursor_line=False, **kwargs)
        self.limit = limit
        self.example = example

    def action_submit(self):
        if not self.disabled and self.text.strip():
            self.post_message(self.Submitted(self, self.text))

    def action_newline(self):
        if not self.disabled:
            self.replace("\n", *self.selection, maintain_selection_offset=False)

    def action_insert_example(self):
        if not self.disabled and not self.text and self.example:
            self.replace(self.example, *self.selection, maintain_selection_offset=False)

    def action_attach(self):
        if not self.disabled:
            self.post_message(self.AttachRequested(self))


def local_path(text):
    """A path as typed or dropped onto a terminal (quoted, or with backslash-escaped spaces)."""
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = []
    return Path(parts[0] if len(parts) == 1 else text.strip()).expanduser()


def attachment(path, room):
    """(text block to insert, note) for a local UTF-8 text file cut to the message's remaining characters."""
    try:
        if path.stat().st_size > ATTACH_MAX_BYTES:
            return None, f"{path.name}: 1 MiB를 넘는 파일은 첨부하지 않습니다"
        content = path.read_bytes().decode("utf-8").replace("\0", "").strip()
    except UnicodeDecodeError:
        return None, f"{path.name}: UTF-8 텍스트 파일만 첨부할 수 있습니다"
    except OSError as error:
        return None, f"파일을 읽지 못했습니다 ({error.strerror or error})"
    header = f"[첨부 파일: {path.name}]\n"
    room -= len(header) + 1
    if not content or room <= 0:
        return None, f"{path.name}: " + ("내용이 비어 있습니다" if not content else "메시지에 남은 글자 수가 없습니다")
    note = f"{path.name} 첨부 · {len(content):,}자"
    if len(content) > room:
        note += f" 중 앞 {room:,}자만 넣었습니다 · 나머지는 모델이 보지 못합니다"
    return header + content[:room] + "\n", note


class FileScreen(ModalScreen):
    """Ask for one local file path; the file is read only after Enter and only into the message."""

    CSS = """
    FileScreen { align: center middle; }
    #file-box { width: 80%; height: auto; padding: 1 2; border: round $accent; background: $surface; }
    #file-help { height: auto; color: $text-muted; }
    """
    BINDINGS = [Binding("escape", "dismiss", "닫기")]

    def compose(self):
        with Vertical(id="file-box"):
            yield Static("첨부할 텍스트 파일 경로", id="file-title")
            yield Input(placeholder="~/Documents/notes.md", id="file-path")
            yield Static("파일 내용을 메시지에 붙여 넣습니다. 보내기 전에 고칠 수 있고, 보낸 내용만 모델이 봅니다.\n"
                         "Enter 첨부 · Esc 닫기", id="file-help")

    def on_mount(self):
        self.query_one("#file-path", Input).focus()

    def on_input_submitted(self, event):
        event.stop()
        self.dismiss(event.value.strip() or None)

    def action_dismiss(self):
        self.dismiss(None)


@dataclass
class ModelFilter:
    text: str = ""
    all_settings: bool = False


class CandidateList(OptionList):
    def __init__(self, candidates, kind, view, *, group, search_hub, cached_models, tuned=None):
        super().__init__(id="choices", classes="candidates")
        self.candidates = {item["candidate_id"]: item for item in candidates}
        self.kind, self.view, self.search_hub = kind, view, search_hub
        self._search, self._artifacts = {}, {}
        self.cached = set()
        self.tuned = {key: entry for key, item in self.candidates.items()
                      if (entry := (tuned or {}).get(tuning_key(item)))}
        for key, item in self.candidates.items():
            config = item["configuration"]
            artifact = config["model_id"], config["model_revision"], config["quantization"]
            self._artifacts[key] = artifact
            cached = artifact[:2] in cached_models
            if cached:
                self.cached.add(key)
            self._search[key] = " ".join((model_name(item), (item.get("model_info") or {}).get("repo") or "",
                                         config["model_id"], config["quantization"], item["runtime"]["backend"],
                                         str(config["context_length"]), "캐시" if cached else "")).casefold()
        self.group = group and len(set(self._artifacts.values())) < len(candidates)
        self.refilter()

    def refilter(self):
        terms = self.view.text.casefold().split()
        matches = [key for key, text in self._search.items() if all(term in text for term in terms)]
        count = len(matches)
        if self.group and not self.view.all_settings:
            first = {}
            for key in matches:
                first.setdefault(self._artifacts[key], key)
            matches = first.values()
        self.clear_options().add_options(
            Option(candidate_option(self.candidates[key], self.kind, cached=key in self.cached,
                                    tuned=key in self.tuned), id=key) for key in matches)
        self.highlighted = None
        self.match_count = count

    def controls(self):
        if not self.option_count:
            parts = ["일치하는 모델 없음" if self.view.text else "현재 목록에 후보 없음"]
        elif self.group and not self.view.all_settings:
            parts = [f"모델·양자화 {self.option_count:,}개 / 설정 {self.match_count:,}개"]
        else:
            parts = [f"설정 {self.option_count:,}개"]
        parts.append("Ctrl+F 필터")
        if self.group:
            parts.append("F3 대표만" if self.view.all_settings else "F3 전체 설정")
        if self.search_hub:
            parts.append("F2 HF 검색")
        return " · ".join(parts)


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
    #book { width: 98%; max-width: 120; height: 96%; border: round $accent; background: $surface; padding: 0 1; }
    #book-title, #book-chapter-title { height: auto; text-style: bold; color: $accent; }
    #book-search { height: 3; }
    #book-columns { height: 1fr; }
    #book-chapters { width: 32%; min-width: 24; height: 1fr; text-wrap: wrap; }
    #book-body { width: 1fr; padding: 0 1; scrollbar-size-vertical: 1; }
    #book-body:focus { border-left: tall $accent; }
    #book-hints { height: auto; color: $text-muted; }
    """
    BINDINGS = [Binding("slash", "search", "검색"), Binding("ctrl+u", "clear_search", "검색 지우기", priority=True),
                Binding("escape", "dismiss", "닫기")]

    def __init__(self, book, initial_chapter="start"):
        super().__init__()
        self.book_title = book["title"]
        self.initial_chapter = initial_chapter
        self.chapters = {item["chapter_id"]: item for item in book["chapters"]}
        self.search_text = {key: normalize("NFC", f"{item['title']}\n{item['markdown']}").casefold()
                            for key, item in self.chapters.items()}

    def compose(self):
        with Vertical(id="book"):
            yield Static(self.book_title, markup=False, id="book-title")
            yield Input(placeholder="예: 메모리", id="book-search")
            with Horizontal(id="book-columns"):
                yield OptionList(id="book-chapters")
                with VerticalScroll(id="book-body"):
                    yield Static(markup=False, id="book-chapter-title")
                    yield Markdown(id="book-content", open_links=False)
            yield Static("/ 검색 · Ctrl+U 검색 지우기 · Esc 닫기\n"
                         "Enter 검색→목차→본문 · Tab 영역 이동 · ↑↓ 또는 PgUp/PgDn 이동", id="book-hints")

    async def on_mount(self):
        self.query_one("#book-search").border_title = "제목·본문 검색"
        await self._filter("", self.initial_chapter)
        self.query_one("#book-chapters").focus()

    async def _filter(self, query, preferred=None):
        terms = normalize("NFC", query).casefold().split()
        matches = [key for key, text in self.search_text.items() if all(term in text for term in terms)]
        listing = self.query_one("#book-chapters", OptionList)
        if preferred is None and listing.highlighted_option:
            preferred = listing.highlighted_option.id
        listing.clear_options().add_options(Option(Text(self.chapters[key]["title"]), id=key) for key in matches)
        listing.border_title = f"목차 · {len(matches)}개 장"
        if matches:
            listing.highlighted = matches.index(preferred) if preferred in matches else 0
        else:
            await self._show_chapter("검색 결과가 없습니다.", "다른 검색어를 입력하거나 Ctrl+U로 전체 목차를 보세요.")

    async def _show_chapter(self, title, markdown):
        self.query_one("#book-chapter-title", Static).update(title)
        await self.query_one("#book-content", Markdown).update(markdown)
        self.query_one("#book-body", VerticalScroll).scroll_home(animate=False)

    def action_search(self):
        self.query_one("#book-search", Input).focus()

    def action_clear_search(self):
        field = self.query_one("#book-search", Input)
        field.value = ""
        field.focus()

    async def on_input_changed(self, event):
        event.stop()
        await self._filter(event.value)

    def on_input_submitted(self, event):
        event.stop()
        listing = self.query_one("#book-chapters", OptionList)
        if listing.option_count:
            listing.focus()

    async def on_option_list_option_highlighted(self, event):
        event.stop()
        if event.option is event.option_list.highlighted_option:
            chapter = self.chapters[event.option.id]
            await self._show_chapter(chapter["title"], chapter["markdown"])

    def on_option_list_option_selected(self, event):
        event.stop()
        self.query_one("#book-body").focus()

    def action_dismiss(self):
        self.dismiss()


class TrainingComparisonScreen(ModalScreen):
    CSS = """
    TrainingComparisonScreen { align: center middle; }
    #training-review { width: 98%; height: 94%; padding: 0 1; border: round $accent; background: $surface; }
    #training-review-title { height: 1; color: $accent; text-style: bold; }
    #training-review-summary { height: auto; color: $text-muted; }
    #training-questions { height: 6; }
    #training-keywords { height: auto; }
    #training-answers { height: 1fr; }
    .training-answer { width: 1fr; height: 1fr; padding: 0 1; background: $panel; }
    #training-panel-after { margin-left: 1; }
    .training-answer > Static { height: 1; color: $accent; text-style: bold; }
    .training-answer > VerticalScroll { height: 1fr; scrollbar-size-vertical: 1; }
    .training-answer > VerticalScroll:focus { border-left: tall $accent; }
    #training-review-hints { height: 1; color: $text-muted; }
    """

    def __init__(self, job, metrics):
        super().__init__()
        self.job, self.metrics = job, metrics

    def compose(self):
        metrics = dict(training_rows(self.metrics))
        model = self.job["configuration"]["model_id"]
        dataset = (self.job.get("dataset") or {}).get("dataset_id", "데이터셋 미기록")
        examples = self.metrics["eval_results"]
        first = examples[0]
        hits = f"키워드 적중 {metrics['키워드 적중']}  ·  " if "키워드 적중" in metrics else ""
        scope = "학습 예제 확인, 일반화 평가 아님" if hits else "학습에 쓰지 않은 검증 질문 · 자동 채점 없음"
        with Vertical(id="training-review"):
            yield Static(Text(f"학습 전후 비교 · {self.metrics['workload'].upper()} · {model}"), id="training-review-title")
            yield Static(Text(f"{hits}검증 손실 {metrics['검증 손실']}  ·  학습 루프 {metrics['학습 루프']}\n"
                              f"{dataset} · {scope}"), id="training-review-summary")
            yield OptionList(*(Option(Text(f"{i + 1}. {row['prompt']}"), id=str(i))
                               for i, row in enumerate(examples)), id="training-questions")
            yield Static(self.keywords(first), id="training-keywords")
            with Horizontal(id="training-answers"):
                for key, title in (("before", "학습 전 · 기본 모델"), ("after", "학습 후 · 어댑터 적용")):
                    with Vertical(classes="training-answer", id=f"training-panel-{key}"):
                        yield Static(title)
                        with VerticalScroll(id=f"training-{key}-scroll"):
                            yield Static(Text(first[key] or "응답 없음"), id=f"training-{key}")
            yield Static("↑↓ 문항 선택 · Tab 답변 스크롤 · Esc 닫기", id="training-review-hints")

    def on_mount(self):
        questions = self.query_one("#training-questions", OptionList)
        questions.highlighted = 0
        questions.focus()

    @staticmethod
    def keywords(row):
        if not row["expected_keywords"]:
            return Text("자동 채점 없음 · 두 답변을 직접 읽고 비교하세요")
        return Text("확인 키워드: " + ", ".join(row["expected_keywords"]))

    def on_option_list_option_highlighted(self, event):
        event.stop()
        row = self.metrics["eval_results"][event.option_index]
        self.query_one("#training-keywords", Static).update(self.keywords(row))
        for key in ("before", "after"):
            self.query_one(f"#training-{key}", Static).update(Text(row[key] or "응답 없음"))
            self.query_one(f"#training-{key}-scroll").scroll_home(animate=False)

    def on_option_list_option_selected(self, event):
        event.stop()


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
    #prompt-details { height: auto; padding: 0 1; background: $panel;
                      border-left: tall $accent 35%; scrollbar-size-vertical: 1; }
    #prompt-details:focus { border-left: tall $accent; }
    OptionList { border: round $accent 50%; padding: 0 1; background: $surface;
                 text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList.candidates { min-height: 3; }
    OptionList:focus { border: round $accent; }
    OptionList > .option-list--option-highlighted { background: $accent 22%; text-style: none; }
    OptionList:focus > .option-list--option-highlighted { background: $accent 30%; text-style: none; }
    Input { border: round $accent 50%; background: $surface; }
    Input:focus { border: round $accent; }
    MessageEditor { height: 5; border: round $accent 50%; background: $surface; }
    MessageEditor:focus { border: round $accent; }
    #model-controls { padding: 0 1; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    #hints { height: 1; padding: 0 2; background: $panel; color: $text-muted;
             text-wrap: nowrap; text-overflow: ellipsis; }
    """
    BINDINGS = [Binding("escape", "back", "뒤로", priority=True),
                Binding("f1", "guidebook", "가이드북", priority=True),
                Binding("ctrl+f", "model_filter", show=False, priority=True),
                Binding("f2", "hub_search", show=False, priority=True),
                Binding("f3", "model_settings", show=False, priority=True),
                Binding("ctrl+q", "quit", "종료", priority=True)]

    def __init__(self, api, host_id, agent_root=None, *, demo=False):
        super().__init__()
        self.api, self.host_id = api, host_id
        self.training_report_id = None
        self.waiting = None
        self.agent_root = Path(agent_root).resolve() if agent_root is not None else None
        self.cache_root = self.agent_root / "jobs" / "cache" if agent_root is not None else None
        self._hardware = None, None  # report id, fingerprint of its parts
        self.demo = demo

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
        if not self.demo:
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
    async def _wait(self, title, widget, hints, header=None, *, before=(), review=None):
        prompt = self.query_one("#prompt")
        footer = self.query_one("#hints", Static)
        self.waiting = asyncio.get_running_loop().create_future()
        children = [Static(title, id="question")]
        children.extend(before)
        if header:
            children.append(Static(Text(header, style=DIM), id="header"))
        if review is not None:
            children.append(VerticalScroll(Static(review), id="prompt-details"))
        children.append(widget)
        if isinstance(widget, CandidateList):
            detail = Static(Text("↑↓로 모델을 가리키면 상세 설정을 볼 수 있습니다.", style=DIM), id="candidate-detail")
            details = VerticalScroll(detail, id="prompt-details")
            details.display = bool(widget.option_count)
            children.append(details)
        await prompt.mount(*children)
        self._size_prompt(self.size.height)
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

    def _size_prompt(self, height):
        # Textual ignores relative max-heights while measuring an auto-height parent's children.
        for menu in self.query("#prompt > OptionList"):
            menu.styles.max_height = max(3, height * (28 if isinstance(menu, CandidateList) else 42) // 100)
        for detail in self.query("#prompt-details"):
            detail.styles.max_height = max(2, height * 18 // 100)

    def on_resize(self, event):
        self._size_prompt(event.size.height)

    async def choose(self, title, choices, header=None, *, review=None, preselect=True):
        widget = OptionList(id="choices")
        widget.add_options(Option(label, id=key) for key, label in choices)
        if preselect:
            widget.highlighted = 0
        return await self._wait(title, widget, HINT_REVIEW if review is not None else HINT_LIST, header, review=review)

    async def choose_candidate(self, title, candidates, workload, *, view=None, search_hub=False, tuned=None):
        kind = "training" if workload in TRAINING else "inference" if workload == "tune" else workload
        view = view or ModelFilter()
        cached_models = set()
        if self.cache_root is not None:
            try:
                inventory = await self.call(inspect_cache, self.cache_root)
            except PlanError:
                self.add(line("•", YELLOW, "모델 캐시", "캐시 상태를 확인하지 못했습니다"))
            else:
                cached_models = {(entry["name"], entry["version"]) for entry in inventory["entries"]
                                 if entry["kind"] == "model" and not entry["partial"]}
        picker = CandidateList(candidates, kind, view, group=search_hub, search_hub=search_hub,
                               cached_models=cached_models, tuned=tuned)
        controls = [Static(picker.controls(), id="model-controls"),
                    Input(view.text, placeholder="모델 이름 · 양자화 · 런타임 · 문맥 · 캐시", id="model-filter")
                    ] if search_hub or len(candidates) > 10 else []
        key = await self._wait(title, picker, HINT_REVIEW, CANDIDATE_HEADERS[kind], before=controls)
        return key if key is BACK or key is SEARCH_HUB else picker.candidates[key]

    def candidate_detail_text(self, candidate, *, cached=False, tuned=None):
        configuration = candidate["configuration"]
        rows = [
            ("모델", model_name(candidate)),
            ("학습 방식", f"{configuration['workload'].upper()} · {candidate['runtime']['backend']} · {configuration['quantization']}"),
            (training_recipe_label(candidate), training_summary(configuration)),
            ("예상 메모리", gib(candidate["estimated_memory_bytes"])),
        ] if configuration.get("training") else candidate_details(candidate)
        if configuration.get("training") and borrowed_recipe(candidate):
            rows.append(("근거 범위", BORROWED_NOTE))
        elif configuration.get("training") and (candidate.get("evidence") or {}).get("memory_basis") == "fitted":
            rows.append(("근거 범위", FITTED_NOTE))
        if cached:
            rows.insert(1, ("캐시", "이 PC에 모델 파일 있음 · 런타임·초안 파일은 별도"))
        if tuned:
            rows.insert(1, ("자동 튜닝", f"{purpose_label(tuned['purpose'])} 질문 기준 · {tuned_text(tuned)}"
                                         " · 대화를 시작하면 이 설정을 씁니다"))
        text = Text()
        for label, value in rows:
            text.append(f"{label}: ", style=BLUE)
            text.append(f"{value}\n", style=TEXT)
        return text

    def on_option_list_option_highlighted(self, event):
        picker = self._current_picker()
        detail = self.query("#candidate-detail")
        if picker is event.option_list and detail and event.option.id in picker.candidates:
            key = event.option.id
            detail.first().update(self.candidate_detail_text(picker.candidates[key], cached=key in picker.cached,
                                                             tuned=picker.tuned.get(key)))
            self.call_after_refresh(self.query_one("#prompt-details").scroll_home, animate=False)

    async def ask(self, title, value="", placeholder="", hints=HINT_INPUT, *, header=None):
        widget = Input(value, placeholder=placeholder, id="answer")
        return await self._wait(title, widget, hints, header)

    async def ask_message(self, title, draft="", *, purpose, header=None):
        example = PROMPT_EXAMPLES[purpose]
        label = next(name for key, name, _ in PURPOSES if key == purpose)
        editor = MessageEditor(draft, limit=FIRST_MESSAGE_MAX_CHARS, id="answer", example=example,
                               placeholder=f"예: {example}")
        result = await self._wait(f"{title} · {label}", editor, HINT_MESSAGE, header)
        return result, editor.text

    def _current_picker(self):
        if not isinstance(self.screen, GuidebookScreen):
            options = self.query("#choices")
            if options and isinstance(options.first(), CandidateList):
                return options.first()
        return None

    def action_model_filter(self):
        field = self.query("#model-filter")
        if self._current_picker() is not None and field:
            field.first().focus()

    def action_hub_search(self):
        picker = self._current_picker()
        if picker is not None and picker.search_hub:
            self.answer(SEARCH_HUB)

    def action_model_settings(self):
        picker = self._current_picker()
        if picker is not None and picker.group:
            picker.view.all_settings = not picker.view.all_settings
            self._update_picker(picker)

    def _update_picker(self, picker):
        picker.refilter()
        self.query_one("#model-controls", Static).update(picker.controls())
        detail = self.query("#candidate-detail")
        if detail:
            detail.first().update(Text("↑↓로 모델을 가리키면 상세 설정을 볼 수 있습니다.", style=DIM))
            self.query_one("#prompt-details").display = bool(picker.option_count)

    def on_input_changed(self, event):
        picker = self._current_picker()
        if picker is not None and event.input.id == "model-filter" and event.value != picker.view.text:
            picker.view.text = event.value
            self._update_picker(picker)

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
        elif event.input.id == "model-filter":
            picker = self._current_picker()
            if picker is not None and picker.option_count:
                picker.focus()
                picker.highlighted = 0

    def on_message_editor_submitted(self, event):
        answer = self.query("#answer")
        if not answer or answer.first() is not event.editor:
            return
        if len(event.value) > event.editor.limit:
            self.query_one("#hints", Static).update(
                f"최대 {event.editor.limit:,}자 · 입력 {len(event.value):,}자 · 지워지지 않았습니다")
            return
        if "\0" in event.value:
            self.query_one("#hints", Static).update("붙여넣기에 NUL 문자가 포함되어 있습니다 · 제거 후 보내세요")
            return
        self.answer(event.value)

    def on_message_editor_attach_requested(self, event):
        editor = event.editor

        def attach(path):
            if path:
                block, note = attachment(local_path(path), editor.limit - len(editor.text))
                if block:
                    editor.replace(block, *editor.selection, maintain_selection_offset=False)
                self.query_one("#hints", Static).update(note)
            editor.focus()

        self.push_screen(FileScreen(), attach)

    def action_back(self):
        if isinstance(self.screen, (GuidebookScreen, TrainingComparisonScreen, FileScreen)):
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
        prompts = self.screen.query("#choices, #answer")
        widget = prompts.first() if prompts else None
        chapter = "start"
        if isinstance(widget, CandidateList):
            chapter = "recommendation"
        elif isinstance(widget, MessageEditor):
            chapter = "chat"
        self.push_screen(GuidebookScreen(book, chapter), self._guide_closed)

    def _guide_closed(self, _result=None):
        prompt = self.query("#choices, #answer")
        if prompt and self.focused is None:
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
        elif isinstance(widget, MessageEditor):
            if event.key == "enter":
                event.stop()
                widget.action_submit()
            elif event.key in {"shift+enter", "ctrl+j"}:
                event.stop()
                widget.action_newline()
            elif event.key == "f4" and widget.example:
                event.stop()
                widget.action_insert_example()
            elif event.is_printable:
                event.stop()
                widget.replace(event.character, *widget.selection, maintain_selection_offset=False)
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
        choices = [
            ("quick", option("기본 설정으로 대화", "모델만 고르면 시작 · 용도 선택이나 속도 측정 없음")),
            ("new", option("모델 사용 시작", "대화 · 구동 확인 · 자동 튜닝 · 내 데이터로 학습")),
            ("history", option("내 모델·이력", "같은 모델 다시 사용 · 대화 이어가기 · 학습한 어댑터로 대화")),
            ("card", option("모델 카드로 실행", "Hugging Face 주소로 이 PC의 실행 방법 확인·비교")),
            ("guidebook", option("한국어 가이드북", "모델 선택 없이 읽기 · 대화 중에도 F1")),
            ("cache", option("캐시 관리", "모델·런타임 다운로드 파일 용량 확인·선택 삭제")),
            ("diagnose", option("하드웨어 재진단", "장비나 가용 메모리가 달라졌을 때 진단 갱신")),
            ("quit", option("종료"))]
        demo = self.demo
        while True:
            choice = "demo" if demo else await self.choose(
                "메뉴", choices, "모델은 목록에서 직접 선택합니다. 설치와 실행은 동의 후에만 시작합니다.")
            demo = False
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
                elif choice in ("diagnose", "demo"):
                    if await self.diagnose() is not None:
                        availability = await self.workload_availability()
                        if choice == "demo" and availability is not None:
                            await self.new_job(availability=availability, from_diagnosis=True)
                elif choice == "card":
                    await self.from_model_card()
                elif choice in ("quick", "new"):
                    await self.new_job(quick=choice == "quick")
            except (OwnerApiError, PlanError, OSError) as error:
                for spinner in self.query(Spinner):
                    if spinner.final is None:
                        spinner.finish(False, "상태 확인 중단 · 실제 작업 상태는 작업 이력에서 확인하세요")
                self.add(line("✗", RED, "오류", str(error)))

    async def diagnose(self):
        # The agent deliberately does not claim diagnostics while its job worker is busy.
        while job := next((item for item in await self._host_jobs() if item["status"] == "running"), None):
            is_chat = (job.get("input") or {}).get("mode") == "chat"
            model = job["configuration"]["model_id"]
            choices = [("chat", option("대화 이어가기", "대화 화면에서 Esc로 끝내면 진단을 시작합니다"))] if is_chat else []
            choices.append(("back", option("뒤로", "현재 작업은 계속 실행")))
            detail = "대화가 끝날 때까지 새 진단이 시작되지 않습니다." if is_chat else "작업이 끝난 뒤 다시 진단하세요."
            if await self.choose("하드웨어 진단 대기", choices, f"{model} 실행 중 · {detail}") != "chat":
                return None
            await self.converse(job["job_id"])

        self.workers.cancel_group(self, "training")
        self.set_training_status(None)
        await self.query("#transcript > .diagnosis, #transcript > .availability").remove()
        spinner = self.running("진단", "이 PC의 실행기 연결을 기다리는 중")
        spinner.add_class("diagnosis")
        footer = self.query_one("#hints", Static)
        footer.update("Esc 진단 요청 취소 · F1 가이드북")
        cancel = self.waiting = asyncio.get_running_loop().create_future()

        async def paused():
            await asyncio.wait({cancel}, timeout=POLL)
            return cancel.done()

        try:
            deadline = time.monotonic() + 120
            while (await self.call(self.api.get, f"/hosts/{self.host_id}"))["connection"] != "online":
                if time.monotonic() > deadline:
                    spinner.finish(False, "실행기에 연결되지 않았습니다 · 실행기를 다시 열고 PC 연결을 확인하세요")
                    return None
                if await paused():
                    spinner.finish(False, "진단 대기를 중단했습니다")
                    return None
            if cancel.done():
                spinner.finish(False, "진단 대기를 중단했습니다")
                return None
            path = f"/hosts/{self.host_id}/diagnostics"
            diagnostic = await self.call(self.api.post, path)
            path += f"/{diagnostic['diagnostic_id']}"
            deadline = time.monotonic() + 180
            while diagnostic["status"] in ("queued", "running"):
                running = diagnostic["status"] == "running"
                spinner.set_detail("CPU·RAM·GPU·런타임을 확인하는 중" if running else "실행기가 진단을 시작하기를 기다리는 중")
                timed_out = time.monotonic() > deadline
                if timed_out or await paused():
                    await self.call(self.api.post, path + "/cancel")
                    spinner.finish(False, "시간 초과로 진단 요청을 취소했습니다" if timed_out else "진단 요청을 취소했습니다")
                    return None
                diagnostic = await self.call(self.api.get, path)
            if cancel.done():
                spinner.finish(False, "진단 대기를 중단했습니다")
                return None
            if diagnostic["status"] != "succeeded":
                spinner.finish(False, f"진단에 실패했습니다 ({diagnostic.get('error_code') or diagnostic['status']})")
                return None
            report = (await self.call(self.api.get, f"/hosts/{self.host_id}/capabilities/{diagnostic['report_id']}"))["report"]
            rows = dict(report_rows(report))
            spinner.finish(True, rows.pop("운영체제"))
            rows.pop("실행 환경")
            self.add(table(rows.items(), key_style=BLUE), "gap diagnosis")
            return diagnostic["report_id"]
        finally:
            self.waiting = None
            footer.update(HINT_BUSY)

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
        await self.query("#transcript > .availability").remove()
        try:
            spinner, availability = await self.with_fresh_report(
                "사용 범위", "현재 장비의 학습 지원·메모리 근거를 확인하는 중", self.get_availability, checks_training=True)
        except OwnerApiError:
            self.set_training_status(None)
            raise
        if availability is None:
            return None
        spinner.add_class("availability")
        agent = availability["local_agent"]
        spinner.finish(True, ("실행기 연결됨" if agent["connected"] else "실행기 미연결") + " · 최근 진단 기준")
        self.set_training_status(availability)
        training = availability["training"]
        for kind, label in TRAINING_LABELS:
            if not training[kind]["available"]:
                self.add(line("•", DIM, f"{label} 학습", training[kind]["detail"]), "availability")
        if agent["local_tools"]:
            self.add(line("•", DIM, "프로젝트 작업", "연결됨"), "gap availability")
        else:
            self.add(line("•", DIM, "파일 사용", "대화 중 F5로 텍스트 파일 내용을 첨부합니다 · 모델이 PC의 파일을 직접 열거나 "
                          "명령을 실행하지는 않습니다"), "gap availability")
        return availability

    def show_candidate(self, candidate):
        configuration = candidate["configuration"]
        draft = (candidate.get("speculative") or {}).get("draft_model_id")
        length = (f"{training_recipe_label(candidate)} · 시퀀스 {configuration['training']['max_seq_length']:,}" if configuration.get("training")
                  else f"문맥 {configuration['context_length']:,}")
        self.add(line("✓", GREEN, "모델", f"{model_name(candidate)} · {candidate['runtime']['backend']} · "
                      f"{configuration['quantization']} · {length} · 예상 "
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
            self.add(line("•", YELLOW, "다시 사용", "현재 실행기에서 대화를 시작할 수 없습니다 · PC 연결과 진단을 확인하세요"))
            return
        dataset = original["input"].get("dataset") if workload in TRAINING else None
        if workload in TRAINING:
            if not availability["local_agent"]["connected"]:
                return
            if dataset not in await self.call(training_datasets, self.api):
                self.add(line("✗", RED, "다시 학습", "이전 데이터셋 revision이 활성 목록에 없습니다. 다른 데이터로 바꾸지 않았습니다."))
                return
        draft, question = "", None
        purpose = original["input"].get("purpose", "chat")
        purpose = "chat" if purpose == "chat_ko" else purpose
        priority = "memory" if workload in TRAINING else original["input"]["priority"]
        while True:
            recommendation = await self.recommend(workload, priority, purpose, live_search=False, dataset=dataset)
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
                candidate = await self.choose_candidate("같은 모델의 현재 지원 설정", matches, workload)
                if candidate is BACK:
                    return
            self.show_candidate(candidate)
            self.add(line("•", DIM, "다시 사용", "캐시가 있으면 검증 후 재사용합니다. 새 계획과 새 동의 후에만 모델을 시작합니다."))
            while True:
                if workload == "chat":
                    question, draft = await self.ask_message("새 대화의 첫 메시지", draft, purpose=purpose,
                                                             header=model_name(candidate))
                    if question is BACK:
                        return
                outcome = await self.plan_and_run(workload, recommendation, candidate, question, reuse=True,
                                                  purpose=purpose)
                if outcome != "edit":
                    break
            if outcome != "stale":
                return

    async def adapter_chat(self, job):
        """Chat on a training job's own model snapshot with its adapter attached; a new plan and consent as always."""
        availability = await self.workload_availability()
        if availability is None:
            return
        if not availability["local_agent"]["model_chat"]:
            self.add(line("•", YELLOW, "어댑터 대화", "현재 실행기에서 대화를 시작할 수 없습니다 · PC 연결과 진단을 확인하세요"))
            return
        draft = ""
        while True:
            recommendation = await self.recommend("chat", "memory", "chat", live_search=False)
            if recommendation is None:
                return
            candidate = next((item for item in recommendation["candidates"]
                              if same_model(job["configuration"], item) and item["runtime"]["backend"] == "mlx"), None)
            if candidate is None:
                self.add(line("✗", RED, "어댑터 대화", "어댑터를 학습한 모델의 같은 revision·양자화를 지금 대화에 쓸 수 없습니다. "
                              "다른 모델에는 붙이지 않습니다."), "gap")
                return
            self.show_candidate(candidate)
            while True:
                question, draft = await self.ask_message("어댑터와 대화 · 첫 메시지", draft, purpose="chat",
                                                         header=f"{model_name(candidate)} + 학습한 어댑터")
                if question is BACK:
                    return
                outcome = await self.plan_and_run("chat", recommendation, candidate, question, reuse=True, adapter=job)
                if outcome != "edit":
                    break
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
            choices = [(item["entry_id"], option(
                f"{cache_size(item['size_bytes'])} · {KIND_KO[item['kind']]}",
                fit(item["name"], 40) + (" · 부분 다운로드" if item["partial"] else ""), width=22)) for item in entries]
            if not inventory["busy"]:
                choices.append(("all", option("전체 다운로드 캐시 삭제", "설정·사용 이력·학습 어댑터는 보존")))
            choices += [("refresh", option("새로고침")), ("done", option("메뉴로"))]
            selected = await self.choose(f"캐시 관리 · {len(entries)}개 · {cache_size(inventory['size_bytes'])}", choices,
                                         "사용 중에는 삭제할 수 없습니다." if inventory["busy"] else "항목을 고르면 삭제 전에 이름·버전·용량을 확인합니다.")
            if selected is BACK or selected == "done":
                return
            if selected == "refresh":
                continue
            if inventory["busy"]:
                self.add(line("•", YELLOW, "삭제 잠김", "캐시를 사용 중이거나 프로세스 종료가 아직 확인되지 않았습니다"))
                continue
            selection = entries if selected == "all" else [item for item in entries if item["entry_id"] == selected]
            amount = cache_size(sum(item["size_bytes"] for item in selection))
            review = table([(item["name"], f"{item['version'] or 'revision 미확인'} · {cache_size(item['size_bytes'])}")
                            for item in selection])
            confirm = await self.choose("선택한 다운로드 캐시를 삭제할까요?", [
                ("cancel", option("취소")), ("delete", option("삭제", "설정·이력·어댑터는 유지"))],
                f"{len(selection)}개 · {amount} · 다음 실행 시 필요한 파일을 다시 받습니다.", review=review)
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

    async def from_model_card(self):
        availability = await self.workload_availability()
        if not availability:
            return
        agent = availability["local_agent"]
        leased_chat = agent["connected"] and agent["model_chat"]
        stored = await self.call(self.api.get, f"/hosts/{self.host_id}/capabilities/{availability['report_id']}")
        platform = card_choices.platform_for(stored["report"])
        if platform is None:
            self.add(line("•", YELLOW, "모델 카드", "Apple Silicon Mac 또는 전용 NVIDIA VRAM을 확인한 x86_64 Linux·WSL2에서 "
                          "카드 경로를 비교합니다. GB10/Spark의 공유 메모리는 전용 VRAM이 아닙니다. 일반 모델 사용은 별도 메뉴입니다."))
            return
        if not leased_chat and platform != "nvidia":
            self.add(line("•", YELLOW, "모델 카드", "대화 실행기를 연결한 뒤 다시 시도하세요."))
            return
        address = await self.ask("Hugging Face 모델 카드", placeholder="예: Qwen/Qwen3-8B",
                                 header="공개 모델 주소나 게시자/모델 이름을 입력하세요. 카드의 명령은 실행하지 않습니다.")
        if address is BACK or not address:
            return
        spinner = self.running("모델 카드", "카드 출처와 고정 버전을 확인하는 중")
        try:
            card = await self.call(model_card.read_card, address)
        except ValueError as error:
            spinner.finish(False, str(error))
            return
        spinner.finish(True, f"{card['repo']} · {card['revision'][:12]}")
        for engine in card["engines"]:
            kind = {"standard": "카드에 언급", "custom": "별도 빌드", "settings": "제작자 설정"}[engine["kind"]]
            self.add(line("•", BLUE, kind, f"{engine['name']} · {engine['detail']} · {engine['source']}"))
        if not leased_chat:
            # A local owner trial is not a leased chat; it has its own admission and hardware checks.
            self.add(line("•", YELLOW, "llama.cpp 작업 제외", "서버 작업 실행기가 연결되지 않았습니다."))
            local = await self.preview_local_vllm(card, 4096, availability["report_id"], stored["report"])
            if local:
                kind = "대체 파일" if local.alternative else "요청 모델"
                if await self.choose("모델 카드 · 실행 방법", [
                        ("run", option(card_choices.route_name(local), kind + " · Compass 로컬 시험")),
                        ("back", option("메뉴로"))], card["url"]) == "run":
                    await self.local_vllm_chat(replace(local, sampling=sampling_of({})[0]))
            return
        rec = await self.recommend("chat", "speed", "chat", live_search=False, allow_empty=True)
        if rec is None:
            return
        resolved_for, resolved, profile_plans, local = None, None, {}, None
        while True:
            spinner = self.running("호환성", "선택한 모델과 같은 출처인 실행 후보를 확인하는 중")
            if resolved_for is not rec:
                if platform == "nvidia":
                    resolved = await asyncio.to_thread(model_card.resolve_candidates, card, rec["candidates"], platform=platform)
                    eligible = resolved["matches"] + resolved["alternatives"]
                    context = next((c["configuration"]["context_length"] for c in eligible
                                    if c["runtime"]["backend"] == "cuda" and 512 <= c["configuration"]["context_length"] <= 8192), 4096)
                    report_id = rec["input"]["report_id"]
                    report = stored if report_id == availability["report_id"] else await self.call(
                        self.api.get, f"/hosts/{self.host_id}/capabilities/{report_id}")
                    local = await self.preview_local_vllm(card, context, report_id, report["report"])
                    if local:
                        pair = next((c for c in eligible if card_choices.comparable(local, c)), {})
                        local = replace(local, sampling=sampling_of(pair)[0])
                else:
                    resolved = await self.call(model_card.resolve_candidates, card, rec["candidates"])
                resolved_for, profile_plans = rec, {}
            matches, alternatives = resolved["matches"], resolved["alternatives"]
            spinner.finish(bool(matches or alternatives or local), "모델·양자화와 이 PC의 실행 조건을 대조했습니다")
            unique = {}
            for candidate in matches + alternatives:
                unique.setdefault(card_choices.choice_key(candidate), candidate)
            pool = list(unique.values())
            # Build identity is shared only within the same server-admitted runtime profile.
            if any(e["kind"] == "custom" for e in card["engines"]):
                for c in pool:
                    profile = c["runtime"]["profile_id"]
                    if profile not in profile_plans:
                        # A plan identifies the approved release without installing it.
                        try:
                            plan = await self._tune_plan(rec, {"candidate": c, "mode": "off"})
                        except OwnerApiError:
                            plan = None  # A name alone never verifies a fork.
                        profile_plans[profile] = c, plan

            def guidance(c):
                representative, plan = profile_plans.get(c["runtime"]["profile_id"], (c, None))
                return [e for e in card["engines"] if model_card.engine_matches(e, representative, plan)]

            def engine_key(e):
                return e["name"] + (" · " + e["implementation_url"] if e.get("implementation_url") else "")

            admitted_names = {engine_key(e) for c in pool for e in guidance(c) if e["kind"] == "custom"}
            if local:
                matched = model_card.vllm_card_guidance(card, local.plan)
                # A stock name also appears on commands with unapproved flags or a different build.
                rejected = {engine_key(e) for e in card["engines"] if e["backend"] == "vllm" and e not in matched}
                admitted_names.update({engine_key(e) for e in matched} - rejected)
            for item in resolved["blocked"]:
                if item["name"] not in admitted_names:
                    self.add(line("•", YELLOW, item["name"], item["reason"]))
            for note in resolved["notes"]:
                self.add(line("•", DIM, "작업 후보 판정" if platform == "nvidia" else "판정", note))
            for exclusion in rec.get("exclusions", []):
                if (exclusion.get("repo") or "").casefold() == card["repo"].casefold():
                    self.add(line("•", YELLOW, exclusion.get("backend") or "제외",
                                  exclusion.get("detail") or REASON_KO.get(exclusion["reason"], exclusion["reason"])))
            if not matches and not (local and not local.alternative):
                self.add(line("•", YELLOW, "요청 파일", "현재 목록에는 이 파일 그대로 쓸 수 있는 조합이 없습니다."))
            if local:
                if local.sole_device != local.plan["device_id"]:
                    self.add(line("•", YELLOW, "엔진 비교 제외", "llama.cpp CUDA0와 같은 단일 NVIDIA 장치임을 "
                                  "확인할 수 없습니다. 승인된 경로는 각각 따로 사용할 수 있습니다."))
                pool.append(local)
            path = (card_choices.preference_path(self.agent_root, self.host_id, card) if self.agent_root else None)
            remembered = card_choices.saved_choice(path, pool)
            ordered = ([remembered] if remembered else []) + [c for c in pool if c is not remembered]
            suggested = (matches or alternatives or [None])[0]
            choices = []
            for index, c in enumerate(ordered):
                is_local = isinstance(c, LocalVllm)
                alt = c.alternative if is_local else c in alternatives
                labels = ["대체 파일" if alt else "요청 모델"]
                if is_local:
                    labels.append("Compass 로컬 시험 · 공식 이미지")
                if c is suggested:
                    labels.append("Compass 추천")
                if c is remembered:
                    labels.append("내 기본값")
                for e in model_card.vllm_card_guidance(card, c.plan) if is_local else guidance(c):
                    label = ("카드 빌드 일치" if e["kind"] == "custom" else "카드에도 안내")
                    if label not in labels:
                        labels.append(label)
                labels.append(card_choices.route_model(c))
                choices.append((str(index), option(card_choices.route_name(c), " · ".join(labels))))
            if not rec["input"].get("live_search"):
                choices.append(("search", option("Hub에서 더 찾기", "이 모델 이름으로 허용된 게시자의 배포 파일 검색")))
            choices.append(("back", option("메뉴로")))
            selected = await self.choose("모델 카드 · 실행 방법", choices, card["url"])
            if selected is BACK or selected == "back":
                return
            if selected == "search":
                fresh = await self.recommend("chat", "speed", "chat", live_search=True,
                                             card_repo=card["repo"], allow_empty=True)
                if fresh is None:
                    return
                rec = fresh
                continue
            first = ordered[int(selected)]
            others = [c for c in ordered if card_choices.comparable(first, c)]
            actions = [("run", option("이 설정으로 대화", "계획을 확인한 뒤 실행"))]
            if others:
                actions.append(("compare", option("다른 엔진과 비교", "같은 문맥과 질문으로 차례로 실행")))
            actions.append(("back", option("다른 설정 보기")))
            prefix = "대체 파일 · " if first in alternatives or isinstance(first, LocalVllm) and first.alternative else ""
            if not isinstance(first, LocalVllm):
                self.show_candidate(first)
            action = await self.choose("이 실행 방법을 사용할까요?", actions, prefix + card_choices.route_name(first))
            if action is BACK or action == "back":
                continue
            if action == "compare":
                second = await self.choose("비교할 상대 엔진", [
                    (str(i), option(card_choices.route_name(c), card_choices.route_model(c)
                                    + (" · 대체 파일" if c in alternatives or isinstance(c, LocalVllm) and c.alternative else "")))
                    for i, c in enumerate(others)])
                if second is BACK:
                    continue
                outcome = await self.compare_card_routes(rec, [first, others[int(second)]], path, card)
                if outcome is None:
                    return
                rec, first = outcome
            if isinstance(first, LocalVllm):
                await self.local_vllm_chat(first)
                return
            draft = ""
            while True:
                question, draft = await self.ask_message("첫 질문", draft, purpose="chat", header=card_choices.route_name(first))
                if question is BACK:
                    break
                mode = "off" if action == "compare" or first is remembered else "default"
                result = await self.plan_and_run("chat", rec, first, question, reuse=True, speculative=mode)
                if result == "edit":
                    continue
                if result == "stale":
                    self.add(line("•", YELLOW, "모델 카드", "진단이 만료됐습니다. 카드를 다시 열어 호환성을 확인하세요."))
                return

    def local_vllm_plan(self, repo, revision, context, report_id):
        tui_vllm.require_owner(self.agent_root, self.api, self.host_id)
        plan = self.api.post(f"/hosts/{self.host_id}/card-routes/vllm", {
            "repo": repo, "revision": revision, "context_length": context, "report_id": report_id}, 60)
        if (plan["repo"], plan["revision"], plan["context_length"]) != (repo, revision, context):
            raise OwnerApiError("요청한 원본·고정 버전·문맥과 다른 응답입니다.")
        return plan

    async def preview_local_vllm(self, card, context, report_id, report):
        try:
            tui_vllm.require_owner(self.agent_root, self.api, self.host_id)
            repo, sha, alternative = await self.call(model_card.vllm_source, card)
            plan = await self.call(self.local_vllm_plan, repo, sha, context, report_id)
            requested = card.get("file")
            alternative |= bool(requested and not any(f["path"] == requested for f in plan["files"]))
            native = {"BF16": "bfloat16", "F16": "float16"}.get(card.get("quantization"))
            alternative |= native is not None and plan["precision"] != native
            return LocalVllm(plan, alternative, card_choices.sole_cuda_device(report))
        except (OSError, ValueError, OwnerApiError) as error:
            self.add(line("•", YELLOW, "로컬 vLLM 제외", f"{error} · 승인된 GGUF 경로는 독립적으로 선택할 수 있습니다."))
            return None

    async def inspect_local_vllm(self, route):
        tui_vllm.require_owner(self.agent_root, self.api, self.host_id)
        try:
            return await asyncio.to_thread(tui_vllm.card_vllm.inspect_trial, route.plan, agent_root=self.agent_root)
        except (OSError, RuntimeError, ValueError) as error:
            self.add(line("•", YELLOW, "로컬 vLLM 준비 필요", f"{error} · Docker·NVIDIA 드라이버·컨테이너 GPU 지원을 "
                          "확인한 뒤 다시 시도하세요. 시스템 소프트웨어는 자동 설치하지 않습니다."))
            return None

    async def local_vllm_chat(self, route):
        inspected = await self.inspect_local_vllm(route)
        if inspected is None:
            return
        plan = route.plan
        limit = min(CHAT_MAX_TOKENS, plan["context_length"] // 4)
        question, _ = await self.ask_message("첫 질문", purpose="chat", header=card_choices.route_name(route))
        if question is BACK or not question.strip():
            return
        confirm = await self.choose("이 PC에서 vLLM을 실행할까요?", [
            ("no", option("취소")), ("yes", option("동의하고 로컬 대화 시작"))],
            f"서버 작업이 아닌 이 PC의 로컬 시험 · 답변당 최대 {limit}토큰 · Esc로 종료",
            review=table(tui_vllm.review_rows(plan, inspected) + [("샘플링", f"{route.sampling} · seed 1")]),
            preselect=False)
        if confirm == "yes":
            await self.run_local_vllm(route, limit, inspected, question=question)

    async def run_local_vllm(self, route, limit, inspected, *, question=None):
        """Same multi-turn history and reply cap as the leased comparison; stop and release before returning."""
        reviewed = route.plan
        spinner, fresh = await self.with_fresh_report(
            "로컬 vLLM", "현재 보고서와 검토한 이미지·가중치·장치를 다시 확인하는 중",
            lambda report_id: self.local_vllm_plan(reviewed["repo"], reviewed["revision"],
                                                   reviewed["context_length"], report_id))
        if fresh is None:
            return None
        if tui_vllm.binding(fresh) != tui_vllm.binding(reviewed):
            spinner.finish(False, "계획이 바뀌었습니다. 카드를 다시 열어 새 계획을 확인하세요.")
            return None
        spinner.set_detail("파일 검증·컨테이너 준비 중 · Esc 중단")
        hints = self.query_one("#hints", Static)
        stop_hint = "Esc 로컬 vLLM 중단 · Ctrl+Q 종료"
        hints.update(stop_hint)
        benchmark = question is None
        prompts = TUNE_PROMPTS["chat"]
        history, measured = [], []
        try:
            async with tui_vllm.session(self, fresh, limit, inspected, route.sampling) as (trial, cancel):
                index = 0
                while True:
                    text = prompts[index] if benchmark else question
                    history.append({"role": "user", "content": text})
                    spinner.set_detail(("준비 질문" if index == 0 else f"측정 질문 {index}/3") if benchmark else "답변 생성 중")
                    reply = await tui_vllm.interruptible(self, cancel, trial.chat, history)
                    history.append({"role": "assistant", "content": reply["text"]})
                    index += 1
                    if benchmark:
                        if index > 1:
                            measured.append(reply)
                        if index == len(prompts):
                            break
                    else:
                        self.add(Text("나 › " + question, style=BLUE))
                        self.add(Text("vLLM › " + reply["text"], style=TEXT))
                        question, _ = await self.ask_message("다음 질문", purpose="chat", header="Esc · 이 PC의 컨테이너 종료")
                        if question is BACK or not question.strip():
                            break
                        hints.update(stop_hint)
                cleanup = trial.cleanup_preview
            spinner.finish(True, "로컬 컨테이너 종료")
        except tui_vllm.TrialStopped:
            spinner.finish(False, "사용자가 중단했습니다 · 다음 설정을 시작하지 않습니다.")
            return None
        except (OwnerApiError, RuntimeError, OSError, ValueError) as error:
            spinner.finish(False, f"로컬 실행 중단 · {error}")
            return None
        finally:
            hints.update(HINT_BUSY)
        if not benchmark:
            return None
        def median(field, scale=1):
            values = [r.get(field) for r in measured]
            if len(values) == 3 and all(type(v) in (int, float) and v >= 0 for v in values):
                return statistics.median(values) * scale
            return None
        return {"variant": {"candidate": route}, "complete": True, "speed": median("generation_tokens_per_second"),
                "prompt_speed": median("prompt_tokens_per_second"), "first_content_ms": median("first_content_seconds", 1000),
                "cleanup": cleanup}

    async def compare_card_routes(self, recommendation, candidates, path, card):
        runs = [{"engine": "vllm" if isinstance(c, LocalVllm) else c["runtime"]["backend"],
                 "candidate": c, "draft": False, "mode": "off"} for c in candidates]
        plans = []
        review = []
        local_download = 0
        for variant in runs:
            c = variant["candidate"]
            if isinstance(c, LocalVllm):
                inspected = await self.inspect_local_vllm(c)
                if inspected is None:
                    return None
                local_download = inspected["download_bytes"]
                variant["inspection"] = inspected
                review.extend([Text(card_choices.route_name(c), style=BLUE), table(tui_vllm.review_rows(c.plan, inspected))])
                continue
            plan = await self._tune_plan(recommendation, variant)
            variant["reviewed_changes"] = plan["changes"]
            plans.append(plan)
            label = card_choices.route_name(c)
            evidence = [e["name"] for e in card["engines"] if model_card.engine_matches(e, c, plan)]
            review.append(Text(f"{label} · {c['configuration']['model_id']}" +
                               (f" · 카드: {', '.join(evidence)}" if evidence else ""), style=BLUE))
            review.append(table([(KIND_KO.get(kind, kind), f"{name} · {size}") for kind, name, size, _ in plan_rows(plan)]))
        for variant in runs:
            route = variant["candidate"]
            if isinstance(route, LocalVllm):
                # Use the very same lease-model receipt as chat_session, not settings copied from the card.
                model = next((ch["model"] for ch in plans[0]["changes"] if ch.get("model")), {})
                sampling, _ = sampling_of(model)
                variant["candidate"] = replace(route, sampling=sampling)
                review.append(Text(f"두 구성에 같은 샘플링 전달 · {sampling} · seed 1", style=TEXT))
        before = None
        if self.cache_root:
            try:
                before = await self.call(snapshot_comparison_cache, self.cache_root)
            except (OSError, PlanError):
                self.add(line("•", YELLOW, "캐시", "기존 파일을 구별하지 못해 비교 후 삭제는 제공하지 않습니다."))
        cost = comparison_download_bytes(before, *plans) if before is not None else None
        review.append(Text("추가 다운로드 상한: " + (cache_size(cost + local_download) if cost is not None else "확인 불가"), style=TEXT))
        confirmed = await self.choose("두 실행 구성을 비교할까요?", [
            ("no", option("취소")), ("yes", option("동의하고 두 설정 측정"))],
            "초안 없이 같은 질문 순서·문맥·답변 한도(128토큰)로 한 설정씩 실행합니다. 준비 1개, 측정 3개. "
            "각자의 답변 이력을 이어갑니다. 파일·정밀도·템플릿·사고 모드·엔진 구현이 달라질 수 있어 엔진만의 비교가 아닙니다.",
            review=Group(*review))
        if confirmed != "yes":
            return None
        state = {"recommendation": recommendation, "purpose": "chat",
                 "card_repo": card["repo"], "local_route": next((c for c in candidates if isinstance(c, LocalVllm)), None),
                 "runs": [v for v in runs if not isinstance(v["candidate"], LocalVllm)]}
        results = []
        for index, variant in enumerate(runs, 1):
            if isinstance(variant["candidate"], LocalVllm):
                result = await self.run_local_vllm(variant["candidate"], TUNE_MAX_TOKENS, variant["inspection"])
            else:
                result = await self._tune_session(state, variant, f"엔진 비교 {index}/2")
            if result is None or not result["complete"]:
                self.add(line("•", YELLOW, "비교 미완료", "기본값과 캐시를 바꾸지 않았습니다."))
                return None
            results.append(result)
        rows = []
        for result in results:
            c = result["variant"]["candidate"]
            prompt = result["prompt_speed"]
            latency = result["first_content_ms"]
            memory = c.plan.get("estimated_vram_bytes") if isinstance(c, LocalVllm) else c.get("estimated_memory_bytes")
            speed = result["speed"] if isinstance(c, LocalVllm) or len(result["rates"]) == 3 else None
            rows.append((card_choices.route_name(c),
                         "생성 " + (f"{speed:.1f} tok/s" if speed else "미보고") +
                         " · 입력 " + (f"{prompt:.1f} tok/s" if prompt else "미보고")
                         + " · 첫 출력 " + (f"{latency / 1000:.2f}초" if latency is not None else "미보고")
                         + f" · 예상 메모리 {gib(memory)} · 피크 미보고"))
        winner = await self.choose("어느 설정을 사용할까요?", [
            (str(i), option(label, "이 카드의 기본값으로 선택" if path else "이번 실행에 사용"))
            for i, (label, _) in enumerate(rows)] + [("cancel", option("선택하지 않고 종료"))],
            "준비 뒤 세 답변의 중앙값 · 첫 출력은 첫 텍스트까지의 시간 · 속도는 구성 전체의 처리량이지 품질 점수가 아닙니다.",
            review=table(rows), preselect=False)
        self.add(table(rows), "gap")
        if winner is BACK or winner == "cancel":
            return None
        keep, discard = results[int(winner)], results[1 - int(winner)]
        candidate = keep["variant"]["candidate"]
        if path:
            await self.call(card_choices.save_choice, path, candidate)
            self.add(line("✓", GREEN, "카드 기본값", card_choices.route_name(candidate)))
        lost = discard["variant"]["candidate"]
        if isinstance(lost, LocalVllm):
            preview = discard["cleanup"]
            if preview:
                try:
                    if plan_checksums(keep["plan"]).intersection(f["checksum"] for f in lost.plan["files"]):
                        preview = None
                except PlanError:
                    preview = None
            if preview:
                action = await self.choose("선택하지 않은 vLLM 모델 파일을 정리할까요?", [
                    ("keep", option("그대로 보관")), ("delete", option("전용 스냅샷 삭제"))],
                    "이번 시험이 만든 전용 모델만 정리합니다. 공용 Docker 이미지는 보관합니다.",
                    review=table([(preview["path"], cache_size(preview["size_bytes"]))]))
                if action == "delete":
                    try:
                        tui_vllm.require_owner(self.agent_root, self.api, self.host_id)
                        await asyncio.to_thread(tui_vllm.card_vllm.delete_snapshot, lost.plan,
                                                agent_root=self.agent_root, preview=preview)
                        self.add(line("✓", GREEN, "삭제", "로컬 vLLM 전용 스냅샷을 정리했습니다."))
                    except (OSError, RuntimeError, ValueError) as error:
                        self.add(line("•", YELLOW, "캐시 정리 불가", str(error)))
        elif before is not None:
            try:
                if isinstance(candidate, LocalVllm):
                    preview = await asyncio.to_thread(preview_lease_loser_cleanup, self.cache_root, before, discard["plan"],
                        losing_job_id=discard["job_id"], protected_checksums={f["checksum"] for f in candidate.plan["files"]})
                else:
                    preview = await asyncio.to_thread(preview_comparison_cleanup, self.cache_root, before, keep["plan"],
                                                      discard["plan"], losing_job_id=discard["job_id"])
                if preview.entries:
                    entries = preview.entries
                    action = await self.choose("선택하지 않은 엔진의 다운로드 파일을 정리할까요?", [
                        ("keep", option("그대로 보관")), ("delete", option("표시된 전용 파일만 삭제"))],
                        "기존·공유 파일과 시스템 설치는 건드리지 않습니다.",
                        review=table([(e.name, cache_size(e.size_bytes)) for e in entries]))
                    if action == "delete":
                        removed = await self.call(delete_comparison_cleanup, self.cache_root, preview,
                                                  [e.entry_id for e in entries])
                        self.add(line("✓", GREEN, "삭제", f"전용 다운로드 {cache_size(removed['removed_bytes'])}"))
                else:
                    self.add(line("•", DIM, "캐시", "안전하게 정리할 전용 다운로드가 없습니다."))
            except (PlanError, OSError) as error:
                self.add(line("•", YELLOW, "캐시 정리 불가", str(error)))
        return state["recommendation"], candidate

    async def new_job(self, *, availability=None, from_diagnosis=False, quick=False):
        if availability is None:
            availability = await self.workload_availability()
        if availability is None:
            return
        agent = availability["local_agent"]
        connected = agent["connected"]
        offline = "실행기 연결이 끊겼습니다 · 연결을 확인한 뒤 다시 진단하세요."
        if not connected and not from_diagnosis:
            self.add(line("•", YELLOW, "PC 연결", offline))
            return
        names = {key: label for key, label, _ in WORKLOADS + PRIORITIES}
        uses = {key: label for key, label, _ in PURPOSES}
        stage, workload, purpose, priority, question = "workload", None, None, None, None
        if quick:
            if not agent["model_chat"]:
                self.add(line("•", YELLOW, "대화", "이 PC에 대화 실행기가 연결되어 있지 않습니다"))
                return
            stage, workload, purpose, priority, back_to = "recommend", "chat", "chat", "memory", "menu"
        drafts = {}
        view = ModelFilter()
        recommendation = candidate = dataset = None
        while True:
            if stage == "menu":
                return
            if stage == "workload":
                available = availability["training"]
                choices = [(key, option(label, detail)) for key, label, detail in WORKLOADS
                           if connected and (key not in TRAINING or available[key]["available"])
                           and (key != "chat" or agent["model_chat"])]
                if from_diagnosis:
                    choices.append(("main-menu", option("메인 메뉴로", "모델 선택 없이 돌아가기")))
                    workload = await self.choose("하드웨어 진단 결과", choices,
                                                 "실행 방식을 바로 선택하세요." if connected else offline)
                else:
                    workload = await self.choose("무엇을 할까요?", choices, "모델 사용 시작 › 사용 방식")
                if workload is BACK or workload == "main-menu":
                    return
                view = ModelFilter()
                dataset = None
                back_to = "priority" if workload == "chat" else "dataset" if workload in TRAINING else "workload"
                if workload == "chat":
                    stage = "use"
                else:
                    purpose, priority, stage = "chat", "memory", back_to if workload in TRAINING else "recommend"
            elif stage == "dataset":
                records = await self.call(training_datasets, self.api)
                choices = [(str(i), option(item["dataset_id"],
                                           f"{item['format']} · {item['license']} · {item['revision'][:12]}", width=28))
                           for i, item in enumerate(records)]
                choices.append(("upload", option("내 데이터 파일 올리기", "대화 형식 JSONL을 이 서버에만 등록", width=28)))
                key = await self.choose("학습 데이터셋 선택", choices,
                                        f"{names[workload]} · 등록 {len(records)}개 · 모델별로 잰 학습 설정만 추천합니다.")
                if key is BACK:
                    stage = "workload"
                elif key == "upload":
                    dataset = await self.upload_dataset()
                    stage = "recommend" if dataset else "dataset"
                else:
                    dataset, stage = records[int(key)], "recommend"
            elif stage == "use":
                purpose = await self.choose("용도", [(key, option(label, detail)) for key, label, detail in PURPOSES],
                                            "사용 › 모델 추천 기준")
                stage = "workload" if purpose is BACK else "priority"
            elif stage == "priority":
                priority = await self.choose("정렬 기준", [(key, option(label, detail)) for key, label, detail in PRIORITIES],
                                             f"사용 › {uses[purpose]}")
                stage = "use" if priority is BACK else "recommend"
            elif stage == "question":
                answer, drafts[purpose] = await self.ask_message("첫 질문", drafts.get(purpose, ""), purpose=purpose,
                                                                 header=model_name(candidate))
                if answer is BACK:
                    stage = "pick"
                else:
                    question, stage = answer, "plan"
            elif stage == "recommend":
                if workload == "chat":
                    detail = f"사용 · {uses[purpose]} · 정렬 {names[priority]}"
                elif workload == "inference":
                    detail = "구동 확인 · 모델별 가벼운 설정 · 기본 질문 1회"
                elif workload == "tune":
                    detail = "자동 튜닝 · 고른 모델의 엔진·초안 설정을 이 PC에서 측정"
                else:
                    detail = f"{names[workload]} · {dataset['dataset_id']}에 맞는 학습 설정 확인"
                self.add(line("✓", GREEN, "목적", detail))
                recommendation = await self.recommend(workload, priority, purpose, live_search=False,
                                                      allow_empty=workload == "chat", dataset=dataset)
                stage = "pick" if recommendation else back_to
            elif stage == "pick":
                candidates = recommendation["candidates"]
                if workload in ("inference", "tune"):
                    # The API ranks by memory here. Keep the first compatible configuration per model.
                    first_by_model = {}
                    for item in candidates:
                        first_by_model.setdefault(item["configuration"]["model_id"], item)
                    candidates = list(first_by_model.values())
                    title = (f"구동 확인 · 모델 {len(candidates)}개 (모델별 가벼운 설정)" if workload == "inference"
                             else f"자동 튜닝 · 측정할 모델 선택 ({len(candidates)}개)")
                elif workload in TRAINING:
                    dataset_id = recommendation["dataset"]["dataset_id"]
                    title = f"{names[workload]} 설정 · {len(candidates)}개 · {dataset_id}"
                else:
                    title = "기본 설정 · 모델 선택" if quick else f"추천 · {uses[purpose]} / {names[priority]}"
                tuned = {}
                if workload == "chat" and not quick:
                    _, remembered = await self.tuning(recommendation)
                    tuned = {key: purposes[purpose] for key, purposes in remembered.items() if purpose in purposes}
                candidate = await self.choose_candidate(title, candidates, workload, view=view,
                                                        search_hub=workload == "chat", tuned=tuned)
                if candidate is SEARCH_HUB:
                    try:
                        expanded = await self.recommend(workload, priority, purpose, live_search=True)
                    except OwnerApiError as error:
                        self.add(line("✗", RED, "Hugging Face", f"검색에 실패했습니다 · 기존 목록을 유지합니다 ({error})"))
                    else:
                        if expanded is not None:
                            recommendation = expanded
                    continue
                if candidate is BACK:
                    stage = back_to
                    continue
                self.show_candidate(candidate)
                stage = "question" if workload == "chat" else "plan"
            elif stage == "plan":
                if workload == "tune":
                    outcome = await self.tune(recommendation, candidate)
                else:
                    outcome = await self.plan_and_run(workload, recommendation, candidate, question,
                                                      purpose=None if quick else purpose)
                if outcome == "stale":
                    stage = "recommend"
                elif outcome == "edit":
                    stage = "question"
                elif outcome:
                    return
                else:
                    stage = "pick"

    async def recommend(self, workload, priority, purpose, *, live_search, allow_empty=False, dataset=None, card_repo=None):
        training = workload in TRAINING

        def request(report_id):
            body = {"host_id": self.host_id, "report_id": report_id,
                    "workload": "inference" if workload in ("chat", "tune") else workload,
                    "priority": priority, "min_context_tokens": 256 if training else 4096}
            if training:  # training recommendations use the measured-only path (no purpose, no live search)
                body |= {"dataset": dataset, "live_search": False}
            else:
                body |= {"purpose": purpose, "live_search": live_search}
                if card_repo is not None:
                    body["card_repo"] = card_repo
            return self.api.post("/recommendations", body, 120)

        detail = "Hugging Face 공개 모델을 검색하고 호환 설정을 비교하는 중" if live_search else "등록된 모델에서 호환 설정을 확인하는 중"
        spinner, recommendation = await self.with_fresh_report("추천", detail, request)
        if recommendation is None:
            return None
        diagnostics = recommendation_rows(recommendation)
        if diagnostics:
            self.add(Text("\n".join(f"{label}: {value}" for label, value in diagnostics), style=DIM), "block")
        if recommendation["status"] != "ready" or not recommendation["candidates"]:
            missing = recommendation.get("missing_fields") or []
            if missing:
                labels = {"available_bytes": "사용 가능 메모리", "memory_pool_id": "메모리 영역",
                          "model_cache_layout": "모델의 메모리 요구 정보", "exact_cpu_model_evidence": "일치하는 CPU 실측 설정",
                          "memory_reservation_policy": "메모리 예약 정책"}
                detail = f"{', '.join(labels.get(field, field) for field in missing)} 확인 필요"
                if "available_bytes" in missing or "memory_pool_id" in missing:
                    detail += " · 하드웨어 재진단을 시도하세요"
            else:
                reasons = sorted({item.get("reason") or item.get("code") or "?" for item in recommendation.get("exclusions") or []})
                detail = ", ".join(REASON_KO.get(reason, reason) for reason in reasons) or "현재 추천 조건과 맞는 설정이 없습니다"
            spinner.finish(False, f"선택 가능한 후보 없음 · {detail}")
            if not allow_empty:
                return None
        else:
            spinner.finish(True, f"호환 설정 {len(recommendation['candidates']):,}개")
        recommendation["dataset"] = dataset
        return recommendation

    async def tuning(self, recommendation):
        """(fingerprint of the diagnosed parts, tuning results this PC remembered for them)."""
        if self.agent_root is None:
            return None, {}
        report_id = recommendation["input"]["report_id"]
        if self._hardware[0] != report_id:
            try:
                stored = await self.call(self.api.get, f"/hosts/{self.host_id}/capabilities/{report_id}")
            except OwnerApiError:
                return None, {}
            self._hardware = report_id, hardware_fingerprint(stored["report"])
        return self._hardware[1], load_tuning(self.agent_root, self._hardware[1])

    async def upload_dataset(self):
        """Register a local chat JSONL as a private dataset; the dataset to train on, or None."""
        path = await self.ask("학습할 JSONL 파일 경로", placeholder="~/data/my-chat.jsonl", header=DATASET_HELP)
        if path is BACK or not path:
            return None
        spinner = self.running("데이터 등록", "형식을 확인하고 학습용과 검증용으로 나누는 중")
        try:
            result = await self.call(upload_dataset, self.api, local_path(path))
        except OwnerApiError as error:
            spinner.finish(False, str(error))
            return None
        record, rows = result["dataset"], result["rows"]
        spinner.finish(True, f"{record['dataset_id']} · 학습 {rows['train']:,}줄 · 검증 {rows['valid']:,}줄 · "
                             f"전후 비교 질문 {result['eval_items']}개")
        self.add(line("•", DIM, "데이터 보관", "이 서버에만 저장하며 다른 사용자에게 보이지 않습니다. 검증용 줄은 학습에 쓰지 않습니다."))
        return {key: record[key] for key in ("dataset_id", "revision", "format", "checksum", "license", "source", "split")}

    async def plan_and_run(self, workload, recommendation, candidate, question, *, reuse=False, speculative="default",
                           draft_tokens=None, purpose=None, adapter=None):
        tuned = None
        if adapter is not None:
            # A draft model predicts the base model, not the adapted one: run the adapter without a draft.
            speculative, draft_tokens = ("off" if candidate.get("speculative") else "default"), None
        elif workload == "chat" and speculative == "default" and draft_tokens is None and purpose is not None:
            tuned = (await self.tuning(recommendation))[1].get(tuning_key(candidate), {}).get(purpose)
            if tuned:
                speculative, draft_tokens = tuned_mode(tuned, candidate), tuned["draft_tokens"]
        spinner = self.running("계획", "설치 계획을 만드는 중")
        request = {"host_id": self.host_id, "recommendation_id": recommendation["recommendation_id"],
                   "candidate_id": candidate["candidate_id"]}
        overrides = ({} if speculative == "default" else {"speculative": speculative}) | (
            {} if draft_tokens is None else {"draft_tokens": draft_tokens})
        try:
            try:
                plan = await self.call(self.api.post, "/installation-plans/generate", request | overrides)
            except OwnerApiError as error:
                if not tuned or "draft" not in str(error).casefold():
                    raise
                # The remembered draft no longer fits or pairs here: run the recommended default instead.
                self.add(line("•", YELLOW, "자동 튜닝", "기억한 초안 설정을 지금은 쓸 수 없어 추천 기본 설정으로 진행합니다"))
                tuned, speculative, draft_tokens = None, "default", None
                plan = await self.call(self.api.post, "/installation-plans/generate", request)
        except OwnerApiError as error:
            if "fresh capability report" not in str(error):
                raise
            spinner.finish(False, "진단 결과가 바뀌어 최신 결과로 추천을 다시 받습니다")
            return "stale"
        size = f"대상 파일 {total_download(plan) / 1024 ** 2:,.0f} MiB"
        expiry = f"계획 만료 {plan['expires_at'][:16].replace('T', ' ')} UTC"
        spinner.finish(True, size + " · 설치 계획 확인 준비")
        review = Group(
            table([(KIND_KO.get(kind, kind), f"{name}  {amount}" + ("" if note == "-" else f"  · {note}"))
                   for kind, name, amount, note in plan_rows(plan)], key_style=BLUE),
            Text("표시 크기는 필요한 파일의 합계입니다. 이미 받은 파일은 검증 후 재사용합니다. "
                 "이 PC 사용자 폴더에 저장하며 시스템 패키지·드라이버는 바꾸지 않습니다.", style=DIM),
            Text(expiry, style=DIM))
        summary = f"{model_name(candidate)} · {candidate['configuration']['quantization']} · {size}"
        max_tokens = None
        if workload == "inference":
            question, max_tokens = CHECK_PROMPT, CHECK_MAX_TOKENS
            summary += f"\n구동 확인 · 「{question}」 · 최대 {max_tokens} 토큰 · 1회 응답 후 종료"
        elif workload in TRAINING:
            summary += f"\n{training_summary(candidate['configuration'])}"
            dataset = recommendation["dataset"]
            summary += f"\n학습 데이터 {dataset['dataset_id']} · {dataset['license']} · {dataset['revision'][:12]}"
            if borrowed_recipe(candidate):
                summary += (f"\n{BORROWED_NOTE}\n검증용 질문과 모델의 전후 답변(최대 8개)은 결과로 이 서버에 저장됩니다")
            elif (candidate.get("evidence") or {}).get("memory_basis") == "fitted":
                summary += f"\n추정 학습 설정 · {FITTED_NOTE}"
        else:
            context = candidate["configuration"]["context_length"]
            max_tokens = min(CHAT_MAX_TOKENS, context // 4)
            summary += f"\n문맥 {context:,} 토큰 · 답변당 최대 {max_tokens:,} 토큰"
            if adapter is not None:
                trained = adapter["configuration"]
                summary += (f"\n학습한 어댑터 적용 · {trained['workload'].upper()} · "
                            f"{(adapter.get('dataset') or {}).get('dataset_id', '데이터셋 미기록')} · {adapter['job_id']}")
            elif tuned:
                summary += f"\n자동 튜닝 기록 적용({purpose_label(purpose)}) · " + tuned_text(tuned)
                if faster := tuned.get("faster"):
                    summary += f"\n이 PC에서는 {faster['label']} 설정이 {faster['speed']:,.1f} tok/s로 더 빨랐습니다"
            elif speculative != "default" or draft_tokens is not None:
                summary += "\n실행할 초안 설정 · " + tune_label({
                    "engine": candidate["runtime"]["backend"], "draft": draft_tokens_of(plan) is not None,
                    "candidate": candidate}, plan)
        action = "동의하고 학습" if workload in TRAINING else "동의하고 실행"
        actions = [("yes", option(action, "동의 전에는 다운로드하거나 실행하지 않습니다"))]
        if not reuse:
            actions.append(("other", option("다른 설정 고르기" if workload in TRAINING else "다른 모델 고르기")))
        if workload == "chat":
            actions.append(("edit", option("첫 메시지 수정")))
        actions.append(("no", option("취소", "작업을 시작하지 않음")))
        consent = await self.choose("이 계획대로 진행할까요?", actions, summary, review=review, preselect=False)
        if consent == "edit":
            return "edit"
        if consent in ("other", BACK):
            return False
        if consent == "no":
            return True
        record = await self.call(self.api.post, f"/installation-plans/{plan['plan_id']}/consents",
                                 {"plan_version": plan["version"], "plan_digest": plan["digest"]})
        chat = workload == "chat"
        job = await self.call(self.api.post, "/jobs", job_request(
            self.host_id, recommendation, candidate, plan, record, workload, recommendation.get("dataset"), question,
            max_tokens, chat, adapter_job_id=adapter["job_id"] if adapter is not None else None))
        self.add(line("✓", GREEN, "동의", f"작업 {job['job_id']}"))
        if chat:
            await self.converse(job["job_id"], name=model_name(candidate))
        else:
            await self.follow(job["job_id"])
        return True

    async def _progress(self, job_id, after):
        """(log cursor, newest progress text or None) from the job's log lines past the cursor."""
        try:
            page = await self.call(self.api.get, f"/jobs/{job_id}/logs?limit=100&after_sequence={after}")
        except OwnerApiError:
            return after, None
        text = None
        for entry in page:
            after = max(after, entry["sequence"])
            text = progress_text(entry["message"]) or text
        return after, text

    async def _watch(self, job_id, spinner, prefix=""):
        """Poll until the job ends; Esc asks the server to cancel it. True when the owner asked."""
        self.query_one("#hints", Static).update("Esc 작업 취소 · Ctrl+Q 종료 (작업은 에이전트에서 계속됩니다)")
        loop = asyncio.get_running_loop()
        self.waiting = loop.create_future()
        cancelled, after, progress = False, 0, None
        try:
            while True:
                status = (await self.call(self.api.get, f"/jobs/{job_id}"))["status"]
                if status in TERMINAL_JOB:
                    return cancelled
                if not cancelled:
                    if status == "running":
                        after, latest = await self._progress(job_id, after)
                        progress = latest or progress
                    spinner.set_detail(prefix + (progress if status == "running" and progress else {
                        "queued": "에이전트가 가져가기를 기다리는 중",
                        "running": "런타임·모델을 받아 확인하고 실행하는 중"}.get(status, status)))
                done, _ = await asyncio.wait({self.waiting}, timeout=POLL)
                if done:
                    self.waiting = loop.create_future()
                    await self.call(self.api.post, f"/jobs/{job_id}/cancel")
                    cancelled = True
                    spinner.set_detail("취소를 요청했습니다 · 에이전트가 멈추면 끝납니다")
        finally:
            self.waiting = None

    async def follow(self, job_id):
        """Poll the job; Esc while it runs asks the server to cancel it."""
        spinner = self.running("실행", "대기 중")
        await self._watch(job_id, spinner)
        await self.show_result(job_id, spinner)

    # ---- tuning --------------------------------------------------------------------------------------
    async def _tune_plan(self, recommendation, variant):
        return await self.call(self.api.post, "/installation-plans/generate", {
            "host_id": self.host_id, "recommendation_id": recommendation["recommendation_id"],
            "candidate_id": variant["candidate"]["candidate_id"], "speculative": variant["mode"]} | (
                {} if variant.get("tokens") is None else {"draft_tokens": variant["tokens"]}))

    async def _report_age(self, recommendation):
        """Seconds since the recommendation's hardware report was taken (0 when that cannot be read)."""
        try:
            stored = await self.call(
                self.api.get, f"/hosts/{self.host_id}/capabilities/{recommendation['input']['report_id']}")
            created = datetime.fromisoformat(stored["report"]["created_at"].replace("Z", "+00:00"))
            return (datetime.now(timezone.utc) - created).total_seconds()
        except (OwnerApiError, KeyError, TypeError, ValueError):
            return 0

    async def _tune_refresh(self, state):
        """Re-diagnose and re-admit the same settings; False when the tuning cannot continue."""
        self.add(line("•", DIM, "진단 갱신", "진단 유효 시간이 끝나기 전에 다시 진단하고 같은 설정을 다시 확인합니다"))
        if await self.diagnose() is None:
            return False
        if "card_repo" in state:
            live = bool(state["recommendation"]["input"].get("live_search"))
            fresh = await self.recommend("chat", "speed", "chat", live_search=live,
                                         card_repo=state["card_repo"] if live else None)
        else:
            fresh = await self.recommend("tune", "memory", "chat", live_search=False)
        if fresh is None:
            return False
        if route := state.get("local_route"):
            report_id = fresh["input"]["report_id"]
            report = await self.call(self.api.get, f"/hosts/{self.host_id}/capabilities/{report_id}")
            p = route.plan
            current = await self.call(self.local_vllm_plan, p["repo"], p["revision"], p["context_length"], report_id)
            if (card_choices.sole_cuda_device(report["report"]) != p["device_id"]
                    or tui_vllm.binding(current) != tui_vllm.binding(p)):
                self.add(line("•", YELLOW, "엔진 비교 중단", "재진단 후 같은 단일 GPU·계획임을 확인할 수 없습니다."))
                return False
        for variant in state["runs"]:
            match = next((item for item in fresh["candidates"] if same_choice(variant["candidate"], item)), None)
            if match is None:
                self.add(line("✗", RED, "자동 튜닝", "재진단 뒤 같은 설정을 쓸 수 없어 멈춥니다. 다른 설정으로 바꾸지 않았습니다."))
                return False
            variant["candidate"] = match
        state["recommendation"] = fresh
        return True

    async def _tune_admit(self, state, variant):
        """The plan of one setting; re-diagnoses first when the report would age out mid-run. None to stop."""
        refresh = await self._report_age(state["recommendation"]) > REPORT_REUSE_SECONDS
        for _ in range(2):
            if refresh and not await self._tune_refresh(state):
                return None
            try:
                return await self._tune_plan(state["recommendation"], variant)
            except OwnerApiError as error:
                if refresh or "fresh capability report" not in str(error):
                    raise
                refresh = True

    async def _tune_session(self, state, variant, title):
        """One consented chat session of a setting: a warm-up answer, then the purpose's measured prompts.

        Returns the median generation rate of the measured answers and the session's draft acceptance, or None
        when the owner stopped (Esc) or the setting could not be admitted.
        """
        plan = await self._tune_admit(state, variant)
        if plan is None:
            return None
        if "reviewed_changes" in variant and plan["changes"] != variant["reviewed_changes"]:
            self.add(line("•", YELLOW, "비교 중단", "검토한 파일이나 설정이 바뀌었습니다. 새 계획을 확인하세요."))
            return None
        label, tokens = tune_label(variant, plan), draft_tokens_of(plan)
        record = await self.call(self.api.post, f"/installation-plans/{plan['plan_id']}/consents",
                                 {"plan_version": plan["version"], "plan_digest": plan["digest"]})
        prompts = TUNE_PROMPTS[state["purpose"]]
        job_id = (await self.call(self.api.post, "/jobs", job_request(
            self.host_id, state["recommendation"], variant["candidate"], plan, record, "chat", None,
            prompts[0], TUNE_MAX_TOKENS, True)))["job_id"]
        spinner = self.running(title, f"{label} · 대기 중")
        hints = self.query_one("#hints", Static)
        hints.update("Esc 측정 중단 · Ctrl+Q 종료")
        self.waiting = asyncio.get_running_loop().create_future()
        endpoint = f"/jobs/{job_id}/chat/messages"
        rates, answered, sent, last, cursor, progress = [], 0, 1, None, 0, None
        prompt_rates, first_content = [], []
        failed, stopped = False, False
        status = None
        try:
            while True:
                status = (await self.call(self.api.get, f"/jobs/{job_id}"))["status"]
                page = (await self.call(self.api.get, endpoint + (f"?after={last}" if last else "")))["messages"]
                for message in page:
                    last = message["message_id"]
                    if message["role"] != "assistant":
                        continue
                    answered += 1
                    rate = (message.get("performance") or {}).get("generation_tokens_per_second")
                    if message["status"] != "answered":
                        failed = True
                    elif answered > 1:
                        if type(rate) in (int, float) and rate > 0:
                            rates.append(float(rate))
                        perf = message.get("performance") or {}
                        prompt_rate = perf.get("prompt_tokens_per_second")
                        if type(prompt_rate) in (int, float) and prompt_rate > 0:
                            prompt_rates.append(prompt_rate)
                        latency = perf.get("first_content_ms")
                        if type(latency) in (int, float) and latency >= 0:
                            first_content.append(latency)
                if failed or status in TERMINAL_JOB or answered == len(prompts):
                    break
                if answered == sent:
                    try:
                        await self.call(self.api.post, endpoint, {"content": prompts[sent], "max_tokens": TUNE_MAX_TOKENS})
                    except OwnerApiError:
                        failed = True
                        break
                    sent += 1
                if answered == 0:
                    if status == "running":
                        cursor, latest = await self._progress(job_id, cursor)
                        progress = latest or progress
                    detail = progress if status == "running" and progress else {
                        "queued": "에이전트가 가져가기를 기다리는 중",
                        "running": "런타임·모델을 준비하는 중"}.get(status, status)
                else:
                    detail = f"질문 {sent - 1}/{len(prompts) - 1}" + (f" · 직전 {rates[-1]:,.1f} tok/s" if rates else "")
                spinner.set_detail(f"{label} · {detail}")
                done, _ = await asyncio.wait({self.waiting}, timeout=POLL)
                if done:
                    stopped = True
                    break
        finally:
            self.waiting = None
            hints.update(HINT_BUSY)
            if status not in TERMINAL_JOB:
                # A benchmark must release its job on Esc, transport failure, or app shutdown too.
                spinner.set_detail(f"{label} · 세션을 닫는 중")
                await self.call(self.api.post, f"/jobs/{job_id}/cancel")
                while (await self.call(self.api.get, f"/jobs/{job_id}"))["status"] not in TERMINAL_JOB:
                    await asyncio.sleep(POLL)
        if stopped:
            spinner.finish(False, f"{label} · 측정을 멈췄습니다")
            return None
        _, result, logs = await self.call(self._result, job_id)
        counts = draft_acceptance("\n".join(entry["message"] for entry in logs))
        acceptance = counts[0] / counts[1] if counts and counts[1] else None
        speed = statistics.median(rates) if rates and not failed and answered == len(prompts) else None
        if speed is None:
            reason = ("답변 실패" if failed else "속도 기록 없음" if answered == len(prompts)
                      else STATUS_KO.get(result["status"], result["status"])
                      + (f" · {result['failure_code']}" if result["failure_code"] else ""))
            spinner.finish(False, f"{label} · {reason}")
        else:
            spinner.finish(True, f"{label} · 중앙값 {speed:,.1f} tok/s ({min(rates):,.1f}–{max(rates):,.1f})"
                           + ("" if acceptance is None else f" · 수락률 {acceptance:.0%}"))
        return {"variant": variant, "label": label, "tokens": tokens, "speed": speed, "rates": rates,
                "complete": not failed and answered == len(prompts),
                "acceptance": acceptance, "job_id": job_id, "plan": plan,
                "prompt_speed": statistics.median(prompt_rates) if len(prompt_rates) == len(prompts) - 1 else None,
                "first_content_ms": statistics.median(first_content) if len(first_content) == len(prompts) - 1 else None}

    async def tune(self, recommendation, candidate):
        """Measure each engine with and without a draft model on this PC with prompts of one purpose."""
        purpose = await self.choose("어떤 용도로 쓸 때의 속도를 잴까요?",
                                    [(key, option(label, detail)) for key, label, detail in PURPOSES],
                                    f"{model_name(candidate)} · 초안 모델의 효과는 질문 종류에 따라 달라집니다")
        if purpose is BACK:
            return False
        chosen = candidate["runtime"]["backend"]
        spinner = self.running("튜닝 계획", "측정할 설정과 필요한 파일을 확인하는 중")
        previews, runs, notes = {}, [], []
        for variant in tuning_variants(recommendation, candidate):
            engine = variant["engine"]
            if engine in previews:  # the draft-less run uses a subset of this engine's draft plan
                runs.append(variant)
                continue
            try:
                previews[engine] = await self._tune_plan(recommendation, variant)
            except OwnerApiError as error:
                if "fresh capability report" in str(error):
                    spinner.finish(False, "진단 결과가 바뀌어 최신 결과로 추천을 다시 받습니다")
                    return "stale"
                if not variant["draft"] or "draft" not in str(error).casefold():
                    raise
                notes.append(f"{ENGINE_KO.get(engine, engine)}: " + (
                    "초안 모델을 더하면 메모리 예산을 넘어 초안 없이만 측정합니다" if "memory budget" in str(error)
                    else "짝이 맞는 초안 모델이 없어 초안 없이만 측정합니다"))
                continue
            runs.append(variant)
        total = sum(total_download(plan) for plan in previews.values())
        size = f"대상 파일 {total / 1024 ** 2:,.0f} MiB"
        spinner.finish(len(runs) > 1, f"설정 {len(runs)}개 · {size}")
        for note in notes:
            self.add(line("•", YELLOW, "초안 모델", note))
        if len(runs) < 2:
            self.add(line("•", YELLOW, "자동 튜닝", "이 모델은 이 PC에서 비교할 다른 설정이 없습니다. 구동 확인으로 실행해 보세요."))
            return False
        context = candidate["configuration"]["context_length"]
        while True:
            engines = list(dict.fromkeys(variant["engine"] for variant in runs))
            review = Group(
                table([(f"측정 {index}", tune_label(variant, previews[variant["engine"]]))
                       for index, variant in enumerate(runs, 1)], key_style=BLUE),
                Text(""),
                table([(f"{ENGINE_KO.get(engine, engine)} {KIND_KO.get(kind, kind)}",
                        f"{name}  {amount}" + ("" if note == "-" else f"  · {note}"))
                       for engine in engines for kind, name, amount, note in plan_rows(previews[engine])], key_style=BLUE),
                Text(TUNE_REVIEW.format(purpose=purpose_label(purpose), tokens=TUNE_MAX_TOKENS), style=DIM))
            actions = [("yes", option("동의하고 측정", "동의 전에는 다운로드하거나 실행하지 않습니다"))]
            if len(engines) > 1:
                actions.append(("single", option("이 엔진만 측정", f"{ENGINE_KO.get(chosen, chosen)} 파일만 사용")))
            actions += [("other", option("다른 모델 고르기")), ("no", option("취소", "작업을 시작하지 않음"))]
            consent = await self.choose(
                "이 설정들을 측정할까요?", actions,
                f"{model_name(candidate)} · 문맥 {context:,} · {purpose_label(purpose)} 질문 · 설정 {len(runs)}개 · " + (
                    f"대상 파일 {sum(total_download(previews[e]) for e in engines) / 1024 ** 2:,.0f} MiB"),
                review=review, preselect=False)
            if consent != "single":
                break
            runs = [variant for variant in runs if variant["engine"] == chosen]
            if len(runs) < 2:
                self.add(line("•", YELLOW, "자동 튜닝", "이 엔진에는 비교할 초안 설정이 없습니다."))
                return False
        if consent in ("other", BACK):
            return False
        if consent == "no":
            return True
        self.add(line("✓", GREEN, "동의", f"설정 {len(runs)}개를 차례로 측정합니다 · {purpose_label(purpose)} 질문"))
        state = {"recommendation": recommendation, "runs": runs, "purpose": purpose}
        results, steps, stopped, index, planned = [], [], False, 0, len(runs)
        for engine in dict.fromkeys(variant["engine"] for variant in runs):
            for variant in [item for item in runs if item["engine"] == engine]:
                index += 1
                outcome = await self._tune_session(state, variant, f"측정 {index}/{planned}")
                if outcome is None:
                    stopped = True
                    break
                results.append(outcome)
            if stopped:
                break
            step = tune_step(results, engine)
            if step is None:
                continue
            steps.append(step)
            if step["extra"] is None:
                continue
            extra = dict(step["source"]["variant"], tokens=step["extra"])
            runs.append(extra)  # re-matched with the others if the report must be refreshed
            outcome = await self._tune_session(state, extra, "추가 측정")
            if outcome is None:
                step |= {"extra": None, "reason": "stopped"}
                stopped = True
                break
            results.append(outcome)
            step["measured"] = outcome
        if stopped:
            self.add(line("•", YELLOW, "자동 튜닝", "측정을 멈췄습니다. 끝난 측정만 비교합니다."))
        measured = sorted((item for item in results if item["speed"] is not None), key=lambda item: -item["speed"])
        if not measured:
            self.add(line("✗", RED, "튜닝 결과", "속도를 잰 설정이 없습니다"))
            return True
        best = measured[0]
        default = next((item for item in measured if item["variant"]["engine"] == chosen
                        and item["variant"]["mode"] == "default" and item["variant"].get("tokens") is None), None)
        grid = Table.grid(padding=(0, 2))
        for justify in ("left", "right", "left", "left", "right"):
            grid.add_column(justify=justify, no_wrap=True)
        for item in measured:
            grid.add_row(Text(item["label"] + (" (추천 기본)" if item is default else ""), style=TEXT),
                         Text(f"{item['speed']:,.1f} tok/s", style=TEXT),
                         Text(f"{min(item['rates']):,.1f}–{max(item['rates']):,.1f}", style=DIM),
                         Text("" if item["acceptance"] is None else f"수락률 {item['acceptance']:.0%}", style=DIM),
                         Text("가장 빠름" if item is best else f"{(item['speed'] / best['speed'] - 1) * 100:+.0f}%",
                              style=TEXT))
        for item in results:
            if item["speed"] is None:
                grid.add_row(Text(item["label"], style=TEXT), Text("측정 실패", style=YELLOW), Text(""), Text(""), Text(""))
        if default is None:
            verdict = [f"이 PC에서 가장 빠른 설정은 {best['label']}입니다."]
        elif default is best:
            verdict = ["추천 기본 설정이 이 PC에서도 가장 빠릅니다."]
        else:
            verdict = [f"추천 기본 설정보다 {(best['speed'] / default['speed'] - 1) * 100:.0f}% 빠른 설정을 찾았습니다: "
                       f"{best['label']}"]
        if len(measured) > 1 and measured[1]["speed"] >= best["speed"] * (1 - TUNE_TIE):
            verdict.append(f"1·2위 차이가 {TUNE_TIE:.0%} 이내라 우열을 단정하기 어렵습니다.")
        speeds = {(item["variant"]["engine"], item["variant"]["draft"]): item["speed"]
                  for item in measured if item["variant"].get("tokens") is None}
        effects = [f"{ENGINE_KO.get(engine, engine)} {(speeds[engine, True] / speeds[engine, False] - 1) * 100:+.0f}%"
                   for engine in dict.fromkeys(engine for engine, _ in speeds)
                   if (engine, True) in speeds and (engine, False) in speeds]
        if effects:
            verdict.append("초안 모델을 붙였을 때의 속도 변화 · " + " · ".join(effects))
        for step in steps:
            verdict += tune_step_text(step)
        self.add(line("✓", GREEN, "튜닝 결과", f"{model_name(candidate)} · 문맥 {context:,} · {purpose_label(purpose)} "
                      f"질문 3개 중앙값 · 답변당 {TUNE_MAX_TOKENS}토큰"))
        self.add(Group(grid, Text("\n".join(verdict), style=TEXT)), "block")
        hardware, _ = await self.tuning(state["recommendation"])
        remembered = {}
        for engine in dict.fromkeys(item["variant"]["engine"] for item in measured):
            mine = [item for item in measured if item["variant"]["engine"] == engine]
            if len({item["variant"]["draft"] for item in mine}) < 2:
                continue  # one side failed: nothing was compared on this engine
            top = mine[0]
            remembered[tuning_key(top["variant"]["candidate"])] = {purpose: {
                "draft": top["variant"]["draft"], "draft_tokens": top["tokens"] if top["variant"]["draft"] else None,
                "label": top["label"], "speed": round(top["speed"], 1),
                "spread": [round(min(top["rates"]), 1), round(max(top["rates"]), 1)],
                "acceptance": None if top["acceptance"] is None else round(top["acceptance"], 3),
                "context": context, "purpose": purpose,
                "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "faster": None if top is best else {"label": best["label"], "speed": round(best["speed"], 1)}}}
        if hardware and remembered:
            try:
                await self.call(save_tuning, self.agent_root, hardware, remembered)
            except OSError as error:
                self.add(line("•", YELLOW, "설정 기억", f"결과를 저장하지 못했습니다 ({error})"))
            else:
                self.add(line("✓", GREEN, "설정 기억", f"이 모델을 {purpose_label(purpose)} 용도로 쓸 때 엔진별 가장 빠른 "
                              "설정을 자동으로 씁니다"))
        action = await self.choose("다음", [("chat", option("이 설정으로 대화 시작", best["label"], width=24)),
                                           ("done", option("메뉴로", width=24))])
        draft = ""
        while action == "chat":
            question, draft = await self.ask_message("첫 질문", draft, purpose=purpose, header=best["label"])
            if question is BACK:
                break
            outcome = await self.plan_and_run(
                "chat", state["recommendation"], best["variant"]["candidate"], question, reuse=True,
                speculative=best["variant"]["mode"], draft_tokens=best["tokens"] if best["variant"]["draft"] else None,
                purpose=purpose)
            if outcome == "stale" and await self._tune_refresh(state):
                continue
            if outcome != "edit":
                break
        return True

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
        metrics = result.get("training_metrics")
        if metrics:
            rows += training_rows(metrics)
        adapters = [item for item in result.get("artifacts") or [] if item.get("kind") == "adapter"]
        rows += [("어댑터", f"{item.get('file_name') or '-'} · {item['size_bytes']:,} bytes · {item['checksum'][:23]}… · "
                             f"{'서버 보관' if item.get('stored') else '서버에 없음'}") for item in adapters]
        parts = [table(rows)]
        if answer := output_preview(logs):
            heading = "답변" if ok or chat_ended else "실패 로그"
            parts.append(Text(f"\n{heading}  ", style=f"bold {MAUVE}") + Text(answer, style=TEXT))
        self.add(Group(*parts), "block")
        actions = []
        if metrics and metrics.get("eval_results"):
            actions.append(("compare", option("학습 전후 비교", "같은 질문의 실제 응답 보기")))
        stored = bool(adapters) and all(item.get("stored") for item in adapters)
        if ok and stored and configuration["backend"] == "mlx":
            actions.append(("adapter", option("이 어댑터로 대화", "학습한 모델에 어댑터를 붙여 직접 써 보기")))
        if any(item.get("stored") for item in adapters):
            actions.append(("save", option("어댑터 받기", "SHA-256을 확인한 뒤 저장")))
        if not actions:
            return
        actions.append(("done", option("닫기")))
        while True:
            action = await self.choose("다음", actions)
            if action == "compare":
                await self.push_screen_wait(TrainingComparisonScreen(job, metrics))
                continue
            if action == "adapter":
                await self.adapter_chat(job)
                return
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
        composer = MessageEditor(limit=FOLLOWUP_MAX_CHARS, placeholder="모델에게 보낼 메시지", disabled=True, id="answer")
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
            Text.assemble(("● " + detail, BLUE), ("   ·   F5로 파일 내용 첨부", DIM)))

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
        stopping, titled, unconfirmed = False, False, None
        cursor, answered = 0, False
        while True:
            job = await self.call(self.api.get, f"/jobs/{job_id}")
            if not answered and job["status"] == "running":
                # Until the first reply the agent is still downloading or loading: show what it reports.
                cursor, progress = await self._progress(job_id, cursor)
                if progress:
                    self._chat_state(progress)
            if not titled:
                configuration = job["configuration"]
                label = f"{name or configuration['model_id']} · {configuration['quantization']} · {configuration['backend']}"
                budget = (job.get("input") or {}).get("max_tokens")
                if budget:
                    label += f" · 문맥 {configuration['context_length']:,} / 답변 {budget:,}"
                self.query_one("#chat-title", Static).update(Text(label))
                titled = True
            page = (await self.call(self.api.get, endpoint + (f"?after={last}" if last else "")))["messages"]
            for message in page:
                last, last_role = message["message_id"], message["role"]
                if last != sent:
                    self._chat_bubble(message["content"], mine=last_role == "user", failed=message.get("status") == "failed",
                                      speed=(message.get("performance") or {}).get("generation_tokens_per_second"))
                if last_role == "user" and unconfirmed is not None and message["content"] == unconfirmed:
                    composer.clear()
                    unconfirmed = None
            if len(page) == 200:
                continue
            if job["status"] in TERMINAL_JOB:
                return
            ready = last_role == "assistant" and not stopping
            answered = answered or last_role == "assistant"
            if ready and composer.disabled:
                composer.disabled = False
                self._chat_state("전송 미확인 · 남은 입력을 확인하세요" if unconfirmed is not None else "메시지 입력 가능")
                if not isinstance(self.screen, GuidebookScreen):
                    composer.focus()
            elif not ready:
                composer.disabled = True
            done, _ = await asyncio.wait({self.waiting}, timeout=(4 * POLL if ready else POLL))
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
                self._chat_state("메시지 전송 중")
                try:
                    sent = (await self.call(self.api.post, endpoint, {"content": text}))["message_id"]
                except OwnerApiError:
                    # A timeout does not prove the server rejected the message. Check the next page before offering resend.
                    unconfirmed = text
                    continue
                unconfirmed = None
                composer.clear()
                self.query_one("#hints", Static).update(HINT_CHAT)
                self._chat_state("응답 생성 중")
                self._chat_bubble(text, mine=True)
                last_role = "user"

    @staticmethod
    def said(content):
        return Text.assemble(("나 › ", f"bold {BLUE}"), (content, TEXT))

    async def _host_jobs(self):
        jobs, after = [], None
        while True:
            page = await self.call(self.api.get, "/jobs?limit=100" + (f"&after_id={after}" if after else ""))
            jobs.extend(job for job in page if job["host_id"] == self.host_id)
            if len(page) < 100:
                return jobs
            after = page[-1]["job_id"]

    async def history(self):
        jobs = await self._host_jobs()
        if not jobs:
            self.add(line("•", YELLOW, "이력", "아직 이 PC에서 실행한 작업이 없습니다"))
            return
        names = {key: label for key, label, _ in WORKLOADS}

        def label(job):
            configuration = job["configuration"]
            mode = (job.get("input") or {}).get("mode")
            kind = "chat" if mode == "chat" else configuration.get("workload", "inference")
            if kind == "chat" and (job.get("input") or {}).get("prompt") in TUNE_WARMUPS:
                kind = "tune"  # a measurement session of the auto-tuning, not a conversation
            status = job["status"]
            status_label = ("대화 종료" if kind == "chat" and status == "cancelled"
                            else "측정 끝" if kind == "tune" and status == "cancelled" else STATUS_KO.get(status, status))
            created = (job.get("created_at") or "")[5:16].replace("T", " ")
            return Text.assemble((pad(created, 13), DIM),
                                 (pad(status_label, 10), GREEN if status == "succeeded" else YELLOW),
                                 (pad(names.get(kind, kind), 11), BLUE),
                                 (fit(configuration["model_id"], 25), f"bold {TEXT}"),
                                 (f" {pad(configuration['quantization'], 8)} {configuration['context_length']:>7,}", DIM))

        while True:
            jobs.sort(key=lambda job: (job["status"] not in TERMINAL_JOB, job.get("created_at") or ""), reverse=True)
            key = await self.choose(f"작업 이력 · {len(jobs)}개", [(job["job_id"], label(job)) for job in jobs],
                                    "진행 중인 작업 우선 · 최신순 · 시간 UTC")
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
            adapter_source = (job.get("input") or {}).get("adapter_job_id")
            if configuration["workload"] in TRAINING:
                actions = []
                if job["status"] == "succeeded":
                    actions.append(("compare", option("학습 전후 비교", "저장된 응답만 보기 · 모델은 다시 실행하지 않음")))
                    if configuration["backend"] == "mlx":
                        actions.append(("adapter", option("이 어댑터로 대화", "학습한 모델에 어댑터를 붙여 직접 써 보기")))
                actions.append(("train", option("같은 학습 다시 검토", "현재 지원 여부·새 계획·새 동의 확인")))
            else:
                actions = [("chat", option("같은 어댑터로 새 대화", f"학습 작업 {adapter_source}의 어댑터 적용")
                            if adapter_source else option("같은 모델로 새 대화", "캐시 재사용 · 현재 자원 재확인")),
                           ("check", option("같은 모델 구동 확인", "짧은 응답으로 확인 후 모델 종료"))]
            if (job.get("input") or {}).get("mode") == "chat":
                actions.insert(0, ("messages", option("대화 기록 보기", "모델을 실행하지 않고 저장된 메시지만 읽기")))
            actions += [("result", option("결과·로그·어댑터 보기")), ("back", option("이력으로"))]
            action = await self.choose("이 모델로 무엇을 할까요?", actions)
            if action == "adapter" or (action == "chat" and adapter_source):
                await self.adapter_chat(job if action == "adapter" else
                                        await self.call(self.api.get, f"/jobs/{adapter_source}"))
                return
            if action == "chat" or action == "check" or action == "train":
                await self.restart(job, configuration["workload"] if action == "train" else
                                   "chat" if action == "chat" else "inference")
                return
            if action == "result":
                await self.show_result(key)
            elif action == "compare":
                result = await self.call(self.api.get, f"/jobs/{key}/result")
                metrics = result.get("training_metrics")
                if metrics and metrics.get("eval_results"):
                    await self.push_screen_wait(TrainingComparisonScreen(job, metrics))
                else:
                    self.add(line("•", YELLOW, "학습 전후 비교", "이 작업에 문항별 응답이 저장되지 않았습니다."))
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
    parser.add_argument("--demo", action="store_true", help="Start with a fresh hardware diagnosis before selecting a model")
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
    CompassApp(api, host_id, args.agent_root if not args.server_url else None, demo=args.demo).run()
    return 0
