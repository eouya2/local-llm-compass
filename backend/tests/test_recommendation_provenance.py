"""Memory provenance (measured / extrapolated / borrowed / fitted) and the calculator selection policy
through the adapter, on the committed REC-08 inputs. Reports are synthetic; no model is executed."""
from datetime import date
import json

from pydantic import ValidationError
import pytest

from contract import ROOT
import gpu_reports
import recommendation_adapter as adapter
from runtime_profiles import select_runtimes

REC = ROOT.parent / "recommendation"
INPUTS = ROOT.parent / "config/rec08-cpu-inputs.demo.json"
SPEC = ROOT.parent / "docs/evidence/hw05/rec08-targets.json"
pytestmark = pytest.mark.skipif(not (REC / "rec08_selector.py").is_file() or not INPUTS.is_file(),
                                reason="REC-08 sources and demo inputs are outside the backend-only build context")
CURATED = json.loads((ROOT / "examples/demo-models.json").read_text(encoding="utf-8"))
RAW = json.loads(INPUTS.read_text(encoding="utf-8")) if INPUTS.is_file() else {"options": []}
SPARK = {(o["model_id"], o["context_tokens"]): o for o in RAW["options"]
         if o["platform_id"] == "nvidia-spark" and o.get("backend") == "cuda"}
AS_OF = date.fromisoformat(SPARK[("qwen3-0-6b", 16384)]["collected"]) if SPARK else None


@pytest.fixture
def selector(monkeypatch):
    monkeypatch.syspath_prepend(str(REC))
    import rec08_selector
    return rec08_selector


def run(selector, report=None, inputs=INPUTS):
    report = report or gpu_reports.gb10()
    request = {"report_id": report["report_id"], "workload": "inference", "priority": "memory",
               "min_context_tokens": 2048}
    return adapter.select(selector, request=request, report=report, models=CURATED, runtimes=select_runtimes(report),
                          catalog_revision="c" * 40, algorithm_revision=selector.ALGORITHM_REVISION,
                          evidence_as_of=AS_OF, inputs_path=str(inputs))


def spark_candidate(decision, model_id, context):
    """(catalog candidate, trace entry, evidence, calculator diagnostic, choice or None) on the CUDA target."""
    target = next(t for t in decision["rec08"]["targets"] if t["backend"] == "cuda")
    candidate = next(c for c in target["catalog"]["candidates"]
                     if c["model"]["model_id"] == model_id and c["context_tokens"] == context)
    identifier = candidate["candidate_id"]
    trace = next(item for item in target["trace"]["candidates"] if item["candidate_id"] == identifier)
    choice = next((c for c in (decision["selected"], *decision["alternatives"]) if c["candidate_id"] == identifier), None)
    return candidate, trace, target["evidence"][identifier], target["trace"]["calculators"][identifier], choice


def test_spark_long_context_is_extrapolated_not_measured(selector):
    assert (SPARK[("qwen3-0-6b", 16384)]["memory_basis"], SPARK[("qwen3-0-6b", 16384)]["source_context_tokens"]) == (
        "extrapolated", 8192)
    decision = run(selector)
    candidate, _, evidence, diagnostic, choice = spark_candidate(decision, "qwen3-0-6b", 16384)
    assert evidence["memory"] == "estimated" and evidence["memory_basis"] == "extrapolated"
    assert candidate["memory"] | {"bytes": None} == {"bytes": None, "confidence": "low", "estimated": True,
                                                     "basis": "extrapolated", "reference": candidate["memory"]["reference"]}
    assert (diagnostic["selection_memory_source"], diagnostic["selection_memory_basis"]) == ("estimated", "extrapolated")
    assert choice is not None and selector.BASIS_REASONS["extrapolated"] in choice["reasons"]
    candidate, _, evidence, diagnostic, choice = spark_candidate(decision, "qwen3-0-6b", 8192)
    assert (evidence["memory"], evidence["memory_basis"], candidate["memory"]["estimated"]) == ("measured", "measured", False)
    assert diagnostic["selection_memory_source"] == "measured" and diagnostic["effect"] == "diagnostic_only"
    assert not any(reason in choice["reasons"] for reason in selector.BASIS_REASONS.values())


def test_every_committed_option_states_its_basis_and_the_builder_reproduces_it():
    assert all("memory_basis" in option and "source_context_tokens" in option for option in RAW["options"])
    for option in adapter.Inputs.model_validate_json(INPUTS.read_bytes()).options:
        assert (option.memory_basis == "measured") == (option.memory_confidence != "low")
        assert option.memory_basis != "fitted"
    import importlib.util
    spec = importlib.util.spec_from_file_location("builder", ROOT.parent / "tools/build_rec08_cpu_inputs.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    assert builder.build(json.loads(SPEC.read_text(encoding="utf-8"))) == RAW


@pytest.mark.parametrize("change", [
    {"memory_basis": "extrapolated", "source_context_tokens": None},
    {"memory_basis": "extrapolated", "source_context_tokens": 16384},
    {"memory_basis": "measured", "source_context_tokens": 8192},
    {"memory_basis": "fitted", "source_context_tokens": 8192},
])
def test_inconsistent_provenance_is_rejected(change):
    option = SPARK[("qwen3-0-6b", 16384)] | change
    with pytest.raises(ValidationError):
        adapter.InputOption.model_validate_json(json.dumps(option))


def test_borrowed_budget_never_carries_a_speed():
    borrowed = next(o for o in RAW["options"] if o["memory_basis"] == "borrowed")
    assert "speed" not in borrowed
    speed = {"tokens_per_second": 1.0, "comparison_group": "fixture", "reference": "https://example.com/s"}
    with pytest.raises(ValidationError):
        adapter.InputOption.model_validate_json(json.dumps(borrowed | {"speed": speed}))


def fake_calculator(required_by_context):
    """A calculator_trace stand-in that evaluated every option: required bytes per context, on the target pool."""
    import calculator_trace

    real = calculator_trace.evaluate_option

    def evaluate(**kwargs):
        value = real(**kwargs)
        required = required_by_context.get(kwargs["configuration"]["context_tokens"])
        if required is None:
            return value
        pool = kwargs["target"]["memory_pool_id"]
        return value | {"status": "does_not_fit", "result": {"status": "does_not_fit", "pools": [
            {"pool_id": pool, "required_bytes": required}]}}
    return evaluate


def test_calculator_excludes_extrapolated_but_never_measured_candidates(selector, monkeypatch):
    import calculator_trace

    huge = 2**50  # far beyond any addressable budget
    monkeypatch.setattr(calculator_trace, "evaluate_option", fake_calculator({8192: huge, 16384: huge}))
    report = gpu_reports.gb10()
    decision = run(selector, report)
    _, trace, _, _, choice = spark_candidate(decision, "qwen3-0-6b", 16384)
    assert "calculator_exceeds_budget" in trace["rules"] and choice is None
    assert trace["calculator"]["effect"] == "excluded"
    _, trace, _, _, choice = spark_candidate(decision, "qwen3-0-6b", 8192)
    assert trace["disposition"] == "eligible" and trace["calculator"]["effect"] == "disagreement"
    assert choice["estimated_memory_bytes"] == SPARK[("qwen3-0-6b", 8192)]["memory_bytes"]
    assert any("실측 예산을 그대로 사용합니다" in reason for reason in choice["reasons"])
    # Same inputs (report, evidence date, inputs file), same output.
    assert run(selector, report) == decision


def test_unevaluated_real_calculator_never_changes_selection(selector):
    """The production calculators lack tensor layouts/profiles for catalog records: needs_information,
    so the selection equals one without any calculator, and no figure appears."""
    decision = run(selector)
    _, trace, _, diagnostic, _ = spark_candidate(decision, "qwen3-0-6b", 16384)
    assert diagnostic["status"] in ("needs_information", "unsupported", "not_applicable", "invalid_request")
    assert trace["calculator"]["required_bytes"] is None and trace["disposition"] == "eligible"
