import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openapi_spec_validator import validate
from pydantic import ValidationError

from app import Dataset, TrainingRow, app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT / "examples/dataset.json").read_text(encoding="utf-8"))


def test_openapi_and_export_match():
    schema = app.openapi()
    validate(schema)
    assert json.loads((ROOT / "openapi.json").read_text(encoding="utf-8")) == schema
    operation = schema["paths"]["/api/v1/datasets"]["post"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert set(("400", "401", "403", "404", "409", "501")) <= operation["responses"].keys()


def test_examples():
    Dataset.model_validate(EXAMPLE)
    for line in (ROOT / "examples/train.jsonl").read_text(encoding="utf-8").splitlines():
        TrainingRow.model_validate_json(line)


@pytest.mark.parametrize("field", list(EXAMPLE))
def test_missing_metadata_rejected(field):
    with pytest.raises(ValidationError):
        Dataset.model_validate({k: v for k, v in EXAMPLE.items() if k != field})


@pytest.mark.parametrize("field,value", [("revision", "main"), ("checksum", "bad"),
    ("license", " "), ("source", "file:///tmp/data"), ("format", "csv"), ("split", "")])
def test_invalid_metadata_rejected(field, value):
    with pytest.raises(ValidationError):
        Dataset.model_validate({**EXAMPLE, field: value})


@pytest.mark.parametrize("row", [{}, {"text": ""}, {"text": " \n\t"}, {"text": None},
                                      {"text": 123}, {"text": "ok", "extra": True}])
def test_invalid_rows_rejected(row):
    with pytest.raises(ValidationError):
        TrainingRow.model_validate(row)


def test_draft_fails_closed():
    client = TestClient(app)
    assert client.get("/health").json()["mode"] == "contract-draft"
    missing = client.post("/api/v1/datasets", json=EXAMPLE)
    assert missing.status_code == 401
    assert missing.json()["request_id"] == missing.headers["X-Request-ID"]
    assert missing.headers["WWW-Authenticate"] == "Bearer"
    fake = client.post("/api/v1/datasets", json=EXAMPLE, headers={"Authorization": "Bearer fake"})
    assert fake.status_code == 501  # A supplied string is not an authenticated identity.
    assert client.get("/missing").json()["code"] == "NOT_FOUND"


def test_linter_detects_broken_contract():
    broken = app.openapi()
    broken["paths"]["/api/v1/datasets"]["post"]["responses"] = "invalid"
    with pytest.raises(Exception):
        validate(broken)
