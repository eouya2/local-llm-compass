"""Owner-side API client and display helpers for the terminal app (stdlib only).

The local stack's web proxy authorizes header-less loopback requests as its single owner, exactly as it
does for the browser UI on this PC (README: owner token D1). Nothing here holds an owner token; the
agent's own credential file is read only for this PC's server origin and host id.
"""
from __future__ import annotations

import hashlib
import json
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
DEFAULT_DATASET = "compass-ko-sample-v1"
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
             "license_not_allowed": "허용하지 않는 라이선스"}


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


def recommendation_rows(recommendation):
    """Diagnostics remain visible even when curated or partially discovered candidates are ready."""
    state = recommendation.get("live_search") or {}
    rows = []
    if state:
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
        rows.append(("제외 사유", " · ".join(f"{REASON_KO.get(reason, reason)} ({reason}): {count}"
                                             if reason in REASON_KO else f"{reason}: {count}"
                                             for reason, count in sorted(counts.items()))))
    rows.extend(("안내", notice) for notice in recommendation.get("notices") or [])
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


def active_dataset(api, dataset_id=DEFAULT_DATASET):
    matches = [item for item in api.get("/datasets")
               if item["dataset_id"] == dataset_id and item["active"] and item["split"] == "train"]
    if len(matches) != 1:
        raise OwnerApiError(f"학습 데이터셋 {dataset_id}의 활성 revision이 1개가 아닙니다 ({len(matches)}개)")
    return {key: matches[0][key] for key in ("dataset_id", "revision", "format", "checksum", "license", "source", "split")}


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


def job_request(host_id, recommendation, candidate, plan, consent, workload, dataset, prompt, max_tokens, chat,
                idle_timeout=600):
    """POST /jobs body for the consented plan; inference input only for inference/chat."""
    job_input = None
    if workload not in TRAINING:
        job_input = {"prompt": prompt, "max_tokens": max_tokens}
        if chat:
            job_input |= {"mode": "chat", "idle_timeout_seconds": idle_timeout}
    return {"host_id": host_id, "recommendation_id": recommendation["recommendation_id"],
            "candidate_id": candidate["candidate_id"], "plan_id": plan["plan_id"], "consent_id": consent["consent_id"],
            "configuration": candidate["configuration"], "dataset": dataset if workload in TRAINING else None,
            "input": job_input}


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

    return [("검증 손실", f"{number(metrics.get('validation_loss_before'))} → {number(metrics.get('validation_loss_after'))}"),
            ("키워드 적중", f"{metrics.get('keyword_hits_before', '-')} → {metrics.get('keyword_hits_after', '-')}"
                         f" / {metrics.get('eval_items', '-')}"),
            ("학습 시간", f"{number(metrics.get('seconds'), 1)}초 ({metrics.get('iters', '-')}회 반복)"),
            ("최대 프레임워크 메모리", size(metrics.get("peak_memory_bytes"))),
            ("최대 RSS", size(metrics.get("peak_rss_bytes"))),
            ("평가 범위", "학습한 사실을 외웠는지 확인하는 샘플 평가(일반 능력 향상 아님)")]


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
