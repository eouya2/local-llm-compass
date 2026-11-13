"""Offline contract boundary checks. Not a token verifier or database authorization layer."""
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError

import models
from contract import openapi_contract
from hardware import validate_hardware


def validate_payload(name, payload, *, allow_example=False):
    document = openapi_contract()
    if name not in document["components"]["schemas"]:
        raise ValueError("Unknown contract schema")
    schema = {"$ref": "#/components/schemas/" + name, "components": document["components"]}
    details = []
    for error in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(payload):
        pointer = "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in error.absolute_path)
        if error.validator == "required":
            for key in error.validator_value:
                if key not in error.instance:
                    field = ("/" + pointer if pointer else "") + "/" + key.replace("~", "~0").replace("/", "~1")
                    detail = {"field": field, "code": "REQUIRED"}
                    if detail not in details:
                        details.append(detail)
            continue
        details.append({"field": "/" + pointer if pointer else "", "code": "REQUIRED" if error.validator == "required" else "INVALID_VALUE"})
    if details:
        return details  # no user-supplied values or exception messages in errors
    model = getattr(models, name, None)
    if model is not None:
        try:
            model.model_validate(payload)
        except ValidationError:
            return [{"field": "", "code": "INVALID_VALUE"}]
    report = payload if name == "HardwareReport" else payload.get("report") if name in {"Report", "ReportUpload"} else None
    if report is not None and validate_hardware(report, allow_example=allow_example):
        return [{"field": "" if name == "HardwareReport" else "/report", "code": "INVALID_VALUE"}]
    return []
