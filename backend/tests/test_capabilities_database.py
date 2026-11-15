"""Real HTTP/PostgreSQL, TEST-ONLY verified principals and synthetic report data."""
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from threading import Event
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from app import app
import capabilities as api
import catalog
from contract import ROOT, plan_digest
import test_database
from test_database import sql, CONFIG, add_job
from validation import validate_payload

pytestmark = pytest.mark.database
db = test_database.db  # pytest fixture
AGENT = catalog.Principal("alice", "agent", runner_id="runner1", host_id="host1")


@pytest.fixture
def http(db, monkeypatch):
    identity = [catalog.Principal("alice")]
    monkeypatch.setitem(app.dependency_overrides, catalog.verified_principal, lambda: identity[0])
    monkeypatch.setattr(catalog.database, "engine", lambda: db)
    monkeypatch.setenv("CATALOG_ACTIVE_KEY_VERSION", "test-v1")
    monkeypatch.setenv("CATALOG_DATA_KEYS", json.dumps({"test-v1": Fernet.generate_key().decode()}))
    return TestClient(app), identity, db


def post(client, path, value=None, key=None):
    return client.post("/api/v1" + path, json={} if value is None else value,
                       headers={"Idempotency-Key": key or uuid4().hex})


def diagnostic(client, identity):
    identity[0] = catalog.Principal("alice")
    response = post(client, "/hosts/host1/diagnostics")
    assert response.status_code == 202, response.text
    return response.json()["diagnostic_id"]


def report(diagnostic_id, *, age=0):
    wrapper = json.loads((ROOT / "tests/fixtures/synthetic-capability.json").read_text(encoding="utf-8"))
    assert wrapper["test_only"] is True
    value = copy.deepcopy(wrapper["report"])
    at = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    def synthetic_time(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith("_at") and isinstance(item, str):
                    value[key] = at
                else:
                    synthetic_time(item)
        elif isinstance(value, list):
            for item in value:
                synthetic_time(item)
    synthetic_time(value)
    value.update(report_id="r_" + uuid4().hex, created_at=at)
    return {"diagnostic_id": diagnostic_id, "report": value}


def plan_value(version):
    return dict(host_id="host1", recommendation_id="rec1", candidate_id="candidate1", version=version,
                configuration=copy.deepcopy(CONFIG), changes=[dict(kind="configuration", name="test-only",
                version="synthetic-v1", download_bytes=None, privilege="user", description="Synthetic test; no installation executed")])


def new_plan(http):
    client, identity, db = http
    identity[0] = AGENT
    with db.connect() as connection:
        version = sql(connection, "SELECT coalesce(max(version),0)+1 FROM installation_plans WHERE host_id='host1' AND recommendation_id='rec1' AND candidate_id='candidate1'").scalar_one()
    response = post(client, "/installation-plans", plan_value(version))
    assert response.status_code == 201, response.text
    return response.json()


def grant(http, plan):
    client, identity, _ = http
    identity[0] = catalog.Principal("alice")
    response = post(client, "/installation-plans/" + plan["plan_id"] + "/consents",
                    dict(plan_version=plan["version"], plan_digest=plan["digest"]))
    assert response.status_code == 201, response.text
    return response.json()


def test_diagnostic_lifecycle_report_atomicity_and_exact_replay(http):
    client, identity, db = http
    identifier = diagnostic(client, identity)
    identity[0] = AGENT
    path = "/hosts/host1/diagnostics/" + identifier
    assert any(row["diagnostic_id"] == identifier for row in client.get("/api/v1/hosts/host1/diagnostics?limit=100").json())
    running = post(client, path + "/events", dict(status="running", error_code=None))
    assert running.status_code == 200 and running.json()["status"] == "running"
    payload, key = report(identifier), uuid4().hex
    response = post(client, "/hosts/host1/capabilities", payload, key)
    assert response.status_code == 201, response.text
    assert not validate_payload("Report", response.json())
    assert response.json()["report"] == payload["report"]  # No physical/VM or unknown coercion.
    assert post(client, "/hosts/host1/capabilities", payload, key).json() == response.json()
    assert post(client, path + "/events", dict(status="failed", error_code="PROBE_FAILED")).status_code == 409
    identity[0] = catalog.Principal("alice")
    fetched = client.get("/api/v1/hosts/host1/capabilities/" + payload["report"]["report_id"])
    assert fetched.json() == response.json()
    state = client.get("/api/v1" + path).json()
    assert state["status"] == "succeeded" and state["report_id"] == payload["report"]["report_id"]
    with db.connect() as connection:
        assert sql(connection, "SELECT runner_id FROM capability_reports WHERE diagnostic_id=:id", id=identifier).scalar_one() == "runner1"


def test_cancel_and_failure_are_terminal_and_do_not_store_late_reports(http):
    client, identity, db = http
    for terminal in ("cancelled", "failed"):
        identifier = diagnostic(client, identity)
        path = "/hosts/host1/diagnostics/" + identifier
        if terminal == "cancelled":
            assert post(client, path + "/cancel").json()["status"] == terminal
            assert post(client, path + "/cancel").json()["status"] == terminal
        else:
            identity[0] = AGENT
            assert post(client, path + "/events", dict(status="failed", error_code="PROBE_FAILED")).json()["status"] == terminal
            assert "error_code" not in client.get("/api/v1" + path).json()
            identity[0] = catalog.Principal("alice")
            assert client.get("/api/v1" + path).json()["error_code"] == "PROBE_FAILED"
        identity[0] = AGENT
        assert post(client, "/hosts/host1/capabilities", report(identifier)).status_code == 409
        with db.connect() as connection:
            assert sql(connection, "SELECT count(*) FROM capability_reports WHERE diagnostic_id=:id", id=identifier).scalar_one() == 0


def test_diagnostic_queue_filters_and_expires_without_changing_agent_envelope(http):
    client, identity, db = http
    queued, old = diagnostic(client, identity), diagnostic(client, identity)
    path = "/hosts/host1/diagnostics/" + old
    identity[0] = AGENT
    key = uuid4().hex
    value = {"status": "running", "error_code": None}
    started = post(client, path + "/events", value, key)
    assert started.status_code == 200
    assert post(client, path + "/events", value, key).json() == started.json()
    assert post(client, path + "/events", value).status_code == 409
    with db.begin() as connection:
        sql(connection, "UPDATE diagnostics SET created_at=clock_timestamp()-interval '11 minutes' WHERE id=:id", id=old)
    assert post(client, "/hosts/host1/capabilities", report(old)).status_code == 409
    rows = client.get("/api/v1/hosts/host1/diagnostics?status=queued").json()
    assert queued in {row["diagnostic_id"] for row in rows} and old not in {row["diagnostic_id"] for row in rows}
    assert client.get("/api/v1" + path).json() == {
        "diagnostic_id": old, "host_id": "host1", "status": "timed_out", "report_id": None}


@pytest.mark.parametrize("age", [601, -61])
def test_report_age_rejects_without_state_or_idempotency_reservation(http, age):
    client, identity, db = http
    identifier = diagnostic(client, identity)
    value = report(identifier, age=age)
    assert not validate_payload("ReportUpload", value)  # Reach the API age gate, not a broken fixture.
    identity[0] = AGENT
    key = uuid4().hex
    rejected = post(client, "/hosts/host1/capabilities", value, key)
    assert rejected.status_code == 409
    assert rejected.json()["details"][0]["code"] == ("REPORT_TOO_OLD" if age > 0 else "REPORT_CLOCK_AHEAD")
    with db.connect() as connection:
        assert sql(connection, "SELECT status FROM diagnostics WHERE id=:id", id=identifier).scalar_one() == "queued"
        assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key=:key", key=key).scalar_one() == 0


def test_report_upload_can_return_only_a_receipt(http):
    client, identity, _ = http
    identifier = diagnostic(client, identity)
    identity[0] = AGENT
    path = "/hosts/host1/capabilities"
    value, key = report(identifier), uuid4().hex
    uploaded = post(client, path + "?response=receipt", value, key)
    assert uploaded.status_code == 201
    receipt = uploaded.json()
    assert not validate_payload("ReportReceipt", receipt)
    assert receipt["report_id"] == value["report"]["report_id"] and "report" not in receipt
    assert post(client, path + "?response=receipt", value, key).json() == receipt
    assert post(client, path, value, key).status_code == 409


@pytest.mark.parametrize("field,value", [("schema_version", "999"), ("report_kind", "example"), ("created_at", "invalid")])
def test_invalid_report_schema_format_or_example_is_400(http, field, value):
    client, identity, _ = http
    identifier = diagnostic(client, identity)
    payload = report(identifier)
    payload["report"][field] = value
    identity[0] = AGENT
    assert post(client, "/hosts/host1/capabilities", payload).status_code == 400


def test_report_duplicate_id_conflict_and_missing_key_are_atomic(http):
    client, identity, db = http
    first = diagnostic(client, identity)
    second = diagnostic(client, identity)
    value = report(first)
    identity[0] = AGENT
    assert client.post("/api/v1/hosts/host1/capabilities", json=value).status_code == 400
    assert post(client, "/hosts/host1/capabilities", value).status_code == 201
    assert post(client, "/hosts/host1/capabilities", value | {"diagnostic_id": second}).status_code == 409
    with db.connect() as connection:
        assert sql(connection, "SELECT status FROM diagnostics WHERE id=:id", id=second).scalar_one() == "queued"


@pytest.mark.parametrize("actor,host_id,status", [
    (catalog.Principal("bob"), "host1", 404),
    (catalog.Principal("alice", "agent", runner_id="runner1", host_id="host1"), "host2", 403),
    (catalog.Principal("alice", "agent", runner_id="runner2", host_id="host1"), "host1", 403),
    (catalog.Principal("alice", "worker", runner_id="runner1", host_id="host1"), "host1", 403),
])
def test_user_owner_and_server_bound_runner_scope(http, actor, host_id, status):
    client, identity, _ = http
    identity[0] = actor
    assert client.get(f"/api/v1/hosts/{host_id}/diagnostics/diag1").status_code == status


def test_plan_digest_lifetime_references_and_response(http):
    client, identity, _ = http
    created = new_plan(http)
    expected = {key: created[key] for key in plan_value(created["version"])}
    assert created["digest"] == plan_digest(expected)
    assert not validate_payload("Plan", created)
    remaining = datetime.fromisoformat(created["expires_at"].replace("Z", "+00:00")) - datetime.now(timezone.utc)
    assert 1700 < remaining.total_seconds() <= 1800
    identity[0] = catalog.Principal("alice")
    assert client.get("/api/v1/installation-plans/" + created["plan_id"]).json() == created
    identity[0] = AGENT
    bad = plan_value(created["version"] + 1)
    bad["configuration"]["batch_size"] += 1
    assert post(client, "/installation-plans", bad).status_code == 409
    assert post(client, "/installation-plans", plan_value(created["version"])).status_code == 409
    assert post(client, "/installation-plans", plan_value(created["version"] + 1) | {"recommendation_id": "missing"}).status_code == 404


def test_consent_exact_binding_owner_audit_and_repeat_revoke(http):
    client, identity, db = http
    plan = new_plan(http)
    value = grant(http, plan)
    assert not validate_payload("Consent", value)
    path = "/consents/" + value["consent_id"]
    identity[0] = catalog.Principal("bob")
    assert client.get("/api/v1" + path).status_code == 404
    assert post(client, path + "/revoke").status_code == 404
    assert client.get("/api/v1/installation-plans/" + plan["plan_id"]).status_code == 404
    identity[0] = catalog.Principal("alice")
    base = dict(plan_version=plan["version"], plan_digest=plan["digest"])
    for changes in ({"plan_version": plan["version"] + 1}, {"plan_digest": "sha256:" + "0" * 64}):
        assert post(client, "/installation-plans/" + plan["plan_id"] + "/consents", base | changes).status_code == 409
    first = post(client, path + "/revoke")
    assert first.status_code == 200 and first.json()["status"] == "revoked"
    assert post(client, path + "/revoke").json() == first.json()
    with db.connect() as connection:
        assert sql(connection, "SELECT action FROM audit_events WHERE resource_id=:id ORDER BY id", id=value["consent_id"]).scalars().all() == ["consent.granted", "consent.revoked"]


def test_new_plan_supersedes_old_permission_and_rejects_old_grants(http):
    client, identity, db = http
    old = new_plan(http)
    old_consent = grant(http, old)
    newer = new_plan(http)
    assert newer["version"] > old["version"]
    identity[0] = catalog.Principal("alice")
    assert client.get("/api/v1/consents/" + old_consent["consent_id"]).json()["status"] == "superseded"
    assert post(client, "/installation-plans/" + old["plan_id"] + "/consents", dict(plan_version=old["version"], plan_digest=old["digest"])).status_code == 409
    with db.connect() as connection:
        assert sql(connection, "SELECT digest FROM installation_plans WHERE id=:id", id=old["plan_id"]).scalar_one() == old["digest"]


def test_revoke_cancels_unclaimed_and_only_requests_running_stop(http):
    client, identity, db = http
    plan = new_plan(http)
    value = grant(http, plan)
    queued, running = "job_" + uuid4().hex, "job_" + uuid4().hex
    with db.begin() as connection:
        for identifier in (queued, running):
            add_job(connection, identifier, plan_id=plan["plan_id"], consent_id=value["consent_id"])
        sql(connection, "UPDATE jobs SET status='running' WHERE id=:id", id=running)
    assert post(client, "/consents/" + value["consent_id"] + "/revoke").status_code == 200
    with db.connect() as connection:
        rows = sql(connection, "SELECT id,status,cancel_requested,stopped_at FROM jobs WHERE id IN (:q,:r) ORDER BY id", q=queued, r=running).mappings().all()
        by_id = {row["id"]: row for row in rows}
        assert by_id[queued]["status"] == "cancelled" and by_id[queued]["stopped_at"] is not None
        assert by_id[running]["status"] == "running" and by_id[running]["stopped_at"] is None
        assert all(row["cancel_requested"] for row in rows)
        assert sql(connection, "SELECT execution_validation FROM job_results WHERE job_id=:id", id=queued).scalar_one() == "NOT_TESTED"


def test_expired_plan_rejects_new_consent_and_expired_consent_is_read_as_expired(http, monkeypatch):
    client, identity, _ = http
    monkeypatch.setattr(api, "PLAN_TTL_SECONDS", 2)
    plan = new_plan(http)
    consent = grant(http, plan)
    # Wait for the real DB clock rather than modifying immutable history.
    import time
    time.sleep(2.1)
    assert client.get("/api/v1/consents/" + consent["consent_id"]).json()["status"] == "expired"
    assert post(client, "/installation-plans/" + plan["plan_id"] + "/consents", dict(plan_version=plan["version"], plan_digest=plan["digest"])).status_code == 409


def test_identity_rechecked_before_idempotent_replay_and_missing_key_material_rolls_back(http, monkeypatch):
    client, identity, db = http
    key = uuid4().hex
    result = post(client, "/hosts/host1/diagnostics", key=key)
    assert post(client, "/hosts/host1/diagnostics", key=key).json() == result.json()
    identity[0] = catalog.Principal("bob")
    assert post(client, "/hosts/host1/diagnostics", key=key).status_code == 404
    identity[0] = catalog.Principal("alice")
    monkeypatch.delenv("CATALOG_DATA_KEYS")
    with db.connect() as connection:
        before = sql(connection, "SELECT count(*) FROM diagnostics").scalar_one()
    unavailable = post(client, "/hosts/host1/diagnostics")
    assert unavailable.status_code == 503 and "CATALOG_DATA_KEYS" not in unavailable.text
    with db.connect() as connection:
        assert sql(connection, "SELECT count(*) FROM diagnostics").scalar_one() == before


def test_cancel_commit_before_blocked_report_prevents_late_success(http, monkeypatch):
    client, identity, _ = http
    identifier = diagnostic(client, identity)
    identity[0] = AGENT
    entered, release = Event(), Event()
    original = api.host
    def pause(connection, host_id, actor):
        if actor.role == "agent":
            entered.set()
            assert release.wait(5)
        return original(connection, host_id, actor)
    monkeypatch.setattr(api, "host", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(post, client, "/hosts/host1/capabilities", report(identifier))
        assert entered.wait(5)
        identity[0] = catalog.Principal("alice")
        assert post(client, "/hosts/host1/diagnostics/" + identifier + "/cancel").status_code == 200
        release.set()
        response = pending.result(timeout=5)
    assert response.status_code == 409


def test_plan_commit_before_waiting_consent_rechecks_latest_version(http, monkeypatch):
    client, identity, _ = http
    old = new_plan(http)
    locked, waiting, release = Event(), Event(), Event()
    original = api.host
    def pause(connection, host_id, actor):
        if actor.role == "user":
            waiting.set()
        result = original(connection, host_id, actor)
        if actor.role == "agent":
            locked.set()
            assert release.wait(5)
        return result
    monkeypatch.setattr(api, "host", pause)
    identity[0] = AGENT
    with ThreadPoolExecutor(max_workers=2) as pool:
        newer = pool.submit(post, client, "/installation-plans", plan_value(old["version"] + 1))
        assert locked.wait(5)
        identity[0] = catalog.Principal("alice")
        pending = pool.submit(post, client, "/installation-plans/" + old["plan_id"] + "/consents",
                              dict(plan_version=old["version"], plan_digest=old["digest"]))
        assert waiting.wait(5)
        release.set()
        assert newer.result(timeout=5).status_code == 201
        assert pending.result(timeout=5).status_code == 409


def test_runner_scoped_keys_and_revoked_identity_are_rechecked(http):
    client, identity, db = http
    identifiers = [diagnostic(client, identity), diagnostic(client, identity)]
    runner = "runner_" + uuid4().hex
    with db.begin() as connection:
        sql(connection, "INSERT INTO runners(id,host_id,kind,name,state) VALUES (:id,'host1','agent','synthetic','active')", id=runner)
    key = uuid4().hex
    identity[0] = AGENT
    assert post(client, "/hosts/host1/capabilities", report(identifiers[0]), key).status_code == 201
    identity[0] = catalog.Principal("alice", "agent", runner_id=runner, host_id="host1")
    value = report(identifiers[1])
    assert post(client, "/hosts/host1/capabilities", value, key).status_code == 201
    with db.begin() as connection:
        assert sql(connection, "SELECT count(*) FROM idempotency_records WHERE key=:key AND principal_kind='runner'", key=key).scalar_one() == 2
        sql(connection, "UPDATE runners SET state='revoked' WHERE id=:id", id=runner)
    assert post(client, "/hosts/host1/capabilities", value, key).status_code == 403


def test_leased_queued_revoke_requests_stop_without_asserting_cleanup(http):
    client, identity, db = http
    current = new_plan(http)
    value = grant(http, current)
    identifier, lease = "job_" + uuid4().hex, "lease_" + uuid4().hex
    with db.begin() as connection:
        add_job(connection, identifier, plan_id=current["plan_id"], consent_id=value["consent_id"])
        sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES (:id,:job,'runner1',clock_timestamp()+interval '1 minute')", id=lease, job=identifier)
    response = post(client, "/consents/" + value["consent_id"] + "/revoke")
    assert response.status_code == 200 and response.json()["status"] == "revoked"
    with db.connect() as connection:
        row = sql(connection, "SELECT status,cancel_requested,stopped_at FROM jobs WHERE id=:id", id=identifier).mappings().one()
        assert row == {"status": "queued", "cancel_requested": True, "stopped_at": None}
        assert sql(connection, "SELECT released_at FROM leases WHERE id=:id", id=lease).scalar_one() is None


@pytest.mark.parametrize("operation", ["revoke", "supersede"])
def test_released_lease_without_stop_ack_does_not_assert_cleanup(http, operation):
    client, identity, db = http
    current = new_plan(http)
    value = grant(http, current)
    identifier, lease, runner = ("test_" + uuid4().hex for _ in range(3))
    with db.begin() as connection:
        sql(connection, "INSERT INTO runners(id,host_id,kind,name,state) VALUES (:id,'host1','worker','synthetic','active')", id=runner)
        add_job(connection, identifier, plan_id=current["plan_id"], consent_id=value["consent_id"])
        sql(connection, "INSERT INTO leases(id,job_id,runner_id,expires_at) VALUES (:id,:job,:runner,clock_timestamp()+interval '1 minute')", id=lease, job=identifier, runner=runner)
        # Credential revocation releases the lease, but no runner has acknowledged a stop.
        sql(connection, "UPDATE runners SET state='revoked' WHERE id=:id", id=runner)
    if operation == "revoke":
        response = post(client, "/consents/" + value["consent_id"] + "/revoke")
        assert response.status_code == 200 and response.json()["status"] == "revoked"
    else:
        assert new_plan(http)["version"] > current["version"]
    with db.connect() as connection:
        assert sql(connection, "SELECT released_at FROM leases WHERE id=:id", id=lease).scalar_one() is not None
        row = sql(connection, "SELECT status,cancel_requested,stopped_at FROM jobs WHERE id=:id", id=identifier).mappings().one()
        assert row == {"status": "queued", "cancel_requested": True, "stopped_at": None}
        assert sql(connection, "SELECT count(*) FROM job_results WHERE job_id=:id", id=identifier).scalar_one() == 0
