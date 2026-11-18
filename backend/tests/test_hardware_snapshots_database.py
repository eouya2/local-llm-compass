"""Manual hardware snapshots and their non-executable recommendation preview on real PostgreSQL.

Manual values are test inputs; the preview runs the real REC-08 selector on test-only evidence.
"""
import json
from uuid import uuid4

import pytest
from sqlalchemy.exc import DBAPIError

import gpu_reports
from gpu_reports import GIB
import hardware_snapshots
import recommendations_api
import test_database
from test_database import sql
from test_job_control_database import backend, fixture  # noqa: F401  (pytest fixture)
from test_job_dispatch_database import call, job_create
from test_recommendations_api_database import fixture_figures  # noqa: F401  (pytest fixture)
from test_gpu_dispatch_database import api, write_options  # noqa: F401  (pytest fixture)

pytestmark = pytest.mark.database
db = test_database.db
UNKNOWN = {"os": None, "architecture": None, "ram_total_bytes": None, "gpu_name": None, "provenance": "user_report"}


def snapshot(client, token="alice", key=None, **manual):
    return call(client, "POST", "/hardware-snapshots", {"manual": UNKNOWN | manual}, token=token, key=key)


def preview(client, snapshot_id, token="alice", **changes):
    value = {"snapshot_id": snapshot_id, "workload": "inference", "priority": "memory",
             "min_context_tokens": 1024, "purpose": "docs", "live_search": False} | changes
    return call(client, "POST", "/recommendations", value, token=token)


def test_create_get_owner_isolation_replay_and_unknown_preservation(backend):  # noqa: F811
    item = fixture(backend)
    key = uuid4().hex
    created = snapshot(backend, key=key, ram_total_bytes=0)
    assert created.status_code == 201, created.text
    body = created.json()
    identifier = body["snapshot_id"]
    # 0 is a reported value, null is unknown: neither is rewritten into the other.
    assert body == {"snapshot_id": identifier, "owner_id": "alice", "executable": False,
                    "manual": UNKNOWN | {"ram_total_bytes": 0}}
    assert snapshot(backend, key=key, ram_total_bytes=0).json() == body  # idempotent replay
    assert snapshot(backend, key=key, ram_total_bytes=1).status_code == 409  # same key, other payload
    assert call(backend, "GET", f"/hardware-snapshots/{identifier}").json() == body
    assert call(backend, "GET", f"/hardware-snapshots/{identifier}", token="bob").status_code == 404
    assert call(backend, "GET", "/hardware-snapshots/snap_missing").status_code == 404
    assert snapshot(backend, token=item.runner).status_code == 403

    unknown = snapshot(backend).json()
    assert call(backend, "GET", f"/hardware-snapshots/{unknown['snapshot_id']}").json()["manual"] == UNKNOWN
    with backend.engine.connect() as connection:
        rows = sql(connection, "SELECT id,manual FROM hardware_snapshots WHERE id IN (:a,:b)",
                   a=identifier, b=unknown["snapshot_id"]).all()
        assert sql(connection, "SELECT count(*) FROM hardware_snapshots WHERE id=:id", id=identifier).scalar_one() == 1
    stored = dict(rows)
    # Explicit JSON nulls, not absent keys or zeros.
    assert stored[unknown["snapshot_id"]] == UNKNOWN and stored[identifier]["ram_total_bytes"] == 0

    for manual in ({"ram_total_bytes": -1}, {"gpu_name": ""}, {"os": "freebsd"}, {"provenance": "observation"},
                   {"ram_total_bytes": 1.5}):
        assert snapshot(backend, **manual).status_code == 400, manual
    assert call(backend, "POST", "/hardware-snapshots", {"manual": {"os": "linux"}}).status_code == 400


def test_preview_needs_exact_missing_fields_without_engine_or_live_search(backend, monkeypatch):  # noqa: F811
    monkeypatch.setattr(recommendations_api, "recommendation_engine",
                        lambda: pytest.fail("the engine must not run without platform and memory"))
    monkeypatch.setattr(recommendations_api.live, "collect",
                        lambda *args: pytest.fail("no live search without platform and memory"))
    for manual, missing in [({}, ["os", "architecture", "ram_total_bytes"]),
                            ({"os": "linux", "architecture": "x86_64"}, ["ram_total_bytes"]),
                            ({"os": "macos", "ram_total_bytes": 16 * GIB}, ["architecture"])]:
        identifier = snapshot(backend, **manual).json()["snapshot_id"]
        response = preview(backend, identifier, live_search=True)
        assert response.status_code == 201, response.text
        result = response.json()
        assert (result["status"], result["missing_fields"], result["candidates"]) == ("needs_information", missing, [])
        assert result["input"]["snapshot_id"] == identifier and result["input"]["host_id"] is None
        assert result["notices"] == [hardware_snapshots.NOTICE]
    assert preview(backend, identifier, token="bob").status_code == 404
    assert preview(backend, "snap_missing").status_code == 404


@pytest.mark.parametrize("manual,platforms,backends", [
    ({"os": "macos", "architecture": "aarch64", "ram_total_bytes": 32 * GIB, "gpu_name": None},
     [("cpu-apple", "cpu"), ("apple-metal", "metal")], ["metal", "cpu"]),
    ({"os": "linux", "architecture": "x86_64", "ram_total_bytes": 32 * GIB, "gpu_name": "RTX 4090"},
     [("cpu-linux", "cpu"), ("nvidia-linux", "cuda")], ["cpu"]),
])
def test_preview_ranks_reported_values_and_can_never_be_executed(api, manual, platforms, backends):  # noqa: F811
    item = fixture(api)
    observed = (gpu_reports.apple() if manual["os"] == "macos"
                else gpu_reports.nvidia_dgpu("591.44"))  # only to pin the same runtime checksums
    write_options(api, item, observed, platforms)
    identifier = snapshot(api, **manual).json()["snapshot_id"]
    response = preview(api, identifier)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["status"] == "ready", result
    assert [candidate["runtime"]["backend"] for candidate in result["candidates"]] == backends
    assert all(candidate["execution_validation"] == "NOT_TESTED" for candidate in result["candidates"])
    assert result["notices"][:2] == [hardware_snapshots.NOTICE, hardware_snapshots.MEMORY_NOTICE]
    # A reported GPU name without VRAM is not evaluated; the CUDA runtime is never chosen from a name.
    assert (hardware_snapshots.GPU_NOTICE in result["notices"]) == (manual["gpu_name"] is not None)
    rec_id = result["recommendation_id"]
    assert call(api, "GET", f"/recommendations/{rec_id}").json() == result
    assert call(api, "GET", f"/recommendations/{rec_id}", token="bob").status_code == 404
    with api.engine.connect() as connection:
        saved = sql(connection, "SELECT host_id,report_id,snapshot_id,decision_snapshot FROM recommendations "
                                "WHERE id=:id", id=rec_id).mappings().one()
    assert (saved["host_id"], saved["report_id"], saved["snapshot_id"]) == (None, None, identifier)
    stored = json.dumps(saved["decision_snapshot"]["preview_report"])
    assert '"reported"' in stored and '"observed"' not in stored  # provenance stays user-reported
    targets = saved["decision_snapshot"]["engine_decision"]["rec08"]["targets"]
    cpu = next(target for target in targets if target["backend"] == "cpu")
    assert cpu["trace"]["budget_bytes"] == 31 * GIB  # reported total minus the 1 GiB policy reservation

    candidate = result["candidates"][0]
    selection = {"host_id": item.host, "recommendation_id": rec_id, "candidate_id": candidate["candidate_id"]}
    assert call(api, "POST", "/installation-plans/generate", selection).status_code == 404
    with api.engine.connect() as connection:
        before = sql(connection, "SELECT count(*) FROM jobs WHERE owner_id='alice'").scalar_one()
    job = call(api, "POST", "/jobs", job_create(item, recommendation_id=rec_id, candidate_id=candidate["candidate_id"],
                                               configuration=candidate["configuration"]))
    assert job.status_code in (404, 409), job.text
    with api.engine.begin() as connection:
        assert sql(connection, "SELECT count(*) FROM jobs WHERE owner_id='alice'").scalar_one() == before
        assert sql(connection, "SELECT count(*) FROM installation_plans WHERE recommendation_id=:id",
                   id=rec_id).scalar_one() == 0
    # The database refuses a plan row for a snapshot recommendation even without the API checks.
    with pytest.raises(DBAPIError, match="plan snapshot mismatch"), api.engine.begin() as connection:
        sql(connection, """INSERT INTO installation_plans(id,owner_id,host_id,recommendation_id,candidate_id,version,
            digest,configuration,changes,expires_at) VALUES (:id,'alice',:host,:rec,:candidate,1,:digest,
            CAST(:configuration AS jsonb),'[{}]'::jsonb,clock_timestamp()+interval '1 hour')""",
            id="plan_" + uuid4().hex, host=item.host, rec=rec_id, candidate=candidate["candidate_id"],
            digest=test_database.DIGEST, configuration=json.dumps(candidate["configuration"]))


def test_windows_preview_has_no_native_runtime(api):  # noqa: F811
    item = fixture(api)
    write_options(api, item, gpu_reports.apple(), [("cpu-apple", "cpu")])
    identifier = snapshot(api, os="windows", architecture="x86_64", ram_total_bytes=16 * GIB).json()["snapshot_id"]
    result = preview(api, identifier).json()
    assert (result["status"], result["candidates"]) == ("no_candidates", [])
    assert hardware_snapshots.WINDOWS_NOTICE in result["notices"]
