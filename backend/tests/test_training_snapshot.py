import copy
import json

from contract import ROOT
from contract import plan_digest
import pytest
from validation import validate_payload

EXAMPLES = json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))


def test_training_recommendation_freezes_dataset_reference():
    value = copy.deepcopy(EXAMPLES["Recommendation"])
    value["status"] = "ready"
    value["candidates"] = [copy.deepcopy(EXAMPLES["Candidate"])]
    value["candidates"][0]["configuration"]["workload"] = "lora"
    value["input"]["workload"] = "lora"
    value["input"]["dataset"] = EXAMPLES["Dataset"]
    assert not validate_payload("Recommendation", value)
    value["input"]["dataset"] = None
    assert validate_payload("Recommendation", value)


def test_training_dataset_can_be_requested_as_missing_information():
    value = copy.deepcopy(EXAMPLES["Recommendation"])
    value["input"]["workload"] = "lora"
    value["status"] = "needs_information"
    value["candidates"] = []
    value["missing_fields"] = ["dataset"]
    assert not validate_payload("Recommendation", value)


def test_inference_recommendation_rejects_training_dataset():
    value = copy.deepcopy(EXAMPLES["RecommendationCreate"])
    value["workload"] = "inference"
    value["dataset"] = EXAMPLES["Dataset"]
    assert validate_payload("RecommendationCreate", value)


@pytest.mark.parametrize("field,value", [
    ("lora_rank", 16), ("num_layers", 4), ("iters", 60), ("max_seq_length", 1024),
    ("dataset_revision", "e" * 40),
])
def test_each_training_setting_changes_the_consented_digest(field, value):
    plan = copy.deepcopy(EXAMPLES["PlanCreate"])
    original = plan_digest(plan)
    plan["configuration"]["training"][field] = value
    assert plan_digest(plan) != original


def test_training_comparison_rejects_inconsistent_counts():
    value = copy.deepcopy(EXAMPLES["TrainingMetrics"])
    assert not validate_payload("TrainingMetrics", value)
    value["keyword_hits_after"] = value["eval_items"] + 1
    assert validate_payload("TrainingMetrics", value)
    value["keyword_hits_after"] = 0
    value["eval_results"] = []
    assert validate_payload("TrainingMetrics", value)


def test_inference_configuration_cannot_carry_training_options():
    configuration = copy.deepcopy(EXAMPLES["Configuration"])
    configuration["workload"] = "inference"
    assert validate_payload("Configuration", configuration)
