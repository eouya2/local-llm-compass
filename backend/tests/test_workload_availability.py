"""Real measured-only selection against synthetic evidence; no model/provider execution."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

import cuda_training_fixtures as fixtures
import datasets
import gpu_reports
import models as m
import workload_availability as availability
from contract import ROOT, openapi_contract

REC = ROOT.parent / "recommendation"


@pytest.fixture
def evidence(monkeypatch, tmp_path):
    if not (REC / "rec08_selector.py").is_file():
        pytest.skip("REC-08 source is outside the backend-only build context")
    monkeypatch.syspath_prepend(str(REC))
    monkeypatch.setenv("DATASET_DIR", str(ROOT.parent / "datasets"))
    report = gpu_reports.nvidia_dgpu("615.71.09")
    dataset = datasets.dataset_record(next(datasets.load_manifest())).model_dump()
    options = [fixtures.option(report, dataset, workload) for workload in ("lora", "qlora")]
    path = tmp_path / "evidence.json"
    monkeypatch.setenv("REC08_CPU_INPUTS", str(path))

    def store(values):
        path.write_text(json.dumps({"schema_version": "rec08-cpu-inputs-v1", "reserved_bytes": gpu_reports.GIB,
                                    "options": values}), encoding="utf-8")

    store(options)
    return report, dataset, [fixtures.record()], options, store


@pytest.mark.parametrize("workload", ["lora", "qlora"])
def test_available_requires_the_real_selectable_measured_workload(evidence, workload):
    report, dataset, records, _, _ = evidence
    result = availability.training_support("test-host", report, dataset, records, workload)
    assert result["available"] and result["candidate_count"] == 1 and result["reason"] is None


def test_missing_measurements_and_different_dataset_bytes_are_not_hardware_failure(evidence):
    report, dataset, records, options, store = evidence
    store([])
    assert availability.training_support("test-host", report, dataset, records, "qlora")["reason"] == "training_not_measured"
    store(options)
    changed = dataset | {"checksum": "sha256:" + "f" * 64}
    result = availability.training_support("test-host", report, changed, records, "qlora")
    assert not result["available"] and result["reason"] == "training_not_measured"


def test_measured_memory_exclusion_is_distinct_from_unknown_and_unsupported(evidence):
    report, dataset, records, _, _ = evidence
    constrained = deepcopy(report)
    constrained["memory"]["pools"][1]["available_bytes"]["value"] = 1
    assert availability.training_support("test-host", constrained, dataset, records, "lora")["reason"] == "insufficient_resources"
    unknown = deepcopy(report)
    unknown["memory"]["pools"][1]["available_bytes"] = gpu_reports.unknown("vram-probe")
    assert availability.training_support("test-host", unknown, dataset, records, "lora")["reason"] == "training_information_missing"
    unsupported = deepcopy(report)
    unsupported["gpu_inventory"] = {"status": "complete", "devices": []}
    assert availability.training_support("test-host", unsupported, dataset, records, "lora")["reason"] == "training_runtime_unavailable"
    unsupported["gpu_inventory"]["status"] = "unknown"
    assert availability.training_support("test-host", unsupported, dataset, records, "lora")["reason"] == "training_information_missing"


def test_dataset_and_catalog_are_required_before_admitting_measured_settings(evidence):
    report, dataset, records, _, _ = evidence
    assert availability.training_support("test-host", report, None, records, "lora")["reason"] == "dataset_unavailable"
    assert availability.training_support("test-host", report, dataset, [], "lora")["reason"] == "training_catalog_unavailable"


def test_contract_keeps_new_requests_distinct_from_immutable_historical_inputs():
    value = {"host_id": "host", "report_id": "report", "workload": "inference", "priority": "memory", "purpose": "chat_ko"}
    historical = m.HistoricalRecommendationInput.model_validate(value)
    assert historical.purpose == "chat_ko"
    with pytest.raises(ValidationError):
        m.RecommendationCreate.model_validate(value)
    contract = openapi_contract()
    path = contract["paths"]["/api/v1/hosts/{host_id}/workload-availability"]["get"]
    assert any(item["name"] == "report_id" and item["required"] for item in path["parameters"])
    assert not any(item["name"] == "Idempotency-Key" for item in path["parameters"])
    assert contract["components"]["schemas"]["LocalAgentAvailability"]["properties"]["local_tools"]["const"] is False
