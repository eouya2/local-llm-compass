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
    assert (request.purpose, request.live_search) == ("chat_ko", True)
    for purpose in ("chat_ko", "chat", "coding", "reasoning", "docs"):
        assert request.model_copy(update={"purpose": purpose}).purpose == purpose
    for context, expected in ((16384, 1024), (8192, 1024), (2048, 512)):
        job = m.JobCreate(host_id="host", recommendation_id="rec", candidate_id="candidate", plan_id="plan",
                          consent_id="consent", configuration=candidate(context=context)["configuration"],
                          input={"prompt": "fixture", "mode": "chat"})
        assert job.input.max_tokens == expected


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


def test_scores_never_mix_sources_setups_or_coverage():
    metrics = {
        "one": [metric(value=0.6)], "two": [metric(value=0.8)],
        "different": [metric(value=0.99, source="model_card", group="other-setup")],
        "coverage": [metric(value=0.99), metric("bbh", 0.99)],
    }
    records = [{"model_id": identifier, "origin": "discovered"} for identifier in metrics]
    choices = [candidate(identifier) for identifier in ("different", "one", "coverage", "two")]
    ranked = live.annotate(choices, metrics, records, "chat", "quality")
    assert [row["configuration"]["model_id"] for row in ranked] == ["two", "one", "different", "coverage"]
    assert ranked[-1]["purpose_score"]["benchmarks"] == ["bbh", "ifeval"]
    assert live.purpose_scores([metric("global_mmlu_ko_en")], "coding") == []
    assert len(live.purpose_scores([metric(), metric(source="model_card", group="other")], "chat")) == 2
    assert all(row["source"] == "live" for row in ranked)


def test_live_search_bounded_global_rankings_allowlist_and_figures_first(monkeypatch):
    calls, evaluated, inspected, leaderboard_calls = [], [], [], []
    policy = d.load_policy().model_copy(update={"publishers": {"mlx": ["mlx-community"], "gguf": ["Qwen", "google"]}})
    class Hub:
        def search(self, author, model_format, query, limit, sort):
            calls.append((author, model_format, query, limit, sort))
            if model_format == "gguf" and sort == "trendingScore":
                return []
            publisher = "mlx-community" if model_format == "mlx" else "Qwen"
            return [SimpleNamespace(id=f"{publisher}/Fixture"), SimpleNamespace(id="unapproved/Injection"),
                    SimpleNamespace(id=f"{publisher}/NoFigures")]
        def info(self, repo):
            inspected.append(repo)
            return SimpleNamespace(id=repo, sha=SHA, gated=False, tags=["license:apache-2.0"],
                cardData={"base_model": "Qwen/Base"} if not repo.endswith("NoFigures") else {}, siblings=[])
    def leaderboard(hub, repos):
        leaderboard_calls.append(set(repos))
        return {repo: [metric()] if repo == "Qwen/Base" else [] for repo in repos}
    def evaluate(hub, policy, model_format, repo, now):
        evaluated.append((model_format, repo))
        return {"record": {"model_id": repo}}
    monkeypatch.setattr(d, "evaluate", evaluate)
    monkeypatch.setattr(live, "fetch_leaderboards", leaderboard)
    records, exclusions = live.search_live(Hub(), policy, ["mlx", "gguf"], "coding", "fixture-time")
    assert len(calls) == 4  # formats x two sorts, independent of publisher count
    assert {call[-1] for call in calls} == {"trendingScore", "downloads"}
    assert all(call[0] is None and call[2] == "coder" and call[3] == 80 for call in calls)
    assert evaluated == [("mlx", "mlx-community/Fixture"), ("gguf", "Qwen/Fixture")]
    assert len(records) == 2 and len(exclusions) == 2
    assert all(item["reason"] == "no_performance_figures" for item in exclusions)
    assert "unapproved/Injection" not in inspected
    assert len(leaderboard_calls) == 1 and "Qwen/Base" in leaderboard_calls[0]
    assert live.formats_for(select_runtimes(gpu_reports.apple())) == ["mlx", "gguf"]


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


def test_collection_is_read_only_then_persists_only_figures_backed_records(monkeypatch):
    base = load_demo_models()[0]
    found = [base | {"model_id": "hf-fixture", "origin": "discovered", "hf": {"repo": "Qwen/Fixture"}},
             base | {"model_id": "hf-no-figures", "origin": "discovered", "hf": {"repo": "Qwen/Empty"}}]
    writes = []
    monkeypatch.setattr(live, "measured_metrics", lambda *args: {})
    monkeypatch.setattr(live, "search_live", lambda *args: (found, []))
    monkeypatch.setattr(live, "figures", lambda hub, policy, repo: [metric()] if repo.endswith("Fixture") else [])
    monkeypatch.setattr(live.c, "execute", lambda *args, **kwargs: SimpleNamespace(scalar=lambda: None, first=lambda: None))
    monkeypatch.setattr(live.c, "register", lambda conn, kind, record: writes.append(record))
    collection = live.collect([], select_runtimes(gpu_reports.apple()), {"purpose": "chat"})
    assert writes == []  # even successful remote collection cannot write the catalog
    metrics, exclusions, state = live.persist_collection(object(), collection)
    assert [record["model_id"] for record in writes] == ["hf-fixture"]
    assert metrics["hf-fixture"] == [metric()]
    assert exclusions == [{"model_id": "hf-no-figures", "repo": "Qwen/Empty", "reason": "no_performance_figures"}]
    assert state["status"] == "completed" and state["formats"] == ["mlx", "gguf"]


def test_outage_keeps_measured_catalog_and_never_partially_registers(monkeypatch):
    monkeypatch.setattr(live, "measured_metrics", lambda *args: {"curated": [metric(source="measured")]})
    monkeypatch.setattr(live, "search_live", lambda *args: (_ for _ in ()).throw(d.HubUnavailable()))
    monkeypatch.setattr(live, "register_records", lambda *args: pytest.fail("must not register after outage"))
    collection = live.collect([], select_runtimes(gpu_reports.apple()), {"live_search": True})
    metrics, _, state = live.persist_collection(object(), collection)
    assert list(metrics) == ["curated"] and state["status"] == "unavailable"
    assert "HF_UNAVAILABLE" in state["message"]


@pytest.mark.parametrize("supported,expected,notice", [(16384, [16384], False), (8192, [16384, 8192], True),
                                                       (2048, [16384, 8192, 2048], True)])
def test_chat_context_prefers_16k_then_8k_then_honest_shorter(monkeypatch, supported, expected, notice):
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
    assert calls == expected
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


def test_no_figures_excludes_models_without_running_an_estimator(monkeypatch):
    record = {"model_id": "fixture", "revision": SHA}
    monkeypatch.setattr(api, "active_models", lambda conn: [record])
    monkeypatch.setattr(api, "select_runtimes", lambda report, workload: [{"runtime": {}}] if workload == "inference"
                        else pytest.fail("inference recommendation must select inference runtimes"))
    collection = live.Collection([], {}, [], {"status": "disabled"})
    monkeypatch.setattr(api, "recommendation_engine", lambda: pytest.fail("no figures must not qualify"))
    monkeypatch.setattr(api.c, "execute", lambda *args, **kwargs: None)
    value = m.RecommendationCreate(host_id="host", report_id="report", workload="inference",
                                   priority="quality", live_search=False).model_dump()
    response = api.store_recommendation(object(), SimpleNamespace(user_id="fixture-owner"), value,
                                        {"fixture": True}, collection=collection)
    assert response["status"] == "no_candidates" and response["candidates"] == []
    assert response["exclusions"][0]["reason"] == "no_performance_figures"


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
