"""Strict, offline validation against pinned HW/REC/BE wire contracts."""

from __future__ import annotations

import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, validators
from jsonschema.exceptions import ValidationError

from .plan_contracts.hardware_semantics import validate_report_semantics

MAX_INPUT_BYTES = 4 * 1024 * 1024
CONTRACTS = Path(__file__).with_name("plan_contracts")


class PlanError(ValueError):
    """A stable code and schema location, never raw input or an OS exception."""

    def __init__(self, code, field=""):
        self.code = code
        self.field = field
        super().__init__(code + (" at " + field if field else ""))


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PlanError("duplicate_json_key")
        result[key] = value
    return result


def _constant(_value):
    raise PlanError("non_finite_number")


def load_json(path):
    """Read a bounded JSON document; duplicates are not silently overwritten."""
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_INPUT_BYTES + 1)
    return decode_json(data)


def decode_json(data):
    """Decode bounded UTF-8 bytes with the same strict rules as file inputs."""
    if not isinstance(data, bytes):
        raise PlanError("invalid_json")
    if len(data) > MAX_INPUT_BYTES:
        raise PlanError("input_too_large")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                          parse_constant=_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise PlanError("invalid_json") from None
    except ValueError as error:
        if isinstance(error, PlanError):
            raise
        raise PlanError("invalid_json") from None


def _json_value(value):
    if isinstance(value, dict):
        if any(type(key) is not str for key in value):
            raise PlanError("invalid_json_key")
        for item in value.values():
            _json_value(item)
    elif isinstance(value, list):
        for item in value:
            _json_value(item)
    elif type(value) is float:
        if not math.isfinite(value):
            raise PlanError("non_finite_number")
    elif value is not None and type(value) not in (str, int, bool):
        raise PlanError("invalid_json_type")


def canonical_digest(value):
    """Same canonical encoding as BE plan_digest; callers choose the scope."""
    try:
        _json_value(value)
        payload = json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        if isinstance(error, PlanError):
            raise
        raise PlanError("invalid_json") from None
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _strict_pattern(validator, pattern, instance, schema):
    if isinstance(instance, str) and pattern.startswith("^") and pattern.endswith("$"):
        # Python's re.search('$') also matches before a trailing newline.
        # Whole-field IDs/revisions must match the strict producer DTO semantics.
        if re.fullmatch(pattern, instance) is None:
            yield ValidationError("Value does not fully match the contract pattern.")
    else:
        yield from Draft202012Validator.VALIDATORS["pattern"](
            validator, pattern, instance, schema
        )


# JSON Schema normally accepts 1.0 as an integer; strict BE/REC DTOs do not.
StrictValidator = validators.extend(
    Draft202012Validator,
    validators={"pattern": _strict_pattern},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _checker, instance: type(instance) is int
    ),
)


@lru_cache(maxsize=16)
def _validator(schema_name, definition):
    if schema_name not in {"hardware", "recommendation_request", "recommendation_response",
                           "backend", "request"}:
        raise PlanError("unknown_contract")
    schema = load_json(CONTRACTS / (schema_name + ".json"))
    if definition is not None:
        if schema_name != "backend" or definition not in schema["$defs"]:
            raise PlanError("unknown_contract_definition")
        schema = {"$ref": "#/$defs/" + definition, "$defs": schema["$defs"]}
    return StrictValidator(schema, format_checker=FormatChecker())


def validate(value, schema_name, definition=None):
    try:
        _json_value(value)
        error = next(_validator(schema_name, definition).iter_errors(value), None)
    except RecursionError:
        raise PlanError("invalid_json") from None
    if error is not None:
        # Only the schema traversal path, never validation messages/input values.
        field = "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1")
                                 for part in error.absolute_path)
        raise PlanError("invalid_" + schema_name, field)


def validate_hardware(report):
    validate(report, "hardware")
    if validate_report_semantics(report):
        raise PlanError("hardware_semantics", "/hardware")
