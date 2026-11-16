"""Real PostgreSQL expiry through the API lifespan, preserving the stop-proof boundary."""
from threading import Event, current_thread
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import app
import job_control
from test_database import add_job, sql
import test_job_control_database
from test_job_control_database import event, fixture, post, request, result

backend = test_job_control_database.backend
db = test_job_control_database.db

pytestmark = pytest.mark.database


def test_api_lifespan_periodically_expires_only_stale_jobs_without_confirming_stop(backend, monkeypatch):
    healthy = fixture(backend, lease=True)
    first_sweep = Event()
    workers = []
    original = job_control.expire_leases
    monkeypatch.setenv("LEASE_SWEEP_INTERVAL_SECONDS", "0.02")

    def sweep(connection, limit=25):
        count = original(connection, limit)
        workers.append(current_thread())
        first_sweep.set()
        return count

    monkeypatch.setattr(job_control, "expire_leases", sweep)
    with TestClient(app) as client:
        assert first_sweep.wait(2)
        # Create this lease only after the initial sweep, so a later interval must process it.
        stale = fixture(backend, lease=True, short_lease=True)
        assert post(backend, stale.job, "events", event(stale), token=stale.runner).status_code == 200
        deadline = monotonic() + 4
        while monotonic() < deadline:
            response = client.get(f"/api/v1/jobs/{stale.job}", headers={"Authorization": "Bearer alice"})
            assert response.status_code == 200
            if response.json()["status"] == "timed_out":
                break
            sleep(0.02)
        assert response.json()["status"] == "timed_out"
        persisted = request(backend, "GET", f"/{stale.job}/result").json()
        assert persisted["status"] == "timed_out"
        assert persisted["failure_code"] == "LEASE_EXPIRED"
        assert persisted["execution_validation"] == "NOT_TESTED"
        assert request(backend, "GET", f"/{healthy.job}").json()["status"] == "queued"
        with backend.engine.connect() as connection:
            expired = sql(connection, """SELECT j.stopped_at,l.released_at FROM jobs j
                JOIN leases l ON l.job_id=j.id WHERE j.id=:job""", job=stale.job).one()
            assert expired.stopped_at is None
            assert expired.released_at is not None
            live = sql(connection, """SELECT j.stopped_at,l.released_at FROM jobs j
                JOIN leases l ON l.job_id=j.id WHERE j.id=:job""", job=healthy.job).one()
            assert live.stopped_at is None and live.released_at is None
            assert sql(connection, "SELECT count(*) FROM job_results WHERE job_id=:job", job=healthy.job).scalar_one() == 0
        assert post(backend, stale.job, "result", result(stale), token=stale.runner).status_code == 409
        assert post(backend, stale.job, "retry", {"consent_id": stale.consent}).status_code == 409
    assert workers and not workers[0].is_alive()


def test_default_expiry_batch_is_bounded_and_leaves_remaining_work_retryable(db):
    suffix = uuid4().hex[:12]
    jobs = [f"expiry_{suffix}_{index}" for index in range(26)]
    with db.begin() as connection:
        for job in jobs:
            add_job(connection, job)
            sql(connection, """INSERT INTO leases(id,job_id,runner_id,expires_at)
                VALUES (:lease,:job,'runner1',clock_timestamp()+interval '1 second')""",
                lease="lease_" + job, job=job)
        sql(connection, "SELECT pg_sleep(1.1)")
        assert job_control.expire_leases(connection) == 25
        assert sql(connection, """SELECT count(*) FROM leases WHERE released_at IS NULL
            AND job_id=ANY(:jobs)""", jobs=jobs).scalar_one() == 1
        assert sql(connection, "SELECT count(*) FROM jobs WHERE id=ANY(:jobs) AND stopped_at IS NOT NULL",
                   jobs=jobs).scalar_one() == 0
        assert job_control.expire_leases(connection) == 1
        assert job_control.expire_leases(connection) == 0
        assert sql(connection, "SELECT count(*) FROM jobs WHERE id=ANY(:jobs) AND status='timed_out'",
                   jobs=jobs).scalar_one() == 26
