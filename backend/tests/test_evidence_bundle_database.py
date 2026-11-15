"""Real PostgreSQL and synthetic job data for evidence export."""
import json
from uuid import uuid4

import pytest

from evidence_bundle import checksum
import test_database
from test_database import DIGEST, sql
import test_job_control_database
from test_job_control_database import event, fixture, post, result
from validation import validate_payload

pytestmark = pytest.mark.database
backend = test_job_control_database.backend
db = test_database.db


def test_owner_bundle_has_verifiable_artifacts_and_omits_private_fields(backend):
    secret = "lc_runner_synthetic_private_fixture"
    item = fixture(backend, lease=True, inference_input={"prompt": secret, "max_tokens": 3})
    assert post(backend, item.job, "evidence-bundle", {}, token="bob").status_code == 404
    assert post(backend, item.job, "evidence-bundle", {}, token=item.runner).status_code == 403
    queued = post(backend, item.job, "evidence-bundle", {}).json()
    assert queued["manifest"]["artifacts_absent_reason"] == "result_pending"
    assert post(backend, item.job, "events", event(item), token=item.runner).status_code == 200
    artifact = {"artifact_id": secret, "kind": "output", "checksum": DIGEST,
                "size_bytes": 3, "media_type": "text/plain"}
    done = result(item, status="succeeded", artifacts=[artifact]) | {"execution_validation": "PASSED"}
    assert post(backend, item.job, "result", done, token=item.runner).status_code == 200
    key = uuid4().hex
    bundle = post(backend, item.job, "evidence-bundle", {}, key=key).json()
    assert not validate_payload("EvidenceBundle", bundle)
    manifest = bundle["manifest"]
    assert bundle["checksum"] == checksum(manifest)
    assert bundle["checksum"] != checksum(manifest | {"service_version": "changed"})
    assert manifest["artifacts"] == [{"kind": "output", "checksum": DIGEST, "size_bytes": 3}]
    assert manifest["artifacts_absent_reason"] is None
    assert manifest["execution"] == {"status": "succeeded", "validation": "PASSED"}
    assert [event["sequence"] for event in manifest["events"]] == [1, 2]
    assert secret not in json.dumps(bundle) and "example.com" not in json.dumps(bundle)
    assert post(backend, item.job, "evidence-bundle", {}, key=key).json() == bundle
    with backend.engine.connect() as connection:
        assert sql(connection, """SELECT count(*) FROM audit_events
            WHERE action='job.evidence_exported' AND resource_id=:id""", id=item.job).scalar_one() == 2
