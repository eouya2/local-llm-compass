"""Read-time observed_performance (C4) from stored job logs, on real PostgreSQL."""
import copy

import pytest

import host_performance
import recommendations_api
import test_database
from test_database import REV, sql
import test_job_control_database
import test_job_dispatch_database
from test_job_dispatch_database import call, claim, entry, job_create
from test_recommendations_api_database import engine, request_for, fixture_figures  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.database
db = test_database.db
backend = test_job_control_database.backend
api = test_job_dispatch_database.api
CHAT = {"prompt": "Synthetic chat", "max_tokens": 8, "mode": "chat", "idle_timeout_seconds": 60}


def line(backend="cpu", generation="41.50", prompt="unknown"):
    return (f"Performance: backend={backend} device=none offloaded_layers=unknown prompt_tokens=30 "
            f"prompt_tokens_per_second={prompt} generated_tokens=64 generation_tokens_per_second={generation} "
            "load_ms=unknown prompt_format=chat_template thinking=disabled speculative=none")


@pytest.mark.parametrize("message,expected", [
    (line(), ("cpu", 41.5, None)),
    (line("metal", "87.73", "1346.45"), ("metal", 87.73, 1346.45)),
    (line("mlx", "396.37", "312.06") + " extra=1", ("mlx", 396.37, 312.06)),
    (line(generation="unknown"), None),
    (line(generation="nan"), None),
    (line(generation="0"), None),
    (line(backend="rocm"), None),
    ("GPU offload: device MTL0, 37/37 layers", None),
    ("performance: backend=cpu generation_tokens_per_second=1", None),
])
def test_parse_performance(message, expected):
    assert host_performance.parse_performance(message) == expected


def run(api, item, *, status="succeeded", message=None, value=None, request=None):
    """Create, claim and finish one job on the fixture host with an optional log line."""
    body = request if request is not None else job_create(item, input=value or test_database.INPUT)
    job = call(api, "POST", "/jobs", body).json()["job_id"]
    lease = claim(api, item.runner).json()
    assert lease["job"]["job_id"] == job
    lease = lease["lease_id"]
    call(api, "POST", f"/jobs/{job}/events", {"lease_id": lease, "sequence": 1, "status": "running",
                                               "progress": 0, "message": None}, token=item.runner)
    if message:
        assert call(api, "POST", f"/jobs/{job}/logs", {"lease_id": lease, "entries": [entry(1, message=message)]},
                    token=item.runner).status_code == 202
    if status == "cancelled":
        call(api, "POST", f"/jobs/{job}/cancel", {})
    result = {"job_id": job, "lease_id": lease, "sequence": 2, "status": status,
              "execution_validation": "PASSED" if status == "succeeded" else "NOT_TESTED",
              "failure_code": "RUNTIME_EXITED" if status == "failed" else None, "artifacts": []}
    assert call(api, "POST", f"/jobs/{job}/result", result, token=item.runner).status_code == 200
    return job


def observed(api, recommendation):
    response = call(api, "GET", f"/recommendations/{recommendation}")
    assert response.status_code == 200
    return response.json()["candidates"][0]["observed_performance"]


def test_candidates_carry_the_latest_matching_measurement_of_this_host(api, monkeypatch):
    # The cancelled chat session needs context headroom (C12): build the fixture at 8192.
    monkeypatch.setitem(test_database.CONFIG, "context_length", 8192)
    monkeypatch.setitem(test_database.CONFIG, "backend_version", "b12110")
    monkeypatch.setitem(test_database.CONFIG, "quantization", None)
    item = test_job_control_database.fixture(api)
    monkeypatch.setattr(recommendations_api, "recommendation_engine", lambda: (
        lambda **inputs: engine(**(inputs | {"models": [next(record for record in inputs["models"]
                                                             if record["model_id"] == item.model)]})), REV))
    created = call(api, "POST", "/recommendations", request_for(api, item))
    assert created.status_code == 201
    recommendation = created.json()
    candidate = recommendation["candidates"][0]
    assert candidate["observed_performance"] is None
    assert (candidate["configuration"]["context_length"], candidate["runtime"]["backend"]) == (8192, "cpu")
    identifier = recommendation["recommendation_id"]
    assert observed(api, identifier) is None

    assert call(api, "POST", f"/jobs/{item.job}/cancel", {}).status_code == 202
    first = run(api, item, message=line())
    measured = observed(api, identifier)
    assert measured["generation_tokens_per_second"] == 41.5 and measured["prompt_tokens_per_second"] is None
    assert measured["job_id"] == first and measured["measured_at"].endswith("Z")

    # Not eligible: failed and cancelled single runs, other backends, no Performance line, unknown rate.
    run(api, item, status="failed", message=line(generation="99.00"))
    run(api, item, status="cancelled", message=line(generation="98.00"))
    run(api, item, message=line("metal", "87.73", "1346.45"))
    run(api, item, message="Run finished")
    run(api, item, message=line(generation="unknown"))
    assert observed(api, identifier) == measured

    # A chat session the owner ended (cancelled) that logged a measurement counts; the newest wins.
    # A cancelled chat session with a Performance line still counts (C4 amendment).
    chat = run(api, item, status="cancelled", message=line(generation="55.25", prompt="300.00"), value=CHAT)
    latest = observed(api, identifier)
    assert (latest["job_id"], latest["generation_tokens_per_second"], latest["prompt_tokens_per_second"]) == (
        chat, 55.25, 300.0)
    newest = run(api, item, message=line(generation="60.00"))
    assert observed(api, identifier)["job_id"] == newest
    # A draft measurement must never annotate this non-speculative candidate.
    run(api, item, message=line(generation="99.00").replace("speculative=none", "speculative=draft:other-model"))
    assert observed(api, identifier)["job_id"] == newest

    # Matching keys: runtime backend, context and revision must all agree.
    response = copy.deepcopy(call(api, "GET", f"/recommendations/{identifier}").json())
    with api.engine.connect() as connection:
        def annotate(**changes):
            value = copy.deepcopy(response)
            value["candidates"][0]["runtime"] |= changes.pop("runtime", {})
            value["candidates"][0]["configuration"] |= changes
            return host_performance.annotate(connection, "alice", item.host, value)["candidates"][0][
                "observed_performance"]

        # A CPU lease cannot manufacture a Metal measurement by changing its log text.
        assert annotate(runtime={"backend": "metal", "profile_id": "metal-profile"}) is None
        assert annotate(runtime={"backend": "cuda"}) is None
        assert annotate(context_length=4096) is None
        assert annotate(model_revision="c" * 40) is None
        assert annotate(batch_size=2) is None
        assert annotate(backend_version="b2") is None
        assert annotate(quantization="Q8_0") is None
        assert annotate(runtime={"profile_id": "different-runtime-profile"}) is None
        assert host_performance.annotate(connection, "bob", item.host, copy.deepcopy(response))[
            "candidates"][0]["observed_performance"] is None
        assert host_performance.annotate(connection, "alice", None, copy.deepcopy(response))[
            "candidates"][0]["observed_performance"] is None
        # Read-time only: the stored snapshot never carries the annotation.
        stored = sql(connection, "SELECT decision_snapshot->'response'->'candidates' FROM recommendations "
                                 "WHERE id=:id", id=identifier).scalar_one()
    assert "observed_performance" not in stored[0]
