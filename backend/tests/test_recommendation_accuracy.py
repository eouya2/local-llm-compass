"""REC-05 accuracy replay (tools/evaluate_recommendations.py) over the committed measurements."""
import importlib.util
import json

import pytest

from contract import ROOT

TOOL = ROOT.parent / "tools/evaluate_recommendations.py"
REPORT = ROOT.parent / "docs/evidence/hw05/RECOMMENDATION_ACCURACY.json"
pytestmark = pytest.mark.skipif(not TOOL.is_file() or not REPORT.is_file(),
                                reason="evaluation tool and evidence are outside the backend-only build context")


@pytest.fixture(scope="module")
def replay():
    spec = importlib.util.spec_from_file_location("evaluate_recommendations", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, module.evaluate()


def test_measured_path_false_positives_never_rise_above_the_recorded_value(replay):
    _, value = replay
    recorded = json.loads(REPORT.read_text(encoding="utf-8"))["summary"]
    for path in ("measured", "training_measured", "extrapolated_leave_context_out", "fitted_leave_one_model_out"):
        assert value["summary"][path]["fp"] <= recorded[path]["fp"], path
    assert recorded["measured"]["fp"] == 0 and value["summary"]["measured"]["under_reserved_configurations"] == []


def test_committed_report_is_the_replay_of_the_committed_inputs(replay):
    _, value = replay
    assert json.loads(REPORT.read_text(encoding="utf-8")) == value


def test_confusion_counts_a_single_byte_of_under_reservation_as_a_false_positive(replay):
    module, _ = replay
    exact = {"platform_id": "p", "model_id": "m", "context_tokens": 2048, "measured_need_bytes": 1000,
             "predicted_memory_bytes": 1000}
    short = exact | {"predicted_memory_bytes": 999}
    assert module.confusion([exact])["fp"] == 0
    assert module.confusion([short])["fp"] == 1 and module.confusion([short])["under_reserved_configurations"] == ["p/m/2048"]
    generous = exact | {"predicted_memory_bytes": 4000}
    counts = module.confusion([generous])
    # Truly fits from 1.0 x need up; the recommender says "fits" only at its own 4000-byte figure.
    assert (counts["tp"], counts["fp"], counts["fn"]) == (1, 0, len([f for f in module.BUDGET_FACTORS if f >= 1]))
