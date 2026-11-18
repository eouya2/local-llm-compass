"""Check only an unapproved proposal; it must not change the running API/REC contract."""
import json

from jsonschema import Draft202012Validator
import pytest

from contract import ROOT

SCHEMA = json.loads((ROOT / "proposals/rec07-runtime-binding.schema.json").read_bytes())
CASES = json.loads((ROOT / "proposals/rec07-runtime-binding-cases.json").read_bytes())


def test_proposed_schema_is_well_formed():
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("case", CASES, ids=[case["case"] for case in CASES])
def test_proposed_runtime_states_do_not_alias_observation_and_installation(case):
    assert Draft202012Validator(SCHEMA).is_valid(case["binding"]) is case["valid"]
