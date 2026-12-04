"""Real PostgreSQL and synthetic job data for evidence export."""
import json
from uuid import uuid4

import pytest

from evidence_bundle import checksum, observation_value
import job_control
import test_database
from test_database import DIGEST, sql
import test_job_control_database
from test_job_control_database import event, fixture, post, result
from validation import validate_payload

pytestmark = pytest.mark.database
backend = test_job_control_database.backend
db = test_database.db


def test_observation_status_preserves_explicit_unknown_separately_from_missing():
    assert observation_value({}, "os", ("macos", "linux", "windows")) == {"status": "missing", "value": None}
    assert observation_value({"os": {"status": "unknown", "value": None}}, "os",
                             ("macos", "linux", "windows")) == {"status": "unknown", "value": None}


def test_owner_bundle_has_verifiable_artifacts_and_omits_private_fields(backend):
    secret = "lc_runner_synthetic_private_fixture"
    item = fixture(backend, lease=True, inference_input={"prompt": secret, "max_tokens": 3})
    assert post(backend, item.job, "evidence-bundle", {}, token="bob").status_code == 404
    assert post(backend, item.job, "evidence-bundle", {}, token=item.runner).status_code == 403
    queued = post(backend, item.job, "evidence-bundle", {}).json()
    assert queued["manifest"]["artifacts_absent_reason"] == "result_pending"
    assert post(backend, item.job, "events", event(item), token=item.runner).status_code == 200
    # The job's own runtime counters; a later unparseable line never replaces the measurement.
    lines = ["Performance: backend=cpu device=cpu prompt_tokens_per_second=40.5 generation_tokens_per_second=12.25",
             "Performance: backend=cpu generation_tokens_per_second=unknown"]
    entries = [{"log_id": f"perf_{index}", "sequence": index, "recorded_at": "2026-11-13T00:00:00Z",
                "level": "info", "message": line} for index, line in enumerate(lines, 1)]
    assert post(backend, item.job, "logs", {"lease_id": item.lease, "entries": entries},
                token=item.runner).status_code == 202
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
    assert manifest["artifacts"] == [{"kind": "output", "file_name": None, "checksum": DIGEST, "size_bytes": 3,
                                      "stored": False}]
    # Inference re-runs need the owner's own prompt: only a placeholder is exported.
    args = manifest["reproduce"]["cli"]["args"]
    assert args[args.index("--prompt") + 1] == "<PROMPT>" and args[args.index("--max-tokens") + 1] == "3"
    assert manifest["training"] is manifest["dataset"] is manifest["training_metrics"] is None
    assert manifest["performance"] == {"backend": "cpu", "generation_tokens_per_second": 12.25,
                                       "prompt_tokens_per_second": 40.5}
    assert manifest["artifacts_absent_reason"] is None
    assert manifest["execution"] == {"status": "succeeded", "validation": "PASSED"}
    assert [event["sequence"] for event in manifest["events"]] == [1, 2]
    assert secret not in json.dumps(bundle) and "example.com" not in json.dumps(bundle)
    assert post(backend, item.job, "evidence-bundle", {}, key=key).json() == bundle
    with backend.engine.connect() as connection:
        assert sql(connection, """SELECT count(*) FROM audit_events
            WHERE action='job.evidence_exported' AND resource_id=:id""", id=item.job).scalar_one() == 2


def test_legacy_export_key_cannot_replay_evaluation_text(backend, monkeypatch):
    item = fixture(backend)
    key = uuid4().hex
    old = {"schema_version": "evidence-bundle-v2", "manifest": {
        "training_metrics": {"eval_results": [{"prompt": "private question from old export"}]}}}
    with monkeypatch.context() as previous_release:
        previous_release.setattr(job_control, "manifest_for", lambda *_: old)
        assert post(backend, item.job, "evidence-bundle", {}, key=key).json() == old
    replay = post(backend, item.job, "evidence-bundle", {}, key=key)
    assert replay.status_code == 409 and "private question" not in replay.text
    fresh = post(backend, item.job, "evidence-bundle", {}, key=uuid4().hex)
    assert fresh.status_code == 200 and fresh.json()["schema_version"] == "evidence-bundle-v3"
