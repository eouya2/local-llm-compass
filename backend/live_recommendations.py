"""Purpose-driven, figures-backed recommendations; remote cards remain inert data."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
import math
import os
from pathlib import Path
import re

import httpx2
from huggingface_hub import get_session
from huggingface_hub.utils import build_hf_headers

import catalog as c
import model_discovery as d
from model_manifests import RESOLVE
from recommendation_adapter import Inputs
from runtime_profiles import engine

# Values are normalized accuracies, never blended between sources or evaluation setups.
WEIGHTS = {
    "chat_ko": {"ifeval": 3, "mmlu_pro": 2, "bbh": 2, "kmmlu": 3, "global_mmlu_ko_en": 3},
    "chat": {"ifeval": 3, "mmlu_pro": 2, "bbh": 2},
    "coding": {"humaneval": 3, "mbpp": 2, "livecodebench": 3, "bbh": 1},
    "reasoning": {"math_lvl_5": 3, "gpqa": 3, "gsm8k": 2, "math": 2},
    "docs": {"ifeval": 3, "musr": 2, "mmlu_pro": 2},
}
QUERY = {"chat_ko": "instruct", "chat": "instruct", "coding": "coder", "reasoning": "reasoning", "docs": "instruct"}
BENCHMARKS = {
    "ifeval": "ifeval", "mmlupro": "mmlu_pro", "bbh": "bbh", "kmmlu": "kmmlu",
    "humaneval": "humaneval", "mbpp": "mbpp", "livecodebench": "livecodebench",
    "mathlvl5": "math_lvl_5", "gpqa": "gpqa", "gsm8k": "gsm8k", "math": "math", "musr": "musr",
}
LEADERBOARD = "https://huggingface.co/datasets/open-llm-leaderboard/contents"
CARD_CAP = 512 * 1024
LIVE_SECONDS = 25
REPOS_PER_FORMAT = 6


def normalized(value):
    return re.sub(r"[^a-z0-9]", "", value.lower())


def benchmark(value):
    # Do not silently equate e.g. HumanEval+ with HumanEval, GPQA Diamond with GPQA,
    # different shots, CoT, pass@k, or translated variants.
    label = value.strip().strip("*` ")
    if re.search(r"[^A-Za-z0-9 _-]", label):
        return None
    return BENCHMARKS.get(normalized(label))


def number(value):
    value = value.strip().strip("* ")
    if not re.fullmatch(r"(?:\d{1,3}(?:\.\d+)?|\.\d+)\s*%?", value):
        return None
    result = float(value.rstrip("% "))
    # Bare <=1 is scale-ambiguous in a markdown percentage table; reject it.
    if not value.endswith("%") and result <= 1:
        return None
    return result / 100 if 0 <= result <= 100 else None


def card_metrics(text, repo, revision):
    """Only numeric cells at the exact model/benchmark intersection of a markdown table.

    Each table has its own setup group. We never compare scores from separate model cards,
    guess a model column, parse prose/images, or execute snippets from a card.
    """
    name = normalized(repo.split("/", 1)[1])
    url = f"https://huggingface.co/{repo}/blob/{revision}/README.md"
    lines = text.splitlines()
    result = []
    fence = None
    for index in range(len(lines) - 2):
        marker = re.match(r"^\s*(`{3,}|~{3,})", lines[index])
        if marker:
            if fence is None:
                fence = marker.group(1)[0]
            elif marker.group(1)[0] == fence:
                fence = None
            continue
        if fence is not None:
            continue
        header = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
        divider = [cell.strip() for cell in lines[index + 1].strip().strip("|").split("|")]
        if len(header) < 2 or len(divider) != len(header) or not all(re.fullmatch(r":?-{3,}:?", x) for x in divider):
            continue
        group = f"model_card:{repo}@{revision}:table-{index}"
        model_columns = [i for i, label in enumerate(header) if normalized(label.strip("*` ")) == name]
        benchmark_columns = [(i, benchmark(label)) for i, label in enumerate(header) if benchmark(label)]
        for line in lines[index + 2:]:
            if "|" not in line or not line.strip():
                break
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) != len(header):
                break
            pairs = []
            if len(model_columns) == 1 and (key := benchmark(cells[0])):
                pairs.append((key, cells[model_columns[0]]))
            elif normalized(cells[0].strip("*` ")) == name:
                pairs.extend((key, cells[column]) for column, key in benchmark_columns)
            for key, cell in pairs:
                if (value := number(cell)) is not None:
                    result.append({"benchmark": key, "value": value, "source": "model_card", "url": url,
                                   "comparison_group": group})
    # Conflicting/duplicated benchmark rows within a setup are ambiguous, not extra votes.
    counts = Counter((item["comparison_group"], item["benchmark"]) for item in result)
    return [item for item in result if counts[item["comparison_group"], item["benchmark"]] == 1]


def leaderboard_metrics(row, repo):
    if row.get("fullname") != repo:
        return []
    result = []
    for column in ("IFEval", "BBH", "MATH Lvl 5", "GPQA", "MUSR", "MMLU-PRO"):
        value = row.get(column)
        if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 100:
            continue
        result.append({"benchmark": benchmark(column), "value": float(value) / 100,
                       "source": "leaderboard", "url": LEADERBOARD,
                       "comparison_group": "open-llm-leaderboard-v2:archived"})
    return result


def fetch_leaderboard(hub, repo):
    hub.check_deadline()
    try:
        response = get_session().get("https://datasets-server.huggingface.co/filter", params={
            "dataset": "open-llm-leaderboard/contents", "config": "default", "split": "train",
            "where": f'"fullname" = \'{repo}\'', "length": 2},
            headers=build_hf_headers(token=hub.token), timeout=hub.timeout())
        if response.status_code in (400, 404, 422):
            return []  # archive/filter not available; the card may still provide figures
        response.raise_for_status()
        rows = response.json().get("rows", [])
        return leaderboard_metrics(rows[0]["row"], repo) if len(rows) == 1 else []
    except (httpx2.HTTPError, ValueError, KeyError, TypeError):
        raise d.HubUnavailable from None


def figures(hub, policy, repo):
    try:
        info = hub.info(repo)
        if info.gated:
            return []
        base = d.trusted_base_repo(info, policy)
        if base and base != repo:
            info = hub.info(base)
            if info.gated:
                return []
        if not d.REPO.fullmatch(info.id or "") or not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
            return []
        metrics = fetch_leaderboard(hub, info.id)
        sibling = next((s for s in info.siblings or [] if s.rfilename == "README.md"), None)
        if sibling is not None and sibling.size is not None and sibling.size <= CARD_CAP:
            text = d.download(hub, RESOLVE.format(repo=info.id, revision=info.sha, path="README.md"), sibling.size)
            metrics += card_metrics(text.decode("utf-8", errors="replace"), info.id, info.sha)
        return metrics
    except d.Excluded:
        return []


def measured_metrics(records, inputs_path):
    if not inputs_path:
        return {}
    inputs = Inputs.model_validate_json(Path(inputs_path).read_bytes())
    measured = {}
    for record in records:
        for option in inputs.options:
            if ((option.model_id, option.model_revision, option.model_checksum)
                    != (record["model_id"], record["revision"], record["checksum"])):
                continue
            value = option.quality
            if value is not None and not value.estimated:
                measured[record["model_id"]] = [{"benchmark": (
                    "global_mmlu_ko_en" if value.comparison_group.startswith("global-mmlu@")
                    and ":ko200+en200:" in value.comparison_group else "measured_accuracy"), "value": value.score,
                    "source": "measured", "url": value.reference, "comparison_group": value.comparison_group}]
                break
    return measured


def purpose_scores(metrics, purpose):
    groups = defaultdict(dict)
    for item in metrics:
        if item["benchmark"] in WEIGHTS[purpose]:
            groups[item["source"], item["comparison_group"]][item["benchmark"]] = item["value"]
    return [{"value": sum(value * WEIGHTS[purpose][key] for key, value in values.items())
                       / sum(WEIGHTS[purpose][key] for key in values),
             "source": source, "comparison_group": group, "benchmarks": sorted(values)}
            for (source, group), values in groups.items()]


def score_key(score):
    return score["source"], score["comparison_group"], tuple(score["benchmarks"])


def annotate(candidates, metrics, records, purpose, priority):
    by_id = {record["model_id"]: record for record in records}
    scores = {model_id: purpose_scores(items, purpose) for model_id, items in metrics.items()}
    coverage = defaultdict(set)
    for candidate in candidates:
        identifier = candidate["configuration"]["model_id"]
        for score in scores.get(identifier, []):
            coverage[score_key(score)].add(identifier)
    source_order = {"measured": 0, "leaderboard": 1, "model_card": 2}
    shared = min(coverage, key=lambda key: (-len(coverage[key]), source_order[key[0]], key)) if coverage else None
    for candidate in candidates:
        identifier = candidate["configuration"]["model_id"]
        candidate["source"] = "live" if by_id[identifier].get("origin") == "discovered" else "curated"
        candidate["metrics"] = metrics.get(identifier, [])
        options = scores.get(identifier, [])
        score = next((value for value in options if score_key(value) == shared), None)
        candidate["purpose_score"] = score or (options[0] if options else None)
        if score is not None:
            candidate["reasons"].append("목적 점수는 같은 출처·평가 설정·벤치마크 범위에서만 비교합니다.")
        else:
            candidate["reasons"].append("공통 목적 평가 수치가 없어 기존 품질 근거/추정 순위를 유지합니다.")
        if by_id[identifier].get("generation_defaults") is None:
            candidate["reasons"].append("공식 샘플링 설정을 확인하지 못해 런타임 기본 프리셋을 사용합니다. 모델별 최적값이라는 뜻은 아닙니다.")
        else:
            candidate["reasons"].append("공식 샘플링 설정을 사용합니다. 미지원·잘못된 선택 항목은 생략될 수 있으며 실측 최적화 주장은 아닙니다.")
    if priority == "quality" and shared is not None:
        def rank(candidate):
            score = candidate["purpose_score"]
            return (0, -score["value"]) if score and score_key(score) == shared else (1, 0)
        candidates.sort(key=rank)  # stable: preserve evidence-based fallback order
    return candidates


def formats_for(runtimes):
    formats = {engine(selection["runtime"])[1] for selection in runtimes}
    return [value for value in ("mlx", "gguf") if value in formats]


def search_live(hub, policy, formats, purpose, fetched_at):
    records, exclusions = [], []
    for model_format in formats:
        tasks = [(publisher, sort) for publisher in policy.publishers[model_format]
                 for sort in ("trendingScore", "downloads")]
        with ThreadPoolExecutor(d.WORKERS) as pool:
            listed = list(pool.map(lambda task: hub.search(task[0], model_format, QUERY[purpose], 2, task[1]), tasks))
        # Round-robin the two rankings and publishers, rather than replacing trending with downloads.
        repos = list(dict.fromkeys(stub.id for batch in zip_longest(*listed) for stub in batch if stub is not None
                                  if stub.id.split("/", 1)[0].lower()
                                  in {p.lower() for p in policy.publishers[model_format]}))[:REPOS_PER_FORMAT]
        with ThreadPoolExecutor(d.WORKERS) as pool:
            outcomes = list(pool.map(lambda repo: d.evaluate(hub, policy, model_format, repo, fetched_at), repos))
        for outcome in outcomes:
            if "record" in outcome:
                records.append(outcome["record"])
            else:
                exclusions.append({"repo": outcome["excluded"]["repo"], "reason": outcome["excluded"]["reason"]})
    return records, exclusions


def register_records(connection, records, metrics):
    """Register only figures-backed records; keep curated identities for identical artifacts."""
    result = {}
    for record in records:
        identifier = record["model_id"]
        if not metrics.get(identifier):
            continue
        existing = c.execute(connection, """SELECT model_id FROM model_revisions
            WHERE active AND checksum=:checksum ORDER BY model_id LIMIT 1""", checksum=record["checksum"]).scalar()
        if existing:
            result.setdefault(existing, metrics[identifier])
            continue
        same = c.execute(connection, """SELECT checksum,size_bytes,source FROM model_revisions
            WHERE model_id=:id AND revision=:rev""", id=identifier, rev=record["revision"]).first()
        if same is not None and tuple(same) != (record["checksum"], record["size_bytes"], record["source"]):
            raise ValueError("Immutable catalog metadata differs")
        if same is None:
            c.register(connection, "models", record)
        result[identifier] = metrics[identifier]
    return result


def prepare(connection, records, runtimes, request):
    """Remote collection completes before catalog writes, so an outage never imports partial results."""
    metrics = measured_metrics(records, os.environ.get("REC08_CPU_INPUTS"))
    formats = formats_for(runtimes)
    state = {"status": "disabled", "formats": formats, "fetched_at": None, "message": None}
    exclusions = []
    if request.get("live_search", True) and runtimes:
        state.update(status="completed", fetched_at=d.utc_now(),
                     message="허용 게시자의 인기·다운로드 상위 표본을 검색했습니다(형식당 최대 6개 저장소, 전체 탐색 아님).")
        hub, policy = d.Hub(deadline_seconds=LIVE_SECONDS), d.load_policy()
        try:
            found, exclusions = search_live(hub, policy, formats, request.get("purpose", "chat_ko"), state["fetched_at"])
            combined = {record["model_id"]: record for record in [*records, *found]}
            remote_metrics = {}
            # Per-request cache prevents repeated base-card reads for multiple quantized formats.
            cache = {}
            for identifier, record in combined.items():
                if identifier in metrics:
                    continue
                repo = (record.get("hf") or {}).get("repo")
                if repo is None:
                    continue
                if repo not in cache:
                    cache[repo] = figures(hub, policy, repo)
                remote_metrics[identifier] = cache[repo]
            metrics.update(remote_metrics)
        except d.HubUnavailable:
            state.update(status="unavailable", message="HF_UNAVAILABLE: 실시간 검색 연결/시간 제한 오류. 실측 카탈로그만 사용합니다. HF_TOKEN(선택): https://huggingface.co/docs/hub/security-tokens")
            # No remote partial figures, no catalog writes after a failed collection.
            metrics = measured_metrics(records, os.environ.get("REC08_CPU_INPUTS"))
            return metrics, exclusions, state
        for record in found:
            if not metrics.get(record["model_id"]):
                exclusions.append({"model_id": record["model_id"], "repo": record["hf"]["repo"],
                                   "reason": "no_performance_figures"})
        for identifier, items in register_records(connection, found, metrics).items():
            metrics.setdefault(identifier, []).extend(item for item in items if item not in metrics[identifier])
    return metrics, exclusions, state
