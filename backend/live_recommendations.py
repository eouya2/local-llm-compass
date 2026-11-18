"""Purpose-driven, figures-backed recommendations; remote cards remain inert data."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import zip_longest
import hashlib
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import httpx2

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
RANKING_SAMPLE = 80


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
        raw = column + " Raw" in row
        value = row.get(column + " Raw" if raw else column)
        scale = 1 if raw else 100
        if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= scale:
            continue
        result.append({"benchmark": benchmark(column), "value": float(value) / scale,
                       "source": "leaderboard", "url": LEADERBOARD,
                       "comparison_group": "open-llm-leaderboard-v2:"
                           + ("raw:" if raw else "normalized:") + row.get("Precision", "unspecified")})
    return result


def select_leaderboard_row(rows, repo):
    """Do not discard a model just because the archive measured both bf16 and fp16.

    Prefer original, unflagged bf16; otherwise fp16, in a separate comparison group.
    A tied ambiguous revision is excluded, never averaged or cherry-picked by score.
    """
    for precision in ("bfloat16", "float16"):
        eligible = [row for row in rows if row.get("fullname") == repo
                    and row.get("Precision") == precision and row.get("Weight type") == "Original"
                    and not row.get("Flagged") and not row.get("Merged")]
        if eligible:
            latest = max(row.get("Submission Date") or "" for row in eligible)
            latest_rows = [row for row in eligible if (row.get("Submission Date") or "") == latest]
            return latest_rows[0] if len(latest_rows) == 1 else None
    return None


def archive_rows(content, repos):
    """Decode verified local Parquet only; never load httpfs or install remote extensions."""
    import duckdb

    with NamedTemporaryFile(suffix=".parquet") as archive:
        archive.write(content)
        archive.flush()
        with duckdb.connect(config={"threads": 1, "memory_limit": "64MB",
                                    "autoinstall_known_extensions": False,
                                    "autoload_known_extensions": False}) as connection:
            query = "SELECT * FROM read_parquet(?) WHERE fullname IN (" + ",".join("?" for _ in repos) + ")"
            result = connection.execute(query, [archive.name, *repos])
            columns = [column[0] for column in result.description]
            return [dict(zip(columns, row)) for row in result.fetchall()]


def fetch_leaderboards(hub, repos):
    """Read the small official archived dataset once; never invoke slow viewer SQL/filter."""
    import duckdb

    repos = sorted(set(repos))
    if not repos:
        return {}
    if any(not d.REPO.fullmatch(repo) for repo in repos):
        raise ValueError("Invalid leaderboard repo")
    hub.check_deadline()
    try:
        info = hub.api.dataset_info("open-llm-leaderboard/contents", files_metadata=True,
                                    token=hub.token, timeout=hub.timeout())
        if not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
            raise d.HubUnavailable("leaderboard_revision_invalid")
        path = "data/train-00000-of-00001.parquet"
        sibling = next((item for item in info.siblings or [] if item.rfilename == path), None)
        if (sibling is None or sibling.lfs is None or not sibling.size or sibling.size > 4 * 1024 * 1024
                or not re.fullmatch(r"[a-f0-9]{64}", sibling.lfs.sha256 or "")):
            raise d.HubUnavailable("leaderboard_archive_metadata_invalid")
        url = f"https://huggingface.co/datasets/open-llm-leaderboard/contents/resolve/{info.sha}/{path}"
        content = d.download(hub, url, sibling.size)
        if hashlib.sha256(content).hexdigest() != sibling.lfs.sha256:
            raise d.HubUnavailable("leaderboard_archive_checksum_mismatch")
        rows = archive_rows(content, repos)
        result = {}
        for repo in repos:
            row = select_leaderboard_row(rows, repo)
            result[repo] = leaderboard_metrics(row, repo) if row else []
            for item in result[repo]:
                item["url"] = f"{LEADERBOARD}/blob/{info.sha}/{path}"
                item["comparison_group"] += "@" + info.sha
        return result
    except (httpx2.HTTPError, OSError, ValueError, TypeError, duckdb.Error) as error:
        raise d.HubUnavailable("leaderboard_archive:" + type(error).__name__) from None


def info_figures(hub, info):
    metrics = getattr(hub, "leaderboard_by_repo", {}).get(info.id)
    if metrics is None:
        metrics = fetch_leaderboards(hub, [info.id]).get(info.id, [])
    if metrics:
        return metrics  # standardized figures suffice; do not fetch duplicate self-reported cards
    sibling = next((s for s in info.siblings or [] if s.rfilename == "README.md"), None)
    if sibling is not None and sibling.size is not None and sibling.size <= CARD_CAP:
        text = d.download(hub, RESOLVE.format(repo=info.id, revision=info.sha, path="README.md"), sibling.size)
        return card_metrics(text.decode("utf-8", errors="replace"), info.id, info.sha)
    return []


def figures(hub, policy, repo):
    cached = getattr(hub, "figures_by_repo", {})
    if repo in cached:
        return cached[repo]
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
        return info_figures(hub, info)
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
        if any(item["source"] == "leaderboard" for item in candidate["metrics"]):
            candidate["reasons"].append("리더보드 수치는 원본 비양자화 base 모델의 과거 평가입니다. 이 최신 revision/양자화 파일의 실측 성능이 아닙니다.")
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
    tasks = [(model_format, sort) for model_format in formats for sort in ("trendingScore", "downloads")]
    with ThreadPoolExecutor(d.WORKERS) as pool:
        listed = list(pool.map(lambda task: hub.search(
            None, task[0], QUERY[purpose], RANKING_SAMPLE, task[1]), tasks))
    selected = []
    for model_format in formats:
        batches = [batch for task, batch in zip(tasks, listed) if task[0] == model_format]
        approved = {publisher.lower() for publisher in policy.publishers[model_format]}
        repos = list(dict.fromkeys(stub.id for batch in zip_longest(*batches) for stub in batch
                                  if stub is not None and d.REPO.fullmatch(stub.id or "")
                                  and stub.id.split("/", 1)[0].lower() in approved))[:REPOS_PER_FORMAT]
        selected.extend((model_format, repo) for repo in repos)

    def inspect(task):
        model_format, repo = task
        try:
            info = hub.info(repo)
            if info.id != repo or not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
                raise d.Excluded("metadata_unreadable")
            if info.gated:
                raise d.Excluded("gated")
            if d.license_of(info) not in policy.licenses:
                raise d.Excluded("license_not_allowed")
            base = d.trusted_base_repo(info, policy)
            base_info = hub.info(base) if base and base != repo else info
            if base_info.gated:
                raise d.Excluded("gated")
            if not re.fullmatch(r"[a-f0-9]{40}", base_info.sha or ""):
                raise d.Excluded("metadata_unreadable")
            return model_format, repo, base_info
        except d.Excluded as error:
            return {"repo": repo, "reason": error.reason}

    with ThreadPoolExecutor(d.WORKERS) as pool:
        inspected = list(pool.map(inspect, selected))
    exclusions.extend(item for item in inspected if isinstance(item, dict))
    eligible = [item for item in inspected if not isinstance(item, dict)]
    base_infos = {info.id: info for _, _, info in eligible}
    hub.leaderboard_by_repo = fetch_leaderboards(hub, base_infos)
    with ThreadPoolExecutor(d.WORKERS) as pool:
        base_figures = dict(zip(base_infos, pool.map(lambda info: info_figures(hub, info), base_infos.values())))
    hub.figures_by_repo = {repo: base_figures[info.id] for _, repo, info in eligible}
    # Figures-first: never read/hash large tokenizer files or GGUF headers for models without figures.
    pinned = []
    for model_format, repo, info in eligible:
        if hub.figures_by_repo[repo]:
            pinned.append((model_format, repo))
        else:
            exclusions.append({"repo": repo, "reason": "no_performance_figures"})
    with ThreadPoolExecutor(d.WORKERS) as pool:
        outcomes = list(pool.map(lambda task: d.evaluate(hub, policy, task[0], task[1], fetched_at), pinned))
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


@dataclass
class Collection:
    """Remote, unpersisted results. Collecting these must not hold a database transaction."""
    found: list[dict]
    metrics: dict[str, list[dict]]
    exclusions: list[dict]
    state: dict


def collect(records, runtimes, request):
    """Collect remote data with no connection; the caller later revalidates and commits atomically."""
    metrics = measured_metrics(records, os.environ.get("REC08_CPU_INPUTS"))
    formats = formats_for(runtimes)
    state = {"status": "disabled", "formats": formats, "fetched_at": None, "message": None}
    exclusions = []
    found = []
    if request.get("live_search", True) and runtimes:
        state.update(status="completed", fetched_at=d.utc_now(),
                     message="인기·다운로드 전역 상위 표본에서 허용 게시자만 선택했습니다(정렬별 최대 80개, 형식당 최대 6개 저장소, 전체 탐색 아님).")
        hub, policy = d.Hub(deadline_seconds=LIVE_SECONDS), d.load_policy()
        try:
            found, exclusions = search_live(hub, policy, formats, request.get("purpose", "chat_ko"), state["fetched_at"])
            combined = {record["model_id"]: record for record in [*records, *found]}
            pending = {identifier: record["hf"]["repo"] for identifier, record in combined.items()
                       if identifier not in metrics and (record.get("hf") or {}).get("repo") is not None}
            repos = list(dict.fromkeys(pending.values()))
            with ThreadPoolExecutor(d.WORKERS) as pool:
                cache = dict(zip(repos, pool.map(lambda repo: figures(hub, policy, repo), repos)))
            remote_metrics = {identifier: cache[repo] for identifier, repo in pending.items()}
            metrics.update(remote_metrics)
        except d.HubUnavailable as error:
            state.update(status="unavailable", message="HF_UNAVAILABLE: 실시간 검색 연결/시간 제한 오류"
                         + (f" ({error})" if str(error) else "")
                         + ". 실측 카탈로그만 사용합니다. HF_TOKEN(선택): https://huggingface.co/docs/hub/security-tokens")
            # No remote partial figures, no catalog writes after a failed collection.
            metrics = measured_metrics(records, os.environ.get("REC08_CPU_INPUTS"))
            return Collection([], metrics, exclusions, state)
        for record in found:
            if not metrics.get(record["model_id"]):
                exclusions.append({"model_id": record["model_id"], "repo": record["hf"]["repo"],
                                   "reason": "no_performance_figures"})
    return Collection(found, metrics, exclusions, state)


def persist_collection(connection, collection):
    """Import a completed collection only inside the final revalidated recommendation transaction."""
    metrics = {identifier: list(items) for identifier, items in collection.metrics.items()}
    if collection.state["status"] == "completed":
        for identifier, items in register_records(connection, collection.found, metrics).items():
            metrics.setdefault(identifier, []).extend(item for item in items if item not in metrics[identifier])
    return metrics, list(collection.exclusions), dict(collection.state)
