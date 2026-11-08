"""Validate pinned HW-01 structure/formats/semantics without reducing evidence."""
import json

from jsonschema import Draft202012Validator, FormatChecker

from contract import ROOT
from vendor.hw01.semantics import validate_report_semantics

SCHEMA = json.loads((ROOT / "vendor/hw01/schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def validate_hardware(report, *, allow_example=False):
    errors = ["schema:" + error.json_path for error in VALIDATOR.iter_errors(report)]
    if errors:
        return errors
    errors.extend(validate_report_semantics(report))
    if report["report_kind"] == "example" and not allow_example:
        errors.append("example report cannot be uploaded as a live observation")
    # Consumer guard for HW-01 PR #35 review; the upstream checker is unchanged.
    if any(item["kind"] == "local_probe" and item["scope"] == "reference" for item in report["evidence"]):
        errors.append("local_probe requires observation scope")
    return errors
