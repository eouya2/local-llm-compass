"""Guidebook reads require an owner but never require a host or database write."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import catalog
import guidebook


def client(role="user"):
    app = FastAPI()
    app.include_router(guidebook.router)
    app.dependency_overrides[catalog.verified_principal] = lambda: catalog.Principal("owner", role)
    return TestClient(app)


def test_owner_can_read_guidebook_without_a_database(monkeypatch):
    def no_database(*args, **kwargs):
        pytest.fail("Guidebook must not access hosts, jobs, consent or the database")

    monkeypatch.setattr(catalog, "transaction", no_database)
    response = client().get("/api/v1/guidebook")
    assert response.status_code == 200


def test_runner_cannot_read_owner_guidebook():
    assert client("runner").get("/api/v1/guidebook").status_code == 403
