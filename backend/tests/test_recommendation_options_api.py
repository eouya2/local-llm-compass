"""Offline consumer regressions: availability and required context are independent of benchmark coverage."""
from types import SimpleNamespace

import pytest

import models as m
import recommendations_api as api


REVISION = "a" * 40


def candidate(model_id, context):
    return {"candidate_id": f"cand_{model_id}_{context}", "configuration": {
        "schema_version": "config-v1", "backend": "llama.cpp", "backend_version": "b1",
        "model_id": model_id, "model_revision": REVISION, "workload": "inference",
        "context_length": context, "batch_size": 512, "quantization": "Q4_K_M"},
        "estimated_memory_bytes": 2**30, "confidence": "low", "reasons": ["Fitted memory; unmeasured quality"],
        "execution_validation": "NOT_TESTED", "runtime": {
            "profile_id": "fixture-cpu", "backend": "cpu", "device_id": "cpu"}}


@pytest.fixture
def storage(monkeypatch):
    records = [{"model_id": name, "revision": REVISION, "architecture": {"parameters": parameters}}
               for name, parameters in (("small", 8_000_000_000), ("large", 120_000_000_000))]
    monkeypatch.setattr(api, "active_models", lambda connection: records)
    monkeypatch.setattr(api.snapshots, "is_preview", lambda report: False)
    monkeypatch.setattr(api.snapshots, "missing_fields", lambda report: [])
    monkeypatch.setattr(api.snapshots, "engine_view", lambda report: report)
    monkeypatch.setattr(api, "select_runtimes", lambda report, workload: [{"runtime": {}}])
    monkeypatch.setattr(api.live, "persist_collection", lambda connection, collection: ({}, [], {"status": "disabled"}))
    monkeypatch.setattr(api.c, "execute", lambda *args, **kwargs: None)
    calls, annotations = [], []

    def annotate(candidates, metrics, supplied_records, purpose, priority):
        annotations.append((metrics, supplied_records, purpose, priority))
        return candidates

    monkeypatch.setattr(api.live, "annotate", annotate)
    return SimpleNamespace(records=records, calls=calls, annotations=annotations)


def store(monkeypatch, storage, minimum, candidates, *, unknown=False):
    def run(**kwargs):
        storage.calls.append(dict(kwargs["request"]))
        return {"status": "ready", "rec08": {"targets": [{"estimate_unknown": [
            {"model_id": "large", "reason": "memory_estimate_unknown"}] if unknown else []}]}}

    monkeypatch.setattr(api, "recommendation_engine", lambda: (run, REVISION))
    monkeypatch.setattr(api, "validate_decision", lambda decision, *args: ("ready", [], candidates))
    value = m.RecommendationCreate(host_id="host", report_id="report", workload="inference", priority="quality",
                                   min_context_tokens=minimum, live_search=False, purpose="chat").model_dump()
    response = api.store_recommendation(object(), SimpleNamespace(user_id="owner"), value,
                                        {"fixture": True}, collection=object())
    return response


def test_empty_metrics_still_runs_engine_and_passes_full_metadata_to_annotation(monkeypatch, storage):
    response = store(monkeypatch, storage, 8192, [candidate("large", 8192)])
    assert response["status"] == "ready" and len(response["candidates"]) == 1
    assert len(storage.calls) == 1 and "performance_model_ids" not in storage.calls[0]
    assert storage.annotations == [({}, storage.records, "chat", "quality")]
    assert not any(item["reason"] == "no_performance_figures" for item in response["exclusions"])


def test_chat_keeps_large_8k_alternative_even_when_small_16k_fits(monkeypatch, storage):
    rows = [candidate("small", 16384), candidate("large", 8192)]
    response = store(monkeypatch, storage, 5001, rows)
    assert [call["min_context_tokens"] for call in storage.calls] == [5001]
    assert response["input"]["min_context_tokens"] == 5001
    assert [(row["configuration"]["model_id"], row["configuration"]["context_length"])
            for row in response["candidates"]] == [("small", 16384), ("large", 8192)]
    assert any("절충안" in notice for notice in response["notices"])


def test_user_required_minimum_is_never_replaced_by_chat_preference(monkeypatch, storage):
    response = store(monkeypatch, storage, 24577, [candidate("small", 24832)])
    assert [call["min_context_tokens"] for call in storage.calls] == [24577]
    assert response["input"]["min_context_tokens"] == 24577
    assert response["notices"] == []


def test_unknown_memory_is_explicit_not_a_missing_benchmark_exclusion(monkeypatch, storage):
    response = store(monkeypatch, storage, 8192, [candidate("small", 16384)], unknown=True)
    assert response["exclusions"][0]["model_id"] == "large"
    assert response["exclusions"][0]["reason"] == "memory_estimate_unknown"
