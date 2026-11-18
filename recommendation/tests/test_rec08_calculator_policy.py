"""Calculator policy and memory provenance in REC-08 selection (synthetic fixtures, no execution)."""
from copy import deepcopy
import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from rec06_contract import load_catalog
from rec07_contract import Request
from rec08_selector import (BASIS_REASONS, CALCULATOR_EXCLUDED, CalculatorCheck, CatalogSnapshot, MemoryEstimate,
                            ModelIdentity, Option, expand_candidates, recommend_with_trace)

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = load_catalog(ROOT / "contracts/rec06/catalog.json")
GIB = 2**30
RAW = json.loads((ROOT / "fixtures/rec08/cpu-only.json").read_text(encoding="utf-8"))
BUDGET = RAW["request"]["available_bytes"] - RAW["request"]["reserved_bytes"]  # 15 GiB; candidates 1 and 2 GiB


def select(raw):
    return recommend_with_trace(Request.model_validate_json(json.dumps(raw["request"])),
                                CatalogSnapshot.model_validate_json(json.dumps(raw["catalog"])), PLATFORMS)


def scenario(basis="extrapolated", status="does_not_fit", required=None, index=0):
    """Memory priority picks candidate 0 (1 GiB) unless the policy removes it."""
    raw = deepcopy(RAW)
    candidate = raw["catalog"]["candidates"][index]
    candidate["memory"] |= {"basis": basis, "estimated": basis != "measured"}
    candidate["calculator"] = {"calculator": "rec02_memory", "status": status, "required_bytes": required}
    return raw, candidate["candidate_id"]


def entry(result, identifier):
    return next(item for item in result.trace["candidates"] if item["candidate_id"] == identifier)


@pytest.mark.parametrize("basis", ["extrapolated", "borrowed", "fitted"])
def test_evaluated_figure_over_budget_excludes_only_non_measured_budgets(basis):
    raw, identifier = scenario(basis, required=BUDGET + 1)
    result = select(raw)
    assert result.response.status == "ready" and result.response.selected.candidate_id != identifier
    trace = entry(result, identifier)
    assert trace["disposition"] == "excluded" and trace["rules"] == ["calculator_exceeds_budget"]
    assert trace["calculator"]["effect"] == "excluded" and str(BUDGET) in trace["calculator"]["reason"]


def test_measured_budget_is_never_excluded_or_replaced_by_the_calculator():
    raw, identifier = scenario("measured", required=BUDGET + 1)
    result = select(raw)
    selected = result.response.selected
    assert selected.candidate_id == identifier and selected.estimated_memory_bytes == GIB
    assert entry(result, identifier)["calculator"]["effect"] == "disagreement"
    assert any("실측 예산을 그대로 사용합니다" in reason for reason in selected.reasons)
    assert not any(reason in selected.reasons for reason in BASIS_REASONS.values())


@pytest.mark.parametrize("required,excluded", [(BUDGET, False), (BUDGET + 1, True)])
def test_budget_boundary_is_inclusive(required, excluded):
    raw, identifier = scenario("borrowed", status="fits" if not excluded else "does_not_fit", required=required)
    assert (select(raw).response.selected.candidate_id != identifier) == excluded


@pytest.mark.parametrize("required,effect", [(GIB + GIB // 4, "agreement"), (GIB + GIB // 4 + 1, "disagreement"),
                                             (GIB - GIB // 4, "agreement"), (GIB - GIB // 4 - 1, "disagreement")])
def test_tolerance_boundary(required, effect):
    raw, identifier = scenario("extrapolated", status="fits", required=required)
    result = select(raw)
    calculator = entry(result, identifier)["calculator"]
    assert calculator["effect"] == effect and result.response.selected.candidate_id == identifier
    assert calculator["reason"] in result.response.selected.reasons
    assert BASIS_REASONS["extrapolated"] in result.response.selected.reasons


@pytest.mark.parametrize("status", ["needs_information", "unsupported", "invalid_request", "not_applicable"])
def test_unevaluated_calculator_never_supplies_a_number(status):
    raw, identifier = scenario("fitted", status=status)
    result = select(raw)
    calculator = entry(result, identifier)["calculator"]
    assert (calculator["required_bytes"], calculator["gap"], calculator["effect"]) == (None, None, "none")
    assert any("교차검증하지 못했습니다" in reason for reason in result.response.selected.reasons)
    with pytest.raises(ValidationError):
        CalculatorCheck(calculator="rec02_memory", status=status, required_bytes=GIB)
    raw, identifier = scenario("measured", status=status)
    assert not any("계산기" in reason for reason in select(raw).response.selected.reasons)


def test_all_candidates_excluded_by_the_calculator_say_so():
    raw, _ = scenario("fitted", required=BUDGET + 1, index=0)
    candidate = raw["catalog"]["candidates"][1]
    candidate["memory"] |= {"basis": "fitted", "estimated": True}
    candidate["calculator"] = {"calculator": "rec02_memory", "status": "does_not_fit", "required_bytes": BUDGET * 2}
    result = select(raw)
    assert result.response.status == "no_candidates" and CALCULATOR_EXCLUDED in result.response.reasons


def test_basis_must_agree_with_estimated_flag():
    with pytest.raises(ValidationError):
        MemoryEstimate(bytes=GIB, confidence="medium", reference="fixture://m", estimated=True, basis="measured")
    with pytest.raises(ValidationError):
        MemoryEstimate(bytes=GIB, confidence="low", reference="fixture://m", estimated=False, basis="extrapolated")
    assert MemoryEstimate(bytes=GIB, confidence="low", reference="fixture://m", estimated=True).provenance() == "fitted"


def test_policy_is_deterministic_and_does_not_change_candidate_identity():
    raw, identifier = scenario("extrapolated", status="fits", required=2 * GIB)
    first, second = select(raw), select(deepcopy(raw))
    assert first.response == second.response and first.trace == second.trace
    reordered = deepcopy(raw)
    reordered["catalog"]["candidates"].reverse()
    reordered["request"]["candidate_ids"].reverse()
    assert select(reordered).trace == first.trace
    candidate = raw["catalog"]["candidates"][0]
    model = ModelIdentity.model_validate(candidate["model"])
    fields = {key: value for key, value in candidate.items() if key not in ("candidate_id", "model", "execution_validation")}
    without = Option.model_validate_json(json.dumps(fields | {"calculator": None}))
    assert expand_candidates(model, [without])[0].candidate_id == identifier
