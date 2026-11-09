import copy
import json

from contract import ROOT
from validation import validate_payload


def test_conditional_support_is_preserved_in_api_contract():
    value = copy.deepcopy(json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))["SupportEvidence"])
    value["verdict"] = "conditional"
    assert not validate_payload("SupportEvidence", value)


def test_execution_success_is_not_a_support_verdict():
    value = copy.deepcopy(json.loads((ROOT / "examples/api.json").read_text(encoding="utf-8"))["SupportEvidence"])
    value["verdict"] = "PASSED"
    assert validate_payload("SupportEvidence", value)
