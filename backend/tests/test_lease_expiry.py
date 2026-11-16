"""Expiry worker behavior at the API lifespan boundary, without a database server."""
import asyncio
from contextlib import contextmanager
import logging
from threading import Event, current_thread, enumerate as threads
from time import monotonic

from fastapi.testclient import TestClient
import pytest

from app import app
import database
import job_control


@pytest.mark.parametrize("configured,interval", [(False, None), (True, "0")])
def test_unconfigured_or_disabled_lifespan_never_connects(monkeypatch, configured, interval):
    if configured:
        monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/unused")
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    if interval is None:
        monkeypatch.delenv("LEASE_SWEEP_INTERVAL_SECONDS", raising=False)
    else:
        monkeypatch.setenv("LEASE_SWEEP_INTERVAL_SECONDS", interval)
    connections = []

    def unexpected_connection():
        connections.append(True)
        raise AssertionError("No background database connection is permitted")

    monkeypatch.setattr(database, "engine", unexpected_connection)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    assert not connections
    assert not any(thread.name == "lease-expiry-sweeper" for thread in threads())


@pytest.mark.parametrize("interval", ["-1", "nan", "inf", "invalid", "1e20"])
def test_invalid_sweep_interval_rejects_startup(monkeypatch, interval):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/unused")
    monkeypatch.setenv("LEASE_SWEEP_INTERVAL_SECONDS", interval)
    with pytest.raises(ValueError):
        with TestClient(app):
            pass


def test_default_enabled_worker_does_not_block_loop_and_shutdown_joins_inflight_sweep(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/unused")
    monkeypatch.delenv("LEASE_SWEEP_INTERVAL_SECONDS", raising=False)
    entered, release, transaction_closed = Event(), Event(), Event()
    workers = []
    connection = object()

    @contextmanager
    def transaction():
        try:
            yield connection
        finally:
            transaction_closed.set()

    def sweep(actual):
        assert actual is connection
        workers.append(current_thread())
        entered.set()
        assert release.wait(3), "Test did not release the in-flight sweep"
        return 0

    monkeypatch.setattr(job_control.c, "db_transaction", transaction)
    monkeypatch.setattr(job_control, "expire_leases", sweep)

    async def scenario():
        lifecycle = app.router.lifespan_context(app)
        await lifecycle.__aenter__()
        shutdown = None
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            assert workers[0] is not current_thread()
            shutdown = asyncio.create_task(lifecycle.__aexit__(None, None, None))
            # If joining blocks the event loop, this cannot run until the sweep times out.
            await asyncio.sleep(0.02)
            assert not shutdown.done()
            assert not transaction_closed.is_set()
        finally:
            release.set()
            if shutdown is None:
                await lifecycle.__aexit__(None, None, None)
            else:
                await shutdown
        assert transaction_closed.is_set()
        assert not workers[0].is_alive()
        assert shutdown.done()

    asyncio.run(scenario())


def test_transient_database_failure_is_logged_and_retried(monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/unused")
    monkeypatch.setenv("LEASE_SWEEP_INTERVAL_SECONDS", "0.01")
    recovered = Event()
    attempts, workers = [], []

    @contextmanager
    def transaction():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("private database connection diagnostic")
        yield object()

    def sweep(connection):
        workers.append(current_thread())
        recovered.set()
        return 0

    monkeypatch.setattr(job_control.c, "db_transaction", transaction)
    monkeypatch.setattr(job_control, "expire_leases", sweep)
    with caplog.at_level(logging.ERROR, logger="job_control"):
        with TestClient(app) as client:
            assert recovered.wait(2)
            assert client.get("/health").status_code == 200
    assert len(attempts) >= 2
    assert [record.getMessage() for record in caplog.records if record.name == "job_control"] == [
        "Lease expiry sweep failed; retrying on next interval"
    ]
    assert "private database" not in caplog.text
    assert not workers[0].is_alive()


def test_shutdown_interrupts_long_interval_wait(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/unused")
    monkeypatch.setenv("LEASE_SWEEP_INTERVAL_SECONDS", "3600")
    swept = Event()
    workers = []

    @contextmanager
    def transaction():
        yield object()

    def sweep(connection):
        workers.append(current_thread())
        swept.set()
        return 0

    monkeypatch.setattr(job_control.c, "db_transaction", transaction)
    monkeypatch.setattr(job_control, "expire_leases", sweep)
    with TestClient(app):
        assert swept.wait(2)
        started = monotonic()
    assert monotonic() - started < 1
    assert not workers[0].is_alive()
