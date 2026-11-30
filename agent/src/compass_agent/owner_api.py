"""Owner-side API client and display helpers for the terminal app (stdlib only).

The local stack's web proxy authorizes header-less loopback requests as its single owner, exactly as it
does for the browser UI on this PC (README: owner token D1). Nothing here holds an owner token; the
agent's own credential file is read only for this PC's server origin and host id.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import urllib.error
import urllib.request
import uuid

GIB = 1024 ** 3
TERMINAL_JOB = frozenset({"succeeded", "failed", "cancelled", "timed_out"})
TRAINING = frozenset({"lora", "qlora"})
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_PERFORMANCE = re.compile(r"^Performance: (.+)$", re.MULTILINE)
_PREVIEW = re.compile(r"Output preview \([^)]*\):\n(.*)\Z", re.DOTALL)
STATUS_KO = {"queued": "대기", "running": "실행 중", "succeeded": "완료", "failed": "실패",
             "cancelled": "취소됨", "timed_out": "시간 초과"}
EVIDENCE_KO = {"measured": "실측", "extrapolated": "외삽", "borrowed": "차용", "fitted": "추정식",
               "estimated": "추정"}
REASON_KO = {"training_not_measured": "이 PC 종류에서 학습을 실측한 적이 없어 후보로 내지 않음",
             "insufficient_resources": "메모리가 부족함", "calculator_exceeds_budget": "계산기 추정이 메모리 예산을 넘음",
             "license_not_allowed": "허용하지 않는 라이선스",
             "quantization_backend_unsupported": "이 런타임이 지원하지 않는 양자화"}
ENGINE_KO = {"mlx": "MLX", "metal": "llama.cpp Metal", "cuda": "llama.cpp CUDA", "vulkan": "llama.cpp Vulkan",
             "cpu": "llama.cpp CPU"}
# Trailing name parts that only say how a file was packaged, not which model it is.
_PACKAGING = re.compile(r"gguf|mlx|\d+bit|i?q\d\w*|[kmsl]|x+[sl]|[a-z]*fp\d+|b?f\d+|mixed")


class OwnerApiError(Exception):
    pass


def _error_text(error):
    try:
        value = json.loads(error.read(65536))
    except ValueError:
        return "non-JSON error body"
    message = value.get("message") or value.get("detail") or value.get("code") or ""
    details = [item.get("code") for item in value.get("details") or [] if isinstance(item, dict) and item.get("code")]
    return " ".join(str(part) for part in (message, ", ".join(details)) if part)


class OwnerApi:
    def __init__(self, base_url, timeout=30.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        # The stack listens on loopback (or a tunnel to it): never route through an environment proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _open(self, method, path, body=None, timeout=None):
        headers = {"Accept": "application/json"}
        data = None
        if method == "POST":
            headers |= {"Idempotency-Key": uuid.uuid4().hex, "Content-Type": "application/json"}
            data = json.dumps({} if body is None else body).encode()
        request = urllib.request.Request(self.base + "/api/v1" + path, data=data, headers=headers, method=method)
        try:
            return self._opener.open(request, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as error:
            raise OwnerApiError(f"{method} {path.split('?')[0]}: HTTP {error.code} {_error_text(error)}".strip()) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            reason = type(getattr(error, "reason", error)).__name__
            raise OwnerApiError(f"{method} {path.split('?')[0]}: server unreachable ({reason})") from None

    def get(self, path):
        with self._open("GET", path) as response:
            return json.loads(response.read() or b"null")

    def post(self, path, body=None, timeout=None):
        with self._open("POST", path, body, timeout) as response:
            return json.loads(response.read() or b"null")

    def download(self, path, limit):
        """(X-Checksum header, body) of an owner download of at most ``limit`` bytes."""
        with self._open("GET", path) as response:
            data = response.read(limit + 1)
            if len(data) > limit:
                raise OwnerApiError(f"GET {path}: more than {limit} bytes")
            return response.headers.get("X-Checksum"), data


def agent_identity(root):
    """(server_url, host_id) of the agent installed under ``root``; the credential is never returned."""
    path = Path(root) / "credential.json"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise OwnerApiError("agent configuration must be a private regular file")
    value = json.loads(path.read_bytes())
    server, host = value.get("server_url"), value.get("host_id")
    if not isinstance(server, str) or not re.fullmatch(r"https?://[^/?#@]+", server) or not _ID.fullmatch(str(host)):
        raise OwnerApiError("agent configuration has no usable server origin or host id")
    return server, host


def observed(field):
    if isinstance(field, dict) and field.get("status") == "observed":
        return field.get("value")
    return None


def gib(value):
    return "확인 불가" if value is None else f"{value / GIB:.1f} GiB"


def report_rows(report):
    """[(label, value)] of a HW-01 report for display; unknown stays unknown."""
    system, cpu, memory = report["system"], report["cpu"], report.get("memory") or {}
    rows = [("운영체제", " ".join(str(part) for part in (observed(system["os"]), observed(system.get("os_version")),
                                                    observed(system["architecture"])) if part) or "확인 불가"),
            ("실행 환경", str(observed(system["execution_context"]) or "확인 불가")),
            ("CPU", f"{observed(cpu['model']) or '확인 불가'} · 논리 코어 {observed(cpu.get('logical_cores')) or '?'}"),
            ("RAM", f"전체 {gib(observed(memory.get('environment_total_bytes')))} · "
                    f"사용 가능 {gib(observed(memory.get('environment_available_bytes')))}")]
    pools = {pool["id"]: pool for pool in memory.get("pools") or []}
    devices = (report.get("gpu_inventory") or {}).get("devices") or []
    if not devices:
        rows.append(("GPU", "감지 안 됨"))
    for device in devices:
        linked = [pools[item] for item in device.get("memory_pool_ids") or [] if item in pools]
        memory_text = ", ".join(f"{pool['kind']} 사용 가능 {gib(observed(pool['available_bytes']))}" for pool in linked)
        model = observed(device["model"]) or "확인 불가"
        rows.append((f"GPU {device['id']}", model + (f" · {memory_text}" if memory_text else "")))
    return rows


def model_name(candidate):
    info = candidate.get("model_info") or {}
    return info.get("name") or info.get("repo") or candidate["configuration"]["model_id"]


def candidate_details(candidate):
    """Full identity and provenance; missing historical metadata stays unknown."""
    info = candidate.get("model_info") or {}
    config, runtime = candidate["configuration"], candidate["runtime"]
    rows = [("모델", model_name(candidate)), ("식별자", config["model_id"])]
    if info.get("repo"):
        rows.append(("저장소", info["repo"]))
    parameters = []
    for key, label in (("parameters", "전체"), ("active_parameters", "활성")):
        if info.get(key) is not None:
            parameters.append(f"{label} {info[key] / 10**9:g}B")
    rows.append(("규모 / 파일", f"{' · '.join(parameters) or '파라미터 미확인'} · 다운로드 {gib(info.get('size_bytes'))}"))
    rows.append(("실행 설정", f"{runtime['backend']} · {config['quantization']} · 문맥 {config['context_length']:,}"
                 f" · 예상 메모리 {gib(candidate.get('estimated_memory_bytes'))}"))
    evidence = candidate.get("evidence") or {}
    basis = " · ".join(f"{label} {EVIDENCE_KO.get(evidence.get(key), evidence.get(key) or '미확인')}"
                       for key, label in (("memory", "메모리"), ("speed", "속도")))
    rows.append(("검증", f"{candidate.get('execution_validation') or 'NOT_TESTED'} · {basis}"))
    if candidate.get("execution_validation") != "PASSED":
        rows.append(("지원 범위", "메타데이터 기반 실행 후보 · 이 조합의 실행 성공·성능 검증을 뜻하지 않음"))
    score = candidate.get("purpose_score")
    if score:
        coverage = f" · 목적 가중치의 {score['coverage']:.0%}" if score.get("coverage") is not None else ""
        rows.append(("목적 점수", f"{score['value']:.3f} · {score['source']} · 평가 범위 {', '.join(score['benchmarks'])}{coverage}"))
        rows.append(("비교 조건", f"{score['comparison_group']} · 같은 출처/평가군/벤치마크 범위끼리만 점수 비교"))
        if score["source"] in {"leaderboard", "model_card"}:
            rows.append(("점수 한계", "원본/base 모델의 보고값일 수 있으며 선택한 양자화 파일·revision의 실측값이 아님"))
        references = sorted({metric["url"] for metric in candidate.get("metrics", [])
                             if metric.get("url") and metric.get("comparison_group") == score["comparison_group"]
                             and metric.get("benchmark") in score["benchmarks"]})
        if references:
            rows.append(("점수 출처", "\n".join(references)))
    else:
        rows.append(("목적 점수", "미확인 · 메타데이터 호환성/메모리 추정은 품질·속도 실측이 아님"))
    if config["context_length"] < 16384:
        rows.append(("문맥 절충", "16K 미만: 긴 대화·문서에 불리하며 문맥을 줄이면 KV 메모리를 절약할 수 있음"))
    if candidate.get("reasons"):
        rows.append(("판정 근거", "\n".join(candidate["reasons"])))
    return rows


_UNSELECTED = re.compile(r"미선택: (\S+) ")
_BUDGET = re.compile(r"> 예산 ([\d.]+ GiB)")


def recommendation_rows(recommendation):
    """What the owner needs to know about the list: a search that ran, why models were left out, notices."""
    state = recommendation.get("live_search") or {}
    rows = []
    # The default list is not a search: a bare "disabled" has nothing to report, one with a reason does.
    if state and (state.get("status") != "disabled" or state.get("message")):
        status = state.get("status", "unknown")
        label = {"completed": "완료", "partial": "부분 완료", "unavailable": "사용 불가", "disabled": "비활성"}.get(status, status)
        detail = f"{label} ({status})"
        if state.get("formats"):
            detail += " · " + "/".join(state["formats"])
        if state.get("message"):
            detail += " · " + state["message"]
        for key in ("searched", "inspected", "accepted", "failed", "cached"):
            if state.get(key) is not None:
                detail += f" · {key}={state[key]}"
        rows.append(("실시간 검색", detail))
    counts = {}
    for item in recommendation.get("exclusions") or []:
        reason = item.get("reason") or item.get("code") or "unknown"
        counts[reason] = counts.get(reason, 0) + 1
    if counts:
        rows.append(("제외 사유", " · ".join(f"{REASON_KO[reason]} {count}개" if reason in REASON_KO else f"{reason}: {count}"
                                             for reason, count in sorted(counts.items()))))
    # The server names up to five models whose estimate exceeds the memory budget, one notice each: that
    # would bury the list, so they share one line; every other notice stays whole.
    left_out, budget, notices = [], None, []
    for notice in recommendation.get("notices") or []:
        match = _UNSELECTED.match(notice)
        if match:
            left_out.append(match.group(1).rsplit("/", 1)[-1])
            if found := _BUDGET.search(notice):
                budget = found.group(1)
        else:
            notices.append(notice)
    if left_out:
        rows.append(("목록에서 뺌", f"{', '.join(left_out[:3])} 등 · 추정 메모리가 이 PC의 예산"
                     + (f"({budget})" if budget else "") + "을 넘음 · 미실측 추정이라 실행 불가를 확정하지는 않음"))
    rows.extend(("안내", notice) for notice in notices)
    return rows


def candidate_row(index, candidate):
    configuration, runtime, evidence = candidate["configuration"], candidate["runtime"], candidate.get("evidence") or {}
    basis = "·".join(f"{label} {EVIDENCE_KO.get(evidence[key], evidence[key])}"
                     for key, label in (("memory", "메모리"), ("speed", "속도")) if evidence.get(key)) or "-"
    draft = candidate.get("speculative")
    return (str(index), model_name(candidate), f"{runtime['backend']} · {runtime['device_id']}",
            str(configuration["quantization"]), f"{configuration['context_length']:,}",
            gib(candidate["estimated_memory_bytes"]), basis,
            f"초안 {draft['draft_model_id']}" if draft else "-")


def plan_rows(plan):
    rows = []
    for change in plan["changes"]:
        detail = change.get("runtime") or {}
        note = []
        if detail.get("backend"):
            note.append(f"backend {detail['backend']}")
        if extras := detail.get("extra_artifacts"):
            note.append(f"추가 파일 {len(extras)}개")
        if speculative := change.get("speculative"):
            note.append(f"추측 디코딩 초안({speculative['num_draft_tokens']} 토큰)")
        version = change["version"]
        if len(version) == 40 and all(char in "0123456789abcdef" for char in version):
            version = version[:12]  # a pinned commit; the full hash is in the consented plan
        rows.append((change["kind"], f"{change['name']} {version}",
                     f"{change['download_bytes'] / 1024 ** 2:,.0f} MiB", ", ".join(note) or "-"))
    return rows


def total_download(plan):
    return sum(change["download_bytes"] for change in plan["changes"])


def training_datasets(api):
    """Active registered train revisions; recommendation still decides which can run."""
    fields = ("dataset_id", "revision", "format", "checksum", "license", "source", "split")
    return [{key: record[key] for key in fields} for record in api.get("/datasets")
            if record["active"] and record["split"] == "train"]


DATASET_UPLOAD_BYTES = 900 * 1024  # the upload travels in a 1 MiB JSON body


def upload_dataset(api, path):
    """Register a local chat JSONL as the owner's private dataset; the server validates and splits it."""
    path = Path(path).expanduser()
    try:
        if path.stat().st_size > DATASET_UPLOAD_BYTES:
            raise OwnerApiError(f"파일이 너무 큽니다 · 최대 {DATASET_UPLOAD_BYTES // 1024:,} KiB")
        content = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise OwnerApiError("UTF-8 텍스트 파일이 아닙니다") from None
    except OSError as error:
        raise OwnerApiError(f"파일을 읽지 못했습니다 ({error.strerror or error})") from None
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", path.stem).strip("-")[:64] or "dataset"
    return api.post("/datasets/upload", {"name": name, "content": content}, 60)


def same_model(configuration, candidate):
    """A restart never substitutes a different model revision or quantized artifact."""
    other = candidate["configuration"]
    return all(configuration.get(key) == other.get(key)
               for key in ("model_id", "model_revision", "quantization"))


def same_choice(original, candidate):
    """Match the original runtime/configuration; fresh admission and consent are still required."""
    keys = ("model_id", "model_revision", "quantization", "workload", "backend", "backend_version",
            "context_length", "batch_size", "training")
    return (all(original["configuration"].get(key) == candidate["configuration"].get(key) for key in keys)
            and original.get("speculative") == candidate.get("speculative")
            and all(original["runtime"].get(key) == candidate["runtime"].get(key)
                    for key in ("backend", "device_id", "profile_id")))


def model_stem(candidate):
    """The model's name without publisher, file format and quantization parts ('qwen3-8b')."""
    info = candidate.get("model_info") or {}
    name = (info.get("repo") or info.get("name") or candidate["configuration"]["model_id"]).rsplit("/", 1)[-1]
    parts = [part for part in re.split(r"[-_]+", name.casefold()) if part]
    while len(parts) > 1 and _PACKAGING.fullmatch(parts[-1]):
        parts.pop()
    return "-".join(parts)


def weight_bits(candidate):
    """The leading bit width a quantization name states (Q4_K_M and 4bit are both 4), or None."""
    match = re.search(r"\d+", str(candidate["configuration"].get("quantization") or ""))
    return int(match.group()) if match else None


def tuning_variants(recommendation, candidate):
    """[{engine, draft, mode, candidate}] to measure for the chosen model on this host.

    The chosen configuration's engine first, then the same model (name stem and weight bits) on every
    other GPU engine of the recommendation at the same context; a CPU choice is tuned alone. Each engine
    runs with a draft model (`mode` is the plan's speculative mode: the granted draft, or a probe the
    server may refuse) and without one.
    """
    backend = candidate["runtime"]["backend"]
    engines = {backend: candidate}
    if backend != "cpu":
        identity = model_stem(candidate), weight_bits(candidate), candidate["configuration"]["context_length"]
        siblings = sorted(
            (item for item in recommendation["candidates"]
             if item["runtime"]["backend"] not in ("cpu", backend) and item["configuration"]["workload"] == "inference"
             and (model_stem(item), weight_bits(item), item["configuration"]["context_length"]) == identity),
            key=lambda item: (item.get("source") != candidate.get("source"), item["estimated_memory_bytes"] or 0,
                              item["candidate_id"]))
        for item in siblings:
            engines.setdefault(item["runtime"]["backend"], item)
    variants = []
    for engine, item in engines.items():
        granted = item.get("speculative") is not None
        variants.append({"engine": engine, "draft": True, "mode": "default" if granted else "probe", "candidate": item})
        variants.append({"engine": engine, "draft": False, "mode": "off" if granted else "default", "candidate": item})
    return variants


TUNING_FILE = "tuning.json"
_TUNING_SCHEMA = "tuning-v2"
MAX_DRAFT_TOKENS = 8
MIN_DRAFT_COST = 0.005
_ACCEPTANCE = re.compile(r"^Draft acceptance: (\d+)/(\d+) drafted tokens accepted", re.MULTILINE)


def draft_yield(alpha, tokens):
    """Expected tokens per target-model run with `tokens` drafted ones (Leviathan et al. 2023, Eq. 1)."""
    return tokens + 1 if alpha >= 1 else (1 - alpha ** (tokens + 1)) / (1 - alpha)


def acceptance_probability(ratio, tokens):
    """Per-token acceptance α behind an observed accepted/drafted ratio when every step drafts `tokens` and stops
    at the first rejection: E[accepted] / tokens = (S(α, tokens) − 1) / tokens, increasing in α."""
    if ratio <= 0 or ratio >= 1:
        return min(max(ratio, 0.0), 1.0)
    low, high = 0.0, 1.0
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if (draft_yield(middle, tokens) - 1) / tokens < ratio else (low, middle)
    return (low + high) / 2


def expected_speedup(alpha, tokens, cost, fixed=0.0):
    """Walltime improvement of speculative decoding over plain decoding: Theorem 3.8 of Leviathan et al. (2023)
    with an optional fixed cost per step (`fixed`, in target-model runs) the theorem leaves out."""
    return draft_yield(alpha, tokens) / (1 + fixed + tokens * cost)


def effective_cost(alpha, tokens, speedup):
    """The draft cost c for which Theorem 3.8 reproduces a measured speedup; it absorbs the runtime's overheads."""
    return max(MIN_DRAFT_COST, (draft_yield(alpha, tokens) / speedup - 1) / tokens)


def best_draft_tokens(alpha, cost, fixed=0.0):
    """The draft-token count the model predicts fastest (the smaller one on a tie)."""
    return max(range(1, MAX_DRAFT_TOKENS + 1),
               key=lambda tokens: (expected_speedup(alpha, tokens, cost, fixed), -tokens))


def step_costs(alpha, first, second):
    """(fixed cost per step, cost per draft token), both ≥ 0, that fit two measured (draft tokens, speedup) points
    to S(α, γ) / (1 + fixed + γ·cost): exactly when both come out non-negative, else by least squares with the
    negative one held at 0 (measurement noise around a cost of zero)."""
    (tokens_a, speedup_a), (tokens_b, speedup_b) = first, second
    time_a, time_b = draft_yield(alpha, tokens_a) / speedup_a - 1, draft_yield(alpha, tokens_b) / speedup_b - 1
    cost = (time_a - time_b) / (tokens_a - tokens_b)
    fixed = time_a - tokens_a * cost
    if fixed < 0:
        return 0.0, max(0.0, (tokens_a * time_a + tokens_b * time_b) / (tokens_a ** 2 + tokens_b ** 2))
    if cost < 0:
        return max(0.0, (time_a + time_b) / 2), 0.0
    return fixed, cost


def draft_acceptance(logs_text):
    """(accepted, drafted) of a session's `Draft acceptance:` log line, or None."""
    if match := _ACCEPTANCE.search(logs_text):
        return int(match.group(1)), int(match.group(2))
    return None


def tuning_key(candidate):
    """One model file on one runtime profile: what a remembered tuning result applies to."""
    configuration = candidate["configuration"]
    return "|".join((configuration["model_id"], configuration["model_revision"], str(configuration["quantization"]),
                     candidate["runtime"]["profile_id"]))


def tuned_mode(entry, candidate):
    """The plan's speculative mode that reproduces a remembered draft choice for this candidate."""
    granted = candidate.get("speculative") is not None
    if entry["draft"]:
        return "default" if granted else "probe"
    return "off" if granted else "default"


def hardware_fingerprint(report):
    """Stable tuning conditions, not transient free memory or a physical GPU identifier."""
    devices = (report.get("gpu_inventory") or {}).get("devices") or []
    pools = {pool["id"]: observed(pool.get("total_bytes")) for pool in (report.get("memory") or {}).get("pools", [])
             if pool.get("kind") == "dedicated_vram"}
    def gpu_key(device):
        name = str(observed(device.get("model")))
        if observed(device.get("vendor")) != "nvidia":
            return name
        capacities = sorted(str(pools[key]) for key in device.get("memory_pool_ids", []) if key in pools)
        return f"{name}/{observed(device.get('driver_version'))}/{','.join(capacities)}"

    return "|".join(str(part) for part in (
        observed((report.get("cpu") or {}).get("model")),
        observed((report.get("memory") or {}).get("environment_total_bytes")),
        *sorted(gpu_key(device) for device in devices)))


def load_tuning(root, hardware):
    """{tuning_key: {purpose: entry}} this PC measured on this hardware; {} when absent, unreadable or from
    other parts. Malformed entries are left out."""
    path = Path(root) / TUNING_FILE
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 1024 * 1024:
            return {}
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    if (not isinstance(value, dict) or value.get("schema_version") != _TUNING_SCHEMA
            or value.get("hardware") != hardware or not isinstance(value.get("entries"), dict)):
        return {}

    def number(item):
        return type(item) in (int, float) and math.isfinite(item)

    def valid(purpose, entry):
        if not isinstance(entry, dict):
            return False
        faster, spread, tokens = entry.get("faster"), entry.get("spread"), entry.get("draft_tokens")
        return (type(entry.get("draft")) is bool and number(entry.get("speed"))
                and isinstance(entry.get("label"), str) and type(entry.get("context")) is int
                and entry.get("purpose") == purpose
                and (type(tokens) is int and 1 <= tokens <= MAX_DRAFT_TOKENS if entry["draft"] else tokens is None)
                and (spread is None or isinstance(spread, list) and len(spread) == 2 and all(map(number, spread)))
                and (entry.get("acceptance") is None or number(entry["acceptance"]))
                and (faster is None or isinstance(faster, dict) and isinstance(faster.get("label"), str)
                     and number(faster.get("speed"))))

    found = {}
    for key, purposes in value["entries"].items():
        if isinstance(purposes, dict):
            kept = {purpose: entry for purpose, entry in purposes.items() if valid(purpose, entry)}
            if kept:
                found[key] = kept
    return found


def save_tuning(root, hardware, entries):
    """Add {tuning_key: {purpose: entry}} to this hardware's private file, replacing the same purposes;
    results from other hardware are not carried over."""
    path = Path(root) / TUNING_FILE
    merged = load_tuning(root, hardware)
    for key, purposes in entries.items():
        merged[key] = merged.get(key, {}) | purposes
    data = json.dumps({"schema_version": _TUNING_SCHEMA, "hardware": hardware, "entries": merged},
                      ensure_ascii=False, indent=1).encode("utf-8")
    temporary = path.with_name(f".{TUNING_FILE}.{uuid.uuid4().hex}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def job_request(host_id, recommendation, candidate, plan, consent, workload, dataset, prompt, max_tokens, chat,
                idle_timeout=600, adapter_job_id=None):
    """POST /jobs body for the consented plan; inference input only for inference/chat."""
    job_input = None
    if workload not in TRAINING:
        job_input = {"prompt": prompt, "max_tokens": max_tokens}
        if chat:
            job_input |= {"mode": "chat", "idle_timeout_seconds": idle_timeout}
            if adapter_job_id is not None:
                job_input["adapter_job_id"] = adapter_job_id
    return {"host_id": host_id, "recommendation_id": recommendation["recommendation_id"],
            "candidate_id": candidate["candidate_id"], "plan_id": plan["plan_id"], "consent_id": consent["consent_id"],
            "configuration": candidate["configuration"], "dataset": dataset if workload in TRAINING else None,
            "input": job_input}


_PROGRESS = re.compile(r"Progress: (.+)\Z")
_STAGE_KO = {"runtime": "런타임", "model": "모델", "draft": "초안 모델", "adapter": "어댑터"}


def progress_text(message):
    """What the agent is doing, from one of its `Progress:` log lines; None for any other line."""
    match = _PROGRESS.match(message)
    if not match:
        return None
    fields = dict(item.split("=", 1) for item in match.group(1).split() if "=" in item)
    phase, stage = fields.get("phase"), fields.get("stage")
    if phase in ("download", "verify"):
        try:
            done, total = int(fields["done_bytes"]), int(fields.get("total_bytes", 0))
        except (KeyError, ValueError):
            return None
        name = _STAGE_KO.get(stage, "파일")
        if phase == "verify":
            # Re-hashing cached files is quick and reported rarely: say what is checked, not a stale 0%.
            share = f" ({done / total:.0%})" if total > 0 and done * 100 >= total else ""
            return f"{name} 받아 둔 파일 확인 중 · {(total or done) / 1024 ** 2:,.0f} MiB{share}"
        amount = f"{done / 1024 ** 2:,.0f} MiB"
        if total > 0:
            amount = f"{done / 1024 ** 2:,.0f} / {total / 1024 ** 2:,.0f} MiB ({min(done / total, 1):.0%})"
        return f"{name} 받는 중 · {amount}"
    if phase == "train":
        steps = fields.get("iterations")
        return "학습 중" + (f" · {steps} 스텝" if steps else "") + " · 학습 전후 평가 포함"
    if phase == "load":
        return "런타임을 설치하고 학습 데이터를 받는 중" if stage == "dataset" else "모델을 메모리에 올려 실행하는 중"
    return {"ready": "모델 준비 완료 · 첫 답변 생성 중", "upload": "어댑터를 서버에 올리는 중"}.get(phase)


def performance(logs_text):
    if match := _PERFORMANCE.search(logs_text):
        return dict(item.split("=", 1) for item in match.group(1).split() if "=" in item)
    return {}


def output_preview(logs):
    """The model's answer as the agent reported it in the job log (already path-masked), or None."""
    for entry in logs:
        if match := _PREVIEW.match(entry["message"]):
            return match.group(1).strip()
    return None


def training_rows(metrics):
    def number(value, digits=3):
        return "-" if value is None else f"{value:.{digits}f}"

    def size(value):
        return "-" if value is None else f"{value / 1024 ** 3:.2f} GiB"

    items = metrics.get("eval_items", "-")
    rows = [("검증 손실", f"{number(metrics.get('validation_loss_before'))} → {number(metrics.get('validation_loss_after'))}")]
    if metrics.get("evaluation_scope") == "validation_prompt_responses":
        scope = f"학습에 쓰지 않은 검증 질문 {items}개의 응답을 전후로 비교(자동 채점 없음 · 직접 읽고 판단)"
    else:
        rows.append(("키워드 적중", f"{metrics.get('keyword_hits_before', '-')}/{items} → "
                                    f"{metrics.get('keyword_hits_after', '-')}/{items}"))
        scope = "학습한 사실을 외웠는지 확인하는 샘플 평가(일반 능력 향상 아님)"
    return rows + [("학습 루프", f"{number(metrics.get('seconds'), 1)}초 ({metrics.get('iters', '-')}회 반복)"),
                   ("최대 프레임워크 메모리", size(metrics.get("peak_memory_bytes"))),
                   ("최대 RSS", size(metrics.get("peak_rss_bytes"))),
                   ("평가 범위", scope)]


def download_adapters(api, job_id, artifacts, directory):
    """Save the server-stored adapters into a new or empty private directory.

    Every file is downloaded and checked against the recorded SHA-256 before any is written."""
    directory = Path(directory).expanduser()
    verified = []
    for artifact in artifacts:
        if artifact.get("kind") != "adapter":
            continue
        name = artifact.get("file_name") or ""
        if not artifact.get("stored") or not _FILE.fullmatch(name):
            raise OwnerApiError("서버에 보관되지 않은 어댑터입니다")
        header, data = api.download(f"/jobs/{job_id}/artifacts/{artifact['artifact_id']}", artifact["size_bytes"])
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if len(data) != artifact["size_bytes"] or digest != artifact["checksum"] or header != digest:
            raise OwnerApiError(f"{name}의 SHA-256이 기록과 다릅니다; 아무 파일도 저장하지 않았습니다")
        verified.append((name, data, digest))
    if not verified:
        raise OwnerApiError("이 작업에는 내려받을 어댑터가 없습니다")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise OwnerApiError(f"{directory}는 비어 있어야 합니다")
    for name, data, _ in verified:
        descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
    return [(name, len(data), digest) for name, data, digest in verified]
