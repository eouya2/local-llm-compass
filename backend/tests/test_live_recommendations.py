"""C11/C12 narrow offline fixtures; no provider/model inference or external network."""
import json
from types import SimpleNamespace

import httpx2
import pytest

import live_recommendations as live
import model_discovery as d
import models as m
import recommendation_adapter as adapter
import recommendations_api as api
from catalog_seed import load_demo_models
from runtime_profiles import select_runtimes
import gpu_reports

SHA = "a" * 40
URL = "https://example.com/fixture-evaluation"

@pytest.fixture(autouse=True)
def isolated_public_metadata_cache():
    for cache in (live._SEARCH_CACHE, live._MODEL_CACHE, live._FIGURES_CACHE, live._ARCHIVE_CACHE):
        cache.clear()
    yield
    for cache in (live._SEARCH_CACHE, live._MODEL_CACHE, live._FIGURES_CACHE, live._ARCHIVE_CACHE):
        cache.clear()



def metric(key="ifeval", value=0.8, source="leaderboard", group="same-setup"):
    return {"benchmark": key, "value": value, "source": source, "url": URL, "comparison_group": group}


def candidate(identifier="fixture", context=16384):
    return {"candidate_id": "cand_" + identifier, "configuration": {
        "schema_version": "config-v1", "backend": "mlx", "backend_version": "0.32.2", "model_id": identifier,
        "model_revision": SHA, "workload": "inference", "context_length": context,
        "batch_size": 512, "quantization": "4bit"}, "estimated_memory_bytes": 1024,
        "confidence": "low", "reasons": ["Fixture evidence"], "execution_validation": "NOT_TESTED",
        "runtime": {"profile_id": "fixture-mlx", "backend": "mlx", "device_id": "gpu-0"}}


def test_survey_defaults_and_chat_reply_budget():
    request = m.RecommendationCreate(host_id="host", report_id="report", workload="inference", priority="quality")
    assert (request.purpose, request.live_search) == ("chat", True)
    for purpose in ("chat", "coding", "reasoning", "docs"):
        assert m.RecommendationCreate.model_validate(request.model_dump() | {"purpose": purpose}).purpose == purpose
    with pytest.raises(ValueError):
        m.RecommendationCreate.model_validate(request.model_dump() | {"purpose": "chat_ko"})
    for context, expected in ((16384, 1024), (8192, 1024), (2048, 512)):
        job = m.JobCreate(host_id="host", recommendation_id="rec", candidate_id="candidate", plan_id="plan",
                          consent_id="consent", configuration=candidate(context=context)["configuration"],
                          input={"prompt": "fixture", "mode": "chat"})
        assert job.input.max_tokens == expected


def test_unified_chat_covers_general_and_korean_benchmarks_without_inventing_missing_scores():
    scores = live.purpose_scores([metric("ifeval", 0.8), metric("kmmlu", 0.6),
                                  metric("global_mmlu_ko_en", 0.7)], "chat")
    assert len(scores) == 1
    assert scores[0]["benchmarks"] == ["global_mmlu_ko_en", "ifeval", "kmmlu"]
    assert scores[0]["coverage"] == pytest.approx(9 / 13)
    assert scores[0]["value"] == pytest.approx(0.7)
    records = [{"model_id": "fixture", "origin": "curated", "size_bytes": 1024}]
    result = live.annotate([candidate()], {}, records, "chat", "quality")
    assert result[0]["purpose_score"] is None
    assert "한국어 품질 직접 평가가 없습니다." in result[0]["reasons"]


def test_conservative_card_parser_exact_model_numeric_cells_and_setups():
    text = """# Fixture
| Benchmark | Fixture-7B | Other-7B |
| --- | ---: | --- |
| IFEval | **81.5** | 99 |
| HumanEval+ | 87 | 99 |
| GPQA Diamond | 60 | 90 |
| MATH | 60% | 90 |
| BBH | 0.9 | 90 |
| GSM8K | 79 ± 2 | 90 |

| Model | MBPP | HumanEval |
| --- | --- | --- |
| Other-7B | 99 | 99 |
| Fixture-7B | 70 | 75 |
"""
    rows = live.card_metrics(text, "Qwen/Fixture-7B", SHA)
    assert [(row["benchmark"], row["value"]) for row in rows] == [
        ("ifeval", 0.815), ("math", 0.6), ("mbpp", 0.7), ("humaneval", 0.75)]
    assert len({row["comparison_group"] for row in rows}) == 2
    assert all(row["source"] == "model_card" and SHA in row["url"] for row in rows)
    assert live.card_metrics(text, "Qwen/Unknown", SHA) == []
    assert live.card_metrics("```markdown\n" + text + "\n```", "Qwen/Fixture-7B", SHA) == []


def test_leaderboard_exact_repo_and_normalization():
    row = {"fullname": "Qwen/Fixture", "IFEval": 80.0, "BBH": 60, "GPQA": float("nan"), "MMLU-PRO": 120}
    assert [(x["benchmark"], x["value"]) for x in live.leaderboard_metrics(row, "Qwen/Fixture")] == [
        ("ifeval", 0.8), ("bbh", 0.6)]
    assert live.leaderboard_metrics(row, "other/Fixture") == []


def test_quality_only_compares_matching_evaluation_cohorts():
    metrics = {
        "narrow": [metric(value=0.99)],
        "broader": [metric(value=0.8), metric("mmlu_pro", 0.6), metric("bbh", 0.5)],
        "lower": [metric(value=0.7), metric("mmlu_pro", 0.5), metric("bbh", 0.4)],
        "raw": [metric(value=0.65, group="open-llm-leaderboard-v2:raw:bfloat16"),
                metric(value=0.99, group="open-llm-leaderboard-v2:normalized:bfloat16")],
        "card": [metric(value=0.95, source="model_card", group="different-setup")],
    }
    sizes = {"narrow": 8, "broader": 32, "lower": 70, "raw": 14, "card": 7, "unscored": 80}
    records = [{"model_id": identifier, "origin": "discovered", "size_bytes": 1024,
                "architecture": {"parameters": size * 10**9}} for identifier, size in sizes.items()]
    order = ("lower", "narrow", "broader", "card", "raw", "unscored")
    cpu = candidate("card") | {"candidate_id": "cand_card_cpu", "runtime": {"profile_id": "fixture-cpu", "backend": "cpu"}}
    ranked = live.annotate([cpu, *(candidate(identifier) for identifier in order)], metrics, records, "chat", "quality")
    identifiers = [row["configuration"]["model_id"] for row in ranked]
    assert identifiers[0] == "unscored"  # no invented score; capacity tie-break remains usable
    assert identifiers.index("broader") < identifiers.index("narrow")  # sparse .99 gets no numeric advantage
    assert identifiers.index("broader") < identifiers.index("lower")  # matching benchmarks do compare
    assert ranked[-1]["runtime"]["backend"] == "cpu"
    by_id = {row["configuration"]["model_id"]: row for row in ranked}
    assert by_id["broader"]["purpose_score"]["coverage"] == pytest.approx(7 / 13)
    assert by_id["narrow"]["purpose_score"]["coverage"] < 1
    assert by_id["raw"]["purpose_score"]["comparison_group"] == "open-llm-leaderboard-v2:raw:bfloat16"
    assert by_id["unscored"]["purpose_score"] is None
    kept = live.annotate([candidate(identifier) for identifier in order], metrics, records, "chat", "speed")
    assert [row["configuration"]["model_id"] for row in kept] == list(order)


def test_stratified_search_keeps_large_and_quantized_alternatives_without_scores(monkeypatch):
    calls, evaluated = [], []
    policy = d.load_policy().model_copy(update={"publishers": {"mlx": ["mlx-community"], "gguf": ["Qwen"]}})
    class Hub:
        def search(self, author, model_format, query, limit, sort, *, num_parameters=None):
            calls.append((model_format, query, num_parameters))
            if model_format == "mlx":
                return [SimpleNamespace(id=repo) for repo in ("mlx-community/Fixture-8bit",
                    "mlx-community/Fixture-4bit", "mlx-community/Fixture-6bit", "unapproved/Injection")]
            return [SimpleNamespace(id="Qwen/Large-235B-GGUF")] if num_parameters and "200B" in num_parameters else []
    def evaluate(hub, policy, model_format, repo, now):
        evaluated.append(repo)
        return {"records": [{"model_id": repo}], "excluded": []}
    monkeypatch.setattr(d, "evaluate", evaluate)
    hub = Hub()
    records, exclusions = live.search_live(hub, policy, ["mlx", "gguf"], "coding", "fixture-time",
        report={"memory": {"environment_available_bytes": {"value": 96 * 2**30}}})
    assert {row["model_id"] for row in records} == {
        "mlx-community/Fixture-8bit", "mlx-community/Fixture-4bit", "mlx-community/Fixture-6bit", "Qwen/Large-235B-GGUF"}
    assert "unapproved/Injection" not in evaluated and exclusions == []
    assert any(query == "" and parameter_range for _, query, parameter_range in calls)
    assert any(query == "coder" for _, query, _ in calls)
    assert hub.search_summary["accepted"] == 4


def test_card_search_only_requests_the_pasted_model_and_still_rejects_other_publishers(monkeypatch):
    policy = d.load_policy().model_copy(update={"publishers": {"gguf": ["Approved"]}})
    class Hub:
        def search(self, author, model_format, query, limit, sort, *, num_parameters=None):
            assert (model_format, query, num_parameters) == ("gguf", "Test-3B", None)
            return [SimpleNamespace(id="Approved/Test-3B-GGUF"), SimpleNamespace(id="Intruder/Test-3B")]
    monkeypatch.setattr(d, "evaluate", lambda hub, pol, fmt, repo, now: {"records": [{"repo": repo}], "excluded": []})
    found, _ = live.search_live(Hub(), policy, ["gguf"], "chat", "time", card_repo="Author/Test-3B")
    assert found == [{"repo": "Approved/Test-3B-GGUF"}]


def test_search_outage_preserves_other_complete_artifacts(monkeypatch):
    attempts = {}
    class Hub:
        def search(self, author, model_format, query, limit, sort, *, num_parameters=None):
            if sort == "trendingScore":
                raise d.HubUnavailable("fixture_list_timeout")
            return [SimpleNamespace(id="Qwen/Valid"), SimpleNamespace(id="Qwen/Interrupted")]
    def evaluate(hub, policy, model_format, repo, now):
        attempts[repo] = attempts.get(repo, 0) + 1
        if repo.endswith("Interrupted") and attempts[repo] == 1:
            return {"records": [], "excluded": [], "errors": ["fixture_header_timeout"]}
        if repo.endswith("Interrupted"):
            return {"records": [{"model_id": "recovered"}], "excluded": []}
        return {"records": [{"model_id": "valid"}], "excluded": []}
    monkeypatch.setattr(d, "evaluate", evaluate)
    hub = Hub()
    found, _ = live.search_live(hub, d.load_policy(), ["gguf"], "chat", "fixture-time")
    assert found == [{"model_id": "valid"}]
    assert hub.search_summary["failed"] > 0
    recovered, _ = live.search_live(Hub(), d.load_policy(), ["gguf"], "chat", "fixture-time")
    assert {record["model_id"] for record in recovered} == {"valid", "recovered"}


def test_sampling_preserves_all_quantizations_instead_of_first_invalid_variant():
    repos = ["mlx-community/Seed-OSS-36B-8bit", "mlx-community/Seed-OSS-36B-4bit",
             "mlx-community/Seed-OSS-36B-6bit", "mlx-community/Other-80B-nvfp4"]
    assert set(live.sampled(repos, "mlx")) == set(repos)
    assert [live.sample_key(repo) for repo in ("bartowski/Qwen_Qwen3-30B-A3B-Instruct-2507-GGUF",
        "lmstudio-community/Qwen3-30B-A3B-Instruct-2507-MLX-4bit",
        "mlx-community/Qwen3-30B-A3B-Instruct-2507-8bit")] == ["qwen3-30b-a3b-instruct-2507"] * 3


def test_bounded_hf_search_optional_token_and_no_retry(monkeypatch):
    requests = []
    def handle(request):
        requests.append(request)
        return httpx2.Response(429, json={"error": "fixture rate limit"})
    monkeypatch.setenv("HF_TOKEN", "hf_fixture_not_a_real_token")
    with httpx2.Client(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr(d, "get_session", lambda: client)
        hub = d.Hub(deadline_seconds=1)
        with pytest.raises(d.HubUnavailable):
            hub.search("mlx-community", "mlx", "coder", 2, "trendingScore")
    assert len(requests) == 1
    assert requests[0].headers["authorization"] == "Bearer hf_fixture_not_a_real_token"
    assert requests[0].extensions["timeout"]["read"] <= 1
    assert requests[0].url.params["sort"] == "trendingScore"
    hub.deadline = 0
    with pytest.raises(d.HubUnavailable):
        hub.check_deadline()


def test_untrusted_base_links_are_never_followed():
    for base in ("https://evil.example/model.py", "evil/Fixture", ["Qwen/One", "Qwen/Two"], {"repoId": "evil/Fixture"}):
        info = SimpleNamespace(cardData={"base_model": base})
        assert d.trusted_base_repo(info) is None
    assert d.trusted_base_repo(SimpleNamespace(cardData={"base_model": "Qwen/Fixture"})) == "Qwen/Fixture"


def test_sampling_preserves_disabled_topk_and_penalty_below_one(monkeypatch):
    content = json.dumps({"temperature": 0.7, "top_p": 0.9, "top_k": 0, "repetition_penalty": 0.9,
                          "presence_penalty": 0.5, "min_p": -1, "max_new_tokens": 512}).encode()
    info = SimpleNamespace(id="Qwen/Fixture", sha=SHA,
                           siblings=[SimpleNamespace(rfilename="generation_config.json", size=len(content))])
    monkeypatch.setattr(d, "download", lambda *args: content)
    result = d.sampling(object(), info, "llama")
    assert result["top_k"] == 0 and result["repetition_penalty"] == 0.9
    assert result["presence_penalty"] == 0.5 and result["max_new_tokens_hint"] == 512
    assert "min_p" not in result


def test_collection_persists_verified_models_even_without_quality_scores(monkeypatch):
    base = load_demo_models()[0]
    found = [base | {"model_id": "hf-fixture", "origin": "discovered", "hf": {"repo": "Qwen/Fixture"}},
             base | {"model_id": "hf-no-figures", "origin": "discovered", "hf": {"repo": "Qwen/Empty"}}]
    writes = []
    monkeypatch.setattr(live, "measured_metrics", lambda *args: {})
    monkeypatch.setattr(live, "search_live", lambda *args, **kwargs: (found, []))
    monkeypatch.setattr(live, "collect_figures", lambda *args: ({"Qwen/Fixture": [metric()], "Qwen/Empty": []}, []))
    monkeypatch.setattr(live.c, "execute", lambda *args, **kwargs: SimpleNamespace(scalar=lambda: None, first=lambda: None))
    monkeypatch.setattr(live.c, "register", lambda conn, kind, record, **kwargs: writes.append(record))
    collection = live.collect([], select_runtimes(gpu_reports.apple()), {"purpose": "chat"})
    assert writes == []
    metrics, exclusions, state = live.persist_collection(object(), collection)
    assert {record["model_id"] for record in writes} == {"hf-fixture", "hf-no-figures"}
    assert metrics["hf-fixture"] == [metric()] and metrics["hf-no-figures"] == []
    assert exclusions == [] and state["status"] == "completed"


def test_partial_collection_keeps_verified_artifacts_when_optional_scores_fail(monkeypatch):
    base = load_demo_models()[0] | {"model_id": "hf-unscored", "hf": {"repo": "Qwen/Fixture"}}
    def search(hub, *args, **kwargs):
        hub.search_summary = {"searched": 2, "inspected": 2, "accepted": 1}
        hub.search_errors = ["one_repo_timeout"]
        return [base], []
    monkeypatch.setattr(live, "measured_metrics", lambda *args: {})
    monkeypatch.setattr(live, "search_live", search)
    monkeypatch.setattr(live, "collect_figures", lambda *args: ({}, ["score_timeout"]))
    collection = live.collect([], select_runtimes(gpu_reports.apple()), {"purpose": "chat"})
    assert collection.found == [base]
    assert collection.state["status"] == "partial" and collection.state["failed"] == 2
    assert collection.metrics["hf-unscored"] == []


def test_outage_keeps_measured_catalog_and_never_partially_registers(monkeypatch):
    monkeypatch.setattr(live, "measured_metrics", lambda *args: {"curated": [metric(source="measured")]})
    monkeypatch.setattr(live, "search_live", lambda *args, **kwargs: (_ for _ in ()).throw(d.HubUnavailable()))
    monkeypatch.setattr(live, "register_records", lambda *args: pytest.fail("must not register after outage"))
    collection = live.collect([], select_runtimes(gpu_reports.apple()), {"live_search": True})
    metrics, _, state = live.persist_collection(object(), collection)
    assert list(metrics) == ["curated"] and state["status"] == "unavailable"
    assert "HF_UNAVAILABLE" in state["message"]


@pytest.mark.parametrize("supported,notice", [(16384, False), (8192, True), (2048, True)])
def test_chat_preserves_required_context_and_shorter_large_model_alternatives(monkeypatch, supported, notice):
    record = {"model_id": "fixture", "revision": SHA}
    monkeypatch.setattr(api, "active_models", lambda conn: [record])
    monkeypatch.setattr(api, "select_runtimes", lambda report, workload: [{"runtime": {}}] if workload == "inference"
                        else pytest.fail("inference recommendation must select inference runtimes"))
    collection = live.Collection([], {"fixture": [metric()]}, [], {"status": "disabled"})
    calls = []
    def run(**kwargs):
        threshold = kwargs["request"]["min_context_tokens"]
        calls.append(threshold)
        return {"status": "ready" if threshold <= supported else "no_candidates"}
    monkeypatch.setattr(api, "recommendation_engine", lambda: (run, SHA))
    monkeypatch.setattr(api, "validate_decision", lambda decision, *args: (
        decision["status"], [], [candidate(context=supported)] if decision["status"] == "ready" else []))
    monkeypatch.setattr(api.c, "execute", lambda *args, **kwargs: None)
    value = m.RecommendationCreate(host_id="host", report_id="report", workload="inference", priority="quality",
                                    min_context_tokens=2048, live_search=False).model_dump()
    response = api.store_recommendation(object(), SimpleNamespace(user_id="fixture-owner"), value,
                                        {"fixture": True}, collection=collection)
    assert calls == [2048]
    assert bool(response["notices"]) == notice
    assert response["candidates"][0]["configuration"]["context_length"] == supported


def test_fastest_measured_engine_overrides_mlx_preference_not_unrelated_setups():
    choices = [{"candidate_id": "mlx", "model_id": "fixture-mlx", "context_tokens": 16384},
               {"candidate_id": "metal", "model_id": "fixture", "context_tokens": 16384}]
    def target(identifier, backend, speed, estimated=False, prompt="same"):
        return {"catalog": {"candidates": [{"candidate_id": identifier, "speed": {
            "tokens_per_second": speed, "estimated": estimated,
            "comparison_group": f"hw05:apple-m5:{backend}:prompt-{prompt}:128tok"}}]}}
    targets = [target("mlx", "mlx", 50), target("metal", "metal", 100)]
    assert adapter.measured_backend_order(choices, targets, "speed")[0]["candidate_id"] == "metal"
    assert adapter.measured_backend_order(choices, targets, "quality")[0]["candidate_id"] == "metal"
    assert adapter.measured_backend_order(choices, [targets[0], target("metal", "metal", 100, prompt="different")], "speed") == choices
    assert adapter.measured_backend_order(choices, [targets[0], target("metal", "metal", 100, estimated=True)], "speed") == choices


def test_unscored_model_still_reaches_memory_fit_and_remains_a_candidate(monkeypatch):
    record = {"model_id": "fixture", "revision": SHA, "size_bytes": 1024}
    monkeypatch.setattr(api, "active_models", lambda conn: [record])
    monkeypatch.setattr(api, "select_runtimes", lambda report, workload: [{"runtime": {}}])
    collection = live.Collection([], {}, [], {"status": "disabled"})
    monkeypatch.setattr(api, "recommendation_engine", lambda: (lambda **kwargs: {"status": "ready"}, SHA))
    monkeypatch.setattr(api, "validate_decision", lambda *args: ("ready", [], [candidate()]))
    monkeypatch.setattr(api.c, "execute", lambda *args, **kwargs: None)
    value = m.RecommendationCreate(host_id="host", report_id="report", workload="inference",
        priority="quality", min_context_tokens=4096, live_search=False).model_dump()
    response = api.store_recommendation(object(), SimpleNamespace(user_id="fixture-owner"), value,
                                        {"fixture": True}, collection=collection)
    assert response["status"] == "ready" and response["candidates"][0]["purpose_score"] is None
    assert response["exclusions"] == []


def test_leaderboard_duplicate_precisions_select_original_bf16_without_mixing():
    common = {"fullname": "Qwen/Fixture", "Weight type": "Original", "Flagged": False, "Merged": False,
              "Submission Date": "2024-11-07", "IFEval Raw": 0.6, "BBH Raw": 0.5}
    bf16 = common | {"Precision": "bfloat16", "Model sha": "a" * 40}
    fp16 = common | {"Precision": "float16", "Model sha": "b" * 40, "BBH Raw": 0.9}
    row = live.select_leaderboard_row([fp16, bf16], "Qwen/Fixture")
    assert row == bf16  # not whichever score is higher
    metrics = live.leaderboard_metrics(row, "Qwen/Fixture")
    assert [item["value"] for item in metrics] == [0.6, 0.5]
    assert all(item["comparison_group"] == "open-llm-leaderboard-v2:raw:bfloat16" for item in metrics)
    assert live.select_leaderboard_row([bf16, dict(bf16)], "Qwen/Fixture") is None
    assert live.select_leaderboard_row([bf16 | {"Flagged": True}, fp16], "Qwen/Fixture") == fp16
    assert live.leaderboard_metrics(fp16, "Qwen/Fixture")[0]["comparison_group"] != metrics[0]["comparison_group"]


def test_verified_archive_uses_one_metadata_and_download_for_all_repos(monkeypatch, tmp_path):
    import hashlib
    import duckdb

    path = tmp_path / "fixture.parquet"
    with duckdb.connect(config={"threads": 1}) as connection:
        connection.sql("""SELECT 'Qwen/Fixture' AS fullname, 'bfloat16' AS Precision,
            'Original' AS "Weight type", 0.6::DOUBLE AS "IFEval Raw",
            0.5::DOUBLE AS "BBH Raw" """).write_parquet(str(path))
    content = path.read_bytes()
    calls = []
    def metadata(repo, **kwargs):
        calls.append(("metadata", repo))
        return SimpleNamespace(sha=SHA, siblings=[SimpleNamespace(
            rfilename="data/train-00000-of-00001.parquet", size=len(content),
            lfs=SimpleNamespace(sha256=hashlib.sha256(content).hexdigest()))])
    def download(hub, url, size):
        calls.append(("download", url))
        assert SHA in url and size == len(content)
        return content
    hub = SimpleNamespace(api=SimpleNamespace(dataset_info=metadata), token=False,
                          check_deadline=lambda: None, timeout=lambda: 1)
    monkeypatch.setattr(d, "download", download)
    result = live.fetch_leaderboards(hub, ["Qwen/Fixture", "Qwen/Other"])
    assert len(calls) == 2 and calls[0] == ("metadata", "open-llm-leaderboard/contents")
    assert result["Qwen/Fixture"] and result["Qwen/Other"] == []
    assert result["Qwen/Fixture"][1]["value"] == 0.5
    assert all(SHA in item["url"] and item["comparison_group"].endswith("@" + SHA)
               for item in result["Qwen/Fixture"])
    monkeypatch.setattr(d, "download", lambda *args: b"corrupted")
    live._ARCHIVE_CACHE.clear()  # force a fresh download so the next checksum check is exercised
    with pytest.raises(d.HubUnavailable, match="checksum_mismatch"):
        live.fetch_leaderboards(hub, ["Qwen/Fixture"])


def test_hub_metadata_singleflight_shared_by_base_and_artifact_inspection(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    hub = d.Hub(deadline_seconds=1)
    calls = []
    def info(repo):
        calls.append(repo)
        return SimpleNamespace(id=repo)
    monkeypatch.setattr(hub, "_info", info)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(hub.info, ["Qwen/Fixture"] * 8))
    assert calls == ["Qwen/Fixture"]
    assert all(item is results[0] for item in results)
