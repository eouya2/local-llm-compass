"""Hardware-sized model discovery and source-aware quality evidence; remote cards stay inert data."""
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from itertools import zip_longest
import hashlib
import math
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import time

import httpx2

import catalog as c
import model_discovery as d
from model_manifests import RESOLVE
from recommendation_adapter import Inputs
from runtime_profiles import engine

# Scores retain their exact benchmark set and evaluation setup. Only matching cohorts are numerically
# comparable; model size is an explicitly labelled fallback, never a calibrated quality measurement.
WEIGHTS = {
    "chat": {"ifeval": 3, "mmlu_pro": 2, "bbh": 2, "kmmlu": 3, "global_mmlu_ko_en": 3},
    "coding": {"humaneval": 3, "mbpp": 2, "livecodebench": 3, "bbh": 1},
    "reasoning": {"math_lvl_5": 3, "gpqa": 3, "gsm8k": 2, "math": 2},
    "docs": {"ifeval": 3, "musr": 2, "mmlu_pro": 2},
}
QUERY = {"chat": "instruct", "coding": "coder", "reasoning": "reasoning", "docs": "instruct"}
BENCHMARKS = {
    "ifeval": "ifeval", "mmlupro": "mmlu_pro", "bbh": "bbh", "kmmlu": "kmmlu",
    "humaneval": "humaneval", "mbpp": "mbpp", "livecodebench": "livecodebench",
    "mathlvl5": "math_lvl_5", "gpqa": "gpqa", "gsm8k": "gsm8k", "math": "math", "musr": "musr",
}
LEADERBOARD = "https://huggingface.co/datasets/open-llm-leaderboard/contents"
CARD_CAP = 512 * 1024
LIVE_SECONDS = 90  # bounded metadata work; nginx allows 180 s and completed artifacts survive an outage
REPOS_PER_FORMAT = 64
RANKING_SAMPLE = 80
CACHE_SECONDS = 300
_CACHE_LOCK = Lock()
_SEARCH_CACHE = OrderedDict()
_MODEL_CACHE = OrderedDict()
_FIGURES_CACHE = OrderedDict()
_ARCHIVE_CACHE = OrderedDict()


def cached(cache, key, load):
    """Bounded public metadata cache. Never cache transport failures or unfinished artifacts."""
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = cache.get(key)
        if entry is not None and entry[0] > now:
            cache.move_to_end(key)
            return deepcopy(entry[1]), True
        cache.pop(key, None)
    value = load()
    with _CACHE_LOCK:
        cache[key] = (time.monotonic() + CACHE_SECONDS, deepcopy(value))
        cache.move_to_end(key)
        while len(cache) > 256:
            cache.popitem(last=False)
    return value, False


def sample_key(repo):
    """Family key for fair round-robin inspection, not a reason to discard quantized alternatives."""
    name = repo.split("/", 1)[1].lower()
    name = re.sub(r"^[a-z0-9]+_", "", name)
    name = re.sub(r"[-_.](mlx|gguf)(?=$|[-_.])", "", name)
    return re.sub(r"[-_.](?:\d+(?:\.\d+)?[-_]?bit(?:-mixed)?|[mn]xfp[48](?:-q[48])?|nvfp4)$", "", name)


def sampled(repos, model_format):
    """Inspect multiple families before their additional variants, without suffix-based exclusions."""
    families = defaultdict(list)
    for repo in dict.fromkeys(repos):
        families[sample_key(repo)].append(repo)
    return [repo for batch in zip_longest(*families.values()) for repo in batch if repo is not None][:REPOS_PER_FORMAT]


def search_ranges(report):
    """Parameter-count strata keep large machines from receiving only globally popular small models."""
    available = ((report or {}).get("memory") or {}).get("environment_available_bytes", {})
    available = available.get("value") if isinstance(available, dict) else available
    capacity = available if type(available) is int and available > 0 else 16 * 2**30
    # Two-bit weights are only a discovery envelope; actual file bytes and cache decide admission.
    maximum = min(600, max(8, math.ceil(capacity / 2**30 * 4)))
    bounds = (0, 8, 32, 80, 200, 600)
    return [f"min:{low}B,max:{min(high, maximum)}B" for low, high in zip(bounds, bounds[1:])
            if low < maximum]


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
    """Query a checksum-verified cached archive; unavailable scores never erase runnable models."""
    import duckdb

    repos = sorted(set(repos))
    if not repos:
        return {}
    if any(not d.REPO.fullmatch(repo) for repo in repos):
        raise ValueError("Invalid leaderboard repo")

    def load_archive():
        hub.check_deadline()
        info = hub.api.dataset_info("open-llm-leaderboard/contents", files_metadata=True,
                                    token=hub.token, timeout=hub.timeout())
        if not re.fullmatch(r"[a-f0-9]{40}", info.sha or ""):
            raise d.HubUnavailable("leaderboard_revision_invalid")
        path = "data/train-00000-of-00001.parquet"
        sibling = next((item for item in info.siblings or [] if item.rfilename == path), None)
        if (sibling is None or sibling.lfs is None or not sibling.size or sibling.size > 4 * 1024 * 1024
                or not re.fullmatch(r"[a-f0-9]{64}", sibling.lfs.sha256 or "")):
            raise d.HubUnavailable("leaderboard_archive_metadata_invalid")
        content = d.download(hub, f"{LEADERBOARD}/resolve/{info.sha}/{path}", sibling.size)
        if hashlib.sha256(content).hexdigest() != sibling.lfs.sha256:
            raise d.HubUnavailable("leaderboard_archive_checksum_mismatch")
        return info.sha, path, content

    try:
        (revision, path, content), _ = cached(_ARCHIVE_CACHE, "leaderboard", load_archive)
        rows = archive_rows(content, repos)
        result = {}
        for repo in repos:
            row = select_leaderboard_row(rows, repo)
            result[repo] = leaderboard_metrics(row, repo) if row else []
            for item in result[repo]:
                item["url"] = f"{LEADERBOARD}/blob/{revision}/{path}"
                item["comparison_group"] += "@" + revision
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
    memo = getattr(hub, "figures_by_repo", {})
    if repo in memo:
        return memo[repo]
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
        items, _ = cached(_FIGURES_CACHE, (info.id, info.sha), lambda: info_figures(hub, info))
        return items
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
    total = sum(WEIGHTS[purpose].values())
    return [{"value": sum(value * WEIGHTS[purpose][key] for key, value in values.items())
                       / sum(WEIGHTS[purpose][key] for key in values),
             "source": source, "comparison_group": group, "benchmarks": sorted(values),
             "coverage": sum(WEIGHTS[purpose][key] for key in values) / total}
            for (source, group), values in groups.items()]


def preferred_score(options, purpose):
    """Prefer coverage, then original-scale evidence; never cherry-pick the largest numeric score."""
    order = {"measured": 0, "leaderboard": 1, "model_card": 2}
    return min(options, key=lambda score: (-sum(WEIGHTS[purpose][name] for name in score["benchmarks"]),
                                           ":normalized:" in score["comparison_group"],
                                           order[score["source"]], score["comparison_group"]), default=None)


def score_cohort(score):
    return score["source"], score["comparison_group"], tuple(score["benchmarks"])


def annotate(candidates, metrics, records, purpose, priority):
    """Order numeric scores within matching evaluations, with an explicitly uncertain capacity tie-break."""
    by_id = {record["model_id"]: record for record in records}
    eligible = {candidate["configuration"]["model_id"] for candidate in candidates}
    scores = {identifier: preferred_score(purpose_scores(items, purpose), purpose)
              for identifier, items in metrics.items() if identifier in eligible}
    cohorts = defaultdict(set)
    for score in scores.values():
        if score is not None:
            cohorts[score_cohort(score)].add(score["value"])
    for candidate in candidates:
        identifier = candidate["configuration"]["model_id"]
        record = by_id[identifier]
        architecture = record.get("architecture") or {}
        repo = (record.get("hf") or {}).get("repo")
        candidate["source"] = "live" if record.get("origin") == "discovered" else "curated"
        candidate["model_info"] = {
            "name": repo.split("/", 1)[-1] if repo else identifier, "repo": repo,
            "artifact_source": record.get("source"),
            "parameters": architecture.get("parameters"), "active_parameters": architecture.get("active_parameters"),
            "size_bytes": record.get("size_bytes", 0), "quantization": candidate["configuration"].get("quantization")}
        candidate["metrics"] = metrics.get(identifier, [])
        candidate["purpose_score"] = scores.get(identifier)
        candidate["reasons"].append("서로 다른 평가군은 점수로 우열을 단정하지 않습니다. 같은 출처·평가 조건·벤치마크 "
                                    "집합 안에서만 점수를 비교하며, 비교 불가 후보는 모델 규모·양자화 참고 순서입니다.")
        if candidate["purpose_score"] is None:
            candidate["reasons"].append("목적 품질 미평가: 실행 가능한 후보로 유지하지만 다른 모델보다 품질이 높거나 낮다는 뜻이 아닙니다.")
        if any(item["source"] != "measured" for item in candidate["metrics"]):
            candidate["reasons"].append("외부 성능 수치는 원본/base 모델의 평가일 수 있으며 이 revision·양자화 파일의 "
                                        "실측 성능이 아닙니다. 양자화별 점수 차이는 확인되지 않았습니다.")
        if purpose == "chat" and not any(item["benchmark"] in ("kmmlu", "global_mmlu_ko_en")
                                           for item in candidate["metrics"]):
            candidate["reasons"].append("한국어 품질 직접 평가가 없습니다.")
        if candidate["configuration"]["context_length"] < 16384 and purpose == "chat":
            candidate["reasons"].append("큰 모델·짧은 문맥 대안: 사용자 최소 문맥을 만족하지만 대화 권장 16K보다 짧습니다.")
        if record.get("generation_defaults") is None:
            candidate["reasons"].append("공식 샘플링 설정 미확인: 런타임 기본 프리셋을 사용합니다.")
        else:
            candidate["reasons"].append("공식 샘플링 설정을 사용합니다. 실측 최적화 주장은 아닙니다.")
    if priority == "quality":
        def rank(candidate):
            score = candidate["purpose_score"]
            record = by_id[candidate["configuration"]["model_id"]]
            architecture = record.get("architecture") or {}
            position = sum(value > score["value"] for value in cohorts[score_cohort(score)]) if score else 0
            context = candidate["configuration"]["context_length"]
            return (candidate["runtime"]["backend"] == "cpu", position, -architecture.get("parameters", 0),
                    -architecture.get("bits_per_weight", 0), context < 16384,
                    abs(context - 16384), candidate["estimated_memory_bytes"] or 0)
        candidates.sort(key=rank)
    return candidates


def formats_for(runtimes):
    formats = {engine(selection["runtime"])[1] for selection in runtimes}
    return [value for value in ("mlx", "gguf") if value in formats]


def search_live(hub, policy, formats, purpose, fetched_at, *, report=None, card_repo=None):
    """Stratified public metadata search. Each complete artifact is useful independently of its scores."""
    policy_key = hashlib.sha256(policy.model_dump_json().encode()).hexdigest()
    records, exclusions = [], []
    tasks = []
    for model_format in formats:
        if card_repo:
            # A name finds likely archives; it does not establish that they are the same model.
            tasks.append((model_format, "downloads", card_repo.split("/", 1)[1], None))
            continue
        for parameter_range in reversed(search_ranges(report)):
            tasks.extend((model_format, sort, "", parameter_range) for sort in ("downloads", "trendingScore"))
        tasks.extend((model_format, sort, query, None) for sort, query in
                     (("downloads", QUERY[purpose]), ("downloads", "nvfp4"), ("downloads", "mxfp4"),
                      ("trendingScore", ""), ("downloads", "")))
    errors = []
    summary = {"searched": 0, "inspected": 0, "accepted": 0, "failed": 0, "cached": 0, "truncated": False}

    def listing(task):
        model_format, sort, query, parameter_range = task
        try:
            rows, hit = cached(_SEARCH_CACHE, task, lambda: hub.search(
                None, model_format, query, RANKING_SAMPLE, sort, num_parameters=parameter_range))
            return rows, hit, None
        except d.HubUnavailable as error:
            return [], False, str(error) or "model_list"

    with ThreadPoolExecutor(d.WORKERS) as pool:
        listed = list(pool.map(listing, tasks))
    summary["cached"] = sum(hit for _, hit, _ in listed)
    errors.extend(error for _, _, error in listed if error)
    selected = []
    for model_format in formats:
        batches = [rows for task, (rows, _, _) in zip(tasks, listed) if task[0] == model_format]
        approved = {publisher.lower() for publisher in policy.publishers[model_format]}
        repos = list(dict.fromkeys(stub.id for batch in zip_longest(*batches) for stub in batch
                                   if stub is not None and d.REPO.fullmatch(stub.id or "")
                                   and getattr(stub, "pipeline_tag", None) in (None, "text-generation", "image-text-to-text")
                                   and stub.id.split("/", 1)[0].lower() in approved))
        summary["searched"] += len(repos)
        chosen = sampled(repos, model_format)
        summary["truncated"] |= len(chosen) < len(repos)
        selected.extend((model_format, repo) for repo in chosen)

    def inspect(task):
        model_format, repo = task
        try:
            key = (*task, policy_key)
            outcome, hit = cached(_MODEL_CACHE, key, lambda: d.evaluate(hub, policy, model_format, repo, fetched_at))
            if outcome.get("errors"):
                # Completed variants remain usable, but an interrupted repo must be revisited.
                with _CACHE_LOCK:
                    _MODEL_CACHE.pop(key, None)
            return outcome, hit, None
        except d.HubUnavailable as error:
            return {"records": [], "excluded": []}, False, f"{repo}: {error or 'metadata_timeout'}"

    with ThreadPoolExecutor(d.WORKERS) as pool:
        outcomes = list(pool.map(inspect, selected))
    summary["inspected"] = len(selected)
    for outcome, hit, error in outcomes:
        summary["cached"] += int(hit)
        if error:
            errors.append(error)
        errors.extend(outcome.get("errors", []))
        records.extend(outcome["records"])
        for excluded in outcome["excluded"]:
            exclusions.append({"repo": excluded["repo"], "reason": excluded["reason"],
                               "detail": excluded.get("file")})
    summary["accepted"] = len(records)
    summary["failed"] = len(errors)
    hub.search_summary, hub.search_errors = summary, errors
    return records, exclusions


def register_records(connection, records, metrics):
    """Register fully verified artifacts even without scores; keep curated identities for identical bytes."""
    result = {}
    for record in records:
        identifier = record["model_id"]
        existing = c.execute(connection, """SELECT model_id FROM model_revisions
            WHERE active AND checksum=:checksum ORDER BY model_id LIMIT 1""", checksum=record["checksum"]).scalar()
        if existing:
            result.setdefault(existing, metrics.get(identifier, []))
            continue
        same = c.execute(connection, """SELECT checksum,size_bytes,source FROM model_revisions
            WHERE model_id=:id AND revision=:rev""", id=identifier, rev=record["revision"]).first()
        if same is not None and tuple(same) != (record["checksum"], record["size_bytes"], record["source"]):
            raise ValueError("Immutable catalog metadata differs")
        if same is None:
            c.register(connection, "models", record, reuse_existing_artifact=True)
        result[identifier] = metrics.get(identifier, [])
    return result


@dataclass
class Collection:
    """Remote, unpersisted results. Collecting these must not hold a database transaction."""
    found: list[dict]
    metrics: dict[str, list[dict]]
    exclusions: list[dict]
    state: dict


def collect_figures(hub, policy, repos):
    """Best-effort optional quality evidence; no score failure invalidates a verified model artifact."""
    errors = []

    def base_info(repo):
        try:
            info = hub.info(repo)
            base = d.trusted_base_repo(info, policy)
            info = hub.info(base) if base and base != repo else info
            return repo, None if info.gated else info, None
        except d.Excluded:
            return repo, None, None
        except d.HubUnavailable as error:
            return repo, None, f"{repo}: {error or 'score_metadata'}"

    with ThreadPoolExecutor(d.WORKERS) as pool:
        infos = list(pool.map(base_info, repos))
    errors.extend(error for _, _, error in infos if error)
    bases = {info.id: info for _, info, _ in infos if info is not None}
    try:
        hub.leaderboard_by_repo = fetch_leaderboards(hub, bases)
    except d.HubUnavailable as error:
        errors.append(str(error) or "leaderboard")
        hub.leaderboard_by_repo = {repo: [] for repo in bases}

    def read_scores(info):
        try:
            items, _ = cached(_FIGURES_CACHE, (info.id, info.sha), lambda: info_figures(hub, info))
            return info.id, items, None
        except (d.HubUnavailable, d.Excluded) as error:
            return info.id, [], f"{info.id}: {error or 'score_card'}"

    with ThreadPoolExecutor(d.WORKERS) as pool:
        result = list(pool.map(read_scores, bases.values()))
    errors.extend(error for _, _, error in result if error)
    by_base = {repo: items for repo, items, _ in result}
    return {repo: by_base.get(info.id, []) if info is not None else [] for repo, info, _ in infos}, errors


def collect(records, runtimes, request, *, report=None):
    """Remote collection is read-only; artifact completeness, scoring and transport status are separate."""
    metrics = measured_metrics(records, os.environ.get("REC08_CPU_INPUTS"))
    formats = formats_for(runtimes)
    state = {"status": "disabled", "formats": formats, "fetched_at": None, "message": None}
    if not request.get("live_search", True) or not runtimes:
        return Collection([], metrics, [], state)
    state["fetched_at"] = d.utc_now()
    hub, policy = d.Hub(deadline_seconds=LIVE_SECONDS), d.load_policy()
    try:
        found, exclusions = search_live(hub, policy, formats, request.get("purpose", "chat"), state["fetched_at"],
                                        report=report, **({"card_repo": request["card_repo"]} if request.get("card_repo") else {}))
    except d.HubUnavailable as error:
        return Collection([], metrics, [], state | {
            "status": "unavailable", "message": f"HF_UNAVAILABLE: {error}. 기존 카탈로그만 사용합니다."})
    errors = list(getattr(hub, "search_errors", []))
    combined = {record["model_id"]: record for record in [*records, *found]}
    pending = {identifier: record["hf"]["repo"] for identifier, record in combined.items()
               if identifier not in metrics and (record.get("hf") or {}).get("repo") is not None}
    evidence, score_errors = collect_figures(hub, policy, list(dict.fromkeys(pending.values())))
    errors.extend(score_errors)
    metrics.update({identifier: evidence.get(repo, []) for identifier, repo in pending.items()})
    summary = dict(getattr(hub, "search_summary", {}))
    summary["failed"] = len(errors)
    state.update(summary)
    state["status"] = ("partial" if found or state.get("inspected") else "unavailable") if errors else "completed"
    state["message"] = (
        (f"모델 카드 {request['card_repo']}의 실행 후보를 검색했습니다. " if request.get("card_repo") else
         "용도·인기·다운로드와 가용 메모리별 파라미터 구간을 검색했습니다. ") +
        f"허용 게시자 저장소 {state.get('searched', 0)}개 중 {state.get('inspected', 0)}개 검사, "
        f"완전한 모델·양자화 {len(found)}개, 캐시 {state.get('cached', 0)}건(최대 5분). "
        f"형식당 최대 {REPOS_PER_FORMAT}개 저장소의 제한 표본이며 전체 HF 탐색은 아닙니다. "
        "품질 수치가 없어도 실행·메모리 조건을 만족하면 후보로 유지합니다."
        + (f" 일부 작업 {len(errors)}건 미완료: {'; '.join(dict.fromkeys(errors))[:400]}. "
           "완전히 검증된 아티팩트만 유지하며 검색 결과가 완전하다는 뜻은 아닙니다." if errors else ""))
    return Collection(found, metrics, exclusions, state)


def persist_collection(connection, collection):
    """Import a completed collection only inside the final revalidated recommendation transaction."""
    metrics = {identifier: list(items) for identifier, items in collection.metrics.items()}
    if collection.state["status"] in ("completed", "partial"):
        for identifier, items in register_records(connection, collection.found, metrics).items():
            metrics.setdefault(identifier, []).extend(item for item in items if item not in metrics[identifier])
    return metrics, list(collection.exclusions), dict(collection.state)
