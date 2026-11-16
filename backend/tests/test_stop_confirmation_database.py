"""Late stop confirmation on real PostgreSQL: only the expired lease's own live runner credential."""
import secrets
from uuid import uuid4

import pytest

import catalog
import job_control
from test_database import sql
import test_job_control_database
from test_job_control_database import event, fixture, post, request, result

backend = test_job_control_database.backend
db = test_job_control_database.db

pytestmark = pytest.mark.database


def confirm(backend, item, *, token=None, lease=None, key=None):
    return post(backend, item.job, "stop-confirmation", {"lease_id": lease or item.lease},
                token=token or item.runner, key=key)


def expired(backend, **kwargs):
    """A running job whose 1 s lease the sweep has turned into timed_out with no stop evidence."""
    item = fixture(backend, lease=True, short_lease=True, **kwargs)
    assert post(backend, item.job, "events", event(item), token=item.runner).status_code == 200
    with backend.engine.begin() as connection:
        sql(connection, "SELECT pg_sleep(1.05)")
        assert job_control.expire_leases(connection) >= 1
    return item


def stop_state(backend, item):
    with backend.engine.connect() as connection:
        return sql(connection, """SELECT j.status,j.stopped_at,
            (SELECT count(*) FROM audit_events a WHERE a.resource_id=j.id AND a.action='job.stop_confirmed_late') AS audits
            FROM jobs j WHERE j.id=:id""", id=item.job).mappings().one()


def real_token(backend, item, *, ttl="1 hour"):
    """Issue an access credential for the leased runner and authenticate with the real verifier."""
    token = "lc_runner_" + secrets.token_urlsafe(32)
    with backend.engine.begin() as connection:
        sql(connection, """INSERT INTO credentials(id,runner_id,purpose,secret_hash,created_at,expires_at)
            VALUES (:id,:runner,'access',:digest,clock_timestamp(),clock_timestamp()+CAST(:ttl AS interval))""",
            id="cred_" + uuid4().hex, runner=item.runner, digest=catalog.secret_digest(token), ttl=ttl)
    return token


def test_lease_holder_confirms_late_stop_once_and_unblocks_retry(backend):
    item = expired(backend)
    assert stop_state(backend, item)["stopped_at"] is None
    assert post(backend, item.job, "retry", {"consent_id": item.consent}).status_code == 409
    # Only the runner that held the lease, never the owner or a sibling runner on the same host.
    assert confirm(backend, item, token="alice").status_code == 403
    assert confirm(backend, item, token=item.other).status_code == 403
    other_job = expired(backend)
    assert confirm(backend, item, lease=other_job.lease).status_code == 409
    key = uuid4().hex
    first = confirm(backend, item, key=key)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["job_id"] == item.job and body["status"] == "timed_out" and body["stopped_at"].endswith("Z")
    assert confirm(backend, item, key=key).json() == body
    # A new request is a no-op: the recorded stop time and the single audit entry are kept.
    assert confirm(backend, item).json() == body
    state = stop_state(backend, item)
    assert state["status"] == "timed_out" and state["stopped_at"] is not None and state["audits"] == 1
    persisted = request(backend, "GET", f"/{item.job}/result").json()
    assert persisted["status"] == "timed_out" and persisted["failure_code"] == "LEASE_EXPIRED"
    assert post(backend, item.job, "result", result(item, 3), token=item.runner).status_code == 409
    retry = post(backend, item.job, "retry", {"consent_id": item.consent})
    assert retry.status_code == 202 and retry.json()["retry_of_job_id"] == item.job


def test_other_owner_runner_cannot_see_or_confirm_the_job(backend):
    item = expired(backend)
    suffix = uuid4().hex[:12]
    with backend.engine.begin() as connection:
        sql(connection, "INSERT INTO hosts(id,owner_id,name) VALUES (:host,'bob','bob host')", host="host_" + suffix)
        sql(connection, "INSERT INTO runners(id,host_id,kind,name,state) VALUES (:runner,:host,'agent','bob','active')",
            runner="runner_" + suffix, host="host_" + suffix)
    backend.identities["bob_agent"] = catalog.Principal("bob", "agent", runner_id="runner_" + suffix,
                                                        host_id="host_" + suffix)
    assert confirm(backend, item, token="bob_agent").status_code == 404
    assert stop_state(backend, item)["stopped_at"] is None


def test_live_lease_must_use_result_and_unswept_expiry_is_applied_first(backend):
    live = fixture(backend, lease=True)
    refused = confirm(backend, live)
    assert refused.status_code == 409
    assert refused.json()["details"] == [{"field": "/lease_id", "code": "JOB_LEASE_ACTIVE"}]
    assert stop_state(backend, live)["stopped_at"] is None
    with backend.engine.connect() as connection:
        assert sql(connection, "SELECT released_at FROM leases WHERE id=:id", id=live.lease).scalar_one() is None

    stale = fixture(backend, lease=True, short_lease=True)
    assert post(backend, stale.job, "events", event(stale), token=stale.runner).status_code == 200
    with backend.engine.begin() as connection:
        sql(connection, "SELECT pg_sleep(1.05)")
    # The sweep has not run: the confirmation itself records the same LEASE_EXPIRED timeout.
    response = confirm(backend, stale)
    assert response.status_code == 200 and response.json()["status"] == "timed_out"
    persisted = request(backend, "GET", f"/{stale.job}/result").json()
    assert persisted["failure_code"] == "LEASE_EXPIRED" and persisted["execution_validation"] == "NOT_TESTED"
    with backend.engine.begin() as connection:
        assert sql(connection, "SELECT released_at FROM leases WHERE id=:id", id=stale.lease).scalar_one() is not None
        assert sql(connection, "SELECT count(*) FROM audit_events WHERE resource_id=:id AND action='job.timed_out'",
                   id=stale.job).scalar_one() == 1
        assert job_control.expire_leases(connection) == 0
    assert stop_state(backend, stale)["audits"] == 1


def test_stop_already_recorded_by_result_is_returned_unchanged(backend):
    item = fixture(backend, lease=True)
    assert post(backend, item.job, "events", event(item), token=item.runner).status_code == 200
    assert post(backend, item.job, "cancel", {}).status_code == 202
    assert post(backend, item.job, "result", result(item), token=item.runner).status_code == 200
    before = stop_state(backend, item)
    response = confirm(backend, item)
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert stop_state(backend, item) == before and before["audits"] == 0


def test_released_lease_of_an_unfinished_job_has_nothing_to_confirm(backend):
    item = fixture(backend, lease=True)
    with backend.engine.begin() as connection:
        sql(connection, "UPDATE leases SET released_at=clock_timestamp() WHERE id=:id", id=item.lease)
    response = confirm(backend, item)
    assert response.status_code == 409
    assert response.json()["details"] == [{"field": "/lease_id", "code": "JOB_STOP_NOT_PENDING"}]
    assert stop_state(backend, item)["status"] == "queued"


def test_revoked_or_expired_credential_cannot_confirm(backend):
    valid = expired(backend)
    token = real_token(backend, valid)
    response = confirm(backend, valid, token=token)
    assert response.status_code == 200 and response.json()["status"] == "timed_out"

    revoked = expired(backend)
    token = real_token(backend, revoked)
    revocation = backend.client.post(f"/api/v1/runners/{revoked.runner}/revoke", json={},
                                     headers={"Authorization": "Bearer alice", "Idempotency-Key": uuid4().hex})
    assert revocation.status_code == 200
    assert confirm(backend, revoked, token=token).status_code == 401
    assert stop_state(backend, revoked)["stopped_at"] is None
    assert post(backend, revoked.job, "retry", {"consent_id": revoked.consent}).status_code == 409

    lapsed = expired(backend)
    token = real_token(backend, lapsed, ttl="1 second")
    with backend.engine.begin() as connection:
        sql(connection, "SELECT pg_sleep(1.05)")
    assert confirm(backend, lapsed, token=token).status_code == 401
    assert stop_state(backend, lapsed)["stopped_at"] is None
