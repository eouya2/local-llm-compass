import copy
import json

from contract import ROOT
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
