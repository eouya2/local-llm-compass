"""Integration boundaries, not new hardware execution or calibration evidence."""
import importlib
import json
from pathlib import Path
import tomllib

import pytest

from rec02_memory import EstimateRequest, estimate
from test_rec02_memory import payload

ROOT = Path(__file__).resolve().parents[1]


def test_calculators_and_bridge_are_all_exported_by_the_distribution():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text())
    modules = metadata["tool"]["setuptools"]["py-modules"]
    for name in ("rec02_memory", "rec03_lora_memory", "rec04_qlora_memory", "calculator_trace"):
        assert name in modules
        assert importlib.import_module(name).__name__ == name


@pytest.mark.parametrize("field", ["key_cache_dtype", "value_cache_dtype"])
def test_unresolved_runtime_cache_dtype_is_unknown_not_an_invented_default(field):
    raw = payload()
    raw["configuration"][field] = None
    raw["profile"]["configuration"][field] = None
    result = estimate(EstimateRequest.model_validate_json(json.dumps(raw)))
    assert result.status == "needs_information"
    assert "configuration." + field in result.missing_fields
    assert result.estimated_total_bytes is None
    assert not result.recommendable


def test_inference_request_schema_includes_current_unknown_cache_contract():
    assert json.loads((ROOT / "schemas/rec02-request.json").read_text()) == EstimateRequest.model_json_schema()


def test_stale_qlora_allocation_is_not_reported_as_a_used_estimate_reference():
    from rec04_qlora_memory import estimate as estimate_qlora
    from test_rec04_qlora_memory import parse, payload as qlora_payload

    raw = qlora_payload()
    raw["training"]["micro_batch"] *= 2
    result = estimate_qlora(parse(raw))
    assert result.status == "needs_information"
    assert raw["allocation"]["reference"] not in result.estimate_references
    assert result.pools[0].required_bytes is None
