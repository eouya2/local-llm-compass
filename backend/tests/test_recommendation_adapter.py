"""CPU input normalization preserves report scope and counts a shared pool once."""
from copy import deepcopy
import json

import pytest

from contract import ROOT
from recommendation_adapter import cpu_pool, same_cpu


def test_m5_cpu_uses_its_shared_execution_pool_once():
    report = json.loads((ROOT.parent / "docs/evidence/hw02/m5-max-enriched-report.json").read_bytes())
    assert cpu_pool(report) == ("environment-ram", 75_493_818_368)
    pool = next(p for p in report["memory"]["pools"] if p["id"] == "environment-ram")
    report["cpu"]["memory_pool_ids"].append(pool["id"])
    report["memory"]["pools"].append(deepcopy(pool) | {"id": "gpu-only", "kind": "dedicated_vram"})
    assert cpu_pool(report) == ("environment-ram", 75_493_818_368)
    pool["scope"] = "physical_host"
    assert cpu_pool(report) == (None, None)
    pool["scope"] = "execution_environment"
    pool["available_bytes"]["status"] = "unknown"
    assert cpu_pool(report) == ("environment-ram", None)


@pytest.mark.parametrize("pinned,observed,expected", [
    ("Apple  M5\tMax", " Apple M5 Max ", True),
    ("Apple M5 Max", "Apple M5 Pro", False),
    ("Apple M5 Max", None, False),
    (None, None, True),
])
def test_cpu_evidence_pin_normalizes_only_whitespace(pinned, observed, expected):
    assert same_cpu(pinned, observed) is expected
